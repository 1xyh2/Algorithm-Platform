package spj_test

import (
	"context"
	"errors"
	"fmt"
	"math"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
	"unicode/utf8"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/checker"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/checker/spj"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/sandbox"
)

func almostEq(a, b float64) bool {
	return math.Abs(a-b) <= 1e-9
}

type mockSandbox struct {
	mu       sync.Mutex
	execFn   func(ctx context.Context, req sandbox.RunRequest) (sandbox.RunResult, error)
	onDelete func(fileID string)
	calls    []sandbox.RunRequest
	deleted  []string
}

func (m *mockSandbox) Exec(ctx context.Context, req sandbox.RunRequest) (sandbox.RunResult, error) {
	m.mu.Lock()
	m.calls = append(m.calls, req)
	fn := m.execFn
	m.mu.Unlock()
	return fn(ctx, req)
}

func (m *mockSandbox) FileDelete(_ context.Context, fileID string) error {
	m.mu.Lock()
	m.deleted = append(m.deleted, fileID)
	cb := m.onDelete
	m.mu.Unlock()
	if cb != nil {
		cb(fileID)
	}
	return nil
}

func (m *mockSandbox) Ping(_ context.Context) error { return nil }

func isCompileReq(req sandbox.RunRequest) bool {
	return len(req.Args) > 0 && req.Args[0] == "/usr/bin/g++"
}

