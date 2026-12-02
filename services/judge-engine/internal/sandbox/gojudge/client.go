package gojudge

import (
	"context"
	"errors"
	"fmt"
	"math"
	"strings"
	"time"

	"github.com/criyle/go-judge/pb"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/status"
	"google.golang.org/protobuf/types/known/emptypb"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/sandbox"
)

const (
	defaultMaxMsgSize       = 128 << 20 // 128 MiB
	defaultExtraMemoryBytes = 1 << 20   // 1 MiB headroom so OOM classifies as MLE instead of TLE
	defaultPipeMaxBytes     = 64 * 1024
)

type Option func(*Client)

// WithErrorHook registers a callback invoked whenever a gRPC RPC to
// judge-sandbox returns a non-nil error.
func WithErrorHook(fn func(op, code string)) Option {
	return func(c *Client) {
		c.onGRPCError = fn
	}
}

type Client struct {
	conn                    *grpc.ClientConn
	exec                    pb.ExecutorClient
	authToken               string
	defaultExtraMemoryBytes uint64
	onGRPCError             func(op, code string)
}

var _ sandbox.SandboxRunner = (*Client)(nil)

func New(addr, authToken string, opts ...Option) (*Client, error) {
	addr = strings.TrimSpace(addr)
	if addr == "" {
		return nil, errors.New("go-judge gRPC address is required")
	}
	if strings.TrimSpace(authToken) == "" {
		return nil, errors.New("go-judge auth token is required")
	}

	conn, err := grpc.NewClient(
		addr,
		grpc.WithTransportCredentials(insecure.NewCredentials()),
		grpc.WithDefaultCallOptions(
			grpc.MaxCallRecvMsgSize(defaultMaxMsgSize),
			grpc.MaxCallSendMsgSize(defaultMaxMsgSize),
		),
	)
	if err != nil {
		return nil, fmt.Errorf("create go-judge gRPC client: %w", err)
	}

	c := &Client{
		conn:                    conn,
		exec:                    pb.NewExecutorClient(conn),
		authToken:               authToken,
		defaultExtraMemoryBytes: defaultExtraMemoryBytes,
	}
	for _, opt := range opts {
		if opt != nil {
			opt(c)
		}
	}
	return c, nil
}

func (c *Client) recordGRPCError(op string, err error) {
	if err == nil || c.onGRPCError == nil {
		return
	}
	c.onGRPCError(op, grpcErrorCode(err))
}

func grpcErrorCode(err error) string {
	if st, ok := status.FromError(err); ok {
		return st.Code().String()
	}
	if errors.Is(err, context.DeadlineExceeded) {
		return codes.DeadlineExceeded.String()
	}
	if errors.Is(err, context.Canceled) {
		return codes.Canceled.String()
	}
	return codes.Unknown.String()
}

func (c *Client) Close() error {
	if c.conn == nil {
		return nil
	}
	return c.conn.Close()
}

func (c *Client) withAuth(ctx context.Context) context.Context {
	return metadata.AppendToOutgoingContext(ctx, "authorization", "Bearer "+c.authToken)
}

func (c *Client) Ping(ctx context.Context) error {
	_, err := c.exec.FileList(c.withAuth(ctx), &emptypb.Empty{})
	if err != nil {
		c.recordGRPCError("ping", err)
		return fmt.Errorf("go-judge ping failed: %w", err)
	}
	return nil
}

func (c *Client) FileList(ctx context.Context) (map[string]string, error) {
	resp, err := c.exec.FileList(c.withAuth(ctx), &emptypb.Empty{})
	if err != nil {
		c.recordGRPCError("file_list", err)
		return nil, fmt.Errorf("go-judge file list failed: %w", err)
	}
	out := make(map[string]string, len(resp.GetFileIDs()))
	for k, v := range resp.GetFileIDs() {
		out[k] = v
	}
	return out, nil
}

func (c *Client) FileDelete(ctx context.Context, fileID string) error {
	if fileID == "" {
		return nil
	}
	_, err := c.exec.FileDelete(c.withAuth(ctx), pb.FileID_builder{FileID: fileID}.Build())
	if err != nil {
		c.recordGRPCError("file_delete", err)
		return fmt.Errorf("go-judge file delete %q failed: %w", fileID, err)
	}
	return nil
}

