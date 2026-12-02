package lang_test

import (
	"math"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/lang"
)

func TestDefaultRegistry_AllFiveLanguagesRegisteredInOrder(t *testing.T) {
	reg := lang.NewDefaultRegistry()

	list := reg.List()
	wantOrder := []contract.LanguageID{
		contract.LangCPP17,
		contract.LangCPP20,
		contract.LangPython3,
		contract.LangJava21,
		contract.LangGo,
	}
	if len(list) != len(wantOrder) {
		t.Fatalf("expected %d registered languages, got %d", len(wantOrder), len(list))
	}
	for i, wantID := range wantOrder {
		if list[i].ID != wantID {
			t.Fatalf("list[%d].ID = %s, want %s", i, list[i].ID, wantID)
		}
		if list[i].Name == "" || list[i].Compiler == "" || list[i].Runtime == "" || list[i].SourceFile == "" {
			t.Fatalf("list[%d] missing metadata: %+v", i, list[i])
		}
	}
}

func TestDefaultRegistry_CPPProfiles(t *testing.T) {
	reg := lang.NewDefaultRegistry()

	for _, tc := range []struct {
		id      contract.LanguageID
		stdFlag string
	}{
		{id: contract.LangCPP17, stdFlag: "-std=c++17"},
		{id: contract.LangCPP20, stdFlag: "-std=c++20"},
	} {
		p, ok := reg.Lookup(tc.id)
		if !ok {
			t.Fatalf("language %s not found", tc.id)
		}
		if !slices.Contains(p.Compile.Args, tc.stdFlag) ||
			!slices.Contains(p.Compile.Args, "-O2") ||
			!slices.Contains(p.Compile.Args, "-fmax-errors=20") {
			t.Fatalf("%s unexpected compile args: %v", tc.id, p.Compile.Args)
		}
		if p.Compile.CPULimit != 10*time.Second || p.Compile.WallLimit != 20*time.Second {
			t.Fatalf("%s unexpected compile time limits: cpu=%s wall=%s", tc.id, p.Compile.CPULimit, p.Compile.WallLimit)
		}
		if p.Compile.MemoryLimitBytes != 1024<<20 || p.Compile.ArtifactMaxBytes != 64<<20 {
			t.Fatalf("%s unexpected compile mem/artifact limits: mem=%d artifact=%d", tc.id, p.Compile.MemoryLimitBytes, p.Compile.ArtifactMaxBytes)
		}
		if p.Compile.ProcLimit != 32 {
			t.Fatalf("%s compile pids.max = %d, want 32", tc.id, p.Compile.ProcLimit)
		}

		memBytes := uint64(128 << 20)
		run := p.BuildRun(2*time.Second, memBytes)
		if run.StackLimitBytes != memBytes {
			t.Fatalf("%s StackLimitBytes = %d, want %d", tc.id, run.StackLimitBytes, memBytes)
		}
		if run.ProcLimit != 16 {
			t.Fatalf("%s run pids.max = %d, want 16", tc.id, run.ProcLimit)
		}
		if run.WallLimit != 4*time.Second {
			t.Fatalf("%s run wall limit = %s, want 4s", tc.id, run.WallLimit)
		}
		if run.ExtraMemoryBytes == 0 {
			t.Fatalf("%s expected non-zero ExtraMemoryBytes", tc.id)
		}
	}
}

