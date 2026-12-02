package contract

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"strings"
)

func ParseSubmissionPayload(raw json.RawMessage) (SubmissionPayload, error) {
	trimmed := bytes.TrimSpace(raw)
	if len(trimmed) == 0 || bytes.Equal(trimmed, []byte("null")) {
		return SubmissionPayload{}, errors.New("empty submission payload")
	}

	var p SubmissionPayload
	if err := json.Unmarshal(trimmed, &p); err != nil {
		return SubmissionPayload{}, fmt.Errorf("invalid submission payload JSON: %w", err)
	}

	if !p.Language.Valid() {
		return SubmissionPayload{}, fmt.Errorf("invalid language %q", p.Language)
	}
	if len(p.SourceCode) > MaxSourceCodeBytes {
		return SubmissionPayload{}, fmt.Errorf("source_code exceeds limit (%d > %d bytes)", len(p.SourceCode), MaxSourceCodeBytes)
	}
	if p.TimeLimitMS <= 0 {
		return SubmissionPayload{}, fmt.Errorf("time_limit_ms must be > 0 (got %d)", p.TimeLimitMS)
	}
	if p.MemoryLimitKB <= 0 {
		return SubmissionPayload{}, fmt.Errorf("memory_limit_kb must be > 0 (got %d)", p.MemoryLimitKB)
	}
	if strings.TrimSpace(p.TestBundle.BundleID) == "" {
		return SubmissionPayload{}, errors.New("missing required field test_bundle.bundle_id")
	}
	if strings.TrimSpace(p.TestBundle.Version) == "" {
		return SubmissionPayload{}, errors.New("missing required field test_bundle.version")
	}
	if p.Checker != nil {
		if !p.Checker.Mode.Valid() {
			return SubmissionPayload{}, fmt.Errorf("invalid checker.mode %q", p.Checker.Mode)
		}
		if p.Checker.Mode == CheckerModeFloatTolerance {
			if math.IsNaN(p.Checker.Eps) || math.IsInf(p.Checker.Eps, 0) || p.Checker.Eps <= 0 {
				return SubmissionPayload{}, fmt.Errorf("checker.eps must be finite and > 0 for float_tolerance (got %v)", p.Checker.Eps)
			}
		}
	}

	return p, nil
}