func (c *Client) Exec(ctx context.Context, req sandbox.RunRequest) (sandbox.RunResult, error) {
	cmd, err := c.buildCmd(req)
	if err != nil {
		return sandbox.RunResult{}, err
	}

	resp, err := c.exec.Exec(c.withAuth(ctx), pb.Request_builder{
		Cmd: []*pb.Request_CmdType{cmd},
	}.Build())
	if err != nil {
		c.recordGRPCError("exec", err)
		if isMissingCachedFileRPC(req, err) {
			return sandbox.RunResult{}, fmt.Errorf("%w: go-judge exec RPC failed: %w", sandbox.ErrCachedFileNotFound, err)
		}
		return sandbox.RunResult{}, fmt.Errorf("go-judge exec RPC failed: %w", err)
	}
	if resp.GetError() != "" {
		if isMissingCachedFileMessage(req, resp.GetError()) {
			return sandbox.RunResult{}, fmt.Errorf("%w: go-judge exec error: %s", sandbox.ErrCachedFileNotFound, resp.GetError())
		}
		return sandbox.RunResult{}, fmt.Errorf("go-judge exec error: %s", resp.GetError())
	}

	results := resp.GetResults()
	if len(results) != 1 {
		return sandbox.RunResult{}, fmt.Errorf("go-judge returned %d results (want 1)", len(results))
	}

	res := c.convertResult(req, results[0])
	if isMissingCachedFileResult(req, res) {
		return res, fmt.Errorf("%w: %s", sandbox.ErrCachedFileNotFound, describeFileErrors(res))
	}
	return res, nil
}

func (c *Client) buildCmd(req sandbox.RunRequest) (*pb.Request_CmdType, error) {
	if len(req.Args) == 0 {
		return nil, errors.New("sandbox command args cannot be empty")
	}

	stdoutMax := req.StdoutMaxBytes
	if stdoutMax <= 0 {
		stdoutMax = defaultPipeMaxBytes
	}
	stderrMax := req.StderrMaxBytes
	if stderrMax <= 0 {
		stderrMax = defaultPipeMaxBytes
	}

	stdinFile, err := toPBFile(req.Stdin)
	if err != nil {
		return nil, fmt.Errorf("invalid stdin: %w", err)
	}

	copyIn := make(map[string]*pb.Request_File, len(req.CopyIn))
	for name, f := range req.CopyIn {
		pf, err := toPBFile(f)
		if err != nil {
			return nil, fmt.Errorf("invalid copyIn %q: %w", name, err)
		}
		copyIn[name] = pf
	}

	copyOut := make([]*pb.Request_CmdCopyOutFile, 0, len(req.CopyOut))
	for _, spec := range req.CopyOut {
		copyOut = append(copyOut, pb.Request_CmdCopyOutFile_builder{
			Name:     spec.Name,
			Optional: spec.Optional,
		}.Build())
	}

	copyOutCached := make([]*pb.Request_CmdCopyOutFile, 0, len(req.CopyOutCached))
	for _, spec := range req.CopyOutCached {
		copyOutCached = append(copyOutCached, pb.Request_CmdCopyOutFile_builder{
			Name:     spec.Name,
			Optional: spec.Optional,
		}.Build())
	}

	pbMemoryLimit := req.MemoryLimitBytes
	if pbMemoryLimit > 0 {
		extra := req.ExtraMemoryBytes
		if extra == 0 {
			extra = c.defaultExtraMemoryBytes
		}
		if math.MaxUint64-pbMemoryLimit < extra {
			return nil, errors.New("memory limit overflow")
		}
		pbMemoryLimit += extra
	}

	var cpuLimit uint64
	if req.CPULimit > 0 {
		cpuLimit = uint64(req.CPULimit)
	}
	var wallLimit uint64
	if req.WallLimit > 0 {
		wallLimit = uint64(req.WallLimit)
	}

	return pb.Request_CmdType_builder{
		Args: req.Args,
		Env:  req.Env,
		Files: []*pb.Request_File{
			stdinFile,
			pb.Request_File_builder{
				Pipe: pb.Request_PipeCollector_builder{Name: "stdout", Max: stdoutMax, Pipe: true}.Build(),
			}.Build(),
			pb.Request_File_builder{
				Pipe: pb.Request_PipeCollector_builder{Name: "stderr", Max: stderrMax, Pipe: true}.Build(),
			}.Build(),
		},
		CpuTimeLimit:      cpuLimit,
		ClockTimeLimit:    wallLimit,
		MemoryLimit:       pbMemoryLimit,
		StackLimit:        req.StackLimitBytes,
		ProcLimit:         req.ProcLimit,
		AddressSpaceLimit: false, // RLIMIT_AS stays disabled per ADR-0003.
		CopyIn:            copyIn,
		CopyOut:           copyOut,
		CopyOutCached:     copyOutCached,
		CopyOutMax:        req.CopyOutMaxBytes,
	}.Build(), nil
}

