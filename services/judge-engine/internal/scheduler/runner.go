package scheduler

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/executor"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/transport"
)

const (
	DefaultSlots                = 4
	DefaultLeaseRenewInterval   = 15 * time.Second
	DefaultRecoveryInterval     = 15 * time.Second
	DefaultRecoveryMinIdle      = 45 * time.Second
	DefaultShutdownDrainTimeout = 20 * time.Second
	DefaultMaxDeliveries        = int64(3)

	defaultReadBlock           = 200 * time.Millisecond
	defaultGeneralPollInterval = 50 * time.Millisecond
	defaultErrorBackoff        = 250 * time.Millisecond
	defaultPublishTimeout      = 5 * time.Second
	defaultAckTimeout          = 5 * time.Second
	defaultLeaseRenewTimeout   = 5 * time.Second
	defaultRecoveryBatchSize   = int64(10)
	heartbeatRefreshPeriod     = 1 * time.Second
)

var allJobStreams = []string{
	contract.StreamJobsHigh,
	contract.StreamJobsNormal,
	contract.StreamJobsLow,
}

type Config struct {
	ConsumerName         string
	Group                string
	Slots                int
	ReadBlock            time.Duration
	GeneralPollInterval  time.Duration
	CustomRunTimeout     time.Duration
	SubmissionTimeout    time.Duration
	BatchRunTimeout      time.Duration
	LeaseRenewInterval   time.Duration
	RecoveryInterval     time.Duration
	RecoveryMinIdle      time.Duration
	RecoveryBatchSize    int64
	MaxDeliveries        int64
	ShutdownDrainTimeout time.Duration
	Hooks                Hooks
}

type msgKey struct {
	stream string
	id     string
}

type recoveredItem struct {
	msg       *transport.Message
	stopLease func()
}

type Runner struct {
	transport             transport.JobTransport
	executors             *executor.Registry
	logger                *slog.Logger
	cfg                   Config
	hooks                 Hooks
	lastHeartbeat         atomic.Int64
	lastRecoveryHeartbeat atomic.Int64

	lowSem      chan struct{}
	recovered   map[contract.Priority]chan recoveredItem
	wakeGeneral chan struct{}

	inFlightMu sync.Mutex
	inFlight   map[msgKey]struct{}
}

// LowLaneCap returns the maximum concurrent low-priority jobs for N slots:
// max(1, floor(N * 0.25)).
func LowLaneCap(slots int) int {
	cap := slots / 4
	if cap < 1 {
		return 1
	}
	return cap
}

func NewRunner(t transport.JobTransport, execs *executor.Registry, logger *slog.Logger, cfg Config) (*Runner, error) {
	if t == nil {
		return nil, errors.New("job transport is required")
	}
	if execs == nil {
		return nil, errors.New("executor registry is required")
	}
	if cfg.Slots < 2 {
		return nil, fmt.Errorf("slots must be >= 2 (got %d)", cfg.Slots)
	}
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
	if cfg.GeneralPollInterval <= 0 {
		if cfg.ReadBlock < defaultGeneralPollInterval {
			cfg.GeneralPollInterval = cfg.ReadBlock
		} else {
			cfg.GeneralPollInterval = defaultGeneralPollInterval
		}
	}
	if cfg.CustomRunTimeout <= 0 {
		cfg.CustomRunTimeout = contract.CustomRunHardTimeout
	}
	if cfg.SubmissionTimeout <= 0 {
		cfg.SubmissionTimeout = contract.SubmissionHardTimeout
	}
	if cfg.BatchRunTimeout <= 0 {
		cfg.BatchRunTimeout = contract.BatchRunHardTimeout
	}
	if cfg.LeaseRenewInterval <= 0 {
		cfg.LeaseRenewInterval = DefaultLeaseRenewInterval
	}
	if cfg.RecoveryInterval <= 0 {
		cfg.RecoveryInterval = DefaultRecoveryInterval
	}
	if cfg.RecoveryMinIdle <= 0 {
		cfg.RecoveryMinIdle = DefaultRecoveryMinIdle
	}
	if cfg.RecoveryBatchSize <= 0 {
		cfg.RecoveryBatchSize = defaultRecoveryBatchSize
	}
	if cfg.MaxDeliveries <= 0 {
		cfg.MaxDeliveries = DefaultMaxDeliveries
	}
	if cfg.ShutdownDrainTimeout <= 0 {
		cfg.ShutdownDrainTimeout = DefaultShutdownDrainTimeout
	}

	hooks := cfg.Hooks
	if hooks == nil {
		hooks = NopHooks{}
	}

	recBuf := int(cfg.RecoveryBatchSize)
	if cfg.Slots > recBuf {
		recBuf = cfg.Slots
	}

	return &Runner{
		transport: t,
		executors: execs,
		logger:    logger,
		cfg:       cfg,
		hooks:     hooks,
		lowSem:    make(chan struct{}, LowLaneCap(cfg.Slots)),
		recovered: map[contract.Priority]chan recoveredItem{
			contract.PriorityHigh:   make(chan recoveredItem, recBuf),
			contract.PriorityNormal: make(chan recoveredItem, recBuf),
			contract.PriorityLow:    make(chan recoveredItem, recBuf),
		},
		wakeGeneral: make(chan struct{}, 1),
		inFlight:    make(map[msgKey]struct{}),
	}, nil
}

