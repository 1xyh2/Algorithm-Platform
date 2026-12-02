package scheduler_test

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/executor"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/scheduler"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/transport"
)

type mockTransport struct {
	mu           sync.Mutex
	lanes        map[string][]*transport.Message
	autoClaim    map[string][]*transport.Message
	deliveries   map[string]int64
	published    []publishedMsg
	dlq          []transport.DLQRecord
	acked        map[string]int
	renewals     map[string]int
	readNotifier chan struct{}

	onAck           func(stream, msgID string)
	onRenew         func(stream, msgID string)
	onDLQ           func(rec transport.DLQRecord)
	onAutoClaim     func(stream string)
	publishResultFn func(ctx context.Context, replyTo string, payload []byte) error
	autoClaimFn     func(ctx context.Context, stream, group, consumer string, minIdle time.Duration, start string, count int64) ([]*transport.Message, string, error)
}

func newMockTransport() *mockTransport {
	return &mockTransport{
		lanes:        make(map[string][]*transport.Message),
		autoClaim:    make(map[string][]*transport.Message),
		deliveries:   make(map[string]int64),
		acked:        make(map[string]int),
		renewals:     make(map[string]int),
		readNotifier: make(chan struct{}, 1),
	}
}

func (m *mockTransport) enqueue(stream, id string, env contract.JobEnvelope) {
	raw, err := json.Marshal(env)
	if err != nil {
		panic(err)
	}
	m.enqueueRaw(stream, id, raw)
}

func (m *mockTransport) enqueueRaw(stream, id string, raw []byte) {
	m.mu.Lock()
	m.lanes[stream] = append(m.lanes[stream], &transport.Message{
		Stream:  stream,
		ID:      id,
		Payload: raw,
	})
	m.mu.Unlock()
	select {
	case m.readNotifier <- struct{}{}:
	default:
	}
}

func (m *mockTransport) addAutoClaim(stream, id string, deliveries int64, raw []byte) {
	m.mu.Lock()
	m.autoClaim[stream] = append(m.autoClaim[stream], &transport.Message{
		Stream:  stream,
		ID:      id,
		Payload: raw,
	})
	m.deliveries[stream+"|"+id] = deliveries
	m.mu.Unlock()
}

func (m *mockTransport) EnsureGroups(context.Context, []string, string) error { return nil }

func (m *mockTransport) ReadLane(ctx context.Context, stream, _, _ string, block time.Duration) (*transport.Message, error) {
	pop := func() *transport.Message {
		m.mu.Lock()
		defer m.mu.Unlock()
		q := m.lanes[stream]
		if len(q) == 0 {
			return nil
		}
		msg := q[0]
		m.lanes[stream] = q[1:]
		return msg
	}

	if msg := pop(); msg != nil {
		return msg, nil
	}
	if block <= 0 {
		return nil, nil
	}

	timer := time.NewTimer(block)
	defer timer.Stop()
	for {
		select {
		case <-ctx.Done():
			return nil, ctx.Err()
		case <-m.readNotifier:
			if msg := pop(); msg != nil {
				return msg, nil
			}
		case <-timer.C:
			return pop(), nil
		}
	}
}

func (m *mockTransport) PublishResult(ctx context.Context, replyTo string, payload []byte) error {
	m.mu.Lock()
	fn := m.publishResultFn
	m.mu.Unlock()
	if fn != nil {
		return fn(ctx, replyTo, payload)
	}
	m.mu.Lock()
	m.published = append(m.published, publishedMsg{replyTo: replyTo, payload: append([]byte(nil), payload...)})
	m.mu.Unlock()
	return nil
}

func (m *mockTransport) Ack(_ context.Context, stream, _, msgID string) error {
	m.mu.Lock()
	m.acked[stream+"|"+msgID]++
	cb := m.onAck
	m.mu.Unlock()
	if cb != nil {
		cb(stream, msgID)
	}
	return nil
}

func (m *mockTransport) RenewLease(_ context.Context, stream, _, _, msgID string) error {
	m.mu.Lock()
	m.renewals[stream+"|"+msgID]++
	cb := m.onRenew
	m.mu.Unlock()
	if cb != nil {
		cb(stream, msgID)
	}
	return nil
}

func (m *mockTransport) AutoClaim(ctx context.Context, stream, group, consumer string, minIdle time.Duration, start string, count int64) ([]*transport.Message, string, error) {
	m.mu.Lock()
	fn := m.autoClaimFn
	cb := m.onAutoClaim
	if fn != nil {
		m.mu.Unlock()
		msgs, next, err := fn(ctx, stream, group, consumer, minIdle, start, count)
		if cb != nil {
			cb(stream)
		}
		return msgs, next, err
	}
	q := m.autoClaim[stream]
	if len(q) == 0 {
		m.mu.Unlock()
		if cb != nil {
			cb(stream)
		}
		return nil, "0-0", nil
	}
	n := len(q)
	if count > 0 && int64(n) > count {
		n = int(count)
	}
	out := append([]*transport.Message(nil), q[:n]...)
	m.autoClaim[stream] = q[n:]
	nextCursor := "0-0"
	if len(m.autoClaim[stream]) > 0 {
		nextCursor = m.autoClaim[stream][0].ID
	}
	m.mu.Unlock()
	if cb != nil {
		cb(stream)
	}
	return out, nextCursor, nil
}

func (m *mockTransport) PendingDeliveryCount(_ context.Context, stream, _, msgID string) (int64, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.deliveries[stream+"|"+msgID], nil
}

