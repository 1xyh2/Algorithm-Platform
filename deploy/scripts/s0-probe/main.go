package main

import (
	"context"
	"flag"
	"fmt"
	"os"
	"strings"
	"time"

	"github.com/criyle/go-judge/pb"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/status"
	"google.golang.org/protobuf/types/known/emptypb"
)

const (
	mib = uint64(1024 * 1024)
	sec = uint64(time.Second)
)

func main() {
	addr := flag.String("addr", "judge-sandbox:5051", "judge-sandbox gRPC address")
	token := flag.String("token", "", "judge-sandbox bearer auth token")
	mode := flag.String("mode", "full", "probe mode: full, quick, or sleep")
	testcaseFile := flag.String("testcase-file", "/data/testcases/smoke/sample.in", "mounted testcase path under -src-prefix")
	flag.Parse()

	if *token == "" {
		*token = os.Getenv("JUDGE_SANDBOX_AUTH_TOKEN")
	}
	if *token == "" {
		fatalf("missing auth token (-token or JUDGE_SANDBOX_AUTH_TOKEN)")
	}

	conn, err := grpc.NewClient(*addr, grpc.WithTransportCredentials(insecure.NewCredentials()))
	if err != nil {
		fatalf("dial %s: %v", *addr, err)
	}
	defer conn.Close()

	client := pb.NewExecutorClient(conn)

	if *mode == "sleep" {
		runSleepProbe(client, *token)
		return
	}

	checkAuthRejection(client, *token)
	checkCpp(client, *token, "c++17")

	if *mode == "quick" {
		fmt.Println("[PASS] Quick gRPC probe succeeded")
		return
	}

	checkCpp(client, *token, "c++20")
	checkTestlib(client, *token)
	checkPython3(client, *token)
	checkJava21(client, *token)
	checkGo(client, *token)
	checkTestcaseIsolationAndLocalFile(client, *token, *testcaseFile)
	checkMemoryLimitNoSwap(client, *token)
	checkSandboxNoNetwork(client, *token)

	fmt.Println("[PASS] All S0 gRPC sandbox probes succeeded")
}

func authCtx(token string, timeout time.Duration) (context.Context, context.CancelFunc) {
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	if token != "" {
		ctx = metadata.AppendToOutgoingContext(ctx, "authorization", "Bearer "+token)
	}
	return ctx, cancel
}

func memFile(s string) *pb.Request_File {
	return pb.Request_File_builder{
		Memory: pb.Request_MemoryFile_builder{Content: []byte(s)}.Build(),
	}.Build()
}

func localFile(src string) *pb.Request_File {
	return pb.Request_File_builder{
		Local: pb.Request_LocalFile_builder{Src: src}.Build(),
	}.Build()
}

func cachedFile(id string) *pb.Request_File {
	return pb.Request_File_builder{
		Cached: pb.Request_CachedFile_builder{FileID: id}.Build(),
	}.Build()
}

func pipeOut(name string, maxBytes int64) *pb.Request_File {
	return pb.Request_File_builder{
		Pipe: pb.Request_PipeCollector_builder{Name: name, Max: maxBytes}.Build(),
	}.Build()
}

func copyOutFile(name string) *pb.Request_CmdCopyOutFile {
	return pb.Request_CmdCopyOutFile_builder{Name: name}.Build()
}

func execSingle(client pb.ExecutorClient, token string, timeout time.Duration, cmd *pb.Request_CmdType) *pb.Response_Result {
	ctx, cancel := authCtx(token, timeout)
	defer cancel()
	resp, err := client.Exec(ctx, pb.Request_builder{
		Cmd: []*pb.Request_CmdType{cmd},
	}.Build())
	if err != nil {
		fatalf("Exec RPC failed: %v", err)
	}
	if resp.GetError() != "" {
		fatalf("Exec response error: %s", resp.GetError())
	}
	results := resp.GetResults()
	if len(results) != 1 {
		fatalf("expected 1 result, got %d", len(results))
	}
	return results[0]
}

