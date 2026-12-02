//go:build integration

package integration

import (
	"encoding/json"
	"net/http"
	"strings"
	"testing"
	"time"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/contract"
	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/obs"
)

func TestOpsEndpoint_V1Languages(t *testing.T) {
	env := setupEnv(t)

	resp, err := env.httpClient.Get(env.httpBase + "/v1/languages")
	if err != nil {
		t.Fatalf("GET /v1/languages failed: %v", err)
	}
	defer resp.Body.Close()

	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET /v1/languages status = %d, want 200", resp.StatusCode)
	}
	if ct := resp.Header.Get("Content-Type"); !strings.HasPrefix(ct, "application/json") {
		t.Fatalf("Content-Type = %q, want application/json", ct)
	}

	var body obs.LanguagesResponse
	if err := json.NewDecoder(resp.Body).Decode(&body); err != nil {
		t.Fatalf("decode /v1/languages: %v", err)
	}
	if body.SchemaVersion != contract.SchemaVersionV1 {
		t.Fatalf("schema_version = %q, want %q", body.SchemaVersion, contract.SchemaVersionV1)
	}
	if body.Guardrails.MaxSourceBytes != contract.MaxSourceCodeBytes ||
		body.Guardrails.MaxStdinBytes != contract.MaxCustomRunStdinBytes ||
		body.Guardrails.MaxStdoutBytes != contract.MaxCustomRunStdoutBytes ||
		body.Guardrails.MaxStderrBytes != contract.MaxCustomRunStderrBytes ||
		body.Guardrails.MaxCompileOutputBytes != contract.MaxCompileMessageBytes {
		t.Fatalf("unexpected guardrails: %+v", body.Guardrails)
	}

	wantIDs := []contract.LanguageID{
		contract.LangCPP17,
		contract.LangCPP20,
		contract.LangPython3,
		contract.LangJava21,
		contract.LangGo,
	}
	if len(body.Languages) != len(wantIDs) {
		t.Fatalf("languages len = %d, want %d (%+v)", len(body.Languages), len(wantIDs), body.Languages)
	}
	for i, wantID := range wantIDs {
		l := body.Languages[i]
		if l.ID != wantID {
			t.Fatalf("languages[%d].id = %q, want %q", i, l.ID, wantID)
		}
		if l.Name == "" || l.Compiler == "" || l.Runtime == "" || l.SourceFile == "" {
			t.Fatalf("languages[%d] missing toolchain metadata: %+v", i, l)
		}
		if l.MaxSourceBytes != contract.MaxSourceCodeBytes ||
			l.MaxStdinBytes != contract.MaxCustomRunStdinBytes ||
			l.MaxStdoutBytes != contract.MaxCustomRunStdoutBytes ||
			l.MaxStderrBytes != contract.MaxCustomRunStderrBytes ||
			l.MaxCompileOutputBytes != contract.MaxCompileMessageBytes ||
			l.CompileMemoryLimitKB != 1024*1024 ||
			l.CompileWallLimitMS != 20000 {
			t.Fatalf("languages[%d] (%s) unexpected limits: %+v", i, l.ID, l)
		}
	}
}

