package contract_test

import (
	"encoding/json"
	"strings"
	"testing"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
)

func TestParseBatchRunPayload_Valid(t *testing.T) {
	raw := json.RawMessage(`{
		"language": "cpp17",
		"source_code": "int main() { return 0; }",
		"time_limit_ms": 1000,
		"memory_limit_kb": 65536,
		"output_dir": "job-1/out",
		"stop_on_first_failure": true,
		"inputs": [
			{"case_id": "001", "inline": "1 2\n"},
			{"case_id": "002", "inline": ""},
			{"case_id": "003", "staging_path": "inputs/003.in"}
		]
	}`)

	p, err := contract.ParseBatchRunPayload(raw)
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if p.Language != contract.LangCPP17 {
		t.Fatalf("language = %q, want cpp17", p.Language)
	}
	if !p.StopOnFirstFailure {
		t.Fatalf("expected stop_on_first_failure=true")
	}
	if len(p.Inputs) != 3 {
		t.Fatalf("len(inputs) = %d, want 3", len(p.Inputs))
	}
	if p.Inputs[0].Inline == nil || *p.Inputs[0].Inline != "1 2\n" {
		t.Fatalf("inputs[0].inline = %v, want %q", p.Inputs[0].Inline, "1 2\n")
	}
	if p.Inputs[1].Inline == nil || *p.Inputs[1].Inline != "" {
		t.Fatalf("inputs[1].inline = %v, want empty non-nil string", p.Inputs[1].Inline)
	}
	if p.Inputs[2].Inline != nil || p.Inputs[2].StagingPath == nil || *p.Inputs[2].StagingPath != "inputs/003.in" {
		t.Fatalf("inputs[2] = %+v, want staging_path inputs/003.in", p.Inputs[2])
	}
}

func TestCaseResult_JSONSerialization_BatchRunVsSubmission(t *testing.T) {
	// Submission case result leaves batch_run-only pointer fields nil so JSON stays clean.
	subRaw, err := json.Marshal(contract.CaseResult{
		CaseID:     "001",
		SubtaskID:  "s1",
		Verdict:    contract.VerdictAC,
		TimeMS:     10,
		MemoryKB:   1024,
		ScoreRatio: 1.0,
	})
	if err != nil {
		t.Fatalf("marshal submission CaseResult: %v", err)
	}
	var subMap map[string]any
	if err := json.Unmarshal(subRaw, &subMap); err != nil {
		t.Fatalf("unmarshal submission CaseResult: %v", err)
	}
	for _, forbidden := range []string{"stderr", "stderr_truncated", "exit_code", "output_path", "sha256"} {
		if _, exists := subMap[forbidden]; exists {
			t.Fatalf("submission CaseResult unexpectedly emitted %q in JSON: %s", forbidden, string(subRaw))
		}
	}

	// batch_run case result explicitly sets stderr & stderr_truncated (even empty/false).
	emptyStderr := ""
	notTruncated := false
	exitZero := 0
	batchRaw, err := json.Marshal(contract.CaseResult{
		CaseID:          "001",
		Verdict:         contract.VerdictAC,
		TimeMS:          12,
		MemoryKB:        2048,
		ExitCode:        &exitZero,
		Stdout:          "ok\n",
		Stderr:          &emptyStderr,
		StderrTruncated: &notTruncated,
	})
	if err != nil {
		t.Fatalf("marshal batch_run CaseResult: %v", err)
	}
	var batchMap map[string]any
	if err := json.Unmarshal(batchRaw, &batchMap); err != nil {
		t.Fatalf("unmarshal batch_run CaseResult: %v", err)
	}
	if v, ok := batchMap["stderr"]; !ok || v != "" {
		t.Fatalf("batch_run CaseResult missing explicit stderr: %s", string(batchRaw))
	}
	if v, ok := batchMap["stderr_truncated"]; !ok || v != false {
		t.Fatalf("batch_run CaseResult missing explicit stderr_truncated=false: %s", string(batchRaw))
	}
}