func (m *mockTransport) PublishDLQ(_ context.Context, record transport.DLQRecord) error {
	m.mu.Lock()
	m.dlq = append(m.dlq, record)
	cb := m.onDLQ
	m.mu.Unlock()
	if cb != nil {
		cb(record)
	}
	return nil
}

func (m *mockTransport) Ping(context.Context) error { return nil }

type recordingHooks struct {
	mu           sync.Mutex
	activeByLane map[contract.Priority]int
	maxByLane    map[contract.Priority]int
	renewed      map[contract.Priority]int
	recovered    map[contract.Priority]int
	dlq          map[contract.Priority]int
	completed    int
}

func newRecordingHooks() *recordingHooks {
	return &recordingHooks{
		activeByLane: make(map[contract.Priority]int),
		maxByLane:    make(map[contract.Priority]int),
		renewed:      make(map[contract.Priority]int),
		recovered:    make(map[contract.Priority]int),
		dlq:          make(map[contract.Priority]int),
	}
}

func (h *recordingHooks) OnSlotActive(lane contract.Priority, delta int) {
	h.mu.Lock()
	defer h.mu.Unlock()
	h.activeByLane[lane] += delta
	if h.activeByLane[lane] > h.maxByLane[lane] {
		h.maxByLane[lane] = h.activeByLane[lane]
	}
}

func (h *recordingHooks) OnLeaseRenewed(lane contract.Priority) {
	h.mu.Lock()
	h.renewed[lane]++
	h.mu.Unlock()
}

func (h *recordingHooks) OnRecovered(lane contract.Priority) {
	h.mu.Lock()
	h.recovered[lane]++
	h.mu.Unlock()
}

func (h *recordingHooks) OnDLQ(lane contract.Priority) {
	h.mu.Lock()
	h.dlq[lane]++
	h.mu.Unlock()
}

func (h *recordingHooks) OnJobCompleted(contract.Priority, contract.JobType, contract.LanguageID, contract.Verdict, time.Duration) {
	h.mu.Lock()
	h.completed++
	h.mu.Unlock()
}

type funcExecutor func(ctx context.Context, env contract.JobEnvelope, emit executor.EventSink) (executor.Outcome, error)

func (f funcExecutor) Execute(ctx context.Context, env contract.JobEnvelope, emit executor.EventSink) (executor.Outcome, error) {
	return f(ctx, env, emit)
}

func makeEnvelope(jobID string, jobType contract.JobType, priority contract.Priority) contract.JobEnvelope {
	return contract.JobEnvelope{
		SchemaVersion: contract.SchemaVersionV1,
		JobID:         jobID,
		CallerID:      "unit-test",
		JobType:       jobType,
		Priority:      priority,
		ReplyTo:       "judge:results:" + jobID,
		Payload:       json.RawMessage(`{}`),
	}
}

