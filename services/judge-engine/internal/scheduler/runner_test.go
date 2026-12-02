package scheduler_test

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	dto "github.com/prometheus/client_model/go"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/executor"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/obs"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/scheduler"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/transport"
)

type publishedMsg struct {
	replyTo string
	payload []byte
}

type fakeTransport struct {
	mu           sync.Mutex
	groups       []string
	queue        []*transport.Message
	published    []publishedMsg
	publishErr   error
	publishCalls int
	onPublish    func(call int)
	acked        []string
	onAck        func()
}

func (f *fakeTransport) EnsureGroups(_ context.Context, streams []string, _ string) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.groups = append(f.groups, streams...)
	return nil
}

func (f *fakeTransport) ReadLane(ctx context.Context, stream string, _, _ string, block time.Duration) (*transport.Message, error) {
	f.mu.Lock()
	for i, m := range f.queue {
		if m.Stream == stream {
			f.queue = append(f.queue[:i], f.queue[i+1:]...)
			f.mu.Unlock()
			return m, nil
		}
	}
	f.mu.Unlock()

	if block <= 0 {
		return nil, nil
	}

	select {
	case <-ctx.Done():
		return nil, ctx.Err()
	case <-time.After(block):
		return nil, nil
	}
}

func (f *fakeTransport) PublishResult(_ context.Context, replyTo string, payload []byte) error {
	f.mu.Lock()
	f.publishCalls++
	call := f.publishCalls
	err := f.publishErr
	cb := f.onPublish
	if err == nil {
		f.published = append(f.published, publishedMsg{replyTo: replyTo, payload: append([]byte(nil), payload...)})
	}
	f.mu.Unlock()
	if cb != nil {
		cb(call)
	}
	return err
}

func (f *fakeTransport) Ack(_ context.Context, _, _, msgID string) error {
	f.mu.Lock()
	f.acked = append(f.acked, msgID)
	cb := f.onAck
	f.mu.Unlock()
	if cb != nil {
		cb()
	}
	return nil
}

func (f *fakeTransport) RenewLease(context.Context, string, string, string, string) error {
	return nil
}

func (f *fakeTransport) AutoClaim(context.Context, string, string, string, time.Duration, string, int64) ([]*transport.Message, string, error) {
	return nil, "0-0", nil
}

func (f *fakeTransport) PendingDeliveryCount(context.Context, string, string, string) (int64, error) {
	return 1, nil
}

func (f *fakeTransport) PublishDLQ(context.Context, transport.DLQRecord) error {
	return nil
}

func (f *fakeTransport) Ping(context.Context) error { return nil }

type slowExecutor struct{}

func (slowExecutor) Execute(ctx context.Context, _ contract.JobEnvelope, _ executor.EventSink) (executor.Outcome, error) {
	<-ctx.Done()
	return executor.Outcome{Verdict: contract.VerdictSE, Language: contract.LangCPP17}, ctx.Err()
}

