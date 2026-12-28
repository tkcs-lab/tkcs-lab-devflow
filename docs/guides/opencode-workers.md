# Run local OpenCode workers

The worker API is for trusted controller code dispatching one bounded task. It uses OpenCode 1.19.6 on
Linux. Install the [pinned binary and loopback model configuration](opencode.md) and provision the
sandbox runner below. Keep the reviewed toolkit, binary, runner and local model files separate from the
target checkout. The controller's target checkout needs a reviewed local Git author and committer
identity. This identity is used by Git when the controller stages a proposal.

## Dispatch and collect a phase

Put the toolkit's `src/` and `adapters/opencode/` directories on the trusted controller's Python import
path. Call `OpenCode(project, model_config_path, executable=...)` to check the pinned runtime and model
before dispatch. One model file maps all three levels to its declared local model. To choose levels
independently, pass a mapping with `fast`, `standard` and `strong` keys and a validated model file for
each. Each run's relay accepts only requests for the selected Ollama model. Configure Bifrost to serve
the model locally with upstream fallback disabled.

1. Call `open_phase(project, approval_store, approval_id, intended_branch, phase_id, paths, read_paths=...)`
   after attended [Plan approval](opencode.md#attended-full-planning). Use a frozen set of exact
   repository-relative edit paths. List the committed reference files, tests and docs needed for the
   brief in the read scope. The controller checks the phase's approved globs against the exact edit
   paths, applies the trusted protections and creates the local feature branch with the exact approved
   plan bundle. The checkout and its index stay in place. The returned job is based on the new
   controller commit. The controller stops for an occupied branch, unresolved dependencies,
   manual-before steps, an active central board, a steward policy or a spec or SysML retirement phase.
   A plan-file approval (record version 2) is not accepted here; use `adapters/opencode/implement.py`.
2. Use `with Controller(repository, runtime, runner, parallelism=2) as controller:` with the returned
   repository and the checked runtime. Call `controller.implement(job, toolkit / "roles", edit_scopes=...)`
   for the worker, applicable implementation-phase roles and trusted fast checks. Supply an explicit
   subset of the phase's paths for each required edit role. A resulting phase commit is a local proposal.
   A verification call that gives no result of its command (status 197, a runner that cannot be executed or is
   killed, or the time limit) raises `InfrastructureStop` from `controller.implement`, `verify`,
   `verify_commands` and `offline_command`. A timed-out worker or role turn still returns a timed-out result.
   Retain the role messages, reports and verification evidence alongside the commit.
3. For asynchronous work, use `controller.start(job)`. Inspect the handle's `events` or wait for
   `result()`, and call `cancel()` to stop pending or active work. The controller rejects dispatch above
   its concurrency limit. This primitive checks a worker result and returns a proposal before workflow
   roles and verification. Use the same gates as `implement` before adopting that proposal.
4. To inspect the candidate, use `Job(Kind.REVIEW, candidate_sha, task, level, against=base_sha)`.
   The controller gives it a new read-only snapshot at that commit and adds the controller-generated diff
   to the brief. `Kind.HELPER` uses the same read-only mode. An explicit `read_paths` limits the files
   and diff shown to either kind. `controller.required_roles(...)` selects and checks the roles for
   another workflow point. Use `against` at points that take a diff.
5. Keep the verified proposal SHA and the approval binding for the next controller step. Worker commits
   are written to the local Git object store without moving a ref. The local worker API has no push or
   PR operation. Keep later workflow gates and GitHub rulesets in force when adopting or publishing a
   proposal. `verify(commit, "dod")` records the trusted DoD commands' exits. A full DoD decision also
   requires the applicable conditional and manual checks, docs index and roles.

Worker snapshots contain raw tracked regular Git blobs. They exclude symlinks, submodules, environment
files and Git metadata. Edit workers see only the selected paths and read context. The controller
checks their complete visible tree after the process exits, including file deletions, additions, mode
changes and links. Imports are bounded UTF-8 edits with a credential scan. Use a separate approved
workflow for protected paths, release headings, GitHub workflows and trusted configuration. Shells,
arbitrary repository code execution, remote tools and interactive questions are disabled in worker
and reviewer inference. Run trusted profile commands separately through the verifier.

A successful process and valid runtime stream establish that a session ran. Role text is qualitative
evidence and can still be wrong. The controller accepts one matching final `AGENT-REPORT` for the
assigned role and point, and applies the profile's blocking rules. Required dependency-auditor,
Reflektor, refactorer and website-maintainer roles stop this route until a controller supports their
dedicated execution or evidence contracts. A new conditional role requirement triggered by edit-role
changes also stops the gate.

For a complete approved plan, use the [local implementation controller](opencode-implement.md).
The single-phase API above also supports isolated proposal checks.

## Administrator-provisioned runner

The runner uses the [Phase 2 argument layout](opencode-quick.md#os-and-github-setup) with three worker
modes. The guard-socket argument is always a dash. The controller invokes the runner directly with
stdin closed, a clean environment and bounded stdout and stderr. It passes a `TLD_WORKER_LIMITS` JSON
object. Reject unknown modes or unsupported limits.

| Mode | Project | Network |
| --- | --- | --- |
| `worker` | Disposable snapshot with native edit permissions for the assigned paths. Deny execution of repository code. | Forward only the supplied loopback relay port. |
| `worker-review` | Disposable snapshot mounted read-only. Deny execution of repository code. | Forward only the supplied loopback relay port. |
| `worker-verify` | Disposable copy with preinstalled trusted dependencies and the supplied command in its selected working directory. | Deny all networking and host sockets. |

The native route (`--runtime native`) uses the same runner, named by `runner` in the native configuration,
in `worker-verify` mode only: for every verification command, the baseline run, `verify_seed check` and
every seed preparation; for a worktree preparation the project argument is the implementation worktree.
A native run without a runner is refused before any ledger ([run guide](opencode-native-run.md#the-native-configuration)).
Meeting the isolation below is a deployment acceptance blocker that tld cannot check.

In `worker-verify` mode, files the command writes under the home directory stay readable by the controller
at the same path after the runner returns. The controller reads an exit-code marker there for a non-zero
`expect_exit`; a runner without it makes such entries fail, never pass.

Status 197 is reserved in `worker-verify` mode for a failure of the runner itself, with a one-line reason as the
last line of stderr. A runner reports a command's own 197 as 1 and a command killed by a signal as 128 plus the
number. `tld` stops for a person on 197, on a runner that cannot be executed or is killed, and at the time limit.
126 and 127 are results of the command, so a runner never uses them for its own failure.

Give each invocation a separate process containment unit, filesystem view and writable runtime home.
Expose only its project and home as writable where allowed. Expose trusted executable dependencies and
the reviewed toolkit read-only. Keep controller state, other worker homes and snapshots, the original
checkout and Git metadata, host home, terminal devices, credentials, agents and service sockets outside
the sandbox. Prevent system settings in the sandbox from overriding the adapter configuration. A Git
snapshot supplies the input tree. Filesystem, network and process isolation come from the runner.

Enforce the supplied CPU, memory, process-count and scratch-space limits for the whole unit. Defaults
are one CPU, 2 GiB memory, 64 processes and 512 MiB writable scratch per invocation. The controller
enforces elapsed process time (300 seconds by default), combined log bytes (1 MiB) and simultaneous
invocations. Snapshots are limited to 20,000 tracked entries and 128 MiB of materialized blob data.
Jobs take at most 128 explicitly listed paths and a 48,000-byte prompt including any requested diff.
Changed text files are limited to 512 KiB each.

On timeout or cancellation the controller terminates the runner process group with a bounded grace
period. The runner must tear down the entire containment unit on normal exit, interruption and controller
loss, including descendants that detached from the process group. Return only after cleanup (the [verify runner](verify-runner.md#limitations-and-deployment-blockers) is a documented exception: it returns on cancel or timeout before its cleanup ends and starts no next job until that is confirmed). Logs in
results are untrusted bytes. Store them in controller-only state and avoid posting raw logs.

## Verification on the target host

The fake-worker tests exercise lifecycle transitions, Git import, required roles, verification, bounded
parallelism and process-group cleanup. The pinned integration exercises actual non-interactive OpenCode,
its native tools and event stream with a fake loopback gateway and fixture runner. Run both with:

```sh
OPENCODE_TEST_BINARY=/absolute/path/to/opencode .venv/bin/python -m pytest tests/core/test_local_workers.py tests/adapters/opencode -q -rs
```

On the intended host, use disposable repositories and harmless canaries in place of credentials.
Run two simultaneous workers and confirm each can access only its own project and runtime home. Confirm
reviews cannot write the project, verifier networking is denied, and workers cannot read controller
state, credentials, host devices or another worker's relay. Exercise resource limits and confirm an
exited, cancelled or timed-out runner tears down detached descendants. Finally check the live
gateway's local route and the target repository's GitHub rules before operating with real credentials.