func emitAC(ctx context.Context, jobID string, emit executor.EventSink) (executor.Outcome, error) {
	ev := contract.ResultEvent{
		SchemaVersion: contract.SchemaVersionV1,
		JobID:         jobID,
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

func discardLogger() *slog.Logger {
	return slog.New(slog.NewTextHandler(io.Discard, nil))
}

func TestLowLaneCapAndNewRunnerValidation(t *testing.T) {
	cases := []struct {
		slots int
		want  int
	}{
		{slots: 2, want: 1},
		{slots: 3, want: 1},
		{slots: 4, want: 1},
		{slots: 7, want: 1},
		{slots: 8, want: 2},
		{slots: 11, want: 2},
		{slots: 12, want: 3},
	}
	for _, tc := range cases {
		if got := scheduler.LowLaneCap(tc.slots); got != tc.want {
			t.Fatalf("LowLaneCap(%d) = %d, want %d", tc.slots, got, tc.want)
		}
	}

	tr := newMockTransport()
	reg := executor.NewRegistry()
	for _, badSlots := range []int{-1, 0, 1} {
		if _, err := scheduler.NewRunner(tr, reg, discardLogger(), scheduler.Config{Slots: badSlots}); err == nil {
			t.Fatalf("expected NewRunner to reject Slots=%d", badSlots)
		}
	}
	if _, err := scheduler.NewRunner(nil, reg, discardLogger(), scheduler.Config{Slots: 2}); err == nil {
		t.Fatalf("expected NewRunner to reject nil transport")
	}
	if _, err := scheduler.NewRunner(tr, nil, discardLogger(), scheduler.Config{Slots: 2}); err == nil {
		t.Fatalf("expected NewRunner to reject nil registry")
	}
	if _, err := scheduler.NewRunner(tr, reg, discardLogger(), scheduler.Config{Slots: 2}); err != nil {
		t.Fatalf("expected NewRunner with Slots=2 to succeed, got %v", err)
	}
}

func TestScheduler_LowLaneConcurrencyCapEnforcedAcrossSlotCounts(t *testing.T) {
	for _, tc := range []struct {
		slots   int
		wantCap int
		jobs    int
	}{
		{slots: 2, wantCap: 1, jobs: 4},
		{slots: 4, wantCap: 1, jobs: 4},
		{slots: 8, wantCap: 2, jobs: 6},
		{slots: 12, wantCap: 3, jobs: 8},
	} {
		t.Run(fmt.Sprintf("N=%d", tc.slots), func(t *testing.T) {
			ctx, cancel := context.WithCancel(context.Background())
			defer cancel()

			tr := newMockTransport()
			hooks := newRecordingHooks()

			var active atomic.Int32
			var maxActive atomic.Int32
			var doneCount atomic.Int32

			for i := 0; i < tc.jobs; i++ {
				id := fmt.Sprintf("low-%d", i)
				tr.enqueue(contract.StreamJobsLow, fmt.Sprintf("%d-0", i+1), makeEnvelope(id, contract.JobTypeBatchRun, contract.PriorityLow))
			}

			tr.onAck = func(_, _ string) {
				if doneCount.Add(1) == int32(tc.jobs) {
					cancel()
				}
			}

			reg := executor.NewRegistry()
			reg.Register(contract.JobTypeBatchRun, funcExecutor(func(ctx context.Context, env contract.JobEnvelope, emit executor.EventSink) (executor.Outcome, error) {
				cur := active.Add(1)
				for {
					prev := maxActive.Load()
					if cur <= prev || maxActive.CompareAndSwap(prev, cur) {
						break
					}
				}
				time.Sleep(45 * time.Millisecond)
				active.Add(-1)
				return emitAC(ctx, env.JobID, emit)
			}))

			runner, err := scheduler.NewRunner(tr, reg, discardLogger(), scheduler.Config{
				Slots:               tc.slots,
				ReadBlock:           10 * time.Millisecond,
				GeneralPollInterval: 5 * time.Millisecond,
				RecoveryInterval:    time.Hour,
				Hooks:               hooks,
			})
			if err != nil {
				t.Fatalf("NewRunner: %v", err)
			}

			if err := runner.Run(ctx); err != nil {
				t.Fatalf("Run: %v", err)
			}

			if got := int(maxActive.Load()); got != tc.wantCap {
				t.Fatalf("N=%d: max concurrent low jobs = %d, want %d", tc.slots, got, tc.wantCap)
			}
			hooks.mu.Lock()
			defer hooks.mu.Unlock()
			if hooks.maxByLane[contract.PriorityLow] != tc.wantCap {
				t.Fatalf("N=%d: hook max active low = %d, want %d", tc.slots, hooks.maxByLane[contract.PriorityLow], tc.wantCap)
			}
			if hooks.activeByLane[contract.PriorityLow] != 0 {
				t.Fatalf("N=%d: leaked active low slot count = %d", tc.slots, hooks.activeByLane[contract.PriorityLow])
			}
		})
	}
}

func TestScheduler_ReservedFastSlotExecutesHighWhileGeneralSlotsSaturated(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	tr := newMockTransport()
	const slots = 4 // 1 reserved high + 3 general

	generalStarted := make(chan string, 3)
	releaseGeneral := make(chan struct{})
	highFinished := make(chan struct{}, 1)

	// Fill all 3 general slots with slow normal jobs and 1 extra low job.
	for i := 0; i < 3; i++ {
		tr.enqueue(contract.StreamJobsNormal, fmt.Sprintf("n-%d", i), makeEnvelope(fmt.Sprintf("norm-%d", i), contract.JobTypeSubmission, contract.PriorityNormal))
	}
	tr.enqueue(contract.StreamJobsLow, "l-0", makeEnvelope("low-0", contract.JobTypeBatchRun, contract.PriorityLow))

	reg := executor.NewRegistry()
	reg.Register(contract.JobTypeSubmission, funcExecutor(func(ctx context.Context, env contract.JobEnvelope, emit executor.EventSink) (executor.Outcome, error) {
		generalStarted <- env.JobID
		<-releaseGeneral
		return emitAC(ctx, env.JobID, emit)
	}))
	reg.Register(contract.JobTypeBatchRun, funcExecutor(func(ctx context.Context, env contract.JobEnvelope, emit executor.EventSink) (executor.Outcome, error) {
		return emitAC(ctx, env.JobID, emit)
	}))
	reg.Register(contract.JobTypeCustomRun, funcExecutor(func(ctx context.Context, env contract.JobEnvelope, emit executor.EventSink) (executor.Outcome, error) {
		out, err := emitAC(ctx, env.JobID, emit)
		highFinished <- struct{}{}
		return out, err
	}))

	runner, err := scheduler.NewRunner(tr, reg, discardLogger(), scheduler.Config{
		Slots:               slots,
		ReadBlock:           20 * time.Millisecond,
		GeneralPollInterval: 5 * time.Millisecond,
		RecoveryInterval:    time.Hour,
	})
	if err != nil {
		t.Fatalf("NewRunner: %v", err)
	}

	runDone := make(chan error, 1)
	go func() { runDone <- runner.Run(ctx) }()

	// Wait for all 3 general slots to become saturated.
	for i := 0; i < 3; i++ {
		select {
		case <-generalStarted:
		case <-time.After(2 * time.Second):
			t.Fatalf("timed out waiting for general slot %d to start", i)
		}
	}

	// Enqueue high job while all 3 general slots are still blocked.
	tr.enqueue(contract.StreamJobsHigh, "h-1", makeEnvelope("fast-high-1", contract.JobTypeCustomRun, contract.PriorityHigh))

	select {
	case <-highFinished:
	case <-time.After(500 * time.Millisecond):
		t.Fatalf("reserved fast slot failed to execute high job while general slots were saturated")
	}

	close(releaseGeneral)
	cancel()

	if err := <-runDone; err != nil {
		t.Fatalf("Run: %v", err)
	}
}

func TestScheduler_GeneralSlotStrictPriorityOrderHighNormalLow(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	tr := newMockTransport()

	// Use N=2: 1 fast slot (high only) + 1 general slot (high -> normal -> low).
	// Block the fast slot with one high job, and block the general slot with a
	// priming normal job so we can stage high + normal + low simultaneously
	// before letting the general slot poll sequentially.
	fastOccupied := make(chan struct{})
	generalOccupied := make(chan struct{})
	releaseGeneral := make(chan struct{})
	releaseFast := make(chan struct{})

	var orderMu sync.Mutex
	var execOrder []string
	var doneCount atomic.Int32

	// Enqueue ONLY the general-slot blocker first so the fast slot (which reads
	// high exclusively) cannot touch it and the general slot cannot race to steal
	// the high blocker before becoming occupied.
	tr.enqueue(contract.StreamJobsNormal, "n-block", makeEnvelope("gen-blocker", contract.JobTypeSubmission, contract.PriorityNormal))

	reg := executor.NewRegistry()
	reg.Register(contract.JobTypeCustomRun, funcExecutor(func(ctx context.Context, env contract.JobEnvelope, emit executor.EventSink) (executor.Outcome, error) {
		if env.JobID == "fast-blocker" {
			close(fastOccupied)
			<-releaseFast
			return emitAC(ctx, env.JobID, emit)
		}
		orderMu.Lock()
		execOrder = append(execOrder, env.JobID)
		orderMu.Unlock()
		return emitAC(ctx, env.JobID, emit)
	}))
	reg.Register(contract.JobTypeSubmission, funcExecutor(func(ctx context.Context, env contract.JobEnvelope, emit executor.EventSink) (executor.Outcome, error) {
		if env.JobID == "gen-blocker" {
			close(generalOccupied)
			<-releaseGeneral
			return emitAC(ctx, env.JobID, emit)
		}
		orderMu.Lock()
		execOrder = append(execOrder, env.JobID)
		orderMu.Unlock()
		return emitAC(ctx, env.JobID, emit)
	}))
	reg.Register(contract.JobTypeBatchRun, funcExecutor(func(ctx context.Context, env contract.JobEnvelope, emit executor.EventSink) (executor.Outcome, error) {
		orderMu.Lock()
		execOrder = append(execOrder, env.JobID)
		orderMu.Unlock()
		return emitAC(ctx, env.JobID, emit)
	}))

	tr.onAck = func(_, msgID string) {
		if msgID == "h-1" || msgID == "n-1" || msgID == "l-1" {
			if doneCount.Add(1) == 3 {
				close(releaseFast)
				cancel()
			}
		}
	}

	runner, err := scheduler.NewRunner(tr, reg, discardLogger(), scheduler.Config{
		Slots:               2,
		ReadBlock:           15 * time.Millisecond,
		GeneralPollInterval: 5 * time.Millisecond,
		RecoveryInterval:    time.Hour,
	})
	if err != nil {
		t.Fatalf("NewRunner: %v", err)
	}

	runDone := make(chan error, 1)
	go func() { runDone <- runner.Run(ctx) }()

	// Wait until the general slot is demonstrably occupied before enqueuing the
	// high blocker so it is guaranteed to run on the reserved fast slot.
	select {
	case <-generalOccupied:
	case <-time.After(2 * time.Second):
		t.Fatalf("timed out waiting for general slot to become occupied")
	}

	tr.enqueue(contract.StreamJobsHigh, "h-block", makeEnvelope("fast-blocker", contract.JobTypeCustomRun, contract.PriorityHigh))

	select {
	case <-fastOccupied:
	case <-time.After(2 * time.Second):
		t.Fatalf("timed out waiting for reserved fast slot to become occupied")
	}

	// Stage low, normal, high in reverse order while both slots are busy.
	tr.enqueue(contract.StreamJobsLow, "l-1", makeEnvelope("job-low", contract.JobTypeBatchRun, contract.PriorityLow))
	tr.enqueue(contract.StreamJobsNormal, "n-1", makeEnvelope("job-normal", contract.JobTypeSubmission, contract.PriorityNormal))
	tr.enqueue(contract.StreamJobsHigh, "h-1", makeEnvelope("job-high", contract.JobTypeCustomRun, contract.PriorityHigh))

	// Release only the general slot; it must drain high -> normal -> low strictly.
	close(releaseGeneral)

	if err := <-runDone; err != nil {
		t.Fatalf("Run: %v", err)
	}

	want := []string{"job-high", "job-normal", "job-low"}
	if len(execOrder) != len(want) {
		t.Fatalf("exec order = %v, want %v", execOrder, want)
	}
	for i := range want {
		if execOrder[i] != want[i] {
			t.Fatalf("exec order = %v, want %v", execOrder, want)
		}
	}
}

func TestScheduler_HardDeadlinesPerJobTypeEmitSEAndAck(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	tr := newMockTransport()
	tr.enqueue(contract.StreamJobsHigh, "1-0", makeEnvelope("to-custom", contract.JobTypeCustomRun, contract.PriorityHigh))
	tr.enqueue(contract.StreamJobsNormal, "2-0", makeEnvelope("to-sub", contract.JobTypeSubmission, contract.PriorityNormal))
	tr.enqueue(contract.StreamJobsLow, "3-0", makeEnvelope("to-batch", contract.JobTypeBatchRun, contract.PriorityLow))

	var acked atomic.Int32
	tr.onAck = func(_, _ string) {
		if acked.Add(1) == 3 {
			cancel()
		}
	}

	reg := executor.NewRegistry()
	reg.Register(contract.JobTypeCustomRun, slowExecutor{})
	reg.Register(contract.JobTypeSubmission, slowExecutor{})
	reg.Register(contract.JobTypeBatchRun, slowExecutor{})

	runner, err := scheduler.NewRunner(tr, reg, discardLogger(), scheduler.Config{
		Slots:               4,
		ReadBlock:           10 * time.Millisecond,
		GeneralPollInterval: 5 * time.Millisecond,
		CustomRunTimeout:    40 * time.Millisecond,
		SubmissionTimeout:   50 * time.Millisecond,
		BatchRunTimeout:     60 * time.Millisecond,
		RecoveryInterval:    time.Hour,
	})
	if err != nil {
		t.Fatalf("NewRunner: %v", err)
	}

	if err := runner.Run(ctx); err != nil {
		t.Fatalf("Run: %v", err)
	}

	tr.mu.Lock()
	defer tr.mu.Unlock()
	if len(tr.published) != 3 {
		t.Fatalf("expected 3 timeout SE events, got %d", len(tr.published))
	}
	for _, pm := range tr.published {
		var ev contract.ResultEvent
		if err := json.Unmarshal(pm.payload, &ev); err != nil {
			t.Fatalf("unmarshal SE: %v", err)
		}
		if ev.Verdict != contract.VerdictSE || !ev.IsFinal {
			t.Fatalf("expected terminal SE, got %+v", ev)
		}
	}
	for _, key := range []string{
		contract.StreamJobsHigh + "|1-0",
		contract.StreamJobsNormal + "|2-0",
		contract.StreamJobsLow + "|3-0",
	} {
		if tr.acked[key] != 1 {
			t.Fatalf("expected %s to be acked once, got %d", key, tr.acked[key])
		}
	}
}

func TestScheduler_LeaseRenewalTickerFiresAndStopsBeforeAck(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	tr := newMockTransport()
	hooks := newRecordingHooks()
	tr.enqueue(contract.StreamJobsNormal, "lease-1", makeEnvelope("long-job", contract.JobTypeSubmission, contract.PriorityNormal))

	var renewCount atomic.Int32
	tr.onRenew = func(stream, msgID string) {
		if stream == contract.StreamJobsNormal && msgID == "lease-1" {
			renewCount.Add(1)
		}
	}
	tr.onAck = func(_, _ string) {
		cancel()
	}

	reg := executor.NewRegistry()
	reg.Register(contract.JobTypeSubmission, funcExecutor(func(ctx context.Context, env contract.JobEnvelope, emit executor.EventSink) (executor.Outcome, error) {
		time.Sleep(110 * time.Millisecond)
		return emitAC(ctx, env.JobID, emit)
	}))

	runner, err := scheduler.NewRunner(tr, reg, discardLogger(), scheduler.Config{
		Slots:               2,
		ReadBlock:           10 * time.Millisecond,
		GeneralPollInterval: 5 * time.Millisecond,
		LeaseRenewInterval:  25 * time.Millisecond,
		RecoveryInterval:    time.Hour,
		Hooks:               hooks,
	})
	if err != nil {
		t.Fatalf("NewRunner: %v", err)
	}

	if err := runner.Run(ctx); err != nil {
		t.Fatalf("Run: %v", err)
	}

	if got := renewCount.Load(); got < 3 {
		t.Fatalf("expected >= 3 lease renewals during 110ms job with 25ms interval, got %d", got)
	}
	hooks.mu.Lock()
	defer hooks.mu.Unlock()
	if hooks.renewed[contract.PriorityNormal] < 3 {
		t.Fatalf("expected >= 3 OnLeaseRenewed hooks on normal lane, got %d", hooks.renewed[contract.PriorityNormal])
	}
}

func TestScheduler_AutoClaimReexecutesWithinLimitRespectingLowCapAndDLQsOverLimit(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	tr := newMockTransport()
	hooks := newRecordingHooks()

	// 1. Two recovered low jobs (delivery_count = 2 and 3, both <= 3) -> must re-execute with low cap = 1 (N=4).
	low1Raw, _ := json.Marshal(makeEnvelope("rec-low-1", contract.JobTypeBatchRun, contract.PriorityLow))
	low2Raw, _ := json.Marshal(makeEnvelope("rec-low-2", contract.JobTypeBatchRun, contract.PriorityLow))
	tr.addAutoClaim(contract.StreamJobsLow, "101-0", 2, low1Raw)
	tr.addAutoClaim(contract.StreamJobsLow, "102-0", 3, low2Raw)

	// 2. Poison job (delivery_count = 4 > 3) with parseable reply_to -> DLQ + terminal SE + XACK (must NOT execute).
	poisonRaw, _ := json.Marshal(makeEnvelope("poison-1", contract.JobTypeSubmission, contract.PriorityNormal))
	tr.addAutoClaim(contract.StreamJobsNormal, "201-0", 4, poisonRaw)

	// 3. Unparseable poison job (delivery_count = 5 > 3, invalid JSON without reply_to) -> DLQ + XACK.
	tr.addAutoClaim(contract.StreamJobsHigh, "301-0", 5, []byte("not-valid-json"))

	var activeLow atomic.Int32
	var maxActiveLow atomic.Int32
	var executedPoison atomic.Bool
	var ackedCount atomic.Int32

	tr.onAck = func(_, _ string) {
		if ackedCount.Add(1) == 4 {
			cancel()
		}
	}

	reg := executor.NewRegistry()
	reg.Register(contract.JobTypeBatchRun, funcExecutor(func(ctx context.Context, env contract.JobEnvelope, emit executor.EventSink) (executor.Outcome, error) {
		cur := activeLow.Add(1)
		for {
			prev := maxActiveLow.Load()
			if cur <= prev || maxActiveLow.CompareAndSwap(prev, cur) {
				break
			}
		}
		time.Sleep(50 * time.Millisecond)
		activeLow.Add(-1)
		return emitAC(ctx, env.JobID, emit)
	}))
	reg.Register(contract.JobTypeSubmission, funcExecutor(func(ctx context.Context, env contract.JobEnvelope, emit executor.EventSink) (executor.Outcome, error) {
		if env.JobID == "poison-1" {
			executedPoison.Store(true)
		}
		return emitAC(ctx, env.JobID, emit)
	}))

	runner, err := scheduler.NewRunner(tr, reg, discardLogger(), scheduler.Config{
		Slots:               4,
		ReadBlock:           10 * time.Millisecond,
		GeneralPollInterval: 5 * time.Millisecond,
		LeaseRenewInterval:  20 * time.Millisecond,
		RecoveryInterval:    20 * time.Millisecond,
		RecoveryMinIdle:     50 * time.Millisecond,
		MaxDeliveries:       3,
		Hooks:               hooks,
	})
	if err != nil {
		t.Fatalf("NewRunner: %v", err)
	}

	if err := runner.Run(ctx); err != nil {
		t.Fatalf("Run: %v", err)
	}

	if executedPoison.Load() {
		t.Fatalf("poison job with delivery_count > 3 must not be executed")
	}
	if maxActiveLow.Load() != 1 {
		t.Fatalf("recovered low jobs violated low cap: max concurrent = %d, want 1", maxActiveLow.Load())
	}

	tr.mu.Lock()
	defer tr.mu.Unlock()
	if len(tr.dlq) != 2 {
		t.Fatalf("expected 2 DLQ records, got %d (%+v)", len(tr.dlq), tr.dlq)
	}

	dlqByID := make(map[string]transport.DLQRecord, len(tr.dlq))
	for _, rec := range tr.dlq {
		dlqByID[rec.MessageID] = rec
	}
	p1, ok := dlqByID["201-0"]
	if !ok {
		t.Fatalf("missing DLQ record for poison message 201-0")
	}
	if p1.Stream != contract.StreamJobsNormal || p1.JobID != "poison-1" || p1.DeliveryCount != 4 || p1.Reason == "" || p1.Timestamp.IsZero() || string(p1.RawPayload) != string(poisonRaw) {
		t.Fatalf("unexpected DLQ record for 201-0: %+v", p1)
	}

	p2, ok := dlqByID["301-0"]
	if !ok {
		t.Fatalf("missing DLQ record for unparseable poison message 301-0")
	}
	if p2.Stream != contract.StreamJobsHigh || p2.DeliveryCount != 5 || string(p2.RawPayload) != "not-valid-json" {
		t.Fatalf("unexpected DLQ record for 301-0: %+v", p2)
	}

	// Verify poison-1 received terminal SE on reply_to, while rec-low-1 and rec-low-2 received AC.
	eventsByJob := make(map[string]contract.ResultEvent)
	for _, pm := range tr.published {
		var ev contract.ResultEvent
		if err := json.Unmarshal(pm.payload, &ev); err != nil {
			t.Fatalf("unmarshal published event: %v", err)
		}
		eventsByJob[ev.JobID] = ev
	}
	if ev := eventsByJob["poison-1"]; ev.Verdict != contract.VerdictSE || !ev.IsFinal {
		t.Fatalf("expected terminal SE for poison-1, got %+v", ev)
	}
	for _, id := range []string{"rec-low-1", "rec-low-2"} {
		if ev := eventsByJob[id]; ev.Verdict != contract.VerdictAC || !ev.IsFinal {
			t.Fatalf("expected AC for %s, got %+v", id, ev)
		}
	}

	hooks.mu.Lock()
	defer hooks.mu.Unlock()
	if hooks.recovered[contract.PriorityLow] != 2 {
		t.Fatalf("expected 2 OnRecovered hooks on low lane, got %d", hooks.recovered[contract.PriorityLow])
	}
	if hooks.dlq[contract.PriorityNormal] != 1 || hooks.dlq[contract.PriorityHigh] != 1 {
		t.Fatalf("unexpected OnDLQ hooks: %+v", hooks.dlq)
	}
}

func TestScheduler_GracefulShutdownDrainsInFlightWithLeaseRenewal(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())

	tr := newMockTransport()
	tr.enqueue(contract.StreamJobsNormal, "drain-1", makeEnvelope("drain-job", contract.JobTypeSubmission, contract.PriorityNormal))

	started := make(chan struct{})
	var renewalsDuringDrain atomic.Int32
	var shutdownIssued atomic.Bool

	tr.onRenew = func(_, msgID string) {
		if msgID == "drain-1" && shutdownIssued.Load() {
			renewalsDuringDrain.Add(1)
		}
	}

	reg := executor.NewRegistry()
	reg.Register(contract.JobTypeSubmission, funcExecutor(func(ctx context.Context, env contract.JobEnvelope, emit executor.EventSink) (executor.Outcome, error) {
		close(started)
		// Run for 100ms after shutdown starts; well inside 500ms drain timeout.
		select {
		case <-ctx.Done():
			return executor.Outcome{Verdict: contract.VerdictSE}, ctx.Err()
		case <-time.After(110 * time.Millisecond):
		}
		return emitAC(ctx, env.JobID, emit)
	}))

	runner, err := scheduler.NewRunner(tr, reg, discardLogger(), scheduler.Config{
		Slots:                2,
		ReadBlock:            10 * time.Millisecond,
		GeneralPollInterval:  5 * time.Millisecond,
		LeaseRenewInterval:   25 * time.Millisecond,
		RecoveryInterval:     time.Hour,
		ShutdownDrainTimeout: 500 * time.Millisecond,
	})
	if err != nil {
		t.Fatalf("NewRunner: %v", err)
	}

	runDone := make(chan error, 1)
	go func() { runDone <- runner.Run(ctx) }()

	<-started
	shutdownIssued.Store(true)
	cancel()
	// Enqueue another job right after shutdown; scheduler must not claim/execute it.
	tr.enqueue(contract.StreamJobsNormal, "after-shutdown", makeEnvelope("never-run", contract.JobTypeSubmission, contract.PriorityNormal))

	if err := <-runDone; err != nil {
		t.Fatalf("Run: %v", err)
	}

	if renewalsDuringDrain.Load() < 2 {
		t.Fatalf("expected active lease renewals during drain, got %d", renewalsDuringDrain.Load())
	}

	tr.mu.Lock()
	defer tr.mu.Unlock()
	if tr.acked[contract.StreamJobsNormal+"|drain-1"] != 1 {
		t.Fatalf("expected drain-1 to be acked after graceful drain, acked=%+v", tr.acked)
	}
	if tr.acked[contract.StreamJobsNormal+"|after-shutdown"] != 0 {
		t.Fatalf("expected after-shutdown not to be fetched/acked, acked=%+v", tr.acked)
	}
	if len(tr.published) != 1 {
		t.Fatalf("expected 1 published AC event, got %d", len(tr.published))
	}
}

func TestScheduler_GracefulShutdownCancelsWhenDrainTimeoutExpires(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())

	tr := newMockTransport()
	tr.enqueue(contract.StreamJobsNormal, "stuck-1", makeEnvelope("stuck-job", contract.JobTypeSubmission, contract.PriorityNormal))

	started := make(chan struct{})
	var jobCancelled atomic.Bool
	reg := executor.NewRegistry()
	reg.Register(contract.JobTypeSubmission, funcExecutor(func(ctx context.Context, env contract.JobEnvelope, _ executor.EventSink) (executor.Outcome, error) {
		close(started)
		<-ctx.Done()
		jobCancelled.Store(true)
		return executor.Outcome{Verdict: contract.VerdictSE, Language: contract.LangCPP17}, ctx.Err()
	}))

	runner, err := scheduler.NewRunner(tr, reg, discardLogger(), scheduler.Config{
		Slots:                2,
		ReadBlock:            10 * time.Millisecond,
		GeneralPollInterval:  5 * time.Millisecond,
		LeaseRenewInterval:   time.Hour,
		RecoveryInterval:     time.Hour,
		ShutdownDrainTimeout: 60 * time.Millisecond,
	})
	if err != nil {
		t.Fatalf("NewRunner: %v", err)
	}

	runDone := make(chan error, 1)
	go func() { runDone <- runner.Run(ctx) }()

	<-started
	cancel()

	select {
	case err := <-runDone:
		if err != nil {
			t.Fatalf("Run: %v", err)
		}
	case <-time.After(1 * time.Second):
		t.Fatalf("Run did not exit after drain timeout expired")
	}

	if !jobCancelled.Load() {
		t.Fatalf("expected stuck job context to be cancelled on drain timeout")
	}
	tr.mu.Lock()
	defer tr.mu.Unlock()
	if len(tr.acked) != 0 {
		t.Fatalf("expected 0 acked messages when cancelled by drain timeout, got %+v", tr.acked)
	}
	if len(tr.published) != 0 {
		t.Fatalf("expected 0 published events when cancelled by drain timeout, got %d", len(tr.published))
	}
}

