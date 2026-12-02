package contract

import (
	"encoding/json"
	"time"
)

const (
	SchemaVersionV1 = "1.0"
	ContentTypeJSON = "application/json"

	MaxSourceCodeBytes        = 128 * 1024
	MaxCustomRunStdinBytes    = 1024 * 1024
	MaxCompileMessageBytes    = 16 * 1024
	MaxCustomRunStdoutBytes   = 64 * 1024
	MaxCustomRunStderrBytes   = 16 * 1024
	MaxCheckerMessageBytes    = 4 * 1024
	MaxBatchInlineStdoutBytes = 64 * 1024
	MaxOutputLimitBytes       = 64 * 1024 * 1024
	MaxCompileArtifactBytes   = 64 * 1024 * 1024

	MaxRunWallLimit = 30 * time.Second

	CustomRunHardTimeout  = 30 * time.Second
	SubmissionHardTimeout = 120 * time.Second
	BatchRunHardTimeout   = 300 * time.Second

	StreamJobsHigh       = "judge:jobs:high"
	StreamJobsNormal     = "judge:jobs:normal"
	StreamJobsLow        = "judge:jobs:low"
	StreamJobsDLQ        = "judge:jobs:dlq"
	ConsumerGroupWorkers = "judge-workers"
	ResultStreamMaxLen   = int64(50000)
)

type JobType string

const (
	JobTypeCustomRun  JobType = "custom_run"
	JobTypeSubmission JobType = "submission"
	JobTypeBatchRun   JobType = "batch_run"
)

func (j JobType) Valid() bool {
	switch j {
	case JobTypeCustomRun, JobTypeSubmission, JobTypeBatchRun:
		return true
	default:
		return false
	}
}

type Priority string

const (
	PriorityHigh   Priority = "high"
	PriorityNormal Priority = "normal"
	PriorityLow    Priority = "low"
)

func (p Priority) Valid() bool {
	switch p {
	case PriorityHigh, PriorityNormal, PriorityLow:
		return true
	default:
		return false
	}
}

type LanguageID string

const (
	LangCPP17   LanguageID = "cpp17"
	LangCPP20   LanguageID = "cpp20"
	LangPython3 LanguageID = "python3"
	LangJava21  LanguageID = "java21"
	LangGo      LanguageID = "go"
)

func (l LanguageID) Valid() bool {
	switch l {
	case LangCPP17, LangCPP20, LangPython3, LangJava21, LangGo:
		return true
	default:
		return false
	}
}

type Verdict string

const (
	VerdictAC  Verdict = "AC"
	VerdictWA  Verdict = "WA"
	VerdictTLE Verdict = "TLE"
	VerdictMLE Verdict = "MLE"
	VerdictRE  Verdict = "RE"
	VerdictCE  Verdict = "CE"
	VerdictOLE Verdict = "OLE"
	VerdictPE  Verdict = "PE"
	VerdictSE  Verdict = "SE"
)

func (v Verdict) Valid() bool {
	switch v {
	case VerdictAC, VerdictWA, VerdictTLE, VerdictMLE, VerdictRE, VerdictCE, VerdictOLE, VerdictPE, VerdictSE:
		return true
	default:
		return false
	}
}

type EventType string

const (
	EventTypeCompiling        EventType = "compiling"
	EventTypeTestcaseProgress EventType = "testcase_progress"
	EventTypeFinished         EventType = "finished"
)

func (e EventType) Valid() bool {
	switch e {
	case EventTypeCompiling, EventTypeTestcaseProgress, EventTypeFinished:
		return true
	default:
		return false
	}
}

type CheckerMode string

const (
	CheckerModeStandard       CheckerMode = "standard"
	CheckerModeFloatTolerance CheckerMode = "float_tolerance"
	CheckerModeCustomSPJ      CheckerMode = "custom_spj"
)

func (c CheckerMode) Valid() bool {
	switch c {
	case CheckerModeStandard, CheckerModeFloatTolerance, CheckerModeCustomSPJ:
		return true
	default:
		return false
	}
}

type JobEnvelope struct {
	SchemaVersion string          `json:"schema_version"`
	ContentType   string          `json:"content_type,omitempty"`
	JobID         string          `json:"job_id"`
	CallerID      string          `json:"caller_id,omitempty"`
	JobType       JobType         `json:"job_type"`
	Priority      Priority        `json:"priority,omitempty"`
	ReplyTo       string          `json:"reply_to"`
	CreatedAt     string          `json:"created_at,omitempty"`
	Payload       json.RawMessage `json:"payload"`
}

type CustomRunPayload struct {
	Language      LanguageID `json:"language"`
	SourceCode    string     `json:"source_code"`
	TimeLimitMS   int64      `json:"time_limit_ms"`
	MemoryLimitKB int64      `json:"memory_limit_kb"`
	Stdin         string     `json:"stdin"`
}

