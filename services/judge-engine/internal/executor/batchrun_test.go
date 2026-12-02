package executor_test

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
	"unicode/utf8"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/executor"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/lang"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/sandbox"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/staging"
)

func strPtr(s string) *string { return &s }

func makeBatchRunEnvelope(t *testing.T, jobID string, p contract.BatchRunPayload) contract.JobEnvelope {
	t.Helper()
	raw, err := json.Marshal(p)
	if err != nil {
		t.Fatalf("marshal payload: %v", err)
	}
	return contract.JobEnvelope{
		SchemaVersion: contract.SchemaVersionV1,
		JobID:         jobID,
		CallerID:      "caller-1",
		JobType:       contract.JobTypeBatchRun,
		Priority:      contract.PriorityLow,
		ReplyTo:       "judge:results:caller-1",
		Payload:       raw,
	}
}

func TestBatchRunExecutor_CompileOnce_InlineAndStagingOutputs(t *testing.T) {
	root := t.TempDir()
	st, err := staging.NewStore(root)
	if err != nil {
		t.Fatalf("NewStore: %v", err)
	}
	if err := os.MkdirAll(filepath.Join(root, "in"), 0o755); err != nil {
		t.Fatalf("mkdir in: %v", err)
	}
	if err := os.WriteFile(filepath.Join(root, "in", "case2.in"), []byte("100 200\n"), 0o644); err != nil {
		t.Fatalf("write staging input: %v", err)
	}

	largeOut := bytes.Repeat([]byte("LARGE-OUTPUT-LINE\n"), 5000) // > 64 KiB
	sb := &fakeSandbox{
		results: []sandbox.RunResult{
			{Status: sandbox.StatusAccepted, WallTime: 80 * time.Millisecond, FileIDs: map[string]string{"main": "fid-batch-1"}},
			{
				Status:      sandbox.StatusAccepted,
				CPUTime:     12 * time.Millisecond,
				MemoryBytes: 4096 * 1024,
				Files:       map[string][]byte{"stdout": []byte("small-ok\n"), "stderr": []byte("")},
			},
			{
				Status:      sandbox.StatusAccepted,
				CPUTime:     35 * time.Millisecond,
				MemoryBytes: 8192 * 1024,
				Files:       map[string][]byte{"stdout": largeOut, "stderr": []byte(strings.Repeat("错", 6000))},
			},
		},
	}

	exec := executor.NewBatchRunExecutor(sb, lang.NewDefaultRegistry(), st, slog.New(slog.NewTextHandler(io.Discard, nil)))

	env := makeBatchRunEnvelope(t, "job-b1", contract.BatchRunPayload{
		Language:      contract.LangCPP17,
		SourceCode:    "int main(){}",
		TimeLimitMS:   1000,
		MemoryLimitKB: 65536,
		OutputDir:     "job-b1/out",
		Inputs: []contract.BatchInputItem{
			{CaseID: "c1", Inline: strPtr("1 2\n")},
			{CaseID: "c2", StagingPath: "in/case2.in"},
		},
	})

	var events []contract.ResultEvent
	outcome, err := exec.Execute(context.Background(), env, func(_ context.Context, ev contract.ResultEvent) error {
		events = append(events, ev)
		return nil
	})
	if err != nil {
		t.Fatalf("Execute error: %v", err)
	}
	if outcome.Verdict != contract.VerdictAC {
		t.Fatalf("verdict = %s, want AC", outcome.Verdict)
	}
	if len(sb.calls) != 3 {
		t.Fatalf("sandbox calls = %d, want 3 (1 compile + 2 runs)", len(sb.calls))
	}
	if string(sb.calls[1].Stdin.Content) != "1 2\n" {
		t.Fatalf("run 1 stdin = %q, want %q", string(sb.calls[1].Stdin.Content), "1 2\n")
	}
	if string(sb.calls[2].Stdin.Content) != "100 200\n" {
		t.Fatalf("run 2 stdin = %q, want %q", string(sb.calls[2].Stdin.Content), "100 200\n")
	}
	if sb.calls[1].CopyIn["main"].CachedFileID != "fid-batch-1" || sb.calls[2].CopyIn["main"].CachedFileID != "fid-batch-1" {
		t.Fatalf("expected compiled fileId reused across cases")
	}
	if len(sb.deleted) != 1 || sb.deleted[0] != "fid-batch-1" {
		t.Fatalf("expected fid-batch-1 deleted once, got %v", sb.deleted)
	}

	if len(events) != 1 || events[0].Seq != 1 || !events[0].IsFinal || events[0].EventType != contract.EventTypeFinished {
		t.Fatalf("unexpected events: %+v", events)
	}
	ev := events[0]
	if ev.Summary == nil || ev.Summary.TimeMS != 35 || ev.Summary.MemoryKB != 8192 {
		t.Fatalf("summary = %+v, want time=35 mem=8192", ev.Summary)
	}
	if len(ev.Cases) != 2 {
		t.Fatalf("len(cases) = %d, want 2", len(ev.Cases))
	}

	// Case 1: small output returned inline AND staged because output_dir was requested.
	c1 := ev.Cases[0]
	if c1.Stdout != "small-ok\n" || c1.OutputPath != "job-b1/out/c1.out" || c1.SizeBytes != 9 {
		t.Fatalf("case 1 unexpected: %+v", c1)
	}
	wantSmallSum := sha256.Sum256([]byte("small-ok\n"))
	if c1.SHA256 != hex.EncodeToString(wantSmallSum[:]) {
		t.Fatalf("case 1 sha256 = %q, want %q", c1.SHA256, hex.EncodeToString(wantSmallSum[:]))
	}

	// Case 2: large output (> 64 KiB) MUST NOT be inline; staged atomically with exact sha256.
	c2 := ev.Cases[1]
	if c2.Stdout != "" {
		t.Fatalf("case 2 should not embed >64KiB stdout inline, got len=%d", len(c2.Stdout))
	}
	if c2.OutputPath != "job-b1/out/c2.out" || c2.SizeBytes != int64(len(largeOut)) {
		t.Fatalf("case 2 metadata unexpected: %+v", c2)
	}
	wantLargeSum := sha256.Sum256(largeOut)
	if c2.SHA256 != hex.EncodeToString(wantLargeSum[:]) {
		t.Fatalf("case 2 sha256 = %q, want %q", c2.SHA256, hex.EncodeToString(wantLargeSum[:]))
	}
	if !c2.StderrTruncated || len(c2.Stderr) > contract.MaxCustomRunStderrBytes || !utf8.ValidString(c2.Stderr) {
		t.Fatalf("case 2 stderr truncation invalid: trunc=%v len=%d valid=%v", c2.StderrTruncated, len(c2.Stderr), utf8.ValidString(c2.Stderr))
	}
	stagedBytes, err := os.ReadFile(filepath.Join(root, "job-b1", "out", "c2.out"))
	if err != nil || !bytes.Equal(stagedBytes, largeOut) {
		t.Fatalf("staged c2.out mismatch (err=%v)", err)
	}
}

