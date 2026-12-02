//go:build integration

package integration

import (
	"context"
	"path/filepath"
	"strings"
	"testing"
	"time"
	"unicode/utf8"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
)

func (e *testEnv) listCachedFileIDs(t *testing.T) map[string]string {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	files, err := e.sandbox.FileList(ctx)
	if err != nil {
		t.Fatalf("sandbox FileList failed: %v", err)
	}
	return files
}

func (e *testEnv) cleanupNewCachedFiles(t *testing.T, baseline map[string]string) {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	files, err := e.sandbox.FileList(ctx)
	if err != nil {
		t.Logf("cleanup FileList failed: %v", err)
		return
	}
	for id := range files {
		if _, existed := baseline[id]; !existed {
			_ = e.sandbox.FileDelete(ctx, id)
		}
	}
}

func diffNewFileIDs(baseline, current map[string]string) []string {
	var added []string
	for id := range current {
		if _, existed := baseline[id]; !existed {
			added = append(added, id)
		}
	}
	return added
}

func TestSubmission_SPJ_AC_WA_PE_SE(t *testing.T) {
	env := setupEnv(t)
	baseline := env.listCachedFileIDs(t)
	t.Cleanup(func() { env.cleanupNewCachedFiles(t, baseline) })

	tcRoot := testcasesHostMountDir(t)
	bundleID := env.runPrefix + "-spj-basic"
	bDir := filepath.Join(tcRoot, bundleID, "v1")

	// Real Testlib SPJ verifying two integers sum to target from input,
	// reading all three files (input, user output, expected answer).
	spjSrc := `#include <testlib.h>
#include <string>

int main(int argc, char* argv[]) {
  registerTestlibCmd(argc, argv);
  long long target = inf.readLong();
  long long ansA = ans.readLong();
  long long ansB = ans.readLong();
  if (ansA + ansB != target) {
    quitf(_fail, "corrupt answer file: %lld + %lld != %lld", ansA, ansB, target);
  }
  std::string tok = ouf.readToken();
  if (tok == "BAD_FORMAT") {
    quitf(_pe, "bad presentation token");
  }
  long long a = stringToLongLong(ouf, tok.c_str());
  long long b = ouf.readLong();
  if (a + b != target) {
    quitf(_wa, "sum %lld != %lld", a + b, target);
  }
  quitf(_ok, "valid pair (%lld, %lld)", a, b);
}
`
	writeFixtureFile(t, filepath.Join(bDir, "cases", "001.in"), []byte("10\n"))
	writeFixtureFile(t, filepath.Join(bDir, "cases", "001.out"), []byte("1 9\n"))
	writeFixtureFile(t, filepath.Join(bDir, "cases", "002.in"), []byte("25\n"))
	writeFixtureFile(t, filepath.Join(bDir, "cases", "002.out"), []byte("10 15\n"))
	writeFixtureFile(t, filepath.Join(bDir, "spj", "checker.cpp"), []byte(spjSrc))
	// Omit spj_source to verify default spj/checker.cpp resolution.
	writeFixtureFile(t, filepath.Join(bDir, "manifest.json"), []byte(`{
		"schema_version": "1.0",
		"checker": {"mode": "custom_spj"},
		"cases": [
			{"case_id": "001", "input_file": "cases/001.in", "output_file": "cases/001.out"},
			{"case_id": "002", "input_file": "cases/002.in", "output_file": "cases/002.out"}
		]
	}`))

	t.Run("AC with alternative valid solution (exit 0)", func(t *testing.T) {
		src := `#include <iostream>
int main() {
  long long s;
  if (!(std::cin >> s)) return 1;
  std::cout << 3 << ' ' << (s - 3) << '\n';
  return 0;
}
`
		ev := env.enqueueSubmission(t, "spj-ac", contract.SubmissionPayload{
			Language:      contract.LangCPP17,
			SourceCode:    src,
			TimeLimitMS:   2000,
			MemoryLimitKB: 65536,
			TestBundle:    contract.TestBundleRef{BundleID: bundleID, Version: "v1"},
		}, 45*time.Second)

		fin := ev[len(ev)-1]
		if fin.Verdict != contract.VerdictAC || len(fin.Cases) != 2 {
			t.Fatalf("expected AC with 2 cases, got %+v", fin)
		}
		if !approxEq(*fin.Summary.RawScore, 2.0) || !approxEq(*fin.Summary.MaxScore, 2.0) {
			t.Fatalf("score = %v/%v, want 2/2", *fin.Summary.RawScore, *fin.Summary.MaxScore)
		}
		if !strings.Contains(fin.Cases[0].CheckerMessage, "valid pair (3, 7)") {
			t.Fatalf("unexpected AC checker_message: %q", fin.Cases[0].CheckerMessage)
		}
	})

	t.Run("WA from quitf(_wa) (exit 1)", func(t *testing.T) {
		src := `#include <iostream>
int main() {
  long long s;
  std::cin >> s;
  std::cout << 0 << ' ' << (s + 1) << '\n';
  return 0;
}
`
		ev := env.enqueueSubmission(t, "spj-wa", contract.SubmissionPayload{
			Language:      contract.LangCPP17,
			SourceCode:    src,
			TimeLimitMS:   2000,
			MemoryLimitKB: 65536,
			TestBundle:    contract.TestBundleRef{BundleID: bundleID, Version: "v1"},
		}, 45*time.Second)

		fin := ev[len(ev)-1]
		if fin.Verdict != contract.VerdictWA || fin.Cases[0].Verdict != contract.VerdictWA || fin.Cases[0].ScoreRatio != 0.0 {
			t.Fatalf("expected WA, got %+v", fin)
		}
		if !strings.Contains(fin.Cases[0].CheckerMessage, "wrong answer") {
			t.Fatalf("expected Testlib WA message, got %q", fin.Cases[0].CheckerMessage)
		}
	})

	t.Run("PE from quitf(_pe) (exit 2)", func(t *testing.T) {
		src := `#include <iostream>
int main() {
  std::cout << "BAD_FORMAT\n";
  return 0;
}
`
		ev := env.enqueueSubmission(t, "spj-pe", contract.SubmissionPayload{
			Language:      contract.LangCPP17,
			SourceCode:    src,
			TimeLimitMS:   2000,
			MemoryLimitKB: 65536,
			TestBundle:    contract.TestBundleRef{BundleID: bundleID, Version: "v1"},
		}, 45*time.Second)

		fin := ev[len(ev)-1]
		if fin.Verdict != contract.VerdictPE || fin.Cases[0].Verdict != contract.VerdictPE || fin.Cases[0].ScoreRatio != 0.0 {
			t.Fatalf("expected PE, got %+v", fin)
		}
		if !strings.Contains(fin.Cases[0].CheckerMessage, "bad presentation token") {
			t.Fatalf("expected Testlib PE message, got %q", fin.Cases[0].CheckerMessage)
		}
	})

	t.Run("SE from quitf(_fail) (exit 3)", func(t *testing.T) {
		failBundleID := env.runPrefix + "-spj-fail"
		fDir := filepath.Join(tcRoot, failBundleID, "v1")
		writeFixtureFile(t, filepath.Join(fDir, "cases", "001.in"), []byte("10\n"))
		writeFixtureFile(t, filepath.Join(fDir, "cases", "001.out"), []byte("1 2\n")) // corrupt answer triggers _fail
		writeFixtureFile(t, filepath.Join(fDir, "spj", "checker.cpp"), []byte(spjSrc))
		writeFixtureFile(t, filepath.Join(fDir, "manifest.json"), []byte(`{
			"schema_version": "1.0",
			"checker": {"mode": "custom_spj", "spj_source": "spj/checker.cpp"},
			"cases": [{"case_id": "001", "input_file": "cases/001.in", "output_file": "cases/001.out"}]
		}`))

		ev := env.enqueueSubmission(t, "spj-fail", contract.SubmissionPayload{
			Language:      contract.LangCPP17,
			SourceCode:    "#include <iostream>\nint main(){ std::cout << \"5 5\\n\"; return 0; }\n",
			TimeLimitMS:   2000,
			MemoryLimitKB: 65536,
			TestBundle:    contract.TestBundleRef{BundleID: failBundleID, Version: "v1"},
		}, 45*time.Second)

		fin := ev[len(ev)-1]
		if fin.Verdict != contract.VerdictSE || len(fin.Cases) != 1 || fin.Cases[0].Verdict != contract.VerdictSE {
			t.Fatalf("expected SE from exit 3, got %+v", fin)
		}
		if !strings.Contains(fin.Cases[0].CheckerMessage, "corrupt answer file") {
			t.Fatalf("expected FAIL checker_message, got %q", fin.Cases[0].CheckerMessage)
		}
	})

	env.assertZeroPendingAllLanes(t)
}

