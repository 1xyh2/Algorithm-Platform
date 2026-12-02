package spj

import (
	"errors"
	"fmt"
	"math"
	"strconv"
	"strings"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/checker"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/sandbox"
)

const (
	exitCodeOK     = 0
	exitCodeWA     = 1
	exitCodePE     = 2
	exitCodeFail   = 3
	exitCodePoints = 7
)

// MapResult translates a sandboxed Testlib Special Judge execution result into
// an authoritative Verdict, ScoreRatio, and UTF-8 bounded checker message.
func MapResult(res sandbox.RunResult) checker.CheckResult {
	rawStderr := string(res.Files["stderr"])
	trimmedStderr := strings.TrimRight(rawStderr, "\r\n")
	msg, _ := contract.TruncateUTF8(trimmedStderr, contract.MaxCheckerMessageBytes)

	switch res.Status {
	case sandbox.StatusAccepted:
		return checker.CheckResult{
			Verdict:    contract.VerdictAC,
			ScoreRatio: 1.0,
			Message:    msg,
		}
	case sandbox.StatusNonZeroExit:
		return mapExitCode(res.ExitStatus, rawStderr, msg)
	case sandbox.StatusTimeLimitExceeded:
		return seResult("special judge timed out", msg)
	case sandbox.StatusMemoryLimitExceeded:
		return seResult("special judge exceeded memory limit", msg)
	case sandbox.StatusOutputLimitExceeded:
		return seResult("special judge exceeded output limit", msg)
	case sandbox.StatusSignalled:
		return seResult(fmt.Sprintf("special judge terminated by signal %d", res.ExitStatus), msg)
	case sandbox.StatusDangerousSyscall:
		return seResult("special judge triggered dangerous syscall", msg)
	case sandbox.StatusFileError, sandbox.StatusInternalError:
		prefix := fmt.Sprintf("special judge sandbox %s", res.Status)
		if res.Error != "" {
			prefix = fmt.Sprintf("%s: %s", prefix, res.Error)
		}
		return seResult(prefix, msg)
	default:
		return seResult(fmt.Sprintf("special judge unexpected sandbox status %q", res.Status), msg)
	}
}

func mapExitCode(exitCode int, rawStderr, truncatedMsg string) checker.CheckResult {
	switch exitCode {
	case exitCodeOK:
		return checker.CheckResult{
			Verdict:    contract.VerdictAC,
			ScoreRatio: 1.0,
			Message:    truncatedMsg,
		}
	case exitCodeWA:
		return checker.CheckResult{
			Verdict:    contract.VerdictWA,
			ScoreRatio: 0.0,
			Message:    truncatedMsg,
		}
	case exitCodePE:
		return checker.CheckResult{
			Verdict:    contract.VerdictPE,
			ScoreRatio: 0.0,
			Message:    truncatedMsg,
		}
	case exitCodeFail:
		if truncatedMsg == "" {
			truncatedMsg = "special judge failed (exit code 3)"
		}
		return checker.CheckResult{
			Verdict:    contract.VerdictSE,
			ScoreRatio: 0.0,
			Message:    truncatedMsg,
		}
	case exitCodePoints:
		val, ok := ParsePoints(rawStderr)
		if !ok {
			if truncatedMsg == "" {
				return seResult("special judge exit 7 missing valid points output", "")
			}
			return seResult("invalid special judge points output", truncatedMsg)
		}
		clamped := clampScore(val)
		if clamped >= 1.0 {
			return checker.CheckResult{
				Verdict:    contract.VerdictAC,
				ScoreRatio: 1.0,
				Message:    truncatedMsg,
			}
		}
		return checker.CheckResult{
			Verdict:    contract.VerdictWA,
			ScoreRatio: clamped,
			Message:    truncatedMsg,
		}
	default:
		return seResult(fmt.Sprintf("special judge exited with unexpected code %d", exitCode), truncatedMsg)
	}
}

// ParsePoints extracts the finite floating-point score from Testlib's
// `points <val>` stderr directive (emitted by quitp with exit code 7).
// All non-empty lines are scanned and the last `points` directive wins,
// handling both leading debug lines and multi-line trailing messages.
func ParsePoints(stderr string) (float64, bool) {
	var (
		foundVal float64
		foundOK  bool
		matched  bool
	)
	rest := stderr
	for len(rest) > 0 {
		var line string
		if idx := strings.IndexByte(rest, '\n'); idx >= 0 {
			line = rest[:idx]
			rest = rest[idx+1:]
		} else {
			line = rest
			rest = ""
		}
		line = strings.TrimSpace(line)
		if line == "" {
			continue
		}
		if val, isPoints, ok := parsePointsLine(line); isPoints {
			foundVal = val
			foundOK = ok
			matched = true
		}
	}
	if !matched || !foundOK {
		return 0, false
	}
	return foundVal, true
}

func parsePointsLine(line string) (val float64, matched bool, ok bool) {
	fields := strings.Fields(line)
	if len(fields) == 0 || !strings.EqualFold(fields[0], "points") {
		return 0, false, false
	}
	if len(fields) < 2 {
		return 0, true, false
	}
	v, parsed := parseFiniteDecimalFloat(fields[1])
	if !parsed {
		return 0, true, false
	}
	return v, true, true
}

func parseFiniteDecimalFloat(tok string) (float64, bool) {
	if tok == "" {
		return 0, false
	}
	for i := 0; i < len(tok); i++ {
		if tok[i] == '_' || tok[i] == 'x' || tok[i] == 'X' {
			return 0, false
		}
	}
	v, err := strconv.ParseFloat(tok, 64)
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

func clampScore(v float64) float64 {
	if math.IsNaN(v) || v <= 0.0 {
		return 0.0
	}
	if v >= 1.0 {
		return 1.0
	}
	return v
}

func seResult(prefix, detail string) checker.CheckResult {
	msg := prefix
	if detail != "" {
		msg = prefix + ": " + detail
	}
	msg, _ = contract.TruncateUTF8(msg, contract.MaxCheckerMessageBytes)
	return checker.CheckResult{
		Verdict:    contract.VerdictSE,
		ScoreRatio: 0.0,
		Message:    msg,
	}
}