func TestBatchRunExecutor_LargeOutputDefaultsUnderJobDirWhenOutputDirOmitted(t *testing.T) {
	root := t.TempDir()
	st, err := staging.NewStore(root)
	if err != nil {
		t.Fatalf("NewStore: %v", err)
	}
	largeOut := bytes.Repeat([]byte("X"), contract.MaxBatchInlineStdoutBytes+10)
	sb := &fakeSandbox{
		results: []sandbox.RunResult{
			{Status: sandbox.StatusAccepted, WallTime: 10 * time.Millisecond, FileIDs: map[string]string{"main": "fid-def"}},
			{Status: sandbox.StatusAccepted, Files: map[string][]byte{"stdout": []byte("tiny")}},
			{Status: sandbox.StatusAccepted, Files: map[string][]byte{"stdout": largeOut}},
		},
	}
	exec := executor.NewBatchRunExecutor(sb, lang.NewDefaultRegistry(), st, slog.New(slog.NewTextHandler(io.Discard, nil)))
	env := makeBatchRunEnvelope(t, "job-default-dir", contract.BatchRunPayload{
		Language:      contract.LangCPP17,
		SourceCode:    "int main(){}",
		TimeLimitMS:   1000,
		MemoryLimitKB: 65536,
		Inputs: []contract.BatchInputItem{
			{CaseID: "small", Inline: strPtr("")},
			{CaseID: "big", Inline: strPtr("")},
		},
	})

	var events []contract.ResultEvent
	if _, err := exec.Execute(context.Background(), env, func(_ context.Context, ev contract.ResultEvent) error {
		events = append(events, ev)
		return nil
	}); err != nil {
		t.Fatalf("Execute error: %v", err)
	}

	c0 := events[0].Cases[0]
	if c0.Stdout != "tiny" || c0.OutputPath != "" {
		t.Fatalf("small case without output_dir should stay inline only, got %+v", c0)
	}
	c1 := events[0].Cases[1]
	if c1.Stdout != "" || c1.OutputPath != "job-default-dir/big.out" || c1.SizeBytes != int64(len(largeOut)) {
		t.Fatalf("large case without output_dir should stage under <job_id>/, got %+v", c1)
	}
}