func (r *Runner) LastHeartbeat() time.Time {
	ns := r.lastHeartbeat.Load()
	if ns == 0 {
		return time.Time{}
	}
	return time.Unix(0, ns)
}

func (r *Runner) LastRecoveryHeartbeat() time.Time {
	ns := r.lastRecoveryHeartbeat.Load()
	if ns == 0 {
		return time.Time{}
	}
	return time.Unix(0, ns)
}

func (r *Runner) touchHeartbeat() {
	r.lastHeartbeat.Store(time.Now().UnixNano())
}

func (r *Runner) touchRecoveryHeartbeat() {
	r.lastRecoveryHeartbeat.Store(time.Now().UnixNano())
}

func (r *Runner) Run(ctx context.Context) error {
	if err := r.transport.EnsureGroups(ctx, allJobStreams, r.cfg.Group); err != nil {
		return fmt.Errorf("ensure consumer groups: %w", err)
	}

	r.touchHeartbeat()
	r.logger.Info("priority slot scheduler started",
		"consumer", r.cfg.ConsumerName,
		"group", r.cfg.Group,
		"slots", r.cfg.Slots,
		"low_cap", cap(r.lowSem),
		"lease_renew_interval", r.cfg.LeaseRenewInterval.String(),
		"recovery_interval", r.cfg.RecoveryInterval.String(),
		"recovery_min_idle", r.cfg.RecoveryMinIdle.String(),
	)

	fetchCtx := ctx
	drainCtx, cancelDrain := context.WithCancel(context.Background())
	defer cancelDrain()

	workersDone := make(chan struct{})
	var drainWatcherWG sync.WaitGroup
	drainWatcherWG.Add(1)
	go func() {
		defer drainWatcherWG.Done()
		select {
		case <-workersDone:
			return
		case <-fetchCtx.Done():
		}
		r.logger.Info("scheduler draining in-flight jobs", "drain_timeout", r.cfg.ShutdownDrainTimeout.String())
		timer := time.NewTimer(r.cfg.ShutdownDrainTimeout)
		defer timer.Stop()
		select {
		case <-workersDone:
			return
		case <-timer.C:
			r.logger.Warn("scheduler drain timeout expired; cancelling remaining in-flight jobs")
			cancelDrain()
		}
	}()

	var recoveryWG sync.WaitGroup
	recoveryWG.Add(1)
	go func() {
		defer recoveryWG.Done()
		r.recoveryLoop(fetchCtx)
	}()

	var workerWG sync.WaitGroup
	// Slot 0 is the reserved fast slot exclusively reading judge:jobs:high.
	workerWG.Add(1)
	go func() {
		defer workerWG.Done()
		r.fastSlotLoop(fetchCtx, drainCtx)
	}()

	// Slots 1..N-1 are general slots polling strictly high -> normal -> low.
	for slot := 1; slot < r.cfg.Slots; slot++ {
		workerWG.Add(1)
		go func(slotID int) {
			defer workerWG.Done()
			r.generalSlotLoop(fetchCtx, drainCtx, slotID)
		}(slot)
	}

	recoveryWG.Wait()
	workerWG.Wait()
	close(workersDone)
	drainWatcherWG.Wait()

	// Release any buffered recovered messages that were never started before shutdown.
	// Their leases stop renewing so another worker's XAUTOCLAIM reclaims them.
	for _, ch := range r.recovered {
		for {
			select {
			case item := <-ch:
				if item.stopLease != nil {
					item.stopLease()
				}
				r.unmarkInFlight(item.msg.Stream, item.msg.ID)
			default:
				goto nextLane
			}
		}
	nextLane:
	}

	return nil
}

