package lang

import (
	"time"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
)

const (
	cppCompileCPU      = 10 * time.Second
	cppCompileWall     = 20 * time.Second
	cppCompileMemBytes = 1024 << 20 // 1024 MiB
	cppCompilePids     = 32
	cppRunPids         = 16
	defaultExtraMem    = 1 << 20 // 1 MiB
)

func newCPPProfile(id contract.LanguageID, name, stdFlag string) Profile {
	return Profile{
		ID: id,
		Info: contract.LanguageInfo{
			ID:                     id,
			Name:                   name,
			Compiler:               "g++ -O2 -std=" + stdFlag + " -fmax-errors=20",
			Runtime:                "Native ELF (g++ 12)",
			SourceFile:             "main.cpp",
			MaxSourceBytes:         contract.MaxSourceCodeBytes,
			CompileCPULimitMS:      cppCompileCPU.Milliseconds(),
			CompileWallLimitMS:     cppCompileWall.Milliseconds(),
			CompileMemoryLimitKB:   cppCompileMemBytes / 1024,
			CompileArtifactLimitKB: contract.MaxCompileArtifactBytes / 1024,
			CompileMessageBytes:    contract.MaxCompileMessageBytes,
			CompilePidsLimit:       cppCompilePids,
			RunPidsLimit:           cppRunPids,
		},
		Compile: CompileSpec{
			SourceFilename:   "main.cpp",
			ArtifactFilename: "main",
			Args:             []string{"/usr/bin/g++", "-O2", "-std=" + stdFlag, "-fmax-errors=20", "main.cpp", "-o", "main"},
			Env:              []string{"PATH=/usr/bin:/bin"},
			CPULimit:         cppCompileCPU,
			WallLimit:        cppCompileWall,
			MemoryLimitBytes: cppCompileMemBytes,
			ArtifactMaxBytes: contract.MaxCompileArtifactBytes,
			ProcLimit:        cppCompilePids,
		},
		BuildRun: func(cpuLimit time.Duration, memoryLimitBytes uint64) RunSpec {
			return RunSpec{
				Args:             []string{"./main"},
				Env:              []string{"PATH=/usr/bin:/bin"},
				CPULimit:         cpuLimit,
				WallLimit:        contract.ComputeRunWallLimit(cpuLimit),
				MemoryLimitBytes: memoryLimitBytes,
				ExtraMemoryBytes: defaultExtraMem,
				StackLimitBytes:  memoryLimitBytes,
				ProcLimit:        cppRunPids,
				CopyInBinaryName: "main",
			}
		},
	}
}
