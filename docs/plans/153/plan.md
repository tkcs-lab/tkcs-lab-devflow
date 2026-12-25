# A sandbox runner for native verification

> Historical record once merged: read it only to understand why a change was made.

## Summary

**Use it:** An administrator runs `deploy/verify-runner/install.sh`, fills two small JSON files, starts one systemd socket, adds one Compose override and sets `runner` in the native configuration. Native runs then execute every repository command in a throwaway container. `acceptance/accept.py` and the guide show what to check before a live run.

**Scope:** A new deployable component (Linux 6.5 or later), its tests, one CI job and a guide. The `tld` package and both adapters do not change. Nothing is deployed or started by this work. This repository's test run now deletes the temporary files of passed tests.

**Security:** The launcher drives Docker, so taking it over means root on the host. It accepts only one configured container, lets the caller choose no image, mount or host path, and never opens a file of the caller's trees. Verifiers have no network or capability and a read-only root. The pull request changes the workflow `.github/workflows/test.yml`.

**Performance:** Each invocation copies its trees in and out and starts two containers. At the contract's one CPU this repository's full suite takes roughly 40 minutes, so `verify_seconds` must be set near 3600.

**Review focus:** How results return without hiding a changed input (3.4). Who may connect (3.6). Cleanup and deadlines (3.6). The worktree preparation (3.5).

## Goal

Give a deployment whose controller container cannot create namespaces a real `worker-verify` runner, so that native verification is confined. Tracking issue: https://github.com/tkcs-lab/tkcs-lab-devflow/issues/153

## Current state

- `tld` requires a runner for every native run and checks only that the file exists, is executable and lies outside the checkout, the state and the worktree root (`src/tld/workers/native_config.py:171`). The repository ships only a pass-through test stand-in (`tests/fixtures/opencode-native/runner`).
- The call is `RUNNER worker-verify PROJECT HOME - - -- ARGV...`, run with `HOME` as its directory, stdin closed and an environment built from nothing (`src/tld/workers/native.py:872`, `src/tld/workers/local.py:279`). The contract: `docs/guides/opencode-workers.md`, "Administrator-provisioned runner".
- Three call shapes exist. **Verification:** `PROJECT=/tmp/tld-verify-*/project`, `HOME` its sibling `runtime`; with a seed there are three calls per command (`prepare-repo`, `prepare-env`, the command) and state must persist between them (`native.py:964`). **Retirement and final checks:** `PROJECT=/tmp/tld-retire-*/tree` or `/tmp/tld-final-*/tree`, `HOME=/tmp/tld-offline-*`, argv `node <package>/bin/openspec.js …` (`src/tld/implementation/finish.py:36,80`). **Worktree preparation:** `PROJECT=<worktree_root>/<run>/<label>`, `HOME=/tmp/tld-worktree-seed-*`, argv `/bin/sh -ec 'cd -- "$1" && exec "$2"' prepare PROJECT HOME/seed/bin/prepare-env` (`native.py:945`).
- Those paths are private to the controller container. The launcher cannot see them, so the trees must travel over the socket.
- The controller trusts the files it gets back: `check_inputs` re-reads every input's mode, size, link count and bytes (`src/tld/workers/repository.py:187`), and a non-zero `expect_exit` needs `HOME/exit-code` (`local.py:60`).
- On timeout or cancel the controller sends SIGTERM to the runner's process group and SIGKILL 0.5 s later (`src/tld/workers/process.py`). The runner process cannot be relied on to clean up.
- Only `verify_seconds` and `output_bytes` are configurable. CPU 1, memory 2 GiB, 64 processes and scratch 512 MiB are the defaults of `Limits` in `process.py`.

Measured with a Docker prototype on a stand-in image (not the target host):

| Measurement | Result |
|---|---|
| Size-limited tmpfs volume, held by one container, mounted into another at the original paths, read-only root, no network, no capability | works |
| Prepare the repository / the environment at 1 CPU | 0.5 s / 8 s; 29 MB seed, 91 MB after preparation |
| Full suite, default pytest settings | about 1.2 GiB of scratch: does not fit |
| Full suite in four parts with `tmp_path_retention_policy=failed` | each part peaks at 195 MB or less; parts add up to about 40 minutes |
| Highest process count seen | 18 (specification validation), limit 64 |
| Hard-coded `/tmp` in the toolkit | 13 tests fail without a writable `/tmp`; with it they pass |
| `docker rm -f` with a detached child | 0.07 s; container start about 0.25 s |

## Design

### 3.1 Layout

Everything lives in `deploy/verify-runner/`, standard-library Python 3.11+, no `tld` import.

```
bin/tld-verify-runner        client, runs in the controller container
bin/tld-verify-launcher      launcher, runs on the host
tld_verify_runner/           __init__, wire, request, config, tree, holder, engine, launcher, client
config/                      launcher.example.json, client.example.json
systemd/                     tld-verify-launcher.socket, .service, tmpfiles.conf
compose.verify-runner.yml    controller-only override
install.sh                   install and uninstall; starts nothing
acceptance/accept.py         target-host checks
```

Tests are `tests/core/test_verify_runner_<part>.py`; `tests/verify_runner_support.py` puts `deploy/verify-runner` on `sys.path`. No file names a product, host or account; test canaries are invented.

Rejected: a host-managed tmpfs (the launcher would need mount privileges and would handle untrusted files on the host); one container that receives a tar stream (the export would run beside same-user repository processes); the Engine HTTP API (more code than the CLI for the same calls).

### 3.2 Wire format (`wire.py`)

Frames: one byte type, four bytes big-endian payload length, payload. `MAX_PAYLOAD = 1 << 20`. `send(stream, type, payload=b"")`, `recv(stream) -> tuple[bytes, bytes] | None` (None at end of stream; a short or oversized frame raises `ProtocolError`). Types:

| Type | Name | Payload |
|---|---|---|
| `H` | header | JSON request |
| `K` | ready | empty |
| `D` / `E` | import data / end | bytes / empty |
| `O` / `X` | command stdout / stderr | bytes |
| `R` | result | JSON `{"code": int, "oom": bool}` |
| `G` | export now (launcher to holder) | empty |
| `P` / `Q` | export data / end | bytes / empty |
| `A` | abort | empty |
| `F` | failure | one printable line, at most 200 bytes |

`FrameWriter(stream, type)` (`write`, `close` sends nothing) and `FrameReader(stream, data_type, end_type)` (`read(n)`, b"" at the end frame; `F` or `A` raises `ProtocolError`) let `tree.py` use plain byte streams.

Client to launcher: `H`; wait `K`; `D`… `E`; receive `O`/`X`…, `R`, `P`… `Q`. `F` may come at any point and ends the exchange. After `Q` the launcher removes the job's objects and only then closes the connection, or sends `F` when removal failed. The client reads to the end of the stream before it applies anything.

### 3.3 Request, limits and configuration (`request.py`, `config.py`)

