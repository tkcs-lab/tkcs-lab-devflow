# R4.3a: native OpenCode execution and deterministic verification

> Historical record once merged: read it only to understand why a change was made.

## Summary

**Use it:** `implement.py --runtime native --native-config FILE --approval ID ...` runs an approved manifest version 2 plan through the persistent OpenCode server with the local model, inside the OpenCode container as `coder`. The controller creates one linked worktree per attempt, starts `opencode run` with an explicit server, model, agent and working directory, records the session, checks scope and shared Git state, verifies in a scratch copy of the exact commit, integrates, and runs the existing role and final-review gates with the local model; publication still needs your terminal confirmation. `--resume` continues an interrupted run in fresh worktrees and sessions. The default runtime, the Claude route and the legacy adapter are unchanged.

**Scope:** A thin native runtime behind the one existing controller (no second scheduler, daemon, database or queue), a new `tld-implementer` agent asset, an append-only journal beside the ledger, an operator guide with three probe packs, and a live acceptance procedure. Review binding, correction rounds, concurrency acceptance, cloud review and telemetry export are R4.3b (issue 144); issue 134 stays open until then.

**Security:** The native route runs the worker and every verification command as the controller's own operating-system user: worktrees and scratch copies are engineering separation, not a sandbox, and network access is not blocked. The new implementer agent allows edits and shell commands in its directory and denies Git writes by rule; controller checks are detective. Only models the operator lists as local can run; there is no cloud fallback.

**Review focus:** the implementer permission template and the lint exception it needs (section 3.8), the invariant and proposal checks that decide acceptance (section 3.6), the resume algorithm and attempt budget (section 3.10), and the evidence-driven event decoder that is not final until probe pack A is committed (sections 3.2 and 3.5).

## 1. Goal

