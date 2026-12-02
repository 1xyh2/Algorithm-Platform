package spj

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"sync"
	"time"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/checker"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/sandbox"
)

const (
	DefaultCompileCPULimit      = 10 * time.Second
	DefaultCompileWallLimit     = 20 * time.Second
	DefaultCompileMemoryBytes   = 1024 << 20 // 1024 MiB
	DefaultCompileArtifactBytes = contract.MaxCompileArtifactBytes
	DefaultCompileProcLimit     = 32

	DefaultRunCPULimit         = 10 * time.Second
	DefaultRunWallLimit        = 20 * time.Second
	DefaultRunMemoryBytes      = 512 << 20 // 512 MiB
	DefaultRunExtraMemoryBytes = 1 << 20   // 1 MiB
	DefaultRunProcLimit        = 16

	compilePipeMaxBytes      = 1 << 20
	checkerPipeMaxBytes      = 1 << 20
	compileRPCGrace          = 10 * time.Second
	maxCompileErrDetailBytes = 3072
	orphanDeleteTimeout      = 5 * time.Second
)

// Hooks exposes optional callbacks for SPJ compiled binary cache observability.
type Hooks struct {
	OnCacheHit  func()
	OnCacheMiss func()
}

// Config overrides resource limits and observability hooks for the SPJ checker.
// Zero fields use the Spec 1 defaults.
type Config struct {
	CompileCPULimit      time.Duration
	CompileWallLimit     time.Duration
	CompileMemoryBytes   uint64
	CompileArtifactBytes uint64
	CompileProcLimit     uint64

	RunCPULimit         time.Duration
	RunWallLimit        time.Duration
	RunMemoryBytes      uint64
	RunExtraMemoryBytes uint64
	RunStackLimitBytes  uint64
	RunProcLimit        uint64

	Hooks Hooks
}

type cacheKey struct {
	bundleID string
	version  string
}

type inFlightCompile struct {
	done    chan struct{}
	cancel  context.CancelFunc
	waiters int
	fileID  string
	err     error
}

// Checker compiles and executes Testlib-compatible Special Judge binaries
// inside the sandbox, caching compiled fileIds by (bundle_id, version) with
// single-flight deduplication and transparent single-retry eviction recovery.
type Checker struct {
	sandbox sandbox.SandboxRunner
	cfg     Config

	mu       sync.Mutex
	cache    map[cacheKey]string
	inFlight map[cacheKey]*inFlightCompile
}

var _ checker.Checker = (*Checker)(nil)

func New(sb sandbox.SandboxRunner, cfg Config) *Checker {
	if cfg.CompileCPULimit <= 0 {
		cfg.CompileCPULimit = DefaultCompileCPULimit
	}
	if cfg.CompileWallLimit <= 0 {
		cfg.CompileWallLimit = DefaultCompileWallLimit
	}
	if cfg.CompileMemoryBytes == 0 {
		cfg.CompileMemoryBytes = DefaultCompileMemoryBytes
	}
	if cfg.CompileArtifactBytes == 0 {
		cfg.CompileArtifactBytes = DefaultCompileArtifactBytes
	}
	if cfg.CompileProcLimit == 0 {
		cfg.CompileProcLimit = DefaultCompileProcLimit
	}
	if cfg.RunCPULimit <= 0 {
		cfg.RunCPULimit = DefaultRunCPULimit
	}
	if cfg.RunWallLimit <= 0 {
		cfg.RunWallLimit = DefaultRunWallLimit
	}
	if cfg.RunMemoryBytes == 0 {
		cfg.RunMemoryBytes = DefaultRunMemoryBytes
	}
	if cfg.RunExtraMemoryBytes == 0 {
		cfg.RunExtraMemoryBytes = DefaultRunExtraMemoryBytes
	}
	if cfg.RunStackLimitBytes == 0 {
		cfg.RunStackLimitBytes = cfg.RunMemoryBytes
	}
	if cfg.RunProcLimit == 0 {
		cfg.RunProcLimit = DefaultRunProcLimit
	}

	return &Checker{
		sandbox:  sb,
		cfg:      cfg,
		cache:    make(map[cacheKey]string),
		inFlight: make(map[cacheKey]*inFlightCompile),
	}
}

