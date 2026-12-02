//go:build integration

package integration

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
	"unicode/utf8"

	"github.com/redis/go-redis/v9"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/sandbox/gojudge"
)

type batchTestEnv struct {
	rdb           *redis.Client
	sandbox       *gojudge.Client
	stagingRoot   string
	testcasesRoot string
	runPrefix     string
}

func setupBatchEnv(t *testing.T) *batchTestEnv {
	t.Helper()

	redisAddr := batchEnvOr("JUDGE_REDIS_MQ_ADDR", "redis-mq:6379")
	redisPass := os.Getenv("REDIS_MQ_PASSWORD")
	if redisPass == "" {
		t.Fatal("REDIS_MQ_PASSWORD is required")
	}
	sandboxAddr := batchEnvOr("JUDGE_SANDBOX_GRPC_ADDR", "judge-sandbox:5051")
	sandboxToken := os.Getenv("JUDGE_SANDBOX_AUTH_TOKEN")
	if sandboxToken == "" {
		t.Fatal("JUDGE_SANDBOX_AUTH_TOKEN is required")
	}

	rdb := redis.NewClient(&redis.Options{
		Addr:     redisAddr,
		Password: redisPass,
	})
	t.Cleanup(func() { _ = rdb.Close() })

	sb, err := gojudge.New(sandboxAddr, sandboxToken)
	if err != nil {
		t.Fatalf("create sandbox client: %v", err)
	}
	t.Cleanup(func() { _ = sb.Close() })

	return &batchTestEnv{
		rdb:           rdb,
		sandbox:       sb,
		stagingRoot:   batchEnvOr("JUDGE_STAGING_ROOT", "/data/staging"),
		testcasesRoot: batchEnvOr("JUDGE_TESTCASES_ROOT", "/data/testcases"),
		runPrefix:     fmt.Sprintf("s1batch-%d", time.Now().UnixNano()),
	}
}

func batchEnvOr(key, fallback string) string {
	if v := strings.TrimSpace(os.Getenv(key)); v != "" {
		return v
	}
	return fallback
}

func batchStrPtr(s string) *string { return &s }

func (e *batchTestEnv) enqueueBatchRun(t *testing.T, jobID string, payload contract.BatchRunPayload, timeout time.Duration) (contract.ResultEvent, string) {
	t.Helper()
	replyTo := fmt.Sprintf("judge:results:%s", jobID)

	rawPayload, err := json.Marshal(payload)
	if err != nil {
		t.Fatalf("marshal batch_run payload: %v", err)
	}
	env := contract.JobEnvelope{
		SchemaVersion: contract.SchemaVersionV1,
		ContentType:   contract.ContentTypeJSON,
		JobID:         jobID,
		CallerID:      "s1-batch-integration",
		JobType:       contract.JobTypeBatchRun,
		Priority:      contract.PriorityLow,
		ReplyTo:       replyTo,
		CreatedAt:     time.Now().UTC().Format(time.RFC3339),
		Payload:       rawPayload,
	}
	rawEnv, err := json.Marshal(env)
	if err != nil {
		t.Fatalf("marshal job envelope: %v", err)
	}
	return e.enqueueRawLowAndWait(t, jobID, replyTo, rawEnv, timeout)
}