func deleteCached(client pb.ExecutorClient, token, fileID string) {
	if fileID == "" {
		return
	}
	ctx, cancel := authCtx(token, 10*time.Second)
	defer cancel()
	if _, err := client.FileDelete(ctx, pb.FileID_builder{FileID: fileID}.Build()); err != nil {
		fatalf("FileDelete(%s) failed: %v", fileID, err)
	}
}

func requireAccepted(label string, res *pb.Response_Result) {
	if res.GetStatus() != pb.Response_Result_Accepted {
		fatalf("%s: expected Accepted, got status=%v exit=%d err=%q stdout=%q stderr=%q fileErrors=%v",
			label,
			res.GetStatus(),
			res.GetExitStatus(),
			res.GetError(),
			string(res.GetFiles()["stdout"]),
			string(res.GetFiles()["stderr"]),
			res.GetFileError(),
		)
	}
}

func checkAuthRejection(client pb.ExecutorClient, validToken string) {
	ctx, cancel := authCtx("", 5*time.Second)
	defer cancel()
	if _, err := client.FileList(ctx, &emptypb.Empty{}); status.Code(err) != codes.Unauthenticated {
		fatalf("unauthenticated FileList: expected Unauthenticated, got %v", err)
	}

	ctx2, cancel2 := authCtx(validToken+"-wrong", 5*time.Second)
	defer cancel2()
	if _, err := client.FileList(ctx2, &emptypb.Empty{}); status.Code(err) != codes.Unauthenticated {
		fatalf("wrong-token FileList: expected Unauthenticated, got %v", err)
	}

	ctx3, cancel3 := authCtx("", 5*time.Second)
	defer cancel3()
	_, err := client.Exec(ctx3, pb.Request_builder{
		Cmd: []*pb.Request_CmdType{
			pb.Request_CmdType_builder{
				Args: []string{"/bin/true"},
			}.Build(),
		},
	}.Build())
	if status.Code(err) != codes.Unauthenticated {
		fatalf("unauthenticated Exec: expected Unauthenticated, got %v", err)
	}

	fmt.Println("[PASS] gRPC auth rejects missing and wrong tokens with Unauthenticated")
}

func checkCpp(client pb.ExecutorClient, token, stdFlag string) {
	src := `#include <iostream>
#include <vector>
#include <numeric>
int main() {
  long long a = 0, b = 0;
  if (!(std::cin >> a >> b)) return 1;
  std::vector<long long> v{a, b};
  std::cout << std::accumulate(v.begin(), v.end(), 0LL) << '\n';
  return 0;
}
`
	if stdFlag == "c++20" {
		src = `#include <algorithm>
#include <iostream>
#include <ranges>
#include <vector>
int main() {
  long long a = 0, b = 0;
  if (!(std::cin >> a >> b)) return 1;
  std::vector<long long> v{b, a};
  std::ranges::sort(v);
  std::cout << (v[0] + v[1]) << '\n';
  return 0;
}
`
	}

	compileRes := execSingle(client, token, 30*time.Second, pb.Request_CmdType_builder{
		Args:           []string{"/usr/bin/g++", "-O2", "-std=" + stdFlag, "-fmax-errors=20", "main.cpp", "-o", "main"},
		Env:            []string{"PATH=/usr/bin:/bin"},
		Files:          []*pb.Request_File{memFile(""), pipeOut("stdout", 64*1024), pipeOut("stderr", 64*1024)},
		CpuTimeLimit:   10 * sec,
		ClockTimeLimit: 20 * sec,
		MemoryLimit:    1024 * mib,
		ProcLimit:      32,
		CopyIn:         map[string]*pb.Request_File{"main.cpp": memFile(src)},
		CopyOut:        []*pb.Request_CmdCopyOutFile{copyOutFile("stdout"), copyOutFile("stderr")},
		CopyOutCached:  []*pb.Request_CmdCopyOutFile{copyOutFile("main")},
	}.Build())
	requireAccepted("compile "+stdFlag, compileRes)

	binID := compileRes.GetFileIDs()["main"]
	if binID == "" {
		fatalf("compile %s: missing cached fileID for main", stdFlag)
	}
	defer deleteCached(client, token, binID)

	runRes := execSingle(client, token, 15*time.Second, pb.Request_CmdType_builder{
		Args:           []string{"./main"},
		Env:            []string{"PATH=/usr/bin:/bin"},
		Files:          []*pb.Request_File{memFile("20 22\n"), pipeOut("stdout", 64*1024), pipeOut("stderr", 64*1024)},
		CpuTimeLimit:   2 * sec,
		ClockTimeLimit: 5 * sec,
		MemoryLimit:    128 * mib,
		StackLimit:     128 * mib,
		ProcLimit:      16,
		CopyIn:         map[string]*pb.Request_File{"main": cachedFile(binID)},
	}.Build())
	requireAccepted("run "+stdFlag, runRes)

	if got := strings.TrimSpace(string(runRes.GetFiles()["stdout"])); got != "42" {
		fatalf("run %s: expected stdout '42', got %q", stdFlag, got)
	}
	if runRes.GetMemory() == 0 {
		fatalf("run %s: expected non-zero cgroup memory.peak", stdFlag)
	}
	fmt.Printf("[PASS] %s compile+run verified (time=%dms mem=%dKiB)\n", stdFlag, runRes.GetTime()/1e6, runRes.GetMemory()/1024)
}

