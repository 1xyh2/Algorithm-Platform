package lang

import (
	"fmt"
	"math"
	"strings"
	"time"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
)

const (
	javaCompileCPU         = 15 * time.Second
	javaCompileWall        = 20 * time.Second
	javaCompileMemBytes    = 1024 << 20 // 1024 MiB
	javaCompilePids        = 64
	javaRunPids            = 64
	javaOffHeapBufferBytes = 96 << 20 // 96 MiB off-heap cgroup buffer above user memory limit

	javaCompileScript = "/usr/bin/javac -encoding UTF-8 -J-Xmx512m -J-XX:+UseSerialGC Main.java && " +
		"{ [ -f Main.class ] || { echo \"Main.class not found: entry class must be named Main\" >&2; exit 1; }; } && " +
		"/usr/lib/jvm/java-21-openjdk/bin/jar -J-Xmx256m -J-XX:+UseSerialGC -J-XX:ActiveProcessorCount=1 -J-Djava.io.tmpdir=/w -c0f Main.jar *.class"
)

func formatJavaXmx(memoryLimitBytes uint64) string {
	if memoryLimitBytes >= 1<<20 && memoryLimitBytes%(1<<20) == 0 {
		return fmt.Sprintf("-Xmx%dm", memoryLimitBytes>>20)
	}
	if memoryLimitBytes >= 1<<10 && memoryLimitBytes%(1<<10) == 0 {
		return fmt.Sprintf("-Xmx%dk", memoryLimitBytes>>10)
	}
	return fmt.Sprintf("-Xmx%d", memoryLimitBytes)
}

func newJavaProfile() Profile {
	return Profile{
		ID: contract.LangJava21,
		Info: contract.LanguageInfo{
			ID:                     contract.LangJava21,
			Name:                   "Java 21 (OpenJDK 21 LTS)",
			Compiler:               "javac -encoding UTF-8 -J-Xmx512m -J-XX:+UseSerialGC Main.java",
			Runtime:                "OpenJDK 21 (HotSpot SerialGC)",
			SourceFile:             "Main.java",
			MaxSourceBytes:         contract.MaxSourceCodeBytes,
			CompileCPULimitMS:      javaCompileCPU.Milliseconds(),
			CompileWallLimitMS:     javaCompileWall.Milliseconds(),
			CompileMemoryLimitKB:   javaCompileMemBytes / 1024,
			CompileArtifactLimitKB: contract.MaxCompileArtifactBytes / 1024,
			CompileMessageBytes:    contract.MaxCompileMessageBytes,
			CompilePidsLimit:       javaCompilePids,
			RunPidsLimit:           javaRunPids,
		},
		Compile: CompileSpec{
			SourceFilename:   "Main.java",
			ArtifactFilename: "Main.jar",
			Args:             []string{"/bin/sh", "-c", javaCompileScript},
			Env:              []string{"PATH=/usr/bin:/bin"},
			CPULimit:         javaCompileCPU,
			WallLimit:        javaCompileWall,
			MemoryLimitBytes: javaCompileMemBytes,
			ArtifactMaxBytes: contract.MaxCompileArtifactBytes,
			ProcLimit:        javaCompilePids,
		},
		BuildRun: func(cpuLimit time.Duration, memoryLimitBytes uint64) RunSpec {
			cgroupMem := memoryLimitBytes + javaOffHeapBufferBytes
			if cgroupMem < memoryLimitBytes {
				cgroupMem = math.MaxUint64
			}
			return RunSpec{
				Args: []string{
					"/usr/bin/java",
					"-XX:+UseSerialGC",
					"-XX:ActiveProcessorCount=1",
					"-XX:CICompilerCount=2",
					formatJavaXmx(memoryLimitBytes),
					"-XX:MaxMetaspaceSize=64m",
					"-XX:ReservedCodeCacheSize=64m",
					"-XX:CompressedClassSpaceSize=64m",
					"-Djava.security.egd=file:/dev/urandom",
					"-cp", "Main.jar",
					"Main",
				},
				Env:              []string{"PATH=/usr/bin:/bin"},
				CPULimit:         cpuLimit,
				WallLimit:        contract.ComputeRunWallLimit(cpuLimit),
				MemoryLimitBytes: cgroupMem,
				ExtraMemoryBytes: defaultExtraMem,
				ProcLimit:        javaRunPids,
				CopyInBinaryName: "Main.jar",
			}
		},
		IsRuntimeMLE: func(stderr string) bool {
			return strings.Contains(stderr, "java.lang.OutOfMemoryError")
		},
	}
}
