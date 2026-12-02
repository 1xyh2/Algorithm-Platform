package executor

import (
	"context"
	"fmt"
	"log/slog"
	"math"
	"strings"
	"time"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/lang"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/sandbox"
)

const (
	compilePipeMaxBytes    = 1 << 20 // 1 MiB raw compiler pipe buffer before 16 KiB UTF-8 truncation
	customRunStdoutPipeMax = 4 << 20 // 4 MiB raw stdout buffer before 64 KiB UTF-8 truncation
	customRunStderrPipeMax = 1 << 20 // 1 MiB raw stderr buffer before 16 KiB UTF-8 truncation
	fileCleanupTimeout     = 5 * time.Second
)

type CustomRunExecutor struct {
	sandbox sandbox.SandboxRunner
	langs   *lang.Registry
	logger  *slog.Logger
	hooks   Hooks
}

func NewCustomRunExecutor(sb sandbox.SandboxRunner, langs *lang.Registry, logger *slog.Logger) *CustomRunExecutor {
	if logger == nil {
		logger = slog.Default()
	}
	return &CustomRunExecutor{
		sandbox: sb,
		langs:   langs,
		logger:  logger,
		hooks:   NopHooks{},
	}
}

func (e *CustomRunExecutor) WithHooks(h Hooks) *CustomRunExecutor {
	if h == nil {
		e.hooks = NopHooks{}
	} else {
		e.hooks = h
	}
	return e
}

