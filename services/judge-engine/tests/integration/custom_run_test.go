//go:build integration

package integration

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"os"
	"strings"
	"testing"
	"time"
	"unicode/utf8"

	"github.com/redis/go-redis/v9"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/obs"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/sandbox/gojudge"
)

type testEnv struct {
	rdb        *redis.Client
	sandbox    *gojudge.Client
	httpBase   string
	runPrefix  string
	httpClient *http.Client
}

func setupEnv(t *testing.T) *testEnv {
	t.Helper()

	redisAddr := envOr("JUDGE_REDIS_MQ_ADDR", "redis-mq:6379")
	redisPass := os.Getenv("REDIS_MQ_PASSWORD")
	if redisPass == "" {
		t.Fatal("REDIS_MQ_PASSWORD is required")
	}
	sandboxAddr := envOr("JUDGE_SANDBOX_GRPC_ADDR", "judge-sandbox:5051")
	sandboxToken := os.Getenv("JUDGE_SANDBOX_AUTH_TOKEN")
	if sandboxToken == "" {
		t.Fatal("JUDGE_SANDBOX_AUTH_TOKEN is required")
	}
	httpBase := strings.TrimRight(envOr("JUDGE_ENGINE_HTTP_URL", "http://judge-engine:8080"), "/")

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

	return &testEnv{
		rdb:        rdb,
		sandbox:    sb,
		httpBase:   httpBase,
		runPrefix:  fmt.Sprintf("s1it-%d", time.Now().UnixNano()),
		httpClient: &http.Client{Timeout: 5 * time.Second},
	}
}

func envOr(key, fallback string) string {
	if v := strings.TrimSpace(os.Getenv(key)); v != "" {
		return v
	}
	return fallback
}

func (e *testEnv) enqueueCustomRun(t *testing.T, name string, payload contract.CustomRunPayload) contract.ResultEvent {
	t.Helper()
	jobID := fmt.Sprintf("%s-%s", e.runPrefix, name)
	replyTo := fmt.Sprintf("judge:results:%s-%s", e.runPrefix, name)

	rawPayload, err := json.Marshal(payload)
	if err != nil {
		t.Fatalf("marshal custom_run payload: %v", err)
	}
	env := contract.JobEnvelope{
		SchemaVersion: contract.SchemaVersionV1,
		ContentType:   contract.ContentTypeJSON,
		JobID:         jobID,
		CallerID:      "s1-integration",
		JobType:       contract.JobTypeCustomRun,
		Priority:      contract.PriorityHigh,
		ReplyTo:       replyTo,
		CreatedAt:     time.Now().UTC().Format(time.RFC3339),
		Payload:       rawPayload,
	}
	rawEnv, err := json.Marshal(env)
	if err != nil {
		t.Fatalf("marshal job envelope: %v", err)
	}

	return e.enqueueRawAndWait(t, jobID, replyTo, rawEnv, 25*time.Second)
}

func (e *testEnv) enqueueRawAndWait(t *testing.T, wantJobID, replyTo string, rawEnv []byte, timeout time.Duration) contract.ResultEvent {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()

	if err := e.rdb.XAdd(ctx, &redis.XAddArgs{
		Stream: contract.StreamJobsHigh,
		ID:     "*",
		Values: map[string]any{"payload": string(rawEnv)},
	}).Err(); err != nil {
		t.Fatalf("XADD %s failed: %v", contract.StreamJobsHigh, err)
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
			rawPayload, ok := s.Messages[0].Values["payload"].(string)
			if !ok {
				t.Fatalf("missing string payload in result stream %s: %+v", replyTo, s.Messages[0].Values)
			}
			var ev contract.ResultEvent
			if err := json.Unmarshal([]byte(rawPayload), &ev); err != nil {
				t.Fatalf("unmarshal result event: %v (raw=%s)", err, rawPayload)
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
			return ev
		}
	}

	t.Fatalf("timed out waiting for result on %s (job_id=%s)", replyTo, wantJobID)
	return contract.ResultEvent{}
}