func TestRunner_MalformedEnvelopeAndTimeoutEmitSEAndAck(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	ackedCount := 0
	var ackMu sync.Mutex
	tr := &fakeTransport{
		queue: []*transport.Message{
			{
				Stream:  contract.StreamJobsHigh,
				ID:      "1-0",
				Payload: []byte(`{"schema_version":"9.9","job_id":"bad-1","reply_to":"judge:results:test"}`),
			},
			{
				Stream:  contract.StreamJobsHigh,
				ID:      "2-0",
				Payload: []byte(`{"schema_version":"1.0","job_id":"slow-1","job_type":"custom_run","reply_to":"judge:results:test","payload":{}}`),
			},
		},
		onAck: func() {
			ackMu.Lock()
			ackedCount++
			done := ackedCount == 2
			ackMu.Unlock()
			if done {
				cancel()
			}
		},
	}

	reg := executor.NewRegistry()
	reg.Register(contract.JobTypeCustomRun, slowExecutor{})

	runner, err := scheduler.NewRunner(tr, reg, slog.New(slog.NewTextHandler(io.Discard, nil)), scheduler.Config{
		ConsumerName:     "test-worker",
		Slots:            2,
		ReadBlock:        20 * time.Millisecond,
		CustomRunTimeout: 60 * time.Millisecond,
	})
	if err != nil {
		t.Fatalf("NewRunner error: %v", err)
	}

	if err := runner.Run(ctx); err != nil {
		t.Fatalf("runner.Run error: %v", err)
	}

	if runner.LastHeartbeat().IsZero() {
		t.Fatalf("expected non-zero heartbeat")
	}
	if runner.LastRecoveryHeartbeat().IsZero() {
		t.Fatalf("expected non-zero recovery heartbeat")
	}

	tr.mu.Lock()
	defer tr.mu.Unlock()
	if len(tr.groups) != 3 {
		t.Fatalf("expected 3 streams ensured, got %v", tr.groups)
	}
	if len(tr.acked) != 2 {
		t.Fatalf("expected 2 acked messages, got %v", tr.acked)
	}
	if len(tr.published) != 2 {
		t.Fatalf("expected 2 published SE events, got %d", len(tr.published))
	}

	gotByID := make(map[string]contract.ResultEvent, len(tr.published))
	for i, pm := range tr.published {
		var ev contract.ResultEvent
		if err := json.Unmarshal(pm.payload, &ev); err != nil {
			t.Fatalf("event %d invalid JSON: %v", i, err)
		}
		gotByID[ev.JobID] = ev
	}
	for _, wantID := range []string{"bad-1", "slow-1"} {
		ev, ok := gotByID[wantID]
		if !ok {
			t.Fatalf("missing SE event for %q (got %+v)", wantID, gotByID)
		}
		if ev.Verdict != contract.VerdictSE || !ev.IsFinal || ev.Seq != 1 {
			t.Fatalf("event for %q unexpected: %+v", wantID, ev)
		}
	}
}

type emittingExecutor struct{}

func (emittingExecutor) Execute(ctx context.Context, env contract.JobEnvelope, emit executor.EventSink) (executor.Outcome, error) {
	ev := contract.ResultEvent{
		SchemaVersion: contract.SchemaVersionV1,
		JobID:         env.JobID,
		Seq:           1,
		EventType:     contract.EventTypeFinished,
		IsFinal:       true,
		Verdict:       contract.VerdictAC,
	}
	if err := emit(ctx, ev); err != nil {
		return executor.Outcome{Verdict: contract.VerdictAC, Language: contract.LangCPP17}, err
	}
	return executor.Outcome{Verdict: contract.VerdictAC, Language: contract.LangCPP17}, nil
}

type silentExecutor struct{}

func (silentExecutor) Execute(_ context.Context, _ contract.JobEnvelope, _ executor.EventSink) (executor.Outcome, error) {
	return executor.Outcome{Verdict: contract.VerdictAC, Language: contract.LangCPP17}, nil
}

