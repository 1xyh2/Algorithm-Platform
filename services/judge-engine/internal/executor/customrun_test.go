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

func TestCustomRunExecutor_Python3PrecheckAndSourceRunWithoutCachedArtifact(t *testing.T) {
	sb := &fakeSandbox{
		results: []sandbox.RunResult{
			{Status: sandbox.StatusAccepted, WallTime: 25 * time.Millisecond},
			{
				Status:      sandbox.StatusAccepted,
				CPUTime:     12 * time.Millisecond,
				MemoryBytes: 8 << 20,
				Files:       map[string][]byte{"stdout": []byte("42\n")},
			},
		},
	}
	exec := executor.NewCustomRunExecutor(sb, lang.NewDefaultRegistry(), slog.New(slog.NewTextHandler(io.Discard, nil)))

	src := "print(42)\n"
	var events []contract.ResultEvent
	env := makeCustomRunEnvelope(t, contract.CustomRunPayload{
		Language: contract.LangPython3, SourceCode: src, TimeLimitMS: 1000, MemoryLimitKB: 65536,
	})
	outcome, err := exec.Execute(context.Background(), env, func(_ context.Context, ev contract.ResultEvent) error {
		events = append(events, ev)
		return nil
	})
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if outcome.Verdict != contract.VerdictAC {
		t.Fatalf("verdict = %s, want AC", outcome.Verdict)
	}
	if len(sb.calls) != 2 {
		t.Fatalf("expected 2 sandbox calls (precheck + run), got %d", len(sb.calls))
	}
	if len(sb.calls[0].CopyOutCached) != 0 {
		t.Fatalf("python3 precheck should not request CopyOutCached, got %+v", sb.calls[0].CopyOutCached)
	}
	if string(sb.calls[1].CopyIn["main.py"].Content) != src || sb.calls[1].CopyIn["main.py"].CachedFileID != "" {
		t.Fatalf("python3 run should copy in inline source main.py, got %+v", sb.calls[1].CopyIn)
	}
	if len(sb.deleted) != 0 {
		t.Fatalf("expected 0 FileDelete calls for python3, got %v", sb.deleted)
	}
	if len(events) != 1 || events[0].Stdout == nil || *events[0].Stdout != "42\n" {
		t.Fatalf("unexpected events: %+v", events)
	}
}