func (c *Checker) Check(ctx context.Context, req checker.CheckRequest) (checker.CheckResult, error) {
	if err := ctx.Err(); err != nil {
		return checker.CheckResult{Verdict: contract.VerdictSE}, err
	}
	if c.sandbox == nil {
		return checker.CheckResult{Verdict: contract.VerdictSE}, errors.New("spj sandbox runner is not configured")
	}
	if req.BundleID == "" || req.BundleVersion == "" {
		return checker.CheckResult{Verdict: contract.VerdictSE}, errors.New("spj requires non-empty bundle_id and bundle_version")
	}
	if req.SPJSourcePath == "" {
		return checker.CheckResult{Verdict: contract.VerdictSE}, errors.New("spj requires non-empty spj_source path")
	}
	if req.InputPath == "" || req.ExpectedPath == "" {
		return checker.CheckResult{Verdict: contract.VerdictSE}, errors.New("spj requires non-empty input and expected paths")
	}

	key := cacheKey{bundleID: req.BundleID, version: req.BundleVersion}
	fileID, err := c.getOrCompile(ctx, key, req.SPJSourcePath)
	if err != nil {
		return checker.CheckResult{Verdict: contract.VerdictSE}, err
	}

	runRes, err := c.runChecker(ctx, fileID, req)
	if err != nil && errors.Is(err, sandbox.ErrCachedFileNotFound) {
		retryFileID, recompErr := c.invalidateAndRecompile(ctx, key, fileID, req.SPJSourcePath)
		if recompErr != nil {
			return checker.CheckResult{Verdict: contract.VerdictSE}, recompErr
		}
		runRes, err = c.runChecker(ctx, retryFileID, req)
		if err != nil && errors.Is(err, sandbox.ErrCachedFileNotFound) {
			c.invalidateIfMatch(key, retryFileID)
		}
	}
	if err != nil {
		return checker.CheckResult{Verdict: contract.VerdictSE}, err
	}

	return MapResult(runRes), nil
}

// Close releases all cached SPJ fileIds from the sandbox on graceful shutdown.
func (c *Checker) Close(ctx context.Context) {
	c.mu.Lock()
	fileIDs := make([]string, 0, len(c.cache))
	for _, fid := range c.cache {
		if fid != "" {
			fileIDs = append(fileIDs, fid)
		}
	}
	clear(c.cache)
	for key, call := range c.inFlight {
		delete(c.inFlight, key)
		call.cancel()
	}
	c.mu.Unlock()

	if c.sandbox == nil {
		return
	}
	for _, fid := range fileIDs {
		_ = c.sandbox.FileDelete(ctx, fid)
	}
}

func (c *Checker) getOrCompile(ctx context.Context, key cacheKey, sourcePath string) (string, error) {
	c.mu.Lock()
	if fid, ok := c.cache[key]; ok {
		c.mu.Unlock()
		c.notifyHit()
		return fid, nil
	}
	call := c.joinOrStartCompileLocked(key, sourcePath)
	c.mu.Unlock()
	c.notifyMiss()
	return c.waitCompile(ctx, key, call)
}

func (c *Checker) invalidateAndRecompile(ctx context.Context, key cacheKey, evictedFileID, sourcePath string) (string, error) {
	c.mu.Lock()
	if cur, ok := c.cache[key]; ok {
		if cur != evictedFileID {
			c.mu.Unlock()
			c.notifyHit()
			return cur, nil
		}
		delete(c.cache, key)
	}
	call := c.joinOrStartCompileLocked(key, sourcePath)
	c.mu.Unlock()
	c.notifyMiss()
	return c.waitCompile(ctx, key, call)
}

func (c *Checker) invalidateIfMatch(key cacheKey, fileID string) {
	c.mu.Lock()
	if cur, ok := c.cache[key]; ok && cur == fileID {
		delete(c.cache, key)
	}
	c.mu.Unlock()
}

func (c *Checker) joinOrStartCompileLocked(key cacheKey, sourcePath string) *inFlightCompile {
	if call, ok := c.inFlight[key]; ok {
		call.waiters++
		return call
	}

	compileCtx, cancel := context.WithTimeout(context.Background(), c.cfg.CompileWallLimit+compileRPCGrace)
	call := &inFlightCompile{
		done:    make(chan struct{}),
		cancel:  cancel,
		waiters: 1,
	}
	c.inFlight[key] = call

	go func() {
		fid, err := c.compileSPJ(compileCtx, sourcePath)
		cancel()

		var orphanFID string
		c.mu.Lock()
		active := c.inFlight[key] == call
		if active {
			delete(c.inFlight, key)
			if err == nil && fid != "" {
				if cur, exists := c.cache[key]; !exists {
					c.cache[key] = fid
					call.fileID = fid
				} else {
					orphanFID = fid
					call.fileID = cur
				}
			} else {
				call.err = err
			}
		} else {
			if err == nil && fid != "" {
				orphanFID = fid
			}
			if err == nil {
				err = context.Canceled
			}
			call.err = err
		}
		close(call.done)
		c.mu.Unlock()

		if orphanFID != "" {
			delCtx, delCancel := context.WithTimeout(context.Background(), orphanDeleteTimeout)
			_ = c.sandbox.FileDelete(delCtx, orphanFID)
			delCancel()
		}
	}()

	return call
}

