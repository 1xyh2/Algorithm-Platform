//go:build integration

package integration

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"math"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/redis/go-redis/v9"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
)

func testcasesHostMountDir(t *testing.T) string {
	t.Helper()
	dir := envOr("JUDGE_TESTCASES_DIR", "/data/testcases")
	if info, err := os.Stat(dir); err != nil || !info.IsDir() {
		t.Fatalf("testcases directory %q unavailable: %v", dir, err)
	}
	return dir
}

func writeFixtureFile(t *testing.T, path string, data []byte) {
	t.Helper()
	dir := filepath.Dir(path)
	if err := os.MkdirAll(dir, 0o755); err != nil {
		t.Fatalf("mkdir %s: %v", dir, err)
	}
	_ = os.Chmod(dir, 0o755)
	if err := os.WriteFile(path, data, 0o644); err != nil {
		t.Fatalf("write %s: %v", path, err)
	}
	_ = os.Chmod(path, 0o644)
}

func sha256String(b []byte) string {
	sum := sha256.Sum256(b)
	return hex.EncodeToString(sum[:])
}

func (e *testEnv) enqueueSubmission(
	t *testing.T,
	name string,
	payload contract.SubmissionPayload,
	timeout time.Duration,
) []contract.ResultEvent {
	t.Helper()
	jobID := fmt.Sprintf("%s-%s", e.runPrefix, name)
	replyTo := fmt.Sprintf("judge:results:%s-%s", e.runPrefix, name)

	rawPayload, err := json.Marshal(payload)
	if err != nil {
		t.Fatalf("marshal submission payload: %v", err)
	}
	env := contract.JobEnvelope{
		SchemaVersion: contract.SchemaVersionV1,
		ContentType:   contract.ContentTypeJSON,
		JobID:         jobID,
		CallerID:      "s1-submission-it",
		JobType:       contract.JobTypeSubmission,
		Priority:      contract.PriorityNormal,
		ReplyTo:       replyTo,
		CreatedAt:     time.Now().UTC().Format(time.RFC3339),
		Payload:       rawPayload,
	}
	rawEnv, err := json.Marshal(env)
	if err != nil {
		t.Fatalf("marshal job envelope: %v", err)
	}

	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()

	if err := e.rdb.XAdd(ctx, &redis.XAddArgs{
		Stream: contract.StreamJobsNormal,
		ID:     "*",
		Values: map[string]any{"payload": string(rawEnv)},
	}).Err(); err != nil {
		t.Fatalf("XADD %s failed: %v", contract.StreamJobsNormal, err)
	}

	var events []contract.ResultEvent
	lastID := "0-0"
	deadline := time.Now().Add(timeout)

	for time.Now().Before(deadline) {
		remaining := time.Until(deadline)
		block := 2 * time.Second
		if remaining < block {
			block = remaining
		}
		streams, err := e.rdb.XRead(ctx, &redis.XReadArgs{
			Streams: []string{replyTo, lastID},
			Count:   50,
			Block:   block,
		}).Result()
		if err == redis.Nil {
			continue
		}
		if err != nil {
			t.Fatalf("XREAD %s failed: %v", replyTo, err)
		}

		for _, s := range streams {
			for _, m := range s.Messages {
				lastID = m.ID
				raw, ok := m.Values["payload"].(string)
				if !ok {
					t.Fatalf("missing string payload in %s: %+v", replyTo, m.Values)
				}
				var ev contract.ResultEvent
				if err := json.Unmarshal([]byte(raw), &ev); err != nil {
					t.Fatalf("unmarshal result event: %v (raw=%s)", err, raw)
				}
				if ev.SchemaVersion != contract.SchemaVersionV1 {
					t.Fatalf("schema_version = %q, want %q", ev.SchemaVersion, contract.SchemaVersionV1)
				}
				if ev.JobID != jobID {
					t.Fatalf("job_id = %q, want %q", ev.JobID, jobID)
				}
				events = append(events, ev)
				if ev.IsFinal {
					assertMonotonicEvents(t, events)
					return events
				}
			}
		}
	}

	t.Fatalf("timed out waiting for final submission event on %s (got %d events: %+v)", replyTo, len(events), events)
	return nil
}