func TestMapResult_TestlibExitCodesAndStatuses(t *testing.T) {
	tests := []struct {
		name      string
		res       sandbox.RunResult
		wantV     contract.Verdict
		wantRatio float64
		wantSub   string
	}{
		{
			name:      "exit 0 Accepted -> AC 1.0",
			res:       sandbox.RunResult{Status: sandbox.StatusAccepted, ExitStatus: 0, Files: map[string][]byte{"stderr": []byte("ok 2 numbers\n")}},
			wantV:     contract.VerdictAC,
			wantRatio: 1.0,
			wantSub:   "ok 2 numbers",
		},
		{
			name:      "exit 1 -> WA 0.0",
			res:       sandbox.RunResult{Status: sandbox.StatusNonZeroExit, ExitStatus: 1, Files: map[string][]byte{"stderr": []byte("wrong answer expected 4, found 5\n")}},
			wantV:     contract.VerdictWA,
			wantRatio: 0.0,
			wantSub:   "wrong answer expected 4, found 5",
		},
		{
			name:      "exit 2 -> PE 0.0",
			res:       sandbox.RunResult{Status: sandbox.StatusNonZeroExit, ExitStatus: 2, Files: map[string][]byte{"stderr": []byte("wrong output format Unexpected EOF\n")}},
			wantV:     contract.VerdictPE,
			wantRatio: 0.0,
			wantSub:   "wrong output format Unexpected EOF",
		},
		{
			name:      "exit 3 -> SE 0.0 with stderr",
			res:       sandbox.RunResult{Status: sandbox.StatusNonZeroExit, ExitStatus: 3, Files: map[string][]byte{"stderr": []byte("FAIL invalid answer file\n")}},
			wantV:     contract.VerdictSE,
			wantRatio: 0.0,
			wantSub:   "FAIL invalid answer file",
		},
		{
			name:      "exit 3 -> SE 0.0 empty stderr fallback",
			res:       sandbox.RunResult{Status: sandbox.StatusNonZeroExit, ExitStatus: 3},
			wantV:     contract.VerdictSE,
			wantRatio: 0.0,
			wantSub:   "exit code 3",
		},
		{
			name:      "exit 7 points 0.0 -> WA 0.0",
			res:       sandbox.RunResult{Status: sandbox.StatusNonZeroExit, ExitStatus: 7, Files: map[string][]byte{"stderr": []byte("points 0.0 nothing matched\n")}},
			wantV:     contract.VerdictWA,
			wantRatio: 0.0,
			wantSub:   "points 0.0 nothing matched",
		},
		{
			name:      "exit 7 points -0.0 -> WA 0.0",
			res:       sandbox.RunResult{Status: sandbox.StatusNonZeroExit, ExitStatus: 7, Files: map[string][]byte{"stderr": []byte("points -0.0\n")}},
			wantV:     contract.VerdictWA,
			wantRatio: 0.0,
		},
		{
			name:      "exit 7 points 0.5 -> WA 0.5",
			res:       sandbox.RunResult{Status: sandbox.StatusNonZeroExit, ExitStatus: 7, Files: map[string][]byte{"stderr": []byte("points 0.5 half credit\n")}},
			wantV:     contract.VerdictWA,
			wantRatio: 0.5,
			wantSub:   "points 0.5 half credit",
		},
		{
			name:      "exit 7 points 0.6 -> WA 0.6",
			res:       sandbox.RunResult{Status: sandbox.StatusNonZeroExit, ExitStatus: 7, Files: map[string][]byte{"stderr": []byte("points 0.6 partial\r\n")}},
			wantV:     contract.VerdictWA,
			wantRatio: 0.6,
			wantSub:   "points 0.6 partial",
		},
		{
			name:      "exit 7 points scientific notation 5e-1 -> WA 0.5",
			res:       sandbox.RunResult{Status: sandbox.StatusNonZeroExit, ExitStatus: 7, Files: map[string][]byte{"stderr": []byte("POINTS 5e-1 sci\n")}},
			wantV:     contract.VerdictWA,
			wantRatio: 0.5,
		},
		{
			name:      "exit 7 points underflow 1e-400 -> WA 0.0",
			res:       sandbox.RunResult{Status: sandbox.StatusNonZeroExit, ExitStatus: 7, Files: map[string][]byte{"stderr": []byte("points 1e-400 tiny\n")}},
			wantV:     contract.VerdictWA,
			wantRatio: 0.0,
		},
		{
			name:      "exit 7 points 1.0 -> AC 1.0",
			res:       sandbox.RunResult{Status: sandbox.StatusNonZeroExit, ExitStatus: 7, Files: map[string][]byte{"stderr": []byte("points 1.0 full credit\n")}},
			wantV:     contract.VerdictAC,
			wantRatio: 1.0,
			wantSub:   "points 1.0 full credit",
		},
		{
			name:      "exit 7 points integer 1 -> AC 1.0",
			res:       sandbox.RunResult{Status: sandbox.StatusNonZeroExit, ExitStatus: 7, Files: map[string][]byte{"stderr": []byte("points 1\n")}},
			wantV:     contract.VerdictAC,
			wantRatio: 1.0,
		},
		{
			name:      "exit 7 points > 1.0 clamped to 1.0 -> AC 1.0",
			res:       sandbox.RunResult{Status: sandbox.StatusNonZeroExit, ExitStatus: 7, Files: map[string][]byte{"stderr": []byte("points 1.75 bonus\n")}},
			wantV:     contract.VerdictAC,
			wantRatio: 1.0,
		},
		{
			name:      "exit 7 points < 0.0 clamped to 0.0 -> WA 0.0",
			res:       sandbox.RunResult{Status: sandbox.StatusNonZeroExit, ExitStatus: 7, Files: map[string][]byte{"stderr": []byte("points -0.4 penalty\n")}},
			wantV:     contract.VerdictWA,
			wantRatio: 0.0,
		},
		{
			name:      "exit 7 points on last line after warning -> WA 0.75",
			res:       sandbox.RunResult{Status: sandbox.StatusNonZeroExit, ExitStatus: 7, Files: map[string][]byte{"stderr": []byte("note: extra\npoints 0.75 ok\n")}},
			wantV:     contract.VerdictWA,
			wantRatio: 0.75,
		},
		{
			name:      "exit 7 points on middle line with leading and trailing lines -> WA 0.5",
			res:       sandbox.RunResult{Status: sandbox.StatusNonZeroExit, ExitStatus: 7, Files: map[string][]byte{"stderr": []byte("checking result\npoints 0.5 partial credit\nsecond line\n")}},
			wantV:     contract.VerdictWA,
			wantRatio: 0.5,
			wantSub:   "points 0.5 partial credit",
		},
		{
			name:      "exit 7 points NaN -> SE",
			res:       sandbox.RunResult{Status: sandbox.StatusNonZeroExit, ExitStatus: 7, Files: map[string][]byte{"stderr": []byte("points NaN\n")}},
			wantV:     contract.VerdictSE,
			wantRatio: 0.0,
		},
		{
			name:      "exit 7 points Inf -> SE",
			res:       sandbox.RunResult{Status: sandbox.StatusNonZeroExit, ExitStatus: 7, Files: map[string][]byte{"stderr": []byte("points Inf\n")}},
			wantV:     contract.VerdictSE,
			wantRatio: 0.0,
		},
		{
			name:      "exit 7 points -Inf -> SE",
			res:       sandbox.RunResult{Status: sandbox.StatusNonZeroExit, ExitStatus: 7, Files: map[string][]byte{"stderr": []byte("points -Inf\n")}},
			wantV:     contract.VerdictSE,
			wantRatio: 0.0,
		},
		{
			name:      "exit 7 points overflow 1e309 -> SE",
			res:       sandbox.RunResult{Status: sandbox.StatusNonZeroExit, ExitStatus: 7, Files: map[string][]byte{"stderr": []byte("points 1e309\n")}},
			wantV:     contract.VerdictSE,
			wantRatio: 0.0,
		},
		{
			name:      "exit 7 points hex float -> SE",
			res:       sandbox.RunResult{Status: sandbox.StatusNonZeroExit, ExitStatus: 7, Files: map[string][]byte{"stderr": []byte("points 0x1p-1\n")}},
			wantV:     contract.VerdictSE,
			wantRatio: 0.0,
		},
		{
			name:      "exit 7 points underscore literal -> SE",
			res:       sandbox.RunResult{Status: sandbox.StatusNonZeroExit, ExitStatus: 7, Files: map[string][]byte{"stderr": []byte("points 0_5\n")}},
			wantV:     contract.VerdictSE,
			wantRatio: 0.0,
		},
		{
			name:      "exit 7 points missing value -> SE",
			res:       sandbox.RunResult{Status: sandbox.StatusNonZeroExit, ExitStatus: 7, Files: map[string][]byte{"stderr": []byte("points\n")}},
			wantV:     contract.VerdictSE,
			wantRatio: 0.0,
		},
		{
			name:      "exit 7 points newline before number -> SE",
			res:       sandbox.RunResult{Status: sandbox.StatusNonZeroExit, ExitStatus: 7, Files: map[string][]byte{"stderr": []byte("points\n0.5\n")}},
			wantV:     contract.VerdictSE,
			wantRatio: 0.0,
		},
		{
			name:      "exit 7 garbage stderr -> SE",
			res:       sandbox.RunResult{Status: sandbox.StatusNonZeroExit, ExitStatus: 7, Files: map[string][]byte{"stderr": []byte("unexpected text without directive\n")}},
			wantV:     contract.VerdictSE,
			wantRatio: 0.0,
		},
		{
			name:      "exit 7 points not at start of line -> SE",
			res:       sandbox.RunResult{Status: sandbox.StatusNonZeroExit, ExitStatus: 7, Files: map[string][]byte{"stderr": []byte("found points 0.5 in output\n")}},
			wantV:     contract.VerdictSE,
			wantRatio: 0.0,
		},
		{
			name:      "exit 7 empty stderr -> SE",
			res:       sandbox.RunResult{Status: sandbox.StatusNonZeroExit, ExitStatus: 7},
			wantV:     contract.VerdictSE,
			wantRatio: 0.0,
		},
		{
			name:      "unexpected exit 4 -> SE",
			res:       sandbox.RunResult{Status: sandbox.StatusNonZeroExit, ExitStatus: 4, Files: map[string][]byte{"stderr": []byte("dirt")}},
			wantV:     contract.VerdictSE,
			wantRatio: 0.0,
			wantSub:   "unexpected code 4",
		},
		{
			name:      "unexpected exit 42 -> SE",
			res:       sandbox.RunResult{Status: sandbox.StatusNonZeroExit, ExitStatus: 42},
			wantV:     contract.VerdictSE,
			wantRatio: 0.0,
			wantSub:   "unexpected code 42",
		},
		{
			name:      "signalled SIGSEGV -> SE",
			res:       sandbox.RunResult{Status: sandbox.StatusSignalled, ExitStatus: 11},
			wantV:     contract.VerdictSE,
			wantRatio: 0.0,
			wantSub:   "signal 11",
		},
		{
			name:      "timeout TLE -> SE",
			res:       sandbox.RunResult{Status: sandbox.StatusTimeLimitExceeded},
			wantV:     contract.VerdictSE,
			wantRatio: 0.0,
			wantSub:   "timed out",
		},
		{
			name:      "OOM MLE -> SE",
			res:       sandbox.RunResult{Status: sandbox.StatusMemoryLimitExceeded},
			wantV:     contract.VerdictSE,
			wantRatio: 0.0,
			wantSub:   "memory limit",
		},
		{
			name:      "OLE -> SE",
			res:       sandbox.RunResult{Status: sandbox.StatusOutputLimitExceeded},
			wantV:     contract.VerdictSE,
			wantRatio: 0.0,
			wantSub:   "output limit",
		},
		{
			name:      "DangerousSyscall -> SE",
			res:       sandbox.RunResult{Status: sandbox.StatusDangerousSyscall},
			wantV:     contract.VerdictSE,
			wantRatio: 0.0,
			wantSub:   "dangerous syscall",
		},
		{
			name:      "InternalError -> SE",
			res:       sandbox.RunResult{Status: sandbox.StatusInternalError, Error: "cgroup failed"},
			wantV:     contract.VerdictSE,
			wantRatio: 0.0,
			wantSub:   "cgroup failed",
		},
	}

	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			got := spj.MapResult(tc.res)
			if got.Verdict != tc.wantV || !almostEq(got.ScoreRatio, tc.wantRatio) {
				t.Fatalf("MapResult = (%s, %v, msg=%q), want (%s, %v)", got.Verdict, got.ScoreRatio, got.Message, tc.wantV, tc.wantRatio)
			}
			if tc.wantSub != "" && !strings.Contains(got.Message, tc.wantSub) {
				t.Fatalf("message %q does not contain %q", got.Message, tc.wantSub)
			}
			if !utf8.ValidString(got.Message) {
				t.Fatalf("message is not valid UTF-8")
			}
			if len(got.Message) > contract.MaxCheckerMessageBytes {
				t.Fatalf("message len %d exceeds %d", len(got.Message), contract.MaxCheckerMessageBytes)
			}
		})
	}
}

