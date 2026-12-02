package executor

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"math"
	"time"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/checker"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/lang"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/sandbox"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/store"
)

const submissionStderrPipeMax = 1 << 20 // 1 MiB for runtime MLE detection without charging user cgroup

type checkerModeSupporter interface {
	Supports(contract.CheckerMode) bool
}

type SubmissionExecutor struct {
	sandbox sandbox.SandboxRunner
	langs   *lang.Registry
	store   store.TestCaseStore
	checker checker.Checker
	logger  *slog.Logger
	hooks   Hooks
}

func NewSubmissionExecutor(
	sb sandbox.SandboxRunner,
	langs *lang.Registry,
	tcStore store.TestCaseStore,
	chk checker.Checker,
	logger *slog.Logger,
) *SubmissionExecutor {
	if logger == nil {
		logger = slog.Default()
	}
	return &SubmissionExecutor{
		sandbox: sb,
		langs:   langs,
		store:   tcStore,
		checker: chk,
		logger:  logger,
		hooks:   NopHooks{},
	}
}

func (e *SubmissionExecutor) WithHooks(h Hooks) *SubmissionExecutor {
	if h == nil {
		e.hooks = NopHooks{}
	} else {
		e.hooks = h
	}
	return e
}

func (e *SubmissionExecutor) Execute(ctx context.Context, env contract.JobEnvelope, emit EventSink) (Outcome, error) {
	seq := 0
	emitNext := func(ev contract.ResultEvent) error {
		seq++
		ev.SchemaVersion = contract.SchemaVersionV1
		ev.JobID = env.JobID
		ev.Seq = seq
		return emit(ctx, ev)
	}
	emitSE := func(
		langID contract.LanguageID,
		errMsg string,
		compile *contract.CompileResult,
		summary *contract.JobSummary,
		cases []contract.CaseResult,
	) (Outcome, error) {
		ev := contract.ResultEvent{
			EventType: contract.EventTypeFinished,
			IsFinal:   true,
			Verdict:   contract.VerdictSE,
			Error:     errMsg,
			Compile:   compile,
			Summary:   summary,
			Cases:     cases,
		}
		if err := emitNext(ev); err != nil {
			return Outcome{Verdict: contract.VerdictSE, Language: langID}, err
		}
		return Outcome{Verdict: contract.VerdictSE, Language: langID}, nil
	}

	payload, err := contract.ParseSubmissionPayload(env.Payload)
	if err != nil {
		return emitSE("", err.Error(), nil, nil, nil)
	}

	profile, ok := e.langs.Lookup(payload.Language)
	if !ok {
		return emitSE(payload.Language, fmt.Sprintf("unsupported language %q", payload.Language), nil, nil, nil)
	}

	if payload.TimeLimitMS > math.MaxInt64/int64(time.Millisecond) ||
		uint64(payload.MemoryLimitKB) > math.MaxUint64/1024 {
		return emitSE(payload.Language, "resource limit out of range", nil, nil, nil)
	}

	if e.store == nil || e.checker == nil {
		return emitSE(payload.Language, "submission executor not fully configured", nil, nil, nil)
	}

	bundle, err := e.store.LoadBundle(ctx, payload.TestBundle)
	if err != nil {
		if errors.Is(ctx.Err(), context.Canceled) {
			return Outcome{Verdict: contract.VerdictSE, Language: payload.Language}, ctx.Err()
		}
		if errors.Is(ctx.Err(), context.DeadlineExceeded) {
			return emitSE(payload.Language, "submission exceeded hard timeout while loading test bundle", nil, nil, nil)
		}
		return emitSE(payload.Language, fmt.Sprintf("load test bundle: %v", err), nil, nil, nil)
	}

	checkerSpec, err := resolveCheckerSpec(payload.Checker, bundle.Checker)
	if err != nil {
		return emitSE(payload.Language, err.Error(), nil, nil, nil)
	}
	if checkerSpec.Mode == contract.CheckerModeCustomSPJ && bundle.SPJSourcePath == "" {
		return emitSE(payload.Language, "custom_spj requires spj_source in test bundle", nil, nil, nil)
	}
	if supporter, ok := e.checker.(checkerModeSupporter); ok && !supporter.Supports(checkerSpec.Mode) {
		return emitSE(payload.Language, fmt.Sprintf("unsupported checker mode %q", checkerSpec.Mode), nil, nil, nil)
	}

	if err := emitNext(contract.ResultEvent{
		EventType: contract.EventTypeCompiling,
		IsFinal:   false,
	}); err != nil {
		return Outcome{Verdict: contract.VerdictSE, Language: payload.Language}, err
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
	e.hooks.OnCompileCompleted(contract.JobTypeSubmission, payload.Language, compileDur)
	if err != nil {
		if errors.Is(ctx.Err(), context.Canceled) {
			return Outcome{Verdict: contract.VerdictSE, Language: payload.Language}, err
		}
		if errors.Is(ctx.Err(), context.DeadlineExceeded) {
			return emitSE(payload.Language, "submission exceeded hard timeout during compilation", nil, nil, nil)
		}
		return emitSE(payload.Language, fmt.Sprintf("sandbox compile error: %v", err), nil, nil, nil)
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
		msg := "sandbox internal error during compilation"
		if compileRes.Error != "" {
			msg = fmt.Sprintf("%s: %s", msg, compileRes.Error)
		}
		return emitSE(payload.Language, msg, nil, nil, nil)
	}

	if compileRes.Status != sandbox.StatusAccepted {
		if cleanupBin != nil {
			cleanupBin()
		}
		ceMsg := buildCompileErrorMessage(compileRes)
		ceMsg, _ = contract.TruncateUTF8(ceMsg, contract.MaxCompileMessageBytes)
		rawZero := 0.0
		maxScore := BundleMaxScore(bundle)
		ev := contract.ResultEvent{
			EventType: contract.EventTypeFinished,
			IsFinal:   true,
			Verdict:   contract.VerdictCE,
			Compile:   &contract.CompileResult{OK: false, Message: ceMsg, TimeMS: compileMS},
			Summary: &contract.JobSummary{
				TimeMS:   0,
				MemoryKB: 0,
				RawScore: &rawZero,
				MaxScore: &maxScore,
			},
		}
		if err := emitNext(ev); err != nil {
			return Outcome{Verdict: contract.VerdictCE, Language: payload.Language}, err
		}
		return Outcome{Verdict: contract.VerdictCE, Language: payload.Language}, nil
	}

	if profile.Compile.ArtifactFilename != "" && binID == "" {
		return emitSE(payload.Language, "sandbox did not return compiled artifact fileId", nil, nil, nil)
	}

	compileResult := &contract.CompileResult{
		OK:      true,
		Message: "",
		TimeMS:  compileMS,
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

	results := make([]contract.CaseResult, 0, len(bundle.Cases))
	var seErrMsg string

	for _, tc := range bundle.Cases {
		if ctx.Err() != nil {
			if cleanupBin != nil {
				cleanupBin()
			}
			if errors.Is(ctx.Err(), context.Canceled) {
				return Outcome{Verdict: contract.VerdictSE, Language: payload.Language}, ctx.Err()
			}
			_, partialSummary := AggregateSubmission(bundle, results)
			return emitSE(payload.Language, "submission exceeded hard timeout", compileResult, &partialSummary, results)
		}

		caseRes, fatalErr, ctxErr := e.runCase(ctx, profile, runSpec, copyIn, bundle, tc, checkerSpec)
		if ctxErr != nil {
			if cleanupBin != nil {
				cleanupBin()
			}
			if errors.Is(ctx.Err(), context.Canceled) {
				return Outcome{Verdict: contract.VerdictSE, Language: payload.Language}, ctxErr
			}
			_, partialSummary := AggregateSubmission(bundle, results)
			return emitSE(payload.Language, "submission exceeded hard timeout", compileResult, &partialSummary, results)
		}

		results = append(results, caseRes)
		e.hooks.OnCaseCompleted(contract.JobTypeSubmission, payload.Language, caseRes.Verdict)
		caseCopy := caseRes
		if err := emitNext(contract.ResultEvent{
			EventType: contract.EventTypeTestcaseProgress,
			IsFinal:   false,
			Case:      &caseCopy,
		}); err != nil {
			return Outcome{Verdict: contract.VerdictSE, Language: payload.Language}, err
		}

		if fatalErr != "" {
			seErrMsg = fatalErr
			break
		}
		if caseRes.Verdict == contract.VerdictSE && seErrMsg == "" {
			if caseRes.CheckerMessage != "" {
				seErrMsg = caseRes.CheckerMessage
			} else {
				seErrMsg = fmt.Sprintf("system error on test case %s", tc.CaseID)
			}
		}
		if payload.StopOnFirstFailure && caseRes.Verdict != contract.VerdictAC {
			break
		}
	}

	if cleanupBin != nil {
		cleanupBin()
	}

	verdict, summary := AggregateSubmission(bundle, results)
	if seErrMsg != "" {
		verdict = contract.VerdictSE
	}

	ev := contract.ResultEvent{
		EventType: contract.EventTypeFinished,
		IsFinal:   true,
		Verdict:   verdict,
		Error:     seErrMsg,
		Compile:   compileResult,
		Summary:   &summary,
		Cases:     results,
	}
	if err := emitNext(ev); err != nil {
		return Outcome{Verdict: verdict, Language: payload.Language}, err
	}
	return Outcome{Verdict: verdict, Language: payload.Language}, nil
}

func (e *SubmissionExecutor) runCase(
	ctx context.Context,
	profile lang.Profile,
	runSpec lang.RunSpec,
	copyIn map[string]sandbox.FileInput,
	bundle *store.TestBundle,
	tc store.TestCase,
	checkerSpec contract.CheckerSpec,
) (contract.CaseResult, string, error) {
	runReq := sandbox.RunRequest{
		Args:               runSpec.Args,
		Env:                runSpec.Env,
		Stdin:              sandbox.FileInput{LocalPath: tc.InputPath},
		StdoutMaxBytes:     contract.MaxOutputLimitBytes,
		StderrMaxBytes:     submissionStderrPipeMax,
		EnforceStdoutLimit: true,
		CPULimit:           runSpec.CPULimit,
		WallLimit:          runSpec.WallLimit,
		MemoryLimitBytes:   runSpec.MemoryLimitBytes,
		ExtraMemoryBytes:   runSpec.ExtraMemoryBytes,
		StackLimitBytes:    runSpec.StackLimitBytes,
		ProcLimit:          runSpec.ProcLimit,
		CopyIn:             copyIn,
	}

	runRes, err := e.sandbox.Exec(ctx, runReq)
	if err != nil {
		if ctx.Err() != nil {
			return contract.CaseResult{}, "", err
		}
		msg := fmt.Sprintf("sandbox run error on case %s: %v", tc.CaseID, err)
		chkMsg, _ := contract.TruncateUTF8(msg, contract.MaxCheckerMessageBytes)
		return contract.CaseResult{
			CaseID:         tc.CaseID,
			SubtaskID:      tc.SubtaskID,
			Verdict:        contract.VerdictSE,
			ScoreRatio:     0.0,
			CheckerMessage: chkMsg,
		}, msg, nil
	}

	caseRes := contract.CaseResult{
		CaseID:    tc.CaseID,
		SubtaskID: tc.SubtaskID,
		TimeMS:    runRes.CPUTime.Milliseconds(),
		MemoryKB:  int64(runRes.MemoryBytes / 1024),
	}

	if runRes.Status == sandbox.StatusInternalError || runRes.Status == sandbox.StatusFileError {
		msg := fmt.Sprintf("sandbox %s on case %s", runRes.Status, tc.CaseID)
		if runRes.Error != "" {
			msg = fmt.Sprintf("%s: %s", msg, runRes.Error)
		}
		chkMsg, _ := contract.TruncateUTF8(msg, contract.MaxCheckerMessageBytes)
		caseRes.Verdict = contract.VerdictSE
		caseRes.CheckerMessage = chkMsg
		return caseRes, msg, nil
	}

	rawStderr := string(runRes.Files["stderr"])
	runtimeMLE := profile.IsRuntimeMLE != nil && profile.IsRuntimeMLE(rawStderr)

	switch runRes.Status {
	case sandbox.StatusMemoryLimitExceeded:
		caseRes.Verdict = contract.VerdictMLE
		return caseRes, "", nil
	case sandbox.StatusAccepted,
		sandbox.StatusTimeLimitExceeded,
		sandbox.StatusOutputLimitExceeded,
		sandbox.StatusNonZeroExit,
		sandbox.StatusSignalled,
		sandbox.StatusDangerousSyscall:
		if runtimeMLE {
			caseRes.Verdict = contract.VerdictMLE
			return caseRes, "", nil
		}
	default:
		msg := fmt.Sprintf("unexpected sandbox status %q on case %s", runRes.Status, tc.CaseID)
		chkMsg, _ := contract.TruncateUTF8(msg, contract.MaxCheckerMessageBytes)
		caseRes.Verdict = contract.VerdictSE
		caseRes.CheckerMessage = chkMsg
		return caseRes, msg, nil
	}

	if runRes.Status != sandbox.StatusDangerousSyscall &&
		hasCollectSizeExceeded(runRes.FileErrors, "stdout") {
		caseRes.Verdict = contract.VerdictOLE
		return caseRes, "", nil
	}

	switch runRes.Status {
	case sandbox.StatusOutputLimitExceeded:
		if !hasCollectSizeExceeded(runRes.FileErrors, "stderr") {
			caseRes.Verdict = contract.VerdictOLE
			return caseRes, "", nil
		}
		if normalizeExitCode(runRes.Status, runRes.ExitStatus) != 0 {
			caseRes.Verdict = contract.VerdictRE
			return caseRes, "", nil
		}
	case sandbox.StatusTimeLimitExceeded:
		caseRes.Verdict = contract.VerdictTLE
		return caseRes, "", nil
	case sandbox.StatusNonZeroExit, sandbox.StatusSignalled, sandbox.StatusDangerousSyscall:
		caseRes.Verdict = contract.VerdictRE
		return caseRes, "", nil
	case sandbox.StatusAccepted:
	}

	chkRes, chkErr := e.checker.Check(ctx, checker.CheckRequest{
		BundleID:      bundle.BundleID,
		BundleVersion: bundle.Version,
		Spec:          checkerSpec,
		InputPath:     tc.InputPath,
		ExpectedPath:  tc.OutputPath,
		ActualOutput:  runRes.Files["stdout"],
		SPJSourcePath: bundle.SPJSourcePath,
	})
	if chkErr != nil {
		if ctx.Err() != nil {
			return contract.CaseResult{}, "", chkErr
		}
		msg := fmt.Sprintf("checker error on case %s: %v", tc.CaseID, chkErr)
		chkMsg, _ := contract.TruncateUTF8(msg, contract.MaxCheckerMessageBytes)
		caseRes.Verdict = contract.VerdictSE
		caseRes.CheckerMessage = chkMsg
		return caseRes, msg, nil
	}

	caseRes.Verdict = chkRes.Verdict
	caseRes.ScoreRatio = clampScoreRatio(chkRes.ScoreRatio)
	if chkRes.Message != "" {
		caseRes.CheckerMessage, _ = contract.TruncateUTF8(chkRes.Message, contract.MaxCheckerMessageBytes)
	}
	return caseRes, "", nil
}

func (e *SubmissionExecutor) deleteCachedFile(jobID, fileID string) {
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

func resolveCheckerSpec(override, manifest *contract.CheckerSpec) (contract.CheckerSpec, error) {
	var spec contract.CheckerSpec
	switch {
	case override != nil:
		spec = *override
	case manifest != nil:
		spec = *manifest
		if spec.Mode == "" {
			spec.Mode = contract.CheckerModeStandard
		}
	default:
		spec = contract.CheckerSpec{Mode: contract.CheckerModeStandard}
	}

	if !spec.Mode.Valid() {
		return contract.CheckerSpec{}, fmt.Errorf("invalid checker mode %q", spec.Mode)
	}
	if spec.Mode == contract.CheckerModeFloatTolerance {
		if math.IsNaN(spec.Eps) || math.IsInf(spec.Eps, 0) || spec.Eps <= 0 {
			return contract.CheckerSpec{}, fmt.Errorf("float_tolerance requires finite eps > 0 (got %v)", spec.Eps)
		}
	}
	return spec, nil
}
