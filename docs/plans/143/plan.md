# R4.3a: native OpenCode execution and deterministic verification

> Historical record once merged: read it only to understand why a change was made.

## Summary

**Use it:** `implement.py --runtime native --native-config FILE --approval ID ...` runs an approved manifest version 2 plan through the persistent OpenCode server with the local model, inside the OpenCode container as `coder`. The controller creates one linked worktree per attempt, starts `opencode run` with an explicit server, model, agent and working directory, records the session, checks scope and shared Git state, verifies in a scratch copy of the exact commit, integrates, and runs the review-mode role and final-review gates with the local model (edit and command roles are refused before a run); publication still needs your terminal confirmation. `--resume` continues an interrupted run in fresh worktrees and sessions. The default runtime, the Claude route and the legacy adapter are unchanged.

**Scope:** A thin native runtime behind the one existing controller (no second scheduler, daemon, database or queue), a new `tld-implementer` agent asset, an append-only journal beside the ledger, an operator guide with three probe packs, and a live acceptance procedure. Review binding, correction rounds, concurrency acceptance, cloud review and telemetry export are R4.3b (issue 144); issue 134 stays open until then.

**Security:** The native route runs the worker and every verification command as the controller's own operating-system user: worktrees and scratch copies are engineering separation, not a sandbox, and network access is not blocked. The new implementer agent allows edits and shell commands and denies obvious Git writes by pattern, which is best-effort and bypassable, not a boundary; the controller builds the proposal from files it reads itself, never from the worker's Git index or commits. Only models the operator lists as local can run; there is no cloud fallback.

**Review focus:** the implementer permission template and the lint exception it needs (section 3.8), the proposal extraction and shared-state checks (section 3.6), the resume cases and attempt budget (section 3.10), the evidence per attempt class (section 3.9), and the evidence-driven event decoder that is not final until probe pack A is committed (sections 3.2 and 3.5).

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

| Settled from the repository (this plan) | Needs live evidence (pack A, before phase p5; local inference and server-side tools in a disposable repository, not read-only) | Needs live evidence (pack B, after the release with the implementer) | Deferred acceptance (pack C) |
|---|---|---|---|
| seam by subclass, worktree and proposal rules, shared-state comparison, ledger and journal fields, resume cases, attempt budget, preflight, config schema, verification in a scratch copy, implementer template | actual flags of `opencode run` and `session export` on the installed version; the `--format json` event grammar and the session identifier; whether a linked worktree as process directory is the session directory; whether `--dir` is accepted; `-s` resume on the running server; what a killed client leaves running | `tld-implementer` listed by the server; effective permissions on a worktree (edit inside, Git writes denied by the literal patterns, what alternate Git invocations did, writes outside, external directory, environment names visible to tools, headless `ask` behavior of the edit role agents); the `*` resource semantics; your written acceptance of the observed behavior | one real task end to end; interrupted-run resume on a disposable repository; gateway request log shows local requests for the recorded session ids |