func TestMapResult_UTF8TruncationAndInvalidBytes(t *testing.T) {
	t.Run("multi-byte UTF-8 truncated cleanly on rune boundary <= 4KiB", func(t *testing.T) {
		unit := "评测信息🔥" // 16 bytes (4*3 + 4)
		raw := "points 0.6 " + strings.Repeat(unit, 400) + "\n"
		got := spj.MapResult(sandbox.RunResult{
			Status:     sandbox.StatusNonZeroExit,
			ExitStatus: 7,
			Files:      map[string][]byte{"stderr": []byte(raw)},
		})
		if got.Verdict != contract.VerdictWA || !almostEq(got.ScoreRatio, 0.6) {
			t.Fatalf("got (%s, %v), want (WA, 0.6)", got.Verdict, got.ScoreRatio)
		}
		if len(got.Message) > contract.MaxCheckerMessageBytes || len(got.Message) < contract.MaxCheckerMessageBytes-16 {
			t.Fatalf("truncated len = %d, want near %d", len(got.Message), contract.MaxCheckerMessageBytes)
		}
		if !utf8.ValidString(got.Message) {
			t.Fatalf("truncated checker message is not valid UTF-8")
		}
	})

	t.Run("invalid UTF-8 bytes sanitized and bounded <= 4KiB", func(t *testing.T) {
		raw := append([]byte("wrong answer "), make([]byte, 5000)...)
		for i := 13; i < len(raw); i++ {
			raw[i] = 0xff
		}
		got := spj.MapResult(sandbox.RunResult{
			Status:     sandbox.StatusNonZeroExit,
			ExitStatus: 1,
			Files:      map[string][]byte{"stderr": raw},
		})
		if got.Verdict != contract.VerdictWA {
			t.Fatalf("verdict = %s, want WA", got.Verdict)
		}
		if len(got.Message) > contract.MaxCheckerMessageBytes || len(got.Message) == 0 {
			t.Fatalf("sanitized len = %d, want in (0, %d]", len(got.Message), contract.MaxCheckerMessageBytes)
		}
		if !utf8.ValidString(got.Message) {
			t.Fatalf("sanitized checker message is not valid UTF-8")
		}
	})
}