func TestSubmission_SPJ_CompileFailureAndCheckerTimeout_SE(t *testing.T) {
	env := setupEnv(t)
	baseline := env.listCachedFileIDs(t)
	t.Cleanup(func() { env.cleanupNewCachedFiles(t, baseline) })

	tcRoot := testcasesHostMountDir(t)

	t.Run("SPJ compile failure returns SE and short-circuits remaining cases", func(t *testing.T) {
		bundleID := env.runPrefix + "-spj-ce"
		bDir := filepath.Join(tcRoot, bundleID, "v1")
		writeFixtureFile(t, filepath.Join(bDir, "cases", "001.in"), []byte("1\n"))
		writeFixtureFile(t, filepath.Join(bDir, "cases", "001.out"), []byte("1\n"))
		writeFixtureFile(t, filepath.Join(bDir, "cases", "002.in"), []byte("2\n"))
		writeFixtureFile(t, filepath.Join(bDir, "cases", "002.out"), []byte("2\n"))
		writeFixtureFile(t, filepath.Join(bDir, "spj", "checker.cpp"), []byte("#include <testlib.h>\nint main( { syntax_error_here\n"))
		writeFixtureFile(t, filepath.Join(bDir, "manifest.json"), []byte(`{
			"schema_version": "1.0",
			"checker": {"mode": "custom_spj"},
			"cases": [
				{"case_id": "001", "input_file": "cases/001.in", "output_file": "cases/001.out"},
				{"case_id": "002", "input_file": "cases/002.in", "output_file": "cases/002.out"}
			]
		}`))

		ev := env.enqueueSubmission(t, "spj-compile-fail", contract.SubmissionPayload{
			Language:      contract.LangCPP17,
			SourceCode:    "#include <iostream>\nint main(){ int x; std::cin >> x; std::cout << x << '\\n'; return 0; }\n",
			TimeLimitMS:   2000,
			MemoryLimitKB: 65536,
			TestBundle:    contract.TestBundleRef{BundleID: bundleID, Version: "v1"},
		}, 45*time.Second)

		fin := ev[len(ev)-1]
		if fin.Verdict != contract.VerdictSE || len(fin.Cases) != 1 || fin.Cases[0].Verdict != contract.VerdictSE {
			t.Fatalf("expected SE stopping on case 1, got %+v", fin)
		}
		if !strings.Contains(fin.Error, "spj compile failed") {
			t.Fatalf("expected error mentioning spj compile failed, got %q", fin.Error)
		}
	})

	t.Run("SPJ checker timeout returns SE", func(t *testing.T) {
		bundleID := env.runPrefix + "-spj-tle"
		bDir := filepath.Join(tcRoot, bundleID, "v1")
		writeFixtureFile(t, filepath.Join(bDir, "cases", "001.in"), []byte("1\n"))
		writeFixtureFile(t, filepath.Join(bDir, "cases", "001.out"), []byte("1\n"))
		timeoutSPJ := `#include <testlib.h>
int main(int argc, char* argv[]) {
  registerTestlibCmd(argc, argv);
  volatile unsigned long long x = 0;
  while (true) {
    ++x;
  }
  return static_cast<int>(x);
}
`
		writeFixtureFile(t, filepath.Join(bDir, "spj", "checker.cpp"), []byte(timeoutSPJ))
		writeFixtureFile(t, filepath.Join(bDir, "manifest.json"), []byte(`{
			"schema_version": "1.0",
			"checker": {"mode": "custom_spj"},
			"cases": [{"case_id": "001", "input_file": "cases/001.in", "output_file": "cases/001.out"}]
		}`))

		ev := env.enqueueSubmission(t, "spj-tle", contract.SubmissionPayload{
			Language:      contract.LangCPP17,
			SourceCode:    "#include <iostream>\nint main(){ int x; std::cin >> x; std::cout << x << '\\n'; return 0; }\n",
			TimeLimitMS:   2000,
			MemoryLimitKB: 65536,
			TestBundle:    contract.TestBundleRef{BundleID: bundleID, Version: "v1"},
		}, 45*time.Second)

		fin := ev[len(ev)-1]
		if fin.Verdict != contract.VerdictSE || len(fin.Cases) != 1 || fin.Cases[0].Verdict != contract.VerdictSE {
			t.Fatalf("expected SE for checker timeout, got %+v", fin)
		}
		if !strings.Contains(fin.Cases[0].CheckerMessage, "timed out") {
			t.Fatalf("expected checker_message mentioning timed out, got %q", fin.Cases[0].CheckerMessage)
		}
	})

	env.assertZeroPendingAllLanes(t)
}