Header: `{"v":1,"shape":"tree"|"worktree","project":str,"home":str,"argv":[str],"env":{str:str},"limits":{...}}`; unknown or missing keys are refused. `validate(data, config) -> Request` (frozen dataclass with the same fields) raises `Refused(reason)`.

- Paths: absolute, normalized (equal to `posixpath.normpath`), only `[A-Za-z0-9._/-]`, no component `..`. This keeps them safe inside a comma-separated mount option.
- `tree` shape: `project` matches `<scratch_root>/tld-(verify|retire|final)-[A-Za-z0-9_]+/(project|tree)`; `home` is the sibling `runtime` of a `tld-verify` project, or `<scratch_root>/tld-offline-[A-Za-z0-9_]+`.
- `worktree` shape: `project` is `<worktree_root>/<run>/<label>` (exactly two components); `home` matches `<scratch_root>/tld-worktree-seed-[A-Za-z0-9_]+`; `argv` equals `["/bin/sh","-ec",'cd -- "$1" && exec "$2"',"prepare",project,home+"/seed/bin/prepare-env"]`.
- `argv`: 1 to 1000 strings, no NUL, at most 131072 bytes together; `argv[0]` holds no `=`.
- `env`: names only from `HOME PATH LANG TMPDIR GIT_ALLOW_PROTOCOL OPENSPEC_TELEMETRY CI TLD_VERIFY_SEED TLD_CACHE_DIR PIP_NO_INDEX PIP_FIND_LINKS TLD_WORKER_LIMITS`; values without NUL, at most 4096 bytes; `HOME` and `TMPDIR` equal `home`.
- `limits`: exactly `seconds log_bytes memory_bytes scratch_bytes processes cpus`, positive integers. Refused when above the configured `max`, when `memory_bytes` < 64 MiB or `scratch_bytes` < 64 MiB. A limit is never changed.

Launcher configuration (JSON file, exactly these keys): `image` (`sha256:<64 hex>`), `workload_uid`, `workload_gid`, `compose_project`, `compose_service`, `worktree_root`, `scratch_root`, `max` (the six limit keys), `ro_mounts` (list of `{"source","target"}`, same path charset), `python` (interpreter inside the image), `docker` (path of the CLI), `package_dir` (host directory that holds `tld_verify_runner`). The launcher refuses a configuration file that is group- or world-writable or not owned by root; `load(path, require_root=True)` lets tests turn the owner check off.

Client configuration `client.json` next to `bin/`: `socket`, `worktree_root`, `scratch_root`, `interpreters` (absolute paths a virtual-environment link may point to).

Defaults in the example: `max` = 7200 s, 4 MiB log, 2 GiB memory, 512 MiB scratch, 64 processes, 1 CPU.

### 3.4 Trees (`tree.py`, `holder.py`)

Signatures (`Manifest = dict[tuple[str, str], Entry]`, keyed by root and path; `out` has `write`, `inp` has `read`; roots map a name to an open directory descriptor):

```
Caps(bytes: int, records=60000, path_bytes=4096, depth=100, record_bytes=16384)   # frozen dataclass
Entry(root, path, type, mode, mtime_ns, size, sha256, target, data)             # frozen dataclass
scan(root_fd, root_name, caps) -> list[Entry]
pack(out, roots, caps, only=None, extra=()) -> Manifest
     # only: {root: paths}, limits that root to these files and their parents; absent files are skipped
     # extra: (Entry, bytes) records that exist only in the stream
unpack(inp, roots, caps) -> Manifest
delta(out, before: Manifest, roots, caps) -> None
spool(inp, spool_file, caps) -> list[tuple[Entry, int]]                        # entry and data offset
apply(records, spool_file, roots, sent: Manifest, *, accept=None, last=("home", "exit-code")) -> None
     # accept(entry) -> bool is asked for every change and deletion; False raises TreeError
```

The stand-in Git directory of 3.5 is passed as `extra`; no temporary directory is built.

One stream format in both directions: per record a four-byte big-endian length, that many bytes of JSON, then `size` raw bytes when `data` is true; a zero length ends the stream. JSON keys: `root` (`"project"` or `"home"`), `path` (relative POSIX, surrogateescape), `type` (`dir`, `file`, `symlink`, `link`, `special`), `mode` (all `S_IMODE` bits), `mtime_ns`, `size`, `sha256`, `target`, `data`.

- **Scan** by directory descriptors with `lstat`; files are opened with `O_NOFOLLOW|O_NONBLOCK`. FIFOs, sockets and devices are `special` and never opened. A second path to one inode is `link` with `target` the first path. A directory without owner read or search permission is recorded with its mode and then opened up for the scan.
- **Caps**, checked while scanning and while receiving: at most 60000 records, the sum of `size` at most `scratch_bytes` (so a sparse file cannot exceed it), paths and link targets at most 4096 bytes, 100 components, one record's JSON at most 16 KiB. Exceeding one is an error.
- **Unpack and apply** never follow a link: every component is opened with `O_NOFOLLOW` below a root descriptor; files are written to a new `O_EXCL` name and renamed; `special` becomes a FIFO; `link` uses `os.link`; a directory without owner write permission is opened up before its children change; directory modes are set after their contents; `mtime_ns` is preserved.
- **Holder** (`holder.py`, in its own container, never runs repository code): `serve(stage, stdin, stdout, caps)`; `main()` takes `scratch_bytes` as its one argument and calls it with `/stage`. It reads `D`… `E` from stdin, unpacks under `/stage/project` and `/stage/home`, creates `/stage/tmp`, keeps the import manifest in memory, sends `K`, waits for `G`, rescans and streams `P`… `Q`.
- **Export is a complete manifest.** Every present entry is listed. `data` is true when the entry is new or its type, bytes or link target differ from the import. Missing entries are deletions.
- **The client** keeps its own manifest of what it sent. It refuses a record with `data` false whose type, size, `sha256` or target differs from that manifest. It spools the whole export to a temporary file outside both trees, validates it, then applies deletions, directories, files, links and modes, and writes `home/exit-code` last. So a change to an input reaches `check_inputs`, and a half-applied result never carries the exit marker.

A change that a command makes and undoes before it ends stays invisible, as with any runner. Inode numbers and change times differ between invocations.

### 3.5 Client (`client.py`)

`main(argv, env, config) -> int`; `bin/tld-verify-runner` loads `client.json` next to `bin/` and passes it. It accepts only `worker-verify PROJECT HOME - - -- ARGV...`, reads `TLD_WORKER_LIMITS` and picks the shape from the paths (3.3).