func TestRunner_DoesNotAckWhenPublishResultFails(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	// 4 messages:
	// 1. malformed envelope with reply_to -> 1 publish attempt (SE)
	// 2. unsupported job_type (batch_run not registered) -> 1 publish attempt (SE)
	// 3. custom_run emitting AC -> 2 publish attempts (primary AC + fallback SE)
	// 4. submission completing without final event -> 1 publish attempt (fallback SE)
	// Total expected PublishResult attempts: 5.
	tr := &fakeTransport{
		publishErr: errors.New("WRONGTYPE Operation against a key holding the wrong kind of value"),
		queue: []*transport.Message{
			{
				Stream:  contract.StreamJobsHigh,
				ID:      "10-0",
				Payload: []byte(`{"schema_version":"9.9","job_id":"bad-pub","reply_to":"judge:results:badkey"}`),
			},
			{
				Stream:  contract.StreamJobsHigh,
				ID:      "11-0",
				Payload: []byte(`{"schema_version":"1.0","job_id":"unsup-pub","job_type":"batch_run","reply_to":"judge:results:badkey","payload":{}}`),
			},
			{
				Stream:  contract.StreamJobsHigh,
				ID:      "12-0",
				Payload: []byte(`{"schema_version":"1.0","job_id":"exec-pub","job_type":"custom_run","reply_to":"judge:results:badkey","payload":{}}`),
			},
			{
				Stream:  contract.StreamJobsHigh,
				ID:      "13-0",
				Payload: []byte(`{"schema_version":"1.0","job_id":"silent-pub","job_type":"submission","reply_to":"judge:results:badkey","payload":{}}`),
			},
		},
		onPublish: func(call int) {
			if call == 5 {
				cancel()
			}
		},
	}

	reg := executor.NewRegistry()
	reg.Register(contract.JobTypeCustomRun, emittingExecutor{})
	reg.Register(contract.JobTypeSubmission, silentExecutor{})

	runner, err := scheduler.NewRunner(tr, reg, slog.New(slog.NewTextHandler(io.Discard, nil)), scheduler.Config{
		ConsumerName:     "test-worker",
		Slots:            2,
		ReadBlock:        20 * time.Millisecond,
		CustomRunTimeout: 100 * time.Millisecond,
	})
	if err != nil {
		t.Fatalf("NewRunner error: %v", err)
	}

	if err := runner.Run(ctx); err != nil {
		t.Fatalf("runner.Run error: %v", err)
	}

	tr.mu.Lock()
	defer tr.mu.Unlock()
	if tr.publishCalls != 5 {
		t.Fatalf("expected 5 PublishResult attempts (including fallback SE), got %d", tr.publishCalls)
	}
	if len(tr.acked) != 0 {
		t.Fatalf("expected 0 acked messages when PublishResult fails, got %v", tr.acked)
	}
}

type laneTransport struct {
	mu        sync.Mutex
	lanes     map[string][]*transport.Message
	published []publishedMsg
	acked     []string
	onAck     func()
}

func (l *laneTransport) EnsureGroups(_ context.Context, _ []string, _ string) error { return nil }

func (l *laneTransport) ReadLane(ctx context.Context, stream, _, _ string, block time.Duration) (*transport.Message, error) {
	l.mu.Lock()
	if q := l.lanes[stream]; len(q) > 0 {
		m := q[0]
		l.lanes[stream] = q[1:]
		l.mu.Unlock()
		return m, nil
	}
	l.mu.Unlock()
	if block < 0 {
		return nil, nil
	}
	select {
	case <-ctx.Done():
		return nil, ctx.Err()
	case <-time.After(block):
		return nil, nil
	}
}

func (l *laneTransport) PublishResult(_ context.Context, replyTo string, payload []byte) error {
	l.mu.Lock()
	l.published = append(l.published, publishedMsg{replyTo: replyTo, payload: append([]byte(nil), payload...)})
	l.mu.Unlock()
	return nil
}

func (l *laneTransport) Ack(_ context.Context, _, _, msgID string) error {
	l.mu.Lock()
	l.acked = append(l.acked, msgID)
	cb := l.onAck
	l.mu.Unlock()
	if cb != nil {
		cb()
	}
	return nil
}

func (l *laneTransport) RenewLease(context.Context, string, string, string, string) error {
	return nil
}

func (l *laneTransport) AutoClaim(context.Context, string, string, string, time.Duration, string, int64) ([]*transport.Message, string, error) {
	return nil, "0-0", nil
}

func (l *laneTransport) PendingDeliveryCount(context.Context, string, string, string) (int64, error) {
	return 1, nil
}

func (l *laneTransport) PublishDLQ(context.Context, transport.DLQRecord) error {
	return nil
}

func (l *laneTransport) Ping(context.Context) error { return nil }