func TestCustomRunExecutor_Python3SyntaxErrorMapsToCE(t *testing.T) {
	sb := &fakeSandbox{
		results: []sandbox.RunResult{
			{
				Status:     sandbox.StatusNonZeroExit,
				ExitStatus: 1,
				WallTime:   20 * time.Millisecond,
				Files:      map[string][]byte{"stderr": []byte("SyntaxError: invalid syntax\n")},
			},
		},
	}
	exec := executor.NewCustomRunExecutor(sb, lang.NewDefaultRegistry(), slog.New(slog.NewTextHandler(io.Discard, nil)))

	var events []contract.ResultEvent
	env := makeCustomRunEnvelope(t, contract.CustomRunPayload{
		Language: contract.LangPython3, SourceCode: "def broken(:\n", TimeLimitMS: 1000, MemoryLimitKB: 65536,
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
	if len(sb.calls) != 1 {
		t.Fatalf("expected run step skipped after py_compile failure, got %d sandbox calls", len(sb.calls))
	}
	if events[0].Compile == nil || events[0].Compile.OK || !strings.Contains(events[0].Compile.Message, "SyntaxError") {
		t.Fatalf("unexpected compile result: %+v", events[0].Compile)
	}
}

func TestCustomRunExecutor_Java21RuntimeMLEAndOffHeapBuffer(t *testing.T) {
	cases := []struct {
		name        string
		runResult   sandbox.RunResult
		wantVerdict contract.Verdict
	}{
		{
			name: "non-zero exit with OutOfMemoryError maps to MLE",
			runResult: sandbox.RunResult{
				Status:     sandbox.StatusNonZeroExit,
				ExitStatus: 1,
				Files:      map[string][]byte{"stderr": []byte(`Exception in thread "main" java.lang.OutOfMemoryError: Java heap space`)},
			},
			wantVerdict: contract.VerdictMLE,
		},
		{
			name: "signalled with OutOfMemoryError maps to MLE",
			runResult: sandbox.RunResult{
				Status:     sandbox.StatusSignalled,
				ExitStatus: 6,
				Files:      map[string][]byte{"stderr": []byte("java.lang.OutOfMemoryError: Metaspace")},
			},
			wantVerdict: contract.VerdictMLE,
		},
		{
			name: "collect size exceeded with OutOfMemoryError maps to MLE",
			runResult: sandbox.RunResult{
				Status:     sandbox.StatusOutputLimitExceeded,
				ExitStatus: 1,
				Files:      map[string][]byte{"stderr": []byte("java.lang.OutOfMemoryError: Java heap space")},
				FileErrors: []sandbox.FileError{{Name: "stdout", Type: "CollectSizeExceeded"}},
			},
			wantVerdict: contract.VerdictMLE,
		},
		{
			name: "time limit exceeded after worker thread OutOfMemoryError maps to MLE",
			runResult: sandbox.RunResult{
				Status:     sandbox.StatusTimeLimitExceeded,
				ExitStatus: 9,
				Files:      map[string][]byte{"stderr": []byte(`Exception in thread "Thread-0" java.lang.OutOfMemoryError: Java heap space`)},
			},
			wantVerdict: contract.VerdictMLE,
		},
		{
			name: "time limit exceeded without OOM stderr stays TLE",
			runResult: sandbox.RunResult{
				Status:     sandbox.StatusTimeLimitExceeded,
				ExitStatus: 9,
				Files:      map[string][]byte{"stderr": []byte("")},
			},
			wantVerdict: contract.VerdictTLE,
		},
		{
			name: "cgroup memory peak breach maps to MLE without OOM stderr",
			runResult: sandbox.RunResult{
				Status:      sandbox.StatusMemoryLimitExceeded,
				ExitStatus:  9,
				MemoryBytes: (64 + 96 + 2) << 20,
			},
			wantVerdict: contract.VerdictMLE,
		},
		{
			name: "non-OOM Java exception stays RE",
			runResult: sandbox.RunResult{
				Status:     sandbox.StatusNonZeroExit,
				ExitStatus: 1,
				Files:      map[string][]byte{"stderr": []byte(`Exception in thread "main" java.lang.NullPointerException`)},
			},
			wantVerdict: contract.VerdictRE,
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			sb := &fakeSandbox{
				results: []sandbox.RunResult{
					{Status: sandbox.StatusAccepted, WallTime: 100 * time.Millisecond, FileIDs: map[string]string{"Main.jar": "fid-jar"}},
					tc.runResult,
				},
			}
			exec := executor.NewCustomRunExecutor(sb, lang.NewDefaultRegistry(), slog.New(slog.NewTextHandler(io.Discard, nil)))

			var events []contract.ResultEvent
			env := makeCustomRunEnvelope(t, contract.CustomRunPayload{
				Language: contract.LangJava21, SourceCode: "public class Main {}", TimeLimitMS: 2000, MemoryLimitKB: 65536,
			})
			outcome, err := exec.Execute(context.Background(), env, func(_ context.Context, ev contract.ResultEvent) error {
				events = append(events, ev)
				return nil
			})
			if err != nil {
				t.Fatalf("unexpected error: %v", err)
			}
			if outcome.Verdict != tc.wantVerdict {
				t.Fatalf("verdict = %s, want %s", outcome.Verdict, tc.wantVerdict)
			}
			wantCgroupMem := uint64(65536*1024) + uint64(96<<20)
			if sb.calls[1].MemoryLimitBytes != wantCgroupMem {
				t.Fatalf("java21 run MemoryLimitBytes = %d, want %d (+96 MiB)", sb.calls[1].MemoryLimitBytes, wantCgroupMem)
			}
			if len(sb.deleted) != 1 || sb.deleted[0] != "fid-jar" {
				t.Fatalf("expected fid-jar deleted, got %v", sb.deleted)
			}
		})
	}
}

func TestCustomRunExecutor_GoProfilePassesGoMemLimitAndCleansUpArtifact(t *testing.T) {
	sb := &fakeSandbox{
		results: []sandbox.RunResult{
			{Status: sandbox.StatusAccepted, WallTime: 150 * time.Millisecond, FileIDs: map[string]string{"main": "fid-go"}},
			{
				Status:      sandbox.StatusAccepted,
				CPUTime:     5 * time.Millisecond,
				MemoryBytes: 4 << 20,
				Files:       map[string][]byte{"stdout": []byte("ok\n")},
			},
		},
	}
	exec := executor.NewCustomRunExecutor(sb, lang.NewDefaultRegistry(), slog.New(slog.NewTextHandler(io.Discard, nil)))

	var events []contract.ResultEvent
	env := makeCustomRunEnvelope(t, contract.CustomRunPayload{
		Language: contract.LangGo, SourceCode: "package main\nfunc main(){}\n", TimeLimitMS: 1000, MemoryLimitKB: 131072,
	})
	outcome, err := exec.Execute(context.Background(), env, func(_ context.Context, ev contract.ResultEvent) error {
		events = append(events, ev)
		return nil
	})
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if outcome.Verdict != contract.VerdictAC {
		t.Fatalf("verdict = %s, want AC", outcome.Verdict)
	}
	runEnv := strings.Join(sb.calls[1].Env, " ")
	if !strings.Contains(runEnv, "GOMAXPROCS=1") || !strings.Contains(runEnv, "GOMEMLIMIT=114085068") {
		t.Fatalf("go run env missing GOMAXPROCS/GOMEMLIMIT: %v", sb.calls[1].Env)
	}
	if len(sb.deleted) != 1 || sb.deleted[0] != "fid-go" {
		t.Fatalf("expected fid-go deleted, got %v", sb.deleted)
	}
}