func (c *Client) convertResult(req sandbox.RunRequest, r *pb.Response_Result) sandbox.RunResult {
	status := mapStatus(r.GetStatus())
	memBytes := r.GetMemory()

	// Compare peak physical memory against the caller's authoritative ceiling
	// (before ExtraMemoryBytes headroom was added).
	if req.MemoryLimitBytes > 0 && memBytes > req.MemoryLimitBytes &&
		status != sandbox.StatusInternalError &&
		status != sandbox.StatusFileError &&
		status != sandbox.StatusDangerousSyscall {
		status = sandbox.StatusMemoryLimitExceeded
	}

	// Under Pipe: true, go-judge drains excess stdout via io.Discard until exit
	// or time limit; an infinite stdout loop hits TimeLimitExceeded while still
	// recording FileError{Name: "stdout", Type: CollectSizeExceeded}. When the
	// caller enforces a stdout output cap, promote stdout CollectSizeExceeded to
	// StatusOutputLimitExceeded (preserving higher-priority errors and MLE).
	// Note: go-judge/pb v1.4.1 Request.CmdType does not expose per-command
	// RLIMIT_FSIZE; filesystem writes in /w and /tmp are bounded by go-judge's
	// daemon-wide -output-limit (default 256 MiB) and tmpfs size.
	if req.EnforceStdoutLimit && req.StdoutMaxBytes > 0 &&
		hasPBFileError(r.GetFileError(), "stdout", pb.Response_FileError_CollectSizeExceeded) &&
		status != sandbox.StatusInternalError &&
		status != sandbox.StatusFileError &&
		status != sandbox.StatusDangerousSyscall &&
		status != sandbox.StatusMemoryLimitExceeded {
		status = sandbox.StatusOutputLimitExceeded
	}

	files := make(map[string][]byte, len(r.GetFiles()))
	for k, v := range r.GetFiles() {
		files[k] = v
	}

	fileIDs := make(map[string]string, len(r.GetFileIDs()))
	for k, v := range r.GetFileIDs() {
		fileIDs[k] = v
	}

	fileErrors := make([]sandbox.FileError, 0, len(r.GetFileError()))
	for _, fe := range r.GetFileError() {
		fileErrors = append(fileErrors, sandbox.FileError{
			Name:    fe.GetName(),
			Type:    fe.GetType().String(),
			Message: fe.GetMessage(),
		})
	}

	return sandbox.RunResult{
		Status:      status,
		ExitStatus:  int(r.GetExitStatus()),
		Error:       r.GetError(),
		CPUTime:     safeDuration(r.GetTime()),
		WallTime:    safeDuration(r.GetRunTime()),
		MemoryBytes: memBytes,
		ProcPeak:    r.GetProcPeak(),
		Files:       files,
		FileIDs:     fileIDs,
		FileErrors:  fileErrors,
	}
}

func toPBFile(f sandbox.FileInput) (*pb.Request_File, error) {
	modes := 0
	if f.LocalPath != "" {
		modes++
	}
	if f.CachedFileID != "" {
		modes++
	}
	if f.Content != nil {
		modes++
	}
	if modes > 1 {
		return nil, errors.New("FileInput must specify at most one of Content, LocalPath, or CachedFileID")
	}

	if f.LocalPath != "" {
		return pb.Request_File_builder{
			Local: pb.Request_LocalFile_builder{Src: f.LocalPath}.Build(),
		}.Build(), nil
	}
	if f.CachedFileID != "" {
		return pb.Request_File_builder{
			Cached: pb.Request_CachedFile_builder{FileID: f.CachedFileID}.Build(),
		}.Build(), nil
	}
	return pb.Request_File_builder{
		Memory: pb.Request_MemoryFile_builder{Content: f.Content}.Build(),
	}.Build(), nil
}