func TestChecker_CompileLimitsRunArgsAndCachingHooks(t *testing.T) {
	var hits, misses atomic.Int32
	var compileCount atomic.Int32

	sb := &mockSandbox{
		execFn: func(_ context.Context, req sandbox.RunRequest) (sandbox.RunResult, error) {
			if isCompileReq(req) {
				n := compileCount.Add(1)
				return sandbox.RunResult{
					Status:  sandbox.StatusAccepted,
					FileIDs: map[string]string{"checker": fmt.Sprintf("spj-fid-%d", n)},
				}, nil
			}
			return sandbox.RunResult{
				Status: sandbox.StatusAccepted,
				Files:  map[string][]byte{"stderr": []byte("ok matched\n")},
			}, nil
		},
	}

	chk := spj.New(sb, spj.Config{
		Hooks: spj.Hooks{
			OnCacheHit:  func() { hits.Add(1) },
			OnCacheMiss: func() { misses.Add(1) },
		},
	})

	req := checker.CheckRequest{
		BundleID:      "prob-1",
		BundleVersion: "v1",
		Spec:          contract.CheckerSpec{Mode: contract.CheckerModeCustomSPJ},
		InputPath:     "/data/testcases/prob-1/v1/cases/001.in",
		ExpectedPath:  "/data/testcases/prob-1/v1/cases/001.out",
		ActualOutput:  []byte("42\n"),
		SPJSourcePath: "/data/testcases/prob-1/v1/spj/checker.cpp",
	}

	// First check: cache miss -> compile + run.
	res1, err := chk.Check(context.Background(), req)
	if err != nil || res1.Verdict != contract.VerdictAC || res1.ScoreRatio != 1.0 || res1.Message != "ok matched" {
		t.Fatalf("first Check unexpected: res=%+v err=%v", res1, err)
	}
	if compileCount.Load() != 1 || misses.Load() != 1 || hits.Load() != 0 {
		t.Fatalf("after 1st check: compiles=%d misses=%d hits=%d", compileCount.Load(), misses.Load(), hits.Load())
	}

	// Second check for same bundle:version -> cache hit, no recompile.
	res2, err := chk.Check(context.Background(), req)
	if err != nil || res2.Verdict != contract.VerdictAC {
		t.Fatalf("second Check unexpected: res=%+v err=%v", res2, err)
	}
	if compileCount.Load() != 1 || misses.Load() != 1 || hits.Load() != 1 {
		t.Fatalf("after 2nd check: compiles=%d misses=%d hits=%d", compileCount.Load(), misses.Load(), hits.Load())
	}

	// Different bundle version -> separate cache entry & compile.
	reqV2 := req
	reqV2.BundleVersion = "v2"
	reqV2.SPJSourcePath = "/data/testcases/prob-1/v2/spj/checker.cpp"
	res3, err := chk.Check(context.Background(), reqV2)
	if err != nil || res3.Verdict != contract.VerdictAC {
		t.Fatalf("v2 Check unexpected: res=%+v err=%v", res3, err)
	}
	if compileCount.Load() != 2 || misses.Load() != 2 || hits.Load() != 1 {
		t.Fatalf("after v2 check: compiles=%d misses=%d hits=%d", compileCount.Load(), misses.Load(), hits.Load())
	}

	// Verify exact compile and run parameters on calls[0] and calls[1].
	sb.mu.Lock()
	compileCall := sb.calls[0]
	runCall := sb.calls[1]
	sb.mu.Unlock()

	wantCompileArgs := []string{"/usr/bin/g++", "-O2", "-std=c++17", "-I/usr/local/include", "checker.cpp", "-o", "checker"}
	if strings.Join(compileCall.Args, " ") != strings.Join(wantCompileArgs, " ") {
		t.Fatalf("compile args = %v, want %v", compileCall.Args, wantCompileArgs)
	}
	if compileCall.CPULimit != 10*time.Second || compileCall.WallLimit != 20*time.Second ||
		compileCall.MemoryLimitBytes != 1024<<20 || compileCall.CopyOutMaxBytes != 64<<20 || compileCall.ProcLimit != 32 {
		t.Fatalf("compile limits mismatch: %+v", compileCall)
	}
	if compileCall.CopyIn["checker.cpp"].LocalPath != req.SPJSourcePath {
		t.Fatalf("compile checker.cpp copyIn = %+v", compileCall.CopyIn["checker.cpp"])
	}
	if len(compileCall.CopyOutCached) != 1 || compileCall.CopyOutCached[0].Name != "checker" {
		t.Fatalf("compile copyOutCached = %+v", compileCall.CopyOutCached)
	}

	wantRunArgs := []string{"./checker", "input.txt", "output.txt", "answer.txt"}
	if strings.Join(runCall.Args, " ") != strings.Join(wantRunArgs, " ") {
		t.Fatalf("run args = %v, want %v", runCall.Args, wantRunArgs)
	}
	if runCall.CPULimit != 10*time.Second || runCall.WallLimit != 20*time.Second ||
		runCall.MemoryLimitBytes != 512<<20 || runCall.ExtraMemoryBytes != 1<<20 || runCall.ProcLimit != 16 {
		t.Fatalf("run limits mismatch: %+v", runCall)
	}
	if runCall.CopyIn["checker"].CachedFileID != "spj-fid-1" ||
		runCall.CopyIn["input.txt"].LocalPath != req.InputPath ||
		string(runCall.CopyIn["output.txt"].Content) != "42\n" ||
		runCall.CopyIn["answer.txt"].LocalPath != req.ExpectedPath {
		t.Fatalf("run copyIn mismatch: %+v", runCall.CopyIn)
	}

	// Close deletes cached SPJ fileIds.
	chk.Close(context.Background())
	sb.mu.Lock()
	deletedCount := len(sb.deleted)
	sb.mu.Unlock()
	if deletedCount != 2 {
		t.Fatalf("Close deleted %d fileIds, want 2", deletedCount)
	}
}

func TestChecker_CompileFailureReturnsSEWithoutCaching(t *testing.T) {
	var compiles atomic.Int32
	sb := &mockSandbox{
		execFn: func(_ context.Context, req sandbox.RunRequest) (sandbox.RunResult, error) {
			if isCompileReq(req) {
				compiles.Add(1)
				return sandbox.RunResult{
					Status:     sandbox.StatusNonZeroExit,
					ExitStatus: 1,
					Files:      map[string][]byte{"stderr": []byte("checker.cpp:3:1: error: expected ';'")},
				}, nil
			}
			t.Fatalf("should not execute checker after compile failure")
			return sandbox.RunResult{}, nil
		},
	}

	chk := spj.New(sb, spj.Config{})
	req := checker.CheckRequest{
		BundleID:      "broken-spj",
		BundleVersion: "v1",
		InputPath:     "/data/testcases/broken-spj/v1/cases/001.in",
		ExpectedPath:  "/data/testcases/broken-spj/v1/cases/001.out",
		SPJSourcePath: "/data/testcases/broken-spj/v1/spj/checker.cpp",
	}

	res, err := chk.Check(context.Background(), req)
	if err == nil || res.Verdict != contract.VerdictSE || !strings.Contains(err.Error(), "expected ';'") {
		t.Fatalf("expected SE compile error, got res=%+v err=%v", res, err)
	}
	// Retry must attempt compile again (failures are not cached).
	res, err = chk.Check(context.Background(), req)
	if err == nil || res.Verdict != contract.VerdictSE || compiles.Load() != 2 {
		t.Fatalf("expected 2nd compile attempt, got compiles=%d err=%v", compiles.Load(), err)
	}
}