func (c *Checker) waitCompile(ctx context.Context, key cacheKey, call *inFlightCompile) (string, error) {
	select {
	case <-call.done:
		return call.fileID, call.err
	case <-ctx.Done():
		c.mu.Lock()
		call.waiters--
		if call.waiters == 0 {
			if c.inFlight[key] == call {
				delete(c.inFlight, key)
			}
			call.cancel()
		}
		c.mu.Unlock()
		return "", ctx.Err()
	}
}

func (c *Checker) compileSPJ(ctx context.Context, sourcePath string) (string, error) {
	req := sandbox.RunRequest{
		Args:             []string{"/usr/bin/g++", "-O2", "-std=c++17", "-I/usr/local/include", "checker.cpp", "-o", "checker"},
		Env:              []string{"PATH=/usr/bin:/bin"},
		StdoutMaxBytes:   compilePipeMaxBytes,
		StderrMaxBytes:   compilePipeMaxBytes,
		CPULimit:         c.cfg.CompileCPULimit,
		WallLimit:        c.cfg.CompileWallLimit,
		MemoryLimitBytes: c.cfg.CompileMemoryBytes,
		ProcLimit:        c.cfg.CompileProcLimit,
		CopyIn: map[string]sandbox.FileInput{
			"checker.cpp": {LocalPath: sourcePath},
		},
		CopyOutCached:   []sandbox.CopyOutSpec{{Name: "checker"}},
		CopyOutMaxBytes: c.cfg.CompileArtifactBytes,
	}

	res, err := c.sandbox.Exec(ctx, req)
	if err != nil {
		return "", fmt.Errorf("spj compile sandbox error: %w", err)
	}

	fileID := res.FileIDs["checker"]
	if res.Status != sandbox.StatusAccepted {
		if fileID != "" {
			delCtx, cancel := context.WithTimeout(context.Background(), orphanDeleteTimeout)
			_ = c.sandbox.FileDelete(delCtx, fileID)
			cancel()
		}
		detail := formatCompileError(res)
		return "", fmt.Errorf("spj compile failed (%s): %s", res.Status, detail)
	}
	if fileID == "" {
		return "", errors.New("spj compile succeeded without cached checker fileId")
	}
	return fileID, nil
}

func (c *Checker) runChecker(ctx context.Context, fileID string, req checker.CheckRequest) (sandbox.RunResult, error) {
	actual := req.ActualOutput
	if actual == nil {
		actual = []byte{}
	}

	runReq := sandbox.RunRequest{
		Args:             []string{"./checker", "input.txt", "output.txt", "answer.txt"},
		Env:              []string{"PATH=/usr/bin:/bin"},
		StdoutMaxBytes:   checkerPipeMaxBytes,
		StderrMaxBytes:   checkerPipeMaxBytes,
		CPULimit:         c.cfg.RunCPULimit,
		WallLimit:        c.cfg.RunWallLimit,
		MemoryLimitBytes: c.cfg.RunMemoryBytes,
		ExtraMemoryBytes: c.cfg.RunExtraMemoryBytes,
		StackLimitBytes:  c.cfg.RunStackLimitBytes,
		ProcLimit:        c.cfg.RunProcLimit,
		CopyIn: map[string]sandbox.FileInput{
			"checker":    {CachedFileID: fileID},
			"input.txt":  {LocalPath: req.InputPath},
			"output.txt": {Content: actual},
			"answer.txt": {LocalPath: req.ExpectedPath},
		},
	}

	return c.sandbox.Exec(ctx, runReq)
}

func (c *Checker) notifyHit() {
	if c.cfg.Hooks.OnCacheHit != nil {
		c.cfg.Hooks.OnCacheHit()
	}
}

func (c *Checker) notifyMiss() {
	if c.cfg.Hooks.OnCacheMiss != nil {
		c.cfg.Hooks.OnCacheMiss()
	}
}

func formatCompileError(res sandbox.RunResult) string {
	var raw string
	switch {
	case len(res.Files["stderr"]) > 0:
		raw = string(res.Files["stderr"])
	case len(res.Files["stdout"]) > 0:
		raw = string(res.Files["stdout"])
	case res.Error != "":
		raw = res.Error
	default:
		raw = fmt.Sprintf("exit status %d", res.ExitStatus)
	}
	raw = strings.TrimSpace(raw)
	truncated, _ := contract.TruncateUTF8(raw, maxCompileErrDetailBytes)
	return truncated
}
