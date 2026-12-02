package contract_test

import (
	"encoding/json"
	"strings"
	"testing"
	"time"
	"unicode/utf8"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
)

func TestParseJobEnvelope_Valid(t *testing.T) {
	raw := []byte(`{
		"schema_version": "1.0",
		"content_type": "application/json",
		"job_id": "01JTEST001",
		"caller_id": "test-caller",
		"job_type": "custom_run",
		"priority": "high",
		"reply_to": "judge:results:test-caller",
		"created_at": "2026-12-02T00:00:00Z",
		"payload": {"language":"cpp17"}
	}`)

	env, err := contract.ParseJobEnvelope(raw)
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if env.JobID != "01JTEST001" {
		t.Fatalf("job_id = %q, want 01JTEST001", env.JobID)
	}
	if env.JobType != contract.JobTypeCustomRun {
		t.Fatalf("job_type = %q, want custom_run", env.JobType)
	}
	if env.Priority != contract.PriorityHigh {
		t.Fatalf("priority = %q, want high", env.Priority)
	}
	if env.ReplyTo != "judge:results:test-caller" {
		t.Fatalf("reply_to = %q, want judge:results:test-caller", env.ReplyTo)
	}
}

func TestParseJobEnvelope_InvalidCases(t *testing.T) {
	tests := []struct {
		name string
		raw  string
	}{
		{name: "empty", raw: ""},
		{name: "bad json", raw: "{not-json"},
		{name: "wrong schema version", raw: `{"schema_version":"2.0","job_id":"j1","job_type":"custom_run","reply_to":"r1","payload":{}}`},
		{name: "missing schema version", raw: `{"job_id":"j1","job_type":"custom_run","reply_to":"r1","payload":{}}`},
		{name: "bad content type", raw: `{"schema_version":"1.0","content_type":"text/plain","job_id":"j1","job_type":"custom_run","reply_to":"r1","payload":{}}`},
		{name: "missing job_id", raw: `{"schema_version":"1.0","job_type":"custom_run","reply_to":"r1","payload":{}}`},
		{name: "invalid job_type", raw: `{"schema_version":"1.0","job_id":"j1","job_type":"interactive","reply_to":"r1","payload":{}}`},
		{name: "invalid priority", raw: `{"schema_version":"1.0","job_id":"j1","job_type":"custom_run","priority":"urgent","reply_to":"r1","payload":{}}`},
		{name: "missing reply_to", raw: `{"schema_version":"1.0","job_id":"j1","job_type":"custom_run","payload":{}}`},
		{name: "null payload", raw: `{"schema_version":"1.0","job_id":"j1","job_type":"custom_run","reply_to":"r1","payload":null}`},
		{name: "missing payload", raw: `{"schema_version":"1.0","job_id":"j1","job_type":"custom_run","reply_to":"r1"}`},
	}

	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			if _, err := contract.ParseJobEnvelope([]byte(tc.raw)); err == nil {
				t.Fatalf("expected error for %s, got nil", tc.name)
			}
		})
	}
}

func TestExtractReplyMeta(t *testing.T) {
	raw := []byte(`{"schema_version":"9.9","job_id":"j-bad-1","caller_id":"c1","job_type":"bogus","reply_to":"judge:results:c1","payload":123}`)
	meta := contract.ExtractReplyMeta(raw)
	if meta.JobID != "j-bad-1" || meta.CallerID != "c1" || meta.ReplyTo != "judge:results:c1" {
		t.Fatalf("unexpected reply meta: %+v", meta)
	}

	empty := contract.ExtractReplyMeta([]byte("not json"))
	if empty.JobID != "" || empty.ReplyTo != "" {
		t.Fatalf("expected empty reply meta for non-JSON, got %+v", empty)
	}
}

