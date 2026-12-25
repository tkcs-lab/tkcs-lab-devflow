# A sandbox runner for native verification

> Historical record once merged: read it only to understand why a change was made.

## Summary

**Use it:** An administrator runs `deploy/verify-runner/install.sh`, fills two small JSON files, starts one systemd socket, adds one Compose override and sets `runner` in the native configuration. Native runs then execute every repository command in a throwaway container. `acceptance/accept.py` and the guide show what to check before a live run.

**Scope:** A new deployable component (Linux 6.5 or later), its tests, two CI jobs (one runs the whole seeded check, which holds the full suite twice and takes well over an hour, on pull requests that touch the runner) and a guide. The `tld` package and both adapters do not change. Nothing is deployed or started by this work. This repository's test run now deletes the temporary files of passed tests, and one test file takes the interpreter that runs it.

**Security:** The launcher drives Docker, so taking it over means root on the host. It accepts only one configured container, lets the caller choose no image, mount or host path, and never opens a file of the caller's trees. Verifiers have no network or capability and a read-only root. The pull request changes the workflow `.github/workflows/test.yml` and adds `verify-runner-suite.yml`.

**Performance:** Each invocation copies its trees in and out and starts two containers. At the contract's one CPU this repository's full suite took 34 minutes on a stand-in, so `verify_seconds` is set to 3600. A phase evaluation runs the suite at least three times. More CPUs shorten it only with parallel tests (decision O1).

**Review focus:** How results return without hiding a changed input (3.4). Who may connect (3.6). Cleanup and deadlines (3.6). The worktree preparation (3.5). The owner decisions at the end of Risks and open questions.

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
| Full suite unsplit with `tmp_path_retention_policy=failed`, at 1, 2 and 4 CPUs | 34, 34 and 32 minutes; scratch peak 182 MiB; memory peak 454, 518 and 452 MiB; at most 16 processes |
| The same runs | 9930 passed, 158 skipped, 4 failed for the missing PyYAML (3.9) |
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
| `N` | export refused | one printable line |
| `C` | cleaned | empty |
| `A` | abort | empty |
| `F` | failure | one printable line, at most 200 bytes |

`FrameWriter(stream, type)` (`write`, `close` sends nothing) and `FrameReader(stream, data_type, end_type)` (`read(n)`, b"" at the end frame; `F` or `A` raises `ProtocolError`) let `tree.py` use plain byte streams.

Client to launcher: `H`; wait `K`; `D`… `E`; receive `O`/`X`…, `R`, then either `P`… `Q` or `N` (export refused, one reason line), then `C` (cleaned). The launcher sends `C` only after the containers and the volume are confirmed gone. `F` may come at any point and ends the exchange. The client applies nothing before `C`; a stream that ends without `C` is a runner failure, so a launcher killed after `Q` cannot look like success.

### 3.3 Request, limits and configuration (`request.py`, `config.py`)

Header: `{"v":1,"shape":"tree"|"worktree","project":str,"home":str,"argv":[str],"env":{str:str},"limits":{...}}`; unknown or missing keys are refused. `validate(data, config) -> Request` (frozen dataclass with the same fields) raises `Refused(reason)`.

- Paths: absolute, normalized (equal to `posixpath.normpath`), only `[A-Za-z0-9._/-]`, no component `..`. This keeps them safe inside a comma-separated mount option.
- `tree` shape: `project` matches `<scratch_root>/tld-(verify|retire|final)-[A-Za-z0-9_]+/(project|tree)`; `home` is the sibling `runtime` of a `tld-verify` project, or `<scratch_root>/tld-offline-[A-Za-z0-9_]+`.
- `worktree` shape: `project` is `<worktree_root>/<run>/<label>` (exactly two components); `home` matches `<scratch_root>/tld-worktree-seed-[A-Za-z0-9_]+`; `argv` equals `["/bin/sh","-ec",'cd -- "$1" && exec "$2"',"prepare",project,home+"/seed/bin/prepare-env"]`.
- `argv`: 1 to 1000 strings, no NUL, at most 131072 bytes together; `argv[0]` holds no `=`.
- `env`: names only from `HOME PATH LANG TMPDIR GIT_ALLOW_PROTOCOL OPENSPEC_TELEMETRY CI TLD_VERIFY_SEED TLD_CACHE_DIR PIP_NO_INDEX PIP_FIND_LINKS TLD_WORKER_LIMITS`; values without NUL, at most 4096 bytes; `HOME` and `TMPDIR` equal `home`.
- `limits`: exactly `seconds log_bytes memory_bytes scratch_bytes processes cpus`, positive integers. `memory_bytes`, `processes` and `cpus` must equal the configured `unit` (3.7); `seconds`, `log_bytes` and `scratch_bytes` must not exceed the configured `max`; `scratch_bytes` is at least 64 MiB. Anything else is refused and a limit is never changed.

Launcher configuration (JSON file, exactly these keys): `image` (`sha256:<64 hex>`), `workload_uid`, `workload_gid`, `compose_project`, `compose_service`, `worktree_root`, `scratch_root`, `slice` (`<name>.slice`, no dash in the name, because a dash nests slices), `unit` (`memory_bytes`, `processes`, `cpus`), `max` (`seconds`, `log_bytes`, `scratch_bytes`), `accept_piped_core` (boolean), `ro_mounts` (list of `{"source","target"}`, same path charset), `python` (interpreter inside the image), `docker` (path of the CLI), `package_dir` (host directory that holds `tld_verify_runner`). The launcher refuses a configuration file that is group- or world-writable or not owned by root; `load(path, require_root=True)` lets tests turn the owner check off.

Client configuration `client.json` next to `bin/`: `socket`, `worktree_root`, `scratch_root`, `interpreters` (absolute paths a virtual-environment link may point to).

Example values: `unit` 2 GiB, 64 processes, 1 CPU (the constants of `Limits` in `process.py`); `max` 7200 s, 64 MiB log, 512 MiB scratch; `accept_piped_core` false. The log maximum is the upper bound of `output_bytes` in the native configuration, whose default of 16 MiB is therefore accepted. Settings that work together:

```json
"runner": "/opt/tld-verify-runner/bin/tld-verify-runner", "verify_seconds": 3600, "output_bytes": 16777216, "max_parallel": 1
```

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
validate(records, spool_file, sent: Manifest, caps, *, accept=None) -> Plan  # pure; raises TreeError
apply(plan, spool_file, roots, *, last=("home", "exit-code")) -> None
     # accept(entry) -> bool is asked for every change and deletion; False raises TreeError
     # Plan: the ordered, already checked changes and deletions
