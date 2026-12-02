package lang_test

import (
	"slices"
	"testing"
	"time"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/lang"
)

func TestDefaultRegistry_CPPProfiles(t *testing.T) {
	reg := lang.NewDefaultRegistry()

	list := reg.List()
	if len(list) != 2 {
		t.Fatalf("expected 2 registered languages, got %d", len(list))
	}
	if list[0].ID != contract.LangCPP17 || list[1].ID != contract.LangCPP20 {
		t.Fatalf("unexpected language order: %+v", list)
	}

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
