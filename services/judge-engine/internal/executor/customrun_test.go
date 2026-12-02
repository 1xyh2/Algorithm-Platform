package executor_test

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"strings"
	"sync"
	"testing"
	"time"
	"unicode/utf8"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/executor"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/lang"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/sandbox"
)

type fakeSandbox struct {
	mu      sync.Mutex
	calls   []sandbox.RunRequest
	results []sandbox.RunResult
	errs    []error
	deleted []string
}

func (f *fakeSandbox) Exec(_ context.Context, req sandbox.RunRequest) (sandbox.RunResult, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	idx := len(f.calls)
	f.calls = append(f.calls, req)
	var err error
	if idx < len(f.errs) {
		err = f.errs[idx]
	}
	if idx < len(f.results) {
		return f.results[idx], err
	}
	return sandbox.RunResult{}, err
}

func (f *fakeSandbox) FileDelete(_ context.Context, fileID string) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.deleted = append(f.deleted, fileID)
	return nil
}

func (f *fakeSandbox) Ping(context.Context) error { return nil }

func makeCustomRunEnvelope(t *testing.T, p contract.CustomRunPayload) contract.JobEnvelope {
	t.Helper()
	raw, err := json.Marshal(p)
	if err != nil {
		t.Fatalf("marshal payload: %v", err)
	}
	return contract.JobEnvelope{
		SchemaVersion: contract.SchemaVersionV1,
		JobID:         "job-1",
		CallerID:      "caller-1",
		JobType:       contract.JobTypeCustomRun,
		ReplyTo:       "judge:results:caller-1",
		Payload:       raw,
	}
}

func TestCustomRunExecutor_DeletesCachedFileOnRunError(t *testing.T) {
	sb := &fakeSandbox{
		results: []sandbox.RunResult{
			{
				Status:   sandbox.StatusAccepted,
				WallTime: 120 * time.Millisecond,
				FileIDs:  map[string]string{"main": "fid-123"},
			},
			{},
		},
		errs: []error{nil, errors.New("sandbox transport error")},
	}
	exec := executor.NewCustomRunExecutor(sb, lang.NewDefaultRegistry(), slog.New(slog.NewTextHandler(io.Discard, nil)))

	var events []contract.ResultEvent
	env := makeCustomRunEnvelope(t, contract.CustomRunPayload{
		Language: contract.LangCPP17, SourceCode: "int main(){}", TimeLimitMS: 1000, MemoryLimitKB: 65536,
	})
	outcome, err := exec.Execute(context.Background(), env, func(_ context.Context, ev contract.ResultEvent) error {
		events = append(events, ev)
		return nil
	})
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if outcome.Verdict != contract.VerdictSE {
		t.Fatalf("verdict = %s, want SE", outcome.Verdict)
	}
	if len(sb.deleted) != 1 || sb.deleted[0] != "fid-123" {
		t.Fatalf("expected fid-123 to be deleted, got %v", sb.deleted)
	}
	if len(events) != 1 || !events[0].IsFinal || events[0].Verdict != contract.VerdictSE {
		t.Fatalf("unexpected events: %+v", events)
	}
}

func TestCustomRunExecutor_CETruncatesUTF8Safely(t *testing.T) {
	longUTF8Err := strings.Repeat("错误诊断🔥", 3000) // > 16 KiB
	sb := &fakeSandbox{
		results: []sandbox.RunResult{
			{
				Status:     sandbox.StatusNonZeroExit,
				ExitStatus: 1,
				WallTime:   85 * time.Millisecond,
				Files:      map[string][]byte{"stderr": []byte(longUTF8Err)},
			},
		},
	}
	exec := executor.NewCustomRunExecutor(sb, lang.NewDefaultRegistry(), slog.New(slog.NewTextHandler(io.Discard, nil)))

	var events []contract.ResultEvent
	env := makeCustomRunEnvelope(t, contract.CustomRunPayload{
		Language: contract.LangCPP20, SourceCode: "bad code", TimeLimitMS: 1000, MemoryLimitKB: 65536,
	})
	outcome, err := exec.Execute(context.Background(), env, func(_ context.Context, ev contract.ResultEvent) error {
		events = append(events, ev)
		return nil
	})
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if outcome.Verdict != contract.VerdictCE {
		t.Fatalf("verdict = %s, want CE", outcome.Verdict)
	}
	ev := events[0]
	if ev.Compile == nil || ev.Compile.OK {
		t.Fatalf("expected compile.ok=false, got %+v", ev.Compile)
	}
	if len(ev.Compile.Message) > contract.MaxCompileMessageBytes {
		t.Fatalf("compile message length %d > %d", len(ev.Compile.Message), contract.MaxCompileMessageBytes)
	}
	if !utf8.ValidString(ev.Compile.Message) {
		t.Fatalf("compile message is not valid UTF-8")
	}
}