func TestLanguages_Python3_AC(t *testing.T) {
	env := setupEnv(t)
	src := `import os, sys
assert os.environ.get("PYTHONDONTWRITEBYTECODE") == "1"
assert os.environ.get("PYTHONNOUSERSITE") == "1"
assert os.environ.get("PYTHONHASHSEED") == "0"
a, b = map(int, sys.stdin.read().split())
print(a + b)
`
	ev := env.enqueueCustomRun(t, "py3-ac", contract.CustomRunPayload{
		Language:      contract.LangPython3,
		SourceCode:    src,
		TimeLimitMS:   2000,
		MemoryLimitKB: 65536,
		Stdin:         "17 25\n",
	})

	if ev.Verdict != contract.VerdictAC {
		t.Fatalf("verdict = %s, want AC (event=%+v stderr=%v)", ev.Verdict, ev, ev.Stderr)
	}
	if ev.Compile == nil || !ev.Compile.OK {
		t.Fatalf("expected compile.ok=true, got %+v", ev.Compile)
	}
	if ev.ExitCode == nil || *ev.ExitCode != 0 {
		t.Fatalf("exit_code = %v, want 0", ev.ExitCode)
	}
	if ev.Stdout == nil || *ev.Stdout != "42\n" {
		t.Fatalf("stdout = %q, want \"42\\n\"", *ev.Stdout)
	}
	if ev.Summary == nil || ev.Summary.MemoryKB <= 0 {
		t.Fatalf("expected positive summary.memory_kb, got %+v", ev.Summary)
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPending(t)
}

func TestLanguages_Python3_CE_SyntaxError(t *testing.T) {
	env := setupEnv(t)
	ev := env.enqueueCustomRun(t, "py3-ce", contract.CustomRunPayload{
		Language:      contract.LangPython3,
		SourceCode:    "def broken(:\n    print('never runs')\n",
		TimeLimitMS:   2000,
		MemoryLimitKB: 65536,
	})

	if ev.Verdict != contract.VerdictCE {
		t.Fatalf("verdict = %s, want CE (event=%+v)", ev.Verdict, ev)
	}
	if ev.Compile == nil || ev.Compile.OK {
		t.Fatalf("expected compile.ok=false, got %+v", ev.Compile)
	}
	if !strings.Contains(ev.Compile.Message, "SyntaxError") {
		t.Fatalf("expected SyntaxError in compile message, got %q", ev.Compile.Message)
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPending(t)
}

func TestLanguages_Python3_TLE(t *testing.T) {
	env := setupEnv(t)

	evCPU := env.enqueueCustomRun(t, "py3-tle-cpu", contract.CustomRunPayload{
		Language:      contract.LangPython3,
		SourceCode:    "x = 0\nwhile True:\n    x += 1\n",
		TimeLimitMS:   500,
		MemoryLimitKB: 65536,
	})
	if evCPU.Verdict != contract.VerdictTLE {
		t.Fatalf("python3 CPU busy-loop verdict = %s, want TLE (event=%+v)", evCPU.Verdict, evCPU)
	}

	start := time.Now()
	evWall := env.enqueueCustomRun(t, "py3-tle-wall", contract.CustomRunPayload{
		Language:      contract.LangPython3,
		SourceCode:    "import time\ntime.sleep(10)\n",
		TimeLimitMS:   500,
		MemoryLimitKB: 65536,
	})
	elapsed := time.Since(start)
	if evWall.Verdict != contract.VerdictTLE {
		t.Fatalf("python3 wall sleep verdict = %s, want TLE (elapsed=%s event=%+v)", evWall.Verdict, elapsed, evWall)
	}
	if elapsed >= 8*time.Second {
		t.Fatalf("python3 wall TLE took %s (expected termination near 2.5s wall limit)", elapsed)
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPending(t)
}

func TestLanguages_Python3_MLE(t *testing.T) {
	env := setupEnv(t)
	src := `buf = bytearray(64 * 1024 * 1024)
for i in range(0, len(buf), 4096):
    buf[i] = 1
print(len(buf))
`
	ev := env.enqueueCustomRun(t, "py3-mle", contract.CustomRunPayload{
		Language:      contract.LangPython3,
		SourceCode:    src,
		TimeLimitMS:   2000,
		MemoryLimitKB: 32768,
	})

	if ev.Verdict != contract.VerdictMLE {
		t.Fatalf("python3 MLE verdict = %s, want MLE (summary=%+v exit=%v stderr=%v)", ev.Verdict, ev.Summary, ev.ExitCode, ev.Stderr)
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPending(t)
}

func TestLanguages_Python3_RE(t *testing.T) {
	env := setupEnv(t)
	ev := env.enqueueCustomRun(t, "py3-re", contract.CustomRunPayload{
		Language:      contract.LangPython3,
		SourceCode:    "print(1 // 0)\n",
		TimeLimitMS:   2000,
		MemoryLimitKB: 65536,
	})

	if ev.Verdict != contract.VerdictRE {
		t.Fatalf("python3 RE verdict = %s, want RE (event=%+v)", ev.Verdict, ev)
	}
	if ev.ExitCode == nil || *ev.ExitCode == 0 {
		t.Fatalf("expected non-zero exit code, got %v", ev.ExitCode)
	}
	if ev.Stderr == nil || !strings.Contains(*ev.Stderr, "ZeroDivisionError") {
		t.Fatalf("expected ZeroDivisionError in stderr, got %v", ev.Stderr)
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPending(t)
}

func TestLanguages_Java21_AC_WithInnerAndHelperClasses(t *testing.T) {
	env := setupEnv(t)
	src := `import java.util.Scanner;

class HelperAdder {
  static long add(long x, long y) {
    return x + y;
  }
}

public class Main {
  static class Pair {
    final long a;
    final long b;
    Pair(long a, long b) {
      this.a = a;
      this.b = b;
    }
    long sum() {
      return HelperAdder.add(a, b);
    }
  }

  public static void main(String[] args) {
    Scanner sc = new Scanner(System.in);
    Pair p = new Pair(sc.nextLong(), sc.nextLong());
    System.out.println(p.sum());
  }
}
`
	ev := env.enqueueCustomRun(t, "java21-ac", contract.CustomRunPayload{
		Language:      contract.LangJava21,
		SourceCode:    src,
		TimeLimitMS:   3000,
		MemoryLimitKB: 65536,
		Stdin:         "17 25\n",
	})

	if ev.Verdict != contract.VerdictAC {
		t.Fatalf("java21 AC verdict = %s, want AC (compile=%+v exit=%v stderr=%v)", ev.Verdict, ev.Compile, ev.ExitCode, ev.Stderr)
	}
	if ev.Compile == nil || !ev.Compile.OK {
		t.Fatalf("expected compile.ok=true, got %+v", ev.Compile)
	}
	if ev.ExitCode == nil || *ev.ExitCode != 0 {
		t.Fatalf("exit_code = %v, want 0", ev.ExitCode)
	}
	if ev.Stdout == nil || *ev.Stdout != "42\n" {
		t.Fatalf("stdout = %q, want \"42\\n\"", *ev.Stdout)
	}
	if ev.Summary == nil || ev.Summary.MemoryKB <= 0 {
		t.Fatalf("expected positive summary.memory_kb, got %+v", ev.Summary)
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPending(t)
}

func TestLanguages_Java21_CE(t *testing.T) {
	env := setupEnv(t)

	evSyntax := env.enqueueCustomRun(t, "java21-ce-syntax", contract.CustomRunPayload{
		Language:      contract.LangJava21,
		SourceCode:    "public class Main { public static void main(String[] args) { int x = ; } }\n",
		TimeLimitMS:   2000,
		MemoryLimitKB: 65536,
	})
	if evSyntax.Verdict != contract.VerdictCE {
		t.Fatalf("java21 syntax CE verdict = %s, want CE (event=%+v)", evSyntax.Verdict, evSyntax)
	}
	if evSyntax.Compile == nil || evSyntax.Compile.OK || strings.TrimSpace(evSyntax.Compile.Message) == "" {
		t.Fatalf("expected compile.ok=false with diagnostic, got %+v", evSyntax.Compile)
	}

	evWrongClass := env.enqueueCustomRun(t, "java21-ce-no-main", contract.CustomRunPayload{
		Language:      contract.LangJava21,
		SourceCode:    "class WrongName { public static void main(String[] args) {} }\n",
		TimeLimitMS:   2000,
		MemoryLimitKB: 65536,
	})
	if evWrongClass.Verdict != contract.VerdictCE {
		t.Fatalf("java21 missing Main.class verdict = %s, want CE (event=%+v)", evWrongClass.Verdict, evWrongClass)
	}
	if evWrongClass.Compile == nil || evWrongClass.Compile.OK || !strings.Contains(evWrongClass.Compile.Message, "Main.class") {
		t.Fatalf("expected Main.class diagnostic, got %+v", evWrongClass.Compile)
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPending(t)
}

func TestLanguages_Java21_TLE(t *testing.T) {
	env := setupEnv(t)

	evCPU := env.enqueueCustomRun(t, "java21-tle-cpu", contract.CustomRunPayload{
		Language: contract.LangJava21,
		SourceCode: `public class Main {
  static volatile long x = 0;
  public static void main(String[] args) {
    while (true) {
      x++;
    }
  }
}
`,
		TimeLimitMS:   500,
		MemoryLimitKB: 65536,
	})
	if evCPU.Verdict != contract.VerdictTLE {
		t.Fatalf("java21 CPU busy-loop verdict = %s, want TLE (event=%+v)", evCPU.Verdict, evCPU)
	}

	start := time.Now()
	evWall := env.enqueueCustomRun(t, "java21-tle-wall", contract.CustomRunPayload{
		Language: contract.LangJava21,
		SourceCode: `public class Main {
  public static void main(String[] args) throws Exception {
    Thread.sleep(10000);
  }
}
`,
		TimeLimitMS:   500,
		MemoryLimitKB: 65536,
	})
	elapsed := time.Since(start)
	if evWall.Verdict != contract.VerdictTLE {
		t.Fatalf("java21 wall sleep verdict = %s, want TLE (elapsed=%s event=%+v)", evWall.Verdict, elapsed, evWall)
	}
	if elapsed >= 8*time.Second {
		t.Fatalf("java21 wall TLE took %s (expected termination near 2.5s wall limit)", elapsed)
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPending(t)
}

func TestLanguages_Java21_MLE_OutOfMemoryErrorAndCgroupPeak(t *testing.T) {
	env := setupEnv(t)

	// 1. Heap OOM: exceeds -Xmx64m while staying well below the 64+96=160 MiB cgroup ceiling.
	evOOM := env.enqueueCustomRun(t, "java21-mle-oom", contract.CustomRunPayload{
		Language: contract.LangJava21,
		SourceCode: `public class Main {
  public static void main(String[] args) {
    byte[] big = new byte[96 * 1024 * 1024];
    System.out.println(big.length);
  }
}
`,
		TimeLimitMS:   3000,
		MemoryLimitKB: 65536,
	})
	if evOOM.Verdict != contract.VerdictMLE {
		t.Fatalf("java21 OOM verdict = %s, want MLE (exit=%v summary=%+v stderr=%v)", evOOM.Verdict, evOOM.ExitCode, evOOM.Summary, evOOM.Stderr)
	}
	if evOOM.Stderr == nil || !strings.Contains(*evOOM.Stderr, "java.lang.OutOfMemoryError") {
		t.Fatalf("expected java.lang.OutOfMemoryError in stderr, got %v", evOOM.Stderr)
	}

	// 2. Cgroup peak breach: with memory_limit_kb=196608 (-Xmx192m, cgroup=192+96=288 MiB),
	// 150 MiB heap + 160 MiB direct ByteBuffer stay within JVM -Xmx/MaxDirectMemorySize
	// (no OutOfMemoryError) while total physical RSS (~340 MiB) breaches cgroup memory.max.
	evCgroup := env.enqueueCustomRun(t, "java21-mle-cgroup", contract.CustomRunPayload{
		Language: contract.LangJava21,
		SourceCode: `import java.nio.ByteBuffer;
import java.util.ArrayList;
import java.util.List;

public class Main {
  public static void main(String[] args) {
    List<byte[]> heap = new ArrayList<>();
    for (int c = 0; c < 150; c++) {
      byte[] chunk = new byte[1024 * 1024];
      for (int i = 0; i < chunk.length; i += 4096) {
        chunk[i] = (byte) (c + i);
      }
      heap.add(chunk);
    }
    ByteBuffer direct = ByteBuffer.allocateDirect(160 * 1024 * 1024);
    for (int i = 0; i < direct.capacity(); i += 4096) {
      direct.put(i, (byte) i);
    }
    System.out.println(heap.size() + direct.get(0));
  }
}
`,
		TimeLimitMS:   5000,
		MemoryLimitKB: 196608,
	})
	if evCgroup.Verdict != contract.VerdictMLE {
		t.Fatalf("java21 cgroup MLE verdict = %s, want MLE (exit=%v summary=%+v stderr=%v)", evCgroup.Verdict, evCgroup.ExitCode, evCgroup.Summary, evCgroup.Stderr)
	}
	if evCgroup.Stderr != nil && strings.Contains(*evCgroup.Stderr, "java.lang.OutOfMemoryError") {
		t.Fatalf("expected cgroup peak breach rather than Java OutOfMemoryError, got stderr=%q", *evCgroup.Stderr)
	}
	if evCgroup.Summary == nil || evCgroup.Summary.MemoryKB < 196608 {
		t.Fatalf("expected summary.memory_kb >= 196608 KiB for cgroup breach, got %+v", evCgroup.Summary)
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPending(t)
}

func TestLanguages_Java21_RE(t *testing.T) {
	env := setupEnv(t)
	ev := env.enqueueCustomRun(t, "java21-re", contract.CustomRunPayload{
		Language: contract.LangJava21,
		SourceCode: `public class Main {
  public static void main(String[] args) {
    throw new IllegalStateException("boom");
  }
}
`,
		TimeLimitMS:   2000,
		MemoryLimitKB: 65536,
	})

	if ev.Verdict != contract.VerdictRE {
		t.Fatalf("java21 RE verdict = %s, want RE (event=%+v)", ev.Verdict, ev)
	}
	if ev.ExitCode == nil || *ev.ExitCode == 0 {
		t.Fatalf("expected non-zero exit code, got %v", ev.ExitCode)
	}
	if ev.Stderr == nil || !strings.Contains(*ev.Stderr, "IllegalStateException") {
		t.Fatalf("expected IllegalStateException in stderr, got %v", ev.Stderr)
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPending(t)
}

func TestLanguages_Go_AC(t *testing.T) {
	env := setupEnv(t)
	src := `package main

import (
	"fmt"
	"runtime"
	"runtime/debug"
	"sort"
)

func main() {
	if got := runtime.GOMAXPROCS(0); got != 1 {
		panic(fmt.Sprintf("GOMAXPROCS=%d, want 1", got))
	}
	if lim := debug.SetMemoryLimit(-1); lim != 57042534 {
		panic(fmt.Sprintf("GOMEMLIMIT=%d, want 57042534", lim))
	}
	var a, b int64
	if _, err := fmt.Scan(&a, &b); err != nil {
		panic(err)
	}
	nums := []int64{b, a}
	sort.Slice(nums, func(i, j int) bool { return nums[i] < nums[j] })
	fmt.Println(nums[0] + nums[1])
}
`
	ev := env.enqueueCustomRun(t, "go-ac", contract.CustomRunPayload{
		Language:      contract.LangGo,
		SourceCode:    src,
		TimeLimitMS:   2000,
		MemoryLimitKB: 65536,
		Stdin:         "17 25\n",
	})

	if ev.Verdict != contract.VerdictAC {
		t.Fatalf("go AC verdict = %s, want AC (compile=%+v exit=%v stderr=%v)", ev.Verdict, ev.Compile, ev.ExitCode, ev.Stderr)
	}
	if ev.Compile == nil || !ev.Compile.OK {
		t.Fatalf("expected compile.ok=true, got %+v", ev.Compile)
	}
	if ev.ExitCode == nil || *ev.ExitCode != 0 {
		t.Fatalf("exit_code = %v, want 0", ev.ExitCode)
	}
	if ev.Stdout == nil || *ev.Stdout != "42\n" {
		t.Fatalf("stdout = %q, want \"42\\n\"", *ev.Stdout)
	}
	if ev.Summary == nil || ev.Summary.MemoryKB <= 0 {
		t.Fatalf("expected positive summary.memory_kb, got %+v", ev.Summary)
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPending(t)
}

func TestLanguages_Go_CE(t *testing.T) {
	env := setupEnv(t)
	ev := env.enqueueCustomRun(t, "go-ce", contract.CustomRunPayload{
		Language:      contract.LangGo,
		SourceCode:    "package main\nfunc main() { undefinedSymbol() }\n",
		TimeLimitMS:   2000,
		MemoryLimitKB: 65536,
	})

	if ev.Verdict != contract.VerdictCE {
		t.Fatalf("go CE verdict = %s, want CE (event=%+v)", ev.Verdict, ev)
	}
	if ev.Compile == nil || ev.Compile.OK || !strings.Contains(ev.Compile.Message, "undefined") {
		t.Fatalf("expected compile.ok=false with undefined symbol diagnostic, got %+v", ev.Compile)
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPending(t)
}

func TestLanguages_Go_TLE(t *testing.T) {
	env := setupEnv(t)

	evCPU := env.enqueueCustomRun(t, "go-tle-cpu", contract.CustomRunPayload{
		Language: contract.LangGo,
		SourceCode: `package main
import "sync/atomic"
var sink uint64
func main() {
	var i uint64
	for {
		i++
		if i&0xffff == 0 {
			atomic.StoreUint64(&sink, i)
		}
	}
}
`,
		TimeLimitMS:   500,
		MemoryLimitKB: 65536,
	})
	if evCPU.Verdict != contract.VerdictTLE {
		t.Fatalf("go CPU busy-loop verdict = %s, want TLE (event=%+v)", evCPU.Verdict, evCPU)
	}

	start := time.Now()
	evWall := env.enqueueCustomRun(t, "go-tle-wall", contract.CustomRunPayload{
		Language: contract.LangGo,
		SourceCode: `package main
import "time"
func main() {
	time.Sleep(10 * time.Second)
}
`,
		TimeLimitMS:   500,
		MemoryLimitKB: 65536,
	})
	elapsed := time.Since(start)
	if evWall.Verdict != contract.VerdictTLE {
		t.Fatalf("go wall sleep verdict = %s, want TLE (elapsed=%s event=%+v)", evWall.Verdict, elapsed, evWall)
	}
	if elapsed >= 8*time.Second {
		t.Fatalf("go wall TLE took %s (expected termination near 2.5s wall limit)", elapsed)
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPending(t)
}

func TestLanguages_Go_MLE(t *testing.T) {
	env := setupEnv(t)
	src := `package main

import "fmt"

var keep []byte

func main() {
	keep = make([]byte, 64<<20)
	for i := 0; i < len(keep); i += 4096 {
		keep[i] = byte(i)
	}
	fmt.Println(keep[len(keep)-4096])
}
`
	ev := env.enqueueCustomRun(t, "go-mle", contract.CustomRunPayload{
		Language:      contract.LangGo,
		SourceCode:    src,
		TimeLimitMS:   2000,
		MemoryLimitKB: 32768,
	})

	if ev.Verdict != contract.VerdictMLE {
		t.Fatalf("go MLE verdict = %s, want MLE (summary=%+v exit=%v stderr=%v)", ev.Verdict, ev.Summary, ev.ExitCode, ev.Stderr)
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPending(t)
}

func TestLanguages_Go_RE(t *testing.T) {
	env := setupEnv(t)
	ev := env.enqueueCustomRun(t, "go-re", contract.CustomRunPayload{
		Language:      contract.LangGo,
		SourceCode:    "package main\nfunc main() { panic(\"boom\") }\n",
		TimeLimitMS:   2000,
		MemoryLimitKB: 65536,
	})

	if ev.Verdict != contract.VerdictRE {
		t.Fatalf("go RE verdict = %s, want RE (event=%+v)", ev.Verdict, ev)
	}
	if ev.ExitCode == nil || *ev.ExitCode == 0 {
		t.Fatalf("expected non-zero exit code, got %v", ev.ExitCode)
	}
	if ev.Stderr == nil || !strings.Contains(*ev.Stderr, "panic: boom") {
		t.Fatalf("expected panic: boom in stderr, got %v", ev.Stderr)
	}

	env.assertNoCachedFiles(t)
	env.assertZeroPending(t)
}