func TestSubmission_SPJ_PartialPoints_AndOISubtasks(t *testing.T) {
	env := setupEnv(t)
	baseline := env.listCachedFileIDs(t)
	t.Cleanup(func() { env.cleanupNewCachedFiles(t, baseline) })

	tcRoot := testcasesHostMountDir(t)
	bundleID := env.runPrefix + "-spj-points-oi"
	bDir := filepath.Join(tcRoot, bundleID, "v1")

	pointsSPJ := `#include <testlib.h>
int main(int argc, char* argv[]) {
  registerTestlibCmd(argc, argv);
  int target = inf.readInt();
  int jury = ans.readInt();
  int user = ouf.readInt();
  if (jury != target) {
    quitf(_fail, "jury mismatch");
  }
  if (user == target) {
    quitp(1.0, "full points match");
  }
  if (user == target - 1) {
    quitp(0.6, "partial credit match");
  }
  quitf(_wa, "expected %d, got %d", target, user);
}
`
	for _, c := range []struct {
		id  string
		val string
	}{
		{"001", "10\n"},
		{"002", "20\n"},
		{"003", "30\n"},
		{"004", "40\n"},
	} {
		writeFixtureFile(t, filepath.Join(bDir, "cases", c.id+".in"), []byte(c.val))
		writeFixtureFile(t, filepath.Join(bDir, "cases", c.id+".out"), []byte(c.val))
	}
	writeFixtureFile(t, filepath.Join(bDir, "spj", "checker.cpp"), []byte(pointsSPJ))
	writeFixtureFile(t, filepath.Join(bDir, "manifest.json"), []byte(`{
		"schema_version": "1.0",
		"checker": {"mode": "custom_spj"},
		"subtasks": [
			{"subtask_id": "st1", "max_score": 40},
			{"subtask_id": "st2", "max_score": 60}
		],
		"cases": [
			{"case_id": "001", "subtask_id": "st1", "input_file": "cases/001.in", "output_file": "cases/001.out"},
			{"case_id": "002", "subtask_id": "st1", "input_file": "cases/002.in", "output_file": "cases/002.out"},
			{"case_id": "003", "subtask_id": "st2", "input_file": "cases/003.in", "output_file": "cases/003.out"},
			{"case_id": "004", "subtask_id": "st2", "input_file": "cases/004.in", "output_file": "cases/004.out"}
		]
	}`))

	// st1: case 001 -> 1.0 (AC), case 002 -> 0.6 (WA) => bundled min 40 * 0.6 = 24.0
	// st2: case 003 -> 1.0 (AC), case 004 -> 1.0 (AC) => bundled min 60 * 1.0 = 60.0
	// Total raw_score = 84.0 / 100.0, verdict = WA.
	src := `#include <iostream>
int main() {
  int x;
  std::cin >> x;
  if (x == 20) std::cout << 19 << '\n';
  else std::cout << x << '\n';
  return 0;
}
`
	ev := env.enqueueSubmission(t, "spj-points-oi", contract.SubmissionPayload{
		Language:      contract.LangCPP17,
		SourceCode:    src,
		TimeLimitMS:   2000,
		MemoryLimitKB: 65536,
		TestBundle:    contract.TestBundleRef{BundleID: bundleID, Version: "v1"},
	}, 45*time.Second)

	fin := ev[len(ev)-1]
	if fin.Verdict != contract.VerdictWA || len(fin.Cases) != 4 {
		t.Fatalf("expected WA with 4 cases, got %+v", fin)
	}
	if fin.Cases[0].Verdict != contract.VerdictAC || !approxEq(fin.Cases[0].ScoreRatio, 1.0) {
		t.Fatalf("case 001 unexpected: %+v", fin.Cases[0])
	}
	if fin.Cases[1].Verdict != contract.VerdictWA || !approxEq(fin.Cases[1].ScoreRatio, 0.6) {
		t.Fatalf("case 002 unexpected: %+v", fin.Cases[1])
	}
	if fin.Cases[2].Verdict != contract.VerdictAC || !approxEq(fin.Cases[2].ScoreRatio, 1.0) ||
		fin.Cases[3].Verdict != contract.VerdictAC || !approxEq(fin.Cases[3].ScoreRatio, 1.0) {
		t.Fatalf("st2 cases unexpected: %+v %+v", fin.Cases[2], fin.Cases[3])
	}
	if !approxEq(*fin.Summary.RawScore, 84.0) || !approxEq(*fin.Summary.MaxScore, 100.0) {
		t.Fatalf("OI partial score = %v / %v, want 84 / 100", *fin.Summary.RawScore, *fin.Summary.MaxScore)
	}

	// Flat weighted partial score: case 001 (weight 50) -> 1.0 (50), case 002 (weight 50) -> 0.6 (30) => 80 / 100.
	flatBundleID := env.runPrefix + "-spj-points-flat"
	fDir := filepath.Join(tcRoot, flatBundleID, "v1")
	writeFixtureFile(t, filepath.Join(fDir, "cases", "001.in"), []byte("10\n"))
	writeFixtureFile(t, filepath.Join(fDir, "cases", "001.out"), []byte("10\n"))
	writeFixtureFile(t, filepath.Join(fDir, "cases", "002.in"), []byte("20\n"))
	writeFixtureFile(t, filepath.Join(fDir, "cases", "002.out"), []byte("20\n"))
	writeFixtureFile(t, filepath.Join(fDir, "spj", "checker.cpp"), []byte(pointsSPJ))
	writeFixtureFile(t, filepath.Join(fDir, "manifest.json"), []byte(`{
		"schema_version": "1.0",
		"checker": {"mode": "custom_spj"},
		"cases": [
			{"case_id": "001", "weight": 50, "input_file": "cases/001.in", "output_file": "cases/001.out"},
			{"case_id": "002", "weight": 50, "input_file": "cases/002.in", "output_file": "cases/002.out"}
		]
	}`))

	evFlat := env.enqueueSubmission(t, "spj-points-flat", contract.SubmissionPayload{
		Language:      contract.LangCPP17,
		SourceCode:    src,
		TimeLimitMS:   2000,
		MemoryLimitKB: 65536,
		TestBundle:    contract.TestBundleRef{BundleID: flatBundleID, Version: "v1"},
	}, 45*time.Second)

	finFlat := evFlat[len(evFlat)-1]
	if finFlat.Verdict != contract.VerdictWA || len(finFlat.Cases) != 2 {
		t.Fatalf("expected WA with 2 cases for flat partial points, got %+v", finFlat)
	}
	if !approxEq(*finFlat.Summary.RawScore, 80.0) || !approxEq(*finFlat.Summary.MaxScore, 100.0) {
		t.Fatalf("flat partial score = %v / %v, want 80 / 100", *finFlat.Summary.RawScore, *finFlat.Summary.MaxScore)
	}

	env.assertZeroPendingAllLanes(t)
}