func checkTestlib(client pb.ExecutorClient, token string) {
	checkerSrc := `#include <testlib.h>
int main(int argc, char* argv[]) {
  registerTestlibCmd(argc, argv);
  int expected = ans.readInt();
  int actual = ouf.readInt();
  if (actual != expected) {
    quitf(_wa, "expected %d, got %d", expected, actual);
  }
  quitf(_ok, "matched %d", actual);
}
`
	compileRes := execSingle(client, token, 30*time.Second, pb.Request_CmdType_builder{
		Args:           []string{"/usr/bin/g++", "-O2", "-std=c++17", "-I/usr/local/include", "checker.cpp", "-o", "checker"},
		Env:            []string{"PATH=/usr/bin:/bin"},
		Files:          []*pb.Request_File{memFile(""), pipeOut("stdout", 64*1024), pipeOut("stderr", 64*1024)},
		CpuTimeLimit:   10 * sec,
		ClockTimeLimit: 20 * sec,
		MemoryLimit:    1024 * mib,
		ProcLimit:      32,
		CopyIn:         map[string]*pb.Request_File{"checker.cpp": memFile(checkerSrc)},
		CopyOutCached:  []*pb.Request_CmdCopyOutFile{copyOutFile("checker")},
	}.Build())
	requireAccepted("compile testlib checker", compileRes)

	binID := compileRes.GetFileIDs()["checker"]
	defer deleteCached(client, token, binID)

	runRes := execSingle(client, token, 15*time.Second, pb.Request_CmdType_builder{
		Args:           []string{"./checker", "in.txt", "out.txt", "ans.txt"},
		Env:            []string{"PATH=/usr/bin:/bin"},
		Files:          []*pb.Request_File{memFile(""), pipeOut("stdout", 64*1024), pipeOut("stderr", 64*1024)},
		CpuTimeLimit:   5 * sec,
		ClockTimeLimit: 10 * sec,
		MemoryLimit:    256 * mib,
		ProcLimit:      16,
		CopyIn: map[string]*pb.Request_File{
			"checker": cachedFile(binID),
			"in.txt":  memFile("20 22\n"),
			"out.txt": memFile("42\n"),
			"ans.txt": memFile("42\n"),
		},
	}.Build())
	requireAccepted("run testlib checker", runRes)

	if stderr := string(runRes.GetFiles()["stderr"]); !strings.Contains(stderr, "matched 42") {
		fatalf("testlib checker: expected 'matched 42' in stderr, got %q", stderr)
	}
	fmt.Println("[PASS] testlib.h compile+run verified")
}

