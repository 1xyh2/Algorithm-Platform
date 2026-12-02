package checker_test

import (
	"context"
	"math"
	"os"
	"path/filepath"
	"testing"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/checker"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
)

func TestCompareStandard(t *testing.T) {
	tests := []struct {
		name     string
		expected string
		actual   string
		want     contract.Verdict
		ratio    float64
	}{
		{name: "exact match", expected: "1 2\n3 4\n", actual: "1 2\n3 4\n", want: contract.VerdictAC, ratio: 1.0},
		{name: "CRLF vs LF", expected: "hello\r\nworld\r\n", actual: "hello\nworld\n", want: contract.VerdictAC, ratio: 1.0},
		{name: "LF vs CRLF", expected: "hello\nworld\n", actual: "hello\r\nworld\r\n", want: contract.VerdictAC, ratio: 1.0},
		{name: "trailing spaces and tabs per line", expected: "a\nb\n", actual: "a   \t \nb\t\t  \n", want: contract.VerdictAC, ratio: 1.0},
		{name: "trailing blank lines at EOF", expected: "1\n2", actual: "1\n2\n\n  \t \r\n\n", want: contract.VerdictAC, ratio: 1.0},
		{name: "expected has trailing blank lines", expected: "1\n2\n\n\t \n", actual: "1\n2", want: contract.VerdictAC, ratio: 1.0},
		{name: "both empty or blank lines only", expected: "", actual: "  \t\r\n\n", want: contract.VerdictAC, ratio: 1.0},
		{name: "middle blank line preserved", expected: "1\n\n2\n", actual: "1\n\n2", want: contract.VerdictAC, ratio: 1.0},
		{name: "missing middle blank line is WA never PE", expected: "1\n\n2\n", actual: "1\n2\n", want: contract.VerdictWA, ratio: 0.0},
		{name: "internal double space mismatch is WA never PE", expected: "1 2\n", actual: "1  2\n", want: contract.VerdictWA, ratio: 0.0},
		{name: "leading space mismatch is WA", expected: "1\n", actual: " 1\n", want: contract.VerdictWA, ratio: 0.0},
		{name: "extra non-empty line is WA", expected: "1\n", actual: "1\n\n2\n", want: contract.VerdictWA, ratio: 0.0},
		{name: "missing line is WA", expected: "1\n2\n", actual: "1\n", want: contract.VerdictWA, ratio: 0.0},
		{name: "bare CR not before LF is WA", expected: "abc\n", actual: "abc\r \n", want: contract.VerdictWA, ratio: 0.0},
		{name: "case mismatch is WA", expected: "YES\n", actual: "yes\n", want: contract.VerdictWA, ratio: 0.0},
	}

	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			got := checker.CompareStandard([]byte(tc.expected), []byte(tc.actual))
			if got.Verdict != tc.want || got.ScoreRatio != tc.ratio {
				t.Fatalf("CompareStandard(%q, %q) = (%s, %v), want (%s, %v)",
					tc.expected, tc.actual, got.Verdict, got.ScoreRatio, tc.want, tc.ratio)
			}
			if got.Verdict == contract.VerdictPE {
				t.Fatalf("standard checker must never emit PE")
			}
		})
	}
}

func TestCompareFloatTolerance_InvalidEps(t *testing.T) {
	badEps := []float64{0, -1e-6, math.NaN(), math.Inf(1), math.Inf(-1)}
	for _, eps := range badEps {
		res, err := checker.CompareFloatTolerance([]byte("1.0"), []byte("1.0"), eps)
		if err == nil {
			t.Fatalf("expected error for eps=%v, got res=%+v", eps, res)
		}
		if res.Verdict != contract.VerdictSE {
			t.Fatalf("verdict for invalid eps=%v = %s, want SE", eps, res.Verdict)
		}
	}
}