- **Tree shape:** packs all of `PROJECT` and `HOME`, applies the delta to both. The export is spooled into `tempfile.TemporaryFile(dir=scratch_root)`, which has no name, because `TMPDIR` is inside the home tree.
- **Worktree shape:** opens `PROJECT` component by component from `worktree_root` without following links. It refuses when `.venv` exists, or when `.gitignore`, `tests` or `tests/requirements.txt` is a link or not the expected type (both files may be absent). It sends only those two files and a stand-in Git directory (`.git/HEAD` = `ref: refs/heads/main\n`, `.git/config` = `[core]\n\trepositoryformatversion = 0\n\tbare = false\n`, empty `objects/` and `refs/heads/`), and all of `HOME`. From the export it accepts changes only under `.venv/` in `project`; any other difference there is an error. No `link` or `special` record; a symlink target is either relative and stays inside `.venv`, or is in `interpreters`. `home` changes are discarded. The environment is written to `.venv.partial-verify`, which is renamed to `.venv` as the last step; a leftover of that name is removed at the start of the next preparation, so a killed client leaves no half `.venv`. The worker can write to the worktree, so that removal walks by descriptor and never follows a link: a link or a file at that name is unlinked itself. The real Git directory and the rest of the worktree never leave the controller. `.git/info/exclude` is absent in the stand-in, so a repository that ignores `.venv` only there fails closed.
- **Exit status:** the command's status after a complete apply. Any runner failure: status `197` (`RUNNER_FAILED`) and one line `tld-verify-runner: <reason>` on stderr. `oom` adds the line `tld-verify-runner: memory limit reached`.
- **Signals:** on SIGTERM or SIGINT send `A`, shut down the sending side, exit 143. Cleanup is the launcher's job.

Rejected: status 125 for failures (it is a legal `expect_exit`).

### 3.6 Launcher (`launcher.py`)

`Launcher(config, engine, authenticate, listener)`; `serve_forever()` handles one connection at a time, so one verifier runs at a time and others wait in the listen queue. The guide requires `max_parallel: 1`, because waiting counts against the caller's time limit.

- **Start:** check the configuration, take an exclusive `flock` on `/run/tld-verify-launcher/lock` (`--runtime-dir` for tests; `--preflight` and `--reconcile` take the same lock and exit 1 when it is held), run `engine.preflight()` (exit 1 on any problem), `engine.reconcile()` (exit 1 when it fails), then accept. The socket is file descriptor 3 (`LISTEN_FDS=1`) or `--socket PATH`. Never an abstract socket.
- **Authentication** (`authenticate(sock, config, engine, *, proc=Path("/proc"))` in `launcher.py`): `SO_PEERCRED` uid and gid equal the workload ids; `SO_PEERPIDFD` (option 77) gives a descriptor; the last component of `/proc/<pid>/cgroup` is exactly `docker-<cid>.scope` or `<cid>` under a `docker` parent, where `cid` is the one running container with the configured Compose project and service labels and `oneoff=False` (none or several is a refusal); the descriptor shows the process is still alive afterwards. Refusal closes the connection with `F`. The socket mount is the primary boundary; this check is the second one, because the worker shares the user id.
- **Deadlines:** 10 s to receive the header; after validation one deadline `limits.seconds + 10` s covers import, command and export. A request above `max.seconds` is refused, never shortened.
- **Caller loss:** one watcher thread watches the connection and the deadline. On end of stream, reset, `A` or the deadline it sets a cancel flag and calls `job.kill()`, again every 0.5 s until the attached processes have ended; `kill()` also kills the local `docker` processes, so a container that did not exist yet cannot outlive the flag; `start_job` checks the flag between its calls; the main thread then fails out of its read and calls `close()`. A waiting connection that is already closed is dropped before anything is created.
- **Output:** the command's stdout and stderr are relayed; after `log_bytes + 1` bytes the command is killed, so the controller still sees its limit exceeded.
- **Result:** wait for the command, read status and OOM flag, **remove the command container**, then send `R`, then `G` to the holder and relay `P`… `Q`. A detached child therefore cannot change a file during the export.
- **Cleanup** runs on every path. When it fails the launcher exits non-zero; systemd restarts it and `reconcile` removes the leftovers before new work.
- **Logs:** one line per job with job id, shape, outcome and seconds. Never argv, environment, paths or output.

### 3.7 Docker (`engine.py`)

`Engine(config, run=subprocess.run, popen=subprocess.Popen)` builds argument lists only; no shell. `DOCKER_CONFIG` is an empty directory, so no proxy setting is injected.

```
class Engine:
    preflight() -> list[str]
    caller_container() -> str            # raises Refused
    reconcile() -> None                  # raises CleanupFailed
    start_job(request, job_id, cancelled) -> Job   # job_id 12 hex; removes what it made before raising EngineError
class Job:
    holder: subprocess.Popen             # attached, binary stdin and stdout
    start_command() -> subprocess.Popen  # stdout and stderr pipes
    command_result() -> tuple[int, bool] # status, OOM killed
    remove_command() -> None
    kill_command() -> None
    kill() -> None                       # thread-safe: kills the command and holder containers and the local docker processes
    close() -> None                      # removes containers and volume; raises CleanupFailed
```

Every object carries the labels `tld.verify-runner=1` and `tld.verify-runner.job=<id>`. The volume is `tvr-<job>`, the holder `tvr-<job>-hold`, the command `tvr-<job>-run`. Every Docker call has a 30 s timeout except the attached `run -i` and `start -a`, which the job deadline bounds.

- **Volume:** `volume create --driver local --opt type=tmpfs --opt device=tmpfs --opt o=size=<scratch_bytes - 16 MiB>,nr_inodes=200000,mode=0700,uid=U,gid=G,nosuid,nodev`. The 16 MiB are the verifier's `/dev/shm`, so writable space adds up to `scratch_bytes`.
- **Holder:** `run -i --rm` with `--pull never --network none --cap-drop ALL --security-opt no-new-privileges --read-only --user U:G --pids-limit 64 --cpus 1 --memory <scratch_bytes + 256 MiB> --log-driver none --no-healthcheck`, the volume at `/stage`, `package_dir` read-only at `/opt/tvr`, and as entrypoint `timeout` with the arguments `-s KILL <seconds + 60> <python> -I -c 'import sys; sys.path.insert(0, "/opt/tvr"); from tld_verify_runner.holder import main; sys.exit(main())' <scratch_bytes>`.
- **Command:** `create` then `start -a` with `--pull never --init --user U:G --network none --cap-drop ALL --security-opt no-new-privileges --read-only --ipc private --cgroupns private --pids-limit <processes> --cpus <cpus> --memory <m> --memory-swap <m> --shm-size 16m --log-driver none --no-healthcheck --ulimit core=1 --ulimit msgqueue=0 --ulimit nofile=1024:1024`; volume mounts with `volume-subpath` and `volume-nocopy`: `tmp` at `/tmp`, `project` at the project path, `home` at the home path; each `ro_mounts` entry read-only; `-w <project>`; `--entrypoint /usr/bin/env <image> -i NAME=VALUE... timeout -s KILL <seconds + 30> argv...`. For each variable of the image's own environment, `-e NAME` with that name removed from the launcher's environment, so the image values do not reach the container.
- **Preflight:** Engine 26 or later; cgroup v2; a `seccomp` security option; no user-namespace remapping; memory and swap limits supported; `SO_PEERPIDFD` available (Linux 6.5 or later); the image exists, declares no volume, and a probe container from it with every `ro_mounts` entry runs `/usr/bin/env`, `timeout` and `python` (so the daemon, not the launcher user, resolves the sources).