func checkPython3(client pb.ExecutorClient, token string) {
	src := "import sys\na, b = map(int, sys.stdin.read().split())\nprint(a + b)\n"
	env := []string{
		"PATH=/usr/bin:/bin",
		"PYTHONDONTWRITEBYTECODE=1",
		"PYTHONNOUSERSITE=1",
		"PYTHONHASHSEED=0",
	}

	precheck := execSingle(client, token, 20*time.Second, pb.Request_CmdType_builder{
		Args:           []string{"/usr/bin/python3", "-m", "py_compile", "main.py"},
		Env:            env,
		Files:          []*pb.Request_File{memFile(""), pipeOut("stdout", 64*1024), pipeOut("stderr", 64*1024)},
		CpuTimeLimit:   10 * sec,
		ClockTimeLimit: 20 * sec,
		MemoryLimit:    512 * mib,
		ProcLimit:      16,
		CopyIn:         map[string]*pb.Request_File{"main.py": memFile(src)},
	}.Build())
	requireAccepted("python3 py_compile", precheck)

	runRes := execSingle(client, token, 15*time.Second, pb.Request_CmdType_builder{
		Args:           []string{"/usr/bin/python3", "main.py"},
		Env:            env,
		Files:          []*pb.Request_File{memFile("19 23\n"), pipeOut("stdout", 64*1024), pipeOut("stderr", 64*1024)},
		CpuTimeLimit:   2 * sec,
		ClockTimeLimit: 5 * sec,
		MemoryLimit:    128 * mib,
		ProcLimit:      16,
		CopyIn:         map[string]*pb.Request_File{"main.py": memFile(src)},
	}.Build())
	requireAccepted("run python3", runRes)

	if got := strings.TrimSpace(string(runRes.GetFiles()["stdout"])); got != "42" {
		fatalf("run python3: expected stdout '42', got %q", got)
	}
	fmt.Printf("[PASS] python3 py_compile+run verified (time=%dms mem=%dKiB)\n", runRes.GetTime()/1e6, runRes.GetMemory()/1024)
}

func checkJava21(client pb.ExecutorClient, token string) {
	src := `import java.util.Scanner;
public class Main {
  public static void main(String[] args) {
    Scanner sc = new Scanner(System.in);
    long a = sc.nextLong();
    long b = sc.nextLong();
    System.out.println(a + b);
  }
}
`
	compileRes := execSingle(client, token, 30*time.Second, pb.Request_CmdType_builder{
		Args:              []string{"/usr/bin/javac", "-encoding", "UTF-8", "-J-Xmx512m", "-J-XX:+UseSerialGC", "Main.java"},
		Env:               []string{"PATH=/usr/bin:/bin"},
		Files:             []*pb.Request_File{memFile(""), pipeOut("stdout", 64*1024), pipeOut("stderr", 64*1024)},
		CpuTimeLimit:      15 * sec,
		ClockTimeLimit:    20 * sec,
		MemoryLimit:       1024 * mib,
		ProcLimit:         64,
		AddressSpaceLimit: false,
		CopyIn:            map[string]*pb.Request_File{"Main.java": memFile(src)},
		CopyOutCached:     []*pb.Request_CmdCopyOutFile{copyOutFile("Main.class")},
	}.Build())
	requireAccepted("compile java21", compileRes)

	classID := compileRes.GetFileIDs()["Main.class"]
	if classID == "" {
		fatalf("compile java21: missing cached fileID for Main.class")
	}
	defer deleteCached(client, token, classID)

	runRes := execSingle(client, token, 15*time.Second, pb.Request_CmdType_builder{
		Args: []string{
			"/usr/bin/java",
			"-XX:+UseSerialGC",
			"-XX:ActiveProcessorCount=1",
			"-XX:CICompilerCount=2",
			"-Xmx128m",
			"-XX:MaxMetaspaceSize=64m",
			"-XX:ReservedCodeCacheSize=64m",
			"-XX:CompressedClassSpaceSize=64m",
			"-Djava.security.egd=file:/dev/urandom",
			"Main",
		},
		Env:               []string{"PATH=/usr/bin:/bin"},
		Files:             []*pb.Request_File{memFile("30 12\n"), pipeOut("stdout", 64*1024), pipeOut("stderr", 64*1024)},
		CpuTimeLimit:      3 * sec,
		ClockTimeLimit:    6 * sec,
		MemoryLimit:       (128 + 96) * mib,
		ProcLimit:         64,
		AddressSpaceLimit: false,
		CopyIn:            map[string]*pb.Request_File{"Main.class": cachedFile(classID)},
	}.Build())
	requireAccepted("run java21", runRes)

	if got := strings.TrimSpace(string(runRes.GetFiles()["stdout"])); got != "42" {
		fatalf("run java21: expected stdout '42', got %q", got)
	}
	if runRes.GetMemory() == 0 {
		fatalf("run java21: expected non-zero cgroup memory.peak")
	}
	fmt.Printf("[PASS] java21 javac+java (SerialGC, no RLIMIT_AS) verified (time=%dms mem=%dKiB)\n", runRes.GetTime()/1e6, runRes.GetMemory()/1024)
}

