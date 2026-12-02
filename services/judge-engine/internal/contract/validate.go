package contract

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
)

type ReplyMeta struct {
	JobID    string
	CallerID string
	JobType  JobType
	Language LanguageID
	ReplyTo  string
}

func ParseJobEnvelope(raw []byte) (JobEnvelope, error) {
	if len(bytes.TrimSpace(raw)) == 0 {
		return JobEnvelope{}, errors.New("empty job envelope")
	}

	var env JobEnvelope
	if err := json.Unmarshal(raw, &env); err != nil {
		return JobEnvelope{}, fmt.Errorf("invalid job envelope JSON: %w", err)
	}

	if env.SchemaVersion != SchemaVersionV1 {
		return JobEnvelope{}, fmt.Errorf("unsupported schema_version %q (want %q)", env.SchemaVersion, SchemaVersionV1)
	}
	if env.ContentType != "" && env.ContentType != ContentTypeJSON {
		return JobEnvelope{}, fmt.Errorf("unsupported content_type %q", env.ContentType)
	}
	env.JobID = strings.TrimSpace(env.JobID)
	if env.JobID == "" {
		return JobEnvelope{}, errors.New("missing required field job_id")
	}
	if !env.JobType.Valid() {
		return JobEnvelope{}, fmt.Errorf("invalid job_type %q", env.JobType)
	}
	if env.Priority != "" && !env.Priority.Valid() {
		return JobEnvelope{}, fmt.Errorf("invalid priority %q", env.Priority)
	}
	env.ReplyTo = strings.TrimSpace(env.ReplyTo)
	if env.ReplyTo == "" {
		return JobEnvelope{}, errors.New("missing required field reply_to")
	}
	trimmedPayload := bytes.TrimSpace(env.Payload)
	if len(trimmedPayload) == 0 || bytes.Equal(trimmedPayload, []byte("null")) {
		return JobEnvelope{}, errors.New("missing required field payload")
	}

	return env, nil
}

// ExtractReplyMeta performs best-effort extraction of routing metadata from a
// raw envelope so malformed jobs can still receive a terminal SE notification
// whenever reply_to is parseable.
func ExtractReplyMeta(raw []byte) ReplyMeta {
	var fields map[string]json.RawMessage
	if err := json.Unmarshal(raw, &fields); err != nil {
		return ReplyMeta{}
	}

	var meta ReplyMeta
	var s string
	if v, ok := fields["job_id"]; ok && json.Unmarshal(v, &s) == nil {
		meta.JobID = strings.TrimSpace(s)
	}
	s = ""
	if v, ok := fields["caller_id"]; ok && json.Unmarshal(v, &s) == nil {
		meta.CallerID = strings.TrimSpace(s)
	}
	s = ""
	if v, ok := fields["job_type"]; ok && json.Unmarshal(v, &s) == nil {
		meta.JobType = JobType(strings.TrimSpace(s))
	}
	s = ""
	if v, ok := fields["reply_to"]; ok && json.Unmarshal(v, &s) == nil {
		meta.ReplyTo = strings.TrimSpace(s)
	}
	if v, ok := fields["payload"]; ok {
		var payloadMeta struct {
			Language string `json:"language"`
		}
		if json.Unmarshal(v, &payloadMeta) == nil {
			langID := LanguageID(strings.TrimSpace(payloadMeta.Language))
			if langID.Valid() {
				meta.Language = langID
			}
		}
	}
	return meta
}

func ParseCustomRunPayload(raw json.RawMessage) (CustomRunPayload, error) {
	trimmed := bytes.TrimSpace(raw)
	if len(trimmed) == 0 || bytes.Equal(trimmed, []byte("null")) {
		return CustomRunPayload{}, errors.New("empty custom_run payload")
	}

	var p CustomRunPayload
	if err := json.Unmarshal(trimmed, &p); err != nil {
		return CustomRunPayload{}, fmt.Errorf("invalid custom_run payload JSON: %w", err)
	}

	if !p.Language.Valid() {
		return CustomRunPayload{}, fmt.Errorf("invalid language %q", p.Language)
	}
	if len(p.SourceCode) > MaxSourceCodeBytes {
		return CustomRunPayload{}, fmt.Errorf("source_code exceeds limit (%d > %d bytes)", len(p.SourceCode), MaxSourceCodeBytes)
	}
	if len(p.Stdin) > MaxCustomRunStdinBytes {
		return CustomRunPayload{}, fmt.Errorf("stdin exceeds limit (%d > %d bytes)", len(p.Stdin), MaxCustomRunStdinBytes)
	}
	if p.TimeLimitMS <= 0 {
		return CustomRunPayload{}, fmt.Errorf("time_limit_ms must be > 0 (got %d)", p.TimeLimitMS)
	}
	if p.MemoryLimitKB <= 0 {
		return CustomRunPayload{}, fmt.Errorf("memory_limit_kb must be > 0 (got %d)", p.MemoryLimitKB)
	}

	return p, nil
}
