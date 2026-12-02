package lang

import (
	"fmt"
	"math"
	"time"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
)

const (
	goCompileCPU      = 15 * time.Second
	goCompileWall     = 20 * time.Second
	goCompileMemBytes = 1024 << 20 // 1024 MiB
	goCompilePids     = 64
	goRunPids         = 32
)

func computeGoMemLimit(memoryLimitBytes uint64) uint64 {
	limit := (memoryLimitBytes/100)*85 + ((memoryLimitBytes%100)*85)/100
	if limit > math.MaxInt64 {
		return math.MaxInt64
	}
	return limit
}

func newGoProfile() Profile {
	return Profile{
		ID: contract.LangGo,
		Info: contract.LanguageInfo{
			ID:                     contract.LangGo,
			Name:                   "Go (1.27)",
			Compiler:               "CGO_ENABLED=0 GOMAXPROCS=2 go build -o main main.go",
			Runtime:                "Go 1.27 (GOMAXPROCS=1, GOMEMLIMIT=85%)",
			SourceFile:             "main.go",
			MaxSourceBytes:         contract.MaxSourceCodeBytes,
			CompileCPULimitMS:      goCompileCPU.Milliseconds(),
			CompileWallLimitMS:     goCompileWall.Milliseconds(),
			CompileMemoryLimitKB:   goCompileMemBytes / 1024,
			CompileArtifactLimitKB: contract.MaxCompileArtifactBytes / 1024,
			CompileMessageBytes:    contract.MaxCompileMessageBytes,
			CompilePidsLimit:       goCompilePids,
			RunPidsLimit:           goRunPids,
		},
		Compile: CompileSpec{
			SourceFilename:   "main.go",
			ArtifactFilename: "main",
			Args:             []string{"/usr/local/go/bin/go", "build", "-o", "main", "main.go"},
			Env: []string{
				"PATH=/usr/local/go/bin:/usr/bin:/bin",
				"CGO_ENABLED=0",
				"GOMAXPROCS=2",
				"GOCACHE=/opt/gocache",
				"GOPATH=/tmp/gopath",
				"HOME=/tmp",
			},
			CPULimit:         goCompileCPU,
			WallLimit:        goCompileWall,
			MemoryLimitBytes: goCompileMemBytes,
			ArtifactMaxBytes: contract.MaxCompileArtifactBytes,
			ProcLimit:        goCompilePids,
		},
		BuildRun: func(cpuLimit time.Duration, memoryLimitBytes uint64) RunSpec {
			return RunSpec{
				Args: []string{"./main"},
				Env: []string{
					"PATH=/usr/bin:/bin",
					"GOMAXPROCS=1",
					fmt.Sprintf("GOMEMLIMIT=%d", computeGoMemLimit(memoryLimitBytes)),
				},
				CPULimit:         cpuLimit,
				WallLimit:        contract.ComputeRunWallLimit(cpuLimit),
				MemoryLimitBytes: memoryLimitBytes,
				ExtraMemoryBytes: defaultExtraMem,
				ProcLimit:        goRunPids,
				CopyInBinaryName: "main",
			}
		},
	}
}