func (e *testEnv) assertNoCachedFiles(t *testing.T) {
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

func (e *testEnv) assertZeroPending(t *testing.T) {
	t.Helper()
	deadline := time.Now().Add(3 * time.Second)
	for time.Now().Before(deadline) {
		ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
		pending, err := e.rdb.XPending(ctx, contract.StreamJobsHigh, contract.ConsumerGroupWorkers).Result()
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
	pending, _ := e.rdb.XPending(ctx, contract.StreamJobsHigh, contract.ConsumerGroupWorkers).Result()
	t.Fatalf("expected 0 pending messages in %s/%s, got %+v", contract.StreamJobsHigh, contract.ConsumerGroupWorkers, pending)
}

func TestOpsEndpoints_HealthzAndReadyz(t *testing.T) {
	env := setupEnv(t)

	resp, err := env.httpClient.Get(env.httpBase + "/healthz")
	if err != nil {
		t.Fatalf("GET /healthz failed: %v", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET /healthz status = %d, want 200", resp.StatusCode)
	}
	var hz map[string]string
	if err := json.NewDecoder(resp.Body).Decode(&hz); err != nil {
		t.Fatalf("decode /healthz: %v", err)
	}
	if hz["status"] != "ok" {
		t.Fatalf("/healthz body = %+v, want status=ok", hz)
	}

	rResp, err := env.httpClient.Get(env.httpBase + "/readyz")
	if err != nil {
		t.Fatalf("GET /readyz failed: %v", err)
	}
	defer rResp.Body.Close()
	if rResp.StatusCode != http.StatusOK {
		t.Fatalf("GET /readyz status = %d, want 200", rResp.StatusCode)
	}
	var rz obs.ReadyResponse
	if err := json.NewDecoder(rResp.Body).Decode(&rz); err != nil {
		t.Fatalf("decode /readyz: %v", err)
	}
	if rz.Status != "ready" {
		t.Fatalf("/readyz status = %q, want ready (body=%+v)", rz.Status, rz)
	}
	for _, dep := range []string{"redis_mq", "judge_sandbox"} {
		d, ok := rz.Dependencies[dep]
		if !ok || d.Status != "ok" || d.LatencyMS == nil || *d.LatencyMS < 0 {
			t.Fatalf("/readyz dep %s = %+v, want ok with non-negative latency_ms", dep, d)
		}
	}
	consumer, ok := rz.Dependencies["consumer"]
	if !ok || consumer.Status != "ok" ||
		consumer.AgeMS == nil || consumer.MaxAgeMS == nil || *consumer.MaxAgeMS <= 0 ||
		consumer.RecoveryAgeMS == nil || consumer.RecoveryMaxAgeMS == nil || *consumer.RecoveryMaxAgeMS <= 0 {
		t.Fatalf("/readyz dep consumer = %+v, want ok with heartbeat & recovery age diagnostics", consumer)
	}
}

func TestCustomRun_CPP17_AC(t *testing.T) {
	env := setupEnv(t)
	src := `#include <iostream>
int main() {
  long long a, b;
  if (!(std::cin >> a >> b)) return 1;
  std::cout << (a + b) << '\n';
  return 0;
}
`
	ev := env.enqueueCustomRun(t, "cpp17-ac", contract.CustomRunPayload{
		Language:      contract.LangCPP17,
		SourceCode:    src,
		TimeLimitMS:   2000,
		MemoryLimitKB: 65536,
		Stdin:         "17 25\n",
	})

	if ev.Verdict != contract.VerdictAC {
		t.Fatalf("verdict = %s, want AC (event=%+v)", ev.Verdict, ev)
	}
	if ev.Compile == nil || !ev.Compile.OK {
		t.Fatalf("expected compile.ok=true, got %+v", ev.Compile)
	}
	if ev.Summary == nil || ev.Summary.MemoryKB <= 0 {
		t.Fatalf("expected positive summary.memory_kb, got %+v", ev.Summary)
	}
	if ev.ExitCode == nil || *ev.ExitCode != 0 {
		t.Fatalf("exit_code = %v, want 0", ev.ExitCode)
	}
	if ev.Stdout == nil || *ev.Stdout != "42\n" {
		t.Fatalf("stdout = %q, want \"42\\n\"", *ev.Stdout)
	}
	if ev.StdoutTruncated == nil || *ev.StdoutTruncated {
		t.Fatalf("expected stdout_truncated=false")
	}
	if ev.Stderr == nil || *ev.Stderr != "" || ev.StderrTruncated == nil || *ev.StderrTruncated {
		t.Fatalf("expected empty untruncated stderr")
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPending(t)
}

func TestCustomRun_CPP20_AC_DeepRecursionExceeding8MiBStack(t *testing.T) {
	env := setupEnv(t)
	// Uses C++20 std::ranges::sort + constexpr and recurses 12,000 frames with
	// 1 KiB volatile stack arrays touched before and after the recursive call
	// (> 12 MiB real stack, exceeding Linux's default 8 MiB RLIMIT_STACK).
	src := `#include <algorithm>
#include <array>
#include <iostream>
#include <ranges>

constexpr int kFrames = 12000;

__attribute__((noinline)) long long deep_sum(int depth, volatile unsigned char* prev) {
  volatile unsigned char frame[1024];
  frame[0] = static_cast<unsigned char>(depth & 0xff);
  frame[1023] = static_cast<unsigned char>((depth >> 4) & 0xff);
  if (prev != nullptr) {
    *prev ^= frame[0];
  }
  long long sub = (depth <= 1) ? 0 : deep_sum(depth - 1, &frame[0]);
  return sub + frame[0] + frame[1023];
}

int main() {
  std::array<int, 3> nums{30, 10, 20};
  std::ranges::sort(nums);
  long long s = deep_sum(kFrames, nullptr);
  std::cout << nums[0] << ' ' << nums[2] << ' ' << (s > 0 ? "OK" : "BAD") << '\n';
  return 0;
}
`
	ev := env.enqueueCustomRun(t, "cpp20-recursion", contract.CustomRunPayload{
		Language:      contract.LangCPP20,
		SourceCode:    src,
		TimeLimitMS:   2000,
		MemoryLimitKB: 65536,
		Stdin:         "",
	})

	if ev.Verdict != contract.VerdictAC {
		t.Fatalf("verdict = %s, want AC (exit=%v stderr=%v)", ev.Verdict, ev.ExitCode, ev.Stderr)
	}
	if ev.Stdout == nil || *ev.Stdout != "10 30 OK\n" {
		t.Fatalf("stdout = %q, want \"10 30 OK\\n\"", *ev.Stdout)
	}
	if ev.Summary == nil || ev.Summary.MemoryKB <= 8192 {
		t.Fatalf("expected summary.memory_kb > 8192 (proving >8 MiB real stack allocation), got %+v", ev.Summary)
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPending(t)
}

func TestCustomRun_CE_OversizedUTF8Diagnostic(t *testing.T) {
	env := setupEnv(t)
	chunk := strings.Repeat("中文编译错误🔥", 80) // ~1440 bytes UTF-8 per static_assert
	var sb strings.Builder
	for i := 0; i < 16; i++ {
		fmt.Fprintf(&sb, "static_assert(false, \"%s_%d\");\n", chunk, i)
	}
	sb.WriteString("int main() { return 0; }\n")

	ev := env.enqueueCustomRun(t, "cpp17-ce-utf8", contract.CustomRunPayload{
		Language:      contract.LangCPP17,
		SourceCode:    sb.String(),
		TimeLimitMS:   1000,
		MemoryLimitKB: 65536,
	})

	if ev.Verdict != contract.VerdictCE {
		t.Fatalf("verdict = %s, want CE", ev.Verdict)
	}
	if ev.Compile == nil || ev.Compile.OK {
		t.Fatalf("expected compile.ok=false, got %+v", ev.Compile)
	}
	msg := ev.Compile.Message
	if len(msg) > contract.MaxCompileMessageBytes {
		t.Fatalf("compile.message len %d > %d", len(msg), contract.MaxCompileMessageBytes)
	}
	if len(msg) < contract.MaxCompileMessageBytes-16 {
		t.Fatalf("expected oversized CE message to be truncated near %d bytes, got %d", contract.MaxCompileMessageBytes, len(msg))
	}
	if !utf8.ValidString(msg) {
		t.Fatalf("truncated compile.message is not valid UTF-8")
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPending(t)
}

func TestCustomRun_TLE_CPUBusyLoop(t *testing.T) {
	env := setupEnv(t)
	src := `int main() {
  volatile unsigned long long x = 0;
  while (true) {
    x = x + 1;
  }
  return static_cast<int>(x);
}
`
	ev := env.enqueueCustomRun(t, "cpp17-tle-cpu", contract.CustomRunPayload{
		Language:      contract.LangCPP17,
		SourceCode:    src,
		TimeLimitMS:   500,
		MemoryLimitKB: 65536,
	})

	if ev.Verdict != contract.VerdictTLE {
		t.Fatalf("verdict = %s, want TLE (event=%+v)", ev.Verdict, ev)
	}
	if ev.Compile == nil || !ev.Compile.OK {
		t.Fatalf("expected compile.ok=true")
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPending(t)
}

func TestCustomRun_TLE_WallSleep(t *testing.T) {
	env := setupEnv(t)
	src := `#include <unistd.h>
int main() {
  sleep(10);
  return 0;
}
`
	start := time.Now()
	ev := env.enqueueCustomRun(t, "cpp17-tle-wall", contract.CustomRunPayload{
		Language:      contract.LangCPP17,
		SourceCode:    src,
		TimeLimitMS:   500, // wall limit = max(1s, 2.5s) = 2.5s
		MemoryLimitKB: 65536,
	})
	elapsed := time.Since(start)

	if ev.Verdict != contract.VerdictTLE {
		t.Fatalf("verdict = %s, want TLE (elapsed=%s event=%+v)", ev.Verdict, elapsed, ev)
	}
	if elapsed >= 8*time.Second {
		t.Fatalf("wall TLE took %s (expected termination near 2.5s wall limit, well before 10s sleep)", elapsed)
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPending(t)
}

func TestCustomRun_MLE(t *testing.T) {
	env := setupEnv(t)
	src := `#include <cstdlib>
int main() {
  const size_t n = 64ULL * 1024 * 1024;
  volatile char* p = static_cast<volatile char*>(std::malloc(n));
  if (!p) return 2;
  for (size_t i = 0; i < n; i += 4096) {
    p[i] = static_cast<char>(i);
  }
  return p[n - 4096] == 0 ? 0 : 1;
}
`
	ev := env.enqueueCustomRun(t, "cpp17-mle", contract.CustomRunPayload{
		Language:      contract.LangCPP17,
		SourceCode:    src,
		TimeLimitMS:   2000,
		MemoryLimitKB: 32768, // 32 MiB
	})

	if ev.Verdict != contract.VerdictMLE {
		t.Fatalf("verdict = %s, want MLE (summary=%+v exit=%v)", ev.Verdict, ev.Summary, ev.ExitCode)
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPending(t)
}

func TestCustomRun_RE_NonZeroExitAndSIGSEGV(t *testing.T) {
	env := setupEnv(t)

	evNonZero := env.enqueueCustomRun(t, "cpp17-re-exit", contract.CustomRunPayload{
		Language:      contract.LangCPP17,
		SourceCode:    "int main() { return 7; }\n",
		TimeLimitMS:   1000,
		MemoryLimitKB: 65536,
	})
	if evNonZero.Verdict != contract.VerdictRE {
		t.Fatalf("non-zero exit verdict = %s, want RE", evNonZero.Verdict)
	}
	if evNonZero.ExitCode == nil || *evNonZero.ExitCode != 7 {
		t.Fatalf("non-zero exit_code = %v, want 7", evNonZero.ExitCode)
	}

	evSegv := env.enqueueCustomRun(t, "cpp17-re-sigsegv", contract.CustomRunPayload{
		Language:      contract.LangCPP17,
		SourceCode:    "int main() { volatile int* p = nullptr; *p = 1; return 0; }\n",
		TimeLimitMS:   1000,
		MemoryLimitKB: 65536,
	})
	if evSegv.Verdict != contract.VerdictRE {
		t.Fatalf("SIGSEGV verdict = %s, want RE", evSegv.Verdict)
	}
	if evSegv.ExitCode == nil || *evSegv.ExitCode != 139 {
		t.Fatalf("SIGSEGV exit_code = %v, want 139", evSegv.ExitCode)
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPending(t)
}

func TestCustomRun_SE_MalformedAndOversizedPayloads(t *testing.T) {
	env := setupEnv(t)

	// 1. Malformed envelope (unsupported schema_version) with parseable job_id + reply_to.
	malJobID := env.runPrefix + "-se-malformed"
	malReplyTo := "judge:results:" + malJobID
	malRaw := []byte(fmt.Sprintf(`{"schema_version":"9.9","job_id":%q,"job_type":"custom_run","reply_to":%q,"payload":{}}`, malJobID, malReplyTo))
	evMal := env.enqueueRawAndWait(t, malJobID, malReplyTo, malRaw, 10*time.Second)
	if evMal.Verdict != contract.VerdictSE || evMal.Error == "" {
		t.Fatalf("malformed envelope: verdict=%s error=%q, want SE with diagnostic", evMal.Verdict, evMal.Error)
	}

	// 2. Source code exceeding 128 KiB.
	evBigSrc := env.enqueueCustomRun(t, "se-big-src", contract.CustomRunPayload{
		Language:      contract.LangCPP17,
		SourceCode:    strings.Repeat("a", contract.MaxSourceCodeBytes+1),
		TimeLimitMS:   1000,
		MemoryLimitKB: 65536,
	})
	if evBigSrc.Verdict != contract.VerdictSE || !strings.Contains(evBigSrc.Error, "source_code") {
		t.Fatalf("oversized source: verdict=%s error=%q, want SE mentioning source_code", evBigSrc.Verdict, evBigSrc.Error)
	}

	// 3. Stdin exceeding 1 MiB.
	evBigStdin := env.enqueueCustomRun(t, "se-big-stdin", contract.CustomRunPayload{
		Language:      contract.LangCPP17,
		SourceCode:    "int main() { return 0; }\n",
		TimeLimitMS:   1000,
		MemoryLimitKB: 65536,
		Stdin:         strings.Repeat("x", contract.MaxCustomRunStdinBytes+1),
	})
	if evBigStdin.Verdict != contract.VerdictSE || !strings.Contains(evBigStdin.Error, "stdin") {
		t.Fatalf("oversized stdin: verdict=%s error=%q, want SE mentioning stdin", evBigStdin.Verdict, evBigStdin.Error)
	}

	env.assertZeroPending(t)
}

func TestCustomRun_StdoutAndStderrUTF8Truncation(t *testing.T) {
	env := setupEnv(t)
	src := `#include <cstdio>
#include <string>
int main() {
  std::string out_unit = "\xe8\xbe\x93\xe5\x87\xba\xf0\x9f\x94\xa5"; // "输出🔥" (10 bytes)
  std::string err_unit = "\xe9\x94\x99\xe8\xaf\xaf\xe2\x9a\xa0";     // "错误⚠" (9 bytes)
  for (int i = 0; i < 8000; ++i) {
    std::fwrite(out_unit.data(), 1, out_unit.size(), stdout);
  }
  for (int i = 0; i < 3000; ++i) {
    std::fwrite(err_unit.data(), 1, err_unit.size(), stderr);
  }
  return 0;
}
`
	ev := env.enqueueCustomRun(t, "cpp17-trunc", contract.CustomRunPayload{
		Language:      contract.LangCPP17,
		SourceCode:    src,
		TimeLimitMS:   2000,
		MemoryLimitKB: 65536,
	})

	if ev.Verdict != contract.VerdictAC {
		t.Fatalf("verdict = %s, want AC (event=%+v)", ev.Verdict, ev)
	}
	if ev.ExitCode == nil || *ev.ExitCode != 0 {
		t.Fatalf("exit_code = %v, want 0", ev.ExitCode)
	}
	if ev.Stdout == nil || ev.StdoutTruncated == nil || !*ev.StdoutTruncated {
		t.Fatalf("expected stdout_truncated=true")
	}
	if len(*ev.Stdout) > contract.MaxCustomRunStdoutBytes || len(*ev.Stdout) < contract.MaxCustomRunStdoutBytes-16 {
		t.Fatalf("stdout len = %d, want near %d", len(*ev.Stdout), contract.MaxCustomRunStdoutBytes)
	}
	if !utf8.ValidString(*ev.Stdout) {
		t.Fatalf("truncated stdout is not valid UTF-8")
	}

	if ev.Stderr == nil || ev.StderrTruncated == nil || !*ev.StderrTruncated {
		t.Fatalf("expected stderr_truncated=true")
	}
	if len(*ev.Stderr) > contract.MaxCustomRunStderrBytes || len(*ev.Stderr) < contract.MaxCustomRunStderrBytes-16 {
		t.Fatalf("stderr len = %d, want near %d", len(*ev.Stderr), contract.MaxCustomRunStderrBytes)
	}
	if !utf8.ValidString(*ev.Stderr) {
		t.Fatalf("truncated stderr is not valid UTF-8")
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPending(t)
}

func TestCustomRun_InvalidUTF8StdoutAndStderrSanitizedAndBounded(t *testing.T) {
	env := setupEnv(t)
	src := `#include <cstdio>
#include <vector>
int main() {
  std::vector<unsigned char> out_buf(65536, 0xff);
  std::vector<unsigned char> err_buf(16384, 0xff);
  std::fwrite(out_buf.data(), 1, out_buf.size(), stdout);
  std::fwrite(err_buf.data(), 1, err_buf.size(), stderr);
  return 0;
}
`
	ev := env.enqueueCustomRun(t, "cpp17-invalid-utf8", contract.CustomRunPayload{
		Language:      contract.LangCPP17,
		SourceCode:    src,
		TimeLimitMS:   2000,
		MemoryLimitKB: 65536,
	})

	if ev.Verdict != contract.VerdictAC {
		t.Fatalf("verdict = %s, want AC (event=%+v)", ev.Verdict, ev)
	}
	if ev.ExitCode == nil || *ev.ExitCode != 0 {
		t.Fatalf("exit_code = %v, want 0", ev.ExitCode)
	}
	if ev.Stdout == nil || ev.StdoutTruncated == nil || !*ev.StdoutTruncated {
		t.Fatalf("expected stdout_truncated=true, got trunc=%v", ev.StdoutTruncated)
	}
	if len(*ev.Stdout) > contract.MaxCustomRunStdoutBytes || len(*ev.Stdout) == 0 {
		t.Fatalf("decoded stdout len = %d, want in (0, %d]", len(*ev.Stdout), contract.MaxCustomRunStdoutBytes)
	}
	if !utf8.ValidString(*ev.Stdout) {
		t.Fatalf("decoded stdout is not valid UTF-8")
	}

	if ev.Stderr == nil || ev.StderrTruncated == nil || !*ev.StderrTruncated {
		t.Fatalf("expected stderr_truncated=true, got trunc=%v", ev.StderrTruncated)
	}
	if len(*ev.Stderr) > contract.MaxCustomRunStderrBytes || len(*ev.Stderr) == 0 {
		t.Fatalf("decoded stderr len = %d, want in (0, %d]", len(*ev.Stderr), contract.MaxCustomRunStderrBytes)
	}
	if !utf8.ValidString(*ev.Stderr) {
		t.Fatalf("decoded stderr is not valid UTF-8")
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPending(t)
}
