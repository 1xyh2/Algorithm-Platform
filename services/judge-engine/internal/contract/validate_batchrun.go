package contract

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
)

func ParseBatchRunPayload(raw json.RawMessage) (BatchRunPayload, error) {
	trimmed := bytes.TrimSpace(raw)
	if len(trimmed) == 0 || bytes.Equal(trimmed, []byte("null")) {
		return BatchRunPayload{}, errors.New("empty batch_run payload")
	}

	var p BatchRunPayload
	if err := json.Unmarshal(trimmed, &p); err != nil {
		return BatchRunPayload{}, fmt.Errorf("invalid batch_run payload JSON: %w", err)
	}

	if !p.Language.Valid() {
		return BatchRunPayload{}, fmt.Errorf("invalid language %q", p.Language)
	}
	if strings.TrimSpace(p.SourceCode) == "" {
		return BatchRunPayload{}, errors.New("source_code is required")
	}
	if len(p.SourceCode) > MaxSourceCodeBytes {
		return BatchRunPayload{}, fmt.Errorf("source_code exceeds limit (%d > %d bytes)", len(p.SourceCode), MaxSourceCodeBytes)
	}
	if p.TimeLimitMS <= 0 {
		return BatchRunPayload{}, fmt.Errorf("time_limit_ms must be > 0 (got %d)", p.TimeLimitMS)
	}
	if p.MemoryLimitKB <= 0 {
		return BatchRunPayload{}, fmt.Errorf("memory_limit_kb must be > 0 (got %d)", p.MemoryLimitKB)
	}
	if len(p.Inputs) == 0 {
		return BatchRunPayload{}, errors.New("inputs must be non-empty")
	}

	seen := make(map[string]struct{}, len(p.Inputs))
	for i, item := range p.Inputs {
		if err := validateCaseID(item.CaseID); err != nil {
			return BatchRunPayload{}, fmt.Errorf("inputs[%d]: %w", i, err)
		}
		if _, dup := seen[item.CaseID]; dup {
			return BatchRunPayload{}, fmt.Errorf("inputs[%d]: duplicate case_id %q", i, item.CaseID)
		}
		seen[item.CaseID] = struct{}{}

		hasInline := item.Inline != nil
		hasStaging := item.StagingPath != nil
		if hasInline && hasStaging {
			return BatchRunPayload{}, fmt.Errorf("inputs[%d] (%s): inline and staging_path are mutually exclusive", i, item.CaseID)
		}
		if !hasInline && !hasStaging {
			return BatchRunPayload{}, fmt.Errorf("inputs[%d] (%s): exactly one of inline or staging_path is required", i, item.CaseID)
		}
		if hasStaging && strings.TrimSpace(*item.StagingPath) == "" {
			return BatchRunPayload{}, fmt.Errorf("inputs[%d] (%s): staging_path cannot be empty or blank", i, item.CaseID)
		}
	}

	return p, nil
}

func validateCaseID(id string) error {
	if strings.TrimSpace(id) == "" {
		return errors.New("case_id is required")
	}
	if strings.TrimSpace(id) != id {
		return fmt.Errorf("invalid case_id %q: leading or trailing whitespace is not allowed", id)
	}
	if id == "." || id == ".." || strings.Contains(id, "..") {
		return fmt.Errorf("invalid case_id %q: forbidden path traversal", id)
	}
	if strings.ContainsAny(id, "/\\\x00") {
		return fmt.Errorf("invalid case_id %q: forbidden path separator or null byte", id)
	}
	return nil
}