func TestCompareFloatTolerance_EdgeCases(t *testing.T) {
	tests := []struct {
		name     string
		expected string
		actual   string
		eps      float64
		want     contract.Verdict
	}{
		{name: "exact floats different whitespace", expected: "1.5 2.5\n", actual: "  1.500\t\n2.50000  ", eps: 1e-6, want: contract.VerdictAC},
		{name: "absolute tolerance near zero pass", expected: "1e-9", actual: "5e-7", eps: 1e-6, want: contract.VerdictAC},
		{name: "absolute tolerance near zero fail", expected: "1e-9", actual: "2e-6", eps: 1e-6, want: contract.VerdictWA},
		{name: "negative zero matches zero", expected: "0.0", actual: "-0.0", eps: 1e-9, want: contract.VerdictAC},
		{name: "underflow to zero matches zero", expected: "0.0", actual: "1e-500", eps: 1e-9, want: contract.VerdictAC},
		{name: "relative tolerance large float pass", expected: "1e12", actual: "1000000500000", eps: 1e-6, want: contract.VerdictAC},
		{name: "relative tolerance large float fail", expected: "1e12", actual: "1000002000000", eps: 1e-6, want: contract.VerdictWA},
		{name: "reject NaN actual", expected: "1.0", actual: "NaN", eps: 1e-6, want: contract.VerdictWA},
		{name: "reject nan lowercase", expected: "0.0", actual: "nan", eps: 1e-6, want: contract.VerdictWA},
		{name: "reject +Inf actual", expected: "1e100", actual: "+Inf", eps: 1e-6, want: contract.VerdictWA},
		{name: "reject -Inf actual", expected: "-1e100", actual: "-Inf", eps: 1e-6, want: contract.VerdictWA},
		{name: "reject Infinity actual", expected: "1.0", actual: "Infinity", eps: 1e-6, want: contract.VerdictWA},
		{name: "reject overflow 1e500 actual", expected: "1e308", actual: "1e500", eps: 1e-6, want: contract.VerdictWA},
		{name: "extreme opposite signs fail cleanly", expected: "-1e308", actual: "1e308", eps: 1e-6, want: contract.VerdictWA},
		{name: "overflow diff and tol both +Inf must be WA", expected: "1e308", actual: "-1e308", eps: 1.8, want: contract.VerdictWA},
		{name: "overflow diff within relative eps is AC", expected: "1e308", actual: "-1e308", eps: 2.5, want: contract.VerdictAC},
		{name: "large actual against zero exceeds eps is WA", expected: "0", actual: "1e308", eps: 1e307, want: contract.VerdictWA},
		{name: "large equal floats pass tiny eps", expected: "1e308", actual: "1e308", eps: 1e-9, want: contract.VerdictAC},
		{name: "max float opposite signs fail eps 1.9", expected: "1.7976931348623157e308", actual: "-1.7976931348623157e308", eps: 1.9, want: contract.VerdictWA},
		{name: "max float opposite signs pass eps 2.0", expected: "1.7976931348623157e308", actual: "-1.7976931348623157e308", eps: 2.0, want: contract.VerdictAC},
		{name: "mixed non-numeric and float pass", expected: "Case #1: 3.1415926 YES\n", actual: "Case #1: 3.1415929 YES", eps: 1e-6, want: contract.VerdictAC},
		{name: "non-numeric token case mismatch is WA", expected: "Case #1: 3.14", actual: "case #1: 3.14", eps: 1e-6, want: contract.VerdictWA},
		{name: "non-numeric actual for numeric expected is WA", expected: "42.0", actual: "forty-two", eps: 1e-6, want: contract.VerdictWA},
		{name: "go underscore literal not numeric", expected: "1000", actual: "1_000", eps: 1e-6, want: contract.VerdictWA},
		{name: "hex float not numeric", expected: "4.0", actual: "0x1p2", eps: 1e-6, want: contract.VerdictWA},
		{name: "token count mismatch actual shorter", expected: "1.0 2.0", actual: "1.0", eps: 1e-6, want: contract.VerdictWA},
		{name: "token count mismatch actual longer", expected: "1.0", actual: "1.0 2.0", eps: 1e-6, want: contract.VerdictWA},
		{name: "both empty", expected: "  \n\t ", actual: "", eps: 1e-6, want: contract.VerdictAC},
	}

	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			res, err := checker.CompareFloatTolerance([]byte(tc.expected), []byte(tc.actual), tc.eps)
			if err != nil {
				t.Fatalf("unexpected error: %v", err)
			}
			wantRatio := 0.0
			if tc.want == contract.VerdictAC {
				wantRatio = 1.0
			}
			if res.Verdict != tc.want || res.ScoreRatio != wantRatio {
				t.Fatalf("got (%s, %v), want (%s, %v)", res.Verdict, res.ScoreRatio, tc.want, wantRatio)
			}
		})
	}
}

type stubSPJChecker struct {
	called bool
}

func (s *stubSPJChecker) Check(_ context.Context, _ checker.CheckRequest) (checker.CheckResult, error) {
	s.called = true
	return checker.CheckResult{Verdict: contract.VerdictAC, ScoreRatio: 0.75, Message: "partial"}, nil
}

func TestRouter_DispatchAndExtensibility(t *testing.T) {
	dir := t.TempDir()
	expPath := filepath.Join(dir, "001.out")
	if err := os.WriteFile(expPath, []byte("3.1415926\n"), 0o644); err != nil {
		t.Fatalf("write expected: %v", err)
	}

	router := checker.NewRouter()
	if !router.Supports(contract.CheckerModeStandard) || !router.Supports(contract.CheckerModeFloatTolerance) {
		t.Fatalf("expected standard and float_tolerance supported by default")
	}
	if router.Supports(contract.CheckerModeCustomSPJ) {
		t.Fatalf("expected custom_spj unsupported before registration")
	}

	// Default empty mode dispatches to standard.
	res, err := router.Check(context.Background(), checker.CheckRequest{
		ExpectedPath: expPath,
		ActualOutput: []byte("3.1415926  \r\n\n"),
	})
	if err != nil || res.Verdict != contract.VerdictAC {
		t.Fatalf("standard dispatch: res=%+v err=%v", res, err)
	}

	// float_tolerance dispatch.
	res, err = router.Check(context.Background(), checker.CheckRequest{
		Spec:         contract.CheckerSpec{Mode: contract.CheckerModeFloatTolerance, Eps: 1e-5},
		ExpectedPath: expPath,
		ActualOutput: []byte("3.141593"),
	})
	if err != nil || res.Verdict != contract.VerdictAC {
		t.Fatalf("float dispatch: res=%+v err=%v", res, err)
	}

	// Unregistered custom_spj returns error.
	if _, err := router.Check(context.Background(), checker.CheckRequest{
		Spec:         contract.CheckerSpec{Mode: contract.CheckerModeCustomSPJ},
		ExpectedPath: expPath,
	}); err == nil {
		t.Fatalf("expected error for unregistered custom_spj")
	}

	// Registering custom_spj hooks cleanly into the router.
	stub := &stubSPJChecker{}
	router.Register(contract.CheckerModeCustomSPJ, stub)
	if !router.Supports(contract.CheckerModeCustomSPJ) {
		t.Fatalf("expected custom_spj supported after Register")
	}
	res, err = router.Check(context.Background(), checker.CheckRequest{
		Spec: contract.CheckerSpec{Mode: contract.CheckerModeCustomSPJ},
	})
	if err != nil || !stub.called || res.ScoreRatio != 0.75 || res.Message != "partial" {
		t.Fatalf("custom_spj dispatch failed: res=%+v err=%v called=%v", res, err, stub.called)
	}
}