### 3.8 Deployment files

- `systemd/tld-verify-launcher.socket`: `ListenStream=/run/tld-verify/launcher.sock`, `SocketUser=root`, `SocketGroup=@CLIENT_GROUP@`, `SocketMode=0660`. `tmpfiles.conf`: `d /run/tld-verify 0750 root @CLIENT_GROUP@ -` and `d /run/tld-verify-launcher 0700 tld-verify tld-verify -`, so the directory exists before Docker mounts it.
- `.service`: `User=tld-verify`, `SupplementaryGroups=docker`, `Restart=always`, `RestartSec=2`, `StartLimitIntervalSec=0` (in `[Unit]`), `ReadWritePaths=/run/tld-verify-launcher`, `ExecStopPost=… --reconcile`, `NoNewPrivileges=yes`, `ProtectSystem=strict`, `ProtectHome=yes`, `PrivateTmp=yes`, `PrivateDevices=yes`, `CapabilityBoundingSet=`, `RestrictAddressFamilies=AF_UNIX`, `ProtectKernelTunables=yes`, `ProtectControlGroups=yes`, `UMask=0077`. No `ProtectProc`: the peer's `/proc` entry must be readable.
- `compose.verify-runner.yml` adds two read-only volumes to the service `controller` only: `/run/tld-verify:/run/tld-verify` and `${VERIFY_RUNNER_CLIENT_DIR:?}:/opt/tld-verify-runner`.
- `install.sh [--prefix-root DIR] [--client-python PATH] --client-gid N install|uninstall`: creates the system user `tld-verify`, copies the host files to `/usr/local/lib/tld-verify-runner` and `/etc/tld-verify-runner`, the units and tmpfiles entry, and the client (with `acceptance/accept.py`) to `/usr/local/share/tld-verify-runner/client` with its first line set to `#!<client-python> -I`; everything owned by root, not group- or world-writable. `@CLIENT_GROUP@` is the existing group with `--client-gid`, else a new group `tld-verify-client` with that id (systemd needs the group to exist). It never enables or starts a unit and never overwrites an existing JSON file. `uninstall` refuses while either unit is active, runs `--reconcile`, and removes everything but the user, the group and the JSON files. With `--prefix-root` it writes below `DIR` and creates no user.
- The native configuration then holds `"runner": "/opt/tld-verify-runner/bin/tld-verify-runner"`.

### 3.9 The scratch limit for this repository

`pyproject.toml` gains `tmp_path_retention_policy = "failed"` under `[tool.pytest.ini_options]`. The test `test_read_bytes_reads_at_most_limit_plus_one_when_the_file_grew` in `tests/core/test_sysml_files.py` patches `os.fstat` for its whole duration, which breaks the new cleanup at teardown; the patch moves into `with monkeypatch.context()`. The runner itself never raises a limit. Making the four limits configurable in `tld` is not part of this plan.

### 3.10 Spec and architecture changes

The spec change `openspec/changes/verify-runner/` adds the capability `verification-runner`. The architecture change `sysml/changes/verify-runner/`:

```
added part def Delivery::VerificationRunner
added dependency Delivery::dependency(VerificationRunner->Adapter::WorkerSandbox)
```

## ADRs

None (this repository has no ADR directory).

## Manual steps

Rollout is manual and happens after the merge of the implementation phases; nothing is needed before implementation.

### Before implementation

None.

### After implementation

**ma1 — Install and preflight on the target host (about 45 minutes).**
1. Check out the feature branch and read https://github.com/tkcs-lab/tkcs-lab-devflow/blob/feature/verify-runner/docs/guides/verify-runner.md.
2. Run `sudo deploy/verify-runner/install.sh --client-gid <controller gid> --client-python <interpreter in the controller> install`.
3. Fill `/etc/tld-verify-runner/launcher.json` (the image ID from `docker image inspect <image> --format '{{.Id}}'`) and the client's `client.json`.
4. Run `sudo -u tld-verify -g docker /usr/local/lib/tld-verify-runner/bin/tld-verify-launcher --config /etc/tld-verify-runner/launcher.json --preflight`. It must print no problem.
5. Enable the socket, add the Compose override to the controller only and set `runner`.
Report: preflight output, pass or fail.

**ma2 — Acceptance and adversarial checks (about 90 minutes).**
1. Run `acceptance/accept.py` inside the controller as the guide shows.
2. Work through the guide's adversarial procedure: connection attempts from the worker and the host, launcher restart during a run, and a leftover check with `docker ps -a` and `docker volume ls` filtered by the label.
Report: one pass or fail line per item.

**ma3 — Real verification run (about 90 minutes).**
1. Build the seed, set `verify_seconds` to 3600 and run `python -m tld.workers.verify_seed check` with the runner.
2. Record the duration and the peak scratch use of each command.
Report: the figures, and any command that did not pass.

**ma4 — Probe the client's plugin loading (about 30 minutes).**
1. In a throwaway worktree add `.opencode/` with a plugin that writes a marker, run one client turn from the controller and look for the marker.
Report: loaded or not. The runner does not close this gap; if the plugin loads, no live run starts.

## Risks and open questions

| Risk | Effect | How it is recognised; what to do |
|---|---|---|
| The target's image or host differs from the stand-in | preflight or the seed check fails | ma1, ma3; fix configuration, or report and re-plan |
| The host kernel is older than 6.5 | preflight fails, no fallback | the stated target is newer; the guide names the requirement |
| On cancel the controller returns before cleanup ends | the contract's "return only after cleanup" holds only for normal completion | stated in the guide; the launcher starts no next job before cleanup |
| A command needs more than 512 MiB, 2 GiB or 64 processes | verification fails | `No space left on device` or the memory line; report, do not raise the limit |
| The suite is slower on the target than measured | timeout | ma3; raise `verify_seconds` |
| `docker --mount` behaves differently with nested volume subpaths | the command container does not start | p6 integration test; the phase stops |
| A release-workflow test failed once with status 141 in a container | a flaky verification | ma3; report the test, never skip it |
| The launcher user is in the docker group | taking it over is root on the host | accepted by the owner; keep its code small and its input validated |
| Processes of the controller can submit jobs | they get a sandbox run, nothing more | by design |
| The worker and controller share the workspace and Git metadata | the runner does not protect either from the server's tools | stays an open item of the run guide |
| `ulimit core` does not stop a piped core handler on the host | core files of repository code on the host | ma2 check; report |

A worker that finds the named code different from section 2 stops with `status=blocked`.

## Implementation manifest