func TestRunner_PollsHighAndNormalAndAppliesSubmissionTimeout(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	var ackCount int
	var mu sync.Mutex
	tr := &laneTransport{
		lanes: map[string][]*transport.Message{
			contract.StreamJobsHigh: {
				{
					Stream:  contract.StreamJobsHigh,
					ID:      "h-1",
					Payload: []byte(`{"schema_version":"1.0","job_id":"high-1","job_type":"custom_run","reply_to":"r:h","payload":{}}`),
				},
			},
			contract.StreamJobsNormal: {
				{
					Stream:  contract.StreamJobsNormal,
					ID:      "n-1",
					Payload: []byte(`{"schema_version":"1.0","job_id":"norm-1","job_type":"submission","reply_to":"r:n","payload":{}}`),
				},
			},
		},
		onAck: func() {
			mu.Lock()
			ackCount++
			done := ackCount == 2
			mu.Unlock()
			if done {
				cancel()
			}
		},
	}

	reg := executor.NewRegistry()
	reg.Register(contract.JobTypeCustomRun, emittingExecutor{})
	reg.Register(contract.JobTypeSubmission, slowExecutor{})

	runner, err := scheduler.NewRunner(tr, reg, slog.New(slog.NewTextHandler(io.Discard, nil)), scheduler.Config{
		ConsumerName:      "test-worker",
		Slots:             2,
		ReadBlock:         20 * time.Millisecond,
		CustomRunTimeout:  200 * time.Millisecond,
		SubmissionTimeout: 50 * time.Millisecond,
	})
	if err != nil {
		t.Fatalf("NewRunner error: %v", err)
	}

	if err := runner.Run(ctx); err != nil {
		t.Fatalf("runner.Run error: %v", err)
	}

	tr.mu.Lock()
	defer tr.mu.Unlock()
	if len(tr.acked) != 2 {
		t.Fatalf("expected 2 acked messages, got %v", tr.acked)
	}
	ackedSet := map[string]bool{}
	for _, id := range tr.acked {
		ackedSet[id] = true
	}
	if !ackedSet["h-1"] || !ackedSet["n-1"] {
		t.Fatalf("expected h-1 and n-1 acked, got %v", tr.acked)
	}
	if len(tr.published) != 2 {
		t.Fatalf("expected 2 published events, got %d", len(tr.published))
	}
	var foundSub bool
	for _, p := range tr.published {
		if p.replyTo != "r:n" {
			continue
		}
		var evSub contract.ResultEvent
		if err := json.Unmarshal(p.payload, &evSub); err != nil {
			t.Fatalf("unmarshal submission event: %v", err)
		}
		if evSub.JobID != "norm-1" || evSub.Verdict != contract.VerdictSE || !evSub.IsFinal {
			t.Fatalf("expected timed-out submission SE event, got %+v", evSub)
		}
		foundSub = true
	}
	if !foundSub {
		t.Fatalf("expected published event on r:n, got %+v", tr.published)
	}
}