func (r *Runner) fastSlotLoop(fetchCtx, drainCtx context.Context) {
	for {
		if fetchCtx.Err() != nil {
			return
		}

		if item, ok := r.popRecovered(contract.PriorityHigh); ok {
			r.touchHeartbeat()
			r.executeMessage(drainCtx, item.msg, item.stopLease)
			r.unmarkInFlight(item.msg.Stream, item.msg.ID)
			r.touchHeartbeat()
			continue
		}

		msg, err := r.transport.ReadLane(fetchCtx, contract.StreamJobsHigh, r.cfg.Group, r.cfg.ConsumerName, r.cfg.ReadBlock)
		if err != nil {
			if fetchCtx.Err() != nil {
				return
			}
			r.logger.Error("failed to read job from high lane",
				"stream", contract.StreamJobsHigh,
				"error", err.Error(),
			)
			if !sleepCtx(fetchCtx, defaultErrorBackoff) {
				return
			}
			continue
		}

		r.touchHeartbeat()
		if msg == nil {
			continue
		}
		if msg.Stream == "" {
			msg.Stream = contract.StreamJobsHigh
		}
		if !r.markInFlight(msg.Stream, msg.ID) {
			continue
		}
		r.signalWakeGeneral()
		r.executeMessage(drainCtx, msg, nil)
		r.unmarkInFlight(msg.Stream, msg.ID)
		r.touchHeartbeat()
	}
}

func (r *Runner) generalSlotLoop(fetchCtx, drainCtx context.Context, _ int) {
	for {
		if fetchCtx.Err() != nil {
			return
		}

		msg, stopLease, releaseLow, err := r.pollGeneralLanes(fetchCtx)
		if err != nil {
			if fetchCtx.Err() != nil {
				return
			}
			r.logger.Error("failed to poll job lanes", "error", err.Error())
			if !sleepCtx(fetchCtx, defaultErrorBackoff) {
				return
			}
			continue
		}

		r.touchHeartbeat()
		if msg == nil {
			if !r.waitGeneralPoll(fetchCtx) {
				return
			}
			continue
		}

		r.executeMessage(drainCtx, msg, stopLease)
		r.unmarkInFlight(msg.Stream, msg.ID)
		if releaseLow != nil {
			releaseLow()
		}
		r.touchHeartbeat()
	}
}

// pollGeneralLanes checks high -> normal -> low (guarded by lowSem) strictly in
// priority order without blocking multi-stream XREADGROUP calls.
func (r *Runner) pollGeneralLanes(ctx context.Context) (*transport.Message, func(), func(), error) {
	// 1. High lane
	if item, ok := r.popRecovered(contract.PriorityHigh); ok {
		return item.msg, item.stopLease, nil, nil
	}
	msg, err := r.transport.ReadLane(ctx, contract.StreamJobsHigh, r.cfg.Group, r.cfg.ConsumerName, 0)
	if err != nil {
		return nil, nil, nil, err
	}
	if msg != nil {
		if msg.Stream == "" {
			msg.Stream = contract.StreamJobsHigh
		}
		if r.markInFlight(msg.Stream, msg.ID) {
			return msg, nil, nil, nil
		}
	}

	// 2. Normal lane
	if item, ok := r.popRecovered(contract.PriorityNormal); ok {
		return item.msg, item.stopLease, nil, nil
	}
	msg, err = r.transport.ReadLane(ctx, contract.StreamJobsNormal, r.cfg.Group, r.cfg.ConsumerName, 0)
	if err != nil {
		return nil, nil, nil, err
	}
	if msg != nil {
		if msg.Stream == "" {
			msg.Stream = contract.StreamJobsNormal
		}
		if r.markInFlight(msg.Stream, msg.ID) {
			return msg, nil, nil, nil
		}
	}

	// 3. Low lane (only if global low semaphore has capacity)
	select {
	case r.lowSem <- struct{}{}:
	default:
		return nil, nil, nil, nil
	}
	releaseLow := func() { <-r.lowSem }

	if item, ok := r.popRecovered(contract.PriorityLow); ok {
		return item.msg, item.stopLease, releaseLow, nil
	}
	msg, err = r.transport.ReadLane(ctx, contract.StreamJobsLow, r.cfg.Group, r.cfg.ConsumerName, 0)
	if err != nil {
		releaseLow()
		return nil, nil, nil, err
	}
	if msg == nil {
		releaseLow()
		return nil, nil, nil, nil
	}
	if msg.Stream == "" {
		msg.Stream = contract.StreamJobsLow
	}
	if !r.markInFlight(msg.Stream, msg.ID) {
		releaseLow()
		return nil, nil, nil, nil
	}
	return msg, nil, releaseLow, nil
}