```yaml
plan_slug: verify-runner
manifest_version: 2
feature_branch: feature/verify-runner
tracking_issue: 153
spec_change: verify-runner
sysml_change: verify-runner
max_parallel: 2
manual_after:
  - id: ma1-install-preflight
    title: Install the runner on the target host and pass the preflight
    why: the host kernel, Docker and image are not available to CI
  - id: ma2-acceptance
    title: Run the acceptance script and the adversarial procedure
    why: isolation must be shown on the deployed host
  - id: ma3-real-verification
    title: Run the seeded verification check through the runner and record time and scratch use
    why: the contract limits must fit the real workload
  - id: ma4-plugin-probe
    title: Probe whether the OpenCode client loads plugins from its working directory
    why: the runner cannot confine the client
verify_after_merge:
  - .venv/bin/python -m pytest -q -k verify_runner
final_checks:
  - the CI job `verify-runner` is green on the pull request and reports no skipped test (it is the only evidence for isolation, limits and cleanup)
  - "`tld plan deviations check --file docs/plans/153/deviations.md --plan docs/plans/153/plan.md --all` exits 0"
  - the changelog has entries under [Unreleased] and no new version heading
  - "`tld ops docs-index check --profile .tld/toolkit.yaml` exits 0"
  - "`tld ops spec validate --profile .tld/toolkit.yaml` exits 0 and `openspec/changes/verify-runner` does not exist"
  - "`tld ops sysml render --check --profile .tld/toolkit.yaml` and `tld ops sysml check --profile .tld/toolkit.yaml` exit 0 and `sysml/changes/verify-runner` does not exist"
phases:
  - id: p1-wire-request
    title: Wire format, request validation and configuration
    depends_on: []
    complexity: M
    touches: [deploy/verify-runner/tld_verify_runner/__init__.py, deploy/verify-runner/tld_verify_runner/wire.py, deploy/verify-runner/tld_verify_runner/request.py, deploy/verify-runner/tld_verify_runner/config.py, tests/verify_runner_support.py, tests/core/test_verify_runner_wire.py]
    edit: [deploy/verify-runner/tld_verify_runner/__init__.py, deploy/verify-runner/tld_verify_runner/wire.py, deploy/verify-runner/tld_verify_runner/request.py, deploy/verify-runner/tld_verify_runner/config.py, tests/verify_runner_support.py, tests/core/test_verify_runner_wire.py]
    read: [src/tld/workers/process.py, src/tld/workers/native.py]
    verify:
      - run: .venv/bin/python -m pytest -q -k verify_runner_wire
    brief: |
      Read first: docs/guides/opencode-workers.md, docs/plans/153/plan.md
      Read sections 3.1, 3.2 and 3.3 of the plan. Standard library only, no tld import, Python 3.11 syntax.
      1. tests/verify_runner_support.py inserts deploy/verify-runner into sys.path (ROOT from conftest).
      2. wire.py: frame constants named after the table of 3.2, MAX_PAYLOAD, ProtocolError, send, recv, FrameWriter, FrameReader.
      3. request.py: Refused(Exception), Limits and Request frozen dataclasses, validate(data, config) with every rule of 3.3. Reasons name the rule, never the value.
      4. config.py: LauncherConfig, ClientConfig frozen dataclasses, load(path, require_root=True), load_client(path); unknown or missing keys and a group- or world-writable launcher file raise ConfigError.
      5. __init__.py: RUNNER_FAILED = 197.
      6. Tests: round trips; truncated and oversized frames; one accepted request per call shape built from the exact paths of section 2; one refusal per rule of 3.3, including a path holding a comma, a path holding "..", an environment name outside the list, a limit above max, an argv[0] with "=".
      Stop with status=blocked when native.py no longer builds the three call shapes of section 2.
    acceptance:
      - "Scenarios `An unsupported invocation` and `A limit above the administrator's maximum` have refusal tests in tests/core/test_verify_runner_wire.py"
      - "`grep -rn 'import tld\\|from tld' deploy/verify-runner` prints nothing"
  - id: p2-tree-holder
    title: Safe tree transfer and the holder process
    depends_on: [p1-wire-request]
    complexity: M
    worker_level: strong
    worker_level_reason: it unpacks and applies untrusted trees; a link or race mistake writes outside them
    touches: [deploy/verify-runner/tld_verify_runner/tree.py, deploy/verify-runner/tld_verify_runner/holder.py, tests/core/test_verify_runner_tree.py]
    edit: [deploy/verify-runner/tld_verify_runner/tree.py, deploy/verify-runner/tld_verify_runner/holder.py, tests/core/test_verify_runner_tree.py]
    read: [deploy/verify-runner/tld_verify_runner/wire.py, src/tld/workers/repository.py]
    verify:
      - run: .venv/bin/python -m pytest -q -k verify_runner_tree
    brief: |
      Read first: docs/plans/153/plan.md
      Read section 3.4.
      1. tree.py: TreeError and exactly the signatures of 3.4.
      2. Every open below a root descriptor uses O_NOFOLLOW per component; no string path of a tree is ever joined and opened.
      3. holder.py: main() and serve(stage, stdin, stdout, caps) as 3.4 says; tests pass tmp_path as stage.
      4. Tests: round trip of files, modes, mtime_ns, empty dirs, symlinks, hard links, a FIFO and non-UTF-8 names; delta flags and deletions; a record with data false and a different sha is refused; absolute, ".." and through-a-symlink paths are refused and nothing outside the root changes; a sparse file above the byte cap; a mode 000 directory; exit-code written last (a failing apply leaves none); holder sequence over pipes.
      5. One parametrized test runs check_inputs after a full pack, holder and apply round trip and expects it to raise for: a deleted input, a symlink to identical bytes, a parent directory swapped for a symlink, a FIFO, a same-size edit with mtime restored, and a hard link sorting before and after the input; one unchanged run passes. A record with data false and only a new mode is applied.
      Stop with status=blocked when check_inputs in repository.py reads anything a record does not carry.
    acceptance:
      - "Scenario `A changed input is visible` is a test: after apply, tld.workers.repository.check_inputs raises for a changed content, mode and hard-linked input"
  - id: p3-engine
    title: Docker engine calls, preflight and reconcile
    depends_on: [p1-wire-request]
    complexity: M
    touches: [deploy/verify-runner/tld_verify_runner/engine.py, tests/core/test_verify_runner_engine.py]
    edit: [deploy/verify-runner/tld_verify_runner/engine.py, tests/core/test_verify_runner_engine.py]
    read: [deploy/verify-runner/tld_verify_runner/request.py, deploy/verify-runner/tld_verify_runner/config.py]
    verify:
      - run: .venv/bin/python -m pytest -q -k verify_runner_engine
    brief: |
      Read first: docs/plans/153/plan.md
      Read section 3.7; the class and method names there are the interface p4 uses.
      1. engine.py: CleanupFailed, Engine, Job exactly as listed, with the flags of 3.7 verbatim. Engine takes run and popen callables so tests record argument lists. A test fails in turn volume create, holder start and command create, and times one call out: everything created is removed or CleanupFailed is raised. When the container kill reports no such container, kill() still ends the attached holder and command processes and does not raise.
      2. Tests with a fake docker: the exact argv of volume, holder and command for a fixed request; image variables are passed as bare -e and removed from the child environment; no argument comes from the request except paths, argv, env and limits; close() removes all three and raises CleanupFailed when one fails; reconcile removes every labelled object; caller_container refuses none and two; one preflight problem per bullet of 3.7.
      Stop with status=blocked when a flag of 3.7 is rejected by `docker create --help` of a local Docker 26 or later.
    acceptance:
      - "`grep -n 'shell=True\\|os.system' deploy/verify-runner/tld_verify_runner/engine.py` prints nothing"
      - "Scenario `The launcher restarts` has a reconcile test in tests/core/test_verify_runner_engine.py"
  - id: p4-launcher
    title: Host launcher, peer authentication and cleanup
    depends_on: [p3-engine]
    complexity: M
    worker_level: strong
    worker_level_reason: authentication, deadlines and cleanup under concurrency are security-sensitive
    touches: [deploy/verify-runner/tld_verify_runner/launcher.py, deploy/verify-runner/bin/tld-verify-launcher, tests/core/test_verify_runner_launcher.py]
    edit: [deploy/verify-runner/tld_verify_runner/launcher.py, deploy/verify-runner/bin/tld-verify-launcher, tests/core/test_verify_runner_launcher.py]
    read: [deploy/verify-runner/tld_verify_runner/engine.py, deploy/verify-runner/tld_verify_runner/wire.py, deploy/verify-runner/tld_verify_runner/request.py]
    verify:
      - run: .venv/bin/python -m pytest -q -k verify_runner_launcher
    brief: |
      Read first: docs/plans/153/plan.md
      Read sections 3.2 and 3.6.
      1. launcher.py: authenticate(sock, config, engine, *, proc=Path("/proc")), Launcher(config, engine, authenticate, listener) with serve_forever and serve_one, main(argv) with --config, --socket, --runtime-dir, --preflight, --reconcile. No configuration switch turns authentication off; tests inject a function.
      2. bin/tld-verify-launcher: `#!/usr/bin/python3 -I`, adds its parent's parent to sys.path, calls main; mode 0755.
      3. Tests with a fake engine whose Job uses real subprocesses (/bin/sh) over temporary pipes: the success sequence with R before G; the command container is removed before G; relay stops at log_bytes + 1; deadline; end of stream and A during import, run and export each call close(); a closed waiting connection creates nothing; CleanupFailed exits non-zero; reconcile runs before the first accept; authenticate refuses a wrong uid, a wrong cgroup, a substring of the container id, no container and two, and accepts both cgroup forms against a fake proc directory. It also refuses a wrong gid, a peer gone before the last pidfd check and a oneoff container. With two live clients close() of the first job comes before start_job of the second; a client that sends no header, or one byte at a time, and an import that stalls after K are dropped at an injected deadline and the next client is served. A fake Job whose first kill() does nothing: end of stream, A and the deadline before the holder is up, between create and start and just after start each reach close() quickly, start nothing further and serve the next client. While close() blocks the client gets Q but no end of stream; on CleanupFailed it gets F after Q. With the lock held by another process, --reconcile and --preflight exit 1 and make no Docker call.
      Stop with status=blocked when Engine or Job differ from section 3.7.
    acceptance:
      - "Scenarios `Another process connects`, `The caller disappears` and `The launcher restarts` are tests in tests/core/test_verify_runner_launcher.py"
      - "this launcher, with the client and holder, is what the part def `Delivery::VerificationRunner` of the architecture change names"
  - id: p5-client
    title: Runner client for the three call shapes
    depends_on: [p2-tree-holder]
    complexity: M
    touches: [deploy/verify-runner/tld_verify_runner/client.py, deploy/verify-runner/bin/tld-verify-runner, tests/core/test_verify_runner_client.py, tests/core/test_verify_runner_calls.py]
    edit: [deploy/verify-runner/tld_verify_runner/client.py, deploy/verify-runner/bin/tld-verify-runner, tests/core/test_verify_runner_client.py, tests/core/test_verify_runner_calls.py]
    read: [deploy/verify-runner/tld_verify_runner/tree.py, deploy/verify-runner/tld_verify_runner/holder.py, deploy/verify-runner/tld_verify_runner/wire.py, src/tld/workers/process.py, tools/verify-seed/prepare-env]
    verify:
      - run: .venv/bin/python -m pytest -q -k verify_runner_client
      - run: .venv/bin/python -m pytest -q -k verify_runner_calls
    brief: |
      Read first: docs/plans/153/plan.md
      Read sections 3.2 to 3.5.
      1. client.py: main(argv, env, config) -> int as 3.5 says, using tree.py for pack and apply.
      2. bin/tld-verify-runner: `#!/usr/bin/env -S python3 -I`, adds its parent's parent to sys.path, loads ../client.json; mode 0755.
      3. Tests with a fake launcher thread that runs holder.serve on a temporary stage and runs argv there with paths rewritten: each shape; exit status passthrough and 197 cases; expect-exit marker readable; worktree refusals (.venv exists, linked tests directory, a change outside .venv, a link leaving .venv, a hard link) each leave the worktree unchanged; SIGTERM sends A and exits 143.
      4. The worktree test decodes the sent stream: the project paths are the two files and the stand-in Git entries, and canaries in a source file and in the real .git occur nowhere. Linked <run>, <label>, .gitignore and tests/requirements.txt are refused before any connection. Unchanged means a full snapshot (type, mode, bytes, link target), .git included. SIGKILL during a large .venv apply leaves no .venv, the retry succeeds and .venv.partial-verify is gone. A planted .venv.partial-verify (a link to an outside directory with a canary, a directory holding such a link, a file) leaves the outside tree unchanged. A preparation that writes in HOME leaves the caller's HOME unchanged.
      5. tests/core/test_verify_runner_calls.py (no Docker): record every call of a stub runner under the real NativeController.verify_commands with a seed, _prepare_worktree, finish.retire and finish.structural_checks; each passes the client's shape selection and request.validate (three seeded tree calls, one worktree, one retire tree, one final tree).
      6. A fake launcher sends F, closes after R before Q, sends a complete export then F, and sends a corrupt export: each gives exit 197, one reason line, no exit-code and unchanged trees; so does a missing socket.
      Stop with status=blocked when prepare-env writes outside .venv and HOME.
    acceptance:
      - "Scenarios `A command exits with its own status` and `A preparation writes elsewhere` are tests in tests/core/test_verify_runner_client.py"
  - id: p6-docker-tests
    title: Docker tests for the call shapes and confinement, and a CI job
    depends_on: [p4-launcher, p5-client]
    complexity: M
    touches: [tests/core/test_verify_runner_docker.py, tests/verify_runner_docker_support.py, tests/fixtures/verify-runner/Dockerfile, .github/workflows/test.yml, deploy/verify-runner/tld_verify_runner/wire.py, deploy/verify-runner/tld_verify_runner/request.py, deploy/verify-runner/tld_verify_runner/config.py, deploy/verify-runner/tld_verify_runner/tree.py, deploy/verify-runner/tld_verify_runner/holder.py, deploy/verify-runner/tld_verify_runner/engine.py, deploy/verify-runner/tld_verify_runner/launcher.py, deploy/verify-runner/tld_verify_runner/client.py, deploy/verify-runner/bin/tld-verify-runner, deploy/verify-runner/bin/tld-verify-launcher]
    edit: [tests/core/test_verify_runner_docker.py, tests/verify_runner_docker_support.py, tests/fixtures/verify-runner/Dockerfile, .github/workflows/test.yml, deploy/verify-runner/tld_verify_runner/wire.py, deploy/verify-runner/tld_verify_runner/request.py, deploy/verify-runner/tld_verify_runner/config.py, deploy/verify-runner/tld_verify_runner/tree.py, deploy/verify-runner/tld_verify_runner/holder.py, deploy/verify-runner/tld_verify_runner/engine.py, deploy/verify-runner/tld_verify_runner/launcher.py, deploy/verify-runner/tld_verify_runner/client.py, deploy/verify-runner/bin/tld-verify-runner, deploy/verify-runner/bin/tld-verify-launcher]
    read: [tests/core/test_native_boundary.py, tests/core/test_verify_seed_tools.py, tests/conftest.py]
    verify:
      - run: .venv/bin/python -m pytest -q -k verify_runner
    brief: |
      Read first: docs/plans/153/plan.md, docs/guides/opencode-native-run.md
      Read sections 3.3 to 3.7. Fix only small defects the tests find (no interface change) and list each in Deviations; a larger one is status=blocked.
      1. Dockerfile: FROM python:3.13 with node copied from node:22-slim; it already has git. No apt step.
      2. Support module: tests are skipped unless VERIFY_RUNNER_IMAGE (not prefixed TLD_) is set; with VERIFY_RUNNER_REQUIRED=1 a missing image, Docker or cgroup v2 fails instead, and one test runs pytest in a subprocess to prove that. The launcher runs in a thread with an injected authenticator; workload ids are os.getuid/getgid. Build the image and run these tests locally when Docker is there and say in Deviations when it is not.
      3. Cases: the three call shapes; the real NativeController.verify_commands with a seed built by stubs as in test_verify_seed_tools; finish.retire with a stub package that moves a change directory; persistence across calls; python, git and node versions equal the image's; a prepared .venv runs in a second container at the same path.
      4. Seen from inside: CapEff, CapPrm and CapBnd are 0, NoNewPrivs 1, Seccomp 2, configured uid and gid, writes to /, /usr and each ro_mounts target fail, image ENV values are absent, /proc/net/dev lists only lo, 127.0.0.1 works.
      5. With positive controls: a canary the caller can read just before and after is unreadable inside; a listener on the bridge gateway is reached from a plain bridge container and not from the verifier.
      6. test.yml: new job verify-runner on ubuntu-latest, permissions contents read, actions pinned by the same commit SHAs as the job test; it builds the image, sets both variables, runs `python -m pytest tests -q -k verify_runner -rs` and fails when the output reports a skip.
      Stop with status=blocked when Docker rejects nested volume-subpath mounts.
    acceptance:
      - "Scenarios `Controller files stay out of reach`, `Loopback works` and `A prepared environment is used elsewhere` are tests in tests/core/test_verify_runner_docker.py"
      - "the job verify-runner exists in .github/workflows/test.yml, sets VERIFY_RUNNER_REQUIRED=1, and the pull request names that workflow under Security"
  - id: p6b-docker-limits
    title: Docker tests for limits, cleanup, authentication and the acceptance script
    depends_on: [p6-docker-tests, p8-acceptance]
    complexity: M
    touches: [tests/core/test_verify_runner_limits.py, tests/verify_runner_launcher_wrapper.py, deploy/verify-runner/tld_verify_runner/wire.py, deploy/verify-runner/tld_verify_runner/request.py, deploy/verify-runner/tld_verify_runner/config.py, deploy/verify-runner/tld_verify_runner/tree.py, deploy/verify-runner/tld_verify_runner/holder.py, deploy/verify-runner/tld_verify_runner/engine.py, deploy/verify-runner/tld_verify_runner/launcher.py, deploy/verify-runner/tld_verify_runner/client.py, deploy/verify-runner/bin/tld-verify-runner, deploy/verify-runner/bin/tld-verify-launcher]
    edit: [tests/core/test_verify_runner_limits.py, tests/verify_runner_launcher_wrapper.py, deploy/verify-runner/tld_verify_runner/wire.py, deploy/verify-runner/tld_verify_runner/request.py, deploy/verify-runner/tld_verify_runner/config.py, deploy/verify-runner/tld_verify_runner/tree.py, deploy/verify-runner/tld_verify_runner/holder.py, deploy/verify-runner/tld_verify_runner/engine.py, deploy/verify-runner/tld_verify_runner/launcher.py, deploy/verify-runner/tld_verify_runner/client.py, deploy/verify-runner/bin/tld-verify-runner, deploy/verify-runner/bin/tld-verify-launcher]
    read: [tests/verify_runner_docker_support.py, tests/core/test_verify_runner_docker.py, deploy/verify-runner/acceptance/accept.py]
    verify:
      - run: .venv/bin/python -m pytest -q -k verify_runner
    brief: |
      Read first: docs/plans/153/plan.md
      Read sections 3.6 and 3.7. Same skip rules as p6 (tests/verify_runner_docker_support.py). Fix only small defects (no interface change) and list each in Deviations; a larger one is status=blocked.
      1. cpu.max, memory.max, memory.swap.max 0 and pids.max equal the request. Writes split over home, project, /tmp and /dev/shm fail with ENOSPC at or below scratch_bytes and succeed just under it. After each exceeded limit the next call succeeds.
      2. A sleeping command and a fork loop are gone by the deadline. A setsid child that keeps rewriting a project and a home file cannot change the export.
      3. Cancel and client kill: first poll until holder, command, volume and the child's marker exist, then kill, then all are gone within a bound.
      4. Runner failures (image removed after preflight, failing docker start) exit 197, never 125, with trees unchanged.
      5. Real launcher as a subprocess with the listener on fd 3 and LISTEN_FDS=1, started through a test-only wrapper in tests/ that injects the authenticator and loads the configuration with require_root=False (bin/tld-verify-launcher has no option for either, and a test asserts that): SIGKILL it mid-job, restart, the labelled objects are gone before the next request and an unlabelled container and volume survive.
      6. The client in a container with Compose labels passes the real authenticate; an unlabelled container and a host process with the workload uid are refused.
      7. accept.py through the real runner exits 0 with PASS for every named check.
      Stop with status=blocked when a limit cannot be observed inside the container.
    acceptance:
      - "Scenarios `A limit is exceeded`, `The caller disappears` and `Another process connects` each have a real-Docker test in tests/core/test_verify_runner_limits.py"
  - id: p7-deploy
    title: systemd units, Compose override, configuration examples and installer
    depends_on: [p4-launcher, p5-client]
    complexity: M
    touches: [deploy/verify-runner/systemd/*, deploy/verify-runner/compose.verify-runner.yml, deploy/verify-runner/config/*, deploy/verify-runner/install.sh, tests/core/test_verify_runner_deploy.py]
    edit: [deploy/verify-runner/systemd/tld-verify-launcher.socket, deploy/verify-runner/systemd/tld-verify-launcher.service, deploy/verify-runner/systemd/tmpfiles.conf, deploy/verify-runner/compose.verify-runner.yml, deploy/verify-runner/config/launcher.example.json, deploy/verify-runner/config/client.example.json, deploy/verify-runner/install.sh, tests/core/test_verify_runner_deploy.py]
    read: [deploy/install.sh, tests/core/test_board_deploy.py, deploy/verify-runner/tld_verify_runner/config.py]
    verify:
      - run: .venv/bin/python -m pytest -q -k verify_runner_deploy
    brief: |
      Read first: docs/plans/153/plan.md
      Read section 3.8.
      1. Write the unit files, tmpfiles.conf, the override and install.sh (POSIX sh, set -eu) exactly as 3.8 says; the examples hold placeholders and the defaults of 3.3.
      2. Tests: parse units and override and assert every directive of 3.8; the override names only the service controller and no docker socket appears anywhere; the examples load with config.load after filling placeholders; install.sh --prefix-root twice then uninstall leaves only the two JSON files (stub PATH); installed modes are not group- or world-writable; uninstall with an active unit (stub systemctl) fails and removes nothing, and with inactive units runs --reconcile before removing; accept.py is in the installed client directory when the source exists; a logging systemctl stub sees no enable or start. StartLimitIntervalSec is in [Unit].
      Stop with status=blocked when a directive makes `systemd-analyze verify` report an error.
    acceptance:
      - "`grep -rn 'docker.sock' deploy/verify-runner` prints nothing"
      - "`grep -n 'systemctl enable\\|systemctl start' deploy/verify-runner/install.sh` prints nothing"
  - id: p8-acceptance
    title: Target-host acceptance script
    depends_on: [p5-client]
    complexity: S
    touches: [deploy/verify-runner/acceptance/accept.py, tests/core/test_verify_runner_accept.py]
    edit: [deploy/verify-runner/acceptance/accept.py, tests/core/test_verify_runner_accept.py]
    read: [deploy/verify-runner/tld_verify_runner/client.py]
    verify:
      - run: .venv/bin/python -m pytest -q -k verify_runner_accept
    brief: |
      Read first: docs/plans/153/plan.md
      Read sections 3.3, 3.5 and 3.7.
      1. accept.py --runner PATH [--canary FILE]...: for each check it makes a tld-verify-<random>/project and runtime under /tmp, calls the runner as the controller does and prints `PASS name` or `FAIL name`; exit 1 on any FAIL. Checks: status, home write and read back, persistence, expect marker, canaries and the seed source unreadable, no caller process visible (no /proc/*/cmdline holds the random argument of a process it starts), outbound connect refused, loopback, read-only root, scratch limit, memory limit, process limit, detached child, timeout, cancel.
      2. Canaries are files it creates with random content, plus the ones given; it prints no file content. Each resource probe asks for just over its limit and ends by itself; --skip limits leaves the scratch, memory and process checks out.
      3. Tests: run it with --skip limits against a pass-through stand-in and assert the exact PASS and FAIL set by name.
      Stop with status=blocked when a check needs a tool outside python3 and sh.
    acceptance:
      - "against the pass-through runner tests/fixtures/opencode-native/runner the script exits 1 and reports the canary check as FAIL"
  - id: p9-pytest-scratch
    title: Remove passed tests' temporary files
    depends_on: []
    complexity: S
    touches: [pyproject.toml, tests/core/test_sysml_files.py]
    edit: [pyproject.toml, tests/core/test_sysml_files.py]
    read: []
    verify:
      - run: .venv/bin/python -m pytest -q -k sysml_files
    brief: |
      Read first: docs/plans/153/plan.md
      Read section 3.9.
      1. Add tmp_path_retention_policy = "failed" under [tool.pytest.ini_options].
      2. In test_read_bytes_reads_at_most_limit_plus_one_when_the_file_grew patch files.os.fstat inside `with monkeypatch.context() as patched:` around the pytest.raises; keep the assertion.
      3. Run the whole suite; any other test that now errors at teardown is fixed the same way without touching its assertions.
      Stop with status=blocked when a fix would change what a test asserts.
    acceptance:
      - "`grep -n 'tmp_path_retention_policy = \"failed\"' pyproject.toml` matches"
      - "the whole suite passes"
  - id: p10-retire
    title: Guide, docs index, changelog and archives
    depends_on: [p6b-docker-limits, p7-deploy, p9-pytest-scratch]
    complexity: M
    touches: [docs/guides/verify-runner.md, docs/guides/opencode-native-run.md, docs/README.md, CHANGELOG.md, openspec/**, sysml/**, docs/architecture.md, docs/architecture.svg]
    edit: [docs/guides/verify-runner.md, docs/guides/opencode-native-run.md, docs/README.md, CHANGELOG.md]
    read: [docs/plans/153/plan.md]
    verify:
      - run: .venv/bin/python cli/tld ops docs-index check
      - run: .venv/bin/python -m pytest -q -k verify_runner
    brief: |
      Read first: docs/plans/153/plan.md, docs/guides/opencode-native-run.md
      1. docs/guides/verify-runner.md (under 400 lines): what it is; install; the two configuration files; native configuration (runner, max_parallel 1, verify_seconds 3600, output_bytes); acceptance script; adversarial procedure (connect from the worker and from the host, restart the launcher mid-run, kill the client, leftover check, core dump check); rollback (stop and disable the socket, remove the override, recreate only the controller, install.sh uninstall, restore the previous native configuration); limitations and deployment blockers (every row of section 6 that stays, the docker group, the plugin-loading probe ma4 as an open blocker).
      2. opencode-native-run.md: one sentence in the runner bullet of the deployment checklist linking the new guide.
      3. docs/README.md: one row under Guides for guides/verify-runner.md. CHANGELOG.md under [Unreleased]: Added, the runner; Changed, the test temporary files.
      4. In this order: (1) reconcile openspec/changes/verify-runner/ with the deviations file; (2) `git diff --quiet $(git merge-base HEAD origin/main) origin/main -- openspec/specs` must exit 0, otherwise stop with status=blocked; (3) tld ops spec archive --profile .tld/toolkit.yaml verify-runner; (4) tld ops spec validate --profile .tld/toolkit.yaml exits 0; (5) grep -rn "TBD" openspec/specs prints nothing; (6) commit.
      5. In this order: (1) reconcile sysml/changes/verify-runner/ with the deviations file; (2) tld ops sysml archive --profile .tld/toolkit.yaml verify-runner, a `changed since` finding stops with status=blocked naming the file; (3) tld ops sysml check and tld ops sysml render --check, both with --profile .tld/toolkit.yaml, exit 0; (4) commit.
      6. No host name, account, address or path of any deployment appears in the guide.
    acceptance:
      - "`tld ops docs-index check --profile .tld/toolkit.yaml` exits 0"
      - "`grep -n 'guides/verify-runner.md' docs/README.md` matches"
      - "`openspec/changes/verify-runner` and `sysml/changes/verify-runner` do not exist"
```
