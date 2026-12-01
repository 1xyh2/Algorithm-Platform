# 多语言 OJ 判题沙箱与资源计量技术调研

> **关联议题**：[`1xyh2/Algorithm-Platform#2`](https://github.com/1xyh2/Algorithm-Platform/issues/2)  
> **调研范围**：对比 `criyle/go-judge`、`ioi/isolate`、`google/nsjail` 与 Docker Container-per-Run 四种沙箱方案，面向部署在单台/轻量级 Linux 服务器（Docker Compose、约 30–200 并发用户）上的独立可复用 Go `Judge Engine`（`services/judge-engine`），安全编译与执行 **C++、Python、Java、Go** 代码，服务于 `Submission` 判题、`Custom Run` 自测与 `Test Case Generator` 造数。  
> **信息来源原则**：本文所有机制、参数与限制结论均直接核验自官方仓库源码、手册页与内核/语言运行时一手文档。

---

## 1. 结论速览（Executive Summary）

- **首选推荐：采用 `criyle/go-judge` 作为独立沙箱执行守护进程（Docker Compose 同编排 sidecar/内部服务），由 `services/judge-engine`（非特权 Go 服务）通过 gRPC 调用。**
- **核心理由**：
  1. **Docker + cgroup v2 零摩擦**：`go-judge` 在无 `systemd` 的容器内自动执行 cgroup v2 嵌套迁移（将当前进程移入子 cgroup `api`，满足内核 *no internal processes* 规则），开箱支持 `memory.peak`、`memory.swap.max=0`、`cpu.stat` 与 `pids.max`；相比之下，`isolate` 默认依赖 `systemd` + `isolate-cg-keeper`，`nsjail` 明确要求 root + `--cgroupns=host`。
  2. **最小权限职责分离**：只有无外部暴露的沙箱容器（`go-judge` + 四语言工具链镜像）需要 `--privileged`（或受控 capabilities），而对外处理 HTTP/MQ/测试数据的 Go `Judge Engine` 编排层完全以**非特权**运行。
  3. **多语言内存计量正确性**：`go-judge` 在启用 cgroup 时默认**不设置 `RLIMIT_AS`**，直接通过 cgroup v2 `memory.max` + `memory.peak`（Linux >= 5.19）计量物理内存峰值，从根本上避免 Java（HotSpot JVM）和 Go 运行时因大额虚拟地址空间预留而触发误杀。
  4. **高并发与 Go 生态原生契合**：预派生容器池（pre-forked containers）+ 缓存 cgroup 池 + `/dev/shm` 文件缓存（`copyOutCached` 返回 `fileId`）将单次执行框架开销压至约 **2 ms/op**，编译一次即可在 N 个测试点间零拷贝复用产物，且可直接引用官方 `github.com/criyle/go-judge/pb` gRPC 契约。
- **其余方案定位**：
  - **`ioi/isolate`**：IOI/CMS 竞赛级黄金标准，计量同样严谨，但属于 CLI 工具（需 `os/exec` 管理 `box-id` 与文本 `--meta` 文件）、仅提供 5 类系统调用黑名单（非白名单），且在非 `systemd` Docker 中需手动处理 cgroup v2 托管。适合未来若迁移至裸机高严谨度正式竞赛机时作为可替换后端。
  - **`google/nsjail`**：安全隔离原语最强（支持 Kafel 参数级 seccomp-bpf、Core Scheduling），但**原生不提供 OJ 所需的资源计量输出**（源码中 `wait4` 传 `NULL` 不取 `rusage`，退出时直接 `rmdir` 删除 cgroup 不读 `memory.peak`/`cpu.stat`），直接用于 OJ 需二次开发大量包装层。
  - **Docker Container-per-Run**：单次容器创建/销毁开销在数百毫秒级，20 个测试点即引入数秒纯调度延迟，30–200 并发下易打爆 `dockerd`/overlayfs；且挂载 `/var/run/docker.sock` 等价于宿主机 root 权限，安全风险与延迟均不可接受。

---

## 2. 候选方案一手源码与架构拆解

### 2.1 `criyle/go-judge`（底层依赖 `criyle/go-sandbox`）

- **开源协议与语言**：Go 实现，专为 OJ / RCE 场景设计的沙箱服务（[`criyle/go-judge` README](https://github.com/criyle/go-judge/blob/master/README.md)）。
- **核心架构**：
  - 传输层支持 HTTP REST（默认 `:5050`）、WebSocket（`/ws`、`/stream`）及 gRPC（`-enable-grpc`，默认 `:5051`，定义见 [`pb/judge.proto`](https://github.com/criyle/go-judge/blob/master/pb/judge.proto)），并内置 Bearer Token 鉴权（`-auth-token`）与 Prometheus 指标端点（`-enable-metrics`，`:5052/metrics`）（[`cmd/go-judge/config/config.go`](https://github.com/criyle/go-judge/blob/master/cmd/go-judge/config/config.go)）。
  - 执行层基于 `go-sandbox` 的 **预派生容器池（Pre-forked Containers）**：提前创建隔离好的 Linux namespace 容器进程，通过 Unix Domain Socket 传递命令与文件描述符（`SCM_RIGHTS`），每次运行结束后 `reset` 清理 `/w` 与 `/tmp` 并复用容器（[`criyle/go-sandbox` README](https://github.com/criyle/go-sandbox/blob/master/README.md)）。
  - 性能基准：官方在 `go-sandbox` 中给出的 benchmark 显示，每次重新执行完整 `unshare + mount + pivot_root` 约需 **24.2 ms/op**（`BenchmarkUnshareMountPivot`），而预派生容器池 `BenchmarkContainer` 仅需 **2.06 ms/op**，cgroup 操作 `BenchmarkCgroup` 仅需 **0.245 ms/op**（[`criyle/go-sandbox` README#Benchmarks](https://github.com/criyle/go-sandbox/blob/master/README.md#benchmarks)）。
  - 在 Linux >= 5.7 + cgroup v2 环境下，支持 `clone3(CLONE_INTO_CGROUP)` 配合 `vfork` 直接在目标 cgroup 内创建子进程，并维护缓存 cgroup 池（`NewCachedCgroupPoolWithCapacity`）进一步降低开销（[`env/env_cgroup_linux.go`](https://github.com/criyle/go-judge/blob/master/env/env_cgroup_linux.go)）。

### 2.2 `ioi/isolate`

- **开源协议与定位**：C 语言编写（GPLv2+），由 Martin Mareš 与 Bernard Blackham 为 IOI 国际信息学奥赛开发，被 CMS、DOMjudge 等主流竞赛系统广泛采用（[`ioi/isolate` README](https://github.com/ioi/isolate/blob/master/README.md)）。
- **核心架构**：
  - 以 `setuid root` 二进制形式运行，按 `--box-id=<id>` 隔离为不同非特权 UID/GID（配置见 [`default.cf.in`](https://github.com/ioi/isolate/blob/master/default.cf.in)）。
  - 每次执行由调用方串行驱动三个 CLI 生命周期命令：`isolate --cg -b <id> --init` → `isolate --cg -b <id> --run -M <meta> -- <cmd>` → `isolate --cg -b <id> --cleanup`（[`isolate.1.txt`](https://github.com/ioi/isolate/blob/master/isolate.1.txt)）。
  - 通过 `SYS_clone3` 创建隔离命名空间代理进程（`CLONE_NEWIPC | CLONE_NEWNET | CLONE_NEWNS | CLONE_NEWPID`），再在 cgroup v2 下使用 `CLONE_INTO_CGROUP` 启动被测程序（[`isolate.c`](https://github.com/ioi/isolate/blob/master/isolate.c)、[`cg.c`](https://github.com/ioi/isolate/blob/master/cg.c)）。

### 2.3 `google/nsjail`

- **开源协议与定位**：C++ 编写（Apache 2.0），面向通用进程隔离、CTF 托管与 Fuzzing（[`google/nsjail` README](https://github.com/google/nsjail/blob/master/README.md)）。
- **核心架构**：
  - 支持 `LISTEN`、`ONCE`、`EXECVE`、`RERUN` 四种模式及 Protobuf 配置文件（[`config.proto`](https://github.com/google/nsjail/blob/master/config.proto)）。
  - 集成全部现代 Linux 命名空间（`UTS`、`MOUNT`、`PID`、`IPC`、`NET`、`USER`、`CGROUP`、`TIME`），集成 **Kafel** DSL 编写细粒度 seccomp-bpf 规则，支持 Linux >= 5.14 Core Scheduling（`--use_core_scheduling`）防御 SMT 侧信道。
  - **关键短板**：面向“限制进程”而非“判题计量”。源码核验表明：
    - `subproc.cc` 中父进程回收子进程时调用 `wait4(pid, &status, ..., NULL)`，**第四参数 `rusage` 传 `NULL`**，完全不采集用户态/内核态 CPU 时间与 `ru_maxrss`（[`google/nsjail/subproc.cc`](https://github.com/google/nsjail/blob/master/subproc.cc)）。
    - `cgroup2.cc` 中 `finishFromParent()` 在子进程退出后直接 `rmdir()` 删除 cgroup 目录，**不读取 `memory.peak`、`cpu.stat` 或 `memory.events`**（[`google/nsjail/cgroup2.cc`](https://github.com/google/nsjail/blob/master/cgroup2.cc)）。

### 2.4 Docker Container-per-Run（Docker Engine API / `runc`）

- **核心架构**：`Judge Engine` 通过 Docker SDK 调用 `dockerd`（或直接调用 `containerd`/`runc`），每次编译或测试点运行启停一个短期容器（`--network=none --read-only --pids-limit=... --memory=... --memory-swap=...`）（[Docker Resource Constraints](https://docs.docker.com/engine/containers/resource_constraints/)）。
- **核心问题**：
  - **生命周期延迟高**：每个测试点都要经过 `dockerd` → `containerd` → `containerd-shim` → `runc` 创建 overlayfs 挂载层、完整 OCI 命名空间与 cgroup，再回收销毁，典型单次启动与回收开销在数百毫秒量级。若单次 `Submission` 包含 20 个测试点，仅容器编排开销就会消耗数秒；在 30–200 人课堂或比赛突发提交场景下，对单机 I/O 与 `dockerd` 形成严重瓶颈。
  - **无原生 OJ 级精细计量**：`--cpus` 仅限流（`cpu.max` 带宽配额），**不支持累计 CPU 时间上限（CPU Time Limit）自动终止**；容器停止后 `runc` 即清理对应 cgroup，无法直接通过 Docker API 稳定获取毫秒级累计 `cpu.stat` 与精确 `memory.peak`，仍须在容器内嵌套计量包装器。

---

## 3. 安全隔离机制与 Docker 嵌套权限对比

### 3.1 隔离能力细项对比

| 隔离维度 | `criyle/go-judge` | `ioi/isolate` | `google/nsjail` | Docker Container-per-Run |
| :--- | :--- | :--- | :--- | :--- |
| **Linux Namespaces** | Mount (`pivot_root`), PID, IPC, UTS, Net (默认仅 loopback), Cgroup, 可选 User ([`env/env_linux.go`](https://github.com/criyle/go-judge/blob/master/env/env_linux.go)) | Mount, PID, IPC, Net (默认仅 loopback)；无 `CLONE_NEWUSER`/`CLONE_NEWUTS`，靠独立 UID/GID 隔离 ([`isolate.c`](https://github.com/ioi/isolate/blob/master/isolate.c)) | Mount (`pivot_root`/`chroot`), PID, IPC, UTS, Net, User, Cgroup, Time ([`config.proto`](https://github.com/google/nsjail/blob/master/config.proto)) | Mount (overlayfs), PID, IPC, UTS, Net (`--network=none`), Cgroup, 可选 Userns ([Docker Security](https://docs.docker.com/engine/security/)) |
| **Seccomp-BPF 策略** | **白名单（Allowlist）**：内置基于 Moby 默认配置进一步收紧的规则（禁止 `personality`、`ptrace`/跨进程检查、`memfd_create`、设备节点创建、legacy AIO、`io_uring`；限制 `socket` 仅允许 `AF_UNIX/INET/INET6`），支持 `-seccomp-conf` 定制 ([`seccomp/README.md`](https://github.com/criyle/go-judge/blob/master/seccomp/README.md)) | **黑名单（Denylist）**：`syscall_flags` 默认仅屏蔽 5 类跨沙箱信息泄露调用（`keyctl`、`AF_VSOCK`、`flock`/`fcntl` 锁、`io_uring`、i386 兼容架构），不设全量白名单 ([`isolate.1.txt`](https://github.com/ioi/isolate/blob/master/isolate.1.txt)) | **最强可编程白/黑名单**：内嵌 **Kafel** DSL，可按参数值过滤 syscall，并支持 `seccomp_unotify` 与 Core Scheduling ([`README.md`](https://github.com/google/nsjail/blob/master/README.md)) | **白名单**：Docker 默认 seccomp profile 阻止 44+ 高危 syscall，可通过 `--security-opt seccomp=...` 替换 ([Docker Seccomp](https://docs.docker.com/engine/security/seccomp/)) |
| **文件系统隔离** | `mount.yaml` 声明式只读 bind-mount (`/bin`, `/lib`, `/usr`, `/etc/java-21-openjdk` 等) + 限容 `tmpfs` (`/w`, `/tmp` 默认 `128m,4k inodes`) + `maskPath` 屏蔽 `/proc/kcore`、`/proc/keys`、`/sys/firmware` 等 ([`mount.yaml`](https://github.com/criyle/go-judge/blob/master/mount.yaml)) | 默认只读 bind-mount (`/bin`, `/lib`, `/usr`) + 可写 `/box`、`/tmp` + 仅见本用户进程的 `/proc`；支持 `--dir` 精细覆盖 ([`isolate.1.txt`](https://github.com/ioi/isolate/blob/master/isolate.1.txt)) | 完整 `mount` / `bindmount_ro` / `tmpfsmount` + `nosuid,nodev,noexec` 选项 ([`config.proto`](https://github.com/google/nsjail/blob/master/config.proto)) | 镜像只读层 (`--read-only`) + `--tmpfs` 可写目录 + 默认 masked paths |
| **网络隔离** | 默认独立 `CLONE_NEWNET`（无外网网卡，仅隔离 loopback），不可联网 ([`config.go`](https://github.com/criyle/go-judge/blob/master/cmd/go-judge/config/config.go)) | 默认独立 `CLONE_NEWNET`（仅 loopback，除非显式传 `--share-net`）([`isolate.1.txt`](https://github.com/ioi/isolate/blob/master/isolate.1.txt)) | 默认 `clone_newnet: true`（仅隔离环境，无外网）([`config.proto`](https://github.com/google/nsjail/blob/master/config.proto)) | 需显式指定 `--network=none` |
| **Cgroup v2 支持** | 原生支持 v1 与 v2：`memory.max`、`memory.swap.max=0`、`memory.peak`、`cpu.stat`、`pids.max`、`pids.peak`、`cpu.max`、`cpuset.cpus` ([`go-sandbox/pkg/cgroup/v2_linux.go`](https://github.com/criyle/go-sandbox/blob/master/pkg/cgroup/v2_linux.go)) | 仅支持 **cgroup v2**（v2.x）：`memory.max`、`memory.swap.max=0`、`memory.peak`、`memory.events` (`oom_kill`)、`cpu.stat`、`cgroup.kill`、`cpuset` ([`cg.c`](https://github.com/ioi/isolate/blob/master/cg.c)) | 支持 v1 与 v2：`memory.max`、`memory.swap.max`、`pids.max`、`cpu.max` ([`cgroup2.cc`](https://github.com/google/nsjail/blob/master/cgroup2.cc)) | 由 `runc`/`containerd` 原生管理 cgroup v2 ([Docker Resource Constraints](https://docs.docker.com/engine/containers/resource_constraints/)) |

### 3.2 在 Docker Compose 容器内运行时的 Linux 权限与 cgroup v2 委托

Linux 内核 cgroup v2 强制执行 **No Internal Processes（无内部进程）规则**：除根 cgroup 外，只要某个非叶节点 cgroup 的 `cgroup.procs` 中存在进程，就不能向其 `cgroup.subtree_control` 写入 `+memory +cpu +pids` 来向子 cgroup 委托控制器（[Linux Kernel cgroup v2 Docs](https://docs.kernel.org/admin-guide/cgroup-v2.html)）。这直接决定了沙箱在 Docker 容器内能否顺利工作：

1. **`criyle/go-judge` 在 Docker 内的机制**：
   - 官方容器启动方式使用 `--privileged`（[`criyle/go-judge` README](https://github.com/criyle/go-judge/blob/master/README.md#install--run)），以便容器内拥有 `CAP_SYS_ADMIN` 等能力来创建命名空间、执行 `mount`/`pivot_root` 并写 `/sys/fs/cgroup`。
   - **关键优势**：在 [`env/env_cgroup_linux.go`](https://github.com/criyle/go-judge/blob/master/env/env_cgroup_linux.go) 中，当容器内连接 `systemd` D-Bus 失败时，`go-judge` 会自动读取自身当前 cgroup 前缀（`GetCurrentCgroupPrefix`），调用 `EnableV2NestingAt` + `nestAPICgroup`（自动重试瞬态 `EBUSY`），将容器内的 `go-judge` 主进程迁移到子 cgroup `api/` 中，从而在父 cgroup 上成功开启 `cgroup.subtree_control`，并在同级创建 `containers/` 子树给每个判题任务使用。
   - **安全防降级开关**：务必启用 `-no-fallback` 参数。源码显示，如果容器缺少写 cgroup 权限或宿主机未开启 swap accounting，`go-judge` 默认会打印警告并降级到不精确的 `rlimit/rusage` 模式；开启 `-no-fallback` 后会在启动阶段直接快速失败（fail fast），杜绝静默降级带来的计量失真或安全退化（[`env/env_cgroup_linux.go`](https://github.com/criyle/go-judge/blob/master/env/env_cgroup_linux.go)）。

2. **`ioi/isolate` 在 Docker 内的阻力**：
   - `isolate` 默认配置 [`default.cf.in`](https://github.com/ioi/isolate/blob/master/default.cf.in) 指定 `cg_root = auto:/run/isolate/cgroup`，预期由宿主机 `systemd` 启动 `isolate.service`（运行 `isolate-cg-keeper` 守护进程维持被委托的 `isolate.slice`）（[`isolate-cg-keeper.8.txt`](https://github.com/ioi/isolate/blob/master/isolate-cg-keeper.8.txt)）。
   - 在无 `systemd` 的常规 Docker 容器中，除需要 `--privileged`（和按需 `--cgroupns=host` 或可写 cgroupfs）外，还必须编写自定义 entrypoint 脚本：手动创建叶节点子 cgroup、将容器内 PID 1 与当前 shell 迁入其中、向父 `cgroup.subtree_control` 写入 `+cpu +memory +pids`、并改写 `/etc/isolate` 的 `cg_root`。

3. **`google/nsjail` 在 Docker 内的权限要求**：
   - 若仅使用 `CLONE_NEWUSER` + seccomp 而不启用 cgroup，在放行 `unprivileged_userns_clone` 的内核上可低权限运行；
   - 但只要启用 cgroup v2，[`google/nsjail/cgroup2.cc`](https://github.com/google/nsjail/blob/master/cgroup2.cc) 的错误日志明确写道：`nsjail MUST be run from root and the cgroup mount path must refer to the root/host cgroup to use cgroupv2. If you use Docker, you may need to run the container with --cgroupns=host`。暴露宿主机完整 cgroup namespace 进一步扩大了容器攻击面。

4. **Docker Container-per-Run 的权限陷阱**：
   - 在 Docker Compose 中，若从 `services/judge-engine` 容器内调起兄弟容器，必须挂载 `/var/run/docker.sock`。Docker 官方安全文档明确指出，**对 Docker Daemon Socket 的访问等价于宿主机 root 权限**（任意具备 socket 访问权的进程均可挂载宿主机 `/` 启动特权容器）（[Docker Security](https://docs.docker.com/engine/security/)）。
   - 若改用 Docker-in-Docker（`docker:dind`），同样必须 `--privileged`，且叠加了嵌套 storage driver、守护进程常驻内存开销与缓慢的容器启停。

5. **Docker Compose 下的纵深防御（Defense-in-Depth）建议**：
   - 将 **特权沙箱进程（`go-judge`）** 与 **业务编排进程（`services/judge-engine`）** 拆分为两个独立容器：
     - `judge-sandbox`（运行 `go-judge` + 4 语言工具链）：`privileged: true`，挂载 `shm_size: 512m`，**不暴露宿主机端口**，仅加入 `internal: true` 的隔离 Docker 网络（无外网出站路由），启用 `-auth-token`；其内部运行的用户代码进一步受限于 `go-judge` 的命名空间 + 非特权 UID (`1536`) + 收紧的 Moby seccomp 白名单 + 只读 bind-mount + 隔离 loopback 网络。
     - `judge-engine`（我们的 Go 服务）：**完全非特权**（`cap_drop: [ALL]`、`read_only: true`、`security_opt: [no-new-privileges:true]`），负责消费任务队列/响应 API、管理测试点、通过内网 gRPC 调用 `judge-sandbox` 并比对输出产出 `Submission`/`Custom Run` 结果。

---

## 4. 多语言资源计量深度分析（C++ / Python / Java / Go）

### 4.1 底层内核计量原语：为什么必须用 cgroup v2 而非 `RLIMIT_AS` / `rusage`

1. **`RLIMIT_AS`（虚拟地址空间上限）会直接破坏 Java 和 Go**：
   - POSIX `setrlimit(RLIMIT_AS)` 限制的是进程虚拟地址空间总量（所有 `mmap` / `brk` 映射之和，无论是否实际缺页分配物理页）（[`getrlimit(2)`](https://man7.org/linux/man-pages/man2/getrlimit.2.html)）。
   - **Java（HotSpot JVM）**：在 64 位 Linux 上，除堆（`-Xmx`）外，HotSpot 默认还会预留 **1 GiB** 的 Compressed Class Space（`-XX:CompressedClassSpaceSize` 默认 1G）以及默认 **240 MiB** 的 JIT CodeCache（`-XX:ReservedCodeCacheSize`），再加上 Metaspace 与线程栈（[Oracle Java 21 `java` Manpage](https://docs.oracle.com/en/java/javase/21/docs/specs/man/java.html)）。若设置 `RLIMIT_AS = 256 MiB`，JVM 在启动阶段 `mmap` 失败即立刻崩溃，连 `Hello World` 都无法运行。
   - **Go 运行时**：Go 内存分配器在 64 位平台上启动即向内核预留大块连续虚拟地址空间用于 heap arenas 与元数据（官方 GC 指南指出通常起手保留约 **~700 MiB+** 虚拟地址空间），并明确强调：**虚拟内存指标（VSS）不能衡量 Go 程序的真实内存占用，应以物理内存 RSS 为准**（[A Guide to the Go Garbage Collector](https://go.dev/doc/gc-guide)）。设置 `RLIMIT_AS = 256 MiB` 同样会导致 Go 程序（以及 `go build`）直接 `runtime: out of memory`。
   - **对应沙箱表现**：
     - `isolate` 的 `--mem` 使用 `RLIMIT_AS`（[`isolate.1.txt`](https://github.com/ioi/isolate/blob/master/isolate.1.txt)），因此对 Java/Go 必须弃用 `--mem`，改用 `--cg --cg-mem=<KB>`。
     - `go-judge` 在 cgroup 模式下默认 `AddressSpaceLimit=false`、`DataSegmentLimit=false`，仅通过 cgroup 限制物理内存（[`env/linuxcontainer/environment_linux.go`](https://github.com/criyle/go-judge/blob/master/env/linuxcontainer/environment_linux.go)），天然兼容 Java 和 Go。

2. **物理内存计量：cgroup v2 `memory.peak` vs `wait4` `ru_maxrss`**：
   - `wait4(2)` 返回的 `ru_maxrss` 仅覆盖被等待的单一进程/线程组，在多进程场景（如编译阶段或子进程派生）下无法聚合整个进程树的峰值内存，且会包含部分只读共享页（[`wait4(2)`](https://man7.org/linux/man-pages/man2/wait4.2.html)）。
   - Linux **5.19+** 在 cgroup v2 中正式引入了 `memory.peak` 文件，精确记录整个 cgroup（含所有子进程与线程）生命周期内的物理内存最高水位（含匿名页与该 cgroup 计费的 page cache），配合 `memory.max` 与 `memory.swap.max = 0`（禁用 swap 防止程序通过换出绕过 MLE）实现最可靠的内存上限与峰值统计（[Linux Kernel cgroup v2 Docs](https://docs.kernel.org/admin-guide/cgroup-v2.html)）。
   - **重要内核版本门槛**：`go-judge` 在 Linux < 5.19 的 cgroup v2 环境中因缺少 `memory.peak` 会退回到 `wait4` `ru_maxrss`（[`criyle/go-judge` README](https://github.com/criyle/go-judge/blob/master/README.md#cgroup-v2-support)）；因此**生产宿主机应选用 Linux 内核 >= 5.19**（如 Ubuntu 22.04 HWE / Ubuntu 24.04 LTS 6.8 / Debian 12 6.1，>= 6.1 还可同步获得 `pids.peak`）。

3. **OOM Kill 与 MLE 判定的边界处理**：
   - `isolate` 在 `cg.c` 中直接检查 `memory.events` 内的 `oom_kill` 计数并写入 `cg-oom-killed:1`（[`ioi/isolate/cg.c`](https://github.com/ioi/isolate/blob/master/cg.c)）。
   - `go-judge` 采用 **`ExtraMemoryLimit`（默认 `16 KiB`）缓冲区**策略：向内核设置的 `memory.max = MemoryLimit + ExtraMemoryLimit`；当进程超限被 OOM Killer 以 `SIGKILL` 终止（或自行退出）后，`envexec/run_single.go` 读取 `memory.peak` 并与 `MemoryLimit` 比较（`if result.Memory > c.MemoryLimit { result.Status = StatusMemoryLimitExceeded }`），且内存超限判定优先级置于 `SIGKILL -> TLE` 映射之后覆盖，从而准确区分 **MLE** 与 **TLE**（[`envexec/run_single.go`](https://github.com/criyle/go-judge/blob/master/envexec/run_single.go)、[`go-sandbox/container/container_exec_linux.go`](https://github.com/criyle/go-sandbox/blob/master/container/container_exec_linux.go)）。
   - **工程注意**：在 `go-judge` 中，建议将 `ExtraMemoryLimit` 适当调大（如 `16 KiB`~`1 MiB`，或按语言微调），同时确保 `memory.swap.max = 0`（`-no-fallback` 强制校验），避免 OOM 边界抖动。

4. **CPU 时间与 Wall 时间计量**：
   - **CPU 时间**：cgroup v2 `cpu.stat` 的 `usage_usec`（微秒级，含 `user_usec + system_usec`）汇总了 cgroup 内**所有线程与子进程**消耗的总 CPU 时间（[Linux Kernel cgroup v2 Docs](https://docs.kernel.org/admin-guide/cgroup-v2.html)）。`go-judge` 与 `isolate --cg` 均以 `cpu.stat` 的 `usage_usec` 作为权威运行时间（[`go-sandbox/pkg/cgroup/v2_linux.go`](https://github.com/criyle/go-sandbox/blob/master/pkg/cgroup/v2_linux.go)、[`ioi/isolate/cg.c`](https://github.com/ioi/isolate/blob/master/cg.c)）。
   - **Wall 时间（挂钟时间）**：用于终止 `sleep()`、死锁或阻塞等待输入的恶意程序，通常设置为 `max(2 * cpuLimit, cpuLimit + 2s)`。
   - **轮询粒度**：`go-judge` 的 `waiter` 定期轮询 `cpu.stat` 与 `time.Since(start)`，默认 `-time-limit-checker-interval` 为 `100ms`（[`worker/waiter.go`](https://github.com/criyle/go-judge/blob/master/worker/waiter.go)），同时通过 `RLIMIT_CPU` 兜底（向上取整秒 + 1）。建议在生产启动参数中调小至 `20ms`–`50ms`，减少 TLE 后的空转浪费。

### 4.2 四语言编译与执行参数调优矩阵

| 语言 | 编译阶段（同样需沙箱化） | 执行阶段关键参数与陷阱 | 进程/线程数 (`pids.max`) | 推荐时间/内存策略基线 |
| :--- | :--- | :--- | :--- | :--- |
| **C++** (GCC `g++`, C++17/20) | `g++ -O2 -std=c++20 -fmax-errors=20 main.cpp -o main`。<br>**必须沙箱化编译**：防御 `#include </dev/random>`、超深模板递归炸弹与超大目标文件；编译限制建议 CPU 10s / Wall 15s / Mem 512–1024 MiB / Output 64 MiB（[GCC Options](https://gcc.gnu.org/onlinedocs/gcc/Warning-Options.html)） | 启动开销 ~1–3 ms、基线 RSS ~2–4 MiB。<br>**栈空间陷阱**：Linux 默认 8 MiB `RLIMIT_STACK` 会导致合法 DFS/递归触发 `SIGSEGV`，须将 `StackLimit` 设为等于 `MemoryLimit` | 编译 `>= 32`（`g++` 会派生 `cc1plus`/`as`/`collect2`/`ld`）；运行 `>= 16`（单进程程序可设为 1–16） | 基准 `1x` 时间、`1x` 内存 |
| **Python** (CPython 3.11/3.12) | 建议增加轻量语法预检 `python3 -m py_compile main.py`，以便把语法错误明确归类为 **CE** 而非测试点 **RE** | 启动开销 ~15–30 ms、基线 RSS ~10–18 MiB。<br>设置环境变量 `PYTHONDONTWRITEBYTECODE=1`、`PYTHONNOUSERSITE=1`、`PYTHONHASHSEED=0`（[Python Command Line Docs](https://docs.python.org/3/using/cmdline.html)） | 编译 `>= 16`；运行 `>= 16` | 常见 OJ 策略：时间 `2x–3x`（或题目独立配置），内存 `1x`（若题面限 <= 32 MiB 需考虑解释器基线） |
| **Java** (OpenJDK 21 LTS) | `javac -encoding UTF-8 -J-Xmx512m -J-XX:+UseSerialGC Main.java`。<br>`javac` 本身运行在 JVM 上，需较宽裕编译内存（512–1024 MiB）与 10–15s 墙钟时间 | **核心陷阱 1（多线程 CPU 时间放大）**：多核主机上默认 G1GC + 多核并行 GC/JIT 线程会将多线程 CPU 时间全部累加进 `cpu.stat` `usage_usec`，导致短程序 100 ms 墙钟却耗费 300+ ms CPU。<br>**核心陷阱 2（堆外内存与 OOM）**：需结合 `Xmx` 与堆外空间上限控制总 RSS。<br>**推荐启动参数**（[Oracle Java 21 Manpage](https://docs.oracle.com/en/java/javase/21/docs/specs/man/java.html)）：<br>`-XX:+UseSerialGC`（单线程 GC，显著降低 RSS 与 CPU 放大）<br>`-XX:ActiveProcessorCount=1`（锁定单核视图，控制 JIT/ForkJoin 线程数）<br>`-XX:CICompilerCount=2`<br>`-Xmx<heapLimit>` + `-XX:MaxMetaspaceSize=64m` + `-XX:ReservedCodeCacheSize=64m` + `-XX:CompressedClassSpaceSize=64m`<br>`-Djava.security.egd=file:/dev/urandom`。<br>**挂载依赖**：需要 `/proc`（`/proc/self/exe`）与 `/etc/java-21-openjdk`（[`go-judge/mount.yaml`](https://github.com/criyle/go-judge/blob/master/mount.yaml)） | 编译 `>= 64`；运行 **`>= 32–64`**（即便开启 `SerialGC`，JVM 仍会创建 GC、Reference Handler、Finalizer、Signal Dispatcher、C1/C2 Compiler、Service 等约 10–15 个内部线程） | 常见 OJ 策略：时间 `2x`（或 `+200ms` 启动余量）；cgroup `memory.max` 建议在题面 `Xmx` 基础上为 JVM 堆外/Metaspace 预留 `+64–128 MiB` 硬缓冲（并明确判题规则：超 `-Xmx` 报 OOM/MLE 或以 cgroup 峰值判定） |
| **Go** (Go 1.22+) | `CGO_ENABLED=0 GOMAXPROCS=2 GOCACHE=/tmp/go-build GOPATH=/tmp/gopath go build -o main main.go`。<br>**加速技巧**：在构建沙箱镜像时预热标准库 `GOCACHE`（只读挂载到容器内只读缓存目录或拷贝），可将 `go build` 耗时从 ~1.5s 压缩至 ~200–300 ms | **核心陷阱（虚拟内存与 GC 滞后）**：启动预留 ~700 MiB+ 虚拟地址空间（绝不能用 `RLIMIT_AS`）；基线 RSS 仅 ~3–8 MiB。<br>**推荐运行环境变量**（[`pkg.go.dev/runtime`](https://pkg.go.dev/runtime)、[Go GC Guide](https://go.dev/doc/gc-guide)）：<br>`GOMAXPROCS=1`（防止 GC 并发标记线程在 `cpu.stat` 中放大 CPU 时间）<br>`GOMEMLIMIT=<limit * 0.85>`（软内存上限，引导 Go GC 在触碰 cgroup `memory.max` 前主动回收，减少“明明活对象没超限却被 OOM 杀”的误判）。<br>**挂载依赖**：需要 `/dev/null`（[`go-judge/mount.yaml`](https://github.com/criyle/go-judge/blob/master/mount.yaml)） | 编译 `>= 64`；运行 **`>= 32`**（Go 运行时默认创建 sysmon、GC worker、scavenger 等多个 OS 线程） | 基准 `1x–1.5x` 时间（或与 C++ 同限/微宽容），`1x` 内存（配合 `GOMEMLIMIT`） |

---

## 5. Go Worker 集成体验与单镜像四语言工具链维护

### 5.1 Go `Judge Engine` 集成对比

1. **`criyle/go-judge`（gRPC / REST / Go 嵌入式库）**：
   - **推荐集成模式：独立 sidecar 容器 + gRPC 客户端（`github.com/criyle/go-judge/pb`）**。
   - **工作流极简且零磁盘残留**：
     1. **编译阶段**：调用 `Executor.Exec`，通过 `copyIn` 传入源码内存字节，通过 `copyOutCached: ["main"]`（或 Java `.class` / `.jar`）让 `go-judge` 将编译产物缓存在 `/dev/shm` 文件存储中并返回 `fileId`。
     2. **多测试点执行阶段**：对每个测试点调用 `Executor.Exec`（可并发提交至多 `parallelism` 路），通过 `copyIn: {"main": {fileId: ...}}` 直接复用内存中的编译产物，无需重复传输二进制；测试输入既可按流式/内存传入，也可通过只读挂载的测试数据目录（配合 `-src-prefix` 本地 `localFile` 路径引用）实现大测试点零网络拷贝。
     3. **清理阶段**：判题结束后调用 `Executor.FileDelete(fileId)` 释放缓存（并配置 `-file-timeout=10m` 兜底防泄漏）。
     4. **`Custom Run` 与 `Test Case Generator`**：与 `Submission` 完全复用同一条 gRPC 接口——`Custom Run` 传用户 stdin 取 stdout/stderr/time/memory；`Test Case Generator` 先编译参考解得 `fileId`，再批量跑生成输入收集标准输出。
   - **可选嵌入模式**：也可直接 `import github.com/criyle/go-judge/worker`，把 `go-judge` 编进单个 Go 二进制；但这样会让业务编排层与沙箱同享 root/`--privileged` 权限，不如 sidecar 拆分安全清晰。

2. **`ioi/isolate`（CLI `os/exec` 集成）**：
   - 需在 Go Worker 中自建 `box-id` 分配器（信号量池 `0..N-1`）、手动维护宿主/容器内工作目录、用 `os/exec` 依次调用 `--init` / `--run` / `--cleanup`、捕获并解析 `--meta` 键值文本文件，并在每次异常崩溃后执行僵尸箱体回收。
   - 若希望编排层非特权，还需额外自行包装一层 gRPC/HTTP 守护进程——这实质上是在重新发明 `go-judge`。

3. **`google/nsjail`（CLI `os/exec` + 自研计量层）**：
   - 除 `os/exec` 编排外，还必须由 Go Worker 自己前置创建 cgroup v2 目录、监控超限、在回收前采集 `cpu.stat`/`memory.peak`/`memory.events` 并手动清理 cgroup，维护复杂度最高。

4. **Docker Container-per-Run（Moby Go SDK）**：
   - Go SDK 调用简单，但每个测试点都要处理镜像层挂载、流式多路复用解包（Docker stdout/stderr 8 字节头协议）、超时强制 `ContainerKill`、容器清理防泄漏以及容器内计量包装器注入，性能与复杂度均不划算。

### 5.2 单一可复用容器镜像维护四语言工具链

在 `go-judge` 架构下，**只需维护一个包含 `go-judge` 二进制 + 四语言工具链的轻量镜像**（例如 `services/judge-engine/Dockerfile.sandbox`）：

- **基础镜像**：`debian:bookworm-slim`（Debian 12，内核兼容性好、APT 源稳定、原生提供 GCC / Python 3 / OpenJDK 21，或 `debian:trixie-slim`）。
- **工具链组合**（全部安装到 `/usr`、`/usr/local/go`、`/etc/java-21-openjdk` 等标准只读路径）：
  - C++：`g++`（含 `libstdc++-dev`）
  - Python：`python3`（无多余重型第三方包，按需精简）
  - Java：`openjdk-21-jdk-headless`（无 X11/GUI 依赖，体积显著小于完整 JDK）
  - Go：官方 Linux tarball 解压至 `/usr/local/go`（构建阶段执行一次 `go build` 预热标准库缓存）
  - 沙箱核心：从官方 `criyle/go-judge` 发行版或 `go build` 多阶段拷贝单一静态二进制 `/opt/go-judge` 与自定义 `/opt/mount.yaml`。
- **`mount.yaml` 关键配置**：
  - 只读 bind-mount `/bin`、`/lib`、`/lib64`、`/usr`、`/usr/local/go`、`/etc/ld.so.cache`、`/etc/alternatives`、`/etc/java-21-openjdk`。
  - 设备节点仅挂载 `/dev/null`、`/dev/urandom`、`/dev/random`、`/dev/zero`、`/dev/full`。
  - 工作区 `/w` 与 `/tmp` 使用限容 `tmpfs`（如 `size=256m,nr_inodes=4k`，兼顾编译临时文件与防磁盘写爆）。
  - 保留 `proc: true`（Java `/proc/self/exe` 必需）与完整 `maskPath` 清单。
- **体积估算**：`debian:bookworm-slim` + `g++` + `python3` + `openjdk-21-jdk-headless` + `go` + `go-judge` 合计约 **750 MiB–1.1 GiB**，四语言版本集中锁定在一份 `Dockerfile.sandbox` 中，便于复现、升级与独立复用。

---

## 6. 综合对比表（Trade-off Matrix）

| 评估维度 | `criyle/go-judge` | `ioi/isolate` | `google/nsjail` | Docker Container-per-Run |
| :--- | :--- | :--- | :--- | :--- |
| **定位匹配度（通用多语言 OJ）** | ★★★★★ 专为 OJ/RCE 设计 | ★★★★☆ 专为竞赛 OJ 设计 | ★★☆☆☆ 通用隔离/CTF/Fuzzing | ★☆☆☆☆ 通用应用容器，非微任务判题 |
| **单次执行框架开销** | **~2 ms**（预派生容器池 + `clone3`） | ~10–25 ms（每次 CLI `fork+unshare`） | ~15–30 ms（每次 CLI `clone+pivot_root`） | **~200–500+ ms**（`dockerd` + overlayfs + `runc`） |
| **Seccomp-BPF 安全强度** | **高**（收紧版 Moby 白名单，可自定义） | **中**（5 类跨沙箱泄露黑名单） | **极高**（Kafel 参数级过滤 + Core Scheduling） | **高**（Moby 默认白名单） |
| **Docker Compose + cgroup v2 易用性** | **极高**（内置无 systemd 自动 `/api` 嵌套） | **中偏低**（默认依赖 `systemd`/`isolate-cg-keeper`，需手写入口脚本） | **低**（明确要求 root + `--cgroupns=host`） | **差**（需挂 `docker.sock` 或 `dind`，宿主机 root 风险高） |
| **CPU / Wall 时间计量精度** | **高**（`cpu.stat` `usage_usec` + Wall + 轮询间隔可调） | **极高**（`cpu.stat` `usage_usec` + Wall + `--extra-time`） | **缺位**（不读 `cpu.stat`/`rusage`，`time_limit` 为整秒） | **缺位**（仅 `--cpus` 限流，无原生累计 CPU 限杀与退出后计量） |
| **Java / Go 物理内存计量（`memory.peak`）** | **原生支持**（Linux >= 5.19，默认不设 `RLIMIT_AS`，禁用 swap） | **原生支持**（需 `--cg --cg-mem` 且禁用 `--mem`） | **仅限流不计量**（退出直接 `rmdir`，不报峰值） | **不完善**（容器退出即删 cgroup，难取精确峰值） |
| **Go `Judge Engine` 集成体验** | **极佳**（原生 gRPC/HTTP + `/dev/shm` 产物缓存，编排层可完全非特权） | **一般**（CLI `os/exec` + `box-id` 池 + 文本 meta 解析） | **差**（CLI + 需自研完整 cgroup 计量器） | **一般**（SDK 易用但高延迟且需容器内包装器） |
| **30–200 并发单机承载力** | **强**（并行度与 CPU 核数绑定，内存可控，零 overlayfs 抖动） | **强**（配合外部队列与 box 池） | **中**（取决于自研封装） | **弱**（高并发下 `dockerd`/磁盘 I/O 成为瓶颈） |

---

## 7. 对 `Algorithm-Platform` 的架构建议与落地清单

### 7.1 推荐架构（Docker Compose 双容器职责分离）

```text
+----------------------------------------------------------------------+
|  services/judge-engine (Go, 非特权容器: cap_drop ALL, read_only)       |
|  - 对外暴露独立可复用 Judge API / 消费任务队列                         |
|  - 编排 Submission / Custom Run / Test Case Generator                |
|  - 封装内部接口 SandboxRunner (当前实现: GoJudgeGRPCClient)           |
|  - 语言策略表 (C++ / Python / Java / Go 编译与运行参数模板)            |
+------------------------------+---------------------------------------+
                               | 内部隔离网络 (gRPC :5051 + AuthToken)
                               v
+----------------------------------------------------------------------+
|  judge-sandbox (criyle/go-judge + 4 语言工具链, privileged: true)     |
|  - 无外部端口暴露, Docker internal network (无外网)                    |
|  - 标志: -enable-grpc -no-fallback -auth-token=...                   |
|          -time-limit-checker-interval=20ms -parallelism=<N>          |
|  - 内部沙箱: 预派生容器池 + cgroup v2 + 收紧 Moby Seccomp + tmpfs     |
+----------------------------------------------------------------------+
```

### 7.2 关键部署与配置清单

1. **宿主机内核要求**：Linux **>= 5.19**（推荐 **>= 6.1**，如 Debian 12 / Ubuntu 24.04 LTS），开启 cgroup v2 与 memory swap accounting（若 grub 默认关闭 `swapaccount`，需确认 `/sys/fs/cgroup/.../memory.swap.max` 存在）。
2. **`go-judge` 启动参数基线**：
   - `-enable-grpc`（开启 `:5051` gRPC，关闭或限制 HTTP 暴露）
   - `-no-fallback`（强制要求 cgroup 与 swap 限制生效，杜绝静默退化到 `rlimit/rusage`）
   - `-auth-token=<internal-secret>`（防止同网段未授权调用）
   - `-parallelism=<cores>`（单机混合部署 Web/DB/Redis 时，**务必预留 1–2 个逻辑核给业务与数据库**，例如 4 核机器设 `-parallelism=2`，8 核机器设 `-parallelism=4`~`6`，避免判题打满 CPU 导致实时 `Teaching Board` 卡顿与计时抖动）
   - `-time-limit-checker-interval=20ms`（缩短 TLE 检出延迟）
   - `shm_size: 512m`（或更高，视同时缓存的编译产物与大测试点而定）+ `-file-timeout=10m`
3. **测试点数据读取优化**：
   - 将测试点目录以**只读卷（`:ro`）**同时挂载至 `judge-engine` 与 `judge-sandbox` 的非沙箱宿主路径（如 `/data/testcases:ro`），并给 `go-judge` 配置 `-src-prefix=/data/testcases`。
   - 这样执行测试点时 `go-judge` 可通过 `LocalFile` 直接将输入文件以 fd 形式传入沙箱 stdin，**避免大输入文件经 gRPC 重复序列化传输**，且沙箱容器内部因为 `mount.yaml` 未挂载 `/data/testcases` 而无法直接读取其他测试点文件。
4. **代码抽象与演进边界**：
   - 在 `services/judge-engine` 内定义极简的 `SandboxRunner` 接口（`Compile` / `Execute`），将 `go-judge` gRPC 协议完全收敛在 `internal/sandbox/gojudge` 适配器内。
   - 若未来业务演进到需要裸机 IOI/ICPC 严肃竞赛级确定性计时（单核 `cpuset` 绑定、关 Turbo Boost、关 THP），仅需新增一个 `internal/sandbox/isolate` 适配器即可平滑切换，不影响 `Judge Engine` 上层契约。

---

## 8. 一手参考来源（Primary Sources）

1. **`criyle/go-judge` 官方仓库与核心源码**：
   - README（架构、Docker 启动、cgroup v2、swap 策略与内存说明）：https://github.com/criyle/go-judge/blob/master/README.md
   - 官方文档站：https://docs.goj.ac/
   - gRPC 协议定义：https://github.com/criyle/go-judge/blob/master/pb/judge.proto
   - 配置参数（`-no-fallback`、`-seccomp-conf`、`-time-limit-checker-interval` 等）：https://github.com/criyle/go-judge/blob/master/cmd/go-judge/config/config.go
   - cgroup v2 容器嵌套与 systemd D-Bus 回退逻辑：https://github.com/criyle/go-judge/blob/master/env/env_cgroup_linux.go
   - 执行限制与 rlimit/cgroup 衔接（默认不设 `RLIMIT_AS`）：https://github.com/criyle/go-judge/blob/master/env/linuxcontainer/environment_linux.go
   - 单次运行状态判定与 `ExtraMemoryLimit`：https://github.com/criyle/go-judge/blob/master/envexec/run_single.go
   - 时间轮询检测器：https://github.com/criyle/go-judge/blob/master/worker/waiter.go
   - 默认挂载与多语言路径依赖（Java 21 / Go / `maskPath`）：https://github.com/criyle/go-judge/blob/master/mount.yaml
   - 内置收紧版 Moby Seccomp 策略说明：https://github.com/criyle/go-judge/blob/master/seccomp/README.md
2. **`criyle/go-sandbox` 官方仓库与核心源码**：
   - README（预派生容器协议、内核版本需求与官方 Benchmarks）：https://github.com/criyle/go-sandbox/blob/master/README.md
   - cgroup v2 控制器实现（`cpu.stat`、`memory.peak`、`memory.swap.max`、`pids.peak`）：https://github.com/criyle/go-sandbox/blob/master/pkg/cgroup/v2_linux.go
   - 容器进程信号与状态映射：https://github.com/criyle/go-sandbox/blob/master/container/container_exec_linux.go
3. **`ioi/isolate` 官方仓库与手册**：
   - README：https://github.com/ioi/isolate/blob/master/README.md
   - 官方手册页（`--mem` vs `--cg-mem`、`--meta`、cgroup v2、5 类 syscall 黑名单）：https://github.com/ioi/isolate/blob/master/isolate.1.txt
   - cgroup v2 源码（`CLONE_INTO_CGROUP`、`cpu.stat`、`memory.peak`、`memory.events` `oom_kill`、`cgroup.kill`）：https://github.com/ioi/isolate/blob/master/cg.c
   - 主程序命名空间与计时源码：https://github.com/ioi/isolate/blob/master/isolate.c
   - 默认配置与 `isolate-cg-keeper` 手册：https://github.com/ioi/isolate/blob/master/default.cf.in 、https://github.com/ioi/isolate/blob/master/isolate-cg-keeper.8.txt
4. **`google/nsjail` 官方仓库与源码**：
   - README（命名空间、Kafel seccomp-bpf、Core Scheduling、Docker 用法）：https://github.com/google/nsjail/blob/master/README.md
   - Protobuf 配置 Schema：https://github.com/google/nsjail/blob/master/config.proto
   - cgroup v2 实现（root + `--cgroupns=host` 要求、`finishFromParent` 直接 `rmdir`）：https://github.com/google/nsjail/blob/master/cgroup2.cc
   - 子进程回收实现（`wait4(..., NULL)` 不采集 `rusage`）：https://github.com/google/nsjail/blob/master/subproc.cc
5. **Linux 内核与 Docker 官方文档**：
   - Linux Kernel Control Group v2 规范（`memory.peak`、`cpu.stat`、`pids.max`、Delegation / No Internal Processes）：https://docs.kernel.org/admin-guide/cgroup-v2.html
   - Linux `getrlimit(2)` / `setrlimit(2)` 手册（`RLIMIT_AS`、`RLIMIT_CPU`、`RLIMIT_STACK`）：https://man7.org/linux/man-pages/man2/getrlimit.2.html
   - Linux `wait4(2)` 手册（`rusage`、`ru_maxrss`）：https://man7.org/linux/man-pages/man2/wait4.2.html
   - Docker 容器资源约束：https://docs.docker.com/engine/containers/resource_constraints/
   - Docker Seccomp 安全配置：https://docs.docker.com/engine/security/seccomp/
   - Docker 安全指南（Docker Daemon Socket 权限边界）：https://docs.docker.com/engine/security/
6. **四语言官方运行时与编译器文档**：
   - Oracle Java 21 `java` 命令参考（`-Xmx`、`-XX:+UseSerialGC`、`-XX:ActiveProcessorCount`、`-XX:MaxMetaspaceSize`、`-XX:CompressedClassSpaceSize`、`-XX:ReservedCodeCacheSize`）：https://docs.oracle.com/en/java/javase/21/docs/specs/man/java.html
   - Go GC 官方指南（`GOGC`、`GOMEMLIMIT`、虚拟内存预留 vs RSS）：https://go.dev/doc/gc-guide
   - Go `runtime` 标准库文档（`GOMAXPROCS`、`GOMEMLIMIT`）：https://pkg.go.dev/runtime
   - Python 3 命令行与环境变量文档（`PYTHONDONTWRITEBYTECODE`、`PYTHONNOUSERSITE`、`PYTHONHASHSEED`）：https://docs.python.org/3/using/cmdline.html
   - GCC 诊断与编译控制文档（`-fmax-errors`）：https://gcc.gnu.org/onlinedocs/gcc/Warning-Options.html
