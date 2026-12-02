package checker

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"math"
	"os"
	"strconv"
	"unicode"
	"unicode/utf8"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
)

type FloatToleranceChecker struct{}

var _ Checker = FloatToleranceChecker{}

func (FloatToleranceChecker) Check(ctx context.Context, req CheckRequest) (CheckResult, error) {
	if err := ctx.Err(); err != nil {
		return CheckResult{Verdict: contract.VerdictSE}, err
	}
	if err := validateEps(req.Spec.Eps); err != nil {
		return CheckResult{Verdict: contract.VerdictSE}, err
	}
	expected, err := os.ReadFile(req.ExpectedPath)
	if err != nil {
		return CheckResult{Verdict: contract.VerdictSE}, fmt.Errorf("read expected output %q: %w", req.ExpectedPath, err)
	}
	return CompareFloatTolerance(expected, req.ActualOutput, req.Spec.Eps)
}

// CompareFloatTolerance splits both outputs on whitespace and compares tokens
// in lockstep. Expected tokens that parse as finite decimal float64 values
// require a finite decimal float64 actual token within eps * max(1, |expected|);
// non-numeric tokens require exact byte equality.
func CompareFloatTolerance(expected, actual []byte, eps float64) (CheckResult, error) {
	if err := validateEps(eps); err != nil {
		return CheckResult{Verdict: contract.VerdictSE}, err
	}

	expRest := expected
	actRest := actual
	for {
		expTok, nextExp, expOK := nextWhitespaceToken(expRest)
		actTok, nextAct, actOK := nextWhitespaceToken(actRest)
		if !expOK && !actOK {
			return CheckResult{Verdict: contract.VerdictAC, ScoreRatio: 1.0}, nil
		}
		if expOK != actOK {
			return CheckResult{Verdict: contract.VerdictWA, ScoreRatio: 0.0}, nil
		}

		if expVal, ok := parseFiniteFloat(expTok); ok {
			actVal, actOK := parseFiniteFloat(actTok)
			if !actOK {
				return CheckResult{Verdict: contract.VerdictWA, ScoreRatio: 0.0}, nil
			}
			if !withinFloatTolerance(expVal, actVal, eps) {
				return CheckResult{Verdict: contract.VerdictWA, ScoreRatio: 0.0}, nil
			}
		} else if !bytes.Equal(expTok, actTok) {
			return CheckResult{Verdict: contract.VerdictWA, ScoreRatio: 0.0}, nil
		}

		expRest = nextExp
		actRest = nextAct
	}
}

func withinFloatTolerance(expected, actual, eps float64) bool {
	scale := math.Max(1.0, math.Abs(expected))
	diff := math.Abs(actual - expected)
	if math.IsInf(diff, 0) {
		diff = math.Abs(actual/2.0 - expected/2.0)
		scale = math.Max(0.5, math.Abs(expected)/2.0)
	}
	if math.IsNaN(diff) || diff/scale > eps {
		return false
	}
	return true
}

func validateEps(eps float64) error {
	if math.IsNaN(eps) || math.IsInf(eps, 0) || eps <= 0 {
		return fmt.Errorf("float_tolerance requires finite eps > 0 (got %v)", eps)
	}
	return nil
}

func parseFiniteFloat(tok []byte) (float64, bool) {
	if len(tok) == 0 {
		return 0, false
	}
	for _, b := range tok {
		if b == '_' || b == 'x' || b == 'X' {
			return 0, false
		}
	}
	v, err := strconv.ParseFloat(string(tok), 64)
	if err != nil {
		if errors.Is(err, strconv.ErrRange) && v == 0 {
			return 0, true
		}
		return 0, false
	}
	if math.IsNaN(v) || math.IsInf(v, 0) {
		return 0, false
	}
	return v, true
}

func nextWhitespaceToken(b []byte) (tok, rest []byte, ok bool) {
	i := 0
	for i < len(b) {
		if b[i] < utf8.RuneSelf {
			if !isASCIISpace(b[i]) {
				break
			}
			i++
			continue
		}
		r, sz := utf8.DecodeRune(b[i:])
		if !unicode.IsSpace(r) {
			break
		}
		i += sz
	}
	if i >= len(b) {
		return nil, nil, false
	}

	start := i
	for i < len(b) {
		if b[i] < utf8.RuneSelf {
			if isASCIISpace(b[i]) {
				break
			}
			i++
			continue
		}
		r, sz := utf8.DecodeRune(b[i:])
		if unicode.IsSpace(r) {
			break
		}
		i += sz
	}
	return b[start:i], b[i:], true
}

func isASCIISpace(c byte) bool {
	switch c {
	case ' ', '\t', '\n', '\r', '\v', '\f':
		return true
	default:
		return false
	}
}