func TestParseCustomRunPayload_Validation(t *testing.T) {
	validJSON, err := json.Marshal(contract.CustomRunPayload{
		Language:      contract.LangCPP20,
		SourceCode:    strings.Repeat("a", contract.MaxSourceCodeBytes),
		TimeLimitMS:   1000,
		MemoryLimitKB: 65536,
		Stdin:         strings.Repeat("b", contract.MaxCustomRunStdinBytes),
	})
	if err != nil {
		t.Fatalf("marshal valid payload: %v", err)
	}
	if _, err := contract.ParseCustomRunPayload(validJSON); err != nil {
		t.Fatalf("expected boundary payload to pass, got: %v", err)
	}

	tests := []struct {
		name    string
		payload contract.CustomRunPayload
	}{
		{
			name: "invalid language",
			payload: contract.CustomRunPayload{
				Language: "rust", SourceCode: "int main(){}", TimeLimitMS: 1000, MemoryLimitKB: 65536,
			},
		},
		{
			name: "source exceeds 128 KiB",
			payload: contract.CustomRunPayload{
				Language: contract.LangCPP17, SourceCode: strings.Repeat("a", contract.MaxSourceCodeBytes+1), TimeLimitMS: 1000, MemoryLimitKB: 65536,
			},
		},
		{
			name: "stdin exceeds 1 MiB",
			payload: contract.CustomRunPayload{
				Language: contract.LangCPP17, SourceCode: "int main(){}", TimeLimitMS: 1000, MemoryLimitKB: 65536,
				Stdin: strings.Repeat("x", contract.MaxCustomRunStdinBytes+1),
			},
		},
		{
			name: "zero time limit",
			payload: contract.CustomRunPayload{
				Language: contract.LangCPP17, SourceCode: "int main(){}", TimeLimitMS: 0, MemoryLimitKB: 65536,
			},
		},
		{
			name: "negative memory limit",
			payload: contract.CustomRunPayload{
				Language: contract.LangCPP17, SourceCode: "int main(){}", TimeLimitMS: 1000, MemoryLimitKB: -1,
			},
		},
	}

	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			raw, _ := json.Marshal(tc.payload)
			if _, err := contract.ParseCustomRunPayload(raw); err == nil {
				t.Fatalf("expected validation error for %s, got nil", tc.name)
			}
		})
	}
}

func TestTruncateUTF8(t *testing.T) {
	tests := []struct {
		name      string
		input     string
		maxBytes  int
		want      string
		wantTrunc bool
	}{
		{name: "no truncation needed", input: "hello世界", maxBytes: 100, want: "hello世界", wantTrunc: false},
		{name: "exact boundary", input: "a中", maxBytes: 4, want: "a中", wantTrunc: false},
		{name: "cut before 3-byte rune completes", input: "a中b", maxBytes: 3, want: "a", wantTrunc: true},
		{name: "cut on second byte of 3-byte rune", input: "a中b", maxBytes: 2, want: "a", wantTrunc: true},
		{name: "cut cleanly after 3-byte rune", input: "a中b", maxBytes: 4, want: "a中", wantTrunc: true},
		{name: "cut inside 4-byte emoji", input: "😀😀", maxBytes: 5, want: "😀", wantTrunc: true},
		{name: "cut below single 4-byte emoji", input: "😀", maxBytes: 3, want: "", wantTrunc: true},
		{name: "zero max bytes", input: "abc", maxBytes: 0, want: "", wantTrunc: true},
		{name: "zero max bytes empty", input: "", maxBytes: 0, want: "", wantTrunc: false},
		{name: "explicit replacement rune not split", input: "abc\ufffddef", maxBytes: 4, want: "abc", wantTrunc: true},
	}

	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			got, trunc := contract.TruncateUTF8(tc.input, tc.maxBytes)
			if got != tc.want || trunc != tc.wantTrunc {
				t.Fatalf("TruncateUTF8(%q, %d) = (%q, %v), want (%q, %v)",
					tc.input, tc.maxBytes, got, trunc, tc.want, tc.wantTrunc)
			}
			if len(got) > tc.maxBytes && tc.maxBytes >= 0 {
				t.Fatalf("result length %d exceeds maxBytes %d", len(got), tc.maxBytes)
			}
			if utf8.ValidString(tc.input) && !utf8.ValidString(got) {
				t.Fatalf("result is not valid UTF-8: %q", got)
			}
		})
	}

	// Exhaustive sweep across every cut point of a mixed 1/2/3/4-byte UTF-8 string.
	mixed := "Aé中😀Bñ文🚀!"
	for limit := 0; limit <= len(mixed)+2; limit++ {
		got, trunc := contract.TruncateUTF8(mixed, limit)
		if len(got) > limit {
			t.Fatalf("limit=%d: len(got)=%d > limit", limit, len(got))
		}
		if !utf8.ValidString(got) {
			t.Fatalf("limit=%d: invalid UTF-8 result %x", limit, got)
		}
		wantTrunc := limit < len(mixed)
		if trunc != wantTrunc {
			t.Fatalf("limit=%d: trunc=%v, want %v", limit, trunc, wantTrunc)
		}
	}
}