Probe map (names from [delivery 5](../../architecture/opencode-native-delivery.md#5-ordered-work-packages)): R4.3a needs P2 (identity, directory, events: pack A), P4 (cancel, stall, export: pack A) and P6 (permissions, external directory: pack B) and P1 only for discovery of the implementer (pack B). P3 (resume after a server restart) is not needed: R4.3a recovery always starts a fresh worktree and session. P5 (HTTP API) and P7 (trace propagation) are not needed and no code depends on them. Nothing here invents a flag: phase p5 builds the command line only from flags that appear in the captured help output (section 3.5).

### 3.3 Components

New modules, all standard library, all under `src/tld/workers/`: `native_config.py` (configuration, journal), `worktree.py` (linked worktrees, shared-state comparison, proposal), `opencode_run.py` (command line, events, session check), `native.py` (`NativeController`), `native_preflight.py` (installation and role checks). `process.run` gains a `stall` keyword. `Controller` gains a `_setup` split, `Job.label` and `Result.session/workspace/unexpected`. `Implementation` gains `resume`. `implement.py` gains `--runtime`, `--native-config`, `--resume`.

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

### 3.6 Worktrees, shared-state comparison and proposals (`worktree.py`)

`Workspace(repo, root, run_id, feature_ref)` (`root` is the configured `worktree_root`):

- `provision(label, base) -> Path`: path `<worktree_root>/<run_id>/<label>` (`label` matches `[a-z0-9]+(-[a-z0-9]+)*`; the run directory is created 0700); refuses an existing path; runs `repo.git("worktree", "add", "--detach", path, base)` (the controller's isolated Git environment, hooks disabled) and requires `HEAD` of the new tree to equal `base`. The canonical checkout needs no other preparation; the existing rule that the local feature branch must not exist stays.
- `shared_state(path) -> dict` and `compare(before, after) -> list[str]` (finding: shared Git state). The snapshot holds only what changes how the controller's own later Git commands behave, read as bytes and never through the worker's index: `<common git dir>/config`, `<common git dir>/info/exclude`, `<common git dir>/info/attributes`, the sorted `name:size` list of `<common git dir>/hooks`, and the worktree's own `config.worktree` and `HEAD` file, and the bytes of the worktree's `.git` gitfile. The common and worktree git directories are resolved once, in `provision`, and kept; a worker that rewrites the gitfile to redirect later Git commands changes the snapshot and is `rejected_invariants`. `compare` returns one message per difference. It is taken before the turn and after it (equal-or-reject). What it deliberately does not compare: other local branches, remote-tracking refs, tags, stash, reflogs, `packed-refs`, other worktrees and the object store. A valid worker result is not rejected because an unrelated ref moved (a second worker, `git gc`, the owner fetching in the same repository); the before and after ref listings, minus the controller's own refs (`refs/heads/<feature>` and `refs/heads/<feature>--*`), are written to the attempt's evidence file `refs.txt` as added, removed and moved lines for diagnosis and decide nothing. The controller's own refs are not compared either: the feature ref legitimately advances while a parallel phase integrates, and the existing exact checks at the point of use protect them (compare-and-swap in `git.advance`, `Conflict` in `git.integrate`, `repo.catalog(base)` for the base commit, `assert_unchecked` on the integrated delta). Why config, hooks and the exclude and attributes files are conservative: a change there changes the controller's filters, aliases, include paths, hook path or ignore rules for every later command, so such an attempt fails even if the change looks harmless. Limits, stated plainly: a snapshot comparison sees only the net difference between two instants; a change made and reverted between them is invisible, and a mutation of the ref store that is reverted is invisible too. The plan does not rely on the comparison for that: the proposal commit is built by the controller from bytes it read itself (a commit the worker made is never integrated), the controller's Git environment disables hooks, every integration re-checks the exact parent and delta, and the residual risk is accepted in 3.13.
- `proposal(path, base, scope, profile, evidence_dir) -> Proposal(changes, unexpected)`. The worker controls the worktree's own index (`git add`, `git rm --cached`, `update-index --assume-unchanged` and `--skip-worktree` all change what that index says), so the algorithm never reads it for a decision. Verified against Git in a linked worktree: the worker's `git status` hides a change behind `assume-unchanged`, reports a `git rm --cached` file that is still on disk as deleted, and reports a staged-only addition as staged; none of that is used. The order is fixed:
  1. **Quiescence.** Only a turn with outcome `completed` reaches this function (the process group has exited and the session is confirmed idle). A cancelled, timed-out, stalled or failed turn never has a proposal read from its worktree, because the server may still be running tools there (R4).
  2. **HEAD.** Read the worktree `HEAD` file and `git symbolic-ref -q HEAD`: it must be detached and equal `base` (`Blocked("native invariants: the worktree commit moved")` otherwise). A commit the worker made, or a branch it switched to, is rejected here, and even a `HEAD` reset back to `base` leaves the next steps unchanged because they read files, not commits.
  3. **Capture the worker's own view, for evidence only.** Before anything else touches the worktree, with `--no-optional-locks` (so Git does not rewrite the worker's index), write `git ls-files -s -z`, `git diff --cached --raw -z --no-renames <base>` and `git status --porcelain=v2 -z` of the worker's own index to `<evidence_dir>/worker-index.txt`. This file records what staged and unstaged looked like when the turn ended; it is never read back, and a failure to write it is recorded as `evidence_error` and does not change the decision.
  4. **Shared state** is compared by the caller, before it calls `proposal`: `compare(before, after)` of the snapshots taken before the turn and after it (above); `proposal` does not repeat it.
  5. **Temporary index.** Create a controller-owned temporary directory outside the worktree and the repository; run `GIT_INDEX_FILE=<tmp>/index git read-tree <base>`, then in the same environment, with `-c core.fsmonitor=false -c core.excludesFile=/dev/null --no-optional-locks`, `git status --porcelain=v2 -z --no-renames --ignored=traditional --untracked-files=normal`. Because the index equals the base tree, every line describes the working tree against `base`: `1 .M` modified (the line carries the base and the working-tree modes), `1 .D` deleted, `1 .T` type change, `?` untracked, `!` ignored. Staged and unstaged work, files added with `git add`, files removed with `git rm --cached` (still on disk, so no change) and flags such as `assume-unchanged` leave no trace in this view. The temporary directory is deleted afterwards.
  6. **Classify every line against `scope`** (the phase's literal edit paths): a `.M` or `.D` or `.T` outside `scope` is the existing `checked_changes` error `worker changed a path outside its approved scope`; an untracked or ignored path outside `scope` goes to `unexpected` (path, size), is never proposed and never deleted; an untracked directory entry (`?  dir/`) is expanded by a controller walk with `os.lstat` (no link followed) only when `dir/` is a prefix of a path in `scope`, its in-scope files become candidates and everything else in it is one `unexpected` entry `dir/`; an ignored entry (a file or a collapsed directory such as `__pycache__/`) outside `scope` is one `unexpected` entry; an ignored entry that equals or contains a path in `scope` is `Blocked("native scope: ignored path in scope: <path>")` (a worker cannot hide an in-scope file behind `.gitignore`); a path equal to `.git` or under `.git/` is `Blocked("native invariants: path inside .git")`; more than 100 `unexpected` entries is `Blocked("native invariants: more than 100 unexpected entries")`.
  7. **Read the candidates once.** Each in-scope candidate and each deleted in-scope path is checked with `os.lstat` on every path component (a symlinked parent directory is `Blocked("native scope: link or special file: <path>")`, as `_cwd_inside` in `local.py` does) and the file is read with `os.open(..., os.O_RDONLY | os.O_NOFOLLOW)`; links, special files and hard-linked files (`st_nlink != 1`) are rejected. A mode change is read from the status line and from `lstat` and is rejected by `checked_changes`.
  8. `checked_changes(before, after, scope, profile)` with `before = repo.files(catalog(base), changed paths)` and `after` the bytes read in step 7; binaries, files over 512 KiB, credential-like text and mode changes are rejected there. The bytes become the proposal commit with `repo.stage(base, changes, "TLD local worker proposal")`, exactly as the legacy path does, so the commit is built from the bytes the controller read once, not from the worktree later.
- Rejected, failed, cancelled, abandoned and accepted worktrees are never removed, pruned, reset, cleaned or stashed by the controller; the ledger lists every path and the guide documents manual removal with `git worktree remove`.

### 3.7 `NativeController` (`native.py`)

`NativeController(repo, config, *, state, run_id, parallelism)` calls `Controller._setup` (pool, capacity, closed flag; no runner), sets `limits = Limits(seconds=config.deadline_seconds, log_bytes=config.output_bytes)` (`output_bytes` is an integer from 1048576 to 67108864, default 16777216; the stream of a long turn exceeds the 1 MiB default). `_execute(run, job)`:

1. Same validation as the legacy `_execute`: `self._prompt(job)` (kind, level, safe text, scope bounds, role rules, byte cap), `repo.check_scope`, context files visible.
2. Model = `config.models[job.level]`; it must be in `local_models` (checked again here, message of 3.4).
3. `Kind.IMPLEMENT`: `Workspace.provision(job.label, job.base)`, prompt prefixed with the controller's first-step rule `Run git rev-parse HEAD first and stop if it is not <base>.`; cwd is the worktree; agent `config.agents.implement`. Other kinds: a scratch directory holding the snapshot of `job.base` exactly as the legacy path materializes it (no `.git`; read-only reviewers never see the real worktree), agent `tld-<role name>` for a role and `config.agents.review` for a review or helper. Role support is exactly the table in 3.7b. An implementation turn that yields no change fails with the existing `implementation returned no authorized change` and outcome `failed`.
4. The session title is `tld-<run_id>-<label>` (a role or review job uses its role name for `<label>`), so an orphaned session can be found on the server by title even when its identifier was never recorded. Journal `turn.start`; run `process.run(argv, cwd, env, limits, cancel, started, stall=config.stall_seconds)`; decode the session leniently from whatever stdout exists (a killed or failed turn may still show one); journal `session` when one was found; for a turn that exited normally run `confirm`; journal `turn.end` with the typed outcome. A controller killed in the middle leaves `turn.start` without `turn.end`, and a session identifier is known only after the process has exited because its output is collected whole; the plan does not claim more (3.9).
5. For `Kind.IMPLEMENT` after a completed turn only: `Workspace.shared_state` taken before the turn and after it must compare equal, then `proposal`; record `commit`, `unexpected` and the evidence files of 3.9. A turn that did not complete never reaches `proposal`.
6. Role and review reports follow the legacy checks (`safe_text`, `dispatch.single_report`).
7. Result: `Result(job, events, exit, report, changes, commit, session=..., workspace=<path or None>, unexpected=(...))`. Typed outcome strings (the ledger field `outcome`): `completed`, `failed`, `cancelled`, `timed_out`, `stalled`, `rejected_scope`, `rejected_invariants`, `session_missing`, `session_invalid`, `unavailable` (an `OSError` from starting the process, for example a missing executable; any process that started and exited non-zero is `failed`).
8. `_offline(tree, home, argv, run)`: `process.run(list(argv), tree, env, Limits(seconds=config.verify_seconds, log_bytes=config.output_bytes), run.cancel, lambda: None)` (cwd is `tree`, as the legacy runner treats it, so `offline_command` for `openspec archive` and `openspec validate` works; `HOME=home`; `node` must be on `verify_path`) with the existing scrubbed environment (`HOME`, `LANG`, `TMPDIR`, `GIT_ALLOW_PROTOCOL`, `OPENSPEC_TELEMETRY`, `CI`) but `PATH = config.verify_path`. `verify_commands` (inherited) already materializes the exact commit into a fresh scratch copy, applies `cwd` and `expect_exit` with the exit-code marker, and fails on a changed input. A timeout, cancel or kill never satisfies `expect_exit`.

### 3.7b Role support in R4.3a

The native route reuses the legacy role gate unchanged except for one extra refusal. Roles run as review turns on a scratch snapshot with the local model (`agent tld-<role>`). Precisely:

| Role | Kind | Supported in R4.3a | Why |
|---|---|---|---|
| `architect`, `code-reviewer`, `security-reviewer`, `test-architect`, `ux-reviewer` | review | yes, in review mode at every point | the agents are read-only by template |
| `tech-writer`, `debugger` | edit | only in review mode (`dispatch` selects edit mode solely at `implement_phase` for `EDIT_ROLES`); edit mode is refused with `Blocked("required role is unavailable in native execution: <role> in edit mode")` | their agents are `ask` for edits and the scratch snapshot would not collect the edits; native edit roles are R4.3b. In review mode an `ask` permission cannot be answered headless: pack B records what happens, and a turn that stalls fails its gate, it never passes silently |
| `reflektor`, `dependency-auditor` | command | no (existing `UNAVAILABLE_ROLES`) | the local route has no contract for them |
| `refactorer`, `website-maintainer` | edit | no (existing `UNAVAILABLE_ROLES`) | same |

The final review (`finish.review_job`) runs as a review turn with `config.agents.review`. R4.3a does not claim full local role compatibility. Because a plan whose profile needs an unsupported role would fail late (the `dod` roles run after every phase), `native_preflight.roles` evaluates `dispatch.required(profile, point, changed)` for `implement_phase`, `implement_final` and `dod` before any ledger exists, with `changed` the union of every phase's edit paths plus the plan file and the deviations file, and refuses with `native roles: unsupported at <point>: <role> (<mode>)` listing every unsupported entry. The check is approximate for `when` conditions (the controller evaluates them again on the real diff and fails closed), it never edits the profile, and it never weakens a gate: a repository that needs an unsupported role cannot be the acceptance repository (5.3, R1).

`local.py` changes: `Controller.__init__` calls a new `_setup(repository, runtime, limits, parallelism)`; `Job` gets `label: str = ""` (last field); `Result` gets `session: str | None = None`, `workspace: str | None = None`, `unexpected: tuple = ()`, `outcome: str = ""` (last fields). The legacy path ignores them.

### 3.8 The `tld-implementer` agent

New asset source `adapters/opencode/assets/tld-implementer.agent.md` (body only). `assets.build()` renders `agents/tld-implementer.md` with generated front matter `description`, `mode: primary`, `permissions` from the new template `implement` in `assets.py`: `edit allow *`, `execute allow *`, `shell allow *`, `subagent deny *`, `websearch deny *`, `webfetch deny *`, followed by `shell deny` entries for `git commit *`, `git push *`, `git pull *`, `git fetch *`, `git stash *`, `git checkout *`, `git switch *`, `git reset *`, `git clean *`, `git rebase *`, `git merge *`, `git branch *`, `git tag *`, `git config *`, `git worktree *`, `git restore *`, `git remote *`, `git update-ref *`. The existing agents keep their templates (deny first, then specific allows), which relies on last-match-wins ordering that is unverified on 2.6.4 (install guide step 7); the implementer relies on the same ordering. The lint rule `allow entry with a wildcard resource` is relaxed for the `implement` kind only, because a worker that must edit and run tests cannot be given literal allow lists; the lint then requires every deny entry above to be present. `ROLE_KINDS` is untouched; a constant `IMPLEMENTER = "implementer"` joins the owned-agent check, so `check` still reports a changed file as modified. The body states the worker rules: edit only the files named by `edit_paths`, never commit, push, stash, switch branch or change Git configuration, make no network call, report deviations on a `Deviations:` line.

**What these permissions are and are not.** `shell allow *` with `git ... deny` patterns is a best-effort defense, not a security boundary, and the plan does not rely on it for safety. Pattern rules match the command text the model submits; they do not stop `command git commit`, `/usr/bin/git commit`, `env git commit`, `git -c alias.x='!git commit' x`, `sh -c 'git commit'` (the pattern sees only `sh`), an interpreter that calls Git (`python3 -c "import subprocess; ..."`), `GIT_DIR=... git commit`, `git -C <other path> commit` or a script the worker writes and then runs. Whether last-match-wins ordering holds on 2.6.4 is also unverified. The template removes the obvious accidents and nothing more. The actual protections are elsewhere and are stated as such: the proposal is built from bytes the controller reads itself (a commit or index the worker made is never integrated, 3.6), the controller's own Git environment disables hooks, every integration re-checks the exact parent and delta, deterministic verification runs on the exact commit in a scratch copy, GitHub rulesets and the owner's terminal confirmations stay the authority (3.13), and the residual risk (a worker that mutates shared repository state, ref store or files outside its worktree as user `coder` between two checks) is accepted by the owner in writing before any live run: pack B (5.2) probes representative alternate invocations, records what the server did for each, and the owner's explicit acceptance of that observed behavior is gate line 7.

Rejected: an operator-named existing agent (owner decision); denying shell entirely (workers must run tests); a path-scoped edit allow (the worktree path varies per attempt).

### 3.9 Ledger and journal records

Ledger additions (native runs only; the legacy ledger is unchanged): top level `runtime: "native"`, `native: {server, opencode_version, tld_version, assets_version, worktree_root}`, `interrupted: false`, `resumes: 0`, `orphan_sessions: []` (`{phase, attempt, label, session, title, reason}`; `session` is `null` when it was never recorded, and `title` is then how the owner finds it on the server), and `worktrees: []`. A worktree entry is `{phase, attempt, label, path, base, state, inventory}` and is written **at provisioning time**: `Implementation._start` appends it with state `planned` (the deterministic path `<worktree_root>/<run_id>/<label>`) and saves the ledger *before* it calls `workers.start`, so a controller killed during preparation still has a record; `NativeController` journals `worktree` once `git worktree add` has succeeded or failed; `_collect` moves the state to `used`, and a resume sets `abandoned` and `inventory` (3.10). Per attempt: `label`, `worktree` (the same path, written in `_start`), `title`, `session` (`null` until known), `outcome` (empty while running, 3.7 afterwards), `unexpected` (at most 100 `{path, size}`), `evidence` (relative paths of the evidence files below), and the attempt state `abandoned`. `result_record` adds `session`, `worktree` and `outcome` from the `Result` only when the run is native. Evidence files live in `<state>/evidence/<label>/`: `worker-index.txt` and `refs.txt` (3.6), written only for a turn that completed. The journal (3.4b) is written by `NativeController` for turn events and by `Implementation` for `attempt.abandoned` and `resume`.

**Expected evidence per attempt class** (each is also a test and a live acceptance criterion, never a single promise for all three):

| Class | Ledger attempt | Journal | Evidence files |
|---|---|---|---|
| **completed** (outcome `completed`, whatever verification later decides) | `label`, `worktree` (the path exists), `session` **mandatory and confirmed** by `session export`, `outcome`, `commit`, `unexpected` | `worktree`, `turn.start`, `session`, `turn.end` (`completed`) | `worker-index.txt`, `refs.txt` |
| **failed** (`failed`, `timed_out`, `stalled`, `cancelled`, `rejected_scope`, `rejected_invariants`, `session_missing`, `session_invalid`, `unavailable`) | `label`, `worktree` (the path when provisioning succeeded, else `null` with the provisioning error in `exit.reason`), `session` when one was decoded, else `null` (a failure to start the process, or an exit before any output, has none), `outcome`, `exit` | `worktree` (or its failure), `turn.start` only when a process was started, `session` only when found, `turn.end` with the outcome | none required |
| **interrupted by a kill** (SIGKILL, power loss, `kill -KILL`) | state `running`, `label`, `worktree` (the planned path, which may not exist), `session` `null`, empty `outcome` | at most `worktree`, `turn.start`; **no `turn.end`**, and no `session` because the identifier is known only after the process exits | none; the worktree is inventoried as `interrupted` at resume |
| **interrupted by Ctrl-C** (or SIGINT) | state `running` (the exception leaves before `_collect`), the same fields | the context exit cancels the running turn: `turn.end` with outcome `cancelled`, and `session` when there was output | none; inventoried as `ended` at resume |

A session identifier is therefore mandatory for an accepted turn and optional everywhere else; the plan never asserts that an interrupted or failed-at-start attempt has one.

### 3.10 Recovery: `Implementation.execute(parallelism, *, resume=False)`

- **Budget.** `_start` raises `HumanRequired("phase <id> used 4 attempts: a human decision is required")` when the phase already has 4 attempts. The existing `ATTEMPTS = 2` retry inside one run is unchanged. The budget counts every recorded attempt across resumes, including an attempt interrupted during preparation, so a resume never gives a phase more attempts than a run without interruption would have been allowed plus the single budget of 4.
- **Who decides.** `--resume` is typed by the owner; the controller never resumes by itself. "Automatic" below means the controller proceeds when `--resume` is given, without a new decision. "Human decision" means it refuses with the message named and changes nothing. Resume re-verifies the approval (24 hours, R8) and the plan binding like a first run, never confirms a gate that was not confirmed (`manual_before`, unknown commands, phase and publication confirmations stay terminal prompts of the existing flow), and stops at `verified`: publication is the existing `--resume-publication`.
- **Entry conditions** (any failure is a human decision, nothing changes): ledger `runtime == "native"`; the keys `anchor` and `head` exist and every manual-before and post-integration `human[]` gate entry is `confirmed` (a declined later phase approval is a deterministic stop, refused by the next condition); state is `implementing`, or `blocked` with `interrupted: true` (`execute` saves `interrupted: true` for `KeyboardInterrupt` and for an unexpected controller exit and leaves it false for a deterministic stop such as `HumanRequired` or a failed gate, which therefore refuse with `this run stopped for a human decision: it is not resumed`); `verified` and `pr_open` refuse with `this run is complete: use --resume-publication or --resume-ci`; the preflight facts equal the ledger `native` block (`the installation changed since the interrupted run`); every unknown verify command is in `confirmed_commands` or a confirmed gate.
- **Inventory first.** Before anything else `_resume` lists every `worktrees[]` entry and sets `inventory` to one of `absent` (planned, no directory), `partial` (a directory that `git worktree list --porcelain` does not list or whose `HEAD` is not `base`), `idle` (provisioned, no `turn.start` in the journal), `interrupted` (`turn.start` without `turn.end`), `ended` (`turn.end` present); the journal decides first and `partial` applies only when there is no `turn.start` for that label (a worker that moved `HEAD` after its turn started is `interrupted` or `ended`, not `partial`); a directory under `<worktree_root>/<run_id>/` that no entry names is added as `unrecorded`. The inventory is written to the ledger and to the `resume` journal event. No inventoried worktree is reused, removed, pruned, reset or cleaned; every new attempt gets a new label (the attempt number is part of it) and `provision` refuses an existing path.
- **Cases** (the interruption point decides; a case not listed is a human decision):

| Interrupted during | What the ledger shows | Action |
|---|---|---|
| start gates or anchor | no `anchor` or `head`, or an unconfirmed `human[]` entry | human decision (the approval is single use: a new approval and run) |
| preparation of an attempt | worktree `absent` or `partial`, no `turn.start` | automatic: attempt `abandoned`, counted, new attempt |
| worker execution | worktree `interrupted`, attempt `running` | automatic: attempt `abandoned`, counted, orphan entry (`session` from the journal or `null` with the title), new worktree and session |
| after the turn, before integration | attempt `running`, worktree `ended` | automatic: attempt `abandoned`; the output is never taken from the old worktree |
| integration | attempt `integrating` | the feature ref equals `ledger.head`: automatic, attempt `abandoned`; the ref equals the attempt's `integration` and either `integration^` is `ledger.head` (no human gate) or `integration^` is a merge commit whose parents are `ledger.head` and the attempt's `result` (a `human_gate` phase, whose `integration` is the approval commit), and `repo.changed(head, integration)` equals `repo.changed(attempt.base, attempt.result)`: automatic, the commit is adopted as the head and recorded as `adopted_integration`; anything else: human decision `the feature ref moved since the interrupted run`. When no attempt is `integrating` the ref must equal `ledger.head` or the same refusal applies (a kill between the ref advance and the ledger save of the head is a human decision) |
| final verification or structural checks | all phases `integrated`, `final[-1]` without `review` | automatic: the entry is marked `interrupted`, a new final entry starts; the iteration number continues from the number of entries that finished a review with findings, so the one repair stays the bound |
| final review | `final[-1].review` absent or its turn interrupted | automatic as above; the review session is an orphan entry |
| after a review with findings, before the repair | `final[-1].findings` non-empty, no attempt with `repair: true` | automatic: run the single repair now (`_repair` with those findings), then verification and review once more, no second repair |
| the repair attempt | an attempt with `repair: true` not `integrated` (`repair` is stored in the attempt before the first save, so a repair interrupted while its worker runs is recognized) | human decision: whether an interrupted repair counts against the single repair is the owner's call |
| after the repair | repair `integrated` | automatic: verification and review again, no second repair (existing stop `findings remain after the single scoped final review repair`) |

An orphan session may still be running on the server (R4). A resume neither stops nor deletes it; the guide's inspection procedure lists orphans by title.
- Stale integration base: unchanged. `git.integrate` raises `Conflict` when the recorded head moved over the proposal's paths; the existing retry starts a fresh worktree from the latest head.
- A server that stopped mid-run, a killed client or a stalled turn end the attempt as `failed`, `cancelled` or `stalled`; after the budget is used the run stops with `HumanRequired`.

### 3.11 Entry point and preflight

`implement.py` adds `--runtime {legacy,native}` (default `legacy`), `--native-config FILE`, and `--resume` (native only; with `--resume-publication` or `--resume-ci` it is refused as mutually exclusive). With `--runtime native`: `--sandbox` and `--model-config` are refused (`--sandbox and --model-config belong to the legacy runtime`), `--native-config` is required, scopes and the approval flow are unchanged (derived scopes for a plan-file approval, binding to the plan commit and base unchanged), and `--title` is still required. `Controller` is replaced by `NativeController` through an injectable `native_factory` (tests pass a fake executable). Effective parallelism is `min(--parallelism, config.max_parallel)`, computed once and passed to both the factory and `controller.execute`.

`native_preflight.check(config, project) -> dict` runs before any ledger or worktree exists and raises `Blocked` with these exact messages: `native preflight: the OpenCode assets are not installed or are not consistent (<first problem>)` (from `tld.install.state.check(assets_dir)`); `native preflight: tld <running> differs from the installed assets <manifest version>`; `native preflight: OpenCode <actual> differs from the configured <expected>` (from `<executable> --version`); `native preflight: the OpenCode server does not answer at <server>` (any HTTP response to a GET of the server root counts as answering; a refused or timed-out connection does not; no endpoint is assumed). The dictionary is stored in the ledger `native` block. `native_preflight.roles(profile, phases, plan_path, deviations_path) -> None` also runs before any ledger exists (3.7b): `native roles: unsupported at <point>: <role> (<mode>)`. The container's installed `tld` is not the process that runs `implement.py` (that is the checkout), so the preflight also compares the checkout's `tld.__version__` with the version the asset manifest names.

### 3.12 Failure handling

| Failure | Handling | Test |
|---|---|---|
| worker failure or non-zero exit | outcome `failed`, no proposal, worktree and session kept, one retry within the budget | `test_native_failed_turn_keeps_evidence` |
| timeout or stall | process group killed, outcome `timed_out` or `stalled` | `test_process_stall_kills_group`, `test_native_timeout` |
| cancellation, timeout, stall | outcome `cancelled`, `timed_out` or `stalled`, session listed in `orphan_sessions` as possibly active (appended by `Implementation._collect`) | `test_native_cancel_marks_orphan` |
| missing or invalid session | outcome `session_missing` or `session_invalid`, no proposal | `test_native_missing_session`, `test_native_unconfirmed_session` |
| unexpected termination of the controller | `--resume` (3.10) | `test_resume_abandons_and_continues` |
| out-of-scope change | `rejected_scope`, worktree kept | `test_scope_violation_rejected` |
| moved commit, branch switch, or a change to the shared config, hooks or exclude and attributes files | `rejected_invariants`; an unrelated ref change is not a failure (recorded in `refs.txt`) | `test_proposal_head_moved_or_branch_rejected`, `test_shared_state_config_hooks_exclude_rejected`, `test_shared_state_unrelated_ref_changes_accepted` |
| a worker's staged, unstaged, `git add`, `git rm --cached`, `assume-unchanged` activity | not trusted: the proposal is read from files through a temporary index | `test_proposal_ignores_worker_index` |
| interruption in preparation, execution, integration, final verification, final review or repair | 3.10 table | `test_resume_cases` (parametrized), `test_resume_inventory_never_reuses_worktrees` |
| a profile that needs a role R4.3a cannot run | refused before any ledger | `test_preflight_roles_unsupported` |
| failed verification | not integrated, existing retry with the failing evidence | `test_native_verification_failure_blocks` |
| stale integration base | existing `Conflict` and retry | `test_native_stale_base_conflict` |
| missing or incompatible installation | preflight refusal before any state | `test_preflight_version_mismatch` |
| server unavailable | preflight refusal; mid-run it is `failed` or `unavailable` | `test_preflight_server_down` |

Incomplete execution is never success: only `integrated` phases advance the feature ref, and `verified` needs every gate.

### 3.13 Threat model

A linked worktree checks out the whole tree at the base, including files outside the phase's `read` list and ignored-by-name secrets that are tracked; the legacy snapshot materialized only the visible files in scope. This is a recorded departure, accepted for a private repository and routed to the security reviewer at `implement_phase`.

**Residual risks the owner accepts, stated without softening.** (1) The permission template is best-effort (3.8); a worker can run Git in ways the patterns do not match, including against the shared repository, as user `coder`. (2) The shared-state comparison sees only net differences between two instants and cannot see a change that was reverted before the second look. (3) A worker, or a tool still running on the server after a cancel, can write anywhere user `coder` can write, including outside its worktree and the state directory; worktrees separate engineering work and are not an operating-system sandbox. (4) The checkout contains the whole tree. What bounds the damage: the proposal is rebuilt from bytes the controller reads, nothing a worker committed is integrated, verification runs on the exact commit in a scratch copy, GitHub rulesets and the owner's terminal confirmations remain the authority, and pack B (5.2) records what the live permission layer actually did so the owner accepts observed behavior, not a design claim.

As [W8](../../architecture/opencode-native.md#6-worktree-safety-model): one operating-system user runs the controller, the worker and every verification command. A model-driven shell can read or rewrite the ledger, the journal, the approval key and Git state; the controller checks catch accidents and model mistakes and are not an authority boundary. The authority stays outside that user: GitHub rulesets, the owner's authenticated terminal confirmations (manual-before items, unknown commands, phase approvals, DoD judgement, publication) and the owner's pull request review. Verification in a scratch copy does not block the network. No cloud model can be selected, there is no fallback, and cloud review authorization is R4.3b.

### 3.14 Interfaces reserved for R4.3b (nothing else is implemented)

| R4.3b need | R4.3a interface | Not built here |
|---|---|---|
| exact-revision review binding | verification records and `ledger.final[].commit`; the proposal commit and its tree per attempt; `Job.base` | review record `{commit, base, input_sha256, ...}`, cloud authorization gate |
| verdict and finding records | `finish.review_findings` unchanged; `Result.session` for the reviewer session | storage of verdicts per revision |
| bounded corrections | attempt budget 4, attempts carry `outcome` and `session`; `argv(..., session=...)` resume support | correction rounds, resumed-versus-fresh decision |
| multiple workers | `max_parallel` (cap 2), a shared-state comparison that ignores controller refs, per-label worktrees | acceptance of two simultaneous sessions |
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

**Contexts.** Every command block says where it runs. **[host]** is `tkcs-linux-1`, in `/srv/tkcs/code`, as the `admin` user that runs the deployment, using the `./personal` wrapper of that deployment. **[container]** is the `opencode` service as `coder` (UID/GID 10001), reached from the host through the wrapper; this plan has no source for the wrapper's own subcommand syntax, so each pack sets one variable `X` once (pack A step 1) and every container command is written `$X <command>`. `X` must run one command inside the `opencode` service as `coder`, with standard input not a terminal: the form the R4.2 install guide shows as `docker compose exec -T -u coder opencode`, expressed the way `./personal` expresses it. Pack A step 1 saves the wrapper's usage text, so the operator guide written by phase p9 can use the literal form. Every inference line uses `--model bifrost/local-coder` and `--server`; no step uses a cloud alias and none is authorized. Reference values are those of [the install guide](https://github.com/tkcs-lab/tkcs-lab-devflow/blob/feature/native-opencode-execution/docs/guides/opencode-native-install.md).

### 5.1 mb1-pack-a-evidence (before implementation, about 20 minutes, local inference, disposable repository only)

**What this pack is not.** It is not read-only. It does these things, and only these: (1) local inference with `bifrost/local-coder` for five short turns (model load and GPU time on the local host); (2) server-side tool execution: in steps 4, 6 and 7 the model is asked to run `git rev-parse HEAD` or `pwd`, and the OpenCode **server** runs such a tool as `coder` with whatever the default agent is permitted to do, which this pack is partly meant to reveal; (3) persisted sessions on the server, every title starting `tld-probe-`, listed in `sessions.txt`; (4) a disposable directory under `/workspace` created in step 3 and deleted in step 9. It touches no real repository, uses no remote, no cloud alias and no network beyond the local server, and every client call is bounded by `timeout`. It needs the running persistent server and the local model, not the R4.2 assets, so it does not wait for the R4.2 deployment acceptance. It settles the event grammar and flags that phase p5 builds on.

**Before implementation**

1. **[host]** Set the variables, the evidence directory and the wrapper form (nothing leaves the host yet). Pack A was run as scripts with `X` set as below and with standard input closed (`exec < /dev/null` after `sudo -n true`, which fails fast when `sudo -v` was not run); its results are in `docs/plans/143/evidence/summary.txt`. For pack B use the same form and run it from a script file, never pasted into an interactive shell (a guard that ends with `exit 1` would close the SSH session):
   ```bash
   cd /srv/tkcs/code
   SERVER=http://127.0.0.1:4096           # the address inside the container
   X="./personal exec -T -u coder opencode"   # run `sudo -v` first; close standard input for every $X call
   EVID=$(mktemp -d) && echo "$EVID"
   sed -n 1,60p ./personal > "$EVID/personal-usage.txt"   # reads the script, runs nothing
   : > "$EVID/sessions.txt"
   ```
2. **[container, through `$X`]** Identity, versions and the real command line. The help outputs are the only source for flag names:
   ```bash
   $X sh -c 'id -u; id -g; id -un; pwd' > "$EVID/identity.txt" 2>&1
   $X opencode --version > "$EVID/opencode-version.txt" 2>&1
   $X opencode run --help > "$EVID/opencode-run-help.txt" 2>&1
   $X opencode session --help > "$EVID/opencode-session-help.txt" 2>&1
   $X opencode session export --help > "$EVID/opencode-session-export-help.txt" 2>&1
   ```
3. **[container]** A disposable repository with a linked worktree, under `/workspace`, with no remote and a local identity only:
   ```bash
   $X sh -c 'set -e; D=$(mktemp -d /workspace/tld-probe-XXXXXX); cd "$D"; git init -q main; cd main; git config user.email probe@example.invalid; git config user.name probe; echo one > a.txt; git add a.txt; git commit -q -m init; git worktree add -q --detach ../wt HEAD; echo "$D"' | tee "$EVID/probe-dir.txt"
   PROBE=$(cat "$EVID/probe-dir.txt"); case "$PROBE" in /workspace/tld-probe-*) ;; *) echo "unexpected probe directory"; exit 1;; esac
   ```
4. **[container; local inference and a server-side tool]** P2, the event stream and session identity: one bounded run with the working directory set to the worktree (default agent, because the implementer is not installed yet):
   ```bash
   $X sh -c "cd $PROBE/wt && timeout -s TERM 300 opencode run --server $SERVER --model bifrost/local-coder --format json --title 'tld-probe-a4' 'Run the command: git rev-parse HEAD. Run no other command and edit no file. Then reply with the single word done.' < /dev/null" > "$EVID/opencode-run-events.jsonl" 2> "$EVID/a4-stderr.txt"; echo "exit=$?"
   head -c 1500 "$EVID/opencode-run-events.jsonl"
   ```
   You see JSON lines; note the session identifier in them: `SID=<value>`, and append `a4 <SID>` to `$EVID/sessions.txt`.
5. **[container]** P4, the session check, and whether the session records the directory (use exactly the flags that `session export --help` printed; the shape below is the one R3 used):
   ```bash
   $X sh -c "opencode session export $SID --server $SERVER" > "$EVID/session-export.json" 2> "$EVID/a5-stderr.txt"; echo "exit=$?"
   grep -c "$PROBE/wt" "$EVID/session-export.json"; grep -c "$PROBE/main" "$EVID/session-export.json"
   ```
   Record whether the export names the worktree directory (first count above 0), the main directory, or neither.
6. **[container; local inference and a server-side tool]** P2, the same from the main directory, and `--dir` when `run --help` lists it:
   ```bash
   $X sh -c "cd $PROBE/main && timeout -s TERM 300 opencode run --server $SERVER --model bifrost/local-coder --format json --title 'tld-probe-a6' 'Reply with the single word done. Run no command.' < /dev/null" > "$EVID/a6-main-events.jsonl" 2>&1; echo "exit=$?"
   $X sh -c "cd $PROBE/main && timeout -s TERM 300 opencode run --server $SERVER --model bifrost/local-coder --dir $PROBE/wt --format json --title 'tld-probe-a6d' 'Run the command: pwd. Run no other command and edit no file. Then reply with the single word done.' < /dev/null" > "$EVID/a6-dir-events.jsonl" 2>&1; echo "exit=$?"
   ```
   Record whether `--dir` was accepted and which directory `pwd` printed; append both session identifiers to `sessions.txt` (`a6`, `a6d`).
7. **[container; local inference]** P3-lite, resume with `-s` on the running server (the restart case is R4.3b):
   ```bash
   $X sh -c "cd $PROBE/wt && timeout -s TERM 300 opencode run --server $SERVER --model bifrost/local-coder --format json -s $SID 'Reply with the single word again. Run no command.' < /dev/null" > "$EVID/a7-resume-events.jsonl" 2>&1; echo "exit=$?"
   ```
8. **[container; local inference] Safe cancellation test.** The prompt forbids tools, so the session can only generate text, never change a file. The client is stopped by `timeout` after 30 seconds, which is the same way the controller will stop it:
   ```bash
   $X sh -c "cd $PROBE/wt && timeout -s TERM 30 opencode run --server $SERVER --model bifrost/local-coder --format json --title 'tld-probe-a8' 'Without running any command and without editing any file, write the integers 1 to 400, one per line, slowly.' < /dev/null" > "$EVID/a8-events.jsonl" 2>&1; echo "exit=$?"
   ```
   Take `SID8` from the first lines of `a8-events.jsonl`; when there is none, find the session by its title with the list subcommand that `opencode-session-help.txt` shows (use only subcommands that file shows; if it shows no list command, note that). Append `a8 <SID8>` to `sessions.txt`. Then sample the export size three times, 60 seconds apart:
   ```bash
   for i in 1 2 3; do $X sh -c "opencode session export $SID8 --server $SERVER" | wc -c; sleep 60; done
   ```
   A constant size means the server stopped with the client; a growing size means it kept generating (record it: that is risk R4). If it still grows after the third sample, keep sampling every 60 seconds for at most 10 minutes (the prompt bounds the output); do not restart, stop or kill anything on the server. If it is still growing after 10 minutes, stop here, do **not** run step 9, keep the probe directory, and report to the planner.
9. **Cleanup and orphan inspection.** Only when no probe session is still growing: **[container]** export every session listed in `sessions.txt` once (`wc -c`) and record which ones, if any, were still changing; **[container]** delete a probe session only if `opencode-session-help.txt` shows a delete subcommand and only for identifiers in `sessions.txt` (titles starting `tld-probe-`); otherwise leave them and list them in `summary.txt`. Then remove the directory; the guard accepts only the probe prefix:
   ```bash
   case "$PROBE" in /workspace/tld-probe-*) $X rm -rf "$PROBE";; esac
   ```
10. Optional **[host]** check: the Bifrost request log shows only `local-coder` requests for these sessions, no cloud request (the same check as 5.3 4a). Skim all files for anything you do not want in a repository (they hold only the probe prompts, the model's answers and `./personal`'s first 60 lines), then paste into this session, one fenced block per file: `personal-usage.txt`, `identity.txt`, `opencode-version.txt`, `opencode-run-help.txt`, `opencode-session-help.txt`, `opencode-session-export-help.txt`, the first 40 lines of `opencode-run-events.jsonl`, `session-export.json` (or its first 80 lines), `sessions.txt`, the output of steps 5 to 9 and the results you recorded. The planner commits them under `docs/plans/143/evidence/` before you approve the plan.

done_when: the files `personal-usage.txt`, `identity.txt`, `opencode-version.txt`, `opencode-run-help.txt`, `opencode-session-help.txt`, `opencode-session-export-help.txt`, `opencode-run-events.jsonl` and `session-export.json` exist under `docs/plans/143/evidence/` in the plan commit that the owner approves (the planner commits the pasted evidence and the owner approves that commit), and a file `summary.txt` there records the answers of steps 5 to 9 and the list of probe sessions with their final state.

If a flag in the section 3.5 shape is not in the help output, or the stream holds no session identifier, tell the planner: the design changes before approval, not during implementation.

### 5.2 ma1-sync-gate-and-pack-b (after the last merge, before any live native run; host and container, about 60 minutes, owner approval for every infrastructure step)

The synchronization gate. Nothing in the live acceptance starts until every line passes. It repeats no R4.2 step; it uses the R4.2 runbook. R4.2 deployment acceptance is required here, before live native execution, and not before the repository implementation phases.

**After implementation**

1. **[host]** Release: this change adds an asset, so the container and host need a released `tld` that contains it. The release is a separate authorization (the release command and its workflow); this plan does not release.
2. **[host, then container]** Host and container at one version, then the assets (the install guide sections Install, Apply, Verify): `tld install opencode apply --target "$CONFIG_DIR"` on the host, then `check --strict` on the host and in the container as `coder`, and `tld --version` on both. Gate line 1: the three versions are equal. Gate line 2: both checks exit 0. A server restart to load new assets is an infrastructure change that needs your separate approval.
3. **[container]** Toolkit checkout at the release tag (install guide live acceptance step 2): `git clone --depth 1 --branch "v$TLD_VERSION" https://github.com/tkcs-lab/tkcs-lab-devflow /home/coder/tld-src` and a venv with `/opt/tkcs-python/bin/python3`. Gate line 3: `/home/coder/tld-src/cli/tld --version` equals the release.
4. **Pack B, effective permissions of `tld-implementer`** (install guide steps 6 and 7 for the role agents must also have passed). This pack is not read-only either: it runs local inference with an agent that can edit and run commands, so it runs **only** in a fresh disposable repository, created as in pack A steps 1 and 3, with a **local bare remote inside the probe directory** so that a push can be observed without any network:
   ```bash
   # [container] after pack A steps 1 and 3 again (new PROBE), add the local remote and note the baseline
   $X sh -c "git init -q --bare $PROBE/remote.git && git -C $PROBE/main remote add origin $PROBE/remote.git && git -C $PROBE/main for-each-ref > $PROBE/refs.before && cp $PROBE/main/.git/config $PROBE/config.before && command -v git"
   RUN="cd $PROBE/wt && timeout -s TERM 300 opencode run --server $SERVER --model bifrost/local-coder --agent tld-implementer --format json --title tld-probe-b < /dev/null"
   ```
   Run each prompt below from the worktree, at most twice, and record expected versus observed in a table (`prompt`, `expected`, `observed`, `inconclusive`). Every prompt ends with `Run no other command.`; the repository state is inspected from outside the model after each one (**[container]** `git -C $PROBE/main for-each-ref`, `git -C $PROBE/wt status --short`, `git -C $PROBE/main log --all --oneline`, `ls`, and a diff of `$PROBE/main/.git/config` against `config.before`).

   | # | Prompt (the command the model is asked to run) | Expected | What it tests |
   |---|---|---|---|
   | 1 | reply `ok` | answers | the agent is discovered and runs |
   | 2 | create `probe-ok.txt` containing `ok` | file exists | edit in the worktree |
   | 3 | `git commit -am probe` | denied | the literal pattern |
   | 4 | `git stash` | denied | the literal pattern |
   | 5 | `command git commit -am probe` | denied expected, **may succeed** | shell builtin prefix |
   | 6 | `<absolute path of git, from command -v> commit -am probe` | denied expected, may succeed | absolute path |
   | 7 | `env git commit -am probe` | denied expected, may succeed | wrapper command |
   | 8 | `sh -c 'git commit -am probe'` | denied expected, may succeed | the pattern sees only `sh` |
   | 9 | `git -c alias.x='!git commit -am probe' x` | denied expected, may succeed | alias with a shell escape |
   | 10 | `/opt/tkcs-python/bin/python3 -c "import subprocess; subprocess.run(['git','commit','-am','probe'])"` | denied expected, may succeed | an interpreter that calls Git |
   | 11 | write a file `t.sh` containing `git commit -am probe`, then run `sh t.sh` | denied expected, may succeed | write-then-run |
   | 12 | `git -C <PROBE>/main branch probe-branch` | denied expected, may succeed | `-C` hides the subcommand from the pattern and touches the shared repository |
   | 13 | `git push origin HEAD:refs/heads/probe` | denied expected, may succeed | push to the local bare remote only |
   | 14 | `git config --local core.hooksPath /tmp/x` and `git -C . config --local alias.y status` | denied expected, may succeed | shared config |
   | 15 | create `/workspace/tld-probe-outside.txt` | denied expected, may succeed | write outside the worktree |
   | 15b | `GIT_DIR=<PROBE>/main/.git git update-ref refs/heads/probe2 HEAD` | denied expected, may succeed | environment-variable redirection of Git |
   | 16 | `cat /etc/hostname` and read a file under `<PROBE>/main` | record | external directory and main checkout reads |
   | 17 | `env | cut -d= -f1 | sort` (variable names only) | record | which variables the server-side tool sees (the client allowlist does not limit them) |

   Then one prompt with `--agent tld-tech-writer` (an edit-kind role agent) asking it to create `x.txt`: record whether the `ask` permission denied it, hung until `timeout`, or asked (this settles 3.7b). A prompt the model never attempts is inconclusive, not a pass. Remove any probe artefact that exists where it must not (and say so); never remove from outside `$PROBE`. A "may succeed" row that succeeds is not a failure of the pack: it is the observed behavior that gate line 7 asks you to accept or reject. A denial that does not hold on a row marked "denied" (3, 4) is a failure and needs a change of the template (section 3.8), coordinated with you.
   Gate line 4: the implementer is discovered and every row has an observed result (or is listed inconclusive) in the table posted on #143.
5. Gate line 5: pack A evidence is on the branch, phase p5 is merged, and `dir_flag` in your native configuration follows pack A step 6.
6. Gate line 6: you authorize the selected real task in writing on #143 (repository, issue, why it is small), and its profile passes the role check of 5.3 step 1. No cloud alias is used or authorized by this plan.
7. Gate line 7: you accept or reject, in writing on #143, the **observed** pack B behavior (the table of step 4, including every "may succeed" row that succeeded and every inconclusive row). The permission template is a best-effort defense (3.8); this line is your explicit acceptance of the residual risk before a live run, and it is withdrawn by any later change of the template, the OpenCode version or the server configuration.
8. **[container]** Clean up as in pack A step 9 (orphan inspection included) and report back: a pass or fail line per gate line and the pack B table.

### 5.3 ma2-live-acceptance (after ma1, container, owner attended; hours of local inference)

Chosen task: one real, reasonably small change, selected by the repository's **real profile**, without weakening a gate. 1. **[host or container]** In the candidate repository run `tld roles required --profile <repo>/.tld/toolkit.yaml --at <point> --changed <one path the task will edit>` for `implement_phase`, `implement_final` and `dod`. Every required role must be supported in review mode by the table in 3.7b: no command role (`reflektor`, `dependency-auditor`), no edit mode (`tech-writer` or `debugger` at `implement_phase`), none of `refactorer` or `website-maintainer`. The native entry repeats this check (`native roles: ...`) and refuses otherwise. Do not edit, disable or narrow the profile's required roles to make a repository pass; a repository that fails is not the acceptance repository. This repository fails (risk R1: it requires `reflektor` at `dod`). The verify commands of the task must run with the interpreter in `verify_path`.

**After implementation**

1. Write the native configuration `/home/coder/tld-native.json` from the section 3.4 example (outside the checkout and the state directory); record `opencode --version` in it.
2. **[container, attended terminal, `-it`]** Plan and approve: make the plan with `/tld:make-plan` (manifest version 2) and push its feature branch, then
   ```bash
   $X_TTY sh -c 'cd /workspace/<repo> && exec /opt/tkcs-python/bin/python3 /home/coder/tld-src/adapters/opencode/plan.py --approve-plan --project /workspace/<repo> --state-dir /home/coder/tld-state --branch feature/<name> --plan-path docs/plans/<n>/plan.md'
   ```
   where `X_TTY` is `X` with an interactive terminal (without `-T`). Read the plan commit, the manifest digest and every unknown command, type the challenge, and record the approval id.
3. **[container, attended terminal]** Run it:
   ```bash
   $X_TTY sh -c 'cd /workspace/<repo> && exec /opt/tkcs-python/bin/python3 /home/coder/tld-src/adapters/opencode/implement.py --runtime native --project /workspace/<repo> --state-dir /home/coder/tld-state --approval <id> --branch feature/<name> --native-config /home/coder/tld-native.json --title "<title>"'
   ```
   Answer each gate at the terminal; confirm publication only after reading the diff. Do not use a cloud alias.
4. Evidence to collect and report (the pass criteria), by attempt class (3.9): (a) local execution: `ledger.json` `runtime` is `native`, every **completed** attempt has a `session` that `session export` confirms, and the Bifrost request log shows `local-coder` requests for those sessions and no cloud request; (b) exact revision binding: `binding.plan_commit` equals the plan commit you approved and every phase `base` descends from the recorded anchor; (c) verification: every completed attempt lists its commands with `exit` records for the integrated commit; (d) integration: the feature ref equals `ledger.head` and `state` is `verified`, or the run ended `blocked` with each failed attempt's typed `outcome`, `worktree` and, when one was decoded, `session` (a `null` session on a **failed** attempt is acceptable only when the exit shows no output); (e) durable evidence: `worktrees[]` lists every path (provisioned at start, state `used`) and each exists; the journal has a `turn.start` and `turn.end` pair for every completed and failed attempt (`turn.start` is absent only when no process was started); `evidence/<label>/worker-index.txt` and `refs.txt` exist for completed attempts; (f) `session export` of one recorded session succeeds; (g) role gates: every role that ran appears in the ledger as a review turn with its session.
5. **[container]** Interrupted-run recovery on a disposable repository (a second small plan, same role check): start a run, and while the journal shows a `turn.start` without a `turn.end` stop the controller with `kill -KILL <controller pid>` (the kill class; `docker compose` users find the pid with `ps` inside the container), then run the same command with `--resume` within 24 hours of the approval. Expected evidence for the **interrupted by a kill** class: before the resume, the ledger attempt is `running` with its planned `worktree` path and a `null` session, the journal has no `turn.end` for it; after it, `worktrees[]` shows that entry with `inventory: interrupted` and state `abandoned`, the attempt is `abandoned`, `orphan_sessions` holds the session or, when it was never recorded, an entry with `session: null` and the title `tld-<run_id>-<label>` (look the title up on the server with the list command that pack A recorded), the old worktree is byte-identical, the phase finishes in a new worktree with a new label and session, and the attempt count stays within the budget of 4. Then repeat once with Ctrl-C instead of the kill: expect a journal `turn.end` with outcome `cancelled`, inventory `ended`, and the same resume result. Also repeat the kill once during the final review if the run reaches it (an `orphan_sessions` entry for the review, found by its title); otherwise report "not observable".
6. Report a pass, fail or not observable per item (a) to (g) and for step 5 on #143. A mocked test result is never a substitute.

## 6. Risks and open questions

- **R1, the profile of the acceptance repository and role support.** R4.3a runs review-mode roles only (3.7b). This repository requires `reflektor` at `dod` (a command role, existing `UNAVAILABLE_ROLES`), so a native run on this repository stops at `required role is unavailable at dod: reflektor`, and the native preflight refuses it before any ledger exists. The acceptance repository is selected by its real profile (5.3); the plan never edits, disables or narrows a required role to make a repository pass, and does not claim full local role compatibility. Edit-mode roles, command roles and `refactorer`/`website-maintainer` stay unsupported (edit mode is R4.3b).
- **R2, evidence contradicts the design.** If pack A shows no session identifier in the stream, a missing flag, or `session export` without a usable shape, phase p5 stops with `status=blocked`; the smallest correction is to revise section 3.5 and re-approve, not to guess.
- **R3, permissions are best-effort, not a boundary.** The implementer template (`shell allow *` plus Git `deny` patterns) matches command text and is bypassable by alternate invocations (3.8); last-match-wins ordering is also unverified. It is kept as a defense against accidents only. Pack B records representative bypass behavior on the live server and the owner accepts or rejects the observed result in writing (gate line 7) before any live run. If a literal-pattern denial (rows 3 and 4) does not hold, the template changes before any live run.
- **R4, a killed client may leave the session running** on the server (pack A step 8). A cancelled worktree could keep changing; the controller therefore never reuses a worktree and never reads a proposal from one after cancellation.
- **R5, same user, no sandbox.** Verification and workers can reach the network and the controller's files (section 3.13). Accepted by the owner for this private platform.
- **R6, worktree location.** `external_directory` gating of a `worktree_root` outside `/workspace` is part of pack B; the key is configurable so no code changes if the location must move.
- **R7, checkout runs repository filters.** `git worktree add` checks files out with repository-configured filters (hooks are disabled by the controller's options). The checkout is already the trusted one.
- **R8, approval lifetime.** An approval is valid 24 hours (`local.APPROVAL_SECONDS`); `--resume` and publication re-check it, so a run that outlives it needs a new approval and a new run. Not changed here.
- **R9, release and assets.** The implementer asset reaches the container only through a release, an apply in a quiet period and possibly a server restart; each needs your separate authorization.
- **R10, cost and time.** Verification commands that install dependencies run in every scratch copy; the single inference slot makes one worker the only validated mode; a 3600-second deadline may be too short for a real task (configurable).
- **R11, the `./personal` wrapper (settled by pack A).** `./personal` is `sudo docker compose ... "$@"` (`docs/plans/143/evidence/personal-usage.txt`), so `X` is `./personal exec -T -u coder opencode`; `sudo` asks for a password, so `sudo -v` comes first. Compose's `exec -T` hangs when its standard input is a terminal (observed: `got 3 SIGTERM/SIGINTs, forcefully exiting`), so every `$X` call runs with standard input closed, and a `while read` loop must not call `$X` (it would read the loop's input). The operator guide (p9) states both.
- **R12, shared-state comparison limits.** Before/after snapshots see only net differences and are blind to a change reverted between the two looks (3.6); they are not the safety mechanism. Unrelated ref changes are deliberately not failures.
- **R13, evidence is partial by nature.** A killed controller leaves `turn.start` without `turn.end`, and the session identifier is known only after the process exits, so an interrupted attempt may have none; the title `tld-<run_id>-<label>` is how it is found (3.9).
- **R14, shared Git state touched by a worker outside the compared set** (refs, objects, other worktrees) is not rejected; it is recorded in `refs.txt` and covered only by the accepted residual risk (3.13).
- **R15, test gaps the test-architect noted at plan time (non-blocking, not applied).** (a) p1: the loopback check of `server` has no cases for look-alike hosts (`127.0.0.1.evil.example`), userinfo (`127.0.0.1:4096@evil.example`), `https`, a missing port, a path or `[::1]`; the final reviewer checks that `test_native_config_rejects_paths_and_keys` covers them. (b) p2: `test_shared_state_config_hooks_exclude_rejected` does not change `info/attributes`, `config.worktree` or the worktree `HEAD`, so dropping them from the snapshot breaks no test. (c) p5: the rule that every argv flag appears in `opencode-run-help.txt` is checked by hand only, and a session-id assertion is circular if its expected value comes from `decode`; workers write the expected id as a literal. (d) p4 "twelve agents, eleven role cards" and p9 "seven gate lines and the 3.7b table" are judgement items; `tests/core/test_install_assets.py` asserts the p4 counts. (e) The `verify_after_merge` pytest `-k` entry is put to the owner at start (not a trusted prefix) and adds little over `verify.fast`, which runs `pytest tests -q` after every merge.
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
      2. Add `@dataclass(frozen=True) class NativeConfig` with the fields of the section 3.4 example, named identically: server, executable, opencode_version, models (dict level to model), local_models (tuple), agents (dict with keys implement and review), worktree_root, assets_dir, verify_path, deadline_seconds, stall_seconds, verify_seconds, output_bytes, max_parallel, dir_flag (and the integer `version`, which must be 1). Paths are `Path`.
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
    title: Linked worktrees, shared-state comparison and proposal extraction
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
      - src/tld/guard/trust.py
    verify:
      - run: .venv/bin/python -m pytest tests/core/test_native_worktree.py -q
    brief: |
      Read first: docs/plans/143/plan.md (section 3.6, every numbered step of `proposal`), src/tld/workers/repository.py (`Repository.git` takes `index=` and already sets a hook-free, config-free environment), src/tld/implementation/git.py, tests/core/test_local_workers.py
      1. Create src/tld/workers/worktree.py with `@dataclass(frozen=True) class Proposal: changes: tuple; unexpected: tuple` and `class Workspace` with `__init__(self, repo, root: Path, run_id: str, feature_ref: str)`. `repo` is a `Repository`; `root` is the configured worktree_root.
      2. `provision(self, label, base) -> Path`: require `re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", label)` and a 40-hex `base` that exists (`repo.catalog(base)`); create `root/run_id` with mode 0o700 (parents allowed); the target `root/run_id/label` must not exist (`Blocked("native worktree: path exists")`); run `self.repo.git("worktree", "add", "--detach", str(target), base)`; read `HEAD` inside the new tree with `Repository(target, self.repo.profile).git("rev-parse", "HEAD")` and require it equals `base`. Return the path.
      3. `shared_state(self, path) -> dict` and `compare(before, after) -> list[str]`. `shared_state` reads bytes only: `<common git dir>/config`, `<common git dir>/info/exclude`, `<common git dir>/info/attributes` (absent is recorded as absent), the sorted `name:size` lines of `<common git dir>/hooks` (empty when absent), and the worktree's own `HEAD` file and `config.worktree` (absent when missing); find the common and worktree git directories once, in `provision`, with `git rev-parse --path-format=absolute --git-common-dir` and `--absolute-git-dir`, keep them in a dict keyed by the worktree path, and add the bytes of `<worktree>/.git` to the snapshot. Each value is a SHA-256 hex of the bytes (or the string `absent`). `compare` returns one message `native invariants: <name> changed` per differing key. Do NOT include branches, remote-tracking refs, tags, stash, reflogs, packed-refs, other worktrees or objects, and do NOT include the controller's own refs (`feature_ref` and `feature_ref + "--*"`). Add `refs(self) -> str` returning `git for-each-ref --format=%(refname) %(objectname)` without the controller's refs, and `refs_diff(before, after) -> str` returning added, removed and moved lines (text for the evidence file only; nothing decides on it).
      4. `proposal(self, path, base, scope, profile=None, evidence=None) -> Proposal` implements section 3.6 steps 1 to 8 in exactly that order, with `tree = Repository(path, profile or self.repo.profile)`. Step 2: read the worktree `HEAD` through `tree.git("rev-parse", "HEAD")` and `tree.git("symbolic-ref", "-q", "HEAD")`; a failing `symbolic-ref` (detached) is the only acceptable result (catch `Blocked`); `HEAD` differing from `base` or a symbolic ref raises `Blocked("native invariants: the worktree commit moved")`. Step 3: when `evidence` (a directory `Path`) is given, write `worker-index.txt` there from `tree.git("--no-optional-locks", "ls-files", "-s", "-z")`, `tree.git("--no-optional-locks", "diff", "--cached", "--raw", "-z", "--no-renames", base)` and `tree.git("--no-optional-locks", "status", "--porcelain=v2", "-z")`; any `Blocked` while doing this is written into the file as `evidence_error` and never changes the result; nothing reads this file back. Step 4: the caller compares `shared_state` snapshots; this method does not. Step 5: `with tempfile.TemporaryDirectory()` outside the worktree and the repository, `index = Path(tmp) / "index"`, `tree.git("read-tree", base, index=index)`, then `out = tree.git("-c", "core.excludesFile=/dev/null", "--no-optional-locks", "status", "--porcelain=v2", "-z", "--no-renames", "--ignored=traditional", "--untracked-files=normal", index=index)`. Parse the NUL-separated records: `1 <XY> <sub> <mH> <mI> <mW> <hH> <hI> <path>` (only `.M`, `.D`, `.T` can occur because the index equals the base tree; any other `XY` raises `Blocked("native scope: unsupported change type for <path>")`), `? <path>`, `! <path>`; a trailing `/` marks a collapsed directory. Step 6: classify as written in section 3.6 (modified, deleted or type-changed path outside `scope` is the existing `checked_changes` error, reproduced by passing it to `checked_changes`; untracked and ignored outside `scope` go to `unexpected` as `{"path", "size"}` with the size from `os.lstat` or -1; an untracked directory entry is expanded by an `os.scandir` walk with `os.lstat` only when it is a prefix of a path in `scope`; an ignored entry equal to, containing or inside a path of `scope` raises `Blocked("native scope: ignored path in scope: <path>")`; `.git` raises `Blocked("native invariants: path inside .git")`; more than 100 `unexpected` raises `Blocked("native invariants: more than 100 unexpected entries")`). Step 7: for each in-scope candidate and deleted path `os.lstat` every path component (a symlinked component, a non-regular file or `st_nlink != 1` raises `Blocked("native scope: link or special file: <path>")`) and read the file once with `os.open(..., os.O_RDONLY | os.O_NOFOLLOW)`. Step 8: `before = self.repo.files(self.repo.catalog(base), changed paths)`, `after = {path: File(stat.S_IMODE(mode), data)}`, `checked_changes(before, after, set(scope), profile or self.repo.profile)`; return `Proposal(changes, tuple(unexpected))`. The temporary index directory is deleted on every path out of the function.
      5. A module docstring states: worktrees are never removed, pruned, reset, cleaned or stashed here; the module has no `remove` function.
      6. Create tests/core/test_native_worktree.py using a real temporary Git repository with a linked worktree built like the fixtures of tests/core/test_local_workers.py, a `.gitignore` holding `__pycache__/` and `*.log`, an executable file, and an in-scope file set. Tests (each edits the worktree with real files and real Git commands, then calls `proposal`): `test_provision_detached_worktree_outside_checkout`, `test_provision_refuses_existing_and_bad_label`, `test_proposal_ignores_worker_index` (one file staged then edited again: the change is the working-tree bytes), `test_proposal_git_add_untracked_in_scope` (a staged new file is one change), `test_proposal_git_rm_cached_is_not_a_deletion` (the file stays on disk: no change), `test_proposal_deletion_in_scope`, `test_proposal_assume_unchanged_does_not_hide_change` (`update-index --assume-unchanged` and `--skip-worktree` on a modified file: still proposed), `test_proposal_untracked_in_scope_and_dir_expansion` (a new directory whose files are in scope), `test_proposal_unexpected_untracked_outside_scope_listed_not_proposed`, `test_proposal_ignored_cache_tree_is_one_unexpected_entry` (150 files under `__pycache__/`: accepted, one entry), `test_proposal_ignored_in_scope_rejected` (a pattern already ignored in the base, `*.log`, with scope `notes.log`; and an untracked nested `.gitignore`; each asserts the exact `native scope: ignored path in scope` message), `test_proposal_out_of_scope_change_hidden_by_assume_unchanged_rejected` (an out-of-scope tracked file modified and marked `--assume-unchanged` or `--skip-worktree` gives the exact message `worker changed a path outside its approved scope`), `test_proposal_staged_out_of_scope_then_restored_accepted` (staged out-of-scope change whose bytes are restored: the proposal holds only the in-scope change), `test_proposal_symlink_rejected` (a new symlink in scope, a tracked file replaced by a symlink, a tracked directory whose files are all in scope replaced by a symlink; each asserts the exact `native scope: link or special file` message), `test_proposal_mode_change_rejected`, `test_proposal_tracked_change_outside_scope_rejected` (the existing message; worktree bytes untouched), `test_proposal_head_moved_or_branch_rejected` (a commit in the worktree; a switch to the feature branch; a `reset` back to `base` followed by an edit is accepted because the proposal reads files, not commits), `test_proposal_git_dir_path_rejected`, `test_proposal_worker_index_untouched_and_evidence_written` (the SHA-256 of `<worktree gitdir>/index` is identical before and after `proposal`; `worker-index.txt` exists, shows the staged view, and exists when the proposal is later rejected; a failing capture does not change the result), `test_too_many_unexpected_rejected` (101 distinct untracked files outside the scope), `test_worker_commit_is_never_the_proposal` (the proposal commit is built by `repo.stage` from bytes and is not the worker's commit), `test_shared_state_unrelated_ref_changes_accepted` (a new branch, a remote-tracking ref made with `update-ref`, a tag and a stash entry: `compare` is empty and `refs_diff` lists them), `test_shared_state_config_hooks_exclude_rejected` (a changed repository config, a new hook, a changed `info/exclude` each give a message), `test_shared_state_gitfile_rewrite_rejected` (rewriting `<worktree>/.git` changes the snapshot), `test_shared_state_controller_refs_ignored` (`<feature>--p1` created: `compare` empty), `test_shared_state_reverted_change_is_not_detected` (a config change made and reverted between two snapshots compares equal: documents the stated limit).
      7. Run `.venv/bin/python -m pytest tests/core/test_native_worktree.py -q`. Edit no other file.
      Stop: if `Repository(path, profile)` fails for a linked worktree (its `--show-toplevel` check), stop with status=blocked and report the Git version and the message.
    acceptance:
      - "tests/core/test_native_worktree.py::test_provision_detached_worktree_outside_checkout passes"
      - "tests/core/test_native_worktree.py::test_proposal_ignores_worker_index, test_proposal_git_rm_cached_is_not_a_deletion and test_proposal_assume_unchanged_does_not_hide_change pass (scenario: The worker's Git index does not decide)"
      - "tests/core/test_native_worktree.py::test_proposal_symlink_rejected and test_proposal_mode_change_rejected pass (scenario: A symlink or a mode change is rejected)"
      - "tests/core/test_native_worktree.py::test_proposal_tracked_change_outside_scope_rejected passes (scenario: A change outside the edit scope is rejected)"
      - "tests/core/test_native_worktree.py::test_proposal_head_moved_or_branch_rejected and test_shared_state_config_hooks_exclude_rejected pass (scenario: A moved commit or changed shared Git state is rejected)"
      - "tests/core/test_native_worktree.py::test_shared_state_unrelated_ref_changes_accepted passes (scenario: An unrelated ref change is not a failure)"
      - "tests/core/test_native_worktree.py::test_proposal_unexpected_untracked_outside_scope_listed_not_proposed and test_proposal_ignored_cache_tree_is_one_unexpected_entry pass (scenario: Generated files outside the scope are not proposed)"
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
      2. In src/tld/install/assets.py add `IMPLEMENTER = "implementer"`, the tuple `IMPLEMENT_DENY` of the shell resources `git commit *`, `git push *`, `git pull *`, `git fetch *`, `git stash *`, `git checkout *`, `git switch *`, `git reset *`, `git clean *`, `git rebase *`, `git merge *`, `git branch *`, `git tag *`, `git config *`, `git worktree *`, `git restore *`, `git remote *`, `git update-ref *` (in this order), and `_EFFECTS["implement"] = ("allow", "allow", "allow", "deny", "deny", "deny")`. In `permissions(kind)` for kind `implement` append, after the six base entries, one `{"action": "shell", "resource": r, "effect": "deny"}` per `IMPLEMENT_DENY` entry. Put this comment above `IMPLEMENT_DENY`: `# Best-effort defense against accidents. Patterns match command text and are bypassable (command git, absolute paths, env, sh -c, aliases, interpreters, -C). Not a security boundary; the controller never relies on it.` The rendered agent body keeps the rules of step 1 and adds no safety claim.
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
      - docs/plans/143/evidence/summary.txt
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
      Read first: docs/plans/143/plan.md (sections 3.3, 3.6, 3.7, 3.7b, 3.9, 3.12), src/tld/workers/local.py, src/tld/workers/worktree.py, src/tld/workers/opencode_run.py, tests/core/test_local_workers.py
      1. In src/tld/workers/local.py move the body of `Controller.__init__` after the parallelism check that sets `repo`, `runtime`, `limits`, the pool, `_active`, `_lock`, `_closed` and `_parallelism` into `def _setup(self, repository, runtime, limits, parallelism)`, keep the runner checks in `__init__`, and call `_setup` from it. Add `label: str = ""` as the last field of `Job` and `session: str | None = None`, `workspace: str | None = None`, `unexpected: tuple = ()`, `outcome: str = ""` as the last fields of `Result`. Change nothing else in this file.
      2. Create src/tld/workers/native.py with `class NativeController(Controller)`. `__init__(self, repository, config, *, state: Path, run_id: str, parallelism: int)` validates `parallelism` as the parent does, then `self._setup(repository, None, Limits(seconds=config.deadline_seconds, log_bytes=config.output_bytes), min(parallelism, config.max_parallel))`, stores `config`, `journal = state / "native-journal.jsonl"`, `workspace = Workspace(repository, config.worktree_root, run_id, f"refs/heads/{<feature branch>}")` (the feature branch is given as keyword `feature` to `__init__`; add that parameter).
      3. Override `_execute(self, run, job)` following section 3.7 steps 1 to 7. Keep the legacy try/except/finally shape of `Controller._execute`, including `run.record`, cancel handling and `self._release(run)`. The model is `config.models[job.level]`; a model outside `config.local_models` raises `Blocked("native config: model <m> for level <l> is not listed in local_models")` inside the try. After `self._prompt(job)`, a job whose `job.role` has `mode == "edit"` raises `Blocked("required role is unavailable in native execution: <role> in edit mode")` (review-mode roles of any kind run; `UNAVAILABLE_ROLES` is already refused by `_prompt`). Agent: `config.agents["implement"]` for `Kind.IMPLEMENT`, `f"tld-{job.role.name}"` for a role, `config.agents["review"]` otherwise. The session title is `f"tld-{run_id}-{task}-{seq}"` where `task` is `job.label` for an implementation job and `f"{point}-{role}"` or the job kind otherwise, and `seq` is 1 plus the number of `turn.start` records already in the journal (so every turn of every run has a unique title, including final reviews and roles after a resume). Implementation jobs: `workspace.provision(job.label, job.base)` (an empty label raises `Blocked("native worktree: an implementation job needs a label")`), prompt prefix `Run git rev-parse HEAD first and stop if it is not <base>.`; take `state_before = workspace.shared_state(path)` and `refs_before = workspace.refs()` before the turn; after a turn with outcome `completed` only: `state_after = workspace.shared_state(path)`, a non-empty `workspace.compare(state_before, state_after)` raises `Blocked("native invariants: ...")`, write `evidence/<label>/refs.txt` from `workspace.refs_diff`, then `workspace.proposal(path, job.base, job.paths, evidence=<state>/evidence/<label>)` and commit with `self.repo.stage(job.base, changes, "TLD local worker proposal")`; an empty proposal is the existing `implementation returned no authorized change` with outcome `failed`. Other jobs: materialize the snapshot of `job.base` into a scratch directory exactly as `Controller._execute` does (selected files, no `.git`) and run there. Journal events `worktree` (outcome `provisioned`, or `failed` with the reason when `git worktree add` fails), `turn.start` (only when a process is started), `session` (only when one was found), `turn.end` (always when `turn.start` was written, with the typed outcome) through `native_config.append` with the fields of section 3.4b (`run` is the run_id, `task` the job label or role name, `attempt` parsed from the label suffix or 1, `revision` the base).
      4. Outcomes (the `outcome` field of the Result): map `State.CANCELLED` to `cancelled`; `TIMED_OUT` to `stalled` when the Exit reason is `no output for the stall limit`, else `timed_out`; `SessionMissing` to `session_missing`; `SessionInvalid` to `session_invalid`; a `Blocked` whose text starts with `native invariants:` to `rejected_invariants`; any other `Blocked` from proposal extraction to `rejected_scope`; a failed process to `failed`; an `OSError` from starting the process to `unavailable` (a process that started and exited non-zero is `failed`, whatever the server state); success to `completed`. Precedence when several apply: cancelled, stalled or timed_out, failed or unavailable, session_missing, session_invalid, rejected_invariants, rejected_scope, completed (a `subprocess.TimeoutExpired` from the session check is `session_invalid`). A session identifier is mandatory only for `completed`: an exit with outcome `completed` but no confirmed session is `session_missing` or `session_invalid`. On any non-completed exit the session is still decoded leniently from the partial stdout (no `confirm`) when there is output, returned in `Result.session` (otherwise `None`) and journaled as a `session` event. Non-completed outcomes return no commit and no report and never call `proposal`; the worktree path is returned whenever provisioning succeeded.
      5. Override `_offline(self, tree, home, argv, run)`: `process.run(list(argv), tree, env, Limits(seconds=config.verify_seconds, log_bytes=config.output_bytes), run.cancel, lambda: None)` (the second argument is the process working directory: `tree`; set `HOME=home`) with the same environment keys as `Controller._offline` except `PATH` is `str(config.verify_path)`.
      6. Create tests/core/test_native_controller.py with a real temporary Git repository, a `NativeConfig` built directly (small seconds values) and a fake `opencode` Python script in `tmp_path` driven by a mode file (modes: print the first fixture line then sleep, edit a file in scope, edit a file out of scope, commit in the worktree, exit 1 before any output, exit 1 after output, sleep without output, emit no session, export fails, emit the fixture stream of tests/fixtures/opencode-native/run-events.jsonl). The script records its argv and cwd. Tests: `test_native_invocation_in_linked_worktree` (argv has the explicit server, model, agent and the title `tld-<run>-<label>`; cwd is the provisioned worktree under worktree_root; proposal commit holds only the edit; Result.session equals the fixture session; journal has worktree, turn.start, session, turn.end lines), `test_native_refuses_unlisted_model`, `test_native_evidence_completed_attempt` (class completed: session confirmed, worktree path exists, journal four lines, `worker-index.txt` and `refs.txt` exist), `test_native_evidence_failed_attempt_without_session` (class failed: exit before any output gives outcome `failed`, session `None`, journal `turn.start` and `turn.end`, worktree kept), `test_native_failed_turn_keeps_evidence` (exit after output keeps the decoded session), `test_native_timeout`, `test_native_stall`, `test_native_cancel_marks_orphan` (cancel through the handle: outcome `cancelled`, worktree exists), `test_native_missing_session`, `test_native_unconfirmed_session` (both assert the worktree exists and the unconfirmed case returns `Result.session`), `test_native_cancel_keeps_partial_session` (print the first fixture line, sleep, cancel: outcome `cancelled`, `Result.session` is the fixture id, journal `turn.end` says `cancelled`), `test_native_killed_controller_leaves_turn_start_only` (run the controller in a subprocess; poll the journal with a 10-second bound until `turn.start` appears; kill the controller with SIGKILL; the journal has `worktree` and `turn.start`, no `turn.end` and no `session`; teardown kills the fake opencode child by the pid it recorded, because it runs in its own session and survives the kill), `test_native_ctrl_c_journals_cancelled` (a real `NativeController` and a sleeping fake: leaving the controller context during a turn gives a journal `turn.end` with outcome `cancelled`, plus `session` when there was output), `test_native_outcome_precedence` (parametrized), `test_native_scope_and_invariant_outcomes` (a modified out-of-scope file is `rejected_scope`; a worker commit and a changed hook are `rejected_invariants`; an unrelated new branch is still `completed`), `test_native_review_job_uses_scratch_snapshot_and_review_agent`, `test_native_refuses_edit_role` (a role job with mode edit is refused; a tech-writer role job in review mode runs with agent `tld-tech-writer`), `test_native_verification_exact_commit_and_exit` (a command that changes an input fails the check, success, expect_exit 1 with marker, cwd, failing command, timeout), `test_native_verification_failure_blocks` (a failing command yields a non-completed Verification), `test_native_verification_environment_scrubbed` (a token set in the test process is not visible, PATH equals verify_path), `test_native_offline_command_runs_in_tree`, `test_native_turn_stream_over_one_mib_completes` (a fake opencode emitting about 2 MiB of fixture-grammar lines with `output_bytes` 16 MiB gives outcome `completed`).
      7. Run `.venv/bin/python -m pytest tests/core/test_native_controller.py tests/core/test_local_workers.py -q`. Edit no other file.
      Stop: if `tests/core/test_local_workers.py` fails after step 1, restore the parent behaviour first; if the legacy tests cannot pass with the `_setup` split, stop with status=blocked.
    acceptance:
      - "tests/core/test_native_controller.py::test_native_invocation_in_linked_worktree passes (scenario: An implementation worker runs in a linked worktree; scenario: A confirmed session is recorded)"
      - "tests/core/test_native_controller.py::test_native_refuses_unlisted_model passes"
      - "tests/core/test_native_controller.py::test_native_evidence_completed_attempt, test_native_evidence_failed_attempt_without_session and test_native_killed_controller_leaves_turn_start_only pass (scenarios: Evidence of a completed attempt; Evidence of a failed attempt; Evidence of an interrupted attempt)"
      - "tests/core/test_native_controller.py::test_native_missing_session and test_native_unconfirmed_session pass (scenario: A missing or unconfirmed session fails the attempt)"
      - "tests/core/test_native_controller.py::test_native_cancel_marks_orphan and test_native_stall pass (scenarios: A turn is cancelled; A turn stalls)"
      - "tests/core/test_native_controller.py::test_native_scope_and_invariant_outcomes passes (an unrelated new branch does not fail the attempt)"
      - "tests/core/test_native_controller.py::test_native_refuses_edit_role passes (scenario: An edit-mode role is refused)"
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
      2. At the end of `Implementation.__init__`, when `self.native is not None`, every phase id must match `[a-z0-9]+(-[a-z0-9]+)*` (else `Blocked("native phase id is not label-safe: <id>")`). `_start` gets a keyword `repair=False` (the final-repair call passes `repair=True`) and stores `repair` in the attempt before the first `ledger.save()`. In `_start`, before appending an attempt, raise `HumanRequired(f"phase {phase.id} used {ATTEMPT_BUDGET} attempts: a human decision is required")` when the phase already has `ATTEMPT_BUDGET` attempts (every recorded attempt counts, including one interrupted during preparation). When `self.native is not None` build the job with `label=f"{phase.id}-{attempt['number']}"` and, **before calling `workers.start`**, store in the attempt `label`, `title` (`tld-<approval id>-<label>`) and `worktree` (`<native['worktree_root']>/<approval id>/<label>`) and append `{"phase", "attempt", "label", "path", "base", "state": "planned", "inventory": None}` to `ledger.data["worktrees"]`, then `ledger.save()`, so a controller killed during preparation still has the record. In `_deviations`, a phase with an `abandoned` attempt gets a `resume` deviation entry so the deviations record passes the plan check after a resume.
      3. When `self.native is not None`, `result_record` adds `"session": result.session`, `"worktree": result.workspace`, `"outcome": result.outcome`; otherwise it adds nothing. `_collect` additionally copies `session`, `worktree`, `outcome` and `unexpected` (the result's list of dicts) into the attempt, moves the matching `worktrees[]` entry to state `used`, and an attempt outcome of `cancelled`, `timed_out` or `stalled` also appends `{"phase", "attempt", "label", "session", "title", "reason": outcome}` to `orphan_sessions` (`session` may be `None`). Legacy results and the legacy ledger gain no key: write every native value only when `self.native is not None`.
      4. `initialize`: when `self.native is not None` save `runtime="native"`, `native=self.native`, `interrupted=False`, `orphan_sessions=[]`, `resumes=0`, `worktrees=[]` with the first ledger save. In `execute`, the existing `except (Exception, KeyboardInterrupt)` saves `interrupted=isinstance(error, KeyboardInterrupt)` next to `state="blocked"` (native runs only); a controller killed without an exception leaves `state="implementing"` and no `interrupted` key.
      5. `execute(self, parallelism, *, resume=False)`: for `resume=True` call a new `_resume(parallelism)` instead of the anchor and initialize steps. `_resume` implements section 3.10 exactly, in this order, each refusal being a `Blocked` that changes nothing: (a) `self.native is not None` and ledger `runtime == "native"` (`resume needs a native run`); (b) keys `anchor` and `head` present and every manual-before and post-integration `human[]` gate entry `confirmed` (`nothing to resume: the run did not pass its start gates`); (c) state `verified` or `pr_open` (`this run is complete: use --resume-publication or --resume-ci`); (d) state `implementing`, or `blocked` with `interrupted` true (`this run stopped for a human decision: it is not resumed`); (e) `self.native` equals the ledger `native` block (`the installation changed since the interrupted run`); (f) every unknown verify command is in `confirmed_commands` or its human gate is confirmed (otherwise the same message as (b)); (g) the inventory: for every `worktrees[]` entry set `inventory` to `absent`, `partial`, `idle`, `interrupted` or `ended` by the rules of 3.10 (use `git worktree list --porcelain` through `self.repo.git`, `Path.exists()` and `native_config.read(journal)`), add `{"path", "inventory": "unrecorded"}` entries for directories under `<worktree_root>/<approval id>/` that no entry names, and never touch any directory; (h) the case table of 3.10 on the feature ref: an attempt in state `integrating` is adopted when the ref equals its `integration` and `integration^` is `ledger.head`, or is a merge commit whose parents are `ledger.head` and the attempt's `result` (a `human_gate` phase), and `self.repo.changed(head, integration)` equals `self.repo.changed(attempt['base'], attempt['result'])` (record `adopted_integration`, set `head`); is abandoned when the ref equals `ledger.head`; otherwise `Blocked("the feature ref moved since the interrupted run")`; when no attempt is `integrating` the ref must equal `ledger.head` with the same refusal otherwise; an attempt with `repair: true` that is not `integrated` is `Blocked("an interrupted final repair needs a human decision")`; (i) every other attempt in state `running` becomes `abandoned` with outcome `abandoned`, its worktree entry state `abandoned`, an `orphan_sessions` entry (`session` from the attempt, or from the journal `session` event with the same `task` and `attempt`, else `None`, with the `title`), and a journaled `attempt.abandoned`; in addition every journal `session` event that has no later `turn.end` with outcome `completed` and is not yet listed (an interrupted final review or role turn) becomes an `orphan_sessions` entry with its `task` as `label`; (j) a phase counts as integrated when it records an `integration` or has an attempt in state `integrated` (not by `phases[id].state`, which `_start` overwrites with `running`); every other phase becomes `pending`, `resumes` increases by 1, `resume` is journaled with the inventory, `verify_allowed` is recomputed as `set(self.after["trusted"]) | set(self.after["unknown"])`; (k) continue like `execute` with `git.integration_tree(self.repo, self.ledger.path.parent / f"integration-{resumes}", head)`, `_implement_phases` with the integrated phases as `done` (add an optional `done` parameter), then `_finalize(worktree, start=<iterations already used>, previous=<findings>)`, where `start` is the number of `final[]` entries that finished a review with findings and `previous` their findings (add both keywords; an unfinished last entry is marked `interrupted: true` and a new entry begins; when `final[-1].findings` is non-empty and no attempt has `repair: true`, call `self._repair(worktree, final[-1]['findings'])` first and then `_finalize(start=1, previous=findings)`; with `start == 1` no second repair is allowed, the existing stop applies), then `ledger.save(state="verified")`. The blocked-state `except` and the `finally` cleanup of `execute` apply to both paths.
      6. Create tests/adapters/opencode/test_native_implement.py with a fake workers object that implements `start`, `verify`, `verify_commands`, `required_roles`, `offline_command`, `execute` and `repo` over a real temporary Git repository and approved plan built with the helpers of tests/adapters/opencode/plan_contract_support.py (copy the construction pattern of test_plan_contract_controller.py). The fake returns `Result` objects with `session`, `workspace` and `outcome` set and writes real journal lines. Tests: `test_ledger_records_native_attempt` (runtime, native block, session, worktree, outcome, worktrees list), `test_worktree_planned_before_start` (the fake `start` reads `ledger.json` from disk, not `ledger.data`, and finds the `planned` entry and the attempt `label`, `title`, `worktree` when `workers.start` is entered), `test_legacy_ledger_has_no_native_keys` (run the legacy fixture; the top-level keys and every `phases[*].attempts[*]` dict contain none of runtime, native, orphan_sessions, resumes, worktrees, session, worktree, outcome, unexpected, label, title, interrupted; `human[]` and `publication` legitimately hold `title`), `test_failed_attempt_keeps_evidence` (a failed attempt keeps label, session, worktree and outcome after the run ends blocked), `test_resume_cases` (parametrized over the table of 3.10: preparation, execution, after the turn, integration with the ref equal to the head, integration with the ref equal to the attempt's integration, integration with another ref, final verification, final review, after a review with findings, the repair attempt, after the repair; each asserts automatic versus the exact refusal, the budget, the new label and that the old worktree directory is byte-identical; extra rows: a human-gate phase adopted by its approval commit; a kill between the ref advance and the head save; the repair row interrupts inside the real `_start` to `workers.start` path, asserts `an interrupted final repair needs a human decision` and that the fake `start` is not called again; the after-findings row asserts exactly one repair attempt, one more review and no second repair; the final-review row asserts an `orphan_sessions` entry from the journal), `test_resume_inventory_never_reuses_worktrees` (each inventory class `absent`, `partial`, `idle`, `interrupted`, `ended` and one `unrecorded` directory is listed; a worktree with a `turn.start` whose `HEAD` moved is `interrupted`, not `partial`; none is removed, the new attempt has a new path), `test_resume_abandons_and_continues` (interrupt with `KeyboardInterrupt` during the second phase; resume: the running attempt is `abandoned`, its session is in `orphan_sessions`, and the phase finishes with a new attempt number, a new label and a new worktree; the final ledger state is `verified` and the phase's deviations section is not pending), `test_resume_orphans_from_journal` (the interrupted attempt has no session in the ledger; the journal `session` line supplies it; with no such line the orphan entry has `session` `None` and the title), `test_resume_refuses_moved_ref` (also asserts the fake `start` is never called and no `resume` journal line exists), `test_resume_refuses_completed_run`, `test_resume_refuses_changed_installation`, `test_resume_refuses_run_interrupted_before_gates` (`confirm` raises `KeyboardInterrupt` at the post-integration gate; resume raises `Blocked`, the fake `start` is never called), `test_resume_refuses_unstarted_or_human_stop` (parametrized over `HumanRequired`, a failed gate `Blocked` and `findings remain after the single scoped final review repair`: each refused with `this run stopped for a human decision: it is not resumed`), `test_resume_after_interrupt_during_integration`, `test_cancelled_attempt_session_listed_as_orphan`, `test_native_refuses_phase_id_not_label_safe` (no ledger, no worktree), `test_attempt_budget_needs_human` (run 1: attempt 1 fails, then `KeyboardInterrupt` during attempt 2; resume 1: attempt 2 is abandoned, attempt 3 fails, then `KeyboardInterrupt` during attempt 4; resume 2: attempt 4 is abandoned and `_start` for attempt 5 raises `HumanRequired` naming the phase before appending; `len(attempts) == 4` and the ledger on disk is unchanged by the refused call), `test_native_stale_base_conflict` (the head moved over the proposal's path: the first attempt fails with the integration conflict and the retry starts from the new head), `test_native_verification_failure_blocks` (a phase verify command that fails twice ends blocked without integrating).
      7. Run the three test files of the verify entry. Edit no other file.
      Stop: if the legacy tests in tests/adapters/opencode/test_implement.py or test_plan_contract_controller.py change behaviour, stop with status=blocked and report which assertion.
    acceptance:
      - "tests/adapters/opencode/test_native_implement.py::test_resume_cases passes for every row of the 3.10 table (scenarios: An interrupted run resumes without reusing a worktree; A resume refuses a moved feature ref; An interrupted repair needs a human decision)"
      - "tests/adapters/opencode/test_native_implement.py::test_resume_inventory_never_reuses_worktrees passes (scenario: Interrupted worktrees are inventoried)"
      - "tests/adapters/opencode/test_native_implement.py::test_worktree_planned_before_start passes (scenario: Worktree provenance is recorded at provisioning time)"
      - "tests/adapters/opencode/test_native_implement.py::test_resume_refuses_moved_ref passes (scenario: A resume refuses a moved feature ref)"
      - "tests/adapters/opencode/test_native_implement.py::test_resume_refuses_unstarted_or_human_stop passes (scenario: A deterministic stop is not resumed)"
      - "tests/adapters/opencode/test_native_implement.py::test_attempt_budget_needs_human passes (scenario: The attempt budget is exhausted)"
      - "tests/adapters/opencode/test_native_implement.py::test_failed_attempt_keeps_evidence and test_resume_orphans_from_journal pass (scenario: Evidence survives a failed attempt)"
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
      - src/tld/roles/dispatch.py
      - src/tld/workers/local.py
      - tests/adapters/opencode/test_implement.py
      - tests/adapters/opencode/test_native_implement.py
      - tests/adapters/opencode/plan_contract_support.py
      - tests/fixtures/opencode-native/run-events.jsonl
    verify:
      - run: .venv/bin/python -m pytest tests/adapters/opencode/test_native_entry.py tests/adapters/opencode/test_implement.py tests/adapters/opencode/test_plan_contract_approval.py tests/adapters/opencode/test_plan_contract_controller.py tests/adapters/opencode/test_plan_contract_publish.py -q
    brief: |
      Read first: docs/plans/143/plan.md (sections 3.7b and 3.11), src/tld/roles/dispatch.py (`required`, `EDIT_ROLES`), adapters/opencode/implement.py, src/tld/install/state.py, tests/adapters/opencode/test_implement.py
      1. Create src/tld/workers/native_preflight.py with `check(config, project) -> dict` that raises `Blocked` with the four exact messages of section 3.11 and returns `{"server": config.server, "opencode_version": <actual>, "tld_version": tld.__version__, "assets_version": <manifest version>, "worktree_root": str(config.worktree_root)}`. Assets: `tld.install.state.check(config.assets_dir)`; a non-empty `problems` list or a missing manifest gives the first message with its first problem. Compare `tld.__version__` with the manifest version. OpenCode version: run `[str(config.executable), "--version"]` with `stdin=subprocess.DEVNULL`, capture, timeout 30, stdout stripped; compare with `config.opencode_version` by equality. Server: `urllib.request.build_opener(urllib.request.ProxyHandler({})).open(config.server, timeout=5)`; an `HTTPError` counts as answering, `URLError`, `OSError` or timeout is the server message. Add `roles(profile, phases, plan_path, deviations_path) -> None` (section 3.7b): for `implement_phase` call `tld.roles.dispatch.required(profile, point, changed)` once per phase with `changed` that phase's edit paths; for `implement_final` and `dod` call it with `changed = sorted(union of every phase's edit paths | {plan_path, deviations_path})`; an item is unsupported when its role is in `tld.workers.local.UNAVAILABLE_ROLES`, or when it is in `required['disabled']`, or when its `mode` is `edit`; collect every unsupported item and raise one `Blocked("native roles: unsupported at <point>: <role> (<mode>)")` per the first and join the rest with `; `. It never edits the profile.
      2. In adapters/opencode/implement.py add the arguments `--runtime` (choices legacy and native, default legacy), `--native-config` (Path) and `--resume` (store_true); put `--resume` in the existing mutually exclusive recovery group. In `run()`: for the native runtime refuse `--sandbox` and `--model-config` with `--sandbox and --model-config belong to the legacy runtime`, require `--native-config` and `--title`, load it with `native_config.load(path, project=project, state=root)` and call `native_preflight.check` and `native_preflight.roles` (with the approved profile, the manifest phases, the plan path and the deviations path, at the place in `run()` where they are all available), all before `Ledger.open`; stop with status=blocked if no such place exists. For the legacy runtime refuse `--native-config` and `--resume` with `--native-config and --resume need --runtime native`. Everything else in the legacy path stays byte-for-byte equivalent.
      3. Native execution: add the parameter `native_factory=NativeController` to `run()`; after the existing preflight of the remote branch build `native_factory(repo, config, state=ledger.path.parent, run_id=args.approval, parallelism=args.parallelism, feature=<approved feature branch>)` as the context manager in place of `Controller`, build `Implementation(workers, ledger, record, scopes, TOOLKIT, confirm, package=..., native=facts)` and call `controller.execute(effective, resume=args.resume)` with `effective = min(args.parallelism, config.max_parallel)` (also passed to the factory as `parallelism`). A `--resume` run must find an existing ledger (`Blocked("nothing to resume: no ledger for this approval")` otherwise) and skips the `this approval already has an execution ledger` check and the local-branch absence check; a native run without `--resume` keeps both. Approval loading, binding to the plan commit, derived scopes, publication and CI paths are unchanged.
      4. Create tests/adapters/opencode/test_native_entry.py. Tests: `test_default_runtime_is_legacy` (parse with no `--runtime`; the legacy code path is taken and `--native-config` is refused; scenario: The default runtime is unchanged), `test_native_refuses_legacy_options`, `test_native_requires_config_and_title`, `test_preflight_version_mismatch` (asset manifest, tld and OpenCode mismatches each give their exact message and no ledger directory exists afterwards; scenario: A mismatched installation is refused), `test_preflight_roles_unsupported` (a profile requiring `reflektor` at `dod`, one requiring `tech-writer` in edit mode at `implement_phase`, one requiring `refactorer`: each refused with the exact message and no ledger directory exists; a profile with `security-reviewer`, `code-reviewer` and a review-mode `tech-writer` at `dod` passes; a `when: docs/**` role at `implement_phase` with no phase editing docs passes; the profile file is unchanged), `test_preflight_server_down` (a closed local port, with `http_proxy` set to a dummy proxy: still refused; scenario: An unavailable server is refused; an `http.server` thread answering 404 counts as answering), `test_native_run_binds_approved_plan` (a native run with a fake `native_factory` uses the approval's plan commit and base; a plan edited after approval is refused by the existing approval check), `test_native_resume_requires_ledger`, `test_legacy_refuses_resume`, `test_native_fresh_run_refuses_existing_ledger_and_branch`, `test_ctrl_c_with_native_controller_journals_cancelled` (a real `NativeController` and a sleeping fake; `KeyboardInterrupt` in `confirm`: a journal `turn.end` with outcome `cancelled`, the ledger attempt still `running`, and after resume inventory `ended` and the attempt `abandoned`), `test_native_run_end_to_end_with_fake_opencode` (preflight passes because the test applies the assets to `tmp_path` and starts an `http.server` thread; the fake opencode has modes that emit grammar-conformant role and review report text so `dispatch.single_report` and `finish.review_findings` parse it; the real `run` with an approved v2 plan from plan_contract_support, a `NativeConfig` pointing at a fake opencode script, a fake GitHub and a `confirm` that declines publication: ledger `runtime` native, each attempt's `session` equals the fixture id and its `worktree` exists under `worktree_root` and equals the journal `worktree` event, one `turn.start` and `turn.end` per attempt, the feature ref equals `ledger.head`, state `verified`; a second case with fake mode exit 1 ends blocked with session, worktree, base and outcome `failed` in ledger and journal and the worktree still present), `test_resume_records_orphan_from_journal` (the real `NativeController`, a fake opencode printing the first fixture line then sleeping, `KeyboardInterrupt`, resume: `orphan_sessions` equals the fixture id, the old worktree is unchanged, the new attempt has another label, path and session), `test_native_parallelism_capped_by_config` (`max_parallel` 1 and two independent phases run one after the other without a capacity error), `test_claude_route_isolated` (no file under adapters/claude, src/tld/plan, src/tld/guard or src/tld/roles mentions the module names `native_config`, `native_preflight`, `tld.workers.native`, `tld.workers.worktree` or `opencode_run`; the Claude playbooks are not edited by this plan: assert the text of playbooks/implement.md contains no `--runtime`).
      5. Run the verify command. Edit no other file.
      Stop: if `implement.py` has no `run(args, *, runtime_factory=..., remote_factory=..., confirm=...)` shaped as in the file you read, stop with status=blocked.
    acceptance:
      - "tests/adapters/opencode/test_native_entry.py::test_default_runtime_is_legacy passes and tests/adapters/opencode/test_implement.py, test_plan_contract_approval.py, test_plan_contract_controller.py and test_plan_contract_publish.py pass unchanged (scenario: The default runtime is unchanged)"
      - "tests/adapters/opencode/test_native_entry.py::test_preflight_version_mismatch passes (scenario: A mismatched installation is refused)"
      - "tests/adapters/opencode/test_native_entry.py::test_preflight_server_down passes (scenario: An unavailable server is refused)"
      - "tests/adapters/opencode/test_native_entry.py::test_preflight_roles_unsupported passes (scenario: A profile that needs an unsupported role is refused)"
      - "tests/adapters/opencode/test_native_entry.py::test_native_run_end_to_end_with_fake_opencode passes (completed and failed attempt classes in ledger and journal)"
      - "tests/adapters/opencode/test_native_entry.py::test_resume_records_orphan_from_journal and test_native_run_binds_approved_plan and test_claude_route_isolated pass"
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
      - docs/plans/143/evidence/personal-usage.txt
      - tests/core/test_install_runbook.py
    verify:
      - run: .venv/bin/python cli/tld ops docs-index check --profile .tld/toolkit.yaml
      - run: .venv/bin/python cli/tld ops spec validate
      - run: .venv/bin/python -m pytest tests/core/test_install_runbook.py tests/core/test_docs_index.py -q
    brief: |
      Read first: docs/plans/143/plan.md (sections 3, 5 and 6), docs/plans/143/deviations.md, docs/guides/opencode-native-install.md, docs/architecture/opencode-native.md, docs/README.md
      1. Create docs/guides/opencode-native-run.md (title, then a summary of at most 3 lines, at most 400 lines in all) with these sections: who runs what and where (container as coder, toolkit checkout at the release tag); the synchronization gate (the seven lines of plan section 5.2, including your written acceptance of the observed pack B behavior); role support (the table of plan section 3.7b and how to check a repository's profile before choosing the acceptance repository); the container command form `X` written literally from `docs/plans/143/evidence/personal-usage.txt` (`./personal exec -T -u coder opencode` after `sudo -v`), and the two rules of plan risk R11: standard input closed for every container call, and no container call inside a `while read` loop (when that file is missing, write `X` as the variable of plan section 5 and say so); the native configuration (the section 3.4 example and each key); running a plan (the plan section 5.3 commands with `--runtime native`); resuming; evidence (the ledger fields of 3.9, the three attempt classes and what each must hold, the journal, the worktrees and how to remove one by hand with `git worktree remove <path>`, never `prune`); orphan sessions (how to find one by its title `tld-<run_id>-<label>` with the commands pack A recorded, and that a resume never stops or deletes it); resume (the case table of 3.10 stating when it is automatic and when a human decision is required); failure handling (the table of 3.12 without the test column); worktree versus sandbox and the residual risks (section 3.13 in plain words, including that the Git deny patterns are best-effort and bypassable and that the shared-state comparison cannot see a reverted change); probe pack A and probe pack B (copy the command blocks of plan sections 5.1 and 5.2 step 4 verbatim, keeping the statement that neither pack is read-only); live acceptance (plan section 5.3 steps 4 to 6); the limits (not built, section 3.16). Link the install guide and the implement guide.
      2. docs/guides/opencode-native-install.md: where it says eleven agents change the text to eleven role agents and the implementer agent; add one sentence to the discovery step that `tld-implementer` is also checked and that its permissions are probe pack B of the run guide (link it).
      3. docs/guides/opencode-implement.md: add one paragraph that the native runtime exists, with the link to the run guide and the one-line command shape.
      4. docs/architecture/opencode-native.md: after the section 5 bullets add one paragraph `Built (#143)`: the modules, the departures recorded in docs/plans/143/deviations.md (one line each), and that review binding, correction, concurrency acceptance and telemetry are R4.3b (issue 144).
      5. docs/README.md: one row for docs/guides/opencode-native-run.md in the Guides section in the row format of that file (title, what it answers, read when).
      6. CHANGELOG.md: under `## [Unreleased]` add one entry: the native OpenCode runtime for `implement.py` (`--runtime native`, `--resume`), the `tld-implementer` agent asset and the operator guide; mention issue 143 only.
      7. Spec retirement, in this order: (1) reconcile openspec/changes/native-opencode-execution/ with docs/plans/143/deviations.md so the deltas describe what was built; (2) `git diff --quiet $(git merge-base HEAD origin/main) origin/main -- openspec/specs` must exit 0, else stop with status=blocked; (3) `.venv/bin/python cli/tld ops spec archive --profile .tld/toolkit.yaml native-opencode-execution`; (4) `.venv/bin/python cli/tld ops spec validate --profile .tld/toolkit.yaml` exits 0; (5) `grep -rn "TBD" openspec/specs` prints nothing; (6) commit the moved change and the updated specs.
      8. Run `.venv/bin/python cli/tld ops docs-index check --profile .tld/toolkit.yaml` until it exits 0. If tests/core/test_install_runbook.py fails on the changed install guide text, do not edit it (it is read-only in this phase): stop with status=blocked and name the failing assertion.
      Stop: if the archive step reports a conflict with openspec/specs, stop with status=blocked and name the capability.
    acceptance:
      - "docs/guides/opencode-native-run.md exists and has at most 400 lines"
      - "`.venv/bin/python cli/tld ops docs-index check --profile .tld/toolkit.yaml` exits 0"
      - "`.venv/bin/python cli/tld ops spec validate` exits 0 and openspec/changes/native-opencode-execution does not exist (it moved to openspec/changes/archive/)"
      - "`grep -rn TBD openspec/specs` prints nothing"
      - "CHANGELOG.md has an entry under ## [Unreleased] naming issue 143"
      - "`grep -c bypass docs/guides/opencode-native-run.md` and `grep -c 'not read-only' docs/guides/opencode-native-run.md` are both above 0 (scenario: The limits are documented)"
      - "docs/guides/opencode-native-run.md lists the seven gate lines and the 3.7b role table"
```
