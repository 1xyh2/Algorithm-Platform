package scheduler

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"sync/atomic"
	"time"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/executor"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/transport"
)

const (
	defaultReadBlock       = 1 * time.Second
	defaultErrorBackoff    = 250 * time.Millisecond
	defaultPublishTimeout  = 5 * time.Second
	defaultAckTimeout      = 5 * time.Second
	heartbeatRefreshPeriod = 1 * time.Second
)

type Config struct {
	ConsumerName     string
	Group            string
	ReadBlock        time.Duration
	CustomRunTimeout time.Duration
}

type Runner struct {
	transport     transport.JobTransport
	executors     *executor.Registry
	logger        *slog.Logger
	cfg           Config
	lastHeartbeat atomic.Int64
}

func NewRunner(t transport.JobTransport, execs *executor.Registry, logger *slog.Logger, cfg Config) *Runner {
	if logger == nil {
		logger = slog.Default()
	}
	if cfg.Group == "" {
		cfg.Group = contract.ConsumerGroupWorkers
	}
	if cfg.ConsumerName == "" {
		cfg.ConsumerName = "judge-engine-1"
	}
	if cfg.ReadBlock <= 0 {
		cfg.ReadBlock = defaultReadBlock
	}
	if cfg.CustomRunTimeout <= 0 {
		cfg.CustomRunTimeout = contract.CustomRunHardTimeout
	}
	return &Runner{
		transport: t,
		executors: execs,
		logger:    logger,
		cfg:       cfg,
	}
}

func (r *Runner) LastHeartbeat() time.Time {
	ns := r.lastHeartbeat.Load()
	if ns == 0 {
		return time.Time{}
	}
	return time.Unix(0, ns)
}

func (r *Runner) touchHeartbeat() {
	r.lastHeartbeat.Store(time.Now().UnixNano())
}

func (r *Runner) Run(ctx context.Context) error {
	streams := []string{
		contract.StreamJobsHigh,
		contract.StreamJobsNormal,
		contract.StreamJobsLow,
	}
	if err := r.transport.EnsureGroups(ctx, streams, r.cfg.Group); err != nil {
		return fmt.Errorf("ensure consumer groups: %w", err)
	}

	r.touchHeartbeat()
	r.logger.Info("worker consumer loop started",
		"consumer", r.cfg.ConsumerName,
		"group", r.cfg.Group,
		"stream", contract.StreamJobsHigh,
	)

	for {
		if ctx.Err() != nil {
			return nil
		}

		msg, err := r.transport.ReadLane(ctx, contract.StreamJobsHigh, r.cfg.Group, r.cfg.ConsumerName, r.cfg.ReadBlock)
		if err != nil {
			if ctx.Err() != nil {
				return nil
			}
			r.logger.Error("failed to read job from stream",
				"stream", contract.StreamJobsHigh,
				"error", err.Error(),
			)
			select {
			case <-ctx.Done():
				return nil
			case <-time.After(defaultErrorBackoff):
			}
			continue
		}

		r.touchHeartbeat()
		if msg == nil {
			continue
		}

		r.handleMessage(ctx, msg)
		r.touchHeartbeat()
	}
}