func (r *Runner) waitGeneralPoll(ctx context.Context) bool {
	timer := time.NewTimer(r.cfg.GeneralPollInterval)
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return false
	case <-r.wakeGeneral:
		return ctx.Err() == nil
	case <-timer.C:
		return ctx.Err() == nil
	}
}

func (r *Runner) signalWakeGeneral() {
	select {
	case r.wakeGeneral <- struct{}{}:
	default:
	}
}

func (r *Runner) popRecovered(lane contract.Priority) (recoveredItem, bool) {
	select {
	case item := <-r.recovered[lane]:
		return item, true
	default:
		return recoveredItem{}, false
	}
}

func (r *Runner) recoveryLoop(ctx context.Context) {
	if ctx.Err() != nil {
		return
	}
	r.sweepRecovery(ctx)

	ticker := time.NewTicker(r.cfg.RecoveryInterval)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			r.sweepRecovery(ctx)
		}
	}
}

func (r *Runner) sweepRecovery(ctx context.Context) {
	allOK := true
	for _, stream := range allJobStreams {
		if ctx.Err() != nil {
			return
		}
		if !r.sweepStream(ctx, stream) {
			allOK = false
		}
	}
	if allOK && ctx.Err() == nil {
		r.touchRecoveryHeartbeat()
	}
}

func (r *Runner) sweepStream(ctx context.Context, stream string) bool {
	lane := laneForStream(stream)
	cursor := "0-0"

	for {
		if ctx.Err() != nil {
			return false
		}
		ch := r.recovered[lane]
		available := cap(ch) - len(ch)
		if available <= 0 {
			return true
		}
		count := r.cfg.RecoveryBatchSize
		if int64(available) < count {
			count = int64(available)
		}

		msgs, nextCursor, err := r.transport.AutoClaim(ctx, stream, r.cfg.Group, r.cfg.ConsumerName, r.cfg.RecoveryMinIdle, cursor, count)
		if err != nil {
			if ctx.Err() != nil {
				return false
			}
			r.logger.Error("failed to autoclaim idle messages",
				"stream", stream,
				"error", err.Error(),
			)
			return false
		}

		for _, msg := range msgs {
			if msg == nil {
				continue
			}
			if msg.Stream == "" {
				msg.Stream = stream
			}
			r.handleRecoveredMessage(ctx, msg, lane)
		}

		if nextCursor == "" || nextCursor == "0-0" || nextCursor == cursor {
			return true
		}
		cursor = nextCursor
	}
}

func (r *Runner) handleRecoveredMessage(ctx context.Context, msg *transport.Message, lane contract.Priority) {
	if r.isInFlight(msg.Stream, msg.ID) {
		return
	}

	deliveries, err := r.transport.PendingDeliveryCount(ctx, msg.Stream, r.cfg.Group, msg.ID)
	if err != nil {
		if ctx.Err() != nil {
			return
		}
		r.logger.Warn("failed to inspect pending delivery count for recovered message",
			"stream", msg.Stream,
			"msg_id", msg.ID,
			"error", err.Error(),
		)
		return
	}
	if deliveries == 0 {
		return
	}

	if deliveries > r.cfg.MaxDeliveries {
		r.moveToDLQ(msg, lane, deliveries)
		return
	}

	if !r.markInFlight(msg.Stream, msg.ID) {
		return
	}

	stopLease := r.startLeaseRenewer(msg, lane)
	item := recoveredItem{msg: msg, stopLease: stopLease}
	select {
	case r.recovered[lane] <- item:
		r.hooks.OnRecovered(lane)
		r.signalWakeGeneral()
		r.logger.Info("reclaimed idle message for re-execution",
			"stream", msg.Stream,
			"msg_id", msg.ID,
			"lane", string(lane),
			"delivery_count", deliveries,
		)
	default:
		stopLease()
		r.unmarkInFlight(msg.Stream, msg.ID)
	}
}

