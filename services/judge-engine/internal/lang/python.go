package lang

import (
	"time"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
)

const (
	pythonCompileCPU      = 10 * time.Second
	pythonCompileWall     = 20 * time.Second
	pythonCompileMemBytes = 1024 << 20 // 1024 MiB
	pythonCompilePids     = 16
	pythonRunPids         = 16
)

func pythonEnv() []string {
	return []string{
		"PATH=/usr/bin:/bin",
		"PYTHONDONTWRITEBYTECODE=1",
		"PYTHONNOUSERSITE=1",
		"PYTHONHASHSEED=0",
	}
}

func newPythonProfile() Profile {
	return Profile{
		ID: contract.LangPython3,
		Info: contract.LanguageInfo{
			ID:                     contract.LangPython3,
			Name:                   "Python 3 (CPython 3.11)",
			Compiler:               "python3 -m py_compile main.py",
			Runtime:                "CPython 3.11",
			SourceFile:             "main.py",
			MaxSourceBytes:         contract.MaxSourceCodeBytes,
			CompileCPULimitMS:      pythonCompileCPU.Milliseconds(),
			CompileWallLimitMS:     pythonCompileWall.Milliseconds(),
			CompileMemoryLimitKB:   pythonCompileMemBytes / 1024,
			CompileArtifactLimitKB: contract.MaxCompileArtifactBytes / 1024,
			CompileMessageBytes:    contract.MaxCompileMessageBytes,
			CompilePidsLimit:       pythonCompilePids,
			RunPidsLimit:           pythonRunPids,
		},
		Compile: CompileSpec{
			SourceFilename:   "main.py",
			ArtifactFilename: "",
			Args:             []string{"/usr/bin/python3", "-m", "py_compile", "main.py"},
			Env:              pythonEnv(),
			CPULimit:         pythonCompileCPU,
			WallLimit:        pythonCompileWall,
			MemoryLimitBytes: pythonCompileMemBytes,
			ArtifactMaxBytes: contract.MaxCompileArtifactBytes,
			ProcLimit:        pythonCompilePids,
		},
		BuildRun: func(cpuLimit time.Duration, memoryLimitBytes uint64) RunSpec {
			return RunSpec{
				Args:             []string{"/usr/bin/python3", "main.py"},
				Env:              pythonEnv(),
				CPULimit:         cpuLimit,
				WallLimit:        contract.ComputeRunWallLimit(cpuLimit),
				MemoryLimitBytes: memoryLimitBytes,
				ExtraMemoryBytes: defaultExtraMem,
				ProcLimit:        pythonRunPids,
				CopyInSourceName: "main.py",
			}
		},
	}
}
