package contract_test

import (
	"encoding/json"
	"strings"
	"testing"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
)

func TestParseSubmissionPayload_Validation(t *testing.T) {
	validJSON, err := json.Marshal(contract.SubmissionPayload{
		Language:      contract.LangCPP20,
		SourceCode:    strings.Repeat("a", contract.MaxSourceCodeBytes),
		TimeLimitMS:   1000,
		MemoryLimitKB: 65536,
		TestBundle:    contract.TestBundleRef{BundleID: "prob-1", Version: "v1"},
		Checker:       &contract.CheckerSpec{Mode: contract.CheckerModeFloatTolerance, Eps: 1e-6},
	})
	if err != nil {
		t.Fatalf("marshal valid payload: %v", err)
	}
	got, err := contract.ParseSubmissionPayload(validJSON)
	if err != nil {
		t.Fatalf("expected valid payload to pass, got: %v", err)
	}
	if got.TestBundle.BundleID != "prob-1" || got.Checker == nil || got.Checker.Eps != 1e-6 {
		t.Fatalf("unexpected parsed payload: %+v", got)
	}

	tests := []struct {
		name string
		raw  string
	}{
		{name: "empty", raw: ""},
		{name: "null", raw: "null"},
		{name: "bad json", raw: "{"},
		{name: "invalid language", raw: `{"language":"rust","source_code":"fn main(){}","time_limit_ms":1000,"memory_limit_kb":65536,"test_bundle":{"bundle_id":"p1","version":"v1"}}`},
		{name: "oversized source", raw: `{"language":"cpp17","source_code":"` + strings.Repeat("x", contract.MaxSourceCodeBytes+1) + `","time_limit_ms":1000,"memory_limit_kb":65536,"test_bundle":{"bundle_id":"p1","version":"v1"}}`},
		{name: "zero time limit", raw: `{"language":"cpp17","source_code":"int main(){}","time_limit_ms":0,"memory_limit_kb":65536,"test_bundle":{"bundle_id":"p1","version":"v1"}}`},
		{name: "negative memory limit", raw: `{"language":"cpp17","source_code":"int main(){}","time_limit_ms":1000,"memory_limit_kb":-1,"test_bundle":{"bundle_id":"p1","version":"v1"}}`},
		{name: "missing bundle_id", raw: `{"language":"cpp17","source_code":"int main(){}","time_limit_ms":1000,"memory_limit_kb":65536,"test_bundle":{"version":"v1"}}`},
		{name: "missing version", raw: `{"language":"cpp17","source_code":"int main(){}","time_limit_ms":1000,"memory_limit_kb":65536,"test_bundle":{"bundle_id":"p1"}}`},
		{name: "invalid checker mode", raw: `{"language":"cpp17","source_code":"int main(){}","time_limit_ms":1000,"memory_limit_kb":65536,"test_bundle":{"bundle_id":"p1","version":"v1"},"checker":{"mode":"fuzzy"}}`},
		{name: "float_tolerance zero eps", raw: `{"language":"cpp17","source_code":"int main(){}","time_limit_ms":1000,"memory_limit_kb":65536,"test_bundle":{"bundle_id":"p1","version":"v1"},"checker":{"mode":"float_tolerance","eps":0}}`},
		{name: "float_tolerance negative eps", raw: `{"language":"cpp17","source_code":"int main(){}","time_limit_ms":1000,"memory_limit_kb":65536,"test_bundle":{"bundle_id":"p1","version":"v1"},"checker":{"mode":"float_tolerance","eps":-0.01}}`},
	}

	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			if _, err := contract.ParseSubmissionPayload([]byte(tc.raw)); err == nil {
				t.Fatalf("expected error for %s, got nil", tc.name)
			}
		})
	}
}