func checkGo(client pb.ExecutorClient, token string) {
	src := `package main
import (
	"container/list"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"regexp"
)
func main() {
	var a, b int64
	fmt.Scan(&a, &b)
	_ = list.New()
	_ = json.Valid([]byte("[]"))
	_ = regexp.MustCompile("^[0-9]+$")
	_ = hex.EncodeToString([]byte{byte(a + b)})
	fmt.Println(a + b)
}
`
	start := time.Now()
	compileRes := execSingle(client, token, 30*time.Second, pb.Request_CmdType_builder{
		Args: []string{"/usr/local/go/bin/go", "build", "-o", "main", "main.go"},
		Env: []string{
			"PATH=/usr/local/go/bin:/usr/bin:/bin",
			"CGO_ENABLED=0",
			"GOMAXPROCS=2",
			"GOCACHE=/opt/gocache",
			"GOPATH=/tmp/gopath",
			"HOME=/tmp",
		},
		Files:             []*pb.Request_File{memFile(""), pipeOut("stdout", 64*1024), pipeOut("stderr", 64*1024)},
		CpuTimeLimit:      15 * sec,
		ClockTimeLimit:    20 * sec,
		MemoryLimit:       1024 * mib,
		ProcLimit:         64,
		AddressSpaceLimit: false,
		CopyIn:            map[string]*pb.Request_File{"main.go": memFile(src)},
		CopyOutCached:     []*pb.Request_CmdCopyOutFile{copyOutFile("main")},
	}.Build())
	compileElapsed := time.Since(start)
	requireAccepted("compile go", compileRes)

	binID := compileRes.GetFileIDs()["main"]
	if binID == "" {
		fatalf("compile go: missing cached fileID for main")
	}
	defer deleteCached(client, token, binID)

	runRes := execSingle(client, token, 15*time.Second, pb.Request_CmdType_builder{
		Args: []string{"./main"},
		Env: []string{
			"PATH=/usr/bin:/bin",
			"GOMAXPROCS=1",
			"GOMEMLIMIT=114085068",
		},
		Files:             []*pb.Request_File{memFile("40 2\n"), pipeOut("stdout", 64*1024), pipeOut("stderr", 64*1024)},
		CpuTimeLimit:      2 * sec,
		ClockTimeLimit:    5 * sec,
		MemoryLimit:       128 * mib,
		ProcLimit:         32,
		AddressSpaceLimit: false,
		CopyIn:            map[string]*pb.Request_File{"main": cachedFile(binID)},
	}.Build())
	requireAccepted("run go", runRes)

	if got := strings.TrimSpace(string(runRes.GetFiles()["stdout"])); got != "42" {
		fatalf("run go: expected stdout '42', got %q", got)
	}
	if runRes.GetMemory() == 0 {
		fatalf("run go: expected non-zero cgroup memory.peak")
	}
	fmt.Printf("[PASS] go build+run (warmed GOCACHE, no RLIMIT_AS) verified (compile=%dms run=%dms mem=%dKiB)\n",
		compileElapsed.Milliseconds(), runRes.GetTime()/1e6, runRes.GetMemory()/1024)
}