func (r *Runner) moveToDLQ(msg *transport.Message, lane contract.Priority, deliveries int64) {
	start := time.Now()
	meta := contract.ExtractReplyMeta(msg.Payload)
	reason := fmt.Sprintf("exceeded max deliveries (%d > %d)", deliveries, r.cfg.MaxDeliveries)
	logMeta := publishLogMeta{
		callerID: meta.CallerID,
		jobType:  meta.JobType,
		language: meta.Language,
		start:    start,
	}

	if meta.ReplyTo != "" {
		seMsg := fmt.Sprintf("job moved to dead-letter queue: %s", reason)
		if pubErr := r.publishEventDetached(meta.ReplyTo, contract.NewSystemErrorEvent(meta.JobID, seMsg), logMeta); pubErr != nil {
			r.logger.Error("leaving poison message unacked after terminal SE publish failure",
				"stream", msg.Stream,
				"msg_id", msg.ID,
				"job_id", meta.JobID,
				"caller_id", meta.CallerID,
				"job_type", string(meta.JobType),
				"language", string(meta.Language),
				"verdict", string(contract.VerdictSE),
				"latency_ms", time.Since(start).Milliseconds(),
				"reply_to", meta.ReplyTo,
				"delivery_count", deliveries,
				"error", pubErr.Error(),
			)
			return
		}
	}

	dlqCtx, cancel := context.WithTimeout(context.Background(), defaultPublishTimeout)
	defer cancel()

	err := r.transport.PublishDLQ(dlqCtx, transport.DLQRecord{
		Stream:        msg.Stream,
		MessageID:     msg.ID,
		JobID:         meta.JobID,
		DeliveryCount: deliveries,
		Reason:        reason,
		Timestamp:     time.Now().UTC(),
		RawPayload:    msg.Payload,
	})
	if err != nil {
		r.logger.Error("failed to append poison message to DLQ",
			"stream", msg.Stream,
			"msg_id", msg.ID,
			"job_id", meta.JobID,
			"caller_id", meta.CallerID,
			"job_type", string(meta.JobType),
			"language", string(meta.Language),
			"verdict", string(contract.VerdictSE),
			"latency_ms", time.Since(start).Milliseconds(),
			"delivery_count", deliveries,
			"error", err.Error(),
		)
		return
	}

	duration := time.Since(start)
	r.hooks.OnDLQ(lane)
	r.hooks.OnJobCompleted(lane, meta.JobType, meta.Language, contract.VerdictSE, duration)

	r.logger.Warn("moved poison message to DLQ",
		"stream", msg.Stream,
		"msg_id", msg.ID,
		"lane", string(lane),
		"job_id", meta.JobID,
		"caller_id", meta.CallerID,
		"job_type", string(meta.JobType),
		"language", string(meta.Language),
		"verdict", string(contract.VerdictSE),
		"latency_ms", duration.Milliseconds(),
		"delivery_count", deliveries,
		"reason", reason,
	)
	r.ackDetached(msg)
}

func (r *Runner) startLeaseRenewer(msg *transport.Message, lane contract.Priority) func() {
	leaseCtx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})

	go func() {
		defer close(done)
		ticker := time.NewTicker(r.cfg.LeaseRenewInterval)
		defer ticker.Stop()

		for {
			select {
			case <-leaseCtx.Done():
				return
			case <-ticker.C:
				timeout := defaultLeaseRenewTimeout
				if r.cfg.LeaseRenewInterval < timeout {
					timeout = r.cfg.LeaseRenewInterval
				}
				if timeout < 100*time.Millisecond {
					timeout = 100 * time.Millisecond
				}
				callCtx, callCancel := context.WithTimeout(leaseCtx, timeout)
				err := r.transport.RenewLease(callCtx, msg.Stream, r.cfg.Group, r.cfg.ConsumerName, msg.ID)
				callCancel()
				if err != nil {
					if leaseCtx.Err() != nil {
						return
					}
					r.logger.Warn("failed to renew message lease",
						"stream", msg.Stream,
						"msg_id", msg.ID,
						"error", err.Error(),
					)
					continue
				}
				r.hooks.OnLeaseRenewed(lane)
			}
		}
	}()

	var once sync.Once
	return func() {
		once.Do(func() {
			cancel()
			<-done
		})
	}
}