func TestChecker_ConcurrentSingleflightCompile(t *testing.T) {
	var compileCount atomic.Int32
	compileStarted := make(chan struct{}, 1)
	releaseCompile := make(chan struct{})

	sb := &mockSandbox{
		execFn: func(ctx context.Context, req sandbox.RunRequest) (sandbox.RunResult, error) {
			if isCompileReq(req) {
				n := compileCount.Add(1)
				select {
				case compileStarted <- struct{}{}:
				default:
				}
				select {
				case <-releaseCompile:
				case <-ctx.Done():
					return sandbox.RunResult{}, ctx.Err()
				}
				return sandbox.RunResult{
					Status:  sandbox.StatusAccepted,
					FileIDs: map[string]string{"checker": fmt.Sprintf("shared-fid-%d", n)},
				}, nil
			}
			if req.CopyIn["checker"].CachedFileID != "shared-fid-1" {
				return sandbox.RunResult{}, fmt.Errorf("unexpected fileId %q", req.CopyIn["checker"].CachedFileID)
			}
			return sandbox.RunResult{Status: sandbox.StatusAccepted}, nil
		},
	}

	chk := spj.New(sb, spj.Config{})
	req := checker.CheckRequest{
		BundleID:      "concurrent-b",
		BundleVersion: "v1",
		InputPath:     "/data/testcases/concurrent-b/v1/cases/001.in",
		ExpectedPath:  "/data/testcases/concurrent-b/v1/cases/001.out",
		SPJSourcePath: "/data/testcases/concurrent-b/v1/spj/checker.cpp",
	}

	const workers = 16
	errs := make(chan error, workers)
	var wg sync.WaitGroup
	wg.Add(workers)
	for i := 0; i < workers; i++ {
		go func() {
			defer wg.Done()
			res, err := chk.Check(context.Background(), req)
			if err != nil {
				errs <- err
				return
			}
			if res.Verdict != contract.VerdictAC {
				errs <- fmt.Errorf("got verdict %s, want AC", res.Verdict)
			}
		}()
	}

	<-compileStarted
	time.Sleep(25 * time.Millisecond)
	close(releaseCompile)
	wg.Wait()
	close(errs)

	for err := range errs {
		t.Fatalf("concurrent worker failed: %v", err)
	}
	if got := compileCount.Load(); got != 1 {
		t.Fatalf("compile count = %d, want exactly 1", got)
	}
}

func TestChecker_SingleflightWaiterCancelDoesNotAbortPeer(t *testing.T) {
	var compileCount atomic.Int32
	compileStarted := make(chan struct{}, 1)
	releaseCompile := make(chan struct{})

	sb := &mockSandbox{
		execFn: func(ctx context.Context, req sandbox.RunRequest) (sandbox.RunResult, error) {
			if isCompileReq(req) {
				compileCount.Add(1)
				select {
				case compileStarted <- struct{}{}:
				default:
				}
				select {
				case <-releaseCompile:
				case <-ctx.Done():
					return sandbox.RunResult{}, ctx.Err()
				}
				return sandbox.RunResult{
					Status:  sandbox.StatusAccepted,
					FileIDs: map[string]string{"checker": "fid-peer"},
				}, nil
			}
			return sandbox.RunResult{Status: sandbox.StatusAccepted}, nil
		},
	}

	chk := spj.New(sb, spj.Config{})
	req := checker.CheckRequest{
		BundleID:      "cancel-peer",
		BundleVersion: "v1",
		InputPath:     "/data/testcases/cancel-peer/v1/cases/001.in",
		ExpectedPath:  "/data/testcases/cancel-peer/v1/cases/001.out",
		SPJSourcePath: "/data/testcases/cancel-peer/v1/spj/checker.cpp",
	}

	ctx1, cancel1 := context.WithCancel(context.Background())
	err1Ch := make(chan error, 1)
	err2Ch := make(chan error, 1)

	go func() {
		_, err := chk.Check(ctx1, req)
		err1Ch <- err
	}()
	<-compileStarted

	go func() {
		res, err := chk.Check(context.Background(), req)
		if err != nil {
			err2Ch <- err
			return
		}
		if res.Verdict != contract.VerdictAC {
			err2Ch <- fmt.Errorf("verdict=%s", res.Verdict)
			return
		}
		err2Ch <- nil
	}()
	time.Sleep(20 * time.Millisecond)

	// Cancel waiter 1; waiter 2 must still finish with AC using the same compile.
	cancel1()
	if err := <-err1Ch; !errors.Is(err, context.Canceled) {
		t.Fatalf("waiter 1 err = %v, want context.Canceled", err)
	}
	close(releaseCompile)
	if err := <-err2Ch; err != nil {
		t.Fatalf("waiter 2 failed after waiter 1 cancel: %v", err)
	}
	if compileCount.Load() != 1 {
		t.Fatalf("compile count = %d, want 1", compileCount.Load())
	}
}