func TestRunner_JobLogsSchemaAndSourceCodeRedaction(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	const canary = "RUNNER_SOURCE_CANARY_NEVER_LOG"
	var logBuf bytes.Buffer
	var logMu sync.Mutex
	safeWriter := &lockedBuffer{mu: &logMu, buf: &logBuf}
	logger := obs.NewLogger(safeWriter, obs.ParseLogLevel("info"), obs.NewRedactor("redis-secret", "sandbox-secret"))

	tr := newMockTransport()
	goodRaw, _ := json.Marshal(contract.JobEnvelope{
		SchemaVersion: contract.SchemaVersionV1,
		JobID:         "log-good-1",
		CallerID:      "caller-a",
		JobType:       contract.JobTypeCustomRun,
		Priority:      contract.PriorityHigh,
		ReplyTo:       "judge:results:log-good-1",
		Payload:       json.RawMessage(`{"language":"cpp17","source_code":"` + canary + `"}`),
	})
	tr.enqueueRaw(contract.StreamJobsHigh, "1-0", goodRaw)

	badRaw := []byte(`{"schema_version":"9.9","job_id":"log-bad-1","caller_id":"caller-b","job_type":"custom_run","reply_to":"judge:results:log-bad-1","payload":{"language":"python3","source_code":"` + canary + `"}}`)
	tr.enqueueRaw(contract.StreamJobsHigh, "2-0", badRaw)

	dlqRaw := []byte(`{"schema_version":"1.0","job_id":"log-dlq-1","caller_id":"caller-c","job_type":"submission","reply_to":"judge:results:log-dlq-1","payload":{"language":"java21","source_code":"` + canary + `"}}`)
	tr.addAutoClaim(contract.StreamJobsNormal, "3-0", 4, dlqRaw)

	var ackMu sync.Mutex
	acks := 0
	tr.onAck = func(_, _ string) {
		ackMu.Lock()
		acks++
		done := acks == 3
		ackMu.Unlock()
		if done {
			cancel()
		}
	}

	reg := executor.NewRegistry()
	reg.Register(contract.JobTypeCustomRun, emittingExecutor{})

	runner, err := scheduler.NewRunner(tr, reg, logger, scheduler.Config{
		Slots:               2,
		ReadBlock:           10 * time.Millisecond,
		GeneralPollInterval: 5 * time.Millisecond,
		RecoveryInterval:    15 * time.Millisecond,
		RecoveryMinIdle:     10 * time.Millisecond,
		MaxDeliveries:       3,
	})
	if err != nil {
		t.Fatalf("NewRunner: %v", err)
	}
	if err := runner.Run(ctx); err != nil {
		t.Fatalf("Run: %v", err)
	}

	logMu.Lock()
	rawLogs := logBuf.String()
	logMu.Unlock()

	if strings.Contains(rawLogs, canary) {
		t.Fatalf("source_code canary leaked into scheduler logs: %s", rawLogs)
	}

	requiredJobKeys := []string{"ts", "level", "service", "job_id", "caller_id", "job_type", "language", "verdict", "latency_ms", "msg"}
	seenJobs := map[string]bool{}
	for _, line := range strings.Split(strings.TrimSpace(rawLogs), "\n") {
		if line == "" {
			continue
		}
		var obj map[string]any
		if err := json.Unmarshal([]byte(line), &obj); err != nil {
			t.Fatalf("invalid JSON log line %q: %v", line, err)
		}
		if jid, ok := obj["job_id"].(string); ok {
			seenJobs[jid] = true
			for _, k := range requiredJobKeys {
				if _, exists := obj[k]; !exists {
					t.Fatalf("job log for %q missing required key %q: %s", jid, k, line)
				}
			}
		}
	}
	for _, want := range []string{"log-good-1", "log-bad-1", "log-dlq-1"} {
		if !seenJobs[want] {
			t.Fatalf("missing job log entry for %q in logs:\n%s", want, rawLogs)
		}
	}
}

type lockedBuffer struct {
	mu  *sync.Mutex
	buf *bytes.Buffer
}

func (w *lockedBuffer) Write(p []byte) (int, error) {
	w.mu.Lock()
	defer w.mu.Unlock()
	return w.buf.Write(p)
}

type completedJobRecord struct {
	lane     contract.Priority
	jobType  contract.JobType
	language contract.LanguageID
	verdict  contract.Verdict
	duration time.Duration
}

type dlqMetricsSpyHooks struct {
	scheduler.NopHooks
	metrics   *obs.Metrics
	mu        sync.Mutex
	dlqLanes  []contract.Priority
	completed []completedJobRecord
}

func (h *dlqMetricsSpyHooks) OnDLQ(lane contract.Priority) {
	h.mu.Lock()
	h.dlqLanes = append(h.dlqLanes, lane)
	h.mu.Unlock()
	if h.metrics != nil {
		h.metrics.OnDLQ(lane)
	}
}

func (h *dlqMetricsSpyHooks) OnJobCompleted(
	lane contract.Priority,
	jobType contract.JobType,
	language contract.LanguageID,
	verdict contract.Verdict,
	duration time.Duration,
) {
	h.mu.Lock()
	h.completed = append(h.completed, completedJobRecord{
		lane:     lane,
		jobType:  jobType,
		language: language,
		verdict:  verdict,
		duration: duration,
	})
	h.mu.Unlock()
	if h.metrics != nil {
		h.metrics.OnJobCompleted(lane, jobType, language, verdict, duration)
	}
}