func TestSubmission_SPJ_OversizedUTF8StderrTruncation(t *testing.T) {
	env := setupEnv(t)
	baseline := env.listCachedFileIDs(t)
	t.Cleanup(func() { env.cleanupNewCachedFiles(t, baseline) })

	tcRoot := testcasesHostMountDir(t)
	bundleID := env.runPrefix + "-spj-utf8"
	bDir := filepath.Join(tcRoot, bundleID, "v1")

	utf8SPJ := `#include <testlib.h>
#include <string>
int main(int argc, char* argv[]) {
  registerTestlibCmd(argc, argv);
  (void)inf.readInt();
  (void)ans.readInt();
  (void)ouf.readInt();
  std::string msg;
  for (int i = 0; i < 600; ++i) {
    msg += "\xe8\xaf\x84\xe6\xb5\x8b\xf0\x9f\x94\xa5"; // 10-byte UTF-8 unit ("评测🔥") * 600 = 6000 bytes
  }
  quitf(_wa, "%s", msg.c_str());
}
`
	writeFixtureFile(t, filepath.Join(bDir, "cases", "001.in"), []byte("1\n"))
	writeFixtureFile(t, filepath.Join(bDir, "cases", "001.out"), []byte("1\n"))
	writeFixtureFile(t, filepath.Join(bDir, "spj", "checker.cpp"), []byte(utf8SPJ))
	writeFixtureFile(t, filepath.Join(bDir, "manifest.json"), []byte(`{
		"schema_version": "1.0",
		"checker": {"mode": "custom_spj"},
		"cases": [{"case_id": "001", "input_file": "cases/001.in", "output_file": "cases/001.out"}]
	}`))

	ev := env.enqueueSubmission(t, "spj-utf8", contract.SubmissionPayload{
		Language:      contract.LangCPP17,
		SourceCode:    "#include <iostream>\nint main(){ std::cout << \"1\\n\"; return 0; }\n",
		TimeLimitMS:   2000,
		MemoryLimitKB: 65536,
		TestBundle:    contract.TestBundleRef{BundleID: bundleID, Version: "v1"},
	}, 45*time.Second)

	fin := ev[len(ev)-1]
	if fin.Verdict != contract.VerdictWA || len(fin.Cases) != 1 {
		t.Fatalf("expected WA with 1 case, got %+v", fin)
	}
	msg := fin.Cases[0].CheckerMessage
	if len(msg) > contract.MaxCheckerMessageBytes || len(msg) < contract.MaxCheckerMessageBytes-16 {
		t.Fatalf("checker_message len = %d, want near %d", len(msg), contract.MaxCheckerMessageBytes)
	}
	if !utf8.ValidString(msg) {
		t.Fatalf("checker_message is not valid UTF-8")
	}

	env.assertZeroPendingAllLanes(t)
}