func TestChecker_EvictionRecoveryAndSingleRetryBound(t *testing.T) {
	t.Run("evicted fileId recompiles once and succeeds", func(t *testing.T) {
		var compiles atomic.Int32
		var activeFID atomic.Value
		activeFID.Store("")

		sb := &mockSandbox{
			execFn: func(_ context.Context, req sandbox.RunRequest) (sandbox.RunResult, error) {
				if isCompileReq(req) {
					n := compiles.Add(1)
					fid := fmt.Sprintf("fid-%d", n)
					activeFID.Store(fid)
					return sandbox.RunResult{
						Status:  sandbox.StatusAccepted,
						FileIDs: map[string]string{"checker": fid},
					}, nil
				}
				if req.CopyIn["checker"].CachedFileID != activeFID.Load().(string) {
					return sandbox.RunResult{}, fmt.Errorf("%w: evicted", sandbox.ErrCachedFileNotFound)
				}
				return sandbox.RunResult{
					Status: sandbox.StatusAccepted,
					Files:  map[string][]byte{"stderr": []byte("ok recovered\n")},
				}, nil
			},
		}

		chk := spj.New(sb, spj.Config{})
		req := checker.CheckRequest{
			BundleID:      "evict-b",
			BundleVersion: "v1",
			InputPath:     "/data/testcases/evict-b/v1/cases/001.in",
			ExpectedPath:  "/data/testcases/evict-b/v1/cases/001.out",
			SPJSourcePath: "/data/testcases/evict-b/v1/spj/checker.cpp",
		}

		// Warm cache with fid-1.
		res, err := chk.Check(context.Background(), req)
		if err != nil || res.Verdict != contract.VerdictAC || compiles.Load() != 1 {
			t.Fatalf("warm check failed: res=%+v err=%v compiles=%d", res, err, compiles.Load())
		}

		// Simulate judge-sandbox evicting fid-1.
		activeFID.Store("EVICTED")

		// Next check must transparently recompile to fid-2 and succeed.
		res, err = chk.Check(context.Background(), req)
		if err != nil || res.Verdict != contract.VerdictAC || res.Message != "ok recovered" {
			t.Fatalf("eviction recovery failed: res=%+v err=%v", res, err)
		}
		if compiles.Load() != 2 {
			t.Fatalf("compiles = %d, want 2", compiles.Load())
		}

		// Subsequent check uses cached fid-2 without recompiling.
		res, err = chk.Check(context.Background(), req)
		if err != nil || res.Verdict != contract.VerdictAC || compiles.Load() != 2 {
			t.Fatalf("post-recovery check failed: res=%+v err=%v compiles=%d", res, err, compiles.Load())
		}
	})

	t.Run("second eviction in same check does not infinite-loop", func(t *testing.T) {
		var compiles, runs atomic.Int32
		sb := &mockSandbox{
			execFn: func(_ context.Context, req sandbox.RunRequest) (sandbox.RunResult, error) {
				if isCompileReq(req) {
					n := compiles.Add(1)
					return sandbox.RunResult{
						Status:  sandbox.StatusAccepted,
						FileIDs: map[string]string{"checker": fmt.Sprintf("ephemeral-%d", n)},
					}, nil
				}
				runs.Add(1)
				return sandbox.RunResult{}, fmt.Errorf("%w: always evicted", sandbox.ErrCachedFileNotFound)
			},
		}

		chk := spj.New(sb, spj.Config{})
		req := checker.CheckRequest{
			BundleID:      "evict-loop",
			BundleVersion: "v1",
			InputPath:     "/data/testcases/evict-loop/v1/cases/001.in",
			ExpectedPath:  "/data/testcases/evict-loop/v1/cases/001.out",
			SPJSourcePath: "/data/testcases/evict-loop/v1/spj/checker.cpp",
		}

		res, err := chk.Check(context.Background(), req)
		if !errors.Is(err, sandbox.ErrCachedFileNotFound) || res.Verdict != contract.VerdictSE {
			t.Fatalf("expected SE + ErrCachedFileNotFound, got res=%+v err=%v", res, err)
		}
		// Initial compile + 1 recompile; initial run + 1 retry.
		if compiles.Load() != 2 || runs.Load() != 2 {
			t.Fatalf("compiles=%d runs=%d, want (2, 2)", compiles.Load(), runs.Load())
		}
	})

	t.Run("stale eviction does not invalidate newer cached fileId", func(t *testing.T) {
		var compiles atomic.Int32
		var evicted atomic.Bool
		g2AtExec := make(chan struct{})
		releaseG2 := make(chan struct{})
		g1Recompiled := make(chan struct{})

		sb := &mockSandbox{
			execFn: func(_ context.Context, req sandbox.RunRequest) (sandbox.RunResult, error) {
				if isCompileReq(req) {
					n := compiles.Add(1)
					if n == 2 {
						defer close(g1Recompiled)
					}
					return sandbox.RunResult{
						Status:  sandbox.StatusAccepted,
						FileIDs: map[string]string{"checker": fmt.Sprintf("fid-%d", n)},
					}, nil
				}
				if !evicted.Load() {
					return sandbox.RunResult{Status: sandbox.StatusAccepted}, nil
				}
				fid := req.CopyIn["checker"].CachedFileID
				if fid == "fid-1" {
					if string(req.CopyIn["output.txt"].Content) == "g2" {
						close(g2AtExec)
						<-releaseG2
					}
					return sandbox.RunResult{}, fmt.Errorf("%w: fid-1 evicted", sandbox.ErrCachedFileNotFound)
				}
				if fid == "fid-2" {
					return sandbox.RunResult{Status: sandbox.StatusAccepted}, nil
				}
				return sandbox.RunResult{}, fmt.Errorf("unexpected fileId %q", fid)
			},
		}

		chk := spj.New(sb, spj.Config{})
		baseReq := checker.CheckRequest{
			BundleID:      "race-evict",
			BundleVersion: "v1",
			InputPath:     "/data/testcases/race-evict/v1/cases/001.in",
			ExpectedPath:  "/data/testcases/race-evict/v1/cases/001.out",
			SPJSourcePath: "/data/testcases/race-evict/v1/spj/checker.cpp",
		}

		if res, err := chk.Check(context.Background(), baseReq); err != nil || res.Verdict != contract.VerdictAC {
			t.Fatalf("prime failed: res=%+v err=%v", res, err)
		}
		evicted.Store(true)

		// Start G2 so it reads fid-1 from cache and pauses inside runChecker.
		g2Req := baseReq
		g2Req.ActualOutput = []byte("g2")
		g2Err := make(chan error, 1)
		go func() {
			res, err := chk.Check(context.Background(), g2Req)
			if err != nil {
				g2Err <- err
				return
			}
			if res.Verdict != contract.VerdictAC {
				g2Err <- fmt.Errorf("g2 verdict=%s", res.Verdict)
				return
			}
			g2Err <- nil
		}()
		<-g2AtExec

		// Now G1 reads fid-1, sees eviction, recompiles to fid-2, and succeeds.
		g1Req := baseReq
		g1Req.ActualOutput = []byte("g1")
		res1, err1 := chk.Check(context.Background(), g1Req)
		if err1 != nil || res1.Verdict != contract.VerdictAC {
			t.Fatalf("g1 failed: res=%+v err=%v", res1, err1)
		}
		<-g1Recompiled

		// Release G2 so it reports fid-1 evicted AFTER cache already holds fid-2.
		// G2 must reuse fid-2 without invalidating it or triggering a 3rd compile.
		close(releaseG2)
		if err := <-g2Err; err != nil {
			t.Fatalf("g2 failed: %v", err)
		}
		if got := compiles.Load(); got != 2 {
			t.Fatalf("compiles = %d, want 2 (stale fid-1 must not invalidate fid-2)", got)
		}
	})
}

