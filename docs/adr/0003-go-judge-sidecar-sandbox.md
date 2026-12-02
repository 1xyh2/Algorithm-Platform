# `criyle/go-judge` Privileged Sidecar Sandbox with Non-Privileged Go Orchestrator

Status: accepted

We run `criyle/go-judge` in an isolated internal Docker container (`judge-sandbox`, packaging `go-judge` alongside C++/Python/Java/Go toolchains in one `debian:bookworm-slim` image) and invoke it over gRPC from a completely non-privileged Go `Judge Engine` (`services/judge-engine`) behind an internal `SandboxRunner` interface, relying on Linux >= 5.19 cgroup v2 (`memory.peak`, `memory.swap.max=0`, `cpu.stat`) without `RLIMIT_AS`.

## Considered Options

- **`ioi/isolate` CLI**: Competition-grade metering, but depends on `systemd`/`isolate-cg-keeper` by default, uses a 5-class syscall denylist instead of an allowlist, and requires custom box-id pooling and text `--meta` parsing over `os/exec`. Kept as a future `SandboxRunner` adapter for bare-metal formal contests.
- **`google/nsjail`**: Strongest seccomp/Kafel primitives, but source inspection confirmed it omits `rusage` in `wait4` and removes cgroups before reading `memory.peak`/`cpu.stat`, while requiring root plus `--cgroupns=host`.
- **Docker Container-per-Run**: Hundreds of milliseconds of per-case startup/teardown overhead bottleneck `dockerd`/overlayfs at 30–200 concurrent users, and mounting `docker.sock` grants host-root equivalence.
- **`criyle/go-judge` sidecar + non-privileged `judge-engine` (chosen)**: Built-in systemd-less cgroup v2 nesting, pre-forked container pool (~2 ms/op overhead), tightened Moby seccomp allowlist, `/dev/shm` compiled artifact caching (`fileId`), and clean privilege separation.

## Consequences

- Production hosts must run Linux kernel >= 5.19 (recommended >= 6.1) with cgroup v2 and swap accounting enabled; `go-judge` starts with `-no-fallback` so missing cgroup/swap enforcement fails fast instead of silently degrading to `rlimit/rusage`.
- `judge-sandbox` is the only privileged container, exposes no host ports, attaches only to an `internal: true` Docker network (no outbound internet), and requires `-auth-token` for gRPC calls.
- Disabling `RLIMIT_AS` prevents false kills on HotSpot JVM and Go virtual address space reservations; per-language runtime profiles enforce C++ `StackLimit = MemoryLimit`, Java `-XX:+UseSerialGC -XX:ActiveProcessorCount=1` plus a `+96 MiB` cgroup off-heap buffer (classifying both cgroup peak breaches and JVM `OutOfMemoryError` as `MLE`), and Go `GOMAXPROCS=1` with `GOMEMLIMIT` at 85% of the memory limit.