```

The stand-in Git directory of 3.5 is passed as `extra`; no temporary directory is built.

One stream format in both directions: per record a four-byte big-endian length, that many bytes of JSON, then `size` raw bytes when `data` is true; a zero length ends the stream. JSON keys: `root` (`"project"` or `"home"`), `path` (relative POSIX, surrogateescape), `type` (`dir`, `file`, `symlink`), `mode` (0 to 0o777), `mtime_ns`, `size`, `sha256`, `target`, `data`.

**Only three types travel.** A file with `st_nlink != 1`, a FIFO, socket or device, a setuid, setgid or sticky bit, and a directory without owner read, write and search permission are refused; nothing is skipped, masked or rebuilt. This is compatible with the controller: `check_inputs` and `read_snapshot` reject links and special files and compare the whole mode (`src/tld/workers/repository.py:158,187`), so all of `0o777` is carried exactly. In the retirement and final-check shapes symlinks are refused as well, because the controller writes into that tree before it checks it (`finish.py:36`).

- **Scan** by directory descriptors with `lstat`; files are opened with `O_NOFOLLOW|O_NONBLOCK`.
- **Caps**, checked while scanning and while receiving: at most 60000 records, 32 MiB of record JSON in all and 16 KiB in one, the sum of `size` at most `scratch_bytes` (so a sparse file cannot exceed it), paths and link targets at most 4096 bytes, 100 components.
- **Validation is complete before the first write.** A pure pass over the whole spool checks: the exact key set, no duplicate JSON key, exact types (`bool` is not an integer) and bounded integers; `os.fsdecode(os.fsencode(path)) == path`, no empty, `.` or `..` component, no NUL; uniqueness and parent checks on the encoded bytes; every parent present as a `dir` record; data length equal to `size`, `sha256` recomputed, no trailing bytes; `data` false only for a path the client sent with equal type, size, hash and target.
- **Unpack and apply** open every component with `O_NOFOLLOW` below a root descriptor; a file is written to a new `O_EXCL` name and renamed; modes and times are set with `fchmod` and `utime` on an open descriptor, never by name; `mtime_ns` is preserved. A directory replaced by another type, or the reverse, is removed by descriptor without following links.
- **Exit marker:** an old `home/exit-code` is removed before the first change and the new one is written last. Any exception during apply is a runner failure, so a half-applied result never passes.
- **Holder** (`holder.py`, in its own container, never runs repository code): `serve(stage, stdin, stdout, caps)`; `main()` takes `scratch_bytes` as its one argument and calls it with `/stage`. It reads `D`… `E`, unpacks under `/stage/project` and `/stage/home`, creates `/stage/tmp`, keeps the import manifest in memory, sends `K`, waits for `G`, rescans and streams `P`… `Q`, or `N` with the reason when an entry is refused.
- **Export is a complete manifest.** Every present entry is listed; `data` is true when the entry is new or its type, bytes or link target differ. Missing entries are deletions, so a change to an input reaches `check_inputs`.

**A refused export** (`N`, or the client's validation; the 197-to-1 rule of 3.5 holds here too) applies nothing, and the client removes an existing `home/exit-code`, so an old marker cannot answer for this run. When the command's status is not 0 the client returns that status and prints the reason: it cannot create a pass, because no marker is written. When the status is 0 it is a runner failure.

A change that a command makes and undoes before it ends stays invisible, as with any runner. Inode numbers and change times differ between invocations. The security review of this boundary is not optional: the profile requires `security-reviewer`, blocking, on every implementation phase and on the final diff.

### 3.5 Client (`client.py`)

`main(argv, env, config) -> int`; `bin/tld-verify-runner` loads `client.json` next to `bin/` and passes it. It accepts only `worker-verify PROJECT HOME - - -- ARGV...`, reads `TLD_WORKER_LIMITS` and picks the shape from the paths (3.3).

- **Tree shape:** packs all of `PROJECT` and `HOME`, applies the delta to both. The export is spooled into `tempfile.TemporaryFile(dir=scratch_root)`, which has no name, because `TMPDIR` is inside the home tree.
- **Worktree shape:** opens `PROJECT` component by component from `worktree_root` without following links. It refuses when `.venv` or `.venv.partial-verify` exists in any form, or when `.gitignore`, `tests` or `tests/requirements.txt` is a link or not the expected type (both files may be absent; each is read through `O_NOFOLLOW|O_NONBLOCK`, checked with `fstat` and capped at 1 MiB). It sends only those two files and a stand-in Git directory (`.git/HEAD` = `ref: refs/heads/main\n`, `.git/config` = `[core]\n\trepositoryformatversion = 0\n\tbare = false\n`, empty `objects/` and `refs/heads/`), and all of `HOME`. From the export it accepts changes only under `.venv/` in `project`. A symlink there targets one name in its own directory, never `.` or `..`, or an exact `interpreters` entry. `home` changes are discarded.
- **Publication:** the client creates `.venv.partial-verify` with an exclusive `mkdir`, opens it with `O_NOFOLLOW`, works only from that descriptor and publishes it with `renameat2(RENAME_NOREPLACE)` (through `ctypes`). There is no fallback: `EEXIST`, `ENOSYS` or `EINVAL` is a runner failure, so a `.venv` that appears meanwhile, even an empty directory, is never replaced. Nothing left behind is ever removed: each preparation gets a new worktree (`worktree.py:127`), so a leftover is not legitimate. The worker can change the content before and after publication; the controller never executes the worktree `.venv`.
- **Space:** before the first change the client checks free space on the target and spool file systems.
- The real Git directory and the rest of the worktree never leave the controller. `.git/info/exclude` is absent in the stand-in, so a repository that ignores `.venv` only there fails closed.
- **Exit status:** the command's status after a complete apply. Any runner failure: status `197` (`RUNNER_FAILED`) and one line `tld-verify-runner: <reason>` on stderr. `oom` adds the line `tld-verify-runner: memory limit reached`. `197` is reserved: a command that itself exits 197 is reported as `1` with the line `tld-verify-runner: command exit status 197 is reserved`, its changes are applied as usual, and its marker still says 197, so no `expect_exit` matches (`tld` allows 0 to 125). No other command status is changed. Every failure inside the client, an unexpected exception or a failed import included, ends with 197, never with Python's own 1. Only a client that cannot be executed at all (missing interpreter or file: 126 or 127) is outside this rule; with a seed that happens at `prepare-repo`, which already stops the run.
- **Signals:** on SIGTERM or SIGINT send `A`, shut down the sending side, set `signal.SIG_DFL` for that signal and raise it again, so the caller sees a signal and not an exit status (the baseline then records `unknown`). Cleanup is the launcher's job.

Rejected: status 125 for failures (it is a legal `expect_exit`).

### 3.6 Launcher (`launcher.py`)

`Launcher(config, engine, authenticate, listener)`; `serve_forever()` handles one connection at a time, so one verifier runs at a time and others wait in the listen queue. The guide requires `max_parallel: 1`, because waiting counts against the caller's time limit.

- **Start:** check the configuration, take an exclusive `flock` on `/run/tld-verify-launcher/lock` (`--runtime-dir` for tests; `--preflight` and `--reconcile` take the same lock and exit 1 when it is held), run `engine.preflight()` (exit 1 on any problem), then accept. The socket is file descriptor 3 (`LISTEN_FDS=1`) or `--socket PATH`. Never an abstract socket.
- **Reconcile before every job** and at start. When it fails, the launcher stays up, answers the request with `F cleanup unresolved` and starts nothing; the next request tries again. No new verification starts before the earlier unit is confirmed gone.
- **Authentication** (`authenticate(sock, config, engine, *, proc=Path("/proc"))` in `launcher.py`): `SO_PEERCRED` uid and gid equal the workload ids; `SO_PEERPIDFD` (option 77) gives a descriptor; the last component of `/proc/<pid>/cgroup` is exactly `docker-<cid>.scope` or `<cid>` under a `docker` parent, where `cid` is the one running container with the configured Compose project and service labels and `oneoff=False` (none or several is a refusal); the peer's whole cgroup v2 path also equals the path in `/proc/<pid of that container>/cgroup`, the pid being `State.Pid` from `docker inspect`, because a host user can create a scope with the same last name in a delegated subtree; both are read before the last check, and any difference refuses; the descriptor shows the process is still alive afterwards. Refusal closes the connection with `F`. The socket mount is the primary boundary; this check is the second one, because the worker shares the user id.
- **Deadlines:** 10 s to receive the header; after validation one deadline `limits.seconds + 10` s covers import, command and export. A request above `max.seconds` is refused, never shortened.
- **Caller loss:** one watcher thread watches the connection and the deadline. On end of stream, reset, `A` or the deadline it sets a cancel flag and calls `job.kill()`, again every 0.5 s until the job is closed. `start_job` checks the flag between its calls; no `start` is issued once the flag is set. At the deadline or a lost caller the watcher also calls `shutdown(SHUT_RDWR)` on the connection, so a peer that stops reading cannot keep the launcher blocked in a send.
- **Output:** the command's stdout and stderr are relayed; after `log_bytes + 1` bytes the command is killed, so the controller still sees its limit exceeded.
- **Result:** wait for the command, read the status (3.7), **remove the command container and confirm it**, then send `R`, then `G` to the holder and relay the export. A failed or timed-out removal never leads to `G`. Then remove the holder and the volume, confirm, send `C`. The launcher parses the holder's stream and never relays bytes raw: after `G` it accepts only `P`, `Q` or `N`, builds each frame itself, bounds the total by the caps of 3.4 and cuts an `N` reason to 200 printable bytes; any other type is a runner failure.
- **Logs:** one line per job with job id, shape, outcome and seconds. Never argv, environment, paths or output.

### 3.7 Docker (`engine.py`)

`Engine(config, run=subprocess.run, popen=subprocess.Popen)` builds argument lists only; no shell. `DOCKER_CONFIG` is an empty directory, so no proxy setting is injected.

```
class Engine:
    preflight() -> list[str]
    caller_container() -> str            # raises Refused
    reconcile() -> None                  # raises CleanupFailed
    check_unit(job) -> None              # raises EngineError unless the slice limits equal `unit`
    start_job(request, job_id, cancelled) -> Job   # job_id 12 hex; removes what it made before raising EngineError