func TestRunner_MoveToDLQRecordsJobCompletedSE(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()

	metrics := obs.NewMetrics()
	hooks := &dlqMetricsSpyHooks{metrics: metrics}

	tr := newMockTransport()
	parseableRaw := []byte(`{"schema_version":"1.0","job_id":"dlq-se-1","caller_id":"caller-dlq","job_type":"submission","reply_to":"judge:results:dlq-se-1","payload":{"language":"java21"}}`)
	tr.addAutoClaim(contract.StreamJobsNormal, "10-0", 4, parseableRaw)
	tr.addAutoClaim(contract.StreamJobsLow, "11-0", 5, []byte("{not-json"))

	var acks atomic.Int32
	tr.onAck = func(_, _ string) {
		if acks.Add(1) == 2 {
			cancel()
		}
	}

	runner, err := scheduler.NewRunner(tr, executor.NewRegistry(), slog.New(slog.NewTextHandler(io.Discard, nil)), scheduler.Config{
		Slots:               2,
		ReadBlock:           10 * time.Millisecond,
		GeneralPollInterval: 5 * time.Millisecond,
		RecoveryInterval:    15 * time.Millisecond,
		RecoveryMinIdle:     10 * time.Millisecond,
		MaxDeliveries:       3,
		Hooks:               hooks,
	})
	if err != nil {
		t.Fatalf("NewRunner: %v", err)
	}
	if err := runner.Run(ctx); err != nil {
		t.Fatalf("Run: %v", err)
	}

	hooks.mu.Lock()
	gotDLQ := append([]contract.Priority(nil), hooks.dlqLanes...)
	gotCompleted := append([]completedJobRecord(nil), hooks.completed...)
	hooks.mu.Unlock()

	if len(gotDLQ) != 2 {
		t.Fatalf("expected 2 OnDLQ calls, got %v", gotDLQ)
	}
	if len(gotCompleted) != 2 {
		t.Fatalf("expected 2 OnJobCompleted calls for DLQ moves, got %+v", gotCompleted)
	}

	var foundParsed, foundUnknown bool
	for _, rec := range gotCompleted {
		if rec.verdict != contract.VerdictSE {
			t.Fatalf("DLQ OnJobCompleted verdict = %q, want SE (%+v)", rec.verdict, rec)
		}
		if rec.duration < 0 {
			t.Fatalf("DLQ OnJobCompleted duration = %v, want >= 0", rec.duration)
		}
		if rec.lane == contract.PriorityNormal && rec.jobType == contract.JobTypeSubmission && rec.language == contract.LangJava21 {
			foundParsed = true
		}
		if rec.lane == contract.PriorityLow && rec.jobType == "" && rec.language == "" {
			foundUnknown = true
		}
	}
	if !foundParsed || !foundUnknown {
		t.Fatalf("unexpected DLQ OnJobCompleted records: %+v", gotCompleted)
	}

	fams, err := metrics.Registry().Gather()
	if err != nil {
		t.Fatalf("Gather metrics: %v", err)
	}
	counterValue := func(metricName string, want map[string]string) float64 {
		for _, fam := range fams {
			if fam.GetName() != metricName {
				continue
			}
			for _, m := range fam.GetMetric() {
				if labelsMatch(m.GetLabel(), want) {
					return m.GetCounter().GetValue()
				}
			}
		}
		return -1
	}

	if v := counterValue("judge_engine_jobs_total", map[string]string{
		"job_type": "submission",
		"language": "java21",
		"verdict":  "SE",
	}); v != 1 {
		t.Fatalf("judge_engine_jobs_total{submission,java21,SE} = %v, want 1", v)
	}
	if v := counterValue("judge_engine_jobs_total", map[string]string{
		"job_type": "unknown",
		"language": "unknown",
		"verdict":  "SE",
	}); v != 1 {
		t.Fatalf("judge_engine_jobs_total{unknown,unknown,SE} = %v, want 1", v)
	}
}

func labelsMatch(got []*dto.LabelPair, want map[string]string) bool {
	if len(got) != len(want) {
		return false
	}
	for _, lp := range got {
		if want[lp.GetName()] != lp.GetValue() {
			return false
		}
	}
	return true
}