func TestSubmission_SPJ_CachedFileIDReuse_AndEvictionRecovery(t *testing.T) {
	env := setupEnv(t)
	baseline := env.listCachedFileIDs(t)
	t.Cleanup(func() { env.cleanupNewCachedFiles(t, baseline) })

	tcRoot := testcasesHostMountDir(t)
	bundleID := env.runPrefix + "-spj-cache"
	bDir := filepath.Join(tcRoot, bundleID, "v1")

	spjSrc := `#include <testlib.h>
int main(int argc, char* argv[]) {
  registerTestlibCmd(argc, argv);
  int x = inf.readInt();
  int y = ans.readInt();
  int z = ouf.readInt();
  if (z == x && y == x) quitf(_ok, "matched %d", x);
  quitf(_wa, "mismatch");
}
`
	writeFixtureFile(t, filepath.Join(bDir, "cases", "001.in"), []byte("42\n"))
	writeFixtureFile(t, filepath.Join(bDir, "cases", "001.out"), []byte("42\n"))
	writeFixtureFile(t, filepath.Join(bDir, "spj", "checker.cpp"), []byte(spjSrc))
	writeFixtureFile(t, filepath.Join(bDir, "manifest.json"), []byte(`{
		"schema_version": "1.0",
		"checker": {"mode": "custom_spj"},
		"cases": [{"case_id": "001", "input_file": "cases/001.in", "output_file": "cases/001.out"}]
	}`))

	// 1. First submission compiles & caches SPJ fileId, deleting user binary fileId.
	ev1 := env.enqueueSubmission(t, "spj-cache-1", contract.SubmissionPayload{
		Language:      contract.LangCPP17,
		SourceCode:    "#include <iostream>\nint main(){ int x; std::cin >> x; std::cout << x << '\\n'; return 0; }\n",
		TimeLimitMS:   2000,
		MemoryLimitKB: 65536,
		TestBundle:    contract.TestBundleRef{BundleID: bundleID, Version: "v1"},
	}, 45*time.Second)
	if fin := ev1[len(ev1)-1]; fin.Verdict != contract.VerdictAC {
		t.Fatalf("submission 1 expected AC, got %+v", fin)
	}

	after1 := env.listCachedFileIDs(t)
	added1 := diffNewFileIDs(baseline, after1)
	if len(added1) != 1 {
		t.Fatalf("expected exactly 1 cached SPJ fileId after submission 1 (user binary deleted), got %v", added1)
	}
	spjFileID1 := added1[0]

	// 2. Second submission reuses the exact same cached SPJ fileId without recompiling.
	ev2 := env.enqueueSubmission(t, "spj-cache-2", contract.SubmissionPayload{
		Language:      contract.LangCPP17,
		SourceCode:    "#include <cstdio>\nint main(){ int x; if (std::scanf(\"%d\", &x) == 1) std::printf(\"%d\\n\", x); return 0; }\n",
		TimeLimitMS:   2000,
		MemoryLimitKB: 65536,
		TestBundle:    contract.TestBundleRef{BundleID: bundleID, Version: "v1"},
	}, 45*time.Second)
	if fin := ev2[len(ev2)-1]; fin.Verdict != contract.VerdictAC {
		t.Fatalf("submission 2 expected AC, got %+v", fin)
	}

	after2 := env.listCachedFileIDs(t)
	added2 := diffNewFileIDs(baseline, after2)
	if len(added2) != 1 || added2[0] != spjFileID1 {
		t.Fatalf("expected cached SPJ fileId %q to be reused cleanly, got %v", spjFileID1, added2)
	}

	// 3. Evict SPJ fileId directly via judge-sandbox FileDelete gRPC RPC.
	delCtx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	if err := env.sandbox.FileDelete(delCtx, spjFileID1); err != nil {
		cancel()
		t.Fatalf("FileDelete(%q) failed: %v", spjFileID1, err)
	}
	cancel()

	afterDel := env.listCachedFileIDs(t)
	if _, stillPresent := afterDel[spjFileID1]; stillPresent {
		t.Fatalf("expected evicted SPJ fileId %q to be absent after FileDelete", spjFileID1)
	}

	// 4. Third submission must detect missing fileId, transparently recompile once, and return AC.
	ev3 := env.enqueueSubmission(t, "spj-cache-3", contract.SubmissionPayload{
		Language:      contract.LangCPP17,
		SourceCode:    "#include <iostream>\nint main(){ int x; std::cin >> x; std::cout << x << '\\n'; return 0; }\n",
		TimeLimitMS:   2000,
		MemoryLimitKB: 65536,
		TestBundle:    contract.TestBundleRef{BundleID: bundleID, Version: "v1"},
	}, 45*time.Second)
	if fin := ev3[len(ev3)-1]; fin.Verdict != contract.VerdictAC {
		t.Fatalf("submission 3 after SPJ eviction expected AC, got %+v", fin)
	}

	after3 := env.listCachedFileIDs(t)
	added3 := diffNewFileIDs(baseline, after3)
	if len(added3) != 1 || added3[0] == spjFileID1 {
		t.Fatalf("expected 1 freshly recompiled SPJ fileId != %q after eviction recovery, got %v", spjFileID1, added3)
	}

	env.assertZeroPendingAllLanes(t)
}
