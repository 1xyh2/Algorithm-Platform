package obs

import (
	"net/http"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
)

type LanguageLister interface {
	List() []contract.LanguageInfo
}

type LanguageGuardrails struct {
	MaxSourceBytes          int   `json:"max_source_bytes"`
	MaxStdinBytes           int   `json:"max_stdin_bytes"`
	MaxStdoutBytes          int   `json:"max_stdout_bytes"`
	MaxStderrBytes          int   `json:"max_stderr_bytes"`
	MaxCompileOutputBytes   int   `json:"max_compile_output_bytes"`
	MaxOutputLimitBytes     int   `json:"max_output_limit_bytes"`
	MaxCompileArtifactBytes int   `json:"max_compile_artifact_bytes"`
	MaxRunWallLimitMS       int64 `json:"max_run_wall_limit_ms"`
}

type LanguageDescriptor struct {
	contract.LanguageInfo
	MaxStdinBytes         int `json:"max_stdin_bytes"`
	MaxStdoutBytes        int `json:"max_stdout_bytes"`
	MaxStderrBytes        int `json:"max_stderr_bytes"`
	MaxCompileOutputBytes int `json:"max_compile_output_bytes"`
	MaxOutputLimitBytes   int `json:"max_output_limit_bytes"`
}

type LanguagesResponse struct {
	SchemaVersion string               `json:"schema_version"`
	Guardrails    LanguageGuardrails   `json:"guardrails"`
	Languages     []LanguageDescriptor `json:"languages"`
}

func NewLanguagesHandler(lister LanguageLister) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		var infos []contract.LanguageInfo
		if lister != nil {
			infos = lister.List()
		}
		langs := make([]LanguageDescriptor, 0, len(infos))
		for _, info := range infos {
			compileMsgLimit := info.CompileMessageBytes
			if compileMsgLimit <= 0 {
				compileMsgLimit = contract.MaxCompileMessageBytes
			}
			langs = append(langs, LanguageDescriptor{
				LanguageInfo:          info,
				MaxStdinBytes:         contract.MaxCustomRunStdinBytes,
				MaxStdoutBytes:        contract.MaxCustomRunStdoutBytes,
				MaxStderrBytes:        contract.MaxCustomRunStderrBytes,
				MaxCompileOutputBytes: compileMsgLimit,
				MaxOutputLimitBytes:   contract.MaxOutputLimitBytes,
			})
		}

		writeJSON(w, http.StatusOK, LanguagesResponse{
			SchemaVersion: contract.SchemaVersionV1,
			Guardrails: LanguageGuardrails{
				MaxSourceBytes:          contract.MaxSourceCodeBytes,
				MaxStdinBytes:           contract.MaxCustomRunStdinBytes,
				MaxStdoutBytes:          contract.MaxCustomRunStdoutBytes,
				MaxStderrBytes:          contract.MaxCustomRunStderrBytes,
				MaxCompileOutputBytes:   contract.MaxCompileMessageBytes,
				MaxOutputLimitBytes:     contract.MaxOutputLimitBytes,
				MaxCompileArtifactBytes: contract.MaxCompileArtifactBytes,
				MaxRunWallLimitMS:       contract.MaxRunWallLimit.Milliseconds(),
			},
			Languages: langs,
		})
	})
}