func TestCustomRunExecutor_SignalledExitCodeAndTruncation(t *testing.T) {
	sb := &fakeSandbox{
		results: []sandbox.RunResult{
			{Status: sandbox.StatusAccepted, WallTime: 50 * time.Millisecond, FileIDs: map[string]string{"main": "fid-sig"}},
			{
				Status:      sandbox.StatusSignalled,
				ExitStatus:  11, // SIGSEGV
				CPUTime:     15 * time.Millisecond,
				MemoryBytes: 4096 * 1024,
				Files: map[string][]byte{
					"stdout": []byte(strings.Repeat("中", 25000)), // 75000 bytes > 64 KiB
					"stderr": []byte(strings.Repeat("e", 20000)), // > 16 KiB
				},
			},
		},
	}
	exec := executor.NewCustomRunExecutor(sb, lang.NewDefaultRegistry(), slog.New(slog.NewTextHandler(io.Discard, nil)))

	var events []contract.ResultEvent
	env := makeCustomRunEnvelope(t, contract.CustomRunPayload{
		Language: contract.LangCPP17, SourceCode: "int main(){}", TimeLimitMS: 1000, MemoryLimitKB: 65536,
	})
	outcome, err := exec.Execute(context.Background(), env, func(_ context.Context, ev contract.ResultEvent) error {
		events = append(events, ev)
		return nil
	})
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if outcome.Verdict != contract.VerdictRE {
		t.Fatalf("verdict = %s, want RE", outcome.Verdict)
	}
	ev := events[0]
	if ev.ExitCode == nil || *ev.ExitCode != 139 {
		t.Fatalf("exit_code = %v, want 139", ev.ExitCode)
	}
	if ev.StdoutTruncated == nil || !*ev.StdoutTruncated || len(*ev.Stdout) > contract.MaxCustomRunStdoutBytes || !utf8.ValidString(*ev.Stdout) {
		t.Fatalf("invalid stdout truncation: trunc=%v len=%d valid=%v", ev.StdoutTruncated, len(*ev.Stdout), utf8.ValidString(*ev.Stdout))
	}
	if ev.StderrTruncated == nil || !*ev.StderrTruncated || len(*ev.Stderr) > contract.MaxCustomRunStderrBytes {
		t.Fatalf("invalid stderr truncation: trunc=%v len=%d", ev.StderrTruncated, len(*ev.Stderr))
	}
	if len(sb.deleted) != 1 || sb.deleted[0] != "fid-sig" {
		t.Fatalf("expected fid-sig deleted, got %v", sb.deleted)
	}
}

func TestCustomRunExecutor_CollectSizeExceededMapsCleanly(t *testing.T) {
	sb := &fakeSandbox{
		results: []sandbox.RunResult{
			{Status: sandbox.StatusAccepted, WallTime: 10 * time.Millisecond, FileIDs: map[string]string{"main": "fid-ole"}},
			{
				Status:     sandbox.StatusOutputLimitExceeded,
				ExitStatus: 0,
				Files:      map[string][]byte{"stdout": []byte(strings.Repeat("A", 70000))},
				FileErrors: []sandbox.FileError{{Name: "stdout", Type: "CollectSizeExceeded"}},
			},
		},
	}
	exec := executor.NewCustomRunExecutor(sb, lang.NewDefaultRegistry(), slog.New(slog.NewTextHandler(io.Discard, nil)))

	var events []contract.ResultEvent
	env := makeCustomRunEnvelope(t, contract.CustomRunPayload{
		Language: contract.LangCPP17, SourceCode: "int main(){}", TimeLimitMS: 1000, MemoryLimitKB: 65536,
	})
	outcome, err := exec.Execute(context.Background(), env, func(_ context.Context, ev contract.ResultEvent) error {
		events = append(events, ev)
		return nil
	})
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if outcome.Verdict != contract.VerdictAC {
		t.Fatalf("verdict = %s, want AC with stdout_truncated=true", outcome.Verdict)
	}
	if events[0].StdoutTruncated == nil || !*events[0].StdoutTruncated {
		t.Fatalf("expected stdout_truncated=true, got %+v", events[0])
	}
}