type TestBundleRef struct {
	BundleID string `json:"bundle_id"`
	Version  string `json:"version"`
}

type CheckerSpec struct {
	Mode      CheckerMode `json:"mode"`
	Eps       float64     `json:"eps,omitempty"`
	SPJSource string      `json:"spj_source,omitempty"`
}

type SubmissionPayload struct {
	Language           LanguageID    `json:"language"`
	SourceCode         string        `json:"source_code"`
	TimeLimitMS        int64         `json:"time_limit_ms"`
	MemoryLimitKB      int64         `json:"memory_limit_kb"`
	TestBundle         TestBundleRef `json:"test_bundle"`
	Checker            *CheckerSpec  `json:"checker,omitempty"`
	StopOnFirstFailure bool          `json:"stop_on_first_failure,omitempty"`
}

type BatchInputItem struct {
	CaseID      string  `json:"case_id"`
	Inline      *string `json:"inline,omitempty"`
	StagingPath string  `json:"staging_path,omitempty"`
}

type BatchRunPayload struct {
	Language           LanguageID       `json:"language"`
	SourceCode         string           `json:"source_code"`
	TimeLimitMS        int64            `json:"time_limit_ms"`
	MemoryLimitKB      int64            `json:"memory_limit_kb"`
	Inputs             []BatchInputItem `json:"inputs"`
	OutputDir          string           `json:"output_dir,omitempty"`
	StopOnFirstFailure bool             `json:"stop_on_first_failure,omitempty"`
}

type CompileResult struct {
	OK      bool   `json:"ok"`
	Message string `json:"message"`
	TimeMS  int64  `json:"time_ms"`
}

type JobSummary struct {
	TimeMS   int64    `json:"time_ms"`
	MemoryKB int64    `json:"memory_kb"`
	RawScore *float64 `json:"raw_score,omitempty"`
	MaxScore *float64 `json:"max_score,omitempty"`
}

type CaseResult struct {
	CaseID          string  `json:"case_id"`
	SubtaskID       string  `json:"subtask_id,omitempty"`
	Verdict         Verdict `json:"verdict"`
	TimeMS          int64   `json:"time_ms"`
	MemoryKB        int64   `json:"memory_kb"`
	ScoreRatio      float64 `json:"score_ratio,omitempty"`
	CheckerMessage  string  `json:"checker_message,omitempty"`
	ExitCode        *int    `json:"exit_code,omitempty"`
	Stdout          string  `json:"stdout,omitempty"`
	StdoutTruncated bool    `json:"stdout_truncated,omitempty"`
	OutputPath      string  `json:"output_path,omitempty"`
	SizeBytes       int64   `json:"size_bytes,omitempty"`
	SHA256          string  `json:"sha256,omitempty"`
	Stderr          string  `json:"stderr,omitempty"`
	StderrTruncated bool    `json:"stderr_truncated,omitempty"`
}

type ResultEvent struct {
	SchemaVersion   string         `json:"schema_version"`
	JobID           string         `json:"job_id"`
	Seq             int            `json:"seq"`
	EventType       EventType      `json:"event_type"`
	IsFinal         bool           `json:"is_final"`
	Verdict         Verdict        `json:"verdict,omitempty"`
	Error           string         `json:"error,omitempty"`
	Compile         *CompileResult `json:"compile,omitempty"`
	Summary         *JobSummary    `json:"summary,omitempty"`
	Case            *CaseResult    `json:"case,omitempty"`
	Cases           []CaseResult   `json:"cases,omitempty"`
	ExitCode        *int           `json:"exit_code,omitempty"`
	Stdout          *string        `json:"stdout,omitempty"`
	StdoutTruncated *bool          `json:"stdout_truncated,omitempty"`
	Stderr          *string        `json:"stderr,omitempty"`
	StderrTruncated *bool          `json:"stderr_truncated,omitempty"`
}

type LanguageInfo struct {
	ID                     LanguageID `json:"id"`
	Name                   string     `json:"name"`
	Compiler               string     `json:"compiler"`
	Runtime                string     `json:"runtime,omitempty"`
	SourceFile             string     `json:"source_file"`
	MaxSourceBytes         int        `json:"max_source_bytes"`
	CompileCPULimitMS      int64      `json:"compile_cpu_limit_ms"`
	CompileWallLimitMS     int64      `json:"compile_wall_limit_ms"`
	CompileMemoryLimitKB   int64      `json:"compile_memory_limit_kb"`
	CompileArtifactLimitKB int64      `json:"compile_artifact_limit_kb"`
	CompileMessageBytes    int        `json:"compile_message_limit_bytes"`
	CompilePidsLimit       uint64     `json:"compile_pids_limit"`
	RunPidsLimit           uint64     `json:"run_pids_limit"`
}