func TestTruncateUTF8_InvalidUTF8SanitizedBeforeTruncation(t *testing.T) {
	cases := []struct {
		name     string
		input    string
		maxBytes int
		wantTr   bool
	}{
		{
			name:     "64KiB of 0xff exceeds 64KiB after U+FFFD expansion",
			input:    strings.Repeat("\xff", contract.MaxCustomRunStdoutBytes),
			maxBytes: contract.MaxCustomRunStdoutBytes,
			wantTr:   true,
		},
		{
			name:     "16KiB of 0xff exceeds 16KiB after U+FFFD expansion",
			input:    strings.Repeat("\xff", contract.MaxCustomRunStderrBytes),
			maxBytes: contract.MaxCustomRunStderrBytes,
			wantTr:   true,
		},
		{
			name:     "small invalid byte fits after U+FFFD replacement",
			input:    "ok\xff!",
			maxBytes: 10,
			wantTr:   false,
		},
		{
			name:     "invalid byte dropped when U+FFFD would exceed maxBytes",
			input:    "abc\xff",
			maxBytes: 5,
			wantTr:   true,
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			out, trunc := contract.TruncateUTF8(tc.input, tc.maxBytes)
			if trunc != tc.wantTr {
				t.Fatalf("truncated = %v, want %v", trunc, tc.wantTr)
			}
			if len(out) > tc.maxBytes {
				t.Fatalf("len(out) = %d > maxBytes %d", len(out), tc.maxBytes)
			}
			if !utf8.ValidString(out) {
				t.Fatalf("out is not valid UTF-8")
			}

			rawJSON, err := json.Marshal(out)
			if err != nil {
				t.Fatalf("json.Marshal failed: %v", err)
			}
			var decoded string
			if err := json.Unmarshal(rawJSON, &decoded); err != nil {
				t.Fatalf("json.Unmarshal failed: %v", err)
			}
			if len(decoded) > tc.maxBytes {
				t.Fatalf("JSON-decoded len = %d > maxBytes %d", len(decoded), tc.maxBytes)
			}
			if decoded != out {
				t.Fatalf("JSON round-trip altered sanitized output: len(decoded)=%d len(out)=%d", len(decoded), len(out))
			}
		})
	}
}

func TestComputeRunWallLimit(t *testing.T) {
	tests := []struct {
		cpu  time.Duration
		want time.Duration
	}{
		{cpu: 0, want: 2 * time.Second},
		{cpu: 500 * time.Millisecond, want: 2500 * time.Millisecond},
		{cpu: 1 * time.Second, want: 3 * time.Second},
		{cpu: 2 * time.Second, want: 4 * time.Second},
		{cpu: 5 * time.Second, want: 10 * time.Second},
		{cpu: 15 * time.Second, want: 30 * time.Second},
		{cpu: 20 * time.Second, want: 30 * time.Second},
	}

	for _, tc := range tests {
		if got := contract.ComputeRunWallLimit(tc.cpu); got != tc.want {
			t.Fatalf("ComputeRunWallLimit(%s) = %s, want %s", tc.cpu, got, tc.want)
		}
	}
}