func (r *Runner) handleMessage(ctx context.Context, msg *transport.Message) {
	start := time.Now()

	hbDone := make(chan struct{})
	go func() {
		ticker := time.NewTicker(heartbeatRefreshPeriod)
		defer ticker.Stop()
		for {
			select {
			case <-hbDone:
				return
			case <-ticker.C:
				r.touchHeartbeat()
			}
		}
	}()
	defer close(hbDone)

	env, err := contract.ParseJobEnvelope(msg.Payload)
	if err != nil {
		meta := contract.ExtractReplyMeta(msg.Payload)
		if meta.ReplyTo != "" {
			if pubErr := r.publishEventDetached(meta.ReplyTo, contract.NewSystemErrorEvent(meta.JobID, err.Error())); pubErr != nil {
				r.logger.Warn("leaving malformed job envelope unacked after publish failure",
					"job_id", meta.JobID,
					"caller_id", meta.CallerID,
					"job_type", string(meta.JobType),
					"language", "",
					"verdict", string(contract.VerdictSE),
					"latency_ms", time.Since(start).Milliseconds(),
					"error", pubErr.Error(),
				)
				return
			}
		}
		r.logger.Warn("rejected malformed job envelope",
			"job_id", meta.JobID,
			"caller_id", meta.CallerID,
			"job_type", string(meta.JobType),
			"language", "",
			"verdict", string(contract.VerdictSE),
			"latency_ms", time.Since(start).Milliseconds(),
			"error", err.Error(),
		)
		r.ackDetached(msg)
		return
	}

	exec, ok := r.executors.Lookup(env.JobType)
	if !ok {
		errMsg := fmt.Sprintf("unsupported job_type %q", env.JobType)
		if pubErr := r.publishEventDetached(env.ReplyTo, contract.NewSystemErrorEvent(env.JobID, errMsg)); pubErr != nil {
			r.logger.Warn("leaving unsupported job unacked after publish failure",
				"job_id", env.JobID,
				"caller_id", env.CallerID,
				"job_type", string(env.JobType),
				"language", "",
				"verdict", string(contract.VerdictSE),
				"latency_ms", time.Since(start).Milliseconds(),
				"error", pubErr.Error(),
			)
			return
		}
		r.logger.Warn("rejected unsupported job type",
			"job_id", env.JobID,
			"caller_id", env.CallerID,
			"job_type", string(env.JobType),
			"language", "",
			"verdict", string(contract.VerdictSE),
			"latency_ms", time.Since(start).Milliseconds(),
			"error", errMsg,
		)
		r.ackDetached(msg)
		return
	}

	deadline := r.hardTimeoutFor(env.JobType)
	jobCtx, cancel := context.WithTimeout(ctx, deadline)
	defer cancel()

	var emittedFinal atomic.Bool
	emit := func(_ context.Context, event contract.ResultEvent) error {
		if err := r.publishEventDetached(env.ReplyTo, event); err != nil {
			return err
		}
		if event.IsFinal {
			emittedFinal.Store(true)
		}
		return nil
	}

	outcome, execErr := exec.Execute(jobCtx, env, emit)
	if execErr != nil {
		// If the worker is shutting down before the job finalized, leave the
		// entry unacknowledged so crash recovery can reclaim it.
		if ctx.Err() != nil && !emittedFinal.Load() {
			r.logger.Warn("job interrupted by shutdown before completion",
				"job_id", env.JobID,
				"caller_id", env.CallerID,
				"job_type", string(env.JobType),
				"language", string(outcome.Language),
				"verdict", string(contract.VerdictSE),
				"latency_ms", time.Since(start).Milliseconds(),
				"error", execErr.Error(),
			)
			return
		}

		if !emittedFinal.Load() {
			errMsg := execErr.Error()
			if errors.Is(jobCtx.Err(), context.DeadlineExceeded) {
				errMsg = fmt.Sprintf("job exceeded hard timeout of %s", deadline)
			}
			if pubErr := r.publishEventDetached(env.ReplyTo, contract.NewSystemErrorEvent(env.JobID, errMsg)); pubErr != nil {
				r.logger.Warn("leaving job unacked after fallback publish failure",
					"job_id", env.JobID,
					"caller_id", env.CallerID,
					"job_type", string(env.JobType),
					"language", string(outcome.Language),
					"verdict", string(contract.VerdictSE),
					"latency_ms", time.Since(start).Milliseconds(),
					"error", pubErr.Error(),
				)
				return
			}
			emittedFinal.Store(true)
			outcome.Verdict = contract.VerdictSE
		}
	} else if !emittedFinal.Load() {
		if pubErr := r.publishEventDetached(env.ReplyTo, contract.NewSystemErrorEvent(env.JobID, "executor completed without final event")); pubErr != nil {
			r.logger.Warn("leaving job unacked after fallback publish failure",
				"job_id", env.JobID,
				"caller_id", env.CallerID,
				"job_type", string(env.JobType),
				"language", string(outcome.Language),
				"verdict", string(contract.VerdictSE),
				"latency_ms", time.Since(start).Milliseconds(),
				"error", pubErr.Error(),
			)
			return
		}
		emittedFinal.Store(true)
		outcome.Verdict = contract.VerdictSE
	}

	if !emittedFinal.Load() {
		return
	}

	r.logger.Info("job completed",
		"job_id", env.JobID,
		"caller_id", env.CallerID,
		"job_type", string(env.JobType),
		"language", string(outcome.Language),
		"verdict", string(outcome.Verdict),
		"latency_ms", time.Since(start).Milliseconds(),
	)
	r.ackDetached(msg)
}

func (r *Runner) hardTimeoutFor(jobType contract.JobType) time.Duration {
	switch jobType {
	case contract.JobTypeCustomRun:
		return r.cfg.CustomRunTimeout
	case contract.JobTypeSubmission:
		return contract.SubmissionHardTimeout
	case contract.JobTypeBatchRun:
		return contract.BatchRunHardTimeout
	default:
		return r.cfg.CustomRunTimeout
	}
}

func (r *Runner) publishEventDetached(replyTo string, event contract.ResultEvent) error {
	raw, err := json.Marshal(event)
	if err != nil {
		r.logger.Error("failed to marshal result event",
			"job_id", event.JobID,
			"error", err.Error(),
		)
		return err
	}
	pubCtx, cancel := context.WithTimeout(context.Background(), defaultPublishTimeout)
	defer cancel()
	if err := r.transport.PublishResult(pubCtx, replyTo, raw); err != nil {
		r.logger.Error("failed to publish result event",
			"job_id", event.JobID,
			"reply_to", replyTo,
			"error", err.Error(),
		)
		return err
	}
	return nil
}

func (r *Runner) ackDetached(msg *transport.Message) {
	ackCtx, cancel := context.WithTimeout(context.Background(), defaultAckTimeout)
	defer cancel()
	if err := r.transport.Ack(ackCtx, msg.Stream, r.cfg.Group, msg.ID); err != nil {
		r.logger.Error("failed to ack message",
			"stream", msg.Stream,
			"msg_id", msg.ID,
			"error", err.Error(),
		)
	}
}
