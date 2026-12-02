package lang

import (
	"time"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
)

type CompileSpec struct {
	SourceFilename   string
	ArtifactFilename string
	Args             []string
	Env              []string
	CPULimit         time.Duration
	WallLimit        time.Duration
	MemoryLimitBytes uint64
	ArtifactMaxBytes uint64
	ProcLimit        uint64
}

type RunSpec struct {
	Args             []string
	Env              []string
	CPULimit         time.Duration
	WallLimit        time.Duration
	MemoryLimitBytes uint64
	ExtraMemoryBytes uint64
	StackLimitBytes  uint64
	ProcLimit        uint64
	CopyInBinaryName string
	CopyInSourceName string
}

type Profile struct {
	ID           contract.LanguageID
	Info         contract.LanguageInfo
	Compile      CompileSpec
	BuildRun     func(cpuLimit time.Duration, memoryLimitBytes uint64) RunSpec
	IsRuntimeMLE func(stderr string) bool
}