func TestChecker_CacheKeyStructAvoidsDelimiterCollision(t *testing.T) {
	var compiles atomic.Int32
	var runFIDs []string
	var runMu sync.Mutex

	sb := &mockSandbox{
		execFn: func(_ context.Context, req sandbox.RunRequest) (sandbox.RunResult, error) {
			if isCompileReq(req) {
				n := compiles.Add(1)
				return sandbox.RunResult{
					Status:  sandbox.StatusAccepted,
					FileIDs: map[string]string{"checker": fmt.Sprintf("fid-%d", n)},
				}, nil
			}
			runMu.Lock()
			runFIDs = append(runFIDs, req.CopyIn["checker"].CachedFileID)
			runMu.Unlock()
			return sandbox.RunResult{Status: sandbox.StatusAccepted}, nil
		},
	}

	chk := spj.New(sb, spj.Config{})

	reqA := checker.CheckRequest{
		BundleID:      "round:qual",
		BundleVersion: "v1",
		InputPath:     "/data/testcases/round-qual/v1/cases/001.in",
		ExpectedPath:  "/data/testcases/round-qual/v1/cases/001.out",
		SPJSourcePath: "/data/testcases/round-qual/v1/spj/checker.cpp",
	}
	reqB := checker.CheckRequest{
		BundleID:      "round",
		BundleVersion: "qual:v1",
		InputPath:     "/data/testcases/round/qual-v1/cases/001.in",
		ExpectedPath:  "/data/testcases/round/qual-v1/cases/001.out",
		SPJSourcePath: "/data/testcases/round/qual-v1/spj/checker.cpp",
	}

	for i, req := range []checker.CheckRequest{reqA, reqB, reqA, reqB} {
		res, err := chk.Check(context.Background(), req)
		if err != nil || res.Verdict != contract.VerdictAC {
			t.Fatalf("check %d failed: res=%+v err=%v", i, res, err)
		}
	}

	if got := compiles.Load(); got != 2 {
		t.Fatalf("compile count = %d, want 2 (distinct cache keys must not collide)", got)
	}
	wantFIDs := []string{"fid-1", "fid-2", "fid-1", "fid-2"}
	if len(runFIDs) != len(wantFIDs) {
		t.Fatalf("runFIDs = %v, want %v", runFIDs, wantFIDs)
	}
	for i := range wantFIDs {
		if runFIDs[i] != wantFIDs[i] {
			t.Fatalf("runFIDs[%d] = %q, want %q (all=%v)", i, runFIDs[i], wantFIDs[i], runFIDs)
		}
	}
}