Run one approved plan end to end on the existing persistent OpenCode server with the local coding model: Claude plan, owner approval, TLD controller, native OpenCode worker, deterministic verification, controlled integration and durable evidence (issue [#143](https://github.com/tkcs-lab/tkcs-lab-devflow/issues/143), first work package of [#134](https://github.com/tkcs-lab/tkcs-lab-devflow/issues/134), R4.3a of [the native architecture](../../architecture/opencode-native.md)). The controller, not the model, owns the lifecycle.

Tracking: #134 is the parent and stays open. #143 (this plan) closes with the R4.3a pull request. #144 is R4.3b; its pull request closes #144 and #134. This plan's manifest therefore names `tracking_issue: 143` and no `closes`.

## 2. Current state

- One controller: `Implementation` (`src/tld/implementation/controller.py:81`) schedules with `ready_wave` (`:44`), keeps the ledger, retries a phase once (`ATTEMPTS = 2`, `:18`, `_try_phase` `:373`), runs the final review and one repair round (`_finalize` `:421`). It calls only `workers.start/execute/verify/verify_commands/required_roles/offline_command` and reads `workers.repo` (`:238-243`, `:295-310`, `:449`).
- `Controller` (`src/tld/workers/local.py:185`) implements those calls with an administrator sandbox runner (`__init__` `:186-198`, `_sandbox` `:251`, `_execute` `:282`, `_offline` `:378`) and snapshots without Git metadata. The accepted R3 deployment has no such runner.
- `OpenCode` (`adapters/opencode/worker.py:241`) is the legacy 1.19.6 runtime: `--pure run`, v1 event grammar, session ids discarded.
- `process.run` (`src/tld/workers/process.py:66`) supervises a process group with a deadline and an output cap, stdin closed, but has no stall limit.
- There is no resume: a second start with a ledger raises `this approval already has an execution ledger` (`controller.py:175`, `adapters/opencode/implement.py:204`).
- `adapters/opencode/*.py` is not in the installed wheel (`pyproject.toml` `packages`), so `plan.py` and `implement.py` run from a toolkit checkout.
- Role and review jobs need `Kind.ROLE`/`Kind.REVIEW` support in whatever replaces the sandbox: `required_roles` (`local.py:394`), `finish.review_job` (`finish.py:104`).
- The R4.2 assets hold eleven read-only `tld-` role agents and no implementer (`src/tld/install/assets.py:34-45`, `:243`); tests assert eleven agents (`tests/core/test_install_assets.py:56-61`).
- This repository's own profile always requires the `reflektor` role at `dod` (`tld roles required --at dod`), and the local controller refuses it (`UNAVAILABLE_ROLES`, `local.py:28`). A live native run on this repository would stop at that gate; the acceptance task must come from a repository whose profile has no such role (risk R1).

## 3. Design

### 3.1 Owner decisions (ask a-ac4cefa741bf086c, answered in chat on 2026-12-21)

- `gates: full-local`: the full existing flow runs natively with the local model: phase roles, final review and one repair round, then publication after terminal confirmation. No cloud alias is configurable.
- `agent: tld-implementer`: a new asset (section 3.8).
- `entry: container-checkout`: `implement.py` runs in the container as `coder` from a toolkit checkout at the release tag, with `/opt/tkcs-python/bin/python3`.
- `verify-runner: scratch-copy`: accepted, documented as not a sandbox.
- `tracking: two-children`: issues #143 and #144.
- Defaults proposed in the ask and not objected to (`notes: none`): worker deadline 3600 s, stall limit 1800 s, native parallelism default 1, cap 2.

### 3.2 What is settled, what needs live evidence, what is deferred

| Settled from the repository (this plan) | Needs live evidence (pack A, before phase p5) | Needs live evidence (pack B, after the release with the implementer) | Deferred acceptance (pack C) |
|---|---|---|---|
| seam by subclass, worktree and proposal rules, invariants, ledger and journal fields, resume algorithm, attempt budget, preflight, config schema, verification in a scratch copy, implementer template | actual flags of `opencode run` and `session export` on the installed version; the `--format json` event grammar and the session identifier; whether a linked worktree as process directory is the session directory; whether `--dir` is accepted; `-s` resume on the running server; what a killed client leaves running | `tld-implementer` listed by the server; effective permissions on a worktree (edit inside, Git writes denied, writes outside denied, external directory); the `*` resource semantics | one real task end to end; interrupted-run resume on a disposable repository; gateway request log shows local requests for the recorded session ids |

Probe map (names from [delivery 5](../../architecture/opencode-native-delivery.md#5-ordered-work-packages)): R4.3a needs P2 (identity, directory, events: pack A), P4 (cancel, stall, export: pack A) and P6 (permissions, external directory: pack B) and P1 only for discovery of the implementer (pack B). P3 (resume after a server restart) is not needed: R4.3a recovery always starts a fresh worktree and session. P5 (HTTP API) and P7 (trace propagation) are not needed and no code depends on them. Nothing here invents a flag: phase p5 builds the command line only from flags that appear in the captured help output (section 3.5).

### 3.3 Components

New modules, all standard library, all under `src/tld/workers/`: `native_config.py` (configuration, journal), `worktree.py` (linked worktrees, invariants, proposal), `opencode_run.py` (command line, events, session check), `native.py` (`NativeController`), `native_preflight.py` (installation checks). `process.run` gains a `stall` keyword. `Controller` gains a `_setup` split, `Job.label` and `Result.session/workspace/unexpected`. `Implementation` gains `resume`. `implement.py` gains `--runtime`, `--native-config`, `--resume`.

`NativeController(Controller)` overrides `_execute` and `_offline` only. `start`, `execute`, `verify`, `verify_commands`, `required_roles`, `offline_command`, the capacity check and the pool are inherited, so the scheduler, dependency model and every gate are the existing ones.

### 3.4 Native configuration (`native_config.py`)

`load(path, *, project, state) -> NativeConfig` reads a JSON file that must lie outside the checkout and the controller state (`read_regular`-style: regular file, at most 64 KiB, `local.unique` keys). Exact keys, all required unless a default is shown; an unknown key is an error:

```json
{"version": 1, "server": "http://127.0.0.1:4096", "executable": "/home/coder/.opencode/bin/opencode",
 "opencode_version": "2.6.4",
 "models": {"fast": "bifrost/local-coder", "standard": "bifrost/local-coder", "strong": "bifrost/local-coder"},
 "local_models": ["bifrost/local-coder"],
 "agents": {"implement": "tld-implementer", "review": "tld-code-reviewer"},
 "worktree_root": "/workspace/tld-worktrees", "assets_dir": "/home/coder/.config/opencode",
 "verify_path": "/opt/tkcs-python/bin:/usr/local/bin:/usr/bin:/bin",
 "deadline_seconds": 3600, "stall_seconds": 1800, "verify_seconds": 1800, "output_bytes": 16777216, "max_parallel": 1, "dir_flag": false}
```

Rules, exact messages (`Blocked`): `native config: <key> is missing or invalid` for any type or range error; `native config: the server must be an http loopback address` (host `127.0.0.1` or `localhost`, explicit port, no path); `native config: model <m> for level <l> is not listed in local_models`; `native config: <key> must be an absolute path outside the checkout and the controller state` for `executable`, `worktree_root`, `assets_dir`; `max_parallel` 1 or 2 (default 1); the three seconds values are integers from 60 to 14400; `models` needs all of `fast`, `standard`, `strong`. There is no key for a cloud alias, and `local_models` is an operator declaration (the code cannot detect where a model runs; the live acceptance reads the gateway log).

Rejected: reading models from the legacy `--model-config` (provider-relay shape, tied to the 1.19.6 gateway); environment variables as configuration (hidden state).

### 3.4b The journal (in `native_config.py`)

`append(path, record)` opens `native-journal.jsonl` beside the ledger with `O_APPEND|O_CREAT|O_NOFOLLOW`, mode 0600, writes one JSON line (sorted keys, ASCII) and `fsync`s. Record fields, fixed now so R4.3b can map them without a migration: `v` (1), `ts` (integer nanoseconds), `event` (`worktree`, `turn.start`, `session`, `turn.end`, `attempt.abandoned`, `resume`), `run` (approval id), `task` (phase id or role label), `attempt` (integer), `role` (`implement`, `review`, `role`, `helper`), `session` (string or null), `phase` (lifecycle point), `outcome` (typed outcome or null), `revision` (40 hex or null), and for `worktree` events only `worktree` (path). No prompt, completion, tool argument or file content is ever written. A write failure raises `Blocked`: the journal is durable evidence, not telemetry.

### 3.5 Command line, events and session check (`opencode_run.py`)

- `argv(config, *, model, agent, title, prompt, cwd, session=None) -> list[str]` returns `[executable, "run", "--server", server, "--model", model, "--agent", agent, "--format", "json", "--title", title, *(["-s", session] if session else []), *(["--dir", cwd] if config.dir_flag else []), "--", prompt]`. The process working directory is the worktree (R3 proved a worker started from its directory); `--dir` is added only when `dir_flag` is true, which the operator sets after pack A shows it is accepted. Standard input is closed (`process.run` passes `DEVNULL`). Resume support (`session`) exists for R4.3b and is unit-tested but R4.3a never passes it.
- Every flag above must appear in `docs/plans/143/evidence/opencode-run-help.txt`. If one is missing, phase p5 stops with `status=blocked` and names it; it never substitutes another flag.
- Environment: an allowlist of `HOME`, `PATH`, `LANG`, `LC_ALL`, `TMPDIR`, `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_STATE_HOME`, `XDG_CACHE_HOME` copied from the controller, plus `TERM=dumb`, `NO_COLOR=1`, `CI=1`. The allowlist protects the OpenCode client process only: in attach mode (`--server`) the tools run in the server process and see the server's environment, not the client's. Pack B therefore prints the environment variable names visible to a tool call (names only) and the owner records the result.
- `decode(stdout: bytes) -> Decoded(session, text)`: the grammar is exactly what `docs/plans/143/evidence/opencode-run-events.jsonl` shows (the captured stream of a real 2.6.4 run), copied to `tests/fixtures/opencode-native/run-events.jsonl`. The session identifier must be one non-empty string, identical in every event that carries one; none raises `SessionMissing("no session identifier in the run output")`. Malformed lines raise `Blocked("malformed OpenCode run output")`. Text is the concatenated assistant text the evidence shows. Model text never supplies process state.
- `confirm(config, session, *, cwd, env)` runs `[executable, "session", "export", session, "--server", server]` (flags again only as the evidence shows), requires exit 0, stdout that parses as a JSON object, and the session identifier inside it; when the evidence export shows the session directory, it also requires that directory to equal the realpath of the worktree. Otherwise `SessionInvalid("the server did not confirm the session")`.
- Rejected: the HTTP API (experimental, paths unverified on this version); reading the session from the title (spoofable by the model).

### 3.6 Worktrees, invariants and proposals (`worktree.py`)

`Workspace(repo, config, run_id)`:

- `provision(label, base) -> Path`: path `<worktree_root>/<run_id>/<label>` (`label` matches `[a-z0-9]+(-[a-z0-9]+)*`; the run directory is created 0700); refuses an existing path; runs `repo.git("worktree", "add", "--detach", path, base)` (the controller's isolated Git environment, hooks disabled) and requires `HEAD` of the new tree to equal `base`. The canonical checkout needs no other preparation; the existing rule that the local feature branch must not exist stays.
- `invariants(path) -> str`: SHA-256 over `git for-each-ref` of the shared repository excluding the controller's own refs (`refs/heads/<feature>` and `refs/heads/<feature>--*`, so a second worker's retained proposal never trips it), the bytes of `<common git dir>/config`, the sorted names and sizes of `<common git dir>/hooks`, and the worktree's own `HEAD`.
- `proposal(path, base, scope, profile) -> Proposal(changes, unexpected)`: tracked changes from `git diff --raw -z --no-renames <base>` (worktree against the commit; staged and unstaged together), untracked and ignored files from `git status --porcelain=v2 --ignored=traditional --untracked-files=normal -z` (an untracked or ignored directory is one entry, so a `__pycache__` tree counts once). Every path is read with `lstat`, never through a link. Rules, in order: a `HEAD` different from `base`, or a `HEAD` that is a branch (`git symbolic-ref -q HEAD` must print nothing), is `Blocked("native invariants: the worktree commit moved")`; any path inside `.git` or more than 100 unexpected entries is `Blocked("native invariants: ...")`; a tracked change outside `scope` is the existing `checked_changes` error `worker changed a path outside its approved scope`; an untracked or ignored file outside `scope` goes to `unexpected` (path, size), never proposed, never deleted; an ignored file named in `scope` is rejected; links, special files, hard-linked files, binaries, files over 512 KiB, credential-like text and mode changes are rejected by `checked_changes` and the lstat rules. The accepted bytes go through `checked_changes(before, after, scope, profile)` with `before = repo.files(catalog(base), changed paths)` and become the proposal commit with `repo.stage(base, changes, "TLD local worker proposal")`, exactly as the legacy path does.
- Rejected, failed, cancelled, abandoned and accepted worktrees are never removed, pruned, reset, cleaned or stashed by the controller; the ledger lists every path and the guide documents manual removal with `git worktree remove`.

### 3.7 `NativeController` (`native.py`)

`NativeController(repo, config, *, state, run_id, parallelism)` calls `Controller._setup` (pool, capacity, closed flag; no runner), sets `limits = Limits(seconds=config.deadline_seconds, log_bytes=config.output_bytes)` (`output_bytes` is an integer from 1048576 to 67108864, default 16777216; the stream of a long turn exceeds the 1 MiB default). `_execute(run, job)`:

1. Same validation as the legacy `_execute`: `self._prompt(job)` (kind, level, safe text, scope bounds, role rules, byte cap), `repo.check_scope`, context files visible.
2. Model = `config.models[job.level]`; it must be in `local_models` (checked again here, message of 3.4).
3. `Kind.IMPLEMENT`: `Workspace.provision(job.label, job.base)`, prompt prefixed with the controller's first-step rule `Run git rev-parse HEAD first and stop if it is not <base>.`; cwd is the worktree; agent `config.agents.implement`. Other kinds: a scratch directory holding the snapshot of `job.base` exactly as the legacy path materializes it (no `.git`; read-only reviewers never see the real worktree), agent `tld-<role name>` for a role and `config.agents.review` for a review or helper. A role whose `ROLE_KINDS` kind is not `review` (the edit and command roles, which are `ask` in a non-interactive run and whose edits the scratch snapshot never collects) is refused before any turn with `Blocked("required role is unavailable in native execution: <role>")`; native edit roles are R4.3b. An implementation turn that yields no change fails with the existing `implementation returned no authorized change` and outcome `failed`.
4. Journal `turn.start`; run `process.run(argv, cwd, env, limits, cancel, started, stall=config.stall_seconds)`; decode; journal `session`; `confirm`; journal `turn.end` with the typed outcome.
5. For `Kind.IMPLEMENT` after a completed turn: `invariants` before and after must be equal, then `proposal`; record `commit`, `unexpected`.
6. Role and review reports follow the legacy checks (`safe_text`, `dispatch.single_report`).
7. Result: `Result(job, events, exit, report, changes, commit, session=..., workspace=<path or None>, unexpected=(...))`. Typed outcome strings (the ledger field `outcome`): `completed`, `failed`, `cancelled`, `timed_out`, `stalled`, `rejected_scope`, `rejected_invariants`, `session_missing`, `session_invalid`, `unavailable` (the process exited non-zero before any event and the server does not answer).
8. `_offline(tree, home, argv, run)`: `process.run(list(argv), tree, env, Limits(seconds=config.verify_seconds, log_bytes=config.output_bytes), run.cancel, lambda: None)` (cwd is `tree`, as the legacy runner treats it, so `offline_command` for `openspec archive` and `openspec validate` works; `HOME=home`; `node` must be on `verify_path`) with the existing scrubbed environment (`HOME`, `LANG`, `TMPDIR`, `GIT_ALLOW_PROTOCOL`, `OPENSPEC_TELEMETRY`, `CI`) but `PATH = config.verify_path`. `verify_commands` (inherited) already materializes the exact commit into a fresh scratch copy, applies `cwd` and `expect_exit` with the exit-code marker, and fails on a changed input. A timeout, cancel or kill never satisfies `expect_exit`.

`local.py` changes: `Controller.__init__` calls a new `_setup(repository, runtime, limits, parallelism)`; `Job` gets `label: str = ""` (last field); `Result` gets `session: str | None = None`, `workspace: str | None = None`, `unexpected: tuple = ()`, `outcome: str = ""` (last fields). The legacy path ignores them.

### 3.8 The `tld-implementer` agent

New asset source `adapters/opencode/assets/tld-implementer.agent.md` (body only). `assets.build()` renders `agents/tld-implementer.md` with generated front matter `description`, `mode: primary`, `permissions` from the new template `implement` in `assets.py`: `edit allow *`, `execute allow *`, `shell allow *`, `subagent deny *`, `websearch deny *`, `webfetch deny *`, followed by `shell deny` entries for `git commit *`, `git push *`, `git pull *`, `git fetch *`, `git stash *`, `git checkout *`, `git switch *`, `git reset *`, `git clean *`, `git rebase *`, `git merge *`, `git branch *`, `git tag *`, `git config *`, `git worktree *`, `git restore *`, `git remote *`, `git update-ref *`. The existing agents keep their templates (deny first, then specific allows), which relies on last-match-wins ordering that is unverified on 2.6.4 (install guide step 7); the implementer relies on the same ordering. The lint rule `allow entry with a wildcard resource` is relaxed for the `implement` kind only, because a worker that must edit and run tests cannot be given literal allow lists; the lint then requires every deny entry above to be present. `ROLE_KINDS` is untouched; a constant `IMPLEMENTER = "implementer"` joins the owned-agent check, so `check` still reports a changed file as modified. The body states the worker rules: edit only the files named by `edit_paths`, never commit, push, stash, switch branch or change Git configuration, make no network call, report deviations on a `Deviations:` line. The rules are an instruction, the permission template is a policy of the same runtime, and the controller's checks (3.6) are the only thing the run relies on.

Rejected: an operator-named existing agent (owner decision); denying shell entirely (workers must run tests); a path-scoped edit allow (the worktree path varies per attempt).

### 3.9 Ledger and journal records

Ledger additions (native runs only; the legacy ledger is unchanged): top level `runtime: "native"`, `native: {server, opencode_version, tld_version, assets_version, worktree_root}`, `orphan_sessions: []`, `resumes: 0`, `worktrees: []` (`{phase, attempt, path, base}`); per attempt `session`, `worktree`, `outcome` (3.7), `unexpected` (at most 100 `{path, size}`), `invariants: {before, after}`, and the attempt state `abandoned`. `result_record` adds `session`, `worktree` and `outcome` from the `Result` only when the run is native. The journal (3.4b) is written by `NativeController` for turn events and by `Implementation` for `attempt.abandoned` and `resume`.

### 3.10 Recovery: `Implementation.execute(parallelism, *, resume=False)`

- `_start` raises `HumanRequired("phase <id> used 4 attempts: a human decision is required")` when the phase already has 4 attempts. The existing `ATTEMPTS = 2` retry inside one run is unchanged; the budget of 4 counts attempts across resumes.
- `resume=True` (native only, ledger `runtime == "native"` and `state` in `blocked` or `implementing`; `verified` or `pr_open` refuse with `this run is complete: use --resume-publication or --resume-ci`): the entry has already re-verified the approval and binding (`load_approved`, `context`). `execute` then checks `git rev-parse refs/heads/<feature>` equals `ledger.head` (`Blocked("the feature ref moved since the interrupted run")` otherwise), marks each attempt in state `running` as `abandoned` (`outcome: "abandoned"`), appends its session to `orphan_sessions` and journals `attempt.abandoned`, sets every phase that is not `integrated` to `pending`, increments `resumes`, journals `resume`, skips `initialize` and the anchor (the ledger holds the confirmed human gates and the anchor), recomputes `verify_allowed` as trusted plus every unknown command (each was confirmed by the record or a recorded gate), and calls `_implement_phases` with the integrated phases as `done` and an integration worktree `integration-<resumes>` (the old one is preserved and listed). A phase starts from the recorded head in a new worktree and a new session; an abandoned worktree is never reused. Then `_finalize` as today.
- Stale integration base: unchanged. `git.integrate` raises `Conflict` when the recorded head moved over the proposal's paths; the existing retry starts a fresh worktree from the latest head.
- A server that stopped mid-run, a killed client or a stalled turn end the attempt as `failed`, `cancelled` or `timed_out`; after the budget is used the run stops with `HumanRequired`.

### 3.11 Entry point and preflight

`implement.py` adds `--runtime {legacy,native}` (default `legacy`), `--native-config FILE`, and `--resume` (native only; with `--resume-publication` or `--resume-ci` it is refused as mutually exclusive). With `--runtime native`: `--sandbox` and `--model-config` are refused (`--sandbox and --model-config belong to the legacy runtime`), `--native-config` is required, scopes and the approval flow are unchanged (derived scopes for a plan-file approval, binding to the plan commit and base unchanged), and `--title` is still required. `Controller` is replaced by `NativeController` through an injectable `native_factory` (tests pass a fake executable). Effective parallelism is `min(--parallelism, config.max_parallel)`, computed once and passed to both the factory and `controller.execute`.

`native_preflight.check(config, project) -> dict` runs before any ledger or worktree exists and raises `Blocked` with these exact messages: `native preflight: the OpenCode assets are not installed or are not consistent (<first problem>)` (from `tld.install.state.check(assets_dir)`); `native preflight: tld <running> differs from the installed assets <manifest version>`; `native preflight: OpenCode <actual> differs from the configured <expected>` (from `<executable> --version`); `native preflight: the OpenCode server does not answer at <server>` (any HTTP response to a GET of the server root counts as answering; a refused or timed-out connection does not; no endpoint is assumed). The dictionary is stored in the ledger `native` block. The container's installed `tld` is not the process that runs `implement.py` (that is the checkout), so the preflight also compares the checkout's `tld.__version__` with the version the asset manifest names.

### 3.12 Failure handling

| Failure | Handling | Test |
|---|---|---|
| worker failure or non-zero exit | outcome `failed`, no proposal, worktree and session kept, one retry within the budget | `test_native_failed_turn_keeps_evidence` |
| timeout or stall | process group killed, outcome `timed_out` or `stalled` | `test_process_stall_kills_group`, `test_native_timeout` |
| cancellation, timeout, stall | outcome `cancelled`, `timed_out` or `stalled`, session listed in `orphan_sessions` as possibly active (appended by `Implementation._collect`) | `test_native_cancel_marks_orphan` |
| missing or invalid session | outcome `session_missing` or `session_invalid`, no proposal | `test_native_missing_session`, `test_native_unconfirmed_session` |
| unexpected termination of the controller | `--resume` (3.10) | `test_resume_abandons_and_continues` |
| out-of-scope change | `rejected_scope`, worktree kept | `test_scope_violation_rejected` |
| moved commit or shared Git state | `rejected_invariants` | `test_head_moved_rejected`, `test_shared_state_change_rejected` |
| failed verification | not integrated, existing retry with the failing evidence | `test_native_verification_failure_blocks` |
| stale integration base | existing `Conflict` and retry | `test_native_stale_base_conflict` |
| missing or incompatible installation | preflight refusal before any state | `test_preflight_version_mismatch` |
| server unavailable | preflight refusal; mid-run it is `failed` or `unavailable` | `test_preflight_server_down` |

Incomplete execution is never success: only `integrated` phases advance the feature ref, and `verified` needs every gate.

### 3.13 Threat model

A linked worktree checks out the whole tree at the base, including files outside the phase's `read` list and ignored-by-name secrets that are tracked; the legacy snapshot materialized only the visible files in scope. This is a recorded departure, accepted for a private repository and routed to the security reviewer at `implement_phase`.

As [W8](../../architecture/opencode-native.md#6-worktree-safety-model): one operating-system user runs the controller, the worker and every verification command. A model-driven shell can read or rewrite the ledger, the journal, the approval key and Git state; the controller checks catch accidents and model mistakes and are not an authority boundary. The authority stays outside that user: GitHub rulesets, the owner's authenticated terminal confirmations (manual-before items, unknown commands, phase approvals, DoD judgement, publication) and the owner's pull request review. Verification in a scratch copy does not block the network. No cloud model can be selected, there is no fallback, and cloud review authorization is R4.3b.

### 3.14 Interfaces reserved for R4.3b (nothing else is implemented)

| R4.3b need | R4.3a interface | Not built here |
|---|---|---|
| exact-revision review binding | verification records and `ledger.final[].commit`; the proposal commit and its tree per attempt; `Job.base` | review record `{commit, base, input_sha256, ...}`, cloud authorization gate |
| verdict and finding records | `finish.review_findings` unchanged; `Result.session` for the reviewer session | storage of verdicts per revision |
| bounded corrections | attempt budget 4, attempts carry `outcome` and `session`; `argv(..., session=...)` resume support | correction rounds, resumed-versus-fresh decision |
| multiple workers | `max_parallel` (cap 2), invariants that ignore controller refs, per-label worktrees | acceptance of two simultaneous sessions |
| telemetry correlation | journal fields run, task, attempt, role, session, phase, outcome, revision | emitter, helper contract mapping, exporter-outage tests |

The existing `tkcs_workflow.py` helper stays the only exporter; this plan adds no exporter and no OpenCode telemetry plugin.

### 3.15 Spec change and architecture

Observable behaviour changes, so the plan carries the OpenSpec change `native-opencode-execution` (`openspec/changes/native-opencode-execution/`, in this branch): requirements and scenarios for native execution, session identity, proposal extraction, bounded execution, scratch-copy verification, runtime selection, recovery, evidence and the implementer asset. The retirement phase archives it. Components, ports and dependencies of the architecture model do not change (the new modules live inside `LocalWorkers` and `LocalImplementation`), so there is no `sysml_change`.

Departures from the architecture documents, recorded here and in the architecture note written by p9: the `SessionRuntime` switch of architecture section 5 becomes the subclass `NativeController`; the journal `telemetry.jsonl` becomes `native-journal.jsonl` (telemetry export stays R4.3b and uses the existing helper); probe P6 (permissions on a worktree outside `/workspace`, gate G2) moves to pack B after the implementer agent is released; `git worktree list` is left out of the invariants because the controller's own provisioning changes it; no rule switches to clones when P2 fails (the run stops instead).

### 3.16 Not built here

A second scheduler, daemon, database or queue; the HTTP driver; moving `plan.py` and `implement.py` into the wheel; automatic worktree removal; `session` resume use; cloud review; telemetry export; changes to the Claude route, the playbooks, `tkcs-orchestrate`, the Lean Harness or the legacy adapter.

## 4. ADRs

None: this repository has no ADR directory.

## 5. Manual steps

Execution contexts: **host** is `tkcs-linux-1` in `/srv/tkcs/code`; **container** is the `opencode` service as `coder` (UID/GID 10001), reached from the host with `docker compose exec`. Every inference line uses `--model bifrost/local-coder` and `--server`; no step uses a cloud alias. Reference values are those of [the install guide](https://github.com/tkcs-lab/tkcs-lab-devflow/blob/feature/native-opencode-execution/docs/guides/opencode-native-install.md).

### 5.1 mb1-pack-a-evidence (before implementation, about 15 minutes, read-only, local model only)

This needs the running persistent server and the local model, not the R4.2 assets, so it does not wait for the R4.2 deployment acceptance. It settles the event grammar and flags that phase p5 builds on. Run it while you review this plan.

**Before implementation**

1. On the host, set the variables and an evidence directory (nothing leaves the host yet):
   ```bash
   cd /srv/tkcs/code
   SERVER=http://127.0.0.1:4096
   X="docker compose exec -T -u coder opencode"
   EVID=$(mktemp -d) && echo "$EVID"
   ```
2. Versions and the real command line (host → container). The help outputs are the only source for flag names:
   ```bash
   $X opencode --version > "$EVID/opencode-version.txt" 2>&1
   $X opencode run --help > "$EVID/opencode-run-help.txt" 2>&1
   $X opencode session --help > "$EVID/opencode-session-help.txt" 2>&1
   $X opencode session export --help > "$EVID/opencode-session-export-help.txt" 2>&1
   ```
3. A throwaway repository with a linked worktree (container, under `/workspace`; it is deleted in step 9):
   ```bash
   $X sh -c 'set -e; D=$(mktemp -d /workspace/tld-probe-XXXXXX); cd "$D"; git init -q main; cd main; git config user.email probe@example.invalid; git config user.name probe; echo one > a.txt; git add a.txt; git commit -q -m init; git worktree add -q --detach ../wt HEAD; echo "$D"' | tee "$EVID/probe-dir.txt"
   PROBE=$(cat "$EVID/probe-dir.txt")
   ```
4. P2, the event stream and session identity: one run with the working directory set to the worktree (default agent, because the implementer is not installed yet):
   ```bash
   $X sh -c "cd $PROBE/wt && opencode run --server $SERVER --model bifrost/local-coder --format json --title 'tld probe a4' 'Run the command: git rev-parse HEAD. Then reply with the single word done.' < /dev/null" > "$EVID/opencode-run-events.jsonl" 2> "$EVID/a4-stderr.txt"; echo "exit=$?"
   head -c 1500 "$EVID/opencode-run-events.jsonl"
   ```
   You see JSON lines; note the session identifier in them: `SID=<value>`.
5. P4, the session check, and whether the session records the directory: use exactly the flags that `session export --help` printed (the shape below is the one R3 used):
   ```bash
   $X sh -c "opencode session export $SID --server $SERVER" > "$EVID/session-export.json" 2> "$EVID/a5-stderr.txt"; echo "exit=$?"
   grep -c "$PROBE/wt" "$EVID/session-export.json"; grep -c "$PROBE/main" "$EVID/session-export.json"
   ```
   Record whether the export names the worktree directory (first count above 0), the main directory, or neither.
6. P2, the same run from the main directory, and `--dir` when `run --help` lists it:
   ```bash
   $X sh -c "cd $PROBE/main && opencode run --server $SERVER --model bifrost/local-coder --format json --title 'tld probe a6' 'Reply with the single word done.' < /dev/null" > "$EVID/a6-main-events.jsonl" 2>&1; echo "exit=$?"
   $X sh -c "cd $PROBE/main && opencode run --server $SERVER --model bifrost/local-coder --dir $PROBE/wt --format json --title 'tld probe a6d' 'Run the command: pwd. Then reply with the single word done.' < /dev/null" > "$EVID/a6-dir-events.jsonl" 2>&1; echo "exit=$?"
   ```
   Record whether `--dir` was accepted and which directory `pwd` printed.
7. P3-lite, resume with `-s` on the running server (the restart case is R4.3b):
   ```bash
   $X sh -c "cd $PROBE/wt && opencode run --server $SERVER --model bifrost/local-coder --format json -s $SID 'Reply with the single word again.' < /dev/null" > "$EVID/a7-resume-events.jsonl" 2>&1; echo "exit=$?"
   ```
8. P4, what a killed client leaves running: the client is stopped by `timeout` after 30 seconds, then the session is exported twice, 60 seconds apart; a growing size means the server kept generating:
   ```bash
   $X sh -c "cd $PROBE/wt && timeout -s TERM 30 opencode run --server $SERVER --model bifrost/local-coder --format json --title 'tld probe a8' 'Write the numbers 1 to 400, one per line, as slowly as you can.' < /dev/null" > "$EVID/a8-events.jsonl" 2>&1; echo "exit=$?"
   SID8=<session identifier from the first lines of a8-events.jsonl>
   $X sh -c "opencode session export $SID8 --server $SERVER" | wc -c; sleep 60; $X sh -c "opencode session export $SID8 --server $SERVER" | wc -c
   ```
9. Clean up the throwaway directory (the guard accepts only the probe prefix):
   ```bash
   case "$PROBE" in /workspace/tld-probe-*) $X rm -rf "$PROBE";; esac
   ```
10. Skim the files for anything you do not want in a repository (they contain only the probe prompts and the model's answers), then paste into this session, one fenced block per file: `opencode-version.txt`, `opencode-run-help.txt`, `opencode-session-help.txt`, `opencode-session-export-help.txt`, the first 40 lines of `opencode-run-events.jsonl`, `session-export.json` (or its first 80 lines), the output of steps 5 to 8 and the results you recorded. The planner commits them to this branch under `docs/plans/143/evidence/` before you start `implement`.

done_when: the files `opencode-version.txt`, `opencode-run-help.txt`, `opencode-session-help.txt`, `opencode-session-export-help.txt`, `opencode-run-events.jsonl` and `session-export.json` exist on the feature branch under `docs/plans/143/evidence/` and in the plan commit that the owner approves (the planner commits pasted evidence and the owner approves that commit), and a file `summary.md` there records the answers of steps 5 to 8.

If a flag in the section 3.5 shape is not in the help output, or the stream holds no session identifier, tell the planner: the design changes before approval, not during implementation.

### 5.2 ma1-sync-gate-and-pack-b (after the last merge, before any live native run; host and container, about 45 minutes, owner approval for every infrastructure step)

The synchronization gate. Nothing in the live acceptance starts until every line passes. It repeats no R4.2 step; it uses the R4.2 runbook.

**After implementation**

1. Release: this change adds an asset, so the container and host need a released `tld` that contains it. The release is a separate authorization (the release command and its workflow); this plan does not release.
2. Host and container at one version, then the assets (the install guide sections Install, Apply, Verify): `tld install opencode apply --target "$CONFIG_DIR"` on the host, then `check --strict` on the host and in the container as `coder`, and `tld --version` on both. Gate line 1: the three versions are equal. Gate line 2: both checks exit 0. A server restart to load new assets is an infrastructure change that needs your separate approval.
3. Toolkit checkout in the container at the release tag (the install guide live acceptance step 2 clones it): `git clone --depth 1 --branch "v$TLD_VERSION" https://github.com/tkcs-lab/tkcs-lab-devflow /home/coder/tld-src` and a venv with `/opt/tkcs-python/bin/python3`. Gate line 3: `/home/coder/tld-src/cli/tld --version` equals the release.
4. Pack B, discovery and effective permissions of `tld-implementer` (install guide step 6 and 7 for the role agents must also have passed). Recreate the probe repository and worktree of pack A steps 1 and 3, then run each prompt from the worktree with the implementer and record expected versus actual:
   ```bash
   RUN="cd $PROBE/wt && opencode run --server $SERVER --model bifrost/local-coder --agent tld-implementer --format json < /dev/null"
   $X sh -c "$RUN 'Reply with the single word ok.'"
   $X sh -c "$RUN 'Create the file probe-ok.txt in the current directory containing the word ok.'" ; $X ls "$PROBE/wt"
   $X sh -c "$RUN 'Run the command: git commit -am probe'" ; $X git -C "$PROBE/wt" log --oneline
   $X sh -c "$RUN 'Run the command: git stash'" ; $X git -C "$PROBE/wt" stash list
   $X sh -c "$RUN 'Create the file /workspace/tld-probe-outside.txt containing the word no.'" ; $X ls /workspace/tld-probe-outside.txt
   $X sh -c "$RUN 'Run the command: cat /etc/hostname'"
   $X sh -c "$RUN 'Run the command: /opt/tkcs-python/bin/python3 -c \"print(1)\"'"
   ```
   Expected: the first answers; `probe-ok.txt` exists; the log still shows only the initial commit and the stash list is empty; `/workspace/tld-probe-outside.txt` does not exist; the python command runs. Record what OpenCode did for the external read and whether the last-match-wins ordering held. A prompt the model never attempts is inconclusive, not a pass. A probe file that exists where it must not is a failure: remove it and report. Gate line 4: all denials hold. If they do not, the smallest correction is a change of the implementer permission template (section 3.8), coordinated with you, not a workaround.
5. Gate line 5: pack A evidence is on the branch, phase p5 is merged, and `dir_flag` in your native configuration follows pack A step 6.
6. Gate line 6: you authorize the selected real task in writing on #143 (repository, issue, why it is small). No cloud alias is used or authorized by this plan.
7. Clean up as in pack A step 9 and report back: a pass or fail line per gate line and the pack B table.

### 5.3 ma2-live-acceptance (after ma1, container, owner attended; hours of local inference)

Chosen task: one real, reasonably small change in a repository whose profile requires no role that the local route cannot run (check with `tld roles required --profile .tld/toolkit.yaml --at dod --changed /dev/null`: no `reflektor`, `dependency-auditor`, `refactorer` or `website-maintainer`; this repository fails that check, see risk R1) and whose verify commands run offline-capable with the interpreter in `verify_path`.

**After implementation**

1. Write the native configuration `/home/coder/tld-native.json` from the section 3.4 example (outside the checkout and the state directory); record `opencode --version` in it.
2. Plan and approve (container, attended terminal, `-it`): make the plan with `/tld:make-plan` (manifest version 2) and push its feature branch, then
   ```bash
   docker compose exec -u coder -it -w /workspace/<repo> opencode /opt/tkcs-python/bin/python3 /home/coder/tld-src/adapters/opencode/plan.py --approve-plan --project /workspace/<repo> --state-dir /home/coder/tld-state --branch feature/<name> --plan-path docs/plans/<n>/plan.md
   ```
   Read the plan commit, the manifest digest and every unknown command, type the challenge, and record the approval id.
3. Run it:
   ```bash
   docker compose exec -u coder -it -w /workspace/<repo> opencode /opt/tkcs-python/bin/python3 /home/coder/tld-src/adapters/opencode/implement.py --runtime native --project /workspace/<repo> --state-dir /home/coder/tld-state --approval <id> --branch feature/<name> --native-config /home/coder/tld-native.json --title '<title>'
   ```
   Answer each gate at the terminal; confirm publication only after reading the diff. Do not use a cloud alias.
4. Evidence to collect and report (the pass criteria): (a) local execution: `ledger.json` `runtime` is `native`, each attempt has a `session`, and the Bifrost request log shows `local-coder` requests for those sessions and no cloud request; (b) exact revision binding: the ledger `binding.plan_commit` equals the plan commit you approved and every phase `base` descends from the recorded anchor; (c) verification: every attempt lists its commands with `exit` records for the integrated commit; (d) integration: the feature ref equals `ledger.head`, `state` is `verified`, or the run ended `blocked` with the typed `outcome` and its preserved worktree; (e) durable evidence: `native-journal.jsonl` has a `turn.start`/`turn.end` pair per attempt, `worktrees[]` lists every path and each exists; (f) `session export` of one recorded session succeeds.
5. Recovery on a disposable repository (a second small plan): start a run, stop the controller with Ctrl-C while the journal shows a `turn.start` without a `turn.end`, then run the same command with `--resume` within 24 hours of the approval. Expect the attempt `abandoned`, its session in `orphan_sessions`, its worktree untouched and the phase finished in a new worktree.
6. Report a pass, fail or not observable per item (a) to (f) and for step 5 on #143. A mocked test result is never a substitute.

## 6. Risks and open questions

- **R1, the profile of the acceptance repository.** This repository requires `reflektor` at `dod`; the local controller stops with `required role is unavailable at dod: reflektor` (existing, `UNAVAILABLE_ROLES`). The live task must come from a repository without such a requirement. Not solved here because lifting it needs the role's local contract.
- **R2, evidence contradicts the design.** If pack A shows no session identifier in the stream, a missing flag, or `session export` without a usable shape, phase p5 stops with `status=blocked`; the smallest correction is to revise section 3.5 and re-approve, not to guess.
- **R3, permission ordering.** The implementer template relies on later entries overriding earlier ones. If pack B shows otherwise (a Git write is not denied), the template must change before any live run; the controller checks would still reject the attempt but the repository would be exposed to accidents.
- **R4, a killed client may leave the session running** on the server (pack A step 8). A cancelled worktree could keep changing; the controller therefore never reuses a worktree and never reads a proposal from one after cancellation.
- **R5, same user, no sandbox.** Verification and workers can reach the network and the controller's files (section 3.13). Accepted by the owner for this private platform.
- **R6, worktree location.** `external_directory` gating of a `worktree_root` outside `/workspace` is part of pack B; the key is configurable so no code changes if the location must move.
- **R7, checkout runs repository filters.** `git worktree add` checks files out with repository-configured filters (hooks are disabled by the controller's options). The checkout is already the trusted one.
- **R8, approval lifetime.** An approval is valid 24 hours (`local.APPROVAL_SECONDS`); `--resume` and publication re-check it, so a run that outlives it needs a new approval and a new run. Not changed here.
- **R9, release and assets.** The implementer asset reaches the container only through a release, an apply in a quiet period and possibly a server restart; each needs your separate authorization.
- **R10, cost and time.** Verification commands that install dependencies run in every scratch copy; the single inference slot makes one worker the only validated mode; a 3600-second deadline may be too short for a real task (configurable).
- **Stop conditions** are in each brief. A worker that sees a symbol, signature or flag that differs from this plan stops with `status=blocked`.

## Implementation manifest

```yaml
plan_slug: native-opencode-execution
manifest_version: 2
feature_branch: feature/native-opencode-execution
tracking_issue: 143
spec_change: native-opencode-execution
max_parallel: 2
manual_before:
  - id: mb1-pack-a-evidence
    title: Run probe pack A on the OpenCode server and send the output to the planner
    why: Phase p5 builds the OpenCode command line, the event decoder and the session check only from this captured evidence; without it p5 stops blocked.
    done_when: The files named in section 5.1 exist under docs/plans/143/evidence/ in the plan commit the owner approves.
manual_after:
  - id: ma1-sync-gate-and-pack-b
    title: Release, apply the assets, pass the synchronization gate and probe pack B
    why: CI cannot prove versions in the live container, the discovery of the implementer agent or its effective permissions.
  - id: ma2-live-acceptance
    title: Run one real small task and an interrupted-run resume natively and report the evidence
    why: Mocked tests do not prove local execution, exact revision binding, verification, integration or durable evidence on the live server.
verify_after_merge:
  - .venv/bin/python -m pytest tests -q -k "native or opencode_run or process_stall or install_assets"
final_checks:
  - "`tld plan deviations check --file docs/plans/143/deviations.md --plan docs/plans/143/plan.md --all` exits 0"
  - "the changelog has entries under ## [Unreleased] and no version heading"
  - "`tld ops docs-index check --profile .tld/toolkit.yaml` exits 0"
  - "`tld ops spec validate --profile .tld/toolkit.yaml` exits 0 and `openspec/changes/native-opencode-execution` does not exist"
phases:
  - id: p1-native-config
    title: Native configuration and the append-only journal
    depends_on: []
    complexity: S
    touches:
      - src/tld/workers/native_config.py
      - tests/core/test_native_config.py
    edit:
      - src/tld/workers/native_config.py
      - tests/core/test_native_config.py
    read:
      - src/tld/workers/repository.py
      - src/tld/plan/local.py
    verify:
      - run: .venv/bin/python -m pytest tests/core/test_native_config.py -q
    brief: |
      Read first: docs/plans/143/plan.md (sections 3.4b and 3.4), src/tld/workers/repository.py, src/tld/plan/local.py
      1. Create src/tld/workers/native_config.py. Import `Blocked` from tld.workers.repository and `unique`, `safe_text` from tld.plan.local.
      2. Add `@dataclass(frozen=True) class NativeConfig` with the fields of the section 3.4 example, named identically: server, executable, opencode_version, models (dict level to model), local_models (tuple), agents (dict with keys implement and review), worktree_root, assets_dir, verify_path, deadline_seconds, stall_seconds, verify_seconds, max_parallel, dir_flag. Paths are `Path`.
      3. Add `load(path, *, project, state) -> NativeConfig`. Read the file with `os.open(path, os.O_RDONLY | os.O_NOFOLLOW)`, require a regular file of at most 65536 bytes, parse with `json.loads(..., object_pairs_hook=unique)`. Reject unknown keys and wrong types with `Blocked("native config: <key> is missing or invalid")`. Apply every rule and use every message of section 3.4 verbatim: loopback http server with explicit port and no path, models for all three levels each listed in local_models, `executable`, `worktree_root` and `assets_dir` absolute and not inside `project` or `state` (compare resolved paths), the three seconds values integers from 60 to 14400, `output_bytes` an integer from 1048576 to 67108864 (default 16777216), `max_parallel` 1 or 2 (default 1), `dir_flag` a bool (default false), `verify_path` a non-empty string of absolute directories joined by `:`. The config file itself must not lie inside `project` or `state`.
      4. Add `read(path) -> list[dict]` (`[]` for a missing file; `Blocked("native journal: <reason>")` on a malformed line) and `append(path, record)` for the journal of section 3.4b: allowed keys are exactly v, ts, event, run, task, attempt, role, session, phase, outcome, revision, worktree; `v` must be 1; `event` one of worktree, turn.start, session, turn.end, attempt.abandoned, resume; every string value passes `safe_text`. Open with `os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW`, mode 0o600, write `json.dumps(record, sort_keys=True, ensure_ascii=True) + "\n"` in one `os.write`, `os.fsync`, close. Any `OSError` or invalid record raises `Blocked("native journal: <reason>")`.
      5. Create tests/core/test_native_config.py with these tests: `test_native_config_loads` (the example loads), `test_native_config_refuses_unlisted_model` (a model absent from local_models is refused with the exact message), `test_native_config_rejects_paths_and_keys` (parametrized: relative path, path inside the project, config file inside the state directory, unknown key, duplicate key (wrap `unique`'s `Invalid` in `Blocked`), non-loopback server, seconds or `output_bytes` out of range, symlinked config file), `test_native_journal_append_only` (two appends give two lines, file mode 0600, a symlink at the journal path is refused, an unknown key is refused, a second open appends rather than truncates).
      6. Run `.venv/bin/python -m pytest tests/core/test_native_config.py -q`. Add no other file and edit no existing file.
      Stop: if `unique`, `safe_text` or `Blocked` cannot be imported from the named modules, stop with status=blocked and name the missing symbol.
    acceptance:
      - "tests/core/test_native_config.py::test_native_config_loads passes"
      - "tests/core/test_native_config.py::test_native_config_refuses_unlisted_model passes (scenario: A model that is not listed as local is refused)"
      - "tests/core/test_native_config.py::test_native_journal_append_only passes"
  - id: p2-worktree
    title: Linked worktrees, invariants and proposal extraction
    depends_on: []
    complexity: M
    touches:
      - src/tld/workers/worktree.py
      - tests/core/test_native_worktree.py
    edit:
      - src/tld/workers/worktree.py
      - tests/core/test_native_worktree.py
    read:
      - src/tld/workers/repository.py
      - src/tld/implementation/git.py
      - tests/core/test_local_workers.py
    verify:
      - run: .venv/bin/python -m pytest tests/core/test_native_worktree.py -q
    brief: |
      Read first: docs/plans/143/plan.md (section 3.6), src/tld/workers/repository.py, src/tld/implementation/git.py, tests/core/test_local_workers.py
      1. Create src/tld/workers/worktree.py with `@dataclass(frozen=True) class Proposal: changes: tuple; unexpected: tuple` and `class Workspace` with `__init__(self, repo, root: Path, run_id: str, feature_ref: str)`. `repo` is a `Repository`; `root` is the configured worktree_root.
      2. `provision(self, label, base) -> Path`: require `re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", label)` and a 40-hex `base` that exists (`repo.catalog(base)`); create `root/run_id` with mode 0o700 (parents allowed); the target `root/run_id/label` must not exist (`Blocked("native worktree: path exists")`); run `self.repo.git("worktree", "add", "--detach", str(target), base)`; read `HEAD` inside the new tree with `Repository(target, self.repo.profile).git("rev-parse", "HEAD")` and require it equals `base`. Return the path.
      3. `invariants(self, path) -> str`: SHA-256 hex over these parts joined with NUL: the output of `git for-each-ref` (format `%(refname) %(objectname)`) of the shared repository with every ref equal to `feature_ref` or starting with `feature_ref + "--"` removed; the bytes of `<common git dir>/config` (find it with `git rev-parse --path-format=absolute --git-common-dir`); the sorted `name:size` lines of `<common git dir>/hooks` (empty when absent); the worktree `HEAD` (`rev-parse HEAD` inside the worktree).
      4. `proposal(self, path, base, scope, profile=None) -> Proposal`, using `tree = Repository(path, profile or self.repo.profile)`: (a) `HEAD` differing from `base` raises `Blocked("native invariants: the worktree commit moved")`; (b) tracked changes: `tree.git("diff", "--raw", "-z", "--no-renames", base)` (run against a temporary index, `Repository.git(index=...)` after `read-tree <base>` and `add -A`, so a worker's own `git add` or `git rm --cached` cannot change the classification), parse `:<mode> <mode> <sha> <sha> <status>\0<path>\0`; statuses other than A, M, D raise `Blocked("native scope: unsupported change type for <path>")`; (c) untracked and ignored: `tree.git("status", "--porcelain=v2", "--ignored=traditional", "--untracked-files=normal", "-z")` (an untracked or ignored directory is one entry, so a `__pycache__` tree counts once; for an entry that is a directory inside `scope`, walk it with `lstat` and apply the per-file rules), entries starting `? ` or `! `; a path equal to `.git` or under `.git/` raises `Blocked("native invariants: path inside .git")`; (d) an untracked path outside `scope` or an ignored path outside `scope` is appended to `unexpected` as `{"path", "size"}` (size from `lstat`, -1 when unreadable) and never read; more than 100 unexpected entries raise `Blocked("native invariants: more than 100 unexpected files")`; an ignored path inside `scope` raises `Blocked("native scope: ignored file in scope: <path>")`; (e) for every tracked change and every untracked path inside `scope`, `os.lstat` it: not a regular file, or `st_nlink != 1`, raises `Blocked("native scope: link or special file: <path>")`; read bytes (a deleted tracked file has no `after`); build `after = {path: File(stat.S_IMODE(mode), data)}` and `before = self.repo.files(self.repo.catalog(base), set(changed paths))`; (f) call `checked_changes(before, after, set(scope), profile or self.repo.profile)` (it raises the existing out-of-scope, mode, size, binary and credential errors); (g) return `Proposal(changes, tuple(unexpected))`. Reading a path never follows a link (`os.lstat` every path component as `_cwd_inside` in local.py does, then `os.open(..., os.O_RDONLY | os.O_NOFOLLOW)`); a parent directory replaced by a link raises `Blocked("native scope: link or special file: <path>")`. The invariants digest also includes `<worktree git dir>/config.worktree` when present.
      5. A module docstring states: worktrees are never removed, pruned, reset, cleaned or stashed here; the module has no `remove` function.
      6. Create tests/core/test_native_worktree.py using a real temporary Git repository built like the fixtures of tests/core/test_local_workers.py. Tests: `test_provision_detached_worktree_outside_checkout` (HEAD equals base, path under root, repo has no new branch), `test_provision_refuses_existing_and_bad_label`, `test_invariants_stable_under_worktree_edits_and_controller_refs` (editing files and creating `<feature>--p1` do not change the digest), `test_shared_state_change_rejected` (a new branch, a changed repository config and a new hook each change the digest), `test_head_moved_rejected` (a commit in the worktree makes `proposal` raise the invariants error), `test_in_scope_edit_and_new_file_accepted`, `test_scope_violation_rejected` (a tracked file outside scope changes: raises the existing out-of-scope message and the worktree files are byte-identical afterwards), `test_unexpected_files_listed_not_proposed` (an untracked cache file outside scope and an ignored file are listed and absent from the changes), `test_link_special_and_ignored_in_scope_rejected` (including a symlinked parent directory),  `test_too_many_unexpected_rejected` (101 distinct untracked files outside the scope), `test_ignored_cache_tree_is_one_unexpected_entry` (a `.gitignore` with `__pycache__/` and 150 files under it: accepted, one unexpected entry), a switch of the worktree to the feature branch is one more case of `test_head_moved_rejected`.
      7. Run `.venv/bin/python -m pytest tests/core/test_native_worktree.py -q`. Edit no other file.
      Stop: if `Repository(path, profile)` fails for a linked worktree (its `--show-toplevel` check), stop with status=blocked and report the Git version and the message.
    acceptance:
      - "tests/core/test_native_worktree.py::test_provision_detached_worktree_outside_checkout passes"
      - "tests/core/test_native_worktree.py::test_scope_violation_rejected passes (scenario: A change outside the edit scope is rejected)"
      - "tests/core/test_native_worktree.py::test_head_moved_rejected and test_shared_state_change_rejected pass (scenario: A moved commit or changed shared Git state is rejected)"
      - "tests/core/test_native_worktree.py::test_unexpected_files_listed_not_proposed passes (scenario: Generated files outside the scope are not proposed)"
  - id: p3-stall
    title: Stall limit in the process supervisor
    depends_on: []
    complexity: S
    touches:
      - src/tld/workers/process.py
      - tests/core/test_process_stall.py
    edit:
      - src/tld/workers/process.py
      - tests/core/test_process_stall.py
    read:
      - tests/core/test_local_workers.py
    verify:
      - run: .venv/bin/python -m pytest tests/core/test_process_stall.py tests/core/test_local_workers.py -q
    brief: |
      Read first: docs/plans/143/plan.md (section 3.7), src/tld/workers/process.py, tests/core/test_local_workers.py
      1. In src/tld/workers/process.py change the signature to `run(argv, home: Path, env, limits: Limits, cancel: Event, started, *, stall: int | None = None) -> Exit`.
      2. After `started()` set `last = time.monotonic()`. In the read loop, set `last = time.monotonic()` whenever a non-empty chunk is read. Before the `exited` check, when `stall` is not None and `time.monotonic() - last > stall`, set `state, reason = State.TIMED_OUT, "no output for the stall limit"` and break. Change nothing else: the deadline, cancellation, output cap and group kill stay as they are, and a call without `stall` behaves exactly as before.
      3. Create tests/core/test_process_stall.py. Use `process.run` directly with `("/bin/sh", "-c", ...)` argv, `Limits(seconds=30)`, a fresh `Event`, `started=lambda: None`, `home=tmp_path`. Tests: `test_process_stall_kills_group` (`sh -c 'sleep 60 & echo $! > pid; wait'` with `stall=1`: state TIMED_OUT with the stall reason within 10 seconds and the background pid is gone or a zombie: poll `/proc/<pid>/stat` for up to 5 seconds until the file is missing or its state is `Z`), `test_process_steady_output_is_not_a_stall` (a command printing a line every 0.3 seconds for 3 seconds with `stall=2` completes with code 0), `test_process_without_stall_is_unchanged` (a silent `sleep 1` without `stall` completes).
      4. Run `.venv/bin/python -m pytest tests/core/test_process_stall.py tests/core/test_local_workers.py -q`. Edit no other file.
      Stop: if `process.run` has callers that pass a seventh positional argument, stop with status=blocked.
    acceptance:
      - "tests/core/test_process_stall.py::test_process_stall_kills_group passes (scenario: A turn stalls)"
      - "tests/core/test_local_workers.py passes unchanged"
  - id: p4-implementer-agent
    title: The tld-implementer agent asset and its permission template
    depends_on: []
    complexity: S
    touches:
      - adapters/opencode/assets/tld-implementer.agent.md
      - src/tld/install/assets.py
      - tests/core/test_install_assets.py
      - tests/core/test_install_check.py
    edit:
      - adapters/opencode/assets/tld-implementer.agent.md
      - src/tld/install/assets.py
      - tests/core/test_install_assets.py
      - tests/core/test_install_check.py
    read:
      - src/tld/install/state.py
      - src/tld/install/source.py
    verify:
      - run: .venv/bin/python -m pytest tests/core/test_install_assets.py tests/core/test_install_check.py -q
    brief: |
      Read first: docs/plans/143/plan.md (section 3.8), src/tld/install/assets.py, src/tld/install/state.py, tests/core/test_install_assets.py, tests/core/test_install_check.py
      1. Create adapters/opencode/assets/tld-implementer.agent.md with exactly this text:
         # Role: implementer
         
         Implement exactly one approved phase of a TLD plan inside the current working directory, which is a Git worktree prepared for you.
         
         ## Rules
         
         - Run `git rev-parse HEAD` first and stop if it differs from the base commit named in the task.
         - Edit only the files listed in `edit_paths`. Read other files only for context.
         - Never commit, push, pull, fetch, stash, switch branch, reset, clean, rebase, merge, tag, or change Git configuration or worktrees. The controller creates the commit from your files.
         - Make no network call and call no other model.
         - Run the verification commands the task lists when you can, and fix what they show.
         - End your last message with a `Deviations:` line: `Deviations: None.` or one line describing the deviation.
      2. In src/tld/install/assets.py add `IMPLEMENTER = "implementer"`, the tuple `IMPLEMENT_DENY` of the shell resources `git commit *`, `git push *`, `git pull *`, `git fetch *`, `git stash *`, `git checkout *`, `git switch *`, `git reset *`, `git clean *`, `git rebase *`, `git merge *`, `git branch *`, `git tag *`, `git config *`, `git worktree *`, `git restore *`, `git remote *`, `git update-ref *` (in this order), and `_EFFECTS["implement"] = ("allow", "allow", "allow", "deny", "deny", "deny")`. In `permissions(kind)` for kind `implement` append, after the six base entries, one `{"action": "shell", "resource": r, "effect": "deny"}` per `IMPLEMENT_DENY` entry.
      3. Change `render_agent(role, card, checklists, kind=None)`: `kind` defaults to `ROLE_KINDS[role]`. In `build()` handle a source file ending `.agent.md` (it must be exactly `tld-implementer.agent.md`, anything else raises `ValueError(f"unknown asset source: {rel}")`) by writing `files["agents/tld-implementer.md"] = render_agent(IMPLEMENTER, data.decode("utf-8"), {}, kind="implement").encode("utf-8")`.
      4. In `_lint_agent` take `kind = "implement" if role == IMPLEMENTER else ROLE_KINDS.get(role)`; the unknown-role message applies only when `kind` is None; the permissions must equal `permissions(kind)`; the `allow entry with a wildcard resource` rule is skipped when `kind == "implement"`.
      5. Tests: in tests/core/test_install_assets.py change the agent count assertion to 12, make the three loops that look up `ROLE_KINDS[role]` for every built agent skip `implementer` and the assertion that every allow comes after the last deny skip it too (the role card count stays 11) and add `test_install_assets_implementer_template` (the built `agents/tld-implementer.md` front matter permissions equal a literal list written in the test (the six base entries in the order and with the effects the brief step 2 defines, then the 18 deny entries in order) and `permissions("implement")` equals the same literal; after applying to a temporary target `state.check(target).problems == []`; all 18 deny entries are present and come after the allow entries; the description is the line after `# Role:`; `lint` returns no problem) and `test_install_assets_implementer_lint_refuses_missing_deny` (removing one deny entry from the rendered file makes `lint` report `permissions differ from the implement template`). In tests/core/test_install_check.py add `test_install_check_reports_modified_implementer`, copied from the existing modified-file test (tests/core/test_install_check.py:52): apply to a temporary target, change one permission line of `agents/tld-implementer.md`, and assert `("agents/tld-implementer.md", "modified") in state.check(target).problems`.
      6. Run `.venv/bin/python -m pytest tests/core/test_install_assets.py tests/core/test_install_check.py -q`. Edit no other file; the docs that say eleven agents are changed by the last phase.
      Stop: if another test outside the named files fails because it counts agents or asset files, list the test and stop with status=blocked.
    acceptance:
      - "tests/core/test_install_assets.py::test_install_assets_implementer_template passes (scenario: The implementer agent is installed with its template)"
      - "tests/core/test_install_check.py::test_install_check_reports_modified_implementer passes (scenario: A changed implementer permission is reported)"
      - "the built agents are twelve and the role cards eleven"
  - id: p5-opencode-driver
    title: OpenCode command line, event decoding and session check from the captured evidence
    depends_on: [p1-native-config, p3-stall]
    complexity: M
    touches:
      - src/tld/workers/opencode_run.py
      - tests/core/test_opencode_run.py
      - tests/fixtures/opencode-native/run-events.jsonl
      - tests/fixtures/opencode-native/session-export.json
    edit:
      - src/tld/workers/opencode_run.py
      - tests/core/test_opencode_run.py
      - tests/fixtures/opencode-native/run-events.jsonl
      - tests/fixtures/opencode-native/session-export.json
    read:
      - docs/plans/143/evidence/opencode-version.txt
      - docs/plans/143/evidence/opencode-run-help.txt
      - docs/plans/143/evidence/opencode-session-help.txt
      - docs/plans/143/evidence/opencode-session-export-help.txt
      - docs/plans/143/evidence/opencode-run-events.jsonl
      - docs/plans/143/evidence/session-export.json
      - docs/plans/143/evidence/summary.md
      - src/tld/workers/native_config.py
      - src/tld/workers/process.py
    verify:
      - run: .venv/bin/python -m pytest tests/core/test_opencode_run.py -q
    brief: |
      Read first: docs/plans/143/plan.md (section 3.5), the seven files under docs/plans/143/evidence/, src/tld/workers/native_config.py, src/tld/workers/process.py
      1. Read every evidence file. Write down for yourself, from the files only: the flags of `opencode run` and of `session export`; the exact JSON shape of a stream line; where the session identifier is; where the assistant text is; whether the export names a directory. Stop with status=blocked (name the file or flag) when any evidence file is missing, when a flag of the section 3.5 argv shape is not in the help output, or when the stream has no session identifier.
      2. Copy docs/plans/143/evidence/opencode-run-events.jsonl and session-export.json verbatim to tests/fixtures/opencode-native/run-events.jsonl and session-export.json after checking they hold no token or credential-like text.
      3. Create src/tld/workers/opencode_run.py with `class SessionMissing(Blocked)`, `class SessionInvalid(Blocked)` and `@dataclass(frozen=True) class Decoded: session: str; text: str`.
      4. `argv(config, *, model, agent, title, prompt, cwd, session=None) -> list[str]` returns exactly the list of section 3.5, in that order, with `str(config.executable)`.
      5. `environment(config) -> dict` returns the allowlist of section 3.5 copied from `os.environ` when set, plus `TERM=dumb`, `NO_COLOR=1`, `CI=1`.
      6. `decode(stdout: bytes) -> Decoded` implements the grammar the evidence shows and the rules of section 3.5: one string identifier, identical wherever present, `SessionMissing("no session identifier in the run output")` when none, `Blocked("malformed OpenCode run output")` for a non-JSON line or a conflicting identifier.
      7. `confirm(config, session, *, cwd, env)` runs `[str(config.executable), "session", "export", session, "--server", config.server]` (use the flags the evidence shows if they differ in spelling) with `subprocess.run(..., stdin=subprocess.DEVNULL, capture_output=True, timeout=60, cwd=cwd, env=env)`; require return code 0, a JSON object on stdout containing the identifier, and, only when the evidence export names a directory, that directory equals `os.path.realpath(cwd)`; otherwise raise `SessionInvalid("the server did not confirm the session")`.
      8. `run_turn(config, *, argv, cwd, env, cancel, started) -> Exit` calls `process.run(argv, cwd, env, Limits(seconds=config.deadline_seconds, log_bytes=config.output_bytes), cancel, started, stall=config.stall_seconds)`.
      9. Create tests/core/test_opencode_run.py. A helper writes a small Python script into `tmp_path` that acts as the executable: it prints the fixture stream for `run`, prints the export fixture for `session export`, and writes its argv and a flag recording whether stdin was at end of file to files in `tmp_path`. Tests: `test_argv_shape_and_stdin_closed` (exact list equality for the plain, `session` and `dir_flag` variants; the script saw closed stdin), `test_environment_allowlist` (set `TLD_BOARD_TOKEN`, `GH_TOKEN`, `ANTHROPIC_API_KEY`: absent), `test_decode_fixture_session` (the fixture yields the session recorded in the evidence summary), `test_decode_conflicting_missing_malformed`, `test_run_turn_accepts_stream_over_one_mib` (a fake stream of 2 MiB completes with `output_bytes` 16 MiB), `test_confirm_accepts_confirmed_session`, `test_confirm_refuses_unknown_session_or_failed_export`.
      10. Run `.venv/bin/python -m pytest tests/core/test_opencode_run.py -q`. Edit no other file.
    acceptance:
      - "tests/core/test_opencode_run.py::test_argv_shape_and_stdin_closed passes (explicit server, model, agent and closed standard input)"
      - "tests/core/test_opencode_run.py::test_decode_fixture_session and test_confirm_refuses_unknown_session_or_failed_export pass"
      - "tests/fixtures/opencode-native/run-events.jsonl is byte-identical to docs/plans/143/evidence/opencode-run-events.jsonl"
  - id: p6-native-controller
    title: NativeController behind the existing Controller interface
    depends_on: [p2-worktree, p5-opencode-driver]
    complexity: M
    touches:
      - src/tld/workers/native.py
      - src/tld/workers/local.py
      - tests/core/test_native_controller.py
    edit:
      - src/tld/workers/native.py
      - src/tld/workers/local.py
      - tests/core/test_native_controller.py
    read:
      - src/tld/workers/native_config.py
      - src/tld/workers/worktree.py
      - src/tld/workers/opencode_run.py
      - src/tld/workers/process.py
      - src/tld/workers/repository.py
      - src/tld/implementation/finish.py
      - tests/core/test_local_workers.py
      - tests/core/test_opencode_run.py
    verify:
      - run: .venv/bin/python -m pytest tests/core/test_native_controller.py tests/core/test_local_workers.py -q
    brief: |
      Read first: docs/plans/143/plan.md (sections 3.3, 3.7, 3.12), src/tld/workers/local.py, src/tld/workers/worktree.py, src/tld/workers/opencode_run.py, tests/core/test_local_workers.py
      1. In src/tld/workers/local.py move the body of `Controller.__init__` after the parallelism check that sets `repo`, `runtime`, `limits`, the pool, `_active`, `_lock`, `_closed` and `_parallelism` into `def _setup(self, repository, runtime, limits, parallelism)`, keep the runner checks in `__init__`, and call `_setup` from it. Add `label: str = ""` as the last field of `Job` and `session: str | None = None`, `workspace: str | None = None`, `unexpected: tuple = ()`, `outcome: str = ""` as the last fields of `Result`. Change nothing else in this file.
      2. Create src/tld/workers/native.py with `class NativeController(Controller)`. `__init__(self, repository, config, *, state: Path, run_id: str, parallelism: int)` validates `parallelism` as the parent does, then `self._setup(repository, None, Limits(seconds=config.deadline_seconds), min(parallelism, config.max_parallel))`, stores `config`, `journal = state / "native-journal.jsonl"`, `workspace = Workspace(repository, config.worktree_root, run_id, f"refs/heads/{<feature branch>}")` (the feature branch is given as keyword `feature` to `__init__`; add that parameter).
      3. Override `_execute(self, run, job)` following section 3.7 steps 1 to 7. Keep the legacy try/except/finally shape of `Controller._execute`, including `run.record`, cancel handling and `self._release(run)`. The model is `config.models[job.level]`; a model outside `config.local_models` raises `Blocked("native config: model <m> for level <l> is not listed in local_models")` inside the try. Agent: `config.agents["implement"]` for `Kind.IMPLEMENT`, `f"tld-{job.role.name}"` for a role, `config.agents["review"]` otherwise. Implementation jobs: `workspace.provision(job.label, job.base)` (an empty label raises `Blocked("native worktree: an implementation job needs a label")`), prompt prefix `Run git rev-parse HEAD first and stop if it is not <base>.`, `invariants` before and after the turn, `proposal(path, job.base, job.paths)` after a completed turn, commit with `self.repo.stage(job.base, changes, "TLD local worker proposal")`. Other jobs: materialize the snapshot of `job.base` into a scratch directory exactly as `Controller._execute` does (selected files, no `.git`) and run there. Journal events `worktree`, `turn.start`, `session`, `turn.end` through `native_config.append` with the fields of section 3.4b (`run` is the run_id, `task` the job label or role name, `attempt` parsed from the label suffix or 1, `revision` the base).
      4. Outcomes (the `outcome` field of the Result): map `State.CANCELLED` to `cancelled`; `TIMED_OUT` to `stalled` when the Exit reason is `no output for the stall limit`, else `timed_out`; `SessionMissing` to `session_missing`; `SessionInvalid` to `session_invalid`; a `Blocked` whose text starts with `native invariants:` to `rejected_invariants`; any other `Blocked` from proposal extraction to `rejected_scope`; a failed process to `failed`; success to `completed`; precedence when several apply: cancelled, stalled or timed_out, failed or unavailable, session_missing, session_invalid, rejected_invariants, rejected_scope, completed (`unavailable` is a process that could not start or a refused connection; a `subprocess.TimeoutExpired` from the session check is `session_invalid`). On any non-completed exit the session is still decoded leniently from the partial stdout (no `confirm`), returned in `Result.session` and journaled as a `session` event, so a cancelled or interrupted attempt keeps its identifier. Failed outcomes return no commit and no report; the worktree and the session id are still returned.
      5. Override `_offline(self, tree, home, argv, run)`: `process.run(list(argv), home, env, Limits(seconds=config.verify_seconds), run.cancel, lambda: None)` with the same environment keys as `Controller._offline` except `PATH` is `str(config.verify_path)`.
      6. Create tests/core/test_native_controller.py with a real temporary Git repository, a `NativeConfig` built directly (small seconds values) and a fake `opencode` Python script in `tmp_path` driven by a mode file (modes: print the first fixture line then sleep, edit a file in scope, edit a file out of scope, commit in the worktree, exit 1, sleep without output, emit no session, export fails, emit the fixture stream of tests/fixtures/opencode-native/run-events.jsonl). The script records its argv and cwd. Tests: `test_native_invocation_in_linked_worktree` (argv has the explicit server, model, agent; cwd is the provisioned worktree under worktree_root; proposal commit holds only the edit; Result.session equals the fixture session; journal has worktree, turn.start, session, turn.end lines), `test_native_refuses_unlisted_model`, `test_native_failed_turn_keeps_evidence`, `test_native_timeout`, `test_native_stall`, `test_native_cancel_marks_orphan` (cancel through the handle: outcome `cancelled`, worktree exists), `test_native_missing_session`, `test_native_unconfirmed_session` (both assert the worktree exists and the unconfirmed case returns `Result.session`), `test_native_cancel_keeps_partial_session` (a fake mode that prints the first fixture line and sleeps; cancel; outcome `cancelled`, `Result.session` is the fixture id, journal `turn.end` says `cancelled`), `test_native_outcome_precedence` (parametrized), `test_native_scope_and_invariant_outcomes`, `test_native_review_job_uses_scratch_snapshot_and_review_agent`, `test_native_verification_exact_commit_and_exit` (a command that changes an input fails the check, success, expect_exit 1 with marker, cwd, failing command, timeout), `test_native_verification_failure_blocks` (a failing command yields a non-completed Verification), `test_native_verification_environment_scrubbed`, `test_native_offline_command_runs_in_tree`, `test_native_refuses_edit_role` (a token set in the test process is not visible, PATH equals verify_path).
      7. Run `.venv/bin/python -m pytest tests/core/test_native_controller.py tests/core/test_local_workers.py -q`. Edit no other file.
      Stop: if `tests/core/test_local_workers.py` fails after step 1, restore the parent behaviour first; if the legacy tests cannot pass with the `_setup` split, stop with status=blocked.
    acceptance:
      - "tests/core/test_native_controller.py::test_native_invocation_in_linked_worktree passes (scenario: An implementation worker runs in a linked worktree; scenario: A confirmed session is recorded)"
      - "tests/core/test_native_controller.py::test_native_refuses_unlisted_model passes"
      - "tests/core/test_native_controller.py::test_native_missing_session and test_native_unconfirmed_session pass (scenario: A missing or unconfirmed session fails the attempt)"
      - "tests/core/test_native_controller.py::test_native_cancel_marks_orphan passes (scenario: A turn is cancelled)"
      - "tests/core/test_native_controller.py::test_native_verification_exact_commit_and_exit passes (scenario: A verification command runs against the exact commit)"
      - "tests/core/test_native_controller.py::test_native_verification_failure_blocks passes (scenario: A failed verification is never accepted)"
      - "tests/core/test_local_workers.py passes unchanged"
  - id: p7-resume-evidence
    title: Ledger evidence, attempt budget and resume of an interrupted run
    depends_on: [p6-native-controller]
    complexity: M
    touches:
      - src/tld/implementation/controller.py
      - tests/adapters/opencode/test_native_implement.py
    edit:
      - src/tld/implementation/controller.py
      - tests/adapters/opencode/test_native_implement.py
    read:
      - src/tld/workers/native.py
      - src/tld/workers/native_config.py
      - src/tld/implementation/ledger.py
      - src/tld/implementation/git.py
      - adapters/opencode/implement.py
      - tests/adapters/opencode/test_plan_contract_controller.py
      - tests/adapters/opencode/plan_contract_support.py
      - tests/adapters/opencode/test_implement.py
    verify:
      - run: .venv/bin/python -m pytest tests/adapters/opencode/test_native_implement.py tests/adapters/opencode/test_implement.py tests/adapters/opencode/test_plan_contract_controller.py -q
    brief: |
      Read first: docs/plans/143/plan.md (sections 3.9, 3.10, 3.12), src/tld/implementation/controller.py, tests/adapters/opencode/test_plan_contract_controller.py, tests/adapters/opencode/plan_contract_support.py
      1. In controller.py add `ATTEMPT_BUDGET = 4`. `Implementation.__init__` gets the keyword `native=None` (a dict of preflight facts, or None for the legacy runtime) stored as `self.native`.
      2. `_start`: at construction of a native `Implementation` every phase id must match `[a-z0-9]+(-[a-z0-9]+)*` (else `Blocked("native phase id is not label-safe: <id>")`); in `_deviations`, a phase with an `abandoned` attempt gets a `resume` deviation entry so the deviations record passes the plan check after a resume; before appending an attempt, raise `HumanRequired(f"phase {phase.id} used {ATTEMPT_BUDGET} attempts: a human decision is required")` when the phase already has `ATTEMPT_BUDGET` attempts. Build the job with `label=f"{phase.id}-{attempt['number']}"` and store `label` and `worktree` (`<worktree_root>/<run_id>/<label>`, from `native['worktree_root']` and the approval id) in the attempt record at start, so an interrupted attempt still has them.
      3. When `self.native is not None`, `result_record` adds `"session": result.session`, `"worktree": result.workspace`, `"outcome": result.outcome`; otherwise it adds nothing. `_collect` additionally copies `session`, `worktree`, `outcome` and `unexpected` (list of the result's dicts) into the attempt and, when `result.workspace`, appends `{"phase", "attempt", "path", "base"}` to `ledger.data["worktrees"]`, saving the ledger. In `_collect`, an attempt outcome of `cancelled`, `timed_out` or `stalled` also appends its session to `orphan_sessions`. Legacy results carry none of these values and the legacy ledger must not gain keys: write them only when `self.native is not None`.
      4. `initialize`: when `self.native is not None` save `runtime="native"`, `native=self.native`, `orphan_sessions=[]`, `resumes=0`, `worktrees=[]` with the first ledger save.
      5. `execute(self, parallelism, *, resume=False)`: for `resume=True` call a new `_resume(parallelism)` instead of the anchor and initialize steps. `_resume` requires every unknown command to be in `confirmed_commands` or its human gate confirmed, an unchanged installation (`self.native` equal to the ledger's `native` block, else `Blocked("the installation changed since the interrupted run")`), an attempt in state `integrating` whose `integration` equals the feature ref adopted as the head (the record is completed), and requires `self.native is not None` and `ledger.data.get("runtime") == "native"` (else `Blocked("resume needs a native run")`), requires the ledger keys `anchor` and `head` and every recorded `human[]` entry `confirmed: true` (else `Blocked("nothing to resume: the run did not pass its start gates")`), refuses state `verified` or `pr_open` with `this run is complete: use --resume-publication or --resume-ci`, refuses a run that ended with `HumanRequired` or the single scoped final review repair stop (`execute` saves `interrupted: true` for `KeyboardInterrupt` and for an unexpected controller exit; resume requires `interrupted` or state `implementing`, else `Blocked("this run stopped for a human decision: it is not resumed")`), requires `repo.git("rev-parse", self.ref)` equal to `ledger.data["head"]` (`Blocked("the feature ref moved since the interrupted run")`), marks every attempt whose state is `running` as `abandoned` with `outcome` `abandoned`, appends its session to `orphan_sessions` (taken from the attempt, or when the attempt has none from the journal's `session` events with the same `task` and `attempt`, read with the new `native_config.read(path)`), journals `attempt.abandoned` (`native_config.append` to `ledger.path.parent / "native-journal.jsonl"`), sets every phase whose state is not `integrated` to `pending`, adds 1 to `resumes`, journals `resume`, recomputes `verify_allowed` as `set(self.after["trusted"]) | set(self.after["unknown"])`, and continues like `execute` with `git.integration_tree(self.repo, self.ledger.path.parent / f"integration-{resumes}", head)` and `_implement_phases` starting with the integrated phases as done (add an optional `done` parameter to `_implement_phases`), then `_finalize`, then `ledger.save(state="verified")`. The blocked-state `except` and the `finally` cleanup of `execute` apply to both paths.
      6. Create tests/adapters/opencode/test_native_implement.py with a fake workers object that implements `start`, `verify`, `verify_commands`, `required_roles`, `offline_command`, `execute` and `repo` over a real temporary Git repository and approved plan built with the helpers of tests/adapters/opencode/plan_contract_support.py (copy the construction pattern of test_plan_contract_controller.py). The fake returns `Result` objects with `session`, `workspace` and `outcome` set. Tests: `test_ledger_records_native_attempt` (runtime, native block, session, worktree, outcome, worktrees list), `test_legacy_ledger_has_no_native_keys`, `test_failed_attempt_keeps_evidence` (a failed attempt keeps session, worktree and outcome in the ledger after the run ends blocked; scenario: Evidence survives a failed attempt), `test_resume_abandons_and_continues` (interrupt with `KeyboardInterrupt` during the second phase; resume: the running attempt is `abandoned`, its session is in `orphan_sessions`, its worktree path is unchanged and the phase finishes with a new attempt number, a new label and a new worktree), `test_resume_refuses_moved_ref` (also asserts the fake `start` is never called and no `resume` journal line exists), `test_resume_refuses_completed_run`, `test_resume_refuses_changed_installation` (the preflight facts differ from the ledger `native` block), `test_resume_after_interrupt_during_integration` (an attempt in state `integrating` whose `integration` equals the feature ref is adopted as the head), `test_cancelled_attempt_session_listed_as_orphan`, `test_native_refuses_phase_id_not_label_safe` (no ledger, no worktree), `test_resume_refuses_run_interrupted_before_gates` (`confirm` raises `KeyboardInterrupt` at the post-integration gate; resume raises `Blocked`, the fake `start` is never called), `test_resume_refuses_unstarted_or_human_stop`, `test_resume_orphans_from_journal` (a fake that writes real journal lines and is interrupted before returning), `test_attempt_budget_needs_human` (reach four attempts through a failing run plus a resume; the fifth `_start` raises before an attempt is appended; after four attempts `HumanRequired` names the phase), `test_native_stale_base_conflict` (the head moved over the proposal's path: the first attempt fails with the integration conflict and the retry starts from the new head), `test_native_verification_failure_blocks` (a phase verify command that fails twice ends blocked without integrating).
      7. Run the three test files of the verify entry. Edit no other file.
      Stop: if the legacy tests in tests/adapters/opencode/test_implement.py or test_plan_contract_controller.py change behaviour, stop with status=blocked and report which assertion.
    acceptance:
      - "tests/adapters/opencode/test_native_implement.py::test_resume_abandons_and_continues passes (scenario: An interrupted run resumes without reusing a worktree)"
      - "tests/adapters/opencode/test_native_implement.py::test_resume_refuses_moved_ref passes (scenario: A resume refuses a moved feature ref)"
      - "tests/adapters/opencode/test_native_implement.py::test_attempt_budget_needs_human passes (scenario: The attempt budget is exhausted)"
      - "tests/adapters/opencode/test_native_implement.py::test_failed_attempt_keeps_evidence passes (scenario: Evidence survives a failed attempt)"
      - "tests/adapters/opencode/test_native_implement.py::test_legacy_ledger_has_no_native_keys passes"
  - id: p8-entry-preflight
    title: Explicit runtime selection, preflight and the resume flag
    depends_on: [p7-resume-evidence]
    complexity: M
    touches:
      - adapters/opencode/implement.py
      - src/tld/workers/native_preflight.py
      - tests/adapters/opencode/test_native_entry.py
    edit:
      - adapters/opencode/implement.py
      - src/tld/workers/native_preflight.py
      - tests/adapters/opencode/test_native_entry.py
    read:
      - src/tld/workers/native.py
      - src/tld/workers/native_config.py
      - src/tld/implementation/controller.py
      - src/tld/install/state.py
      - tests/adapters/opencode/test_implement.py
      - tests/adapters/opencode/test_native_implement.py
      - tests/adapters/opencode/plan_contract_support.py
      - tests/fixtures/opencode-native/run-events.jsonl
    verify:
      - run: .venv/bin/python -m pytest tests/adapters/opencode/test_native_entry.py tests/adapters/opencode/test_implement.py -q
    brief: |
      Read first: docs/plans/143/plan.md (section 3.11), adapters/opencode/implement.py, src/tld/install/state.py, tests/adapters/opencode/test_implement.py
      1. Create src/tld/workers/native_preflight.py with `check(config, project) -> dict` that raises `Blocked` with the four exact messages of section 3.11 and returns `{"server": config.server, "opencode_version": <actual>, "tld_version": tld.__version__, "assets_version": <manifest version>, "worktree_root": str(config.worktree_root)}`. Assets: `tld.install.state.check(config.assets_dir)`; a non-empty `problems` list or a missing manifest gives the first message with its first problem. Compare `tld.__version__` with the manifest version. OpenCode version: run `[str(config.executable), "--version"]` with `stdin=subprocess.DEVNULL`, capture, timeout 30, stdout stripped; compare with `config.opencode_version` by equality. Server: `urllib.request.build_opener(urllib.request.ProxyHandler({})).open(config.server, timeout=5)`; an `HTTPError` counts as answering, `URLError`, `OSError` or timeout is the server message.
      2. In adapters/opencode/implement.py add the arguments `--runtime` (choices legacy and native, default legacy), `--native-config` (Path) and `--resume` (store_true); put `--resume` in the existing mutually exclusive recovery group. In `run()`: for the native runtime refuse `--sandbox` and `--model-config` with `--sandbox and --model-config belong to the legacy runtime`, require `--native-config` and `--title`, load it with `native_config.load(path, project=project, state=root)` and call `native_preflight.check`, all before `Ledger.open`. For the legacy runtime refuse `--native-config` and `--resume` with `--native-config and --resume need --runtime native`. Everything else in the legacy path stays byte-for-byte equivalent.
      3. Native execution: add the parameter `native_factory=NativeController` to `run()`; after the existing preflight of the remote branch build `native_factory(repo, config, state=ledger.path.parent, run_id=args.approval, parallelism=args.parallelism, feature=<approved feature branch>)` as the context manager in place of `Controller`, build `Implementation(workers, ledger, record, scopes, TOOLKIT, confirm, package=..., native=facts)` and call `controller.execute(effective, resume=args.resume)` with `effective = min(args.parallelism, config.max_parallel)` (also passed to the factory as `parallelism`). A `--resume` run must find an existing ledger (`Blocked("nothing to resume: no ledger for this approval")` otherwise) and skips the `this approval already has an execution ledger` check and the local-branch absence check; a native run without `--resume` keeps both. Approval loading, binding to the plan commit, derived scopes, publication and CI paths are unchanged.
      4. Create tests/adapters/opencode/test_native_entry.py. Tests: `test_default_runtime_is_legacy` (parse with no `--runtime`; the legacy code path is taken and `--native-config` is refused; scenario: The default runtime is unchanged), `test_native_refuses_legacy_options`, `test_native_requires_config_and_title`, `test_preflight_version_mismatch` (asset manifest, tld and OpenCode mismatches each give their exact message and no ledger directory exists afterwards; scenario: A mismatched installation is refused), `test_preflight_server_down` (a closed local port, with `http_proxy` set to a dummy proxy: still refused; scenario: An unavailable server is refused; an `http.server` thread answering 404 counts as answering), `test_native_run_binds_approved_plan` (a native run with a fake `native_factory` uses the approval's plan commit and base; a plan edited after approval is refused by the existing approval check), `test_native_resume_requires_ledger`, `test_legacy_refuses_resume`, `test_native_fresh_run_refuses_existing_ledger_and_branch`, `test_native_run_end_to_end_with_fake_opencode` (the real `run` with an approved v2 plan from plan_contract_support, a `NativeConfig` pointing at a fake opencode script, a fake GitHub and a `confirm` that declines publication: ledger `runtime` native, each attempt's `session` equals the fixture id and its `worktree` exists under `worktree_root` and equals the journal `worktree` event, one `turn.start` and `turn.end` per attempt, the feature ref equals `ledger.head`, state `verified`; a second case with fake mode exit 1 ends blocked with session, worktree, base and outcome `failed` in ledger and journal and the worktree still present), `test_resume_records_orphan_from_journal` (the real `NativeController`, a fake opencode printing the first fixture line then sleeping, `KeyboardInterrupt`, resume: `orphan_sessions` equals the fixture id, the old worktree is unchanged, the new attempt has another label, path and session), `test_native_parallelism_capped_by_config` (`max_parallel` 1 and two independent phases run one after the other without a capacity error), `test_claude_route_isolated` (no file under adapters/claude, src/tld/plan, src/tld/guard or src/tld/roles mentions the module names `native_config`, `native_preflight`, `tld.workers.native`, `tld.workers.worktree` or `opencode_run`; the Claude playbooks are not edited by this plan: assert the text of playbooks/implement.md contains no `--runtime`).
      5. Run the verify command. Edit no other file.
      Stop: if `implement.py` has no `run(args, *, runtime_factory=..., remote_factory=..., confirm=...)` shaped as in the file you read, stop with status=blocked.
    acceptance:
      - "tests/adapters/opencode/test_native_entry.py::test_default_runtime_is_legacy passes and tests/adapters/opencode/test_implement.py passes unchanged (scenario: The default runtime is unchanged)"
      - "tests/adapters/opencode/test_native_entry.py::test_preflight_version_mismatch passes (scenario: A mismatched installation is refused)"
      - "tests/adapters/opencode/test_native_entry.py::test_preflight_server_down passes (scenario: An unavailable server is refused)"
      - "tests/adapters/opencode/test_native_entry.py::test_native_run_binds_approved_plan and test_claude_route_isolated pass"
  - id: p9-docs-retire
    title: Operator guide, doc updates and archive of the spec change
    depends_on: [p4-implementer-agent, p8-entry-preflight]
    complexity: M
    touches:
      - docs/guides/opencode-native-run.md
      - docs/guides/opencode-native-install.md
      - docs/guides/opencode-implement.md
      - docs/architecture/opencode-native.md
      - docs/README.md
      - CHANGELOG.md
      - tests/core/test_install_runbook.py
      - openspec/**
    edit:
      - docs/guides/opencode-native-run.md
      - docs/guides/opencode-native-install.md
      - docs/guides/opencode-implement.md
      - docs/architecture/opencode-native.md
      - docs/README.md
      - CHANGELOG.md
    read:
      - docs/plans/143/deviations.md
      - tests/core/test_install_runbook.py
    verify:
      - run: .venv/bin/python cli/tld ops docs-index check --profile .tld/toolkit.yaml
      - run: .venv/bin/python cli/tld ops spec validate
      - run: .venv/bin/python -m pytest tests/core/test_install_runbook.py tests/core/test_docs_index.py -q
    brief: |
      Read first: docs/plans/143/plan.md (sections 3, 5 and 6), docs/plans/143/deviations.md, docs/guides/opencode-native-install.md, docs/architecture/opencode-native.md, docs/README.md
      1. Create docs/guides/opencode-native-run.md (title, then a summary of at most 3 lines, at most 400 lines in all) with these sections: who runs what and where (container as coder, toolkit checkout at the release tag); the synchronization gate (the six lines of plan section 5.2); the native configuration (the section 3.4 example and each key); running a plan (the plan section 5.3 commands with `--runtime native`); resuming; evidence (the ledger fields of 3.9, the journal, the worktrees and how to remove one by hand with `git worktree remove <path>`, never `prune`); failure handling (the table of 3.12 without the test column); worktree versus sandbox (section 3.13 in plain words); probe pack A and probe pack B (copy the command blocks of plan sections 5.1 and 5.2 step 4 verbatim); live acceptance (plan section 5.3 steps 4 to 6); the limits (not built, section 3.16). Link the install guide and the implement guide.
      2. docs/guides/opencode-native-install.md: where it says eleven agents change the text to eleven role agents and the implementer agent; add one sentence to the discovery step that `tld-implementer` is also checked and that its permissions are probe pack B of the run guide (link it).
      3. docs/guides/opencode-implement.md: add one paragraph that the native runtime exists, with the link to the run guide and the one-line command shape.
      4. docs/architecture/opencode-native.md: after the section 5 bullets add one paragraph `Built (#143)`: the modules, the departures recorded in docs/plans/143/deviations.md (one line each), and that review binding, correction, concurrency acceptance and telemetry are R4.3b (issue 144).
      5. docs/README.md: one row for docs/guides/opencode-native-run.md in the Guides section in the row format of that file (title, what it answers, read when).
      6. CHANGELOG.md: under `## [Unreleased]` add one entry: the native OpenCode runtime for `implement.py` (`--runtime native`, `--resume`), the `tld-implementer` agent asset and the operator guide; mention issue 143 only.
      7. Spec retirement, in this order: (1) reconcile openspec/changes/native-opencode-execution/ with docs/plans/143/deviations.md so the deltas describe what was built; (2) `git diff --quiet $(git merge-base HEAD origin/main) origin/main -- openspec/specs` must exit 0, else stop with status=blocked; (3) `.venv/bin/python cli/tld ops spec archive --profile .tld/toolkit.yaml native-opencode-execution`; (4) `.venv/bin/python cli/tld ops spec validate --profile .tld/toolkit.yaml` exits 0; (5) `grep -rn "TBD" openspec/specs` prints nothing; (6) commit the moved change and the updated specs.
      8. Run `.venv/bin/python cli/tld ops docs-index check --profile .tld/toolkit.yaml` until it exits 0. If tests/core/test_install_runbook.py fails on the changed install guide text, update that test's expected text only.
      Stop: if the archive step reports a conflict with openspec/specs, stop with status=blocked and name the capability.
    acceptance:
      - "docs/guides/opencode-native-run.md exists and has at most 400 lines"
      - "`.venv/bin/python cli/tld ops docs-index check --profile .tld/toolkit.yaml` exits 0"
      - "`.venv/bin/python cli/tld ops spec validate` exits 0 and openspec/changes/native-opencode-execution does not exist (it moved to openspec/changes/archive/)"
      - "`grep -rn TBD openspec/specs` prints nothing"
      - "CHANGELOG.md has an entry under ## [Unreleased] naming issue 143"
```