func checkTestcaseIsolationAndLocalFile(client pb.ExecutorClient, token, testcasePath string) {
	// 1. Sandboxed user code must NOT be able to access /data/testcases directly.
	probeSrc := fmt.Sprintf(`import os, sys
p = %q
if os.path.exists('/data/testcases') or os.path.exists(p):
    print('EXPOSED')
    sys.exit(2)
print('ISOLATED')
`, testcasePath)

	isoRes := execSingle(client, token, 15*time.Second, pb.Request_CmdType_builder{
		Args:           []string{"/usr/bin/python3", "probe.py"},
		Env:            []string{"PATH=/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE=1"},
		Files:          []*pb.Request_File{memFile(""), pipeOut("stdout", 64*1024), pipeOut("stderr", 64*1024)},
		CpuTimeLimit:   2 * sec,
		ClockTimeLimit: 5 * sec,
		MemoryLimit:    128 * mib,
		ProcLimit:      16,
		CopyIn:         map[string]*pb.Request_File{"probe.py": memFile(probeSrc)},
	}.Build())
	requireAccepted("testcases isolation probe", isoRes)
	if got := strings.TrimSpace(string(isoRes.GetFiles()["stdout"])); got != "ISOLATED" {
		fatalf("testcases isolation probe: expected ISOLATED, got %q", got)
	}

	// 2. LocalFile copyIn via -src-prefix=/data/testcases must succeed.
	sumSrc := "import sys\na, b = map(int, sys.stdin.read().split())\nprint(a + b)\n"
	localRes := execSingle(client, token, 15*time.Second, pb.Request_CmdType_builder{
		Args:           []string{"/usr/bin/python3", "sum.py"},
		Env:            []string{"PATH=/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE=1"},
		Files:          []*pb.Request_File{localFile(testcasePath), pipeOut("stdout", 64*1024), pipeOut("stderr", 64*1024)},
		CpuTimeLimit:   2 * sec,
		ClockTimeLimit: 5 * sec,
		MemoryLimit:    128 * mib,
		ProcLimit:      16,
		CopyIn:         map[string]*pb.Request_File{"sum.py": memFile(sumSrc)},
	}.Build())
	requireAccepted("LocalFile -src-prefix run", localRes)
	if got := strings.TrimSpace(string(localRes.GetFiles()["stdout"])); got != "99" {
		fatalf("LocalFile -src-prefix run: expected stdout '99', got %q", got)
	}

	// 3. LocalFile outside -src-prefix (including path traversal) must be rejected with InvalidArgument.
	for _, badPath := range []string{"/etc/hostname", "/data/testcases/../etc/hostname"} {
		ctx, cancel := authCtx(token, 10*time.Second)
		_, badErr := client.Exec(ctx, pb.Request_builder{
			Cmd: []*pb.Request_CmdType{
				pb.Request_CmdType_builder{
					Args:           []string{"/usr/bin/python3", "-c", "import sys; print(sys.stdin.read())"},
					Env:            []string{"PATH=/usr/bin:/bin"},
					Files:          []*pb.Request_File{localFile(badPath), pipeOut("stdout", 4096), pipeOut("stderr", 4096)},
					CpuTimeLimit:   2 * sec,
					ClockTimeLimit: 5 * sec,
					MemoryLimit:    128 * mib,
					ProcLimit:      16,
				}.Build(),
			},
		}.Build())
		cancel()
		if status.Code(badErr) != codes.InvalidArgument {
			fatalf("LocalFile(%q) outside -src-prefix: expected InvalidArgument, got code=%v err=%v",
				badPath, status.Code(badErr), badErr)
		}
	}

	fmt.Println("[PASS] /data/testcases hidden from sandbox while -src-prefix LocalFile works and rejects invalid paths with InvalidArgument")
}