func TestScheduler_AutoClaimPaginatesPastEmptyPages(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()

	tr := newMockTransport()
	hooks := newRecordingHooks()

	jobRaw, err := json.Marshal(makeEnvelope("paged-job-1", contract.JobTypeSubmission, contract.PriorityNormal))
	if err != nil {
		t.Fatalf("marshal envelope: %v", err)
	}
	tr.mu.Lock()
	tr.deliveries[contract.StreamJobsNormal+"|200-0"] = 2
	tr.mu.Unlock()

	var cursorMu sync.Mutex
	var cursors []string
	var claimedPage2 bool

	tr.autoClaimFn = func(_ context.Context, stream, _, _ string, _ time.Duration, start string, _ int64) ([]*transport.Message, string, error) {
		if stream != contract.StreamJobsNormal {
			return nil, "0-0", nil
		}
		cursorMu.Lock()
		defer cursorMu.Unlock()
		cursors = append(cursors, start)
		switch start {
		case "0-0":
			// Simulate >100 non-idle entries preceding an idle entry: empty page with non-zero nextCursor.
			return nil, "100-0", nil
		case "100-0":
			if claimedPage2 {
				return nil, "0-0", nil
			}
			claimedPage2 = true
			return []*transport.Message{
				{
					Stream:  contract.StreamJobsNormal,
					ID:      "200-0",
					Payload: jobRaw,
				},
			}, "0-0", nil
		default:
			return nil, "0-0", nil
		}
	}

	var executed atomic.Bool
	tr.onAck = func(stream, msgID string) {
		if stream == contract.StreamJobsNormal && msgID == "200-0" {
			cancel()
		}
	}

	reg := executor.NewRegistry()
	reg.Register(contract.JobTypeSubmission, funcExecutor(func(ctx context.Context, env contract.JobEnvelope, emit executor.EventSink) (executor.Outcome, error) {
		if env.JobID == "paged-job-1" {
			executed.Store(true)
		}
		return emitAC(ctx, env.JobID, emit)
	}))

	runner, err := scheduler.NewRunner(tr, reg, discardLogger(), scheduler.Config{
		Slots:               2,
		ReadBlock:           10 * time.Millisecond,
		GeneralPollInterval: 5 * time.Millisecond,
		LeaseRenewInterval:  time.Hour,
		RecoveryInterval:    time.Hour,
		RecoveryMinIdle:     50 * time.Millisecond,
		MaxDeliveries:       3,
		Hooks:               hooks,
	})
	if err != nil {
		t.Fatalf("NewRunner: %v", err)
	}

	if err := runner.Run(ctx); err != nil {
		t.Fatalf("Run: %v", err)
	}

	cursorMu.Lock()
	gotCursors := append([]string(nil), cursors...)
	cursorMu.Unlock()
	if len(gotCursors) != 2 || gotCursors[0] != "0-0" || gotCursors[1] != "100-0" {
		t.Fatalf("expected XAUTOCLAIM cursors [0-0 100-0], got %v", gotCursors)
	}
	if !executed.Load() {
		t.Fatalf("expected page-2 message paged-job-1 to be claimed and executed")
	}

	tr.mu.Lock()
	defer tr.mu.Unlock()
	if tr.acked[contract.StreamJobsNormal+"|200-0"] != 1 {
		t.Fatalf("expected 200-0 to be acked once, got %d", tr.acked[contract.StreamJobsNormal+"|200-0"])
	}
	if len(tr.published) != 1 {
		t.Fatalf("expected 1 published AC event, got %d", len(tr.published))
	}

	hooks.mu.Lock()
	defer hooks.mu.Unlock()
	if hooks.recovered[contract.PriorityNormal] != 1 {
		t.Fatalf("expected 1 OnRecovered hook on normal lane, got %d", hooks.recovered[contract.PriorityNormal])
	}
}