func (e *batchTestEnv) enqueueRawLowAndWait(t *testing.T, wantJobID, replyTo string, rawEnv []byte, timeout time.Duration) (contract.ResultEvent, string) {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()

	if err := e.rdb.XAdd(ctx, &redis.XAddArgs{
		Stream: contract.StreamJobsLow,
		ID:     "*",
		Values: map[string]any{"payload": string(rawEnv)},
	}).Err(); err != nil {
		t.Fatalf("XADD %s failed: %v", contract.StreamJobsLow, err)
	}

	deadline := time.Now().Add(timeout)
	for time.Now().Before(deadline) {
		remaining := time.Until(deadline)
		block := 2 * time.Second
		if remaining < block {
			block = remaining
		}
		streams, err := e.rdb.XRead(ctx, &redis.XReadArgs{
			Streams: []string{replyTo, "0-0"},
			Count:   10,
			Block:   block,
		}).Result()
		if err == redis.Nil {
			continue
		}
		if err != nil {
			t.Fatalf("XREAD %s failed: %v", replyTo, err)
		}
		for _, s := range streams {
			if len(s.Messages) != 1 {
				t.Fatalf("expected exactly 1 terminal event on %s, got %d", replyTo, len(s.Messages))
			}
			rawMsg, ok := s.Messages[0].Values["payload"].(string)
			if !ok {
				t.Fatalf("missing string payload in result stream %s: %+v", replyTo, s.Messages[0].Values)
			}
			var ev contract.ResultEvent
			if err := json.Unmarshal([]byte(rawMsg), &ev); err != nil {
				t.Fatalf("unmarshal result event: %v (raw=%s)", err, rawMsg)
			}
			if ev.SchemaVersion != contract.SchemaVersionV1 {
				t.Fatalf("schema_version = %q, want %q", ev.SchemaVersion, contract.SchemaVersionV1)
			}
			if ev.JobID != wantJobID {
				t.Fatalf("job_id = %q, want %q", ev.JobID, wantJobID)
			}
			if ev.Seq != 1 || ev.EventType != contract.EventTypeFinished || !ev.IsFinal {
				t.Fatalf("expected single finished event (seq=1, is_final=true), got seq=%d type=%s final=%v",
					ev.Seq, ev.EventType, ev.IsFinal)
			}
			return ev, rawMsg
		}
	}

	t.Fatalf("timed out waiting for result on %s (job_id=%s)", replyTo, wantJobID)
	return contract.ResultEvent{}, ""
}

func (e *batchTestEnv) assertNoCachedFiles(t *testing.T) {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	files, err := e.sandbox.FileList(ctx)
	if err != nil {
		t.Fatalf("sandbox FileList failed: %v", err)
	}
	if len(files) != 0 {
		t.Fatalf("expected 0 leaked cached fileIDs in judge-sandbox, found %v", files)
	}
}