func mapStatus(st pb.Response_Result_StatusType) sandbox.Status {
	switch st {
	case pb.Response_Result_Accepted:
		return sandbox.StatusAccepted
	case pb.Response_Result_MemoryLimitExceeded:
		return sandbox.StatusMemoryLimitExceeded
	case pb.Response_Result_TimeLimitExceeded:
		return sandbox.StatusTimeLimitExceeded
	case pb.Response_Result_OutputLimitExceeded:
		return sandbox.StatusOutputLimitExceeded
	case pb.Response_Result_FileError:
		return sandbox.StatusFileError
	case pb.Response_Result_NonZeroExitStatus:
		return sandbox.StatusNonZeroExit
	case pb.Response_Result_Signalled:
		return sandbox.StatusSignalled
	case pb.Response_Result_DangerousSyscall:
		return sandbox.StatusDangerousSyscall
	default:
		return sandbox.StatusInternalError
	}
}

func hasPBFileError(errs []*pb.Response_FileError, name string, errType pb.Response_FileError_ErrorType) bool {
	for _, fe := range errs {
		if fe.GetName() == name && fe.GetType() == errType {
			return true
		}
	}
	return false
}

func safeDuration(ns uint64) time.Duration {
	if ns > math.MaxInt64 {
		return time.Duration(math.MaxInt64)
	}
	return time.Duration(ns)
}

func isMissingCachedFileRPC(req sandbox.RunRequest, err error) bool {
	st, ok := status.FromError(err)
	if !ok || st.Code() != codes.NotFound {
		return false
	}
	return isMissingCachedFileMessage(req, st.Message())
}

func isMissingCachedFileMessage(req sandbox.RunRequest, msg string) bool {
	ids := requestCachedFileIDs(req)
	if len(ids) == 0 {
		return false
	}
	lower := strings.ToLower(msg)
	if strings.Contains(lower, "file does not exist with id") {
		return true
	}
	if strings.Contains(lower, "source file does not exist") {
		return false
	}
	for _, id := range ids {
		if strings.Contains(msg, id) {
			return true
		}
	}
	return false
}

func isMissingCachedFileResult(req sandbox.RunRequest, res sandbox.RunResult) bool {
	if res.Status != sandbox.StatusFileError {
		return false
	}
	for _, fe := range res.FileErrors {
		isCachedTarget := false
		if fe.Name == "stdin" && req.Stdin.CachedFileID != "" {
			isCachedTarget = true
		} else if in, ok := req.CopyIn[fe.Name]; ok && in.CachedFileID != "" {
			isCachedTarget = true
		}
		if !isCachedTarget {
			continue
		}
		lowerMsg := strings.ToLower(fe.Message)
		if fe.Type == pb.Response_FileError_CopyInOpenFile.String() ||
			strings.Contains(lowerMsg, "not exist") ||
			strings.Contains(lowerMsg, "not found") ||
			strings.Contains(lowerMsg, "no such file") {
			return true
		}
	}
	return false
}

func requestCachedFileIDs(req sandbox.RunRequest) []string {
	var ids []string
	if req.Stdin.CachedFileID != "" {
		ids = append(ids, req.Stdin.CachedFileID)
	}
	for _, in := range req.CopyIn {
		if in.CachedFileID != "" {
			ids = append(ids, in.CachedFileID)
		}
	}
	return ids
}

func describeFileErrors(res sandbox.RunResult) string {
	if len(res.FileErrors) == 0 {
		if res.Error != "" {
			return res.Error
		}
		return "sandbox file error"
	}
	parts := make([]string, 0, len(res.FileErrors))
	for _, fe := range res.FileErrors {
		if fe.Message != "" {
			parts = append(parts, fmt.Sprintf("%s (%s: %s)", fe.Name, fe.Type, fe.Message))
		} else {
			parts = append(parts, fmt.Sprintf("%s (%s)", fe.Name, fe.Type))
		}
	}
	return strings.Join(parts, "; ")
}