func TestParseBatchRunPayload_Invalid(t *testing.T) {
	tests := []struct {
		name string
		raw  string
	}{
		{name: "empty", raw: ""},
		{name: "null", raw: "null"},
		{name: "bad json", raw: "{bad"},
		{
			name: "invalid language",
			raw:  `{"language":"rust","source_code":"fn main(){}","time_limit_ms":1000,"memory_limit_kb":65536,"inputs":[{"case_id":"1","inline":""}]}`,
		},
		{
			name: "missing source_code",
			raw:  `{"language":"cpp17","time_limit_ms":1000,"memory_limit_kb":65536,"inputs":[{"case_id":"1","inline":""}]}`,
		},
		{
			name: "null source_code",
			raw:  `{"language":"cpp17","source_code":null,"time_limit_ms":1000,"memory_limit_kb":65536,"inputs":[{"case_id":"1","inline":""}]}`,
		},
		{
			name: "empty source_code",
			raw:  `{"language":"cpp17","source_code":"","time_limit_ms":1000,"memory_limit_kb":65536,"inputs":[{"case_id":"1","inline":""}]}`,
		},
		{
			name: "whitespace source_code",
			raw:  `{"language":"cpp17","source_code":"   \n\t ","time_limit_ms":1000,"memory_limit_kb":65536,"inputs":[{"case_id":"1","inline":""}]}`,
		},
		{
			name: "source exceeds 128 KiB",
			raw:  `{"language":"cpp17","source_code":"` + strings.Repeat("a", contract.MaxSourceCodeBytes+1) + `","time_limit_ms":1000,"memory_limit_kb":65536,"inputs":[{"case_id":"1","inline":""}]}`,
		},
		{
			name: "zero time limit",
			raw:  `{"language":"cpp17","source_code":"int main(){}","time_limit_ms":0,"memory_limit_kb":65536,"inputs":[{"case_id":"1","inline":""}]}`,
		},
		{
			name: "negative memory limit",
			raw:  `{"language":"cpp17","source_code":"int main(){}","time_limit_ms":1000,"memory_limit_kb":-1,"inputs":[{"case_id":"1","inline":""}]}`,
		},
		{
			name: "empty inputs",
			raw:  `{"language":"cpp17","source_code":"int main(){}","time_limit_ms":1000,"memory_limit_kb":65536,"inputs":[]}`,
		},
		{
			name: "missing inputs",
			raw:  `{"language":"cpp17","source_code":"int main(){}","time_limit_ms":1000,"memory_limit_kb":65536}`,
		},
		{
			name: "neither inline nor staging_path",
			raw:  `{"language":"cpp17","source_code":"int main(){}","time_limit_ms":1000,"memory_limit_kb":65536,"inputs":[{"case_id":"1"}]}`,
		},
		{
			name: "inline null without staging_path",
			raw:  `{"language":"cpp17","source_code":"int main(){}","time_limit_ms":1000,"memory_limit_kb":65536,"inputs":[{"case_id":"1","inline":null}]}`,
		},
		{
			name: "both inline and staging_path set",
			raw:  `{"language":"cpp17","source_code":"int main(){}","time_limit_ms":1000,"memory_limit_kb":65536,"inputs":[{"case_id":"1","inline":"abc","staging_path":"in/1.in"}]}`,
		},
		{
			name: "empty inline and staging_path both set",
			raw:  `{"language":"cpp17","source_code":"int main(){}","time_limit_ms":1000,"memory_limit_kb":65536,"inputs":[{"case_id":"1","inline":"","staging_path":"in/1.in"}]}`,
		},
		{
			name: "inline and empty staging_path both set",
			raw:  `{"language":"cpp17","source_code":"int main(){}","time_limit_ms":1000,"memory_limit_kb":65536,"inputs":[{"case_id":"1","inline":"abc","staging_path":""}]}`,
		},
		{
			name: "empty inline and empty staging_path both set",
			raw:  `{"language":"cpp17","source_code":"int main(){}","time_limit_ms":1000,"memory_limit_kb":65536,"inputs":[{"case_id":"1","inline":"","staging_path":""}]}`,
		},
		{
			name: "empty staging_path",
			raw:  `{"language":"cpp17","source_code":"int main(){}","time_limit_ms":1000,"memory_limit_kb":65536,"inputs":[{"case_id":"1","staging_path":""}]}`,
		},
		{
			name: "staging_path null without inline",
			raw:  `{"language":"cpp17","source_code":"int main(){}","time_limit_ms":1000,"memory_limit_kb":65536,"inputs":[{"case_id":"1","staging_path":null}]}`,
		},
		{
			name: "blank staging_path",
			raw:  `{"language":"cpp17","source_code":"int main(){}","time_limit_ms":1000,"memory_limit_kb":65536,"inputs":[{"case_id":"1","staging_path":"   "}]}`,
		},
		{
			name: "duplicate case_id",
			raw:  `{"language":"cpp17","source_code":"int main(){}","time_limit_ms":1000,"memory_limit_kb":65536,"inputs":[{"case_id":"001","inline":"a"},{"case_id":"001","inline":"b"}]}`,
		},
		{
			name: "empty case_id",
			raw:  `{"language":"cpp17","source_code":"int main(){}","time_limit_ms":1000,"memory_limit_kb":65536,"inputs":[{"case_id":"","inline":"a"}]}`,
		},
		{
			name: "case_id with slash",
			raw:  `{"language":"cpp17","source_code":"int main(){}","time_limit_ms":1000,"memory_limit_kb":65536,"inputs":[{"case_id":"sub/001","inline":"a"}]}`,
		},
		{
			name: "case_id with backslash",
			raw:  `{"language":"cpp17","source_code":"int main(){}","time_limit_ms":1000,"memory_limit_kb":65536,"inputs":[{"case_id":"sub\\001","inline":"a"}]}`,
		},
		{
			name: "case_id with dotdot",
			raw:  `{"language":"cpp17","source_code":"int main(){}","time_limit_ms":1000,"memory_limit_kb":65536,"inputs":[{"case_id":"..","inline":"a"}]}`,
		},
		{
			name: "case_id containing dotdot",
			raw:  `{"language":"cpp17","source_code":"int main(){}","time_limit_ms":1000,"memory_limit_kb":65536,"inputs":[{"case_id":"a..b","inline":"a"}]}`,
		},
		{
			name: "case_id with null byte",
			raw:  `{"language":"cpp17","source_code":"int main(){}","time_limit_ms":1000,"memory_limit_kb":65536,"inputs":[{"case_id":"001\u0000x","inline":"a"}]}`,
		},
		{
			name: "case_id with dot",
			raw:  `{"language":"cpp17","source_code":"int main(){}","time_limit_ms":1000,"memory_limit_kb":65536,"inputs":[{"case_id":".","inline":"a"}]}`,
		},
	}

	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			if _, err := contract.ParseBatchRunPayload(json.RawMessage(tc.raw)); err == nil {
				t.Fatalf("expected error for %s, got nil", tc.name)
			}
		})
	}
}
