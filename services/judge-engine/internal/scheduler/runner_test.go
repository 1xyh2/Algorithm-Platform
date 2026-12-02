package scheduler_test

import (
	"context"
	"encoding/json"
	"io"
	"log/slog"
	"sync"
	"testing"
	"time"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/executor"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/scheduler"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/transport"
)

type publishedMsg struct {
	replyTo string
	payload []byte
}

type fakeTransport struct {
	mu        sync.Mutex
	groups    []string
	queue     []*transport.Message
	published []publishedMsg
	acked     []string
	onAck     func()
}

func (f *fakeTransport) EnsureGroups(_ context.Context, streams []string, _ string) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.groups = append(f.groups, streams...)
	return nil
}

func (f *fakeTransport) ReadLane(ctx context.Context, _ string, _, _ string, block time.Duration) (*transport.Message, error) {
	f.mu.Lock()
	if len(f.queue) > 0 {
		m := f.queue[0]
		f.queue = f.queue[1:]
		f.mu.Unlock()
		return m, nil
	}
	f.mu.Unlock()

	select {
	case <-ctx.Done():
		return nil, ctx.Err()
	case <-time.After(block):
		return nil, nil
	}
}

func (f *fakeTransport) PublishResult(_ context.Context, replyTo string, payload []byte) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.published = append(f.published, publishedMsg{replyTo: replyTo, payload: append([]byte(nil), payload...)})
	return nil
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

	runner := scheduler.NewRunner(tr, reg, slog.New(slog.NewTextHandler(io.Discard, nil)), scheduler.Config{
		ConsumerName:     "test-worker",
		ReadBlock:        20 * time.Millisecond,
		CustomRunTimeout: 60 * time.Millisecond,
	})

	if err := runner.Run(ctx); err != nil {
		t.Fatalf("runner.Run error: %v", err)
	}

	if runner.LastHeartbeat().IsZero() {
		t.Fatalf("expected non-zero heartbeat")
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

	for i, wantID := range []string{"bad-1", "slow-1"} {
		var ev contract.ResultEvent
		if err := json.Unmarshal(tr.published[i].payload, &ev); err != nil {
			t.Fatalf("event %d invalid JSON: %v", i, err)
		}
		if ev.JobID != wantID || ev.Verdict != contract.VerdictSE || !ev.IsFinal || ev.Seq != 1 {
			t.Fatalf("event %d unexpected: %+v", i, ev)
		}
	}
}