func assertMonotonicEvents(t *testing.T, events []contract.ResultEvent) {
	t.Helper()
	if len(events) == 0 {
		t.Fatalf("expected at least 1 event")
	}
	for i, ev := range events {
		wantSeq := i + 1
		if ev.Seq != wantSeq {
			t.Fatalf("event[%d] seq = %d, want %d (events=%+v)", i, ev.Seq, wantSeq, events)
		}
		wantFinal := i == len(events)-1
		if ev.IsFinal != wantFinal {
			t.Fatalf("event[%d] is_final = %v, want %v", i, ev.IsFinal, wantFinal)
		}
	}
	if events[len(events)-1].EventType != contract.EventTypeFinished {
		t.Fatalf("final event type = %s, want finished", events[len(events)-1].EventType)
	}
}

func (e *testEnv) assertZeroPendingAllLanes(t *testing.T) {
	t.Helper()
	for _, stream := range []string{contract.StreamJobsHigh, contract.StreamJobsNormal} {
		deadline := time.Now().Add(3 * time.Second)
		for time.Now().Before(deadline) {
			ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
			pending, err := e.rdb.XPending(ctx, stream, contract.ConsumerGroupWorkers).Result()
			cancel()
			if err != nil {
				t.Fatalf("XPENDING %s failed: %v", stream, err)
			}
			if pending.Count == 0 {
				break
			}
			time.Sleep(100 * time.Millisecond)
		}
		ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
		pending, _ := e.rdb.XPending(ctx, stream, contract.ConsumerGroupWorkers).Result()
		cancel()
		if pending != nil && pending.Count != 0 {
			t.Fatalf("expected 0 pending messages in %s/%s, got %+v", stream, contract.ConsumerGroupWorkers, pending)
		}
	}
}

func approxEq(a, b float64) bool {
	return math.Abs(a-b) <= 1e-9
}

func createStandardABBundle(t *testing.T, root, bundleID, version string) {
	t.Helper()
	bDir := filepath.Join(root, bundleID, version)
	_ = os.MkdirAll(filepath.Join(root, bundleID), 0o755)
	_ = os.Chmod(filepath.Join(root, bundleID), 0o755)
	_ = os.MkdirAll(bDir, 0o755)
	_ = os.Chmod(bDir, 0o755)

	in1, out1 := []byte("1 2\n"), []byte("3\r\n")
	in2, out2 := []byte("100 250\n"), []byte("350  \t\n\n")
	in3, out3 := []byte("-5 12\n"), []byte("7\n")

	writeFixtureFile(t, filepath.Join(bDir, "cases", "001.in"), in1)
	writeFixtureFile(t, filepath.Join(bDir, "cases", "001.out"), out1)
	writeFixtureFile(t, filepath.Join(bDir, "cases", "002.in"), in2)
	writeFixtureFile(t, filepath.Join(bDir, "cases", "002.out"), out2)
	writeFixtureFile(t, filepath.Join(bDir, "cases", "003.in"), in3)
	writeFixtureFile(t, filepath.Join(bDir, "cases", "003.out"), out3)

	manifest := fmt.Sprintf(`{
		"schema_version": "1.0",
		"cases": [
			{"case_id": "001", "input_file": "cases/001.in", "output_file": "cases/001.out", "weight": 20, "input_sha256": %q, "output_sha256": %q},
			{"case_id": "002", "input_file": "cases/002.in", "output_file": "cases/002.out", "weight": 30, "input_sha256": %q, "output_sha256": %q},
			{"case_id": "003", "input_file": "cases/003.in", "output_file": "cases/003.out", "weight": 50}
		]
	}`, sha256String(in1), sha256String(out1), sha256String(in2), sha256String(out2))
	writeFixtureFile(t, filepath.Join(bDir, "manifest.json"), []byte(manifest))
}