func TestRunner_PublishFailureLogsContainAllRequiredFields(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()

	var logBuf bytes.Buffer
	var logMu sync.Mutex
	logger := obs.NewLogger(&lockedBuffer{mu: &logMu, buf: &logBuf}, obs.ParseLogLevel("info"), nil)

	tr := newMockTransport()
	var publishCalls atomic.Int32
	tr.publishResultFn = func(_ context.Context, _ string, _ []byte) error {
		if publishCalls.Add(1) == 4 {
			cancel()
		}
		return errors.New("redis publish failure")
	}

	// 1. Primary emit + fallback SE publish failure (2 publish calls)
	execRaw, _ := json.Marshal(contract.JobEnvelope{
		SchemaVersion: contract.SchemaVersionV1,
		JobID:         "pubfail-exec-1",
		CallerID:      "caller-exec",
		JobType:       contract.JobTypeCustomRun,
		Priority:      contract.PriorityHigh,
		ReplyTo:       "judge:results:pubfail-exec-1",
		Payload:       json.RawMessage(`{"language":"cpp17"}`),
	})
	tr.enqueueRaw(contract.StreamJobsHigh, "1-0", execRaw)

	// 2. Malformed envelope SE publish failure (1 publish call)
	malRaw := []byte(`{"schema_version":"9.9","job_id":"pubfail-mal-1","caller_id":"caller-mal","job_type":"batch_run","reply_to":"judge:results:pubfail-mal-1","payload":{"language":"go"}}`)
	tr.enqueueRaw(contract.StreamJobsHigh, "2-0", malRaw)

	// 3. DLQ terminal SE publish failure (1 publish call)
	dlqRaw := []byte(`{"schema_version":"1.0","job_id":"pubfail-dlq-1","caller_id":"caller-dlq","job_type":"submission","reply_to":"judge:results:pubfail-dlq-1","payload":{"language":"python3"}}`)
	tr.addAutoClaim(contract.StreamJobsNormal, "3-0", 4, dlqRaw)

	reg := executor.NewRegistry()
	reg.Register(contract.JobTypeCustomRun, emittingExecutor{})

	runner, err := scheduler.NewRunner(tr, reg, logger, scheduler.Config{
		Slots:               2,
		ReadBlock:           10 * time.Millisecond,
		GeneralPollInterval: 5 * time.Millisecond,
		RecoveryInterval:    15 * time.Millisecond,
		RecoveryMinIdle:     10 * time.Millisecond,
		MaxDeliveries:       3,
	})
	if err != nil {
		t.Fatalf("NewRunner: %v", err)
	}
	if err := runner.Run(ctx); err != nil {
		t.Fatalf("Run: %v", err)
	}

	logMu.Lock()
	rawLogs := logBuf.String()
	logMu.Unlock()

	requiredKeys := []string{"ts", "level", "service", "job_id", "caller_id", "job_type", "language", "verdict", "latency_ms", "msg"}
	pubFailByJob := map[string]int{}

	for _, line := range strings.Split(strings.TrimSpace(rawLogs), "\n") {
		if line == "" {
			continue
		}
		var obj map[string]any
		if err := json.Unmarshal([]byte(line), &obj); err != nil {
			t.Fatalf("invalid JSON log line %q: %v", line, err)
		}
		if jid, ok := obj["job_id"].(string); ok {
			for _, k := range requiredKeys {
				if _, exists := obj[k]; !exists {
					t.Fatalf("job log line for %q missing required key %q: %s", jid, k, line)
				}
			}
			if obj["msg"] == "failed to publish result event" {
				pubFailByJob[jid]++
				if obj["caller_id"] == "" || obj["job_type"] == "" || obj["language"] == "" || obj["verdict"] == "" {
					t.Fatalf("publish failure log for %q has empty metadata fields: %s", jid, line)
				}
			}
		}
	}

	if pubFailByJob["pubfail-exec-1"] < 2 {
		t.Fatalf("expected >= 2 publish failure logs for pubfail-exec-1 (primary + fallback), got %v\nlogs:\n%s", pubFailByJob, rawLogs)
	}
	for _, jid := range []string{"pubfail-mal-1", "pubfail-dlq-1"} {
		if pubFailByJob[jid] < 1 {
			t.Fatalf("expected >= 1 publish failure log for %q, got %v\nlogs:\n%s", jid, pubFailByJob, rawLogs)
		}
	}
}