func checkMemoryLimitNoSwap(client pb.ExecutorClient, token string) {
	// Touch 64 MiB of physical pages under a 32 MiB cgroup memory.max with memory.swap.max=0.
	mleSrc := `#include <cstdlib>
int main() {
  const size_t n = 64 * 1024 * 1024;
  volatile char* p = static_cast<volatile char*>(std::malloc(n));
  if (!p) return 2;
  for (size_t i = 0; i < n; i += 4096) {
    p[i] = static_cast<char>(i);
  }
  return p[n - 4096] == 0 ? 0 : 1;
}
`
	compileRes := execSingle(client, token, 30*time.Second, pb.Request_CmdType_builder{
		Args:           []string{"/usr/bin/g++", "-O0", "-std=c++17", "mle.cpp", "-o", "mle"},
		Env:            []string{"PATH=/usr/bin:/bin"},
		Files:          []*pb.Request_File{memFile(""), pipeOut("stdout", 64*1024), pipeOut("stderr", 64*1024)},
		CpuTimeLimit:   10 * sec,
		ClockTimeLimit: 20 * sec,
		MemoryLimit:    512 * mib,
		ProcLimit:      32,
		CopyIn:         map[string]*pb.Request_File{"mle.cpp": memFile(mleSrc)},
		CopyOutCached:  []*pb.Request_CmdCopyOutFile{copyOutFile("mle")},
	}.Build())
	requireAccepted("compile mle probe", compileRes)

	binID := compileRes.GetFileIDs()["mle"]
	defer deleteCached(client, token, binID)

	runRes := execSingle(client, token, 15*time.Second, pb.Request_CmdType_builder{
		Args:           []string{"./mle"},
		Env:            []string{"PATH=/usr/bin:/bin"},
		Files:          []*pb.Request_File{memFile(""), pipeOut("stdout", 4096), pipeOut("stderr", 4096)},
		CpuTimeLimit:   2 * sec,
		ClockTimeLimit: 5 * sec,
		MemoryLimit:    32 * mib,
		ProcLimit:      16,
		CopyIn:         map[string]*pb.Request_File{"mle": cachedFile(binID)},
	}.Build())
	if runRes.GetStatus() != pb.Response_Result_MemoryLimitExceeded {
		fatalf("cgroup MLE probe: expected MemoryLimitExceeded, got status=%v exit=%d mem=%d",
			runRes.GetStatus(), runRes.GetExitStatus(), runRes.GetMemory())
	}
	fmt.Printf("[PASS] cgroup v2 memory.max + memory.swap.max=0 enforced MLE (peak=%dKiB)\n", runRes.GetMemory()/1024)
}

func checkSandboxNoNetwork(client pb.ExecutorClient, token string) {
	netSrc := `import errno, socket, sys
s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
s.settimeout(2)
try:
    s.connect(("1.1.1.1", 443))
    print("CONNECTED")
    sys.exit(2)
except OSError as e:
    if isinstance(e, TimeoutError) or e.errno != errno.ENETUNREACH:
        print(f"UNEXPECTED:{type(e).__name__}:errno={e.errno}:{e}", file=sys.stderr)
        sys.exit(3)
    print(f"BLOCKED:ENETUNREACH:{e.errno}")
`
	res := execSingle(client, token, 15*time.Second, pb.Request_CmdType_builder{
		Args:           []string{"/usr/bin/python3", "net.py"},
		Env:            []string{"PATH=/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE=1"},
		Files:          []*pb.Request_File{memFile(""), pipeOut("stdout", 4096), pipeOut("stderr", 4096)},
		CpuTimeLimit:   2 * sec,
		ClockTimeLimit: 5 * sec,
		MemoryLimit:    128 * mib,
		ProcLimit:      16,
		CopyIn:         map[string]*pb.Request_File{"net.py": memFile(netSrc)},
	}.Build())
	requireAccepted("sandbox network isolation probe", res)
	out := strings.TrimSpace(string(res.GetFiles()["stdout"]))
	if !strings.HasPrefix(out, "BLOCKED:ENETUNREACH:") {
		fatalf("sandbox network isolation probe: expected BLOCKED:ENETUNREACH:<errno>, got %q (stderr=%q)",
			out, string(res.GetFiles()["stderr"]))
	}
	fmt.Printf("[PASS] sandboxed code cannot reach public internet (%s)\n", out)
}

func runSleepProbe(client pb.ExecutorClient, token string) {
	res := execSingle(client, token, 15*time.Second, pb.Request_CmdType_builder{
		Args:           []string{"/usr/bin/python3", "-c", "import time; time.sleep(2.5)"},
		Env:            []string{"PATH=/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE=1"},
		Files:          []*pb.Request_File{memFile(""), pipeOut("stdout", 4096), pipeOut("stderr", 4096)},
		CpuTimeLimit:   5 * sec,
		ClockTimeLimit: 10 * sec,
		MemoryLimit:    128 * mib,
		ProcLimit:      16,
	}.Build())
	requireAccepted("sleep probe for per-run cgroup inspection", res)
}

func fatalf(format string, args ...any) {
	fmt.Fprintf(os.Stderr, "[FAIL] "+format+"\n", args...)
	os.Exit(1)
}