func (r *Runner) executeMessage(drainCtx context.Context, msg *transport.Message, existingStopLease func()) {
	start := time.Now()
	lane := laneForStream(msg.Stream)

	r.hooks.OnSlotActive(lane, 1)
	defer r.hooks.OnSlotActive(lane, -1)

	stopLease := existingStopLease
	if stopLease == nil {
		stopLease = r.startLeaseRenewer(msg, lane)
	}
	defer stopLease()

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
		logMeta := publishLogMeta{
			callerID: meta.CallerID,
			jobType:  meta.JobType,
			language: meta.Language,
			start:    start,
		}
		if meta.ReplyTo != "" {
			if pubErr := r.publishEventDetached(meta.ReplyTo, contract.NewSystemErrorEvent(meta.JobID, err.Error()), logMeta); pubErr != nil {
				r.logger.Warn("leaving malformed job envelope unacked after publish failure",
					"job_id", meta.JobID,
					"caller_id", meta.CallerID,
					"job_type", string(meta.JobType),
					"language", string(meta.Language),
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
			"language", string(meta.Language),
			"verdict", string(contract.VerdictSE),
			"latency_ms", time.Since(start).Milliseconds(),
			"error", err.Error(),
		)
		r.hooks.OnJobCompleted(lane, meta.JobType, meta.Language, contract.VerdictSE, time.Since(start))
		stopLease()
		r.ackDetached(msg)
		return
	}

	payloadLang := extractPayloadLanguage(env.Payload)

	exec, ok := r.executors.Lookup(env.JobType)
	if !ok {
		errMsg := fmt.Sprintf("unsupported job_type %q", env.JobType)
		logMeta := publishLogMeta{
			callerID: env.CallerID,
			jobType:  env.JobType,
			language: payloadLang,
			start:    start,
		}
		if pubErr := r.publishEventDetached(env.ReplyTo, contract.NewSystemErrorEvent(env.JobID, errMsg), logMeta); pubErr != nil {
			r.logger.Warn("leaving unsupported job unacked after publish failure",
				"job_id", env.JobID,
				"caller_id", env.CallerID,
				"job_type", string(env.JobType),
				"language", string(payloadLang),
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
			"language", string(payloadLang),
			"verdict", string(contract.VerdictSE),
			"latency_ms", time.Since(start).Milliseconds(),
			"error", errMsg,
		)
		r.hooks.OnJobCompleted(lane, env.JobType, payloadLang, contract.VerdictSE, time.Since(start))
		stopLease()
		r.ackDetached(msg)
		return
	}

	deadline := r.hardTimeoutFor(env.JobType)
	jobCtx, cancel := context.WithTimeout(drainCtx, deadline)
	defer cancel()

	var emittedFinal atomic.Bool
	var lastSeq atomic.Int64
	emit := func(_ context.Context, event contract.ResultEvent) error {
		if err := r.publishEventDetached(env.ReplyTo, event, publishLogMeta{
			callerID: env.CallerID,
			jobType:  env.JobType,
			language: payloadLang,
			start:    start,
		}); err != nil {
			return err
		}
		if int64(event.Seq) > lastSeq.Load() {
			lastSeq.Store(int64(event.Seq))
		}
		if event.IsFinal {
			emittedFinal.Store(true)
		}
		return nil
	}

	outcome, execErr := exec.Execute(jobCtx, env, emit)
	if outcome.Language == "" {
		outcome.Language = payloadLang
	}
	if execErr != nil {
		// If the drain timeout cancelled this job before finalization, leave it
		// unacknowledged so XAUTOCLAIM can recover it.
		if drainCtx.Err() != nil && !emittedFinal.Load() {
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
			fallback := contract.NewSystemErrorEvent(env.JobID, errMsg)
			fallback.Seq = int(lastSeq.Load()) + 1
			logMeta := publishLogMeta{
				callerID: env.CallerID,
				jobType:  env.JobType,
				language: outcome.Language,
				start:    start,
			}
			if pubErr := r.publishEventDetached(env.ReplyTo, fallback, logMeta); pubErr != nil {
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
		fallback := contract.NewSystemErrorEvent(env.JobID, "executor completed without final event")
		fallback.Seq = int(lastSeq.Load()) + 1
		logMeta := publishLogMeta{
			callerID: env.CallerID,
			jobType:  env.JobType,
			language: outcome.Language,
			start:    start,
		}
		if pubErr := r.publishEventDetached(env.ReplyTo, fallback, logMeta); pubErr != nil {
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

	duration := time.Since(start)
	r.logger.Info("job completed",
		"job_id", env.JobID,
		"caller_id", env.CallerID,
		"job_type", string(env.JobType),
		"lane", string(lane),
		"language", string(outcome.Language),
		"verdict", string(outcome.Verdict),
		"latency_ms", duration.Milliseconds(),
	)
	r.hooks.OnJobCompleted(lane, env.JobType, outcome.Language, outcome.Verdict, duration)
	stopLease()
	r.ackDetached(msg)
}

func (r *Runner) hardTimeoutFor(jobType contract.JobType) time.Duration {
	switch jobType {
	case contract.JobTypeCustomRun:
		return r.cfg.CustomRunTimeout
	case contract.JobTypeSubmission:
		return r.cfg.SubmissionTimeout
	case contract.JobTypeBatchRun:
		return r.cfg.BatchRunTimeout
	default:
		return r.cfg.CustomRunTimeout
	}
}

type publishLogMeta struct {
	callerID string
	jobType  contract.JobType
	language contract.LanguageID
	start    time.Time
}

func extractPayloadLanguage(raw json.RawMessage) contract.LanguageID {
	var meta struct {
		Language string `json:"language"`
	}
	if err := json.Unmarshal(raw, &meta); err != nil {
		return ""
	}
	langID := contract.LanguageID(strings.TrimSpace(meta.Language))
	if !langID.Valid() {
		return ""
	}
	return langID
}

func (r *Runner) publishEventDetached(replyTo string, event contract.ResultEvent, logMeta publishLogMeta) error {
	verdict := event.Verdict
	if verdict == "" && event.Case != nil {
		verdict = event.Case.Verdict
	}
	raw, err := json.Marshal(event)
	if err != nil {
		r.logger.Error("failed to marshal result event",
			"job_id", event.JobID,
			"caller_id", logMeta.callerID,
			"job_type", string(logMeta.jobType),
			"language", string(logMeta.language),
			"verdict", string(verdict),
			"latency_ms", time.Since(logMeta.start).Milliseconds(),
			"error", err.Error(),
		)
		return err
	}
	pubCtx, cancel := context.WithTimeout(context.Background(), defaultPublishTimeout)
	defer cancel()
	if err := r.transport.PublishResult(pubCtx, replyTo, raw); err != nil {
		r.logger.Error("failed to publish result event",
			"job_id", event.JobID,
			"caller_id", logMeta.callerID,
			"job_type", string(logMeta.jobType),
			"language", string(logMeta.language),
			"verdict", string(verdict),
			"latency_ms", time.Since(logMeta.start).Milliseconds(),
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

func (r *Runner) markInFlight(stream, id string) bool {
	r.inFlightMu.Lock()
	defer r.inFlightMu.Unlock()
	k := msgKey{stream: stream, id: id}
	if _, exists := r.inFlight[k]; exists {
		return false
	}
	r.inFlight[k] = struct{}{}
	return true
}

func (r *Runner) isInFlight(stream, id string) bool {
	r.inFlightMu.Lock()
	defer r.inFlightMu.Unlock()
	_, exists := r.inFlight[msgKey{stream: stream, id: id}]
	return exists
}

func (r *Runner) unmarkInFlight(stream, id string) {
	r.inFlightMu.Lock()
	defer r.inFlightMu.Unlock()
	delete(r.inFlight, msgKey{stream: stream, id: id})
}

func laneForStream(stream string) contract.Priority {
	switch stream {
	case contract.StreamJobsHigh:
		return contract.PriorityHigh
	case contract.StreamJobsNormal:
		return contract.PriorityNormal
	case contract.StreamJobsLow:
		return contract.PriorityLow
	default:
		return contract.PriorityNormal
	}
}

func sleepCtx(ctx context.Context, d time.Duration) bool {
	timer := time.NewTimer(d)
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return false
	case <-timer.C:
		return true
	}
}