func TestBatchRunExecutor_StopOnFirstFailure_OLE_And_CE(t *testing.T) {
	root := t.TempDir()
	st, err := staging.NewStore(root)
	if err != nil {
		t.Fatalf("NewStore: %v", err)
	}

	// 1. CE emits single finished CE event and does not execute any cases.
	sbCE := &fakeSandbox{
		results: []sandbox.RunResult{
			{Status: sandbox.StatusNonZeroExit, ExitStatus: 1, Files: map[string][]byte{"stderr": []byte("syntax error")}},
		},
	}
	execCE := executor.NewBatchRunExecutor(sbCE, lang.NewDefaultRegistry(), st, slog.New(slog.NewTextHandler(io.Discard, nil)))
	var ceEvents []contract.ResultEvent
	outCE, err := execCE.Execute(context.Background(), makeBatchRunEnvelope(t, "job-ce", contract.BatchRunPayload{
		Language: contract.LangCPP17, SourceCode: "bad", TimeLimitMS: 1000, MemoryLimitKB: 65536,
		Inputs: []contract.BatchInputItem{{CaseID: "1", Inline: strPtr("")}},
	}), func(_ context.Context, ev contract.ResultEvent) error {
		ceEvents = append(ceEvents, ev)
		return nil
	})
	if err != nil || outCE.Verdict != contract.VerdictCE || len(sbCE.calls) != 1 || len(ceEvents) != 1 || ceEvents[0].Compile.OK {
		t.Fatalf("unexpected CE result: out=%+v calls=%d events=%+v err=%v", outCE, len(sbCE.calls), ceEvents, err)
	}

	// 2. StopOnFirstFailure stops after OLE case and skips remaining cases.
	sbStop := &fakeSandbox{
		results: []sandbox.RunResult{
			{Status: sandbox.StatusAccepted, FileIDs: map[string]string{"main": "fid-stop"}},
			{Status: sandbox.StatusAccepted, Files: map[string][]byte{"stdout": []byte("ok")}},
			{
				Status:     sandbox.StatusOutputLimitExceeded,
				FileErrors: []sandbox.FileError{{Name: "stdout", Type: "CollectSizeExceeded"}},
				Files:      map[string][]byte{"stdout": []byte("truncated-64m")},
			},
			{Status: sandbox.StatusAccepted, Files: map[string][]byte{"stdout": []byte("should-not-run")}},
		},
	}
	execStop := executor.NewBatchRunExecutor(sbStop, lang.NewDefaultRegistry(), st, slog.New(slog.NewTextHandler(io.Discard, nil)))
	var stopEvents []contract.ResultEvent
	outStop, err := execStop.Execute(context.Background(), makeBatchRunEnvelope(t, "job-stop", contract.BatchRunPayload{
		Language: contract.LangCPP17, SourceCode: "int main(){}", TimeLimitMS: 1000, MemoryLimitKB: 65536,
		StopOnFirstFailure: true,
		Inputs: []contract.BatchInputItem{
			{CaseID: "1", Inline: strPtr("a")},
			{CaseID: "2", Inline: strPtr("b")},
			{CaseID: "3", Inline: strPtr("c")},
		},
	}), func(_ context.Context, ev contract.ResultEvent) error {
		stopEvents = append(stopEvents, ev)
		return nil
	})
	if err != nil || outStop.Verdict != contract.VerdictOLE {
		t.Fatalf("stop_on_first_failure OLE: out=%+v err=%v", outStop, err)
	}
	if len(sbStop.calls) != 3 {
		t.Fatalf("expected 3 sandbox calls (compile + 2 cases), got %d", len(sbStop.calls))
	}
	if len(stopEvents[0].Cases) != 2 || stopEvents[0].Cases[1].Verdict != contract.VerdictOLE || stopEvents[0].Cases[1].Stdout != "" {
		t.Fatalf("unexpected stop_on_first_failure cases: %+v", stopEvents[0].Cases)
	}
	if len(sbStop.deleted) != 1 || sbStop.deleted[0] != "fid-stop" {
		t.Fatalf("expected fid-stop deleted, got %v", sbStop.deleted)
	}
}

func TestBatchRunExecutor_UpfrontPathTraversalRejectsWithSEBeforeCompile(t *testing.T) {
	root := t.TempDir()
	st, err := staging.NewStore(root)
	if err != nil {
		t.Fatalf("NewStore: %v", err)
	}

	sb := &fakeSandbox{}
	exec := executor.NewBatchRunExecutor(sb, lang.NewDefaultRegistry(), st, slog.New(slog.NewTextHandler(io.Discard, nil)))

	cases := []struct {
		name    string
		payload contract.BatchRunPayload
	}{
		{
			name: "staging_path traversal",
			payload: contract.BatchRunPayload{
				Language: contract.LangCPP17, SourceCode: "int main(){}", TimeLimitMS: 1000, MemoryLimitKB: 65536,
				Inputs: []contract.BatchInputItem{{CaseID: "1", StagingPath: "../etc/passwd"}},
			},
		},
		{
			name: "output_dir traversal",
			payload: contract.BatchRunPayload{
				Language: contract.LangCPP17, SourceCode: "int main(){}", TimeLimitMS: 1000, MemoryLimitKB: 65536,
				OutputDir: "../escape",
				Inputs:    []contract.BatchInputItem{{CaseID: "1", Inline: strPtr("")}},
			},
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			var events []contract.ResultEvent
			out, err := exec.Execute(context.Background(), makeBatchRunEnvelope(t, "job-trav", tc.payload), func(_ context.Context, ev contract.ResultEvent) error {
				events = append(events, ev)
				return nil
			})
			if err != nil {
				t.Fatalf("unexpected error: %v", err)
			}
			if out.Verdict != contract.VerdictSE || len(events) != 1 || events[0].Verdict != contract.VerdictSE || !events[0].IsFinal {
				t.Fatalf("expected terminal SE, got out=%+v events=%+v", out, events)
			}
			if len(sb.calls) != 0 {
				t.Fatalf("expected 0 sandbox calls when upfront path validation fails, got %d", len(sb.calls))
			}
		})
	}
}