func TestDefaultRegistry_Python3Profile(t *testing.T) {
	reg := lang.NewDefaultRegistry()

	p, ok := reg.Lookup(contract.LangPython3)
	if !ok {
		t.Fatal("python3 profile not found")
	}

	wantCompileArgs := []string{"/usr/bin/python3", "-m", "py_compile", "main.py"}
	if !slices.Equal(p.Compile.Args, wantCompileArgs) {
		t.Fatalf("python3 compile args = %v, want %v", p.Compile.Args, wantCompileArgs)
	}
	if p.Compile.SourceFilename != "main.py" || p.Compile.ArtifactFilename != "" {
		t.Fatalf("python3 compile filenames: source=%q artifact=%q", p.Compile.SourceFilename, p.Compile.ArtifactFilename)
	}
	if p.Compile.CPULimit != 10*time.Second || p.Compile.WallLimit != 20*time.Second {
		t.Fatalf("python3 compile time limits: cpu=%s wall=%s", p.Compile.CPULimit, p.Compile.WallLimit)
	}
	if p.Compile.MemoryLimitBytes != 1024<<20 || p.Compile.ProcLimit != 16 {
		t.Fatalf("python3 compile mem=%d pids=%d", p.Compile.MemoryLimitBytes, p.Compile.ProcLimit)
	}

	memBytes := uint64(64 << 20)
	run := p.BuildRun(1500*time.Millisecond, memBytes)
	wantRunArgs := []string{"/usr/bin/python3", "main.py"}
	if !slices.Equal(run.Args, wantRunArgs) {
		t.Fatalf("python3 run args = %v, want %v", run.Args, wantRunArgs)
	}
	for _, wantEnv := range []string{
		"PATH=/usr/bin:/bin",
		"PYTHONDONTWRITEBYTECODE=1",
		"PYTHONNOUSERSITE=1",
		"PYTHONHASHSEED=0",
	} {
		if !slices.Contains(p.Compile.Env, wantEnv) {
			t.Fatalf("python3 compile env missing %q: %v", wantEnv, p.Compile.Env)
		}
		if !slices.Contains(run.Env, wantEnv) {
			t.Fatalf("python3 run env missing %q: %v", wantEnv, run.Env)
		}
	}
	if run.MemoryLimitBytes != memBytes || run.ExtraMemoryBytes == 0 || run.StackLimitBytes != 0 {
		t.Fatalf("python3 run mem limits: mem=%d extra=%d stack=%d", run.MemoryLimitBytes, run.ExtraMemoryBytes, run.StackLimitBytes)
	}
	if run.ProcLimit != 16 {
		t.Fatalf("python3 run pids.max = %d, want 16", run.ProcLimit)
	}
	if run.CopyInSourceName != "main.py" || run.CopyInBinaryName != "" {
		t.Fatalf("python3 copy-in: source=%q binary=%q", run.CopyInSourceName, run.CopyInBinaryName)
	}
}

func TestDefaultRegistry_Java21Profile(t *testing.T) {
	reg := lang.NewDefaultRegistry()

	p, ok := reg.Lookup(contract.LangJava21)
	if !ok {
		t.Fatal("java21 profile not found")
	}

	if p.Compile.SourceFilename != "Main.java" || p.Compile.ArtifactFilename != "Main.jar" {
		t.Fatalf("java21 compile filenames: source=%q artifact=%q", p.Compile.SourceFilename, p.Compile.ArtifactFilename)
	}
	compileCmd := strings.Join(p.Compile.Args, " ")
	for _, needle := range []string{
		"/usr/bin/javac -encoding UTF-8 -J-Xmx512m -J-XX:+UseSerialGC Main.java",
		"Main.jar",
	} {
		if !strings.Contains(compileCmd, needle) {
			t.Fatalf("java21 compile cmd %q missing %q", compileCmd, needle)
		}
	}
	if p.Compile.CPULimit != 15*time.Second || p.Compile.WallLimit != 20*time.Second {
		t.Fatalf("java21 compile time limits: cpu=%s wall=%s", p.Compile.CPULimit, p.Compile.WallLimit)
	}
	if p.Compile.MemoryLimitBytes != 1024<<20 || p.Compile.ArtifactMaxBytes != 64<<20 || p.Compile.ProcLimit != 64 {
		t.Fatalf("java21 compile limits: mem=%d artifact=%d pids=%d", p.Compile.MemoryLimitBytes, p.Compile.ArtifactMaxBytes, p.Compile.ProcLimit)
	}

	const offHeap = uint64(96 << 20)
	memBytes := uint64(128 << 20)
	run := p.BuildRun(2*time.Second, memBytes)
	for _, flag := range []string{
		"/usr/bin/java",
		"-XX:+UseSerialGC",
		"-XX:ActiveProcessorCount=1",
		"-XX:CICompilerCount=2",
		"-Xmx128m",
		"-XX:MaxMetaspaceSize=64m",
		"-XX:ReservedCodeCacheSize=64m",
		"-XX:CompressedClassSpaceSize=64m",
		"-Djava.security.egd=file:/dev/urandom",
		"-cp",
		"Main.jar",
		"Main",
	} {
		if !slices.Contains(run.Args, flag) {
			t.Fatalf("java21 run args missing %q: %v", flag, run.Args)
		}
	}
	if run.MemoryLimitBytes != memBytes+offHeap {
		t.Fatalf("java21 cgroup MemoryLimitBytes = %d, want %d (+96 MiB)", run.MemoryLimitBytes, memBytes+offHeap)
	}
	if run.ProcLimit != 64 || run.StackLimitBytes != 0 || run.CopyInBinaryName != "Main.jar" {
		t.Fatalf("java21 run spec: pids=%d stack=%d bin=%q", run.ProcLimit, run.StackLimitBytes, run.CopyInBinaryName)
	}

	// Non-MiB-aligned memory limit formats cleanly in KiB without truncation.
	runKiB := p.BuildRun(1*time.Second, 100000*1024)
	if !slices.Contains(runKiB.Args, "-Xmx100000k") {
		t.Fatalf("java21 non-MiB -Xmx flag missing: %v", runKiB.Args)
	}
	if runKiB.MemoryLimitBytes != 100000*1024+offHeap {
		t.Fatalf("java21 non-MiB MemoryLimitBytes = %d, want %d", runKiB.MemoryLimitBytes, 100000*1024+offHeap)
	}

	// Overflow saturation guard on extreme uint64 input.
	runOverflow := p.BuildRun(1*time.Second, math.MaxUint64-1024)
	if runOverflow.MemoryLimitBytes != math.MaxUint64 {
		t.Fatalf("java21 overflow MemoryLimitBytes = %d, want MaxUint64", runOverflow.MemoryLimitBytes)
	}

	if p.IsRuntimeMLE == nil {
		t.Fatal("java21 IsRuntimeMLE must be non-nil")
	}
	if !p.IsRuntimeMLE(`Exception in thread "main" java.lang.OutOfMemoryError: Java heap space`) {
		t.Fatal("expected IsRuntimeMLE=true for Java heap space OOM")
	}
	if !p.IsRuntimeMLE("java.lang.OutOfMemoryError: Direct buffer memory") {
		t.Fatal("expected IsRuntimeMLE=true for Direct buffer OOM")
	}
	if p.IsRuntimeMLE(`Exception in thread "main" java.lang.NullPointerException`) {
		t.Fatal("expected IsRuntimeMLE=false for NullPointerException")
	}
	if p.IsRuntimeMLE("") {
		t.Fatal("expected IsRuntimeMLE=false for empty stderr")
	}
}