func TestScheduler_DLQDoesNotPublishDLQOrAckWhenTerminalSEPublishFails(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()

	tr := newMockTransport()
	hooks := newRecordingHooks()

	poisonEnv := makeEnvelope("poison-se-fail", contract.JobTypeSubmission, contract.PriorityNormal)
	poisonRaw, err := json.Marshal(poisonEnv)
	if err != nil {
		t.Fatalf("marshal poison envelope: %v", err)
	}
	tr.addAutoClaim(contract.StreamJobsNormal, "401-0", 4, poisonRaw)

	var publishAttempts atomic.Int32
	var pubCheckMu sync.Mutex
	var pubCheckErr error

	tr.publishResultFn = func(_ context.Context, replyTo string, payload []byte) error {
		publishAttempts.Add(1)
		var ev contract.ResultEvent
		if err := json.Unmarshal(payload, &ev); err != nil {
			pubCheckMu.Lock()
			pubCheckErr = fmt.Errorf("unmarshal SE payload: %w", err)
			pubCheckMu.Unlock()
		} else if replyTo != poisonEnv.ReplyTo || ev.JobID != poisonEnv.JobID || ev.Verdict != contract.VerdictSE || !ev.IsFinal {
			pubCheckMu.Lock()
			pubCheckErr = fmt.Errorf("unexpected SE event: replyTo=%q ev=%+v", replyTo, ev)
			pubCheckMu.Unlock()
		}
		cancel()
		return errors.New("redis publish SE failed")
	}

	reg := executor.NewRegistry()
	runner, err := scheduler.NewRunner(tr, reg, discardLogger(), scheduler.Config{
		Slots:               2,
		ReadBlock:           10 * time.Millisecond,
		GeneralPollInterval: 5 * time.Millisecond,
		LeaseRenewInterval:  time.Hour,
		RecoveryInterval:    time.Hour,
		RecoveryMinIdle:     50 * time.Millisecond,
		MaxDeliveries:       3,
		Hooks:               hooks,
	})
	if err != nil {
		t.Fatalf("NewRunner: %v", err)
	}

	if err := runner.Run(ctx); err != nil {
		t.Fatalf("Run: %v", err)
	}

	pubCheckMu.Lock()
	checkErr := pubCheckErr
	pubCheckMu.Unlock()
	if checkErr != nil {
		t.Fatal(checkErr)
	}
	if got := publishAttempts.Load(); got != 1 {
		t.Fatalf("expected 1 terminal SE publish attempt, got %d", got)
	}

	tr.mu.Lock()
	defer tr.mu.Unlock()
	if len(tr.dlq) != 0 {
		t.Fatalf("expected PublishDLQ NOT to be called when terminal SE publish fails, got %+v", tr.dlq)
	}
	if len(tr.acked) != 0 {
		t.Fatalf("expected Ack NOT to be called when terminal SE publish fails, got %+v", tr.acked)
	}

	hooks.mu.Lock()
	defer hooks.mu.Unlock()
	if hooks.dlq[contract.PriorityNormal] != 0 {
		t.Fatalf("expected OnDLQ NOT to be called when terminal SE publish fails, got %d", hooks.dlq[contract.PriorityNormal])
	}
}