func (e *CustomRunExecutor) Execute(ctx context.Context, env contract.JobEnvelope, emit EventSink) (Outcome, error) {
	payload, err := contract.ParseCustomRunPayload(env.Payload)
	if err != nil {
		if emitErr := emit(ctx, contract.NewSystemErrorEvent(env.JobID, err.Error())); emitErr != nil {
			return Outcome{Verdict: contract.VerdictSE}, emitErr
		}
		return Outcome{Verdict: contract.VerdictSE}, nil
	}

	profile, ok := e.langs.Lookup(payload.Language)
	if !ok {
		msg := fmt.Sprintf("unsupported language %q", payload.Language)
		if emitErr := emit(ctx, contract.NewSystemErrorEvent(env.JobID, msg)); emitErr != nil {
			return Outcome{Verdict: contract.VerdictSE, Language: payload.Language}, emitErr
		}
		return Outcome{Verdict: contract.VerdictSE, Language: payload.Language}, nil
	}

	if payload.TimeLimitMS > math.MaxInt64/int64(time.Millisecond) ||
		uint64(payload.MemoryLimitKB) > math.MaxUint64/1024 {
		msg := "resource limit out of range"
		if emitErr := emit(ctx, contract.NewSystemErrorEvent(env.JobID, msg)); emitErr != nil {
			return Outcome{Verdict: contract.VerdictSE, Language: payload.Language}, emitErr
		}
		return Outcome{Verdict: contract.VerdictSE, Language: payload.Language}, nil
	}

	compileReq := sandbox.RunRequest{
		Args:             profile.Compile.Args,
		Env:              profile.Compile.Env,
		StdoutMaxBytes:   compilePipeMaxBytes,
		StderrMaxBytes:   compilePipeMaxBytes,
		CPULimit:         profile.Compile.CPULimit,
		WallLimit:        profile.Compile.WallLimit,
		MemoryLimitBytes: profile.Compile.MemoryLimitBytes,
		ProcLimit:        profile.Compile.ProcLimit,
		CopyIn: map[string]sandbox.FileInput{
			profile.Compile.SourceFilename: {Content: []byte(payload.SourceCode)},
		},
		CopyOutMaxBytes: profile.Compile.ArtifactMaxBytes,
	}
	if profile.Compile.ArtifactFilename != "" {
		compileReq.CopyOutCached = []sandbox.CopyOutSpec{{Name: profile.Compile.ArtifactFilename}}
	}

	compileStart := time.Now()
	compileRes, err := e.sandbox.Exec(ctx, compileReq)
	compileDur := compileRes.WallTime
	if err != nil || compileDur <= 0 {
		compileDur = time.Since(compileStart)
	}
	e.hooks.OnCompileCompleted(contract.JobTypeCustomRun, payload.Language, compileDur)
	if err != nil {
		if ctx.Err() != nil {
			return Outcome{Verdict: contract.VerdictSE, Language: payload.Language}, err
		}
		if emitErr := emit(ctx, contract.NewSystemErrorEvent(env.JobID, fmt.Sprintf("sandbox compile error: %v", err))); emitErr != nil {
			return Outcome{Verdict: contract.VerdictSE, Language: payload.Language}, emitErr
		}
		return Outcome{Verdict: contract.VerdictSE, Language: payload.Language}, nil
	}

	var binID string
	if profile.Compile.ArtifactFilename != "" {
		binID = compileRes.FileIDs[profile.Compile.ArtifactFilename]
	}
	var cleanupBin func()
	if len(compileRes.FileIDs) > 0 {
		fileIDs := make([]string, 0, len(compileRes.FileIDs))
		for _, fid := range compileRes.FileIDs {
			if fid != "" {
				fileIDs = append(fileIDs, fid)
			}
		}
		if len(fileIDs) > 0 {
			cleaned := false
			cleanupBin = func() {
				if cleaned {
					return
				}
				cleaned = true
				for _, fid := range fileIDs {
					e.deleteCachedFile(env.JobID, fid)
				}
			}
			defer cleanupBin()
		}
	}

	compileMS := compileDur.Milliseconds()

	if compileRes.Status == sandbox.StatusInternalError {
		msg := "sandbox internal error during compilation"
		if compileRes.Error != "" {
			msg = fmt.Sprintf("%s: %s", msg, compileRes.Error)
		}
		if emitErr := emit(ctx, contract.NewSystemErrorEvent(env.JobID, msg)); emitErr != nil {
			return Outcome{Verdict: contract.VerdictSE, Language: payload.Language}, emitErr
		}
		return Outcome{Verdict: contract.VerdictSE, Language: payload.Language}, nil
	}

	if compileRes.Status != sandbox.StatusAccepted {
		ceMsg := buildCompileErrorMessage(compileRes)
		ceMsg, _ = contract.TruncateUTF8(ceMsg, contract.MaxCompileMessageBytes)
		ev := buildCustomRunEvent(
			env.JobID,
			contract.VerdictCE,
			&contract.CompileResult{OK: false, Message: ceMsg, TimeMS: compileMS},
			&contract.JobSummary{TimeMS: 0, MemoryKB: 0},
			0, "", false, "", false,
		)
		if emitErr := emit(ctx, ev); emitErr != nil {
			return Outcome{Verdict: contract.VerdictCE, Language: payload.Language}, emitErr
		}
		return Outcome{Verdict: contract.VerdictCE, Language: payload.Language}, nil
	}

	if profile.Compile.ArtifactFilename != "" && binID == "" {
		msg := "sandbox did not return compiled artifact fileId"
		if emitErr := emit(ctx, contract.NewSystemErrorEvent(env.JobID, msg)); emitErr != nil {
			return Outcome{Verdict: contract.VerdictSE, Language: payload.Language}, emitErr
		}
		return Outcome{Verdict: contract.VerdictSE, Language: payload.Language}, nil
	}

	cpuLimit := time.Duration(payload.TimeLimitMS) * time.Millisecond
	memBytes := uint64(payload.MemoryLimitKB) * 1024
	runSpec := profile.BuildRun(cpuLimit, memBytes)

	copyIn := make(map[string]sandbox.FileInput, 1)
	if runSpec.CopyInBinaryName != "" {
		copyIn[runSpec.CopyInBinaryName] = sandbox.FileInput{CachedFileID: binID}
	} else if runSpec.CopyInSourceName != "" {
		copyIn[runSpec.CopyInSourceName] = sandbox.FileInput{Content: []byte(payload.SourceCode)}
	}

	runReq := sandbox.RunRequest{
		Args:             runSpec.Args,
		Env:              runSpec.Env,
		Stdin:            sandbox.FileInput{Content: []byte(payload.Stdin)},
		StdoutMaxBytes:   customRunStdoutPipeMax,
		StderrMaxBytes:   customRunStderrPipeMax,
		CPULimit:         runSpec.CPULimit,
		WallLimit:        runSpec.WallLimit,
		MemoryLimitBytes: runSpec.MemoryLimitBytes,
		ExtraMemoryBytes: runSpec.ExtraMemoryBytes,
		StackLimitBytes:  runSpec.StackLimitBytes,
		ProcLimit:        runSpec.ProcLimit,
		CopyIn:           copyIn,
	}

	runRes, err := e.sandbox.Exec(ctx, runReq)
	if cleanupBin != nil {
		cleanupBin()
	}
	if err != nil {
		if ctx.Err() != nil {
			return Outcome{Verdict: contract.VerdictSE, Language: payload.Language}, err
		}
		e.hooks.OnCaseCompleted(contract.JobTypeCustomRun, payload.Language, contract.VerdictSE)
		if emitErr := emit(ctx, contract.NewSystemErrorEvent(env.JobID, fmt.Sprintf("sandbox run error: %v", err))); emitErr != nil {
			return Outcome{Verdict: contract.VerdictSE, Language: payload.Language}, emitErr
		}
		return Outcome{Verdict: contract.VerdictSE, Language: payload.Language}, nil
	}

	rawStdout := string(runRes.Files["stdout"])
	rawStderr := string(runRes.Files["stderr"])

	stdout, outTrunc := contract.TruncateUTF8(rawStdout, contract.MaxCustomRunStdoutBytes)
	stderr, errTrunc := contract.TruncateUTF8(rawStderr, contract.MaxCustomRunStderrBytes)
	stdoutTruncated := outTrunc || hasCollectSizeExceeded(runRes.FileErrors, "stdout")
	stderrTruncated := errTrunc || hasCollectSizeExceeded(runRes.FileErrors, "stderr")

	exitCode := normalizeExitCode(runRes.Status, runRes.ExitStatus)
	verdict := mapCustomRunVerdict(profile, runRes, rawStderr, exitCode)
	e.hooks.OnCaseCompleted(contract.JobTypeCustomRun, payload.Language, verdict)

	ev := buildCustomRunEvent(
		env.JobID,
		verdict,
		&contract.CompileResult{OK: true, Message: "", TimeMS: compileMS},
		&contract.JobSummary{
			TimeMS:   runRes.CPUTime.Milliseconds(),
			MemoryKB: int64(runRes.MemoryBytes / 1024),
		},
		exitCode,
		stdout,
		stdoutTruncated,
		stderr,
		stderrTruncated,
	)
	if verdict == contract.VerdictSE && runRes.Error != "" {
		ev.Error = runRes.Error
	}

	if emitErr := emit(ctx, ev); emitErr != nil {
		return Outcome{Verdict: verdict, Language: payload.Language}, emitErr
	}
	return Outcome{Verdict: verdict, Language: payload.Language}, nil
}

