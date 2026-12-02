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
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/staging"
)

const (
	batchRunStdoutPipeMax = contract.MaxOutputLimitBytes // 64 MiB OLE cap
	batchRunStderrPipeMax = 1 << 20                      // 1 MiB raw stderr buffer before 16 KiB UTF-8 truncation
)

type BatchRunExecutor struct {
	sandbox sandbox.SandboxRunner
	langs   *lang.Registry
	staging *staging.Store
	logger  *slog.Logger
	hooks   Hooks
}

func NewBatchRunExecutor(sb sandbox.SandboxRunner, langs *lang.Registry, st *staging.Store, logger *slog.Logger) *BatchRunExecutor {
	if logger == nil {
		logger = slog.Default()
	}
	return &BatchRunExecutor{
		sandbox: sb,
		langs:   langs,
		staging: st,
		logger:  logger,
		hooks:   NopHooks{},
	}
}

func (e *BatchRunExecutor) WithHooks(h Hooks) *BatchRunExecutor {
	if h == nil {
		e.hooks = NopHooks{}
	} else {
		e.hooks = h
	}
	return e
}

func (e *BatchRunExecutor) Execute(ctx context.Context, env contract.JobEnvelope, emit EventSink) (Outcome, error) {
	payload, err := contract.ParseBatchRunPayload(env.Payload)
	if err != nil {
		return e.emitSystemError(ctx, env.JobID, "", err.Error(), emit)
	}

	profile, ok := e.langs.Lookup(payload.Language)
	if !ok {
		return e.emitSystemError(ctx, env.JobID, payload.Language, fmt.Sprintf("unsupported language %q", payload.Language), emit)
	}

	if payload.TimeLimitMS > math.MaxInt64/int64(time.Millisecond) ||
		uint64(payload.MemoryLimitKB) > math.MaxUint64/1024 {
		return e.emitSystemError(ctx, env.JobID, payload.Language, "resource limit out of range", emit)
	}

	if e.staging == nil {
		return e.emitSystemError(ctx, env.JobID, payload.Language, "staging store is not configured", emit)
	}

	outAbsDir, outRelDir, err := e.staging.ResolveOutputDir(env.JobID, payload.OutputDir)
	if err != nil {
		return e.emitSystemError(ctx, env.JobID, payload.Language, fmt.Sprintf("invalid output_dir: %v", err), emit)
	}
	for _, item := range payload.Inputs {
		if item.Inline == nil {
			if _, err := e.staging.ResolveInputPath(*item.StagingPath); err != nil {
				return e.emitSystemError(ctx, env.JobID, payload.Language, fmt.Sprintf("invalid staging_path for case %q: %v", item.CaseID, err), emit)
			}
		}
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
	e.hooks.OnCompileCompleted(contract.JobTypeBatchRun, payload.Language, compileDur)
	if err != nil {
		if ctx.Err() != nil {
			return Outcome{Verdict: contract.VerdictSE, Language: payload.Language}, err
		}
		return e.emitSystemError(ctx, env.JobID, payload.Language, fmt.Sprintf("sandbox compile error: %v", err), emit)
	}

	var binID string
	var cleanupBin func()
	if profile.Compile.ArtifactFilename != "" {
		binID = compileRes.FileIDs[profile.Compile.ArtifactFilename]
		if binID != "" {
			cleaned := false
			cleanupBin = func() {
				if cleaned {
					return
				}
				cleaned = true
				e.deleteCachedFile(env.JobID, binID)
			}
			defer cleanupBin()
		}
	}

	compileMS := compileDur.Milliseconds()

	if compileRes.Status == sandbox.StatusInternalError {
		if cleanupBin != nil {
			cleanupBin()
		}
		msg := "sandbox internal error during compilation"
		if compileRes.Error != "" {
			msg = fmt.Sprintf("%s: %s", msg, compileRes.Error)
		}
		return e.emitSystemError(ctx, env.JobID, payload.Language, msg, emit)
	}

	if compileRes.Status != sandbox.StatusAccepted {
		if cleanupBin != nil {
			cleanupBin()
		}
		ceMsg := buildCompileErrorMessage(compileRes)
		ceMsg, _ = contract.TruncateUTF8(ceMsg, contract.MaxCompileMessageBytes)
		ev := contract.ResultEvent{
			SchemaVersion: contract.SchemaVersionV1,
			JobID:         env.JobID,
			Seq:           1,
			EventType:     contract.EventTypeFinished,
			IsFinal:       true,
			Verdict:       contract.VerdictCE,
			Compile:       &contract.CompileResult{OK: false, Message: ceMsg, TimeMS: compileMS},
			Summary:       &contract.JobSummary{TimeMS: 0, MemoryKB: 0},
		}
		if emitErr := emit(ctx, ev); emitErr != nil {
			return Outcome{Verdict: contract.VerdictCE, Language: payload.Language}, emitErr
		}
		return Outcome{Verdict: contract.VerdictCE, Language: payload.Language}, nil
	}

	if profile.Compile.ArtifactFilename != "" && binID == "" {
		return e.emitSystemError(ctx, env.JobID, payload.Language, "sandbox did not return compiled artifact fileId", emit)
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

	writeAllOutputs := strings.TrimSpace(payload.OutputDir) != ""
	cases := make([]contract.CaseResult, 0, len(payload.Inputs))
	overallVerdict := contract.VerdictAC
	var maxTimeMS int64
	var maxMemoryKB int64
	var seErr string

	for _, item := range payload.Inputs {
		if ctx.Err() != nil {
			return Outcome{Verdict: contract.VerdictSE, Language: payload.Language}, ctx.Err()
		}

		var stdinBytes []byte
		if item.Inline != nil {
			stdinBytes = []byte(*item.Inline)
		} else {
			data, readErr := e.staging.ReadInputFile(*item.StagingPath, contract.MaxOutputLimitBytes)
			if readErr != nil {
				if cleanupBin != nil {
					cleanupBin()
				}
				return e.emitSystemError(ctx, env.JobID, payload.Language, fmt.Sprintf("read staging input for case %q: %v", item.CaseID, readErr), emit)
			}
			stdinBytes = data
		}

		runReq := sandbox.RunRequest{
			Args:               runSpec.Args,
			Env:                runSpec.Env,
			Stdin:              sandbox.FileInput{Content: stdinBytes},
			StdoutMaxBytes:     batchRunStdoutPipeMax,
			StderrMaxBytes:     batchRunStderrPipeMax,
			EnforceStdoutLimit: true,
			CPULimit:           runSpec.CPULimit,
			WallLimit:          runSpec.WallLimit,
			MemoryLimitBytes:   runSpec.MemoryLimitBytes,
			ExtraMemoryBytes:   runSpec.ExtraMemoryBytes,
			StackLimitBytes:    runSpec.StackLimitBytes,
			ProcLimit:          runSpec.ProcLimit,
			CopyIn:             copyIn,
		}

		runRes, runErr := e.sandbox.Exec(ctx, runReq)
		if runErr != nil {
			if cleanupBin != nil {
				cleanupBin()
			}
			if ctx.Err() != nil {
				return Outcome{Verdict: contract.VerdictSE, Language: payload.Language}, runErr
			}
			e.hooks.OnCaseCompleted(contract.JobTypeBatchRun, payload.Language, contract.VerdictSE)
			return e.emitSystemError(ctx, env.JobID, payload.Language, fmt.Sprintf("sandbox run error for case %q: %v", item.CaseID, runErr), emit)
		}

		rawStdout := runRes.Files["stdout"]
		rawStderr := string(runRes.Files["stderr"])

		stderrStr, errTrunc := contract.TruncateUTF8(rawStderr, contract.MaxCustomRunStderrBytes)
		stderrTruncated := errTrunc || hasCollectSizeExceeded(runRes.FileErrors, "stderr")

		exitCode := normalizeExitCode(runRes.Status, runRes.ExitStatus)
		caseVerdict := mapBatchRunVerdict(profile, runRes, rawStdout, rawStderr, exitCode)
		e.hooks.OnCaseCompleted(contract.JobTypeBatchRun, payload.Language, caseVerdict)

		timeMS := runRes.CPUTime.Milliseconds()
		memKB := int64(runRes.MemoryBytes / 1024)
		if timeMS > maxTimeMS {
			maxTimeMS = timeMS
		}
		if memKB > maxMemoryKB {
			maxMemoryKB = memKB
		}

		exitCopy := exitCode
		stderrCopy := stderrStr
		stderrTruncCopy := stderrTruncated
		cr := contract.CaseResult{
			CaseID:          item.CaseID,
			Verdict:         caseVerdict,
			TimeMS:          timeMS,
			MemoryKB:        memKB,
			ExitCode:        &exitCopy,
			Stderr:          &stderrCopy,
			StderrTruncated: &stderrTruncCopy,
		}

		if caseVerdict != contract.VerdictOLE && caseVerdict != contract.VerdictSE {
			if len(rawStdout) > contract.MaxBatchInlineStdoutBytes {
				relPath, sizeBytes, shaHex, writeErr := e.staging.WriteAtomic(outAbsDir, outRelDir, item.CaseID+".out", rawStdout)
				if writeErr != nil {
					if cleanupBin != nil {
						cleanupBin()
					}
					return e.emitSystemError(ctx, env.JobID, payload.Language, fmt.Sprintf("write staged output for case %q: %v", item.CaseID, writeErr), emit)
				}
				cr.OutputPath = relPath
				cr.SizeBytes = sizeBytes
				cr.SHA256 = shaHex
			} else {
				inlineOut, outTrunc := contract.TruncateUTF8(string(rawStdout), contract.MaxBatchInlineStdoutBytes)
				cr.Stdout = inlineOut
				cr.StdoutTruncated = outTrunc
				if writeAllOutputs && (caseVerdict == contract.VerdictAC || len(rawStdout) > 0) {
					relPath, sizeBytes, shaHex, writeErr := e.staging.WriteAtomic(outAbsDir, outRelDir, item.CaseID+".out", rawStdout)
					if writeErr != nil {
						if cleanupBin != nil {
							cleanupBin()
						}
						return e.emitSystemError(ctx, env.JobID, payload.Language, fmt.Sprintf("write staged output for case %q: %v", item.CaseID, writeErr), emit)
					}
					cr.OutputPath = relPath
					cr.SizeBytes = sizeBytes
					cr.SHA256 = shaHex
				}
			}
		}

		cases = append(cases, cr)

		if caseVerdict == contract.VerdictSE {
			overallVerdict = contract.VerdictSE
			if seErr == "" && runRes.Error != "" {
				seErr = runRes.Error
			}
		} else if caseVerdict != contract.VerdictAC && overallVerdict == contract.VerdictAC {
			overallVerdict = caseVerdict
		}

		if payload.StopOnFirstFailure && caseVerdict != contract.VerdictAC {
			break
		}
	}

	if cleanupBin != nil {
		cleanupBin()
	}

	ev := contract.ResultEvent{
		SchemaVersion: contract.SchemaVersionV1,
		JobID:         env.JobID,
		Seq:           1,
		EventType:     contract.EventTypeFinished,
		IsFinal:       true,
		Verdict:       overallVerdict,
		Compile:       &contract.CompileResult{OK: true, Message: "", TimeMS: compileMS},
		Summary:       &contract.JobSummary{TimeMS: maxTimeMS, MemoryKB: maxMemoryKB},
		Cases:         cases,
	}
	if overallVerdict == contract.VerdictSE && seErr != "" {
		ev.Error = seErr
	}

	if emitErr := emit(ctx, ev); emitErr != nil {
		return Outcome{Verdict: overallVerdict, Language: payload.Language}, emitErr
	}
	return Outcome{Verdict: overallVerdict, Language: payload.Language}, nil
}

func (e *BatchRunExecutor) emitSystemError(
	ctx context.Context,
	jobID string,
	language contract.LanguageID,
	msg string,
	emit EventSink,
) (Outcome, error) {
	if emitErr := emit(ctx, contract.NewSystemErrorEvent(jobID, msg)); emitErr != nil {
		return Outcome{Verdict: contract.VerdictSE, Language: language}, emitErr
	}
	return Outcome{Verdict: contract.VerdictSE, Language: language}, nil
}

func (e *BatchRunExecutor) deleteCachedFile(jobID, fileID string) {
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

func mapBatchRunVerdict(profile lang.Profile, res sandbox.RunResult, rawStdout []byte, rawStderr string, exitCode int) contract.Verdict {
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

	if res.Status != sandbox.StatusDangerousSyscall &&
		(len(rawStdout) > contract.MaxOutputLimitBytes || hasCollectSizeExceeded(res.FileErrors, "stdout")) {
		return contract.VerdictOLE
	}

	switch res.Status {
	case sandbox.StatusOutputLimitExceeded:
		if hasCollectSizeExceeded(res.FileErrors, "stderr") {
			if exitCode == 0 {
				return contract.VerdictAC
			}
			return contract.VerdictRE
		}
		return contract.VerdictOLE
	case sandbox.StatusTimeLimitExceeded:
		return contract.VerdictTLE
	case sandbox.StatusAccepted:
		return contract.VerdictAC
	case sandbox.StatusNonZeroExit, sandbox.StatusSignalled, sandbox.StatusDangerousSyscall:
		return contract.VerdictRE
	default:
		return contract.VerdictSE
	}
}