func TestDefaultRegistry_GoProfile(t *testing.T) {
	reg := lang.NewDefaultRegistry()

	p, ok := reg.Lookup(contract.LangGo)
	if !ok {
		t.Fatal("go profile not found")
	}

	wantCompileArgs := []string{"/usr/local/go/bin/go", "build", "-o", "main", "main.go"}
	if !slices.Equal(p.Compile.Args, wantCompileArgs) {
		t.Fatalf("go compile args = %v, want %v", p.Compile.Args, wantCompileArgs)
	}
	for _, wantEnv := range []string{
		"PATH=/usr/local/go/bin:/usr/bin:/bin",
		"CGO_ENABLED=0",
		"GOMAXPROCS=2",
		"GOCACHE=/opt/gocache",
		"GOPATH=/tmp/gopath",
		"HOME=/tmp",
	} {
		if !slices.Contains(p.Compile.Env, wantEnv) {
			t.Fatalf("go compile env missing %q: %v", wantEnv, p.Compile.Env)
		}
	}
	if p.Compile.CPULimit != 15*time.Second || p.Compile.WallLimit != 20*time.Second {
		t.Fatalf("go compile time limits: cpu=%s wall=%s", p.Compile.CPULimit, p.Compile.WallLimit)
	}
	if p.Compile.MemoryLimitBytes != 1024<<20 || p.Compile.ArtifactMaxBytes != 64<<20 || p.Compile.ProcLimit != 64 {
		t.Fatalf("go compile limits: mem=%d artifact=%d pids=%d", p.Compile.MemoryLimitBytes, p.Compile.ArtifactMaxBytes, p.Compile.ProcLimit)
	}

	cases := []struct {
		memBytes     uint64
		wantMemLimit string
	}{
		{memBytes: 128 << 20, wantMemLimit: "GOMEMLIMIT=114085068"},
		{memBytes: 64 << 20, wantMemLimit: "GOMEMLIMIT=57042534"},
		{memBytes: 32 << 20, wantMemLimit: "GOMEMLIMIT=28521267"},
		{memBytes: 100000 * 1024, wantMemLimit: "GOMEMLIMIT=87040000"},
		{memBytes: 1024, wantMemLimit: "GOMEMLIMIT=870"},
	}
	for _, tc := range cases {
		run := p.BuildRun(2*time.Second, tc.memBytes)
		if !slices.Equal(run.Args, []string{"./main"}) {
			t.Fatalf("go run args = %v, want [./main]", run.Args)
		}
		if !slices.Contains(run.Env, "GOMAXPROCS=1") {
			t.Fatalf("go run env missing GOMAXPROCS=1: %v", run.Env)
		}
		if !slices.Contains(run.Env, tc.wantMemLimit) {
			t.Fatalf("go run env for mem=%d missing %q: %v", tc.memBytes, tc.wantMemLimit, run.Env)
		}
		if run.MemoryLimitBytes != tc.memBytes || run.ProcLimit != 32 || run.StackLimitBytes != 0 || run.CopyInBinaryName != "main" {
			t.Fatalf("go run spec unexpected: %+v", run)
		}
	}
}
