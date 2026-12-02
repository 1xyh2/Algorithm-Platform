package executor_test

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/checker"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/executor"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/lang"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/sandbox"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/store"
)

type stubStore struct {
	bundle *store.TestBundle
	err    error
}

func (s *stubStore) LoadBundle(_ context.Context, _ contract.TestBundleRef) (*store.TestBundle, error) {
	if s.err != nil {
		return nil, s.err
	}
	return s.bundle, nil
}

func makeSubmissionEnvelope(t *testing.T, p contract.SubmissionPayload) contract.JobEnvelope {
	t.Helper()
	raw, err := json.Marshal(p)
	if err != nil {
		t.Fatalf("marshal submission payload: %v", err)
	}
	return contract.JobEnvelope{
		SchemaVersion: contract.SchemaVersionV1,
		JobID:         "sub-1",
		CallerID:      "caller-1",
		JobType:       contract.JobTypeSubmission,
		ReplyTo:       "judge:results:caller-1",
		Payload:       raw,
	}
}

func TestSubmissionExecutor_MultiCaseAC_MonotonicSeqLocalFileAndCleanup(t *testing.T) {
	dir := t.TempDir()
	out1 := filepath.Join(dir, "001.out")
	out2 := filepath.Join(dir, "002.out")
	if err := os.WriteFile(out1, []byte("3\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(out2, []byte("7\n"), 0o644); err != nil {
		t.Fatal(err)
	}

	bundle := &store.TestBundle{
		BundleID: "prob-1",
		Version:  "v1",
		Cases: []store.TestCase{
			{CaseID: "001", InputPath: "/data/testcases/prob-1/v1/cases/001.in", OutputPath: out1, Weight: 1.0},
			{CaseID: "002", InputPath: "/data/testcases/prob-1/v1/cases/002.in", OutputPath: out2, Weight: 2.0},
		},
	}

	sb := &fakeSandbox{
		results: []sandbox.RunResult{
			{Status: sandbox.StatusAccepted, WallTime: 100 * time.Millisecond, FileIDs: map[string]string{"main": "fid-sub-1"}},
			{Status: sandbox.StatusAccepted, CPUTime: 10 * time.Millisecond, MemoryBytes: 4096 * 1024, Files: map[string][]byte{"stdout": []byte("3 \r\n\n")}},
			{Status: sandbox.StatusAccepted, CPUTime: 25 * time.Millisecond, MemoryBytes: 8192 * 1024, Files: map[string][]byte{"stdout": []byte("7\n")}},
		},
	}

	exec := executor.NewSubmissionExecutor(sb, lang.NewDefaultRegistry(), &stubStore{bundle: bundle}, checker.NewRouter(), slog.New(slog.NewTextHandler(io.Discard, nil)))

	var events []contract.ResultEvent
	var deletedBeforeFinal bool
	env := makeSubmissionEnvelope(t, contract.SubmissionPayload{
		Language:      contract.LangCPP17,
		SourceCode:    "int main(){}",
		TimeLimitMS:   1000,
		MemoryLimitKB: 65536,
		TestBundle:    contract.TestBundleRef{BundleID: "prob-1", Version: "v1"},
	})

	outcome, err := exec.Execute(context.Background(), env, func(_ context.Context, ev contract.ResultEvent) error {
		if ev.IsFinal {
			sb.mu.Lock()
			deletedBeforeFinal = len(sb.deleted) == 1 && sb.deleted[0] == "fid-sub-1"
			sb.mu.Unlock()
		}
		events = append(events, ev)
		return nil
	})
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if outcome.Verdict != contract.VerdictAC {
		t.Fatalf("outcome verdict = %s, want AC", outcome.Verdict)
	}
	if !deletedBeforeFinal {
		t.Fatalf("expected compiled fileId to be deleted before emitting finished")
	}

	// Verify 4 events: compiling (1) -> progress 001 (2) -> progress 002 (3) -> finished (4).
	if len(events) != 4 {
		t.Fatalf("expected 4 events, got %d: %+v", len(events), events)
	}
	for i, ev := range events {
		if ev.Seq != i+1 {
			t.Fatalf("event %d seq = %d, want %d", i, ev.Seq, i+1)
		}
		if ev.IsFinal != (i == len(events)-1) {
			t.Fatalf("event %d is_final = %v, want %v", i, ev.IsFinal, i == len(events)-1)
		}
	}
	if events[0].EventType != contract.EventTypeCompiling {
		t.Fatalf("event 0 type = %s, want compiling", events[0].EventType)
	}
	if events[1].EventType != contract.EventTypeTestcaseProgress || events[1].Case == nil || events[1].Case.CaseID != "001" {
		t.Fatalf("event 1 unexpected: %+v", events[1])
	}
	if events[2].EventType != contract.EventTypeTestcaseProgress || events[2].Case == nil || events[2].Case.CaseID != "002" {
		t.Fatalf("event 2 unexpected: %+v", events[2])
	}
	fin := events[3]
	if fin.EventType != contract.EventTypeFinished || fin.Verdict != contract.VerdictAC {
		t.Fatalf("final event unexpected: %+v", fin)
	}
	if fin.Compile == nil || !fin.Compile.OK || fin.Summary == nil || *fin.Summary.RawScore != 3.0 || *fin.Summary.MaxScore != 3.0 {
		t.Fatalf("final summary/compile unexpected: compile=%+v summary=%+v", fin.Compile, fin.Summary)
	}
	if fin.Summary.TimeMS != 25 || fin.Summary.MemoryKB != 8192 {
		t.Fatalf("final summary time/mem = (%d, %d), want (25, 8192)", fin.Summary.TimeMS, fin.Summary.MemoryKB)
	}

	// Verify LocalFile zero-copy stdin & CachedFileID binary reuse.
	if len(sb.calls) != 3 {
		t.Fatalf("expected 3 sandbox calls (1 compile + 2 runs), got %d", len(sb.calls))
	}
	if sb.calls[1].Stdin.LocalPath != "/data/testcases/prob-1/v1/cases/001.in" ||
		sb.calls[2].Stdin.LocalPath != "/data/testcases/prob-1/v1/cases/002.in" {
		t.Fatalf("expected LocalPath stdin, got %+v and %+v", sb.calls[1].Stdin, sb.calls[2].Stdin)
	}
	if sb.calls[1].StdoutMaxBytes != contract.MaxOutputLimitBytes || !sb.calls[1].EnforceStdoutLimit {
		t.Fatalf("StdoutMaxBytes = %d EnforceStdoutLimit = %v, want %d and true", sb.calls[1].StdoutMaxBytes, sb.calls[1].EnforceStdoutLimit, contract.MaxOutputLimitBytes)
	}
	if sb.calls[1].CopyIn["main"].CachedFileID != "fid-sub-1" || sb.calls[2].CopyIn["main"].CachedFileID != "fid-sub-1" {
		t.Fatalf("expected cached fileId reuse across cases")
	}
}

func TestSubmissionExecutor_CE_SkipsProgressEvents(t *testing.T) {
	bundle := &store.TestBundle{
		BundleID: "prob-1",
		Version:  "v1",
		Cases:    []store.TestCase{{CaseID: "001", Weight: 10}},
	}
	sb := &fakeSandbox{
		results: []sandbox.RunResult{
			{
				Status:     sandbox.StatusNonZeroExit,
				ExitStatus: 1,
				WallTime:   40 * time.Millisecond,
				Files:      map[string][]byte{"stderr": []byte("main.cpp:1:1: error: bad syntax")},
			},
		},
	}

	exec := executor.NewSubmissionExecutor(sb, lang.NewDefaultRegistry(), &stubStore{bundle: bundle}, checker.NewRouter(), slog.New(slog.NewTextHandler(io.Discard, nil)))
	var events []contract.ResultEvent
	env := makeSubmissionEnvelope(t, contract.SubmissionPayload{
		Language:      contract.LangCPP17,
		SourceCode:    "broken",
		TimeLimitMS:   1000,
		MemoryLimitKB: 65536,
		TestBundle:    contract.TestBundleRef{BundleID: "prob-1", Version: "v1"},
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
	if len(events) != 2 {
		t.Fatalf("expected exactly 2 events (compiling + finished), got %d: %+v", len(events), events)
	}
	if events[0].EventType != contract.EventTypeCompiling || events[0].Seq != 1 || events[0].IsFinal {
		t.Fatalf("event 0 unexpected: %+v", events[0])
	}
	if events[1].EventType != contract.EventTypeFinished || events[1].Seq != 2 || !events[1].IsFinal || events[1].Verdict != contract.VerdictCE {
		t.Fatalf("event 1 unexpected: %+v", events[1])
	}
	if events[1].Compile == nil || events[1].Compile.OK || events[1].Compile.Message == "" {
		t.Fatalf("expected CE compile details, got %+v", events[1].Compile)
	}
}

func TestSubmissionExecutor_StopOnFirstFailureAndOLE(t *testing.T) {
	dir := t.TempDir()
	out1 := filepath.Join(dir, "001.out")
	out2 := filepath.Join(dir, "002.out")
	_ = os.WriteFile(out1, []byte("ok\n"), 0o644)
	_ = os.WriteFile(out2, []byte("ok\n"), 0o644)

	bundle := &store.TestBundle{
		BundleID: "prob-ole",
		Version:  "v1",
		Subtasks: []store.Subtask{
			{SubtaskID: "st1", MaxScore: 50},
			{SubtaskID: "st2", MaxScore: 50},
		},
		Cases: []store.TestCase{
			{CaseID: "001", SubtaskID: "st1", InputPath: "/data/testcases/p/v1/001.in", OutputPath: out1},
			{CaseID: "002", SubtaskID: "st2", InputPath: "/data/testcases/p/v1/002.in", OutputPath: out2},
			{CaseID: "003", SubtaskID: "st2", InputPath: "/data/testcases/p/v1/003.in", OutputPath: out2},
		},
	}

	sb := &fakeSandbox{
		results: []sandbox.RunResult{
			{Status: sandbox.StatusAccepted, FileIDs: map[string]string{"main": "fid-ole"}},
			{
				// Stderr-only CollectSizeExceeded with exit 0 should NOT be OLE -> proceeds to checker -> AC.
				Status:     sandbox.StatusOutputLimitExceeded,
				ExitStatus: 0,
				Files:      map[string][]byte{"stdout": []byte("ok\n")},
				FileErrors: []sandbox.FileError{{Name: "stderr", Type: "CollectSizeExceeded"}},
			},
			{
				// Stdout CollectSizeExceeded even alongside TLE must classify as OLE.
				Status:     sandbox.StatusTimeLimitExceeded,
				FileErrors: []sandbox.FileError{{Name: "stdout", Type: "CollectSizeExceeded"}},
			},
		},
	}

	exec := executor.NewSubmissionExecutor(sb, lang.NewDefaultRegistry(), &stubStore{bundle: bundle}, checker.NewRouter(), slog.New(slog.NewTextHandler(io.Discard, nil)))
	var events []contract.ResultEvent
	env := makeSubmissionEnvelope(t, contract.SubmissionPayload{
		Language:           contract.LangCPP17,
		SourceCode:         "int main(){}",
		TimeLimitMS:        1000,
		MemoryLimitKB:      65536,
		TestBundle:         contract.TestBundleRef{BundleID: "prob-ole", Version: "v1"},
		StopOnFirstFailure: true,
	})

	outcome, err := exec.Execute(context.Background(), env, func(_ context.Context, ev contract.ResultEvent) error {
		events = append(events, ev)
		return nil
	})
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if outcome.Verdict != contract.VerdictOLE {
		t.Fatalf("verdict = %s, want OLE", outcome.Verdict)
	}
	// compiling (1), case 001 (2), case 002 OLE (3), finished (4) -> case 003 skipped!
	if len(events) != 4 {
		t.Fatalf("expected 4 events (case 003 short-circuited), got %d", len(events))
	}
	fin := events[3]
	if len(fin.Cases) != 2 || fin.Cases[0].Verdict != contract.VerdictAC || fin.Cases[1].Verdict != contract.VerdictOLE {
		t.Fatalf("unexpected cases: %+v", fin.Cases)
	}
	if *fin.Summary.RawScore != 50.0 || *fin.Summary.MaxScore != 100.0 {
		t.Fatalf("score = %v / %v, want 50 / 100", *fin.Summary.RawScore, *fin.Summary.MaxScore)
	}
	if len(sb.calls) != 3 || len(sb.deleted) != 1 || sb.deleted[0] != "fid-ole" {
		t.Fatalf("expected 3 sandbox calls and fid-ole deleted, got calls=%d deleted=%v", len(sb.calls), sb.deleted)
	}
}

func TestSubmissionExecutor_Python3InterpretedAndJava21RuntimeMLE(t *testing.T) {
	dir := t.TempDir()
	out1 := filepath.Join(dir, "001.out")
	if err := os.WriteFile(out1, []byte("42\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	bundle := &store.TestBundle{
		BundleID: "prob-lang",
		Version:  "v1",
		Cases: []store.TestCase{
			{CaseID: "001", InputPath: "/data/testcases/prob-lang/v1/cases/001.in", OutputPath: out1, Weight: 1.0},
		},
	}

	t.Run("python3 uses CopyInSourceName without cached artifact", func(t *testing.T) {
		sb := &fakeSandbox{
			results: []sandbox.RunResult{
				{Status: sandbox.StatusAccepted, WallTime: 20 * time.Millisecond},
				{Status: sandbox.StatusAccepted, CPUTime: 15 * time.Millisecond, MemoryBytes: 4096 * 1024, Files: map[string][]byte{"stdout": []byte("42\n")}},
			},
		}
		exec := executor.NewSubmissionExecutor(sb, lang.NewDefaultRegistry(), &stubStore{bundle: bundle}, checker.NewRouter(), slog.New(slog.NewTextHandler(io.Discard, nil)))
		src := "print(42)\n"
		env := makeSubmissionEnvelope(t, contract.SubmissionPayload{
			Language:      contract.LangPython3,
			SourceCode:    src,
			TimeLimitMS:   1000,
			MemoryLimitKB: 65536,
			TestBundle:    contract.TestBundleRef{BundleID: "prob-lang", Version: "v1"},
		})

		outcome, err := exec.Execute(context.Background(), env, func(_ context.Context, _ contract.ResultEvent) error { return nil })
		if err != nil || outcome.Verdict != contract.VerdictAC {
			t.Fatalf("expected AC for python3, got verdict=%s err=%v", outcome.Verdict, err)
		}
		if len(sb.calls) != 2 {
			t.Fatalf("expected 2 sandbox calls, got %d", len(sb.calls))
		}
		if len(sb.calls[0].CopyOutCached) != 0 {
			t.Fatalf("expected no CopyOutCached for python3 compile, got %+v", sb.calls[0].CopyOutCached)
		}
		if string(sb.calls[1].CopyIn["main.py"].Content) != src {
			t.Fatalf("expected main.py source content in run CopyIn, got %+v", sb.calls[1].CopyIn)
		}
		if len(sb.deleted) != 0 {
			t.Fatalf("expected no FileDelete calls for python3, got %v", sb.deleted)
		}
	})

	for _, tc := range []struct {
		name   string
		status sandbox.Status
	}{
		{name: "java21 OutOfMemoryError on TLE classifies as MLE", status: sandbox.StatusTimeLimitExceeded},
		{name: "java21 OutOfMemoryError on NonZeroExit classifies as MLE", status: sandbox.StatusNonZeroExit},
	} {
		t.Run(tc.name, func(t *testing.T) {
			sb := &fakeSandbox{
				results: []sandbox.RunResult{
					{Status: sandbox.StatusAccepted, WallTime: 50 * time.Millisecond, FileIDs: map[string]string{"Main.jar": "fid-jar"}},
					{
						Status:     tc.status,
						ExitStatus: 1,
						Files: map[string][]byte{
							"stderr": []byte("Exception in thread \"main\" java.lang.OutOfMemoryError: Java heap space\n"),
						},
					},
				},
			}
			exec := executor.NewSubmissionExecutor(sb, lang.NewDefaultRegistry(), &stubStore{bundle: bundle}, checker.NewRouter(), slog.New(slog.NewTextHandler(io.Discard, nil)))
			env := makeSubmissionEnvelope(t, contract.SubmissionPayload{
				Language:      contract.LangJava21,
				SourceCode:    "public class Main { public static void main(String[] a) {} }",
				TimeLimitMS:   1000,
				MemoryLimitKB: 65536,
				TestBundle:    contract.TestBundleRef{BundleID: "prob-lang", Version: "v1"},
			})

			var finalEv contract.ResultEvent
			outcome, err := exec.Execute(context.Background(), env, func(_ context.Context, ev contract.ResultEvent) error {
				if ev.IsFinal {
					finalEv = ev
				}
				return nil
			})
			if err != nil || outcome.Verdict != contract.VerdictMLE {
				t.Fatalf("expected MLE, got verdict=%s err=%v", outcome.Verdict, err)
			}
			if len(finalEv.Cases) != 1 || finalEv.Cases[0].Verdict != contract.VerdictMLE {
				t.Fatalf("expected single MLE case result, got %+v", finalEv.Cases)
			}
			if len(sb.deleted) != 1 || sb.deleted[0] != "fid-jar" {
				t.Fatalf("expected Main.jar cached file cleanup, got %v", sb.deleted)
			}
		})
	}
}

func TestSubmissionExecutor_CheckerOverrideAndStoreErrorSE(t *testing.T) {
	dir := t.TempDir()
	out1 := filepath.Join(dir, "001.out")
	_ = os.WriteFile(out1, []byte("3.14159\n"), 0o644)

	t.Run("payload checker overrides manifest checker", func(t *testing.T) {
		bundle := &store.TestBundle{
			BundleID: "prob-f",
			Version:  "v1",
			Checker:  &contract.CheckerSpec{Mode: contract.CheckerModeStandard},
			Cases:    []store.TestCase{{CaseID: "001", InputPath: "/data/testcases/p/v1/001.in", OutputPath: out1, Weight: 1.0}},
		}
		sb := &fakeSandbox{
			results: []sandbox.RunResult{
				{Status: sandbox.StatusAccepted, FileIDs: map[string]string{"main": "fid-f"}},
				{Status: sandbox.StatusAccepted, Files: map[string][]byte{"stdout": []byte("3.14160\n")}},
			},
		}
		exec := executor.NewSubmissionExecutor(sb, lang.NewDefaultRegistry(), &stubStore{bundle: bundle}, checker.NewRouter(), slog.New(slog.NewTextHandler(io.Discard, nil)))
		var events []contract.ResultEvent
		env := makeSubmissionEnvelope(t, contract.SubmissionPayload{
			Language:      contract.LangCPP17,
			SourceCode:    "int main(){}",
			TimeLimitMS:   1000,
			MemoryLimitKB: 65536,
			TestBundle:    contract.TestBundleRef{BundleID: "prob-f", Version: "v1"},
			Checker:       &contract.CheckerSpec{Mode: contract.CheckerModeFloatTolerance, Eps: 1e-4},
		})
		outcome, err := exec.Execute(context.Background(), env, func(_ context.Context, ev contract.ResultEvent) error {
			events = append(events, ev)
			return nil
		})
		if err != nil || outcome.Verdict != contract.VerdictAC {
			t.Fatalf("expected AC with float_tolerance override, got verdict=%s err=%v", outcome.Verdict, err)
		}
	})

	t.Run("bundle store error emits single SE without compiling", func(t *testing.T) {
		sb := &fakeSandbox{}
		exec := executor.NewSubmissionExecutor(sb, lang.NewDefaultRegistry(), &stubStore{err: errors.New("invalid_path: traversal")}, checker.NewRouter(), slog.New(slog.NewTextHandler(io.Discard, nil)))
		var events []contract.ResultEvent
		env := makeSubmissionEnvelope(t, contract.SubmissionPayload{
			Language:      contract.LangCPP17,
			SourceCode:    "int main(){}",
			TimeLimitMS:   1000,
			MemoryLimitKB: 65536,
			TestBundle:    contract.TestBundleRef{BundleID: "../etc", Version: "v1"},
		})
		outcome, err := exec.Execute(context.Background(), env, func(_ context.Context, ev contract.ResultEvent) error {
			events = append(events, ev)
			return nil
		})
		if err != nil || outcome.Verdict != contract.VerdictSE {
			t.Fatalf("expected SE, got verdict=%s err=%v", outcome.Verdict, err)
		}
		if len(events) != 1 || events[0].Seq != 1 || !events[0].IsFinal || events[0].Verdict != contract.VerdictSE {
			t.Fatalf("unexpected events: %+v", events)
		}
		if len(sb.calls) != 0 {
			t.Fatalf("expected 0 sandbox calls when bundle load fails")
		}
	})

	t.Run("custom_spj override without bundle spj_source emits SE before compiling", func(t *testing.T) {
		bundle := &store.TestBundle{
			BundleID: "prob-nospj",
			Version:  "v1",
			Cases:    []store.TestCase{{CaseID: "001", InputPath: "/data/testcases/p/v1/001.in", OutputPath: out1, Weight: 1.0}},
		}
		sb := &fakeSandbox{}
		router := checker.NewRouter()
		exec := executor.NewSubmissionExecutor(sb, lang.NewDefaultRegistry(), &stubStore{bundle: bundle}, router, slog.New(slog.NewTextHandler(io.Discard, nil)))
		var events []contract.ResultEvent
		env := makeSubmissionEnvelope(t, contract.SubmissionPayload{
			Language:      contract.LangCPP17,
			SourceCode:    "int main(){}",
			TimeLimitMS:   1000,
			MemoryLimitKB: 65536,
			TestBundle:    contract.TestBundleRef{BundleID: "prob-nospj", Version: "v1"},
			Checker:       &contract.CheckerSpec{Mode: contract.CheckerModeCustomSPJ},
		})
		outcome, err := exec.Execute(context.Background(), env, func(_ context.Context, ev contract.ResultEvent) error {
			events = append(events, ev)
			return nil
		})
		if err != nil || outcome.Verdict != contract.VerdictSE {
			t.Fatalf("expected SE, got verdict=%s err=%v", outcome.Verdict, err)
		}
		if len(events) != 1 || events[0].Verdict != contract.VerdictSE || len(sb.calls) != 0 {
			t.Fatalf("expected single SE without sandbox calls, got events=%+v calls=%d", events, len(sb.calls))
		}
	})
}
