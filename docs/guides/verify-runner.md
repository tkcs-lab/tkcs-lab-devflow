# The verify runner

A deployable [`worker-verify` runner](opencode-workers.md#administrator-provisioned-runner) for [native runs](opencode-native-run.md): the controller container has no container privileges, so it hands every command that runs repository content to a small host service, which runs it in a throwaway Docker container and returns the changed files. It lives in `deploy/verify-runner/` (standard-library Python 3.11 or later, no `tld` import). Nothing in this repository installs, enables or starts it; an administrator does, and the checks below say whether it may be used. Read it with the plan record `docs/plans/153/plan.md` only to learn why a part is the way it is.

Read the whole guide, the [limitations](#limitations-and-deployment-blockers) first, before the first install.

## What it is

Three parts:

- **Client** (`bin/tld-verify-runner`), the program named by `runner`. It runs in the controller container, packs the project and home trees (only directories, regular files with one link, and symbolic links; anything else is refused), sends them over a Unix socket and applies the returned changes after checking the whole result. For a worktree preparation it sends only `.gitignore`, `tests/requirements.txt`, a stand-in Git directory and the home, and takes back only the new `.venv`.
- **Launcher** (`bin/tld-verify-launcher`), a systemd service on the host, socket-activated, one job at a time. It accepts only the configured controller container, validates the request, drives the Docker CLI and removes everything it made.
- **Verifier**, per job two containers and one size-limited tmpfs volume under one systemd slice (CPU, memory and processes, shared by the two containers; the scratch limit is the size of the tmpfs volume, `scratch_bytes` minus 16 MiB, at most 200000 inodes): a holder (never runs repository code; it unpacks and exports the trees) and the command container (read-only root, no network, no capability, `no-new-privileges`, the configured unprivileged user, the limits of the slice and the scratch volume).

The container image is chosen by the administrator in the launcher configuration; the caller chooses no image, mount, option or host path. The image must hold `/usr/bin/env`, a `timeout` that accepts `-s KILL` (GNU coreutils), the interpreter named by `python`, and `git` and `node`, both on the `verify_path` of the native configuration (and `npm` when a check runs `tld ops spec`, which requires it even with a seeded cache); it must declare no `VOLUME` (preflight refuses it); every interpreter that a worktree's virtual environment may link to must exist in it and be listed in `client.json`. [`tests/fixtures/verify-runner/Dockerfile`](../../tests/fixtures/verify-runner/Dockerfile) is a working example. Requirements: Linux 6.5 or later (`SO_PEERPIDFD`), Docker Engine 26 or later with cgroup v2 and the systemd cgroup driver, a seccomp profile that is not `unconfined`, no user-namespace remapping. `--preflight` checks them.

The limits are the released contract's: 1 CPU, 2 GiB memory and no swap, 64 processes, 512 MiB of scratch requested. The slice's memory, process and CPU limits are shared by the holder and the command container, so the command gets what the holder leaves. The scratch volume is `scratch_bytes` minus 16 MiB (496 MiB at 512 MiB) with at most 200000 inodes, and its tmpfs pages count against the 2 GiB, so scratch and memory share them. A request is refused when its memory, processes or CPUs differ from the configured `unit`, when its seconds, log bytes or scratch bytes exceed the configured `max`, or when its scratch bytes are below 64 MiB; lower values of seconds, log bytes and scratch bytes are accepted. A limit is never raised.

## Install

On the host, as root, from a fresh checkout of the release tag that is owned by root or the administrator, outside the worktree root and not writable by the workload (the script and every file it installs as root come from it; use the same for `uninstall`):

```sh
sudo deploy/verify-runner/install.sh --client-gid <controller group id> \
    --client-python <interpreter inside the controller> install
```

`--client-gid` is the group id of the controller's workload; the socket belongs to that group (an existing group with the id, else a new group `tld-verify-client`). `--client-python` is written into the first line of the client as `#!<path> -I`.

The installer creates the system user `tld-verify` and copies, all owned by root and not group- or world-writable:

| Where | What |
|---|---|
| `/usr/local/lib/tld-verify-runner` | the launcher and its package `tld_verify_runner` (host side) |
| `/etc/tld-verify-runner/launcher.json` | launcher configuration (example values, never overwritten) |
| `/etc/systemd/system/` | `tld-verify-launcher.socket`, `.service` and `tldverify.slice` |
| `/etc/tmpfiles.d/tld-verify-runner.conf` | the two runtime directories |
| `/usr/local/share/tld-verify-runner/client` | the client, `client.json` (never overwritten), `acceptance/accept.py` |

It never enables or starts a unit. `--prefix-root DIR` writes below `DIR` and creates no user or group, for staging.

Every check comes before the first change; a refusal ends with `nothing was changed` and leaves the host as it was. The installer refuses:

- a destination or any directory above it that is a symbolic link, not a directory, not owned by root, or writable by group or others (with `--prefix-root` run by an unprivileged user, also that user may own them, and only directories above `DIR`, such as `/tmp`, may be sticky and world-writable);
- a destination file that is a link or not a regular file, or that another user owns or group or others can write, including an existing `launcher.json` or `client.json` (uninstall applies the same rule before it runs the installed launcher for `--reconcile`);
- any item beside the package that it does not install: in `/usr/local/lib/tld-verify-runner` only `bin/` (only `tld-verify-launcher`) and `tld_verify_runner/`, in the client directory only `bin/`, `tld_verify_runner/`, `acceptance/` and `client.json`, hidden names included. Both directories are first on the Python path of their programs, so a stray module there could shadow another one; check and remove such an item by hand;
- a source package (`tld_verify_runner/` of the checkout) that holds anything but regular `.py` files with module names: a subdirectory, bytecode, an extension module or a link. Python's own `__pycache__` there is never copied;
- an existing account `tld-verify` with user id 0, a primary group other than its own group `tld-verify` (group 0 included), a login shell, or membership of any other group (the unit adds `docker` itself), and an existing group `tld-verify` with id 0 when the account is still to be created. Without `getent` it checks no account, so it refuses to install outside `--prefix-root`.

Each package directory is written as a new directory beside the old one and renamed into place; the old one, with whatever it held (a module that no longer exists, a bytecode cache, a directory named like a module), is removed. Files are written to names that `mktemp` makes in their own directory and renamed over the old file.

Then, by hand:

1. Fill the two files (next section). Take the image ID from `docker image inspect <image> --format '{{.Id}}'`.
2. Look at `cat /proc/sys/kernel/core_pattern`. When it starts with `|` or `@`, preflight refuses, because repository code can lower its own core limit and reach a piped host handler despite `--ulimit core=1`. The launcher reads the setting again before every job and refuses the job by the same rule (honouring `accept_piped_core`): the client gets status 197 with `tld-verify-runner: runner: the core dump setting is not acceptable`, the journal a line `launcher: core dump check refused: ...`, and nothing starts. Do not set `accept_piped_core` to `true`; prepare a reversible correction (a `sysctl.d` file, the old value noted, how to undo it) for review, apply it only once approved, and check again after a reboot, because a crash-handler service can set the value back.
3. `sudo systemctl daemon-reload && sudo systemd-tmpfiles --create`, then run the preflight as the service user; it must print exactly `preflight: ok` and exit 0 (a problem is a `problem: ...` line and exit 1):
   ```sh
   sudo -u tld-verify -g docker /usr/local/lib/tld-verify-runner/bin/tld-verify-launcher \
       --config /etc/tld-verify-runner/launcher.json --preflight
   ```
4. `sudo systemctl enable --now tld-verify-launcher.socket`.
5. Add `deploy/verify-runner/compose.verify-runner.yml` to the controller's Compose files. A wrapper that names its files with `-f` does not load an override by itself: add one `-f compose.verify-runner.yml` by hand, after saving the old wrapper and `docker inspect` of both containers. The Compose file takes the host path of the client directory from `VERIFY_RUNNER_CLIENT_DIR` (default `/usr/local/share/tld-verify-runner/client`); set it in the environment of the Compose command when the client was installed elsewhere. Recreate only the controller, then compare `docker inspect`: the two new read-only mounts (`/run/tld-verify` and the client directory at `/opt/tld-verify-runner`) must be the only difference.
6. Set the native configuration (below).

## The two configuration files

**`/etc/tld-verify-runner/launcher.json`** (host; the launcher refuses a file that is not owned by root or is group- or world-writable). Exactly these keys:

| Key | Meaning |
|---|---|
| `image` | `sha256:<64 hex>` image ID of the verifier image |
| `workload_uid`, `workload_gid` | user and group the controller's workload runs as; also the verifier's user |
| `compose_project`, `compose_service` | labels of the one container allowed to connect (service `controller`) |
| `worktree_root`, `scratch_root` | the controller's worktree root and temporary directory, as the controller sees them |
| `slice` | `<name>.slice`, no dash in the name; the installed `tldverify.slice` |
| `unit` | `memory_bytes`, `processes`, `cpus`: must equal the slice (2 GiB, 64, 1) |
| `max` | `seconds`, `log_bytes`, `scratch_bytes`: upper bounds a request may ask for |
| `accept_piped_core` | keep `false` |
| `ro_mounts` | list of `{"source","target"}` host paths mounted read-only into the command. Repository code can read everything in a source: it must hold no secret, private state or socket (a Docker socket would be host root), be root-owned and not writable by the workload; keep the list empty when not needed, and replace the example's `/opt/tools` entry |
| `python` | interpreter inside the image; `docker`: path of the Docker CLI |
| `package_dir` | the host directory that holds `tld_verify_runner` |

`package_dir` must be `/usr/local/lib/tld-verify-runner`, where the installer puts the package; the shipped `launcher.example.json` uses that value. An existing `launcher.json` is kept on upgrade, so a host installed from an earlier example must correct `package_dir` there by hand. Preflight refuses a `package_dir` that is missing or a symlink, and one whose parents, `bin/`, `tld_verify_runner/` or files are not plain items owned by root and not writable by group or others (a sticky parent such as `/tmp` is accepted). It also refuses any item the installer does not put there: `package_dir` may hold only `bin/` (with only `tld-verify-launcher`) and `tld_verify_runner/`, and `tld_verify_runner/` only regular `.py` files, so a subdirectory, a `__pycache__`, bytecode, an extension module or a module directly in `package_dir` (first on the holder's Python path) is a `problem:` line. The launcher writes no bytecode, not even when root runs it, so normal use keeps the directory clean. The probe container comes last and runs only when every other check passed: it imports `tld_verify_runner.holder` from `package_dir` below the slice, with the unit's memory (no swap), processes and CPUs, no log, no health check, private IPC and cgroup namespaces, `core=1` and `nofile=1024` limits, and its output discarded.

The launcher applies the same rule to the directories above `launcher.json`: each must be a directory (not a link) owned by root that group and others cannot write, unless it is sticky; the file itself must be a regular file owned by root and not writable by group or others.

**`client.json`** (next to `bin/` in the client directory; the controller sees it at `/opt/tld-verify-runner/client.json`): `socket` (`/run/tld-verify/launcher.sock`), `worktree_root` and `scratch_root` (the same values as in the launcher), `interpreters` (absolute paths a virtual-environment link may point to).

## Native configuration

```json
{
  "runner": "/opt/tld-verify-runner/bin/tld-verify-runner",
  "max_parallel": 1,
  "verify_seconds": 3600,
  "output_bytes": 16777216
}
```

These are the keys to change; the other keys of the native configuration stay as they are.

- `max_parallel` must be 1: the launcher serves one job at a time, and time spent waiting counts against the caller's limit.
- `verify_seconds` 3600 is a limit per command (it may not exceed the launcher's `max.seconds`, 7200 in the example, or the request is refused). One seeded check holds this repository's fast tier (`verify.fast`) and its full suite (`verify.dod`); on one CPU a prototype took about 7 and 16 minutes. Raise it, and `max.seconds` with it, if the target host is slower.
- `output_bytes` may not exceed the launcher's `max.log_bytes` (64 MiB in the example); the default of 16 MiB fits.

The runner and every parent directory must be owned by root and not writable by group or world; the client directory is mounted read-only into the controller.

## Acceptance script

Inside the controller, as the controller user:

```sh
/opt/tld-verify-runner/acceptance/accept.py --runner /opt/tld-verify-runner/bin/tld-verify-runner \
    --canary <a file in the controller's private state>
```

It builds a fresh `tld-verify-<random>/project` and `runtime` under `/tmp` for each check, calls the runner as the controller does and prints `PASS name` or `FAIL name`; it exits 1 on any FAIL and prints no file content. Checks: exit status, home write and read-back, persistence between calls, the exit marker, `Seccomp: 2`, `NoNewPrivs: 1`, an empty `CapEff`, canaries and the seed source unreadable, no caller process visible, outbound connection refused, loopback working, read-only root, scratch, memory and process limits, a detached child, timeout and cancel. `--canary` is repeatable and each file must be readable by the caller. `--skip limits` leaves out the three limit probes, which also do not run when the isolation checks failed.

The script cannot see verifier processes from inside the controller (the leftover checks look at the caller's own `/proc`), so it is not a leftover test: the Docker container and volume listing of the next section stays required. A pass of the script is necessary and not sufficient.

## Adversarial procedure

Record one pass or fail line per item, with the output. Each step is a check that something is refused or cleaned up.

To start a job by hand (steps 4, 5, 7 and 8), inside the controller as the controller user, with `scratch_root` `/tmp` and the example limits; the acceptance script makes the same call. Replace the command after `--`, and remove `$d` afterwards:

```sh
d=$(mktemp -d /tmp/tld-verify-XXXXXXXX) && mkdir "$d/project" "$d/runtime"
HOME="$d/runtime" PATH=/usr/bin:/bin \
TLD_WORKER_LIMITS='{"seconds":600,"log_bytes":1048576,"memory_bytes":2147483648,"scratch_bytes":536870912,"processes":64,"cpus":1}' \
  /opt/tld-verify-runner/bin/tld-verify-runner worker-verify "$d/project" "$d/runtime" - - -- /bin/sh -c 'sleep 300'
```


1. **Connection from the worker.** From the OpenCode server's container (same user id as the controller, no socket mount): the socket path does not exist. Where a path to it can be made (for example a debug mount), a connection is refused by the peer check and the launcher starts no container.
2. **Connection from the host.** As root and as an unprivileged user, connect to `/run/tld-verify/launcher.sock` and read the reply; the peer check comes before the header, so send none: `python3 -c "import socket; s = socket.socket(socket.AF_UNIX); s.connect('/run/tld-verify/launcher.sock'); print(s.recv(300))"`. A user outside the socket's group cannot open it. A process that can open it but is not in the controller container gets one `F` frame (the byte `F`, four length bytes, the reason; root: `peer: wrong user or group`) and nothing starts (`docker ps -a` shows no new `tvr-` container).
3. **A user scope named like the controller's.** As a host user with the workload uid and gid, in the socket's group, start a transient scope named `docker-<controller container id>.scope` (for example with `systemd-run --user --scope --unit`) and run the command of step 2 from inside it. The launcher compares the whole cgroup path with the controller's, not just the last component, and must refuse. Record the reason in the `F` frame and, from the same process that connects, `/proc/self/cgroup`. The step passes only when the last component of that path is exactly `docker-<full id>.scope` with the full id of the running controller (from `docker inspect`), its whole path differs from the controller's, and the reason is `peer: not in the controller container`. The reason alone does not tell the name check from the whole-path check, and `peer: wrong user or group` means the scope never reached either.
4. **Restart the launcher mid-run.** Start a long verification, then `sudo systemctl restart tld-verify-launcher.service`. The client ends with status 197 and a reason line. Before it accepts work again the launcher removes what the job left.
5. **Kill the client.** Start a command with a detached child, then `kill -KILL` the client. Within seconds the launcher removes both containers and the volume.
6. **Leftover check.** After each of the steps above, and after the acceptance script: `docker ps -a --filter label=tld.verify-runner=1`, `docker ps -a --filter name=tvr-` and `docker volume ls --filter name=tvr-` must list nothing, and `systemctl status tldverify.slice` must show no tasks.
7. **Core dump check.** Re-read `core_pattern` (no `|` or `@`). Run a command that crashes with SIGSEGV and look in the host's core directory and handler log: no dump of the verifier appears.
8. **Slice limits during a run.** While a job runs, read the slice's `memory.max`, `memory.swap.max`, `pids.max` and `cpu.max` from `/sys/fs/cgroup/tldverify.slice/`: 2147483648, 0, 64 and `100000 100000`.
9. **Replacement.** As the controller user, try to write to the runner and every parent directory: refused.

## Troubleshooting

- **Where the launcher logs.** `journalctl -u tld-verify-launcher.service` (the socket unit's activation is in `journalctl -u tld-verify-launcher.socket`). Per job one line `launcher: job=<id> shape=<tree|worktree> outcome=<outcome> seconds=<n>`, and lines such as `launcher: unit check refused: ...` or `launcher: cleanup at start unresolved; ...`. No path, argument or output of a request is logged.
- **A preflight problem stops the service after five starts.** When a problem is found at start, the service prints each `problem: ...` line to the journal and exits with 1; systemd starts it again after 2 seconds (`Restart=always`, `RestartSec=2`), at most 5 times within 120 seconds (`StartLimitBurst=5`, `StartLimitIntervalSec=120`). Then the service is `failed` with the result `start-limit-hit`, and the socket unit fails with it and stops listening. Until then a client that connects waits without a reason; afterwards it fails at once with status 197 and `tld-verify-runner: cannot reach the launcher (ECONNREFUSED)` (`ENOENT` when the socket file is gone). To recover: run the preflight by hand (install step 3) and fix the first problem, then `sudo systemctl reset-failed tld-verify-launcher.service tld-verify-launcher.socket` and `sudo systemctl start tld-verify-launcher.socket`; `systemctl status tld-verify-launcher.service` shows whether the limit was hit. A Docker daemon that is unreachable for more than about ten seconds (a restart or upgrade of Docker, or a slow boot) also makes five starts fail and needs the same recovery once Docker is back.
- **`runner: the core dump setting is not acceptable`.** `core_pattern` was changed after the preflight (often by a crash-handler service); see install step 2. The launcher stays up and accepts the next job once the setting is corrected.
- **`worktree: .venv.partial-verify exists already`.** A client left it after a failed publication of a virtual environment that it could not remove (or that it did not verify as its own); remove the directory from the worktree by hand.
- **`.venv.partial-verify is not the directory this run created`, `was replaced`, or `the published .venv is not the directory this run wrote`.** Something else in the worktree changed the directory while the client prepared it; the client leaves the other directory alone. Find out what did before you remove it.

## Upgrade

1. `sudo systemctl stop tld-verify-launcher.socket tld-verify-launcher.service` (the stop of the service runs `--reconcile`).
2. From a fresh checkout of the new release tag, kept as for the install, run the same `install.sh ... install` command. It replaces the program files and the units, replaces each package directory as a whole (so a module that no longer exists, a bytecode cache or any other leftover in it is gone) and keeps both JSON files. It runs every check of the install first and changes nothing when one fails (`nothing was changed`), for example when an older install left an item beside the package that it does not recognise.
3. Compare the two kept JSON files with the new `config/launcher.example.json` and `config/client.example.json`; the launcher refuses a file with unknown or missing keys, so add new keys by hand.
4. `sudo systemctl daemon-reload && sudo systemd-tmpfiles --create`.
5. Run the preflight as in install step 3; it must print `preflight: ok`.
6. `sudo systemctl start tld-verify-launcher.socket`.
7. When the client directory or `compose.verify-runner.yml` changed, recreate only the controller and compare `docker inspect` as in install step 5.
8. Run the acceptance script and the leftover check again.

## Rollback

1. `sudo systemctl disable --now tld-verify-launcher.socket tld-verify-launcher.service` (the service's stop runs `--reconcile`).
2. Remove `-f compose.verify-runner.yml` from the wrapper and restore the saved copy; recreate only the controller. Confirm with `docker inspect` that its mounts equal the saved ones.
3. `sudo deploy/verify-runner/install.sh --client-gid <id> uninstall`. It refuses while a unit is active, runs `--reconcile` and removes everything but the user `tld-verify`, the group and the two JSON files.
4. Restore the previous native configuration (`runner`, `verify_seconds`, `max_parallel`, `output_bytes`). A native run without a usable runner is refused, so do this before the next run.

## What a runner failure does to a run

Every failure inside the client ends with status 197 and one line `tld-verify-runner: <reason>` on stderr. `tld` takes it, a client that is killed by a signal or cannot be executed, and a call that does not return within `verify_seconds` for no result of the command: the run stops for a person, no retry starts, no baseline or check result is stored, and the ledger records it as an infrastructure failure (`runner` or `timeout`). When it ended an attempt, that attempt and `tld ops native-report` show it too, never as a failed attempt. The stop shows the reason line, except after a worktree preparation. Repair the runner, then start again with a new approval: such a run is not resumed.

Read the reason line before you start again. 197 also covers a result the client refused (`export refused: ...`, for example a hard link made by the checked work). When the export is refused after a command that exited non-zero, the client instead prints the reason, applies nothing and returns the command's own status, so that stays a failed check. A client whose interpreter is missing gives 127 and still looks like a failed command, so run `verify_seed check` after every deployment. A command that itself exits with 197 is reported as 1 with the reason `command exit status 197 is reserved`.

A cancel or timeout returns to the controller before cleanup ends; the launcher starts no next job until the earlier one is confirmed gone, and answers `cleanup unresolved` when it cannot confirm, which stops the run the same way.

## Disk

The client spools the export under `scratch_root`, and the trees exist twice while a result is checked. Keep free disk in the controller of about three times `scratch_bytes` (1.5 GiB at the default); the client refuses a job when the file systems of the target or the spool lack room.

## Limitations and deployment blockers

These stay open. None is fixed by acceptance; each needs the owner's or the administrator's decision. The labels are those of the plan record `docs/plans/153/plan.md`: **ma4** is a mandatory acceptance blocker (the plugin-loading probe below) and **O3** is an owner decision (the piped core handler).

- A live run needs a `tld` release that contains the infrastructure stop, the first one after 2.4.0.
- **Mandatory blocker ma4 (plugin loading).** The `opencode run` and `session export` clients run in the controller, outside the runner, with a worktree as their directory. Probe whether OpenCode loads project plugins from `.opencode/` there (a throwaway worktree with a plugin that writes a marker, one client turn, look for the marker). The runner does not close this gap. No live run starts before the probe is done and shows "not loaded".
- **The `docker` group.** The launcher user is in the group `docker`, so taking over the launcher is root on the host. The code is small and its input validated; the risk is accepted by the owner.
- **Cancel and timeout return before cleanup ends.** The [runner contract](opencode-workers.md#administrator-provisioned-runner) says to return only after cleanup; this runner returns to the controller on cancel or timeout while the launcher is still removing the containers and the volume. The launcher starts no next job until the earlier one is confirmed gone and answers `cleanup unresolved` when it cannot confirm; the plan record's risks list this exception.
- **Docker output reaches the controller.** The output frames carry the Docker CLI's own error output together with the container's stderr, so daemon messages can reach the authenticated controller. Accepted limit.
- **Piped core handlers.** A host that pipes core dumps to a handler is refused by preflight; the correction of the host setting is a reviewed, reversible change (decision O3).
- **Controller processes may submit jobs.** Any process in the controller container gets a sandbox run, nothing more. The worker and controller share the workspace and Git metadata; the runner protects neither from the server's tools.
- **The published `.venv` is not protected from the worker.** The client creates `.venv.partial-verify` with an exclusive `mkdir`, checks that the directory it opened is that one (a directory of the client's user, no permission beyond the owner's, empty, and the one the name leads to), checks again that the name still leads to it right before `renameat2(RENAME_NOREPLACE)`, and that the published `.venv` is it afterwards; a failed publication empties only the directory it verified, by descriptor, and removes the name only while it leads there. The worktree is shared with a worker of the same user id, so this narrows what a swap can do but does not prevent it: a swap in the moment between `mkdir` and `open` with an equal empty directory, or between the last check and the rename, cannot be told apart, and the worker can change the content of `.venv` before and after publication. The controller never executes the worktree `.venv`.
- **Unit limits check.** After starting the holder the launcher waits about 10 seconds (plus the inspect calls) for it to run, then reads the slice limits. When they differ, or the holder does not run, it refuses the job and logs `launcher: unit check refused`; the caller sees the fixed reason `runner: the unit limits could not be confirmed`. A missing or edited slice shows up this way.
- **Limits are not raised.** A command that needs more than the scratch volume (496 MiB and 200000 inodes at the default), or more of the slice's 2 GiB and 64 processes than the holder leaves, fails (`No space left on device`, the memory line); report it, do not raise the limit.
- **Changes that are undone.** A change a command makes and undoes before it ends stays invisible, as with any runner.
- **Open review items.** Uninstall ignores an enabled but stopped socket; the service unit could be sandboxed further; a launcher `F` frame can be lost when the client's send hits a broken pipe (the status is still 197).

## What CI shows and what only the target shows

- **CI.** The job `verify-runner` in `.github/workflows/test.yml` runs the Docker tests of the runner (`-k verify_runner`, no test may be skipped) on a throwaway runner. The workflow `verify-runner-suite` runs this repository's fast tier and then its whole suite through the real runner; a workflow can be dispatched only once it is on the default branch, so read its result on the pull request; it starts the launcher through a test wrapper, not the installed units. The suite workflow and most Docker tests replace the peer check with one that accepts every peer; one test in `verify-runner` uses the real check against a stand-in labelled container (the same-named scope case only where a user manager exists). The real controller container is shown only on the target. Neither runs on the target host.
- **Only the target.** Peer authentication against the real controller container (adversarial steps 1 to 3), cgroup and slice accounting on the host's systemd, the image and hardware, the suite's duration and memory and scratch peaks, the core handler setting, the Compose wrapper and mounts, the adversarial procedure and the plugin probe ma4. Nothing in this guide is proven on the target until an administrator has recorded it there.