class Job:
    holder: subprocess.Popen             # attached, binary stdin and stdout
    start_command() -> subprocess.Popen  # stdout and stderr pipes
    command_result() -> tuple[int, bool] # status, OOM killed; EngineError when the command did not run to its end
    remove_command() -> None
    kill_command() -> None
    kill() -> None                       # thread-safe: removes both containers by ID and ends the local docker processes
    close() -> None                      # removes containers and volume; raises CleanupFailed
```

Every object carries the labels `tld.verify-runner=1` and `tld.verify-runner.job=<id>`; `id` is `secrets.token_hex(6)`. The volume is `tvr-<id>`, the holder `tvr-<id>-hold`, the command `tvr-<id>-run`. Calls have a 30 s timeout except the attached `start -a`, which the job deadline bounds.

**The daemon does not cancel a submitted operation.** Verified here with a delaying proxy: a `docker create` whose CLI was killed still created the container and its named volume, after `rm -f` had already found nothing; a never-started container reports exit code 0; `start` by ID after removal fails. Therefore:

- Holder and command are both `create` followed by `start` with the ID `create` returned. Never `docker run`, never `--rm`, never a restart policy. A `create` whose outcome is unknown (timeout, killed CLI) ends the job; nothing is started. Only `start` executes code, so a late `create` is inert.
- A late `start` after a confirmed removal finds no container; the in-container `timeout` bounds anything that did start.
- `reconcile` selects by label **and** by the name pattern `tvr-[0-9a-f]{12}(-hold|-run)?` (a late `create` can re-create the volume without labels or size limit, empty), removes, lists again and fails unless the list is empty.
- `command_result()` returns a status only when `State.Status` is `exited`, `StartedAt` is not the zero time, `State.Error` is empty and no cancel, deadline or output flag is set. Anything else is a runner failure.

**Whole-unit limits.** The runner contract sets CPU, memory and process limits for the whole unit. Holder and command both run below one administrator-installed systemd slice (`--cgroup-parent <slice>`) with `MemoryMax=2G`, `MemorySwapMax=0`, `TasksMax=64`, `CPUQuota=100%`, so there is no extra allowance to approve. The tmpfs pages count in the slice, so scratch and memory share the 2 GiB and nothing is swapped. The holder's two tasks and its memory reduce what the command can use. After the holder starts and before the command starts, `check_unit` reads the slice's `memory.max`, `memory.swap.max`, `pids.max` and `cpu.max` and the holder's cgroup path; a difference refuses the job, because a missing slice unit would otherwise be created without limits. The Docker daemon, the shims and the launcher are host infrastructure outside the unit. **Not yet verified:** this needs cgroup v2 and the systemd driver, which the planning container lacks; p6b proves it in CI and ma2 on the host.

- **Volume:** `volume create --driver local --opt type=tmpfs --opt device=tmpfs --opt o=size=<scratch_bytes - 16 MiB>,nr_inodes=200000,mode=0700,uid=U,gid=G,nosuid,nodev`. The 16 MiB are the verifier's `/dev/shm`, so writable space adds up to `scratch_bytes`.
- **Holder:** `create -i`, then `start -a -i`, with `--cgroup-parent <slice> --oom-score-adj -500 --pull never --network none --cap-drop ALL --security-opt no-new-privileges --read-only --user U:G --pids-limit 64 --cpus 1 --memory <scratch_bytes + 256 MiB> --log-driver none --no-healthcheck`, the volume at `/stage`, `package_dir` read-only at `/opt/tvr`, and as entrypoint `timeout` with the arguments `-s KILL <seconds + 60> <python> -I -c 'import sys; sys.path.insert(0, "/opt/tvr"); from tld_verify_runner.holder import main; sys.exit(main())' <scratch_bytes>`.
- **Command:** `create` then `start -a` with `--cgroup-parent <slice> --pull never --init --user U:G --network none --cap-drop ALL --security-opt no-new-privileges --read-only --ipc private --cgroupns private --pids-limit <processes> --cpus <cpus> --memory <m> --memory-swap <m> --shm-size 16m --log-driver none --no-healthcheck --ulimit core=1 --ulimit msgqueue=0 --ulimit nofile=1024:1024`; volume mounts with `volume-subpath` and `volume-nocopy`: `tmp` at `/tmp`, `project` at the project path, `home` at the home path; each `ro_mounts` entry read-only; `-w <project>`; `--entrypoint /usr/bin/env <image> -i NAME=VALUE... timeout -s KILL <seconds + 30> argv...`. For each variable of the image's own environment, `-e NAME` with that name removed from the launcher's environment, so the image values do not reach the container.
- **Preflight:** Engine 26 or later; cgroup v2 with the systemd driver; the slice unit is loaded with the `unit` limits; `/proc/sys/kernel/core_pattern` does not start with `|` or `@` unless `accept_piped_core` is true (repository code can lower its own core limit and so reach a piped host handler despite `--ulimit core=1`); a `seccomp` security option whose profile is not `unconfined`; no user-namespace remapping; memory and swap limits supported; `SO_PEERPIDFD` available (Linux 6.5 or later); the image exists, declares no volume, and a probe container from it with every `ro_mounts` entry runs `/usr/bin/env`, `timeout` and `python` (so the daemon, not the launcher user, resolves the sources).

### 3.8 Deployment files

- `systemd/tld-verify-launcher.socket`: `ListenStream=/run/tld-verify/launcher.sock`, `SocketUser=root`, `SocketGroup=@CLIENT_GROUP@`, `SocketMode=0660`. `tmpfiles.conf`: `d /run/tld-verify 0750 root @CLIENT_GROUP@ -` and `d /run/tld-verify-launcher 0700 tld-verify tld-verify -`, so the directory exists before Docker mounts it.
- `systemd/@SLICE@`: the unit slice with the four limits of 3.7.
- `.service`: `User=tld-verify`, `SupplementaryGroups=docker`, `Restart=always`, `RestartSec=2`, `StartLimitIntervalSec=0` (in `[Unit]`), `ReadWritePaths=/run/tld-verify-launcher`, `ExecStopPost=… --reconcile`, `NoNewPrivileges=yes`, `ProtectSystem=strict`, `ProtectHome=yes`, `PrivateTmp=yes`, `PrivateDevices=yes`, `CapabilityBoundingSet=`, `RestrictAddressFamilies=AF_UNIX`, `ProtectKernelTunables=yes`, `ProtectControlGroups=yes`, `UMask=0077`. No `ProtectProc`: the peer's `/proc` entry must be readable.
- `compose.verify-runner.yml` adds two read-only volumes to the service `controller` only: `/run/tld-verify:/run/tld-verify` and `${VERIFY_RUNNER_CLIENT_DIR:-/usr/local/share/tld-verify-runner/client}:/opt/tld-verify-runner`. An existing deployment whose wrapper names its Compose files with `-f` does **not** load an override by itself: the wrapper needs one more `-f compose.verify-runner.yml`, made by hand with a backup, and ma1 checks the controller's mounts.
- `install.sh [--prefix-root DIR] [--client-python PATH] --client-gid N install|uninstall`: creates the system user `tld-verify`, copies the host files to `/usr/local/lib/tld-verify-runner` and `/etc/tld-verify-runner`, the units and tmpfiles entry, and the client (with `acceptance/accept.py`) to `/usr/local/share/tld-verify-runner/client` with its first line set to `#!<client-python> -I`; everything owned by root, not group- or world-writable. `@CLIENT_GROUP@` is the existing group with `--client-gid`, else a new group `tld-verify-client` with that id (systemd needs the group to exist). It never enables or starts a unit and never overwrites an existing JSON file. `uninstall` refuses while either unit is active, runs `--reconcile`, and removes everything but the user, the group and the JSON files. With `--prefix-root` it writes below `DIR` and creates no user.
- The native configuration then holds the settings of 3.3.