func TestChecker_CancelledCompileDoesNotOverwriteOrDeleteNewerCache(t *testing.T) {
	baseReq := checker.CheckRequest{
		BundleID:      "cancel-race",
		BundleVersion: "v1",
		InputPath:     "/data/testcases/cancel-race/v1/cases/001.in",
		ExpectedPath:  "/data/testcases/cancel-race/v1/cases/001.out",
		SPJSourcePath: "/data/testcases/cancel-race/v1/spj/checker.cpp",
	}

	t.Run("stale call1 finishes after call2 succeeds", func(t *testing.T) {
		var compiles atomic.Int32
		call1Started := make(chan struct{})
		releaseCall1 := make(chan struct{})
		deletedCh := make(chan string, 4)

		var runMu sync.Mutex
		var runFIDs []string

		sb := &mockSandbox{
			onDelete: func(fileID string) {
				deletedCh <- fileID
			},
			execFn: func(_ context.Context, req sandbox.RunRequest) (sandbox.RunResult, error) {
				if isCompileReq(req) {
					n := compiles.Add(1)
					if n == 1 {
						close(call1Started)
						// Simulate compile RPC completing after waiter cancellation.
						<-releaseCall1
						return sandbox.RunResult{
							Status:  sandbox.StatusAccepted,
							FileIDs: map[string]string{"checker": "fid-1"},
						}, nil
					}
					return sandbox.RunResult{
						Status:  sandbox.StatusAccepted,
						FileIDs: map[string]string{"checker": fmt.Sprintf("fid-%d", n)},
					}, nil
				}
				runMu.Lock()
				runFIDs = append(runFIDs, req.CopyIn["checker"].CachedFileID)
				runMu.Unlock()
				return sandbox.RunResult{Status: sandbox.StatusAccepted}, nil
			},
		}

		chk := spj.New(sb, spj.Config{})

		// Start call1 and cancel its only waiter.
		ctx1, cancel1 := context.WithCancel(context.Background())
		err1Ch := make(chan error, 1)
		go func() {
			_, err := chk.Check(ctx1, baseReq)
			err1Ch <- err
		}()
		<-call1Started
		cancel1()
		if err := <-err1Ch; !errors.Is(err, context.Canceled) {
			t.Fatalf("call1 waiter err = %v, want context.Canceled", err)
		}

		// Start call2, which compiles and caches fid-2.
		res2, err := chk.Check(context.Background(), baseReq)
		if err != nil || res2.Verdict != contract.VerdictAC {
			t.Fatalf("call2 check failed: res=%+v err=%v", res2, err)
		}

		// Now let stale call1 finish returning fid-1.
		close(releaseCall1)
		select {
		case del := <-deletedCh:
			if del != "fid-1" {
				t.Fatalf("deleted %q, want fid-1", del)
			}
		case <-time.After(2 * time.Second):
			t.Fatal("timed out waiting for orphan fid-1 deletion")
		}

		// Subsequent check must reuse cached fid-2 without recompiling.
		res3, err := chk.Check(context.Background(), baseReq)
		if err != nil || res3.Verdict != contract.VerdictAC {
			t.Fatalf("post-race check failed: res=%+v err=%v", res3, err)
		}

		if got := compiles.Load(); got != 2 {
			t.Fatalf("compiles = %d, want 2", got)
		}
		sb.mu.Lock()
		deleted := append([]string(nil), sb.deleted...)
		sb.mu.Unlock()
		if len(deleted) != 1 || deleted[0] != "fid-1" {
			t.Fatalf("deleted = %v, want [fid-1]", deleted)
		}
		runMu.Lock()
		gotRuns := append([]string(nil), runFIDs...)
		runMu.Unlock()
		if len(gotRuns) != 2 || gotRuns[0] != "fid-2" || gotRuns[1] != "fid-2" {
			t.Fatalf("runFIDs = %v, want [fid-2 fid-2]", gotRuns)
		}
	})

	t.Run("stale call1 finishes while call2 is still in flight", func(t *testing.T) {
		var compiles atomic.Int32
		call1Started := make(chan struct{})
		releaseCall1 := make(chan struct{})
		call2Started := make(chan struct{})
		releaseCall2 := make(chan struct{})
		deletedCh := make(chan string, 4)

		var runMu sync.Mutex
		var runFIDs []string

		sb := &mockSandbox{
			onDelete: func(fileID string) {
				deletedCh <- fileID
			},
			execFn: func(_ context.Context, req sandbox.RunRequest) (sandbox.RunResult, error) {
				if isCompileReq(req) {
					n := compiles.Add(1)
					if n == 1 {
						close(call1Started)
						<-releaseCall1
						return sandbox.RunResult{
							Status:  sandbox.StatusAccepted,
							FileIDs: map[string]string{"checker": "fid-1"},
						}, nil
					}
					if n == 2 {
						close(call2Started)
						<-releaseCall2
						return sandbox.RunResult{
							Status:  sandbox.StatusAccepted,
							FileIDs: map[string]string{"checker": "fid-2"},
						}, nil
					}
					return sandbox.RunResult{
						Status:  sandbox.StatusAccepted,
						FileIDs: map[string]string{"checker": fmt.Sprintf("fid-%d", n)},
					}, nil
				}
				runMu.Lock()
				runFIDs = append(runFIDs, req.CopyIn["checker"].CachedFileID)
				runMu.Unlock()
				return sandbox.RunResult{Status: sandbox.StatusAccepted}, nil
			},
		}

		chk := spj.New(sb, spj.Config{})

		// Start call1 and cancel its only waiter.
		ctx1, cancel1 := context.WithCancel(context.Background())
		err1Ch := make(chan error, 1)
		go func() {
			_, err := chk.Check(ctx1, baseReq)
			err1Ch <- err
		}()
		<-call1Started
		cancel1()
		if err := <-err1Ch; !errors.Is(err, context.Canceled) {
			t.Fatalf("call1 waiter err = %v, want context.Canceled", err)
		}

		// Start call2 and hold it in flight.
		err2Ch := make(chan error, 1)
		go func() {
			res, err := chk.Check(context.Background(), baseReq)
			if err != nil {
				err2Ch <- err
				return
			}
			if res.Verdict != contract.VerdictAC {
				err2Ch <- fmt.Errorf("verdict=%s", res.Verdict)
				return
			}
			err2Ch <- nil
		}()
		<-call2Started

		// Let stale call1 complete BEFORE call2 finishes.
		close(releaseCall1)
		select {
		case del := <-deletedCh:
			if del != "fid-1" {
				t.Fatalf("deleted %q, want fid-1", del)
			}
		case <-time.After(2 * time.Second):
			t.Fatal("timed out waiting for orphan fid-1 deletion")
		}

		// Now let call2 finish; it must cache and use fid-2 without deleting it.
		close(releaseCall2)
		if err := <-err2Ch; err != nil {
			t.Fatalf("call2 failed: %v", err)
		}

		// Subsequent check must reuse cached fid-2 without recompiling.
		res3, err := chk.Check(context.Background(), baseReq)
		if err != nil || res3.Verdict != contract.VerdictAC {
			t.Fatalf("post-race check failed: res=%+v err=%v", res3, err)
		}

		if got := compiles.Load(); got != 2 {
			t.Fatalf("compiles = %d, want 2", got)
		}
		sb.mu.Lock()
		deleted := append([]string(nil), sb.deleted...)
		sb.mu.Unlock()
		if len(deleted) != 1 || deleted[0] != "fid-1" {
			t.Fatalf("deleted = %v, want [fid-1]", deleted)
		}
		runMu.Lock()
		gotRuns := append([]string(nil), runFIDs...)
		runMu.Unlock()
		if len(gotRuns) != 2 || gotRuns[0] != "fid-2" || gotRuns[1] != "fid-2" {
			t.Fatalf("runFIDs = %v, want [fid-2 fid-2]", gotRuns)
		}
	})
}