func (e *CustomRunExecutor) deleteCachedFile(jobID, fileID string) {
	cleanupCtx, cancel := context.WithTimeout(context.Background(), fileCleanupTimeout)
	defer cancel()
	if err := e.sandbox.FileDelete(cleanupCtx, fileID); err != nil {
		e.logger.Warn("failed to delete cached sandbox file",
			"job_id", jobID,
			"file_id", fileID,
			"error", err.Error(),
		)
	}
}

func buildCustomRunEvent(
	jobID string,
	verdict contract.Verdict,
	compile *contract.CompileResult,
	summary *contract.JobSummary,
	exitCode int,
	stdout string,
	stdoutTruncated bool,
	stderr string,
	stderrTruncated bool,
) contract.ResultEvent {
	return contract.ResultEvent{
		SchemaVersion:   contract.SchemaVersionV1,
		JobID:           jobID,
		Seq:             1,
		EventType:       contract.EventTypeFinished,
		IsFinal:         true,
		Verdict:         verdict,
		Compile:         compile,
		Summary:         summary,
		ExitCode:        &exitCode,
		Stdout:          &stdout,
		StdoutTruncated: &stdoutTruncated,
		Stderr:          &stderr,
		StderrTruncated: &stderrTruncated,
	}
}

func buildCompileErrorMessage(res sandbox.RunResult) string {
	stderr := string(res.Files["stderr"])
	if strings.TrimSpace(stderr) != "" {
		return stderr
	}
	stdout := string(res.Files["stdout"])
	if strings.TrimSpace(stdout) != "" {
		return stdout
	}
	switch res.Status {
	case sandbox.StatusTimeLimitExceeded:
		return "compilation time limit exceeded"
	case sandbox.StatusMemoryLimitExceeded:
		return "compilation memory limit exceeded"
	case sandbox.StatusOutputLimitExceeded:
		return "compilation output or artifact size limit exceeded"
	case sandbox.StatusFileError:
		return "compilation artifact could not be produced"
	default:
		if res.Error != "" {
			return res.Error
		}
		return fmt.Sprintf("compilation failed (%s, exit %d)", res.Status, res.ExitStatus)
	}
}

func normalizeExitCode(status sandbox.Status, rawExit int) int {
	if status == sandbox.StatusSignalled && rawExit > 0 && rawExit < 128 {
		return 128 + rawExit
	}
	return rawExit
}

func mapCustomRunVerdict(profile lang.Profile, res sandbox.RunResult, rawStderr string, exitCode int) contract.Verdict {
	switch res.Status {
	case sandbox.StatusMemoryLimitExceeded:
		return contract.VerdictMLE
	case sandbox.StatusAccepted,
		sandbox.StatusTimeLimitExceeded,
		sandbox.StatusOutputLimitExceeded,
		sandbox.StatusNonZeroExit,
		sandbox.StatusSignalled,
		sandbox.StatusDangerousSyscall:
		if profile.IsRuntimeMLE != nil && profile.IsRuntimeMLE(rawStderr) {
			return contract.VerdictMLE
		}
	default:
		return contract.VerdictSE
	}

	switch res.Status {
	case sandbox.StatusAccepted:
		return contract.VerdictAC
	case sandbox.StatusTimeLimitExceeded:
		return contract.VerdictTLE
	case sandbox.StatusOutputLimitExceeded:
		if hasCollectSizeExceeded(res.FileErrors, "stdout") || hasCollectSizeExceeded(res.FileErrors, "stderr") {
			if exitCode == 0 {
				return contract.VerdictAC
			}
			return contract.VerdictRE
		}
		return contract.VerdictOLE
	case sandbox.StatusNonZeroExit, sandbox.StatusSignalled, sandbox.StatusDangerousSyscall:
		return contract.VerdictRE
	default:
		return contract.VerdictSE
	}
}

func hasCollectSizeExceeded(errs []sandbox.FileError, name string) bool {
	for _, fe := range errs {
		if fe.Name == name && strings.Contains(fe.Type, "CollectSizeExceeded") {
			return true
		}
	}
	return false
}