### 3.9 The scratch limit for this repository

Two test-only changes let this repository's suite pass in a verifier. `pyproject.toml` gains `tmp_path_retention_policy = "failed"` under `[tool.pytest.ini_options]`. The test `test_read_bytes_reads_at_most_limit_plus_one_when_the_file_grew` in `tests/core/test_sysml_files.py` patches `os.fstat` for its whole duration, which breaks the new cleanup at teardown; the patch moves into `with monkeypatch.context()`. `tests/core/test_verify_seed_tools.py` takes its interpreter from `shutil.which("python3")`; four of its tests fail where that interpreter has no PyYAML, so it uses `sys.executable`, the one running the tests (30 of 30 then pass on the stand-in). No assertion changes. The runner itself never raises a limit. The full suite must pass unsplit through the runner before the pull request is merged (a CI workflow of p6b) and again on the target (ma3), and any repository baseline that is evaluated through the runner must contain this change.

### 3.10 Spec and architecture changes

The spec change `openspec/changes/verify-runner/` adds the capability `verification-runner`. The architecture change `sysml/changes/verify-runner/`:

```
added part def Delivery::VerificationRunner
added dependency Delivery::dependency(VerificationRunner->Adapter::WorkerSandbox)
```

### 3.11 What a runner failure does to a run

`tld` cannot tell status 197 from a failing command. With a seed every check begins with `prepare-repo`, whose failure is `NeedsHuman` (`native.py:988`), and so is a worktree preparation: the run stops for a person. A runner failure during the command itself is recorded as a failed check: it can use one implementation attempt, including a worker turn, before the next check stops at preparation; a phase evaluation loses one of its two attempts; on the baseline run it is stored as a failing baseline; an `expect_exit` entry never matches it. A separate `tld` change will treat status 197 as `NeedsHuman` (decision O2, approved). It is required before the first live run, the first recorded baseline included; 3.5 keeps the status unambiguous. Until it is released the guide forbids live runs.

### 3.12 Measured and assumed

All figures come from a stand-in image on a cgroup v1 host with 4 CPUs: separate containers per step, a 496 MiB tmpfs, a 2 GiB memory limit and 64 processes, without the holder or the shared slice.

| Full suite, unsplit | Time | Memory peak | Scratch peak | Processes |
|---|---|---|---|---|
| 1 CPU, as `verify` runs it | 34 min | 454 MiB | 182 MiB | 15 |
| 2 CPUs | 34 min | 518 MiB | 182 MiB | 16 |
| 4 CPUs | 32 min | 452 MiB | 182 MiB | 16 |
| 1 CPU, 4 parallel workers | 37 min | 1045 MiB | 237 MiB | 37 |
| 2 CPUs, 2 parallel workers | 21 min | 736 MiB | 237 MiB | 26 |
| 4 CPUs, 4 parallel workers | 17 min | 1084 MiB | 237 MiB | 38 |

