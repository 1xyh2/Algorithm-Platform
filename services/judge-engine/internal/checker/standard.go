package checker

import (
	"bytes"
	"context"
	"fmt"
	"os"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
)

type StandardChecker struct{}

var _ Checker = StandardChecker{}

func (StandardChecker) Check(ctx context.Context, req CheckRequest) (CheckResult, error) {
	if err := ctx.Err(); err != nil {
		return CheckResult{Verdict: contract.VerdictSE}, err
	}
	expected, err := os.ReadFile(req.ExpectedPath)
	if err != nil {
		return CheckResult{Verdict: contract.VerdictSE}, fmt.Errorf("read expected output %q: %w", req.ExpectedPath, err)
	}
	return CompareStandard(expected, req.ActualOutput), nil
}

// CompareStandard normalizes CRLF to LF, trims trailing spaces and tabs per
// line, ignores trailing blank lines at EOF, and requires exact match for
// every remaining byte. Mismatches always return WA (never PE).
func CompareStandard(expected, actual []byte) CheckResult {
	expRest := expected
	actRest := actual
	for {
		expLine, nextExp, expOK := nextStandardLine(expRest)
		actLine, nextAct, actOK := nextStandardLine(actRest)
		if !expOK && !actOK {
			return CheckResult{Verdict: contract.VerdictAC, ScoreRatio: 1.0}
		}
		if !expOK {
			if len(actLine) != 0 || !allRemainingStandardLinesEmpty(nextAct) {
				return CheckResult{Verdict: contract.VerdictWA, ScoreRatio: 0.0}
			}
			return CheckResult{Verdict: contract.VerdictAC, ScoreRatio: 1.0}
		}
		if !actOK {
			if len(expLine) != 0 || !allRemainingStandardLinesEmpty(nextExp) {
				return CheckResult{Verdict: contract.VerdictWA, ScoreRatio: 0.0}
			}
			return CheckResult{Verdict: contract.VerdictAC, ScoreRatio: 1.0}
		}
		if !bytes.Equal(expLine, actLine) {
			return CheckResult{Verdict: contract.VerdictWA, ScoreRatio: 0.0}
		}
		expRest = nextExp
		actRest = nextAct
	}
}

func nextStandardLine(b []byte) (line, rest []byte, ok bool) {
	if len(b) == 0 {
		return nil, nil, false
	}
	idx := bytes.IndexByte(b, '\n')
	if idx >= 0 {
		line = b[:idx]
		rest = b[idx+1:]
		if len(line) > 0 && line[len(line)-1] == '\r' {
			line = line[:len(line)-1]
		}
	} else {
		line = b
		rest = nil
	}
	return trimRightSpacesTabs(line), rest, true
}

func allRemainingStandardLinesEmpty(b []byte) bool {
	rest := b
	for {
		line, next, ok := nextStandardLine(rest)
		if !ok {
			return true
		}
		if len(line) != 0 {
			return false
		}
		rest = next
	}
}

func trimRightSpacesTabs(b []byte) []byte {
	end := len(b)
	for end > 0 && (b[end-1] == ' ' || b[end-1] == '\t') {
		end--
	}
	return b[:end]
}