func (e *batchTestEnv) assertZeroPendingLow(t *testing.T) {
	t.Helper()
	deadline := time.Now().Add(3 * time.Second)
	for time.Now().Before(deadline) {
		ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
		pending, err := e.rdb.XPending(ctx, contract.StreamJobsLow, contract.ConsumerGroupWorkers).Result()
		cancel()
		if err != nil {
			t.Fatalf("XPENDING failed: %v", err)
		}
		if pending.Count == 0 {
			return
		}
		time.Sleep(100 * time.Millisecond)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	pending, _ := e.rdb.XPending(ctx, contract.StreamJobsLow, contract.ConsumerGroupWorkers).Result()
	t.Fatalf("expected 0 pending messages in %s/%s, got %+v", contract.StreamJobsLow, contract.ConsumerGroupWorkers, pending)
}

func TestBatchRun_InlineAndStagingInputs_SmallAndLargeOutputs(t *testing.T) {
	env := setupBatchEnv(t)

	// Seed staging input files shared via /data/staging.
	inRelDir := filepath.Join(env.runPrefix, "inputs")
	inAbsDir := filepath.Join(env.stagingRoot, inRelDir)
	if err := os.MkdirAll(inAbsDir, 0o755); err != nil {
		t.Fatalf("mkdir staging inputs: %v", err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(filepath.Join(env.stagingRoot, env.runPrefix)) })

	const largeSize = 256 * 1024 // 256 KiB (> 64 KiB threshold)
	if err := os.WriteFile(filepath.Join(inAbsDir, "large.in"), []byte(fmt.Sprintf("%d\n", largeSize)), 0o644); err != nil {
		t.Fatalf("write large.in: %v", err)
	}

	src := `#include <cstdio>
#include <iostream>
#include <string>

int main() {
  long long n = -1;
  if (!(std::cin >> n)) {
    std::cout << "empty-stdin-ok\n";
    return 0;
  }
  if (n == 42) {
    std::cout << "small-42\n";
    return 0;
  }
  std::string chunk(4096, 'A');
  for (size_t i = 0; i < chunk.size(); ++i) {
    chunk[i] = static_cast<char>('A' + (i % 26));
  }
  long long remaining = n;
  while (remaining > 0) {
    long long to_write = remaining < static_cast<long long>(chunk.size()) ? remaining : static_cast<long long>(chunk.size());
    std::fwrite(chunk.data(), 1, static_cast<size_t>(to_write), stdout);
    remaining -= to_write;
  }
  return 0;
}
`

	// Job 1: Explicit output_dir with inline, empty inline, and staging_path inputs.
	job1 := env.runPrefix + "-mixed"
	t.Cleanup(func() { _ = os.RemoveAll(filepath.Join(env.stagingRoot, job1)) })
	ev1, raw1 := env.enqueueBatchRun(t, job1, contract.BatchRunPayload{
		Language:      contract.LangCPP17,
		SourceCode:    src,
		TimeLimitMS:   2000,
		MemoryLimitKB: 65536,
		OutputDir:     job1 + "/out",
		Inputs: []contract.BatchInputItem{
			{CaseID: "001", Inline: batchStrPtr("42\n")},
			{CaseID: "002", StagingPath: batchStrPtr(filepath.ToSlash(filepath.Join(inRelDir, "large.in")))},
			{CaseID: "003", Inline: batchStrPtr("")},
		},
	}, 30*time.Second)

	if ev1.Verdict != contract.VerdictAC {
		t.Fatalf("job1 verdict = %s, want AC (event=%+v)", ev1.Verdict, ev1)
	}
	if ev1.Compile == nil || !ev1.Compile.OK {
		t.Fatalf("job1 compile = %+v, want ok=true", ev1.Compile)
	}
	if ev1.Summary == nil || ev1.Summary.MemoryKB <= 0 {
		t.Fatalf("job1 summary = %+v, want positive memory_kb", ev1.Summary)
	}
	if len(ev1.Cases) != 3 {
		t.Fatalf("job1 cases = %d, want 3", len(ev1.Cases))
	}
	if len(raw1) > 8192 {
		t.Fatalf("raw Redis Stream message too large (%d bytes); bulk >64KiB output must not be embedded in Redis", len(raw1))
	}

	// Case 001: small inline output AND written to output_dir.
	c1 := ev1.Cases[0]
	if c1.CaseID != "001" || c1.Verdict != contract.VerdictAC || c1.Stdout != "small-42\n" {
		t.Fatalf("case 001 unexpected: %+v", c1)
	}
	if c1.OutputPath != job1+"/out/001.out" || c1.SizeBytes != int64(len("small-42\n")) {
		t.Fatalf("case 001 staged metadata unexpected: %+v", c1)
	}
	verifyStagedFile(t, env.stagingRoot, c1, []byte("small-42\n"))

	// Case 002: >64 KiB output MUST NOT be inline; verify exact staged bytes & sha256.
	c2 := ev1.Cases[1]
	if c2.CaseID != "002" || c2.Verdict != contract.VerdictAC {
		t.Fatalf("case 002 unexpected: %+v", c2)
	}
	if c2.Stdout != "" {
		t.Fatalf("case 002 stdout must be empty for >64KiB output, got len=%d", len(c2.Stdout))
	}
	if c2.OutputPath != job1+"/out/002.out" || c2.SizeBytes != largeSize {
		t.Fatalf("case 002 staged metadata unexpected: %+v", c2)
	}
	expectedLarge := makeExpectedPattern(largeSize)
	verifyStagedFile(t, env.stagingRoot, c2, expectedLarge)

	// Case 003: empty inline input succeeded.
	c3 := ev1.Cases[2]
	if c3.CaseID != "003" || c3.Verdict != contract.VerdictAC || c3.Stdout != "empty-stdin-ok\n" {
		t.Fatalf("case 003 unexpected: %+v", c3)
	}
	verifyStagedFile(t, env.stagingRoot, c3, []byte("empty-stdin-ok\n"))

	// Verify no leftover atomic temp files in output directory.
	entries, err := os.ReadDir(filepath.Join(env.stagingRoot, job1, "out"))
	if err != nil {
		t.Fatalf("ReadDir output dir: %v", err)
	}
	if len(entries) != 3 {
		t.Fatalf("expected exactly 3 files in output dir (no .tmp-* leftovers), got %d", len(entries))
	}

	// Job 2: Omitted output_dir — small output stays inline-only, large output auto-stages under <job_id>/.
	job2 := env.runPrefix + "-defaultdir"
	t.Cleanup(func() { _ = os.RemoveAll(filepath.Join(env.stagingRoot, job2)) })
	ev2, raw2 := env.enqueueBatchRun(t, job2, contract.BatchRunPayload{
		Language:      contract.LangCPP17,
		SourceCode:    src,
		TimeLimitMS:   2000,
		MemoryLimitKB: 65536,
		Inputs: []contract.BatchInputItem{
			{CaseID: "small", Inline: batchStrPtr("42\n")},
			{CaseID: "big", Inline: batchStrPtr("131072\n")},
		},
	}, 30*time.Second)

	if ev2.Verdict != contract.VerdictAC || len(ev2.Cases) != 2 {
		t.Fatalf("job2 unexpected: %+v", ev2)
	}
	if len(raw2) > 8192 {
		t.Fatalf("job2 raw Redis payload too large: %d bytes", len(raw2))
	}
	if ev2.Cases[0].Stdout != "small-42\n" || ev2.Cases[0].OutputPath != "" {
		t.Fatalf("job2 small case should be inline-only: %+v", ev2.Cases[0])
	}
	if ev2.Cases[1].Stdout != "" || ev2.Cases[1].OutputPath != job2+"/big.out" || ev2.Cases[1].SizeBytes != 131072 {
		t.Fatalf("job2 big case should auto-stage under <job_id>/: %+v", ev2.Cases[1])
	}
	verifyStagedFile(t, env.stagingRoot, ev2.Cases[1], makeExpectedPattern(131072))

	env.assertNoCachedFiles(t)
	env.assertZeroPendingLow(t)
}

func TestBatchRun_Verdicts_CE_TLE_MLE_RE_OLE_AndStopOnFirstFailure(t *testing.T) {
	env := setupBatchEnv(t)

	// 1. CE
	evCE, _ := env.enqueueBatchRun(t, env.runPrefix+"-ce", contract.BatchRunPayload{
		Language:      contract.LangCPP17,
		SourceCode:    "int main() { undeclared_symbol(); return 0; }\n",
		TimeLimitMS:   1000,
		MemoryLimitKB: 65536,
		Inputs:        []contract.BatchInputItem{{CaseID: "001", Inline: batchStrPtr("")}},
	}, 20*time.Second)
	if evCE.Verdict != contract.VerdictCE || evCE.Compile == nil || evCE.Compile.OK || evCE.Compile.Message == "" {
		t.Fatalf("CE unexpected: %+v", evCE)
	}

	// 2. Single compiled binary exercising AC, RE (+UTF-8 stderr truncation), SIGSEGV, MLE, TLE (CPU & Wall), OLE (>64 MiB).
	multiSrc := `#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <string>
#include <unistd.h>

int main() {
  std::string mode;
  if (!(std::cin >> mode)) return 0;
  if (mode == "ok") {
    std::cout << "ok\n";
    return 0;
  }
  if (mode == "re") {
    std::string err_unit = "\xe9\x94\x99\xe8\xaf\xaf\xe2\x9a\xa0"; // 9 bytes UTF-8
    for (int i = 0; i < 3000; ++i) {
      std::fwrite(err_unit.data(), 1, err_unit.size(), stderr);
    }
    return 7;
  }
  if (mode == "segv") {
    volatile int* p = nullptr;
    *p = 1;
    return 0;
  }
  if (mode == "mle") {
    const size_t n = 64ULL * 1024 * 1024;
    volatile char* p = static_cast<volatile char*>(std::malloc(n));
    if (!p) return 2;
    for (size_t i = 0; i < n; i += 4096) p[i] = static_cast<char>(i);
    return p[n - 4096] == 0 ? 0 : 1;
  }
  if (mode == "tle_cpu") {
    volatile unsigned long long x = 0;
    while (true) { x = x + 1; }
    return static_cast<int>(x);
  }
  if (mode == "tle_wall") {
    sleep(10);
    return 0;
  }
  if (mode == "ole") {
    static char buf[65536];
    std::memset(buf, 'O', sizeof(buf));
    for (int i = 0; i < 1040; ++i) { // 65 MiB > 64 MiB cap
      if (std::fwrite(buf, 1, sizeof(buf), stdout) != sizeof(buf)) break;
    }
    std::fflush(stdout);
    return 0;
  }
  return 1;
}
`

	evAll, rawAll := env.enqueueBatchRun(t, env.runPrefix+"-verdicts", contract.BatchRunPayload{
		Language:      contract.LangCPP17,
		SourceCode:    multiSrc,
		TimeLimitMS:   500,   // Wall limit = 2.5s
		MemoryLimitKB: 32768, // 32 MiB
		Inputs: []contract.BatchInputItem{
			{CaseID: "c_ok", Inline: batchStrPtr("ok\n")},
			{CaseID: "c_re", Inline: batchStrPtr("re\n")},
			{CaseID: "c_segv", Inline: batchStrPtr("segv\n")},
			{CaseID: "c_mle", Inline: batchStrPtr("mle\n")},
			{CaseID: "c_tle_cpu", Inline: batchStrPtr("tle_cpu\n")},
			{CaseID: "c_tle_wall", Inline: batchStrPtr("tle_wall\n")},
			{CaseID: "c_ole", Inline: batchStrPtr("ole\n")},
		},
	}, 45*time.Second)

	if evAll.Verdict != contract.VerdictRE {
		t.Fatalf("overall verdict = %s, want first non-AC verdict RE (event=%+v)", evAll.Verdict, evAll)
	}
	if len(evAll.Cases) != 7 {
		t.Fatalf("expected all 7 cases executed, got %d", len(evAll.Cases))
	}
	if len(rawAll) > 64*1024 {
		t.Fatalf("raw Redis payload unexpectedly huge (%d bytes)", len(rawAll))
	}

	wantVerdicts := []contract.Verdict{
		contract.VerdictAC,
		contract.VerdictRE,
		contract.VerdictRE,
		contract.VerdictMLE,
		contract.VerdictTLE,
		contract.VerdictTLE,
		contract.VerdictOLE,
	}
	for i, want := range wantVerdicts {
		if evAll.Cases[i].Verdict != want {
			t.Fatalf("case[%d] (%s) verdict = %s, want %s (case=%+v)", i, evAll.Cases[i].CaseID, evAll.Cases[i].Verdict, want, evAll.Cases[i])
		}
	}
	// Verify AC case explicitly includes empty stderr and stderr_truncated=false.
	okCase := evAll.Cases[0]
	if okCase.Stderr == nil || *okCase.Stderr != "" || okCase.StderrTruncated == nil || *okCase.StderrTruncated {
		t.Fatalf("c_ok stderr invalid: stderr=%v trunc=%v", okCase.Stderr, okCase.StderrTruncated)
	}
	// Verify RE case exit_code and UTF-8 truncated stderr.
	reCase := evAll.Cases[1]
	if reCase.ExitCode == nil || *reCase.ExitCode != 7 {
		t.Fatalf("c_re exit_code = %v, want 7", reCase.ExitCode)
	}
	if reCase.Stderr == nil || reCase.StderrTruncated == nil || !*reCase.StderrTruncated || len(*reCase.Stderr) > contract.MaxCustomRunStderrBytes || !utf8.ValidString(*reCase.Stderr) {
		t.Fatalf("c_re stderr invalid: trunc=%v stderr=%v", reCase.StderrTruncated, reCase.Stderr)
	}
	// Verify SIGSEGV normalized exit_code == 139.
	if evAll.Cases[2].ExitCode == nil || *evAll.Cases[2].ExitCode != 139 {
		t.Fatalf("c_segv exit_code = %v, want 139", evAll.Cases[2].ExitCode)
	}
	// Verify OLE did not embed bulk stdout or write a staged file.
	oleCase := evAll.Cases[6]
	if oleCase.Stdout != "" || oleCase.OutputPath != "" {
		t.Fatalf("c_ole should not have inline stdout or staged output_path: %+v", oleCase)
	}

	// 3. stop_on_first_failure halts immediately after first failing case.
	evStop, _ := env.enqueueBatchRun(t, env.runPrefix+"-stop", contract.BatchRunPayload{
		Language:           contract.LangCPP17,
		SourceCode:         multiSrc,
		TimeLimitMS:        1000,
		MemoryLimitKB:      65536,
		StopOnFirstFailure: true,
		Inputs: []contract.BatchInputItem{
			{CaseID: "1", Inline: batchStrPtr("ok\n")},
			{CaseID: "2", Inline: batchStrPtr("re\n")},
			{CaseID: "3", Inline: batchStrPtr("ok\n")},
		},
	}, 20*time.Second)

	if evStop.Verdict != contract.VerdictRE {
		t.Fatalf("stop_on_first_failure verdict = %s, want RE", evStop.Verdict)
	}
	if len(evStop.Cases) != 2 {
		t.Fatalf("stop_on_first_failure executed %d cases, want 2", len(evStop.Cases))
	}
	if evStop.Cases[0].Verdict != contract.VerdictAC || evStop.Cases[1].Verdict != contract.VerdictRE {
		t.Fatalf("stop_on_first_failure cases unexpected: %+v", evStop.Cases)
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPendingLow(t)
}

func TestBatchRun_PathTraversalSymlinkRejection_AndTestcasesImmutable(t *testing.T) {
	env := setupBatchEnv(t)

	// Confirm the canary file in /data/testcases:ro exists inside the container.
	canaryPath := filepath.Join(env.testcasesRoot, "canary.txt")
	canaryBefore, err := os.ReadFile(canaryPath)
	if err != nil {
		t.Fatalf("read /data/testcases canary before tests: %v", err)
	}

	// Create escaping symlinks inside /data/staging pointing to genuinely existing paths outside /data/staging:
	// - escape_in -> /data/testcases/canary.txt (readable inside judge-engine)
	// - <job_id>/escape_out -> /tmp (writable tmpfs inside judge-engine)
	symDir := filepath.Join(env.stagingRoot, env.runPrefix+"-sym")
	if err := os.MkdirAll(symDir, 0o755); err != nil {
		t.Fatalf("mkdir symDir: %v", err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(symDir) })

	escapeInLink := filepath.Join(symDir, "escape_in")
	if err := os.Symlink(canaryPath, escapeInLink); err != nil {
		t.Fatalf("create escape_in symlink: %v", err)
	}

	outSymJobID := env.runPrefix + "-out-sym"
	outSymJobDir := filepath.Join(env.stagingRoot, outSymJobID)
	if err := os.MkdirAll(outSymJobDir, 0o755); err != nil {
		t.Fatalf("mkdir outSymJobDir: %v", err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(outSymJobDir) })
	if err := os.Symlink("/tmp", filepath.Join(outSymJobDir, "escape_out")); err != nil {
		t.Fatalf("create escape_out symlink: %v", err)
	}

	src := "#include <iostream>\nint main(){ std::string s; std::getline(std::cin, s); std::cout << s << '\\n'; return 0; }\n"

	attacks := []struct {
		name    string
		jobID   string
		payload contract.BatchRunPayload
	}{
		{
			name:  "staging_path dotdot traversal",
			jobID: env.runPrefix + "-atk-dotdot-in",
			payload: contract.BatchRunPayload{
				Language: contract.LangCPP17, SourceCode: src, TimeLimitMS: 1000, MemoryLimitKB: 65536,
				Inputs: []contract.BatchInputItem{{CaseID: "1", StagingPath: batchStrPtr("../testcases/canary.txt")}},
			},
		},
		{
			name:  "staging_path absolute path",
			jobID: env.runPrefix + "-atk-abs-in",
			payload: contract.BatchRunPayload{
				Language: contract.LangCPP17, SourceCode: src, TimeLimitMS: 1000, MemoryLimitKB: 65536,
				Inputs: []contract.BatchInputItem{{CaseID: "1", StagingPath: batchStrPtr("/etc/passwd")}},
			},
		},
		{
			name:  "staging_path escaping symlink",
			jobID: env.runPrefix + "-atk-sym-in",
			payload: contract.BatchRunPayload{
				Language: contract.LangCPP17, SourceCode: src, TimeLimitMS: 1000, MemoryLimitKB: 65536,
				Inputs: []contract.BatchInputItem{{CaseID: "1", StagingPath: batchStrPtr(env.runPrefix + "-sym/escape_in")}},
			},
		},
		{
			name:  "output_dir dotdot traversal",
			jobID: env.runPrefix + "-atk-dotdot-out",
			payload: contract.BatchRunPayload{
				Language: contract.LangCPP17, SourceCode: src, TimeLimitMS: 1000, MemoryLimitKB: 65536,
				OutputDir: "../testcases",
				Inputs:    []contract.BatchInputItem{{CaseID: "1", Inline: batchStrPtr("hi\n")}},
			},
		},
		{
			name:  "output_dir absolute path",
			jobID: env.runPrefix + "-atk-abs-out",
			payload: contract.BatchRunPayload{
				Language: contract.LangCPP17, SourceCode: src, TimeLimitMS: 1000, MemoryLimitKB: 65536,
				OutputDir: "/tmp/pwn",
				Inputs:    []contract.BatchInputItem{{CaseID: "1", Inline: batchStrPtr("hi\n")}},
			},
		},
		{
			name:  "output_dir escaping symlink",
			jobID: outSymJobID,
			payload: contract.BatchRunPayload{
				Language: contract.LangCPP17, SourceCode: src, TimeLimitMS: 1000, MemoryLimitKB: 65536,
				OutputDir: outSymJobID + "/escape_out",
				Inputs:    []contract.BatchInputItem{{CaseID: "1", Inline: batchStrPtr("hi\n")}},
			},
		},
		{
			name:  "mutually exclusive inline and staging_path both set",
			jobID: env.runPrefix + "-atk-mutex",
			payload: contract.BatchRunPayload{
				Language: contract.LangCPP17, SourceCode: src, TimeLimitMS: 1000, MemoryLimitKB: 65536,
				Inputs: []contract.BatchInputItem{{CaseID: "1", Inline: batchStrPtr("x"), StagingPath: batchStrPtr("a.in")}},
			},
		},
	}

	for _, atk := range attacks {
		t.Run(atk.name, func(t *testing.T) {
			ev, _ := env.enqueueBatchRun(t, atk.jobID, atk.payload, 15*time.Second)
			if ev.Verdict != contract.VerdictSE || ev.Error == "" {
				t.Fatalf("%s: verdict=%s error=%q, want terminal SE with diagnostic", atk.name, ev.Verdict, ev.Error)
			}
		})
	}

	// Verify /data/testcases:ro remained completely untouched.
	canaryAfter, err := os.ReadFile(canaryPath)
	if err != nil {
		t.Fatalf("read /data/testcases canary after tests: %v", err)
	}
	if !bytes.Equal(canaryBefore, canaryAfter) {
		t.Fatalf("/data/testcases canary was modified!")
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPendingLow(t)
}

func makeExpectedPattern(n int) []byte {
	out := make([]byte, n)
	for i := 0; i < n; i++ {
		out[i] = byte('A' + ((i % 4096) % 26))
	}
	return out
}

func verifyStagedFile(t *testing.T, stagingRoot string, c contract.CaseResult, wantBytes []byte) {
	t.Helper()
	if c.OutputPath == "" {
		t.Fatalf("case %s missing output_path", c.CaseID)
	}
	fullPath := filepath.Join(stagingRoot, filepath.FromSlash(c.OutputPath))
	gotBytes, err := os.ReadFile(fullPath)
	if err != nil {
		t.Fatalf("read staged file %s: %v", fullPath, err)
	}
	if !bytes.Equal(gotBytes, wantBytes) {
		t.Fatalf("staged file %s bytes mismatch (got len=%d, want len=%d)", c.OutputPath, len(gotBytes), len(wantBytes))
	}
	if c.SizeBytes != int64(len(gotBytes)) {
		t.Fatalf("case %s size_bytes = %d, want %d", c.CaseID, c.SizeBytes, len(gotBytes))
	}
	sum := sha256.Sum256(gotBytes)
	wantHash := hex.EncodeToString(sum[:])
	if c.SHA256 != wantHash {
		t.Fatalf("case %s sha256 = %q, want %q", c.CaseID, c.SHA256, wantHash)
	}
}