- **Measured:** the suite fits the scratch, memory and process limits. More CPUs alone, or parallel workers on one CPU, do not shorten it; both together halve it. The serial runs left only directories, files and symlinks in both trees: no hard link, special file or unusual mode.
- **Measured failures:** the serial runs each had 4, all the missing PyYAML of 3.9. The parallel runs also needed a fixed random seed (`tests/core/test_guard_mutations.py` draws test names at collection) and had 9 socket paths too long in `tests/adapters/opencode/test_quick.py`; on 1 CPU two timing tests failed as well. The parallel runs are a throughput probe, not a passing configuration.
- **Assumed, to be shown before a live run:** the figures hold on the target image and hardware (ma3); the memory peak with the holder's tmpfs charged to the same slice stays under 2 GiB, and the slice accounts as 3.7 says (p6b, ma2); the image's Python has what the tests need (ma3); `verify_seconds` 3600 leaves enough margin over 34 minutes (ma3). One seeded check holds the full suite twice (`verify.fast` and `verify.dod`), so at least 68 minutes on the stand-in.

## ADRs

None (this repository has no ADR directory).

## Manual steps

Rollout is manual and happens after the merge of the implementation phases; nothing is needed before implementation.

### Before implementation

None.

### After implementation

**ma1 — Install and preflight on the target host (about 45 minutes).**
1. Before any change, save `docker inspect` of the two existing containers and copies of the Compose file and wrapper. This work extends that deployment; it does not rebuild it.
2. Check out the feature branch and read https://github.com/tkcs-lab/tkcs-lab-devflow/blob/feature/verify-runner/docs/guides/verify-runner.md.
3. Run `sudo deploy/verify-runner/install.sh --client-gid <controller gid> --client-python <interpreter in the controller> install`.
4. Fill `/etc/tld-verify-runner/launcher.json` (the image ID from `docker image inspect <image> --format '{{.Id}}'`) and the client's `client.json`.
5. Record `cat /proc/sys/kernel/core_pattern`. When it starts with `|` or `@`, prepare a reversible correction for review (a `sysctl.d` file, the old value noted, and how to undo it; a crash-handler service can reset the value at boot, so cover that and check again after a reboot), and apply it only after it is approved. `accept_piped_core` stays `false`. Then run `sudo -u tld-verify -g docker /usr/local/lib/tld-verify-runner/bin/tld-verify-launcher --config /etc/tld-verify-runner/launcher.json --preflight`. It must print no problem.
6. Enable the socket, add the override to the wrapper, recreate only the controller and set the native settings of 3.3.
7. Compare `docker inspect` with step 1: the two new read-only mounts are the only difference.
Report: preflight output, the comparison, pass or fail.

**ma2 — Acceptance and adversarial checks (about 90 minutes).**
1. Run `acceptance/accept.py` inside the controller as the guide shows.
2. Work through the guide's adversarial procedure: connection attempts from the worker and the host, launcher restart during a run, the slice limits during a run, and a leftover check with `docker ps -a` and `docker volume ls`.
Report: one pass or fail line per item.

**ma3 — Real verification run (about 3 hours, mostly waiting).**
1. Build the seed and run `python -m tld.workers.verify_seed check` with the runner on a commit that holds the retention setting, with the pinned image.
2. Record the duration, memory peak and scratch peak of each command.
Report: the figures, and any command that did not pass. CI and prototype results do not replace this run.

**ma4 — Probe the client's plugin loading (about 30 minutes). Mandatory blocker.**
1. In a throwaway worktree add `.opencode/` with a plugin that writes a marker, run one client turn from the controller and look for the marker.
Report: loaded or not. The runner does not close this gap: until this probe is done and shows "not loaded", no live run starts.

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
| The host pipes core dumps to a handler | repository code could feed it input | preflight refuses; reviewed correction of the host setting in ma1 (O3) |
| The shared slice behaves differently than assumed | jobs refused, or the holder is killed for memory | p6b in CI, ma2 on the host; stop and re-plan |
| A test leaves an unsupported file in a passing run | status 0 becomes a runner failure | the reason names the type; fix the test or report |
| A runner failure looks like a failed check to `tld` | a wasted attempt or a wrong baseline (3.11) | stderr line; the `tld` follow-up of O2, before any live run |

A worker that finds the named code different from section 2 stops with `status=blocked`.

### Owner decisions

Taken on approval of this plan. The phases build the runner at the released contract's limits.

| | Decision |
|---|---|
| O1 | More verification CPUs and parallel tests are deferred until ma3 has measured the target host. The released resource contract is implemented unchanged. Should it be taken up: a `verify_cpus` setting in the native configuration, the slice quota to match, `pytest-xdist` in the seed, fixed test names and shorter socket paths |
| O2 | A separate `tld` change treats status 197 as "needs a person". Required before the first live run |
| O3 | `accept_piped_core` stays `false`. The host setting is inspected at deployment and, if needed, corrected by a reviewed and reversible change (ma1) |

Settled by the design: the holder and the command share one slice that enforces the unit's limits, so no overhead allowance is needed (3.7); only directories, files and symlinks travel (3.4).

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
    why: the contract limits must fit the real workload with the pinned image
  - id: ma4-plugin-probe
    title: Probe whether the OpenCode client loads plugins from its working directory
    why: the runner cannot confine the client
verify_after_merge:
  - .venv/bin/python -m pytest -q -k verify_runner
