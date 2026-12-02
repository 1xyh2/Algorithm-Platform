package sandbox

import (
	"context"
	"errors"
	"time"
)

// ErrCachedFileNotFound indicates a referenced sandbox CachedFileID was evicted
// or no longer exists in the sandbox file cache.
var ErrCachedFileNotFound = errors.New("sandbox cached file not found")

type Status string

const (
	StatusAccepted            Status = "Accepted"
	StatusMemoryLimitExceeded Status = "MemoryLimitExceeded"
	StatusTimeLimitExceeded   Status = "TimeLimitExceeded"
	StatusOutputLimitExceeded Status = "OutputLimitExceeded"
	StatusFileError           Status = "FileError"
	StatusNonZeroExit         Status = "NonZeroExit"
	StatusSignalled           Status = "Signalled"
	StatusDangerousSyscall    Status = "DangerousSyscall"
	StatusInternalError       Status = "InternalError"
)

// FileInput describes one input file supplied to the sandbox: inline memory
// bytes, a host-side LocalPath under -src-prefix, or a CachedFileID.
type FileInput struct {
	Content      []byte
	LocalPath    string
	CachedFileID string
}

type CopyOutSpec struct {
	Name     string
	Optional bool
}

type RunRequest struct {
	Args               []string
	Env                []string
	Stdin              FileInput
	StdoutMaxBytes     int64
	StderrMaxBytes     int64
	EnforceStdoutLimit bool
	CPULimit           time.Duration
	WallLimit          time.Duration
	MemoryLimitBytes   uint64
	ExtraMemoryBytes   uint64
	StackLimitBytes    uint64
	ProcLimit          uint64
	CopyIn             map[string]FileInput
	CopyOut            []CopyOutSpec
	CopyOutCached      []CopyOutSpec
	CopyOutMaxBytes    uint64
}

type FileError struct {
	Name    string
	Type    string
	Message string
}

type RunResult struct {
	Status      Status
	ExitStatus  int
	Error       string
	CPUTime     time.Duration
	WallTime    time.Duration
	MemoryBytes uint64
	ProcPeak    uint64
	Files       map[string][]byte
	FileIDs     map[string]string
	FileErrors  []FileError
}

type SandboxRunner interface {
	Exec(ctx context.Context, req RunRequest) (RunResult, error)
	FileDelete(ctx context.Context, fileID string) error
	Ping(ctx context.Context) error
}