func TestSubmission_StandardAC_AndProgressStream(t *testing.T) {
	env := setupEnv(t)
	tcRoot := testcasesHostMountDir(t)
	bundleID := env.runPrefix + "-std-ab"
	createStandardABBundle(t, tcRoot, bundleID, "v1")

	src := `#include <iostream>
int main() {
  long long a, b;
  if (!(std::cin >> a >> b)) return 1;
  std::cout << (a + b) << "   \t\r\n\n";
  return 0;
}
`
	events := env.enqueueSubmission(t, "std-ac", contract.SubmissionPayload{
		Language:      contract.LangCPP17,
		SourceCode:    src,
		TimeLimitMS:   2000,
		MemoryLimitKB: 65536,
		TestBundle:    contract.TestBundleRef{BundleID: bundleID, Version: "v1"},
	}, 30*time.Second)

	if len(events) != 5 {
		t.Fatalf("expected 5 events (compiling + 3 progress + finished), got %d: %+v", len(events), events)
	}
	if events[0].EventType != contract.EventTypeCompiling {
		t.Fatalf("event[0] = %s, want compiling", events[0].EventType)
	}
	for i, wantID := range []string{"001", "002", "003"} {
		ev := events[i+1]
		if ev.EventType != contract.EventTypeTestcaseProgress || ev.Case == nil || ev.Case.CaseID != wantID || ev.Case.Verdict != contract.VerdictAC {
			t.Fatalf("progress event[%d] unexpected: %+v", i+1, ev)
		}
	}
	fin := events[4]
	if fin.Verdict != contract.VerdictAC {
		t.Fatalf("final verdict = %s, want AC", fin.Verdict)
	}
	if fin.Compile == nil || !fin.Compile.OK {
		t.Fatalf("expected compile.ok=true, got %+v", fin.Compile)
	}
	if fin.Summary == nil || fin.Summary.RawScore == nil || fin.Summary.MaxScore == nil ||
		!approxEq(*fin.Summary.RawScore, 100) || !approxEq(*fin.Summary.MaxScore, 100) {
		t.Fatalf("summary unexpected: %+v", fin.Summary)
	}
	if len(fin.Cases) != 3 {
		t.Fatalf("len(fin.Cases) = %d, want 3", len(fin.Cases))
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPendingAllLanes(t)
}

func TestSubmission_FloatTolerance_ACAndWA(t *testing.T) {
	env := setupEnv(t)
	tcRoot := testcasesHostMountDir(t)
	bundleID := env.runPrefix + "-float"
	bDir := filepath.Join(tcRoot, bundleID, "v1")
	writeFixtureFile(t, filepath.Join(bDir, "cases", "001.in"), []byte("1\n"))
	writeFixtureFile(t, filepath.Join(bDir, "cases", "001.out"), []byte("Case #1: 3.14159265 1000000000000.0\n"))
	writeFixtureFile(t, filepath.Join(bDir, "cases", "002.in"), []byte("2\n"))
	writeFixtureFile(t, filepath.Join(bDir, "cases", "002.out"), []byte("Case #2: 0.0000001\n"))
	writeFixtureFile(t, filepath.Join(bDir, "manifest.json"), []byte(`{
		"schema_version": "1.0",
		"checker": {"mode": "float_tolerance", "eps": 1e-6},
		"cases": [
			{"case_id": "001", "input_file": "cases/001.in", "output_file": "cases/001.out"},
			{"case_id": "002", "input_file": "cases/002.in", "output_file": "cases/002.out"}
		]
	}`))

	// Within tolerance (relative on 1e12, absolute on 1e-7).
	acSrc := `#include <iostream>
int main() {
  int t;
  std::cin >> t;
  if (t == 1) std::cout << "Case #1: 3.141593 1000000500000\n";
  else std::cout << "Case #2: 0.0000005\n";
  return 0;
}
`
	evAC := env.enqueueSubmission(t, "float-ac", contract.SubmissionPayload{
		Language:      contract.LangCPP17,
		SourceCode:    acSrc,
		TimeLimitMS:   2000,
		MemoryLimitKB: 65536,
		TestBundle:    contract.TestBundleRef{BundleID: bundleID, Version: "v1"},
	}, 30*time.Second)
	finAC := evAC[len(evAC)-1]
	if finAC.Verdict != contract.VerdictAC || !approxEq(*finAC.Summary.RawScore, 2.0) || !approxEq(*finAC.Summary.MaxScore, 2.0) {
		t.Fatalf("float AC failed: %+v", finAC)
	}

	// Emitting NaN on case 2 must be rejected as WA.
	waSrc := `#include <iostream>
int main() {
  int t;
  std::cin >> t;
  if (t == 1) std::cout << "Case #1: 3.14159265 1000000000000.0\n";
  else std::cout << "Case #2: NaN\n";
  return 0;
}
`
	evWA := env.enqueueSubmission(t, "float-nan-wa", contract.SubmissionPayload{
		Language:      contract.LangCPP17,
		SourceCode:    waSrc,
		TimeLimitMS:   2000,
		MemoryLimitKB: 65536,
		TestBundle:    contract.TestBundleRef{BundleID: bundleID, Version: "v1"},
	}, 30*time.Second)
	finWA := evWA[len(evWA)-1]
	if finWA.Verdict != contract.VerdictWA || finWA.Cases[0].Verdict != contract.VerdictAC || finWA.Cases[1].Verdict != contract.VerdictWA {
		t.Fatalf("float NaN WA unexpected: %+v", finWA)
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPendingAllLanes(t)
}

func TestSubmission_WA_NeverPE_AndStopOnFirstFailure(t *testing.T) {
	env := setupEnv(t)
	tcRoot := testcasesHostMountDir(t)
	bundleID := env.runPrefix + "-wa-stop"
	bDir := filepath.Join(tcRoot, bundleID, "v1")
	writeFixtureFile(t, filepath.Join(bDir, "cases", "001.in"), []byte("1\n"))
	writeFixtureFile(t, filepath.Join(bDir, "cases", "001.out"), []byte("1 2\n"))
	writeFixtureFile(t, filepath.Join(bDir, "cases", "002.in"), []byte("2\n"))
	writeFixtureFile(t, filepath.Join(bDir, "cases", "002.out"), []byte("3 4\n"))
	writeFixtureFile(t, filepath.Join(bDir, "cases", "003.in"), []byte("3\n"))
	writeFixtureFile(t, filepath.Join(bDir, "cases", "003.out"), []byte("5 6\n"))
	writeFixtureFile(t, filepath.Join(bDir, "manifest.json"), []byte(`{
		"schema_version": "1.0",
		"cases": [
			{"case_id": "001", "input_file": "cases/001.in", "output_file": "cases/001.out"},
			{"case_id": "002", "input_file": "cases/002.in", "output_file": "cases/002.out"},
			{"case_id": "003", "input_file": "cases/003.in", "output_file": "cases/003.out"}
		]
	}`))

	// Case 1 AC; Case 2 prints extra internal space -> WA (never PE); Case 3 must be skipped.
	src := `#include <iostream>
int main() {
  int t;
  std::cin >> t;
  if (t == 1) std::cout << "1 2\n";
  else if (t == 2) std::cout << "3  4\n";
  else std::cout << "5 6\n";
  return 0;
}
`
	events := env.enqueueSubmission(t, "wa-stop", contract.SubmissionPayload{
		Language:           contract.LangCPP17,
		SourceCode:         src,
		TimeLimitMS:        2000,
		MemoryLimitKB:      65536,
		TestBundle:         contract.TestBundleRef{BundleID: bundleID, Version: "v1"},
		StopOnFirstFailure: true,
	}, 30*time.Second)

	// compiling (1), case 001 (2), case 002 (3), finished (4) -> case 003 skipped.
	if len(events) != 4 {
		t.Fatalf("expected 4 events with stop_on_first_failure, got %d: %+v", len(events), events)
	}
	fin := events[3]
	if fin.Verdict != contract.VerdictWA || len(fin.Cases) != 2 ||
		fin.Cases[0].Verdict != contract.VerdictAC || fin.Cases[1].Verdict != contract.VerdictWA {
		t.Fatalf("unexpected stop_on_first_failure result: %+v", fin)
	}
	if !approxEq(*fin.Summary.RawScore, 1.0) || !approxEq(*fin.Summary.MaxScore, 3.0) {
		t.Fatalf("score = %v / %v, want 1 / 3", *fin.Summary.RawScore, *fin.Summary.MaxScore)
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPendingAllLanes(t)
}

func TestSubmission_OLE_Exceeding64MiB(t *testing.T) {
	env := setupEnv(t)
	tcRoot := testcasesHostMountDir(t)
	bundleID := env.runPrefix + "-ole"
	bDir := filepath.Join(tcRoot, bundleID, "v1")
	writeFixtureFile(t, filepath.Join(bDir, "cases", "001.in"), []byte("1\n"))
	writeFixtureFile(t, filepath.Join(bDir, "cases", "001.out"), []byte("ok\n"))
	writeFixtureFile(t, filepath.Join(bDir, "manifest.json"), []byte(`{
		"schema_version": "1.0",
		"cases": [{"case_id": "001", "input_file": "cases/001.in", "output_file": "cases/001.out"}]
	}`))

	// Writes 65 MiB (> 64 MiB limit) under a 64 MiB memory limit to confirm
	// output pipe isolation classifies as OLE (not MLE).
	src := `#include <cstdio>
#include <vector>
int main() {
  std::vector<char> chunk(1024 * 1024, 'A');
  for (int i = 0; i < 65; ++i) {
    if (std::fwrite(chunk.data(), 1, chunk.size(), stdout) != chunk.size()) break;
  }
  return 0;
}
`
	events := env.enqueueSubmission(t, "ole", contract.SubmissionPayload{
		Language:      contract.LangCPP17,
		SourceCode:    src,
		TimeLimitMS:   5000,
		MemoryLimitKB: 65536,
		TestBundle:    contract.TestBundleRef{BundleID: bundleID, Version: "v1"},
	}, 45*time.Second)

	fin := events[len(events)-1]
	if fin.Verdict != contract.VerdictOLE || len(fin.Cases) != 1 || fin.Cases[0].Verdict != contract.VerdictOLE {
		t.Fatalf("expected OLE for >64MiB stdout, got verdict=%s cases=%+v", fin.Verdict, fin.Cases)
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPendingAllLanes(t)
}

func TestSubmission_OLE_InfiniteStdoutLoop(t *testing.T) {
	env := setupEnv(t)
	tcRoot := testcasesHostMountDir(t)
	bundleID := env.runPrefix + "-ole-inf"
	bDir := filepath.Join(tcRoot, bundleID, "v1")
	writeFixtureFile(t, filepath.Join(bDir, "cases", "001.in"), []byte("1\n"))
	writeFixtureFile(t, filepath.Join(bDir, "cases", "001.out"), []byte("ok\n"))
	writeFixtureFile(t, filepath.Join(bDir, "manifest.json"), []byte(`{
		"schema_version": "1.0",
		"cases": [{"case_id": "001", "input_file": "cases/001.in", "output_file": "cases/001.out"}]
	}`))

	// Infinite stdout loop under Pipe: true drains past 64 MiB until time limit
	// fires; go-judge returns TimeLimitExceeded alongside stdout CollectSizeExceeded,
	// which must still classify as OLE (not TLE).
	src := `#include <cstring>
#include <unistd.h>
int main() {
  char buf[65536];
  std::memset(buf, 'A', sizeof(buf));
  while (true) {
    if (write(1, buf, sizeof(buf)) <= 0) break;
  }
  return 0;
}
`
	events := env.enqueueSubmission(t, "ole-inf", contract.SubmissionPayload{
		Language:      contract.LangCPP17,
		SourceCode:    src,
		TimeLimitMS:   1000,
		MemoryLimitKB: 65536,
		TestBundle:    contract.TestBundleRef{BundleID: bundleID, Version: "v1"},
	}, 45*time.Second)

	fin := events[len(events)-1]
	if fin.Verdict != contract.VerdictOLE || len(fin.Cases) != 1 || fin.Cases[0].Verdict != contract.VerdictOLE {
		t.Fatalf("expected OLE for infinite stdout loop, got verdict=%s cases=%+v", fin.Verdict, fin.Cases)
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPendingAllLanes(t)
}

func TestSubmission_TLE_MLE_RE_AndCE(t *testing.T) {
	env := setupEnv(t)
	tcRoot := testcasesHostMountDir(t)
	bundleID := env.runPrefix + "-verdicts"
	bDir := filepath.Join(tcRoot, bundleID, "v1")
	writeFixtureFile(t, filepath.Join(bDir, "cases", "001.in"), []byte("1\n"))
	writeFixtureFile(t, filepath.Join(bDir, "cases", "001.out"), []byte("1\n"))
	writeFixtureFile(t, filepath.Join(bDir, "manifest.json"), []byte(`{
		"schema_version": "1.0",
		"cases": [{"case_id": "001", "input_file": "cases/001.in", "output_file": "cases/001.out"}]
	}`))

	t.Run("TLE", func(t *testing.T) {
		ev := env.enqueueSubmission(t, "tle", contract.SubmissionPayload{
			Language:      contract.LangCPP17,
			SourceCode:    "int main() { volatile long long x = 0; while (true) ++x; }\n",
			TimeLimitMS:   500,
			MemoryLimitKB: 65536,
			TestBundle:    contract.TestBundleRef{BundleID: bundleID, Version: "v1"},
		}, 30*time.Second)
		fin := ev[len(ev)-1]
		if fin.Verdict != contract.VerdictTLE || fin.Cases[0].Verdict != contract.VerdictTLE {
			t.Fatalf("expected TLE, got %+v", fin)
		}
	})

	t.Run("MLE", func(t *testing.T) {
		src := `#include <cstdlib>
int main() {
  const size_t n = 64ULL * 1024 * 1024;
  volatile char* p = static_cast<volatile char*>(std::malloc(n));
  if (!p) return 2;
  for (size_t i = 0; i < n; i += 4096) p[i] = static_cast<char>(i);
  return p[n - 4096] == 0 ? 0 : 1;
}
`
		ev := env.enqueueSubmission(t, "mle", contract.SubmissionPayload{
			Language:      contract.LangCPP17,
			SourceCode:    src,
			TimeLimitMS:   2000,
			MemoryLimitKB: 32768,
			TestBundle:    contract.TestBundleRef{BundleID: bundleID, Version: "v1"},
		}, 30*time.Second)
		fin := ev[len(ev)-1]
		if fin.Verdict != contract.VerdictMLE || fin.Cases[0].Verdict != contract.VerdictMLE {
			t.Fatalf("expected MLE, got %+v", fin)
		}
	})

	t.Run("RE", func(t *testing.T) {
		ev := env.enqueueSubmission(t, "re", contract.SubmissionPayload{
			Language:      contract.LangCPP17,
			SourceCode:    "int main() { volatile int* p = nullptr; *p = 42; return 0; }\n",
			TimeLimitMS:   2000,
			MemoryLimitKB: 65536,
			TestBundle:    contract.TestBundleRef{BundleID: bundleID, Version: "v1"},
		}, 30*time.Second)
		fin := ev[len(ev)-1]
		if fin.Verdict != contract.VerdictRE || fin.Cases[0].Verdict != contract.VerdictRE {
			t.Fatalf("expected RE, got %+v", fin)
		}
	})

	t.Run("CE skips testcase_progress", func(t *testing.T) {
		ev := env.enqueueSubmission(t, "ce", contract.SubmissionPayload{
			Language:      contract.LangCPP17,
			SourceCode:    "int main( { broken syntax\n",
			TimeLimitMS:   2000,
			MemoryLimitKB: 65536,
			TestBundle:    contract.TestBundleRef{BundleID: bundleID, Version: "v1"},
		}, 30*time.Second)
		if len(ev) != 2 {
			t.Fatalf("expected exactly 2 events (compiling + finished) on CE, got %d: %+v", len(ev), ev)
		}
		if ev[0].EventType != contract.EventTypeCompiling || ev[1].EventType != contract.EventTypeFinished ||
			ev[1].Verdict != contract.VerdictCE || ev[1].Compile == nil || ev[1].Compile.OK {
			t.Fatalf("unexpected CE events: %+v", ev)
		}
	})

	env.assertNoCachedFiles(t)
	env.assertZeroPendingAllLanes(t)
}

func TestSubmission_OISubtasksBundledMin(t *testing.T) {
	env := setupEnv(t)
	tcRoot := testcasesHostMountDir(t)
	bundleID := env.runPrefix + "-oi"
	bDir := filepath.Join(tcRoot, bundleID, "v1")
	for _, c := range []struct {
		id  string
		in  string
		out string
	}{
		{"001", "10\n", "10\n"},
		{"002", "20\n", "20\n"},
		{"003", "30\n", "30\n"},
		{"004", "40\n", "40\n"},
	} {
		writeFixtureFile(t, filepath.Join(bDir, "cases", c.id+".in"), []byte(c.in))
		writeFixtureFile(t, filepath.Join(bDir, "cases", c.id+".out"), []byte(c.out))
	}
	writeFixtureFile(t, filepath.Join(bDir, "manifest.json"), []byte(`{
		"schema_version": "1.0",
		"subtasks": [
			{"subtask_id": "st1", "max_score": 30},
			{"subtask_id": "st2", "max_score": 70}
		],
		"cases": [
			{"case_id": "001", "subtask_id": "st1", "input_file": "cases/001.in", "output_file": "cases/001.out"},
			{"case_id": "002", "subtask_id": "st1", "input_file": "cases/002.in", "output_file": "cases/002.out"},
			{"case_id": "003", "subtask_id": "st2", "input_file": "cases/003.in", "output_file": "cases/003.out"},
			{"case_id": "004", "subtask_id": "st2", "input_file": "cases/004.in", "output_file": "cases/004.out"}
		]
	}`))

	// Passes st1 (10, 20) and st2 case 003 (30), fails st2 case 004 (40) -> bundled min gives 30/100.
	src := `#include <iostream>
int main() {
  int x;
  std::cin >> x;
  if (x == 40) std::cout << "999\n";
  else std::cout << x << '\n';
  return 0;
}
`
	events := env.enqueueSubmission(t, "oi-subtasks", contract.SubmissionPayload{
		Language:      contract.LangCPP17,
		SourceCode:    src,
		TimeLimitMS:   2000,
		MemoryLimitKB: 65536,
		TestBundle:    contract.TestBundleRef{BundleID: bundleID, Version: "v1"},
	}, 30*time.Second)

	if len(events) != 6 {
		t.Fatalf("expected 6 events (compiling + 4 progress + finished), got %d", len(events))
	}
	fin := events[5]
	if fin.Verdict != contract.VerdictWA {
		t.Fatalf("verdict = %s, want WA", fin.Verdict)
	}
	if !approxEq(*fin.Summary.RawScore, 30.0) || !approxEq(*fin.Summary.MaxScore, 100.0) {
		t.Fatalf("OI score = %v / %v, want 30 / 100", *fin.Summary.RawScore, *fin.Summary.MaxScore)
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPendingAllLanes(t)
}

func TestSubmission_SE_MissingBadChecksumTraversalAndEscapingSymlink(t *testing.T) {
	env := setupEnv(t)
	tcRoot := testcasesHostMountDir(t)

	// 1. Missing bundle -> single terminal SE.
	t.Run("missing bundle", func(t *testing.T) {
		ev := env.enqueueSubmission(t, "se-missing", contract.SubmissionPayload{
			Language:      contract.LangCPP17,
			SourceCode:    "int main(){return 0;}\n",
			TimeLimitMS:   1000,
			MemoryLimitKB: 65536,
			TestBundle:    contract.TestBundleRef{BundleID: "does-not-exist", Version: "v1"},
		}, 15*time.Second)
		if len(ev) != 1 || ev[0].Verdict != contract.VerdictSE || ev[0].Error == "" {
			t.Fatalf("expected single SE event, got %+v", ev)
		}
	})

	// 2. Bad input_sha256 checksum -> single terminal SE.
	t.Run("bad checksum", func(t *testing.T) {
		bundleID := env.runPrefix + "-badsha"
		bDir := filepath.Join(tcRoot, bundleID, "v1")
		writeFixtureFile(t, filepath.Join(bDir, "cases", "001.in"), []byte("1\n"))
		writeFixtureFile(t, filepath.Join(bDir, "cases", "001.out"), []byte("1\n"))
		writeFixtureFile(t, filepath.Join(bDir, "manifest.json"), []byte(`{
			"schema_version": "1.0",
			"cases": [{
				"case_id": "001",
				"input_file": "cases/001.in",
				"output_file": "cases/001.out",
				"input_sha256": "0000000000000000000000000000000000000000000000000000000000000000"
			}]
		}`))

		ev := env.enqueueSubmission(t, "se-badsha", contract.SubmissionPayload{
			Language:      contract.LangCPP17,
			SourceCode:    "int main(){return 0;}\n",
			TimeLimitMS:   1000,
			MemoryLimitKB: 65536,
			TestBundle:    contract.TestBundleRef{BundleID: bundleID, Version: "v1"},
		}, 15*time.Second)
		if len(ev) != 1 || ev[0].Verdict != contract.VerdictSE || !strings.Contains(ev[0].Error, "checksum") {
			t.Fatalf("expected single SE mentioning checksum, got %+v", ev)
		}
	})

	// 3. Path traversal in bundle_id -> single terminal SE.
	t.Run("path traversal bundle_id", func(t *testing.T) {
		ev := env.enqueueSubmission(t, "se-traversal", contract.SubmissionPayload{
			Language:      contract.LangCPP17,
			SourceCode:    "int main(){return 0;}\n",
			TimeLimitMS:   1000,
			MemoryLimitKB: 65536,
			TestBundle:    contract.TestBundleRef{BundleID: "../etc", Version: "v1"},
		}, 15*time.Second)
		if len(ev) != 1 || ev[0].Verdict != contract.VerdictSE || !strings.Contains(ev[0].Error, "invalid_path") {
			t.Fatalf("expected single SE mentioning invalid_path, got %+v", ev)
		}
	})

	// 4. Escaping symlink inside bundle -> single terminal SE.
	t.Run("escaping symlink", func(t *testing.T) {
		bundleID := env.runPrefix + "-sym"
		bDir := filepath.Join(tcRoot, bundleID, "v1")
		writeFixtureFile(t, filepath.Join(bDir, "cases", "001.out"), []byte("1\n"))
		if err := os.Symlink("/etc/ssl/certs/ca-certificates.crt", filepath.Join(bDir, "cases", "001.in")); err != nil {
			t.Fatalf("symlink: %v", err)
		}
		writeFixtureFile(t, filepath.Join(bDir, "manifest.json"), []byte(`{
			"schema_version": "1.0",
			"cases": [{"case_id": "001", "input_file": "cases/001.in", "output_file": "cases/001.out"}]
		}`))

		ev := env.enqueueSubmission(t, "se-symlink", contract.SubmissionPayload{
			Language:      contract.LangCPP17,
			SourceCode:    "int main(){return 0;}\n",
			TimeLimitMS:   1000,
			MemoryLimitKB: 65536,
			TestBundle:    contract.TestBundleRef{BundleID: bundleID, Version: "v1"},
		}, 15*time.Second)
		if len(ev) != 1 || ev[0].Verdict != contract.VerdictSE || !strings.Contains(ev[0].Error, "invalid_path") {
			t.Fatalf("expected single SE mentioning invalid_path for escaping symlink, got %+v", ev)
		}
	})

	env.assertNoCachedFiles(t)
	env.assertZeroPendingAllLanes(t)
}