final_checks:
  - the CI job `verify-runner` is green on the pull request and reports no skipped test (it is the only evidence for isolation, limits and cleanup)
  - the workflow `verify-runner-suite` is green on the pull request, and its log holds the status, duration, memory peak and scratch peak of the unsplit suite at 512 MiB scratch
  - the security-reviewer reports of the final diff hold no open blocking finding on the transfer boundary or the container lifecycle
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
      3. request.py: Refused(Exception), Limits and Request frozen dataclasses, validate(data, config) with every rule of 3.3, including equality with `unit` and a test that log_bytes 16777216 is accepted by the example configuration. Reasons name the rule, never the value.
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
      1. tree.py: TreeError and exactly the signatures of 3.4; validate is pure and apply takes only its Plan.
      2. Every open below a root descriptor uses O_NOFOLLOW per component; no string path of a tree is ever joined and opened.
      3. holder.py: main() and serve(stage, stdin, stdout, caps) as 3.4 says; tests pass tmp_path as stage.
      4. Tests: round trip of files, all 0o777 modes, mtime_ns, empty dirs, symlinks and non-UTF-8 names. Refused: hard link (also one whose second name lies outside the roots), FIFO, socket, setuid, setgid, sticky, a directory without owner rwx. validate refuses, with nothing written: duplicate records including two spellings of the same bytes, duplicate JSON keys, a bool for an integer, an out-of-range mtime_ns, a missing parent, a child under a file or symlink, wrong sha256, short and trailing data, a data-false record that differs from the sent manifest, absolute, "..", "." and NUL paths, each cap. apply: a directory swapped for a symlink during the apply changes nothing outside the root; a directory replaced by a file and the reverse; an apply made to fail at each step leaves no exit-code, including an old one.
      5. One parametrized test does a full pack, holder and apply round trip, with one exact outcome per case. Export accepted and check_inputs raises: a deleted input, changed content, a same-size edit with mtime restored, a mode change, a symlink to identical bytes, a parent directory swapped for a symlink. Export refused with the type named and the tree byte-identical: a FIFO, a hard link sorting before and after the input. One unchanged run passes.
      6. Each race swap is triggered from a hook on the exact system call, and the test asserts that the hook fired. validate also refuses, with nothing written: an unknown type, a mode above 0o777, an unknown root, an extra or missing key, a negative size; scan refuses the same file types.
      Stop with status=blocked when check_inputs in repository.py reads anything a record does not carry.
    acceptance:
      - "Scenario `A changed input is visible` is a test: after apply, tld.workers.repository.check_inputs raises for changed content, a changed mode and a deletion"
      - "Scenario `An inconsistent result` is a test in tests/core/test_verify_runner_tree.py"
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
      1. engine.py: CleanupFailed, Engine, Job exactly as listed, with the flags of 3.7 verbatim. Engine takes run and popen callables so tests record argument lists. A test fails in turn volume create, holder create, holder start, command create and command start, and times each out: nothing is started after an unknown create, everything created is removed or CleanupFailed is raised. kill() ends the attached processes even when the daemon reports no such container. command_result raises for a container in state created, a start error, a dead or missing container and a set cancel, deadline or output flag. test_removal_is_confirmed_not_assumed: with a fake docker where rm exits 0 but the object stays listed, rm times out, or the listing fails, remove_command() raises and close() raises CleanupFailed; "No such container" with an empty listing succeeds. reconcile removes an unlabelled volume with a job name and fails when the list is not empty afterwards. check_unit refuses a missing slice, a differing value and a holder outside it. run and --rm never occur in any argv.
      2. Tests with a fake docker: the exact argv of volume, holder and command for a fixed request; image variables are passed as bare -e and removed from the child environment; no argument comes from the request except paths, argv, env and limits; close() removes all three and raises CleanupFailed when one fails; reconcile removes every labelled object; caller_container refuses none and two; one preflight problem per bullet of 3.7, `profile=unconfined` included.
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
      Read sections 3.2, 3.6 and 3.7.
      1. launcher.py: authenticate(sock, config, engine, *, proc=Path("/proc")), Launcher(config, engine, authenticate, listener) with serve_forever and serve_one, main(argv) with --config, --socket, --runtime-dir, --preflight, --reconcile. No configuration switch turns authentication off; tests inject a function.
      2. bin/tld-verify-launcher: `#!/usr/bin/python3 -I`, adds its parent's parent to sys.path, calls main; mode 0755.
      3. Tests with a fake engine whose Job uses real subprocesses (/bin/sh) over temporary pipes: the success sequence with R before G; the command container is removed before G; relay stops at log_bytes + 1; deadline; end of stream and A during import, run and export each call close(); a closed waiting connection creates nothing; CleanupFailed keeps the launcher up and refusing; authenticate refuses a wrong uid, a wrong cgroup, a substring of the container id, no container and two, and accepts both cgroup forms against a fake proc directory. It refuses a peer whose path is `/user.slice/user-1000.slice/user@1000.service/docker-<cid>.scope` while the container's process has another path, and any other difference between the two paths. It also refuses a wrong gid, a peer gone before the last pidfd check and a oneoff container. With two live clients close() of the first job comes before start_job of the second; a client that sends no header, or one byte at a time, and an import that stalls after K are dropped at an injected deadline and the next client is served. A fake Job whose first kill() does nothing: end of stream, A and the deadline before the holder is up, between create and start and just after start each reach close() quickly, start nothing further and serve the next client. While close() blocks the client gets Q but no C; on CleanupFailed it gets F instead of C. With the lock held by another process, --reconcile and --preflight exit 1 and make no Docker call. reconcile runs before every job; while it fails the caller gets F cleanup unresolved and no job starts, and the next request succeeds once it works. A holder that answers N gives R, N, cleanup, then C. A holder that sends R, C or an unknown type after G gives a runner failure and no such frame reaches the client. A client that stops reading during output and during export is dropped at the injected deadline, the job is closed and the next client is served. A failed command removal never sends G. C is sent only after confirmed removal.
      Stop with status=blocked when Engine or Job differ from section 3.7.
    acceptance:
      - "Scenarios `Another process connects`, `The caller disappears`, `The launcher restarts` and `Cleanup cannot be confirmed` are tests in tests/core/test_verify_runner_launcher.py"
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
      3. Tests with a fake launcher thread that runs holder.serve on a temporary stage and runs argv there with paths rewritten: each shape; exit status passthrough and 197 cases; expect-exit marker readable; worktree refusals (.venv exists, linked tests directory, a change outside .venv, a link leaving .venv, a link to `..`, a hard link) each leave the worktree unchanged; SIGTERM and SIGINT each send A and the client dies of that signal.
      4. The worktree test decodes the sent stream: the project paths are the two files and the stand-in Git entries, and canaries in a source file and in the real .git occur nowhere. Linked <run>, <label>, .gitignore and tests/requirements.txt are refused before any connection. Unchanged means a full snapshot (type, mode, bytes, link target), .git included. SIGKILL during a large .venv apply leaves no .venv. An existing .venv or .venv.partial-verify of any kind is refused and nothing outside changes; an empty .venv created just before publication survives and the run fails. A link chain that leaves .venv is refused. A refused export returns a non-zero command status unchanged and 197 for status 0, applying nothing in both. A preparation that writes in HOME leaves the caller's HOME unchanged.
      5. tests/core/test_verify_runner_calls.py (no Docker): record every call of a stub runner under the real NativeController.verify_commands with a seed, _prepare_worktree, finish.retire and finish.structural_checks; each passes the client's shape selection and request.validate (three seeded tree calls, one worktree, one retire tree, one final tree).
      6. A fake launcher sends F, closes after R before Q, closes after Q before C, sends a complete export then F, and sends a corrupt export: each gives exit 197, one reason line, no exit-code and unchanged trees; so does a missing socket.
      7. test_apply_failure_is_197: a valid export with status 0, then an injected ENOSPC on a middle file, on the marker and on a mode change: exit 197, one reason line, no exit-code. SIGTERM during a tree apply ends the client by that signal and leaves no exit-code. Too little free space on the target or on the spool file system gives 197 with trees unchanged. A retire or final tree that comes back with a symlink gives 197 and unchanged trees for status 0. A refused export with status 3 and an old exit-code holding 3 in HOME leaves no exit-code.
      8. test_publication_races, each swap triggered from a hook on the exact system call and asserted to have fired: .venv.partial-verify replaced by a symlink between mkdir and open leaves an outside canary tree unchanged and fails; renameat2 returning ENOSYS or EINVAL gives 197, no .venv and no other rename call. The SIGKILL test of item 4 first sees a file inside .venv.partial-verify.
      9. Reserved status, as 3.5 says: a command exiting 197 returns 1 with the reason line, its changes applied and its marker 197; a command exiting 197 whose export is refused also returns 1; 196 and 198 pass unchanged; an exception injected into packing, the connection and apply, and a failing import in bin/tld-verify-runner, each give 197.
      Stop with status=blocked when prepare-env writes outside .venv and HOME.
    acceptance:
      - "Scenarios `A command exits with its own status`, `A preparation writes elsewhere` and `An unsupported file` are tests in tests/core/test_verify_runner_client.py"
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
      1. Dockerfile: FROM python:3.13 with node copied from node:22-slim, both pinned by digest; it already has git. No apt step.
      2. Support module: tests are skipped unless VERIFY_RUNNER_IMAGE (not prefixed TLD_) is set; with VERIFY_RUNNER_REQUIRED=1 a missing image, Docker or cgroup v2 fails instead, and one test runs pytest in a subprocess to prove that. Before any job it installs a slice with the limits of the example configuration (sudo; skipped without it, and a failure under VERIFY_RUNNER_REQUIRED=1); accept_piped_core stays false everywhere: the CI workflow steps set `kernel.core_pattern=core` with sudo on their throwaway runner, the support module never changes a host, and the refusal is tested in p3. The launcher runs in a thread with an injected authenticator; workload ids are os.getuid/getgid. Build the image and run these tests locally when Docker is there and say in Deviations when it is not.
      3. Cases: the three call shapes; the real NativeController.verify_commands with a seed built by stubs as in test_verify_seed_tools; finish.retire with a stub package that moves a change directory; persistence across calls; python, git and node versions equal the image's; a prepared .venv runs in a second container at the same path.
      4. Seen from inside: CapEff, CapPrm and CapBnd are 0, NoNewPrivs 1, Seccomp 2, configured uid and gid, writes to /, /usr and each ro_mounts target fail, image ENV values are absent, /proc/net/dev lists only lo, 127.0.0.1 works.
      5. With positive controls: a canary the caller can read just before and after is unreadable inside; a listener on the bridge gateway is reached from a plain bridge container and not from the verifier.
      6. test.yml: new job verify-runner on ubuntu-latest, permissions contents read, actions pinned by the same commit SHAs as the job test, checkout with persist-credentials false; it builds the image, sets both variables, runs `python -m pytest tests -q -k verify_runner -rs` and fails when the output reports a skip.
      Stop with status=blocked when Docker rejects nested volume-subpath mounts.
    acceptance:
      - "Scenarios `Controller files stay out of reach`, `Loopback works` and `A prepared environment is used elsewhere` are tests in tests/core/test_verify_runner_docker.py"
      - "the job verify-runner exists in .github/workflows/test.yml, sets VERIFY_RUNNER_REQUIRED=1, and the pull request names that workflow under Security"
  - id: p6b-docker-limits
    title: Docker tests for limits, cleanup, authentication and the acceptance script
    depends_on: [p6-docker-tests, p7-deploy, p8-acceptance, p9-pytest-scratch]
    complexity: M
    touches: [tests/core/test_verify_runner_limits.py, tests/verify_runner_launcher_wrapper.py, .github/workflows/verify-runner-suite.yml, tests/fixtures/verify-runner/expected-skips.txt, deploy/verify-runner/tld_verify_runner/wire.py, deploy/verify-runner/tld_verify_runner/request.py, deploy/verify-runner/tld_verify_runner/config.py, deploy/verify-runner/tld_verify_runner/tree.py, deploy/verify-runner/tld_verify_runner/holder.py, deploy/verify-runner/tld_verify_runner/engine.py, deploy/verify-runner/tld_verify_runner/launcher.py, deploy/verify-runner/tld_verify_runner/client.py, deploy/verify-runner/bin/tld-verify-runner, deploy/verify-runner/bin/tld-verify-launcher]
    edit: [tests/core/test_verify_runner_limits.py, tests/verify_runner_launcher_wrapper.py, .github/workflows/verify-runner-suite.yml, tests/fixtures/verify-runner/expected-skips.txt, deploy/verify-runner/tld_verify_runner/wire.py, deploy/verify-runner/tld_verify_runner/request.py, deploy/verify-runner/tld_verify_runner/config.py, deploy/verify-runner/tld_verify_runner/tree.py, deploy/verify-runner/tld_verify_runner/holder.py, deploy/verify-runner/tld_verify_runner/engine.py, deploy/verify-runner/tld_verify_runner/launcher.py, deploy/verify-runner/tld_verify_runner/client.py, deploy/verify-runner/bin/tld-verify-runner, deploy/verify-runner/bin/tld-verify-launcher]
    read: [tools/verify-seed/build, tools/verify-seed/prepare-env, tools/verify-seed/prepare-repo, src/tld/workers/verify_seed.py, tests/verify_runner_docker_support.py, tests/core/test_verify_runner_docker.py, deploy/verify-runner/acceptance/accept.py]
    verify:
      - run: .venv/bin/python -m pytest -q -k verify_runner
    brief: |
      Read first: docs/plans/153/plan.md
      Read sections 3.6 and 3.7. Same skip rules as p6 (tests/verify_runner_docker_support.py). Fix only small defects (no interface change) and list each in Deviations; a larger one is status=blocked.
      1. Install the shipped deploy/verify-runner/systemd/tldverify.slice and assert that cpu.max, memory.max, memory.swap.max 0 and pids.max of the live slice equal the `unit` of the example configuration, that holder and command run below it, and that a removed or changed slice unit refuses the job. test_holder_memory_counts_in_the_unit: import about 400 MiB, so the pages are charged to the holder, then allocate about 1.8 GiB in the command, below its own limit: it is killed, the slice's memory.events records it and the holder still exports; the same allocation with an empty import succeeds. The command cannot reach 64 tasks, because the holder's count too. Writes split over home, project, /tmp and /dev/shm fail with ENOSPC at or below scratch_bytes and succeed just under it. After each exceeded limit the next call succeeds.
      2. A sleeping command and a fork loop are gone by the deadline. A setsid child that keeps rewriting a project and a home file cannot change the export.
      3. A Unix-socket proxy between the CLI and the daemon holds a request and releases it later, one case each: create released after the kill leaves a container that was never started; start released after confirmed removal is answered "not found"; start released after a launcher SIGKILL but before reconcile may run, and is gone before the next job starts; create released between reconcile and the next job is inert and gone at the following reconcile. Each case asserts that the proxy forwarded the request after the kill and records the daemon's answer; "never ran" is shown from `docker events` over the whole period, not by polling; leftovers are listed by the tvr- name as well as by label. Cancel and client kill: first poll until holder, command, volume and the child's marker exist, then kill, then all are gone within a bound.
      4. Runner failures (image removed after preflight, failing docker start) exit 197, never 125, with trees unchanged.
      5. Real launcher as a subprocess with the listener on fd 3 and LISTEN_FDS=1, started through a test-only wrapper in tests/ that injects the authenticator and loads the configuration with require_root=False (bin/tld-verify-launcher has no option for either, and a test asserts that): SIGKILL it mid-job, restart, the labelled objects are gone before the next request and an unlabelled container and volume survive; the waiting client exits 197 with its trees unchanged.
      6. The client in a container with Compose labels passes the real authenticate; an unlabelled container and a host process with the workload uid are refused, the latter also from a scope named like the container's where a user manager is available; the test passes either way and logs whether the scope case ran, never a skip.
      7. accept.py through the real runner exits 0 with PASS for every named check.
      8. .github/workflows/verify-runner-suite.yml: on pull_request with paths deploy/verify-runner/** and the workflow itself, plus workflow_dispatch; runs-on ubuntu-latest, never a self-hosted runner, permissions contents read, actions pinned by the SHAs of test.yml, checkout with persist-credentials false, timeout-minutes 120, because the seeded check runs the full suite twice; it sets `kernel.core_pattern=core` as the job of p6 does. It builds the seed with tools/verify-seed while the network is there, then runs the whole suite unsplit with `python -m tld.workers.verify_seed check` through client and launcher with the example limits (verify_seconds 7200), as ma3 does. It logs status, duration, memory peak, scratch peak and the passed, skipped and failed counts. It fails on a failing suite, on a set of skipped tests that differs from the list in the workflow's support file, and on fewer than 9900 passed in either of the two suite runs; no limit or assertion is changed to make it pass.
      Stop with status=blocked when a limit cannot be observed inside the container.
    acceptance:
      - "Scenarios `A limit is exceeded`, `The caller disappears` and `Another process connects` each have a real-Docker test in tests/core/test_verify_runner_limits.py"
      - ".github/workflows/verify-runner-suite.yml exists, pins its actions by SHA and runs the unsplit suite"
  - id: p7-deploy
    title: systemd units, Compose override, configuration examples and installer
    depends_on: [p4-launcher, p5-client]
    complexity: M
    touches: [deploy/verify-runner/systemd/*, deploy/verify-runner/compose.verify-runner.yml, deploy/verify-runner/config/*, deploy/verify-runner/install.sh, tests/core/test_verify_runner_deploy.py]
    edit: [deploy/verify-runner/systemd/tldverify.slice, deploy/verify-runner/systemd/tld-verify-launcher.socket, deploy/verify-runner/systemd/tld-verify-launcher.service, deploy/verify-runner/systemd/tmpfiles.conf, deploy/verify-runner/compose.verify-runner.yml, deploy/verify-runner/config/launcher.example.json, deploy/verify-runner/config/client.example.json, deploy/verify-runner/install.sh, tests/core/test_verify_runner_deploy.py]
    read: [deploy/install.sh, tests/core/test_board_deploy.py, deploy/verify-runner/tld_verify_runner/config.py]
    verify:
      - run: .venv/bin/python -m pytest -q -k verify_runner_deploy
    brief: |
      Read first: docs/plans/153/plan.md
      Read sections 3.7 and 3.8.
      1. Write the unit files, tmpfiles.conf, the override and install.sh (POSIX sh, set -eu) exactly as 3.8 says; the examples hold placeholders and the defaults of 3.3.
      2. Tests: parse units and override and assert every directive of 3.8; the override names only the service controller and no docker socket appears anywhere; the examples load with config.load after filling placeholders; install.sh --prefix-root twice then uninstall leaves only the two JSON files (stub PATH); the slice unit holds the four limits; installed modes are not group- or world-writable; uninstall with an active unit (stub systemctl) fails and removes nothing, and with inactive units runs --reconcile before removing; accept.py is in the installed client directory when the source exists; a logging systemctl stub sees no enable or start. StartLimitIntervalSec is in [Unit].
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
      1. accept.py --runner PATH [--canary FILE]...: for each check it makes a tld-verify-<random>/project and runtime under /tmp, calls the runner as the controller does and prints `PASS name` or `FAIL name`; exit 1 on any FAIL. Checks: status, home write and read back, persistence, expect marker, `Seccomp: 2`, `NoNewPrivs: 1` and an empty `CapEff` in `/proc/self/status`, canaries and the seed source unreadable, no caller process visible (no /proc/*/cmdline holds the random argument of a process it starts), outbound connect refused, loopback, read-only root, scratch limit, memory limit, process limit, detached child, timeout, cancel.
      2. Canaries are files it creates with random content, plus the ones given; it prints no file content. Each resource probe asks for just over its limit and ends by itself; --skip limits leaves the scratch, memory and process checks out.
      3. Tests: run it with --skip limits against a pass-through stand-in and assert the exact PASS and FAIL set by name.
      Stop with status=blocked when a check needs a tool outside python3 and sh.
    acceptance:
      - "against the pass-through runner tests/fixtures/opencode-native/runner the script exits 1 and reports the canary check as FAIL"
  - id: p9-pytest-scratch
    title: Let the test suite pass in a verifier
    depends_on: []
    complexity: S
    touches: [pyproject.toml, tests/core/test_sysml_files.py, tests/core/test_verify_seed_tools.py]
    edit: [pyproject.toml, tests/core/test_sysml_files.py, tests/core/test_verify_seed_tools.py]
    read: []
    verify:
      - run: .venv/bin/python -m pytest -q -k sysml_files
      - run: .venv/bin/python -m pytest -q -k verify_seed_tools
    brief: |
      Read first: docs/plans/153/plan.md
      Read section 3.9.
      1. Add tmp_path_retention_policy = "failed" under [tool.pytest.ini_options].
      2. In test_read_bytes_reads_at_most_limit_plus_one_when_the_file_grew patch files.os.fstat inside `with monkeypatch.context() as patched:` around the pytest.raises; keep the assertion.
      3. In tests/core/test_verify_seed_tools.py set PYTHON3 = sys.executable (import sys, drop nothing else that is still used); change no assertion.
      4. Run the whole suite; any other test that now errors at teardown is fixed the same way without touching its assertions.
      Stop with status=blocked when a fix would change what a test asserts.
    acceptance:
      - "`grep -n 'tmp_path_retention_policy = \"failed\"' pyproject.toml` matches"
      - "the whole suite passes"
      - "`grep -n '^PYTHON3 = sys.executable' tests/core/test_verify_seed_tools.py` matches"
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
      1. docs/guides/verify-runner.md (under 400 lines): what it is; install; the two configuration files; native configuration (runner, max_parallel 1, verify_seconds 3600, output_bytes); acceptance script; adversarial procedure (connect from the worker and from the host, restart the launcher mid-run, kill the client, leftover check, core dump check, and a connection from a user scope named like the controller's); rollback (stop and disable the socket, remove the override, recreate only the controller, install.sh uninstall, restore the previous native configuration); what a runner failure does to a run (3.11); the controller needs free disk of about three times scratch_bytes; limitations and deployment blockers (every risk that stays, the docker group, piped core handlers, the plugin-loading probe ma4 as a mandatory open blocker, and no live run before `tld` treats runner status 197 as needing a person); which results come from CI and which only the target can give.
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
