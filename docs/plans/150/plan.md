# Deterministic native worker reliability and execution supervision

> Historical record once merged: read it only to understand why a change was made.

## Summary

**Use it:** An operator probes the pinned OpenCode once, builds a verification seed, pins its digest and runs `implement.py --runtime native`. Each worker gets one self-contained brief. A phase-evaluation mode runs a single phase for D5, and `tld ops native-report --state <dir>` separates delivery from containment.

**Scope:** The native OpenCode runtime only. Offline verification in fresh trees, an offline worker worktree, local-model identity, settlement before any retry, progress records, cumulative phase budgets, phase briefs, one seeded retry after a compaction output-limit failure, the report and the evaluation mode. The Claude route and the legacy sandbox route do not change. No unreleased issue #144 work is used. No new service, database, model, context-window or architecture-model change.

**Security:** A turn with a non-local model, a completed network or subagent tool, or an edit-tool write outside its worktree stops for a human, and so does a session not shown to be finished. Worker tools run with the OpenCode server's environment, so confidentiality, network blocking, gateway credentials and protection of evidence are infrastructure controls.

**Performance:** A seeded check copies the seed and creates its own environment; this repository's full suite takes about eight minutes.

**Review focus:** Offline design (3.2). Settlement (3.5). Budgets, and assessment that records but does not stop (3.6). The evaluation mode that never publishes (3.8).

## 1. Goal

Make the native execution environment reliable and measurable before the local model's engineering ability is judged (D5): checks that mean the same thing every time, a worker that knows exactly its task, stops that are deterministic and recorded, and reports that never count containment as delivery. Tracking issue: https://github.com/tkcs-lab/tkcs-lab-devflow/issues/150

## 2. Current state

Gap analysis against main at `5c28004`.

| Capability | Today | Verdict |
|---|---|---|
| One phase per worker, explicit base, edit and read paths | `Implementation._start`, `Job` (`src/tld/implementation/controller.py`) | exists |
| Controller owns commits and publication | `Workspace.proposal`, `Repository.stage`, `publication.py` | exists |
| Scope, Git and shared-state checks | `NativeController._proposal` (`compare`, `refs_diff`, `proposal`), then `git.validate` | exists |
| Verification commands and contracts in the task | brief and acceptance only; the plan is in the read list | missing |
| Local model identity | configured models checked; the answering model not | extend |
| Capability violations in a turn | run events read only for session, text and the final `stop` | missing |
| Fresh-tree verification | `Controller.verify_commands`, environment in `NativeController._offline` | extend |
| Deadline, stall, output cap, cancel | `process.run`, `Handle.cancel` | exists |
| Retry only after the earlier turn ended | `_try_phase` retries after a failed, stalled or timed-out turn without asking the server | missing |
| Progress, budgets across attempts | none; `ATTEMPTS` 2 and `ATTEMPT_BUDGET` 4 count attempts only | missing |
| Journal, ledger, resume gate | typed journal, `ledger.py`, `_possibly_active` | extend |
| Compaction failure | no error event decoded; retried from nothing | missing |
| Reliability report | attempt records only | missing |

### 2.1 Verification measured offline

Measured on 2026-12-23, not through tld code: a fresh `git archive` tree, `git init` and one commit, the organization base copied into `.git`, a seed of wheels and the OpenSpec cache, the environment of `_offline` plus `GIT_ALLOW_PROTOCOL=file`, `PIP_NO_INDEX`, `PIP_FIND_LINKS` and `TLD_CACHE_DIR`, network removed, loopback up, run as root, Python 3.13, Node 22.24.

- The test command of `verify.fast`, `.venv` creation with `--upgrade-deps` and installation included: 9530 tests passed and 3 failed, in four parallel parts. The 3 are tests that run only as root and cannot reach the mode-0700 scratch tree; a non-root controller user skips them.
- The other `verify.dod` commands passed, `ops spec validate` from the seeded cache included, each in its own fresh tree with a `.venv` prepared there first. Without that step a command calling `.venv/bin/python` exits 127: each command gets a new tree and `.venv` is ignored.
- Without wheels the install fails. Without a pip wheel `--upgrade-deps` silently keeps the bundled pip.
- With loopback down, hundreds of tests fail: egress blocking must keep loopback.
- A worktree with a `.venv/pip.conf` naming local wheels ran the venv and install part of the command with no network and no variables, and kept the file.

Not tested: the joined tld code path, the controller host, another Python version.

### 2.2 The worker's execution environment

`opencode run --server` sends the turn to a running server. On the 2.x beta `0.0.0-beta-19271` with a fake model, a shell tool saw the **server's** `HOME`, `TMPDIR` and variables, none of the client's; its working directory was the client's. Not yet shown on 2.6.4. Consequences: variables that tld gives the client do not configure the worker; workers on one server share its `HOME` and `TMPDIR`; tld claims no server-side isolation.

### 2.3 OpenCode facts

Captured 2.6.4 evidence (`docs/plans/143/evidence/`): the stream carries `tool_use` (name, input, status, output) and `step_finish` (tokens); only `shell` was captured. A finished turn's export ends with a message of type `idle` holding `outcome: succeeded`, and `info.time.idle` is later than `info.time.busy`. Terminal values for failed or cancelled turns are uncaptured. Observed only on the beta: a failed compaction emits an `error` event `compaction.failed` ("Compaction summary reached the output token limit"), `-s` resume compacts the same history again, a new session works, and summary requests do not appear as `step_finish`. There is no abort or compact subcommand. A cancel during generation is unproven.

### 2.4 Historical runs

Supplied by the owner from the Lean Harness and Wave 2, a different harness: successful p1 took 98m39s, 241 requests and 8 compactions; Wave 2 Retry A took about 9h24m, 2,045 requests and 111 compaction attempts, one of them fatal.

## 3. Design

### 3.1 Cross-cutting requirements

- Extend the one controller, journal and ledger. No second orchestrator, service or database.
- Change the native runtime only. Without the new configuration keys a run verifies and supervises as before, except: model identity, settlement before retry, the phase brief and the capability stop apply to every native run.
- Tests use the fake `opencode` and temporary repositories. No test calls a live model or the network.
- Native test fixtures that need the cross-cutting subsection add it themselves; the shared legacy `PLAN` stays unchanged.
- A stop or rejection never yields a proposal and is never recorded as delivery.
- Do not remove or relax an existing assertion. Fakes may gain behaviour, such as an export answer. Where section 3.5 changes behaviour that a test asserts, report the old and new assertion in a `Deviations:` line.
- Do not touch Wave 2 worktrees or anything under the operator's worktree root that the run did not create.
- Errors name the rule that failed. Never truncate an approved requirement.

Fixtures and the tests that hold them:

| Fixture | Test file | Phase |
|---|---|---|
| Productive but slow, nonproductive, novel ineffective edits, read loop, repeated repairs | `test_progress.py`, `test_native_supervision.py` | p5, p6, p8 |
| Compaction failure and recovery | `test_native_reliability.py` | p10 |
| Unauthorized scope changes | existing `test_native_scope_and_invariant_outcomes`, plus a write outside the worktree | p8 |
| Independent cancellation | `test_native_supervision.py` | p7 |
| Verification environment isolation | `test_verify_seed.py` | p1 |

`tests/adapters/opencode/test_native_reliability.py` is the joined level: a scriptable fake `opencode` driven through `implement.run` with the real `NativeController`, one script per worktree label and one session id per turn. Fakes wait on files, not sleeps.

### 3.2 Verification environment

The trusted commands stay as they are. Only `verify.fast` and the first `verify.dod` entry create a `.venv`; the others use one, and each command has its own tree. So the preparation builds a `.venv` in every tree from that commit's `tests/requirements.txt`, and a command that creates one does so over it. Nothing is shared between commands.

Two optional native configuration keys, both or neither: `verify_seed` (absolute directory, outside the checkout, controller state, `worktree_root` and `verify_path`) and `verify_seed_sha256`.

`src/tld/workers/verify_seed.py`: `digest(path)` is SHA-256 over sorted lines `<relpath>\0<755|644>\0<sha256>\n` of every regular file; a link or special file raises `Blocked`. `copy(source, target, expected)` copies and compares; a mismatch raises `NeedsHuman("verify seed: digest differs from verify_seed_sha256")`. `digest <dir>` is a command line.

Seed layout: `bin/prepare-repo`, `bin/prepare-env`, `wheels/`, `cache/`, `base/`. The wheels hold every requirement, its dependencies and the upgrade targets of `--upgrade-deps` (`pip`, and `setuptools` before Python 3.12).

`Controller.verify_commands` calls `_check(tree, home, argv, run)`, default `_offline`. `NativeController._check` with a seed copies it to `home/seed`, runs `bin/prepare-repo` and then `bin/prepare-env` in `tree`, each as its own `process.run`, then the command. All three get, besides today's environment, `TLD_VERIFY_SEED`, `TLD_CACHE_DIR=<home>/seed/cache`, `PIP_NO_INDEX=1`, `PIP_FIND_LINKS=<home>/seed/wheels` and `GIT_ALLOW_PROTOCOL=file`. A failed or timed-out preparation raises `NeedsHuman("verification environment: <script> failed: <stderr tail>")`; a cancelled one returns the cancelled exit. `check_inputs` runs after preparation. Nothing is sourced. `offline_command` never prepares.

For an implementation worktree, after `provision`, `NativeController` runs `bin/prepare-env` in the worktree. It creates `.venv`, copies the wheels to `.venv/seed/wheels` and writes `.venv/pip.conf` (`no-index`, `find-links`), then installs. The trusted command then works offline with no variables, so the brief never tells a worker to skip preparation, with or without a seed. Everything lives inside the ignored `.venv`: the server needs no access to controller state. If `.venv` is not ignored the preparation fails. `prepare-repo` never runs in a worktree. Not covered: tools that need variables, such as `tld ops spec validate`, which finds its cache only through the server's `TLD_CACHE_DIR` or `HOME`; controller checks stay authoritative.

`NeedsHuman(Blocked)` is new in `repository.py`; `HumanRequired` subclasses it and `_try_phase` never retries it. `Result` gains `stop: str = ""`; `NativeController._execute` catches `NeedsHuman` before its general handler and sets `stop`; `_accept_phase` raises `NeedsHuman(stop)`.

`python -m tld.workers.verify_seed check --native-config <file> --project <checkout> --commit <sha>` runs every `verify.fast` and `verify.dod` entry through `NativeController.verify_commands`, prints one result per command and exits 1 on a failure. The preflight checks the digest and records `verify_seed_sha256` in the `native` facts.

`tools/verify-seed/`: `prepare-repo` (`git init -q -b main`, `git add -A -f`, one commit by a fixed `tld-verify` identity, copy `base/` to `.git/tld/base`), `prepare-env` as above, and `build <dir>`, the only step with network: `pip download` of `tests/requirements.txt`, `pip` and `setuptools`; `TLD_CACHE_DIR=<dir>/cache tld ops spec validate`, then delete `node_modules/.bin`; `tld profile base fetch` into `base/`; copy the scripts; print the digest. The OpenSpec cache path is `<cache>/openspec/<version>/node_modules`.

Rejected: a profile key for preparation (the script would come from a tree a worker can edit); a prebuilt shared `.venv` (contamination); rewriting the trusted commands (weakens the gate).

### 3.3 Local model identity and session identity

`opencode_run.export(config, session, *, cwd, env, cancel, seconds)`; `confirm` uses it; after a cancel it is bounded to 5 s. `foreign_models(data, allowed)` lists every assistant message model outside `local_models`. After every turn with a session id `NativeController` exports and checks. A foreign model sets `stop`; a finished turn also gets `rejected_capability`. An export is **this turn's** only when `info.id` is the session and `info.location.directory` is the worktree. Identity (`verified` or `unverified`) is recorded on every result, review and role turns included. The controller raises `NeedsHuman(stop)` for a phase, a role and the final review. Cloud review identity does not exist in the native route on main; #144 adds it.

### 3.4 Phase brief

`src/tld/implementation/brief.py`, pure: `build(plan_text, data, phase_row, edits, reads, checks, scenarios) -> str`. Headings, in order: phase id and title; `Steps`; `Acceptance`; `Scenarios`; `Verification commands` (profile `verify.fast`, then phase `verify`); `Edit paths`; `Read paths` (without the plan file); `Referenced plan sections`; `Cross-cutting requirements`; `Dependency contracts` (per `depends_on`: id, title, edit files, acceptance); then: `Do not read the plan file. Read large files in line ranges and only what a step needs. The edit_paths of the task override the list above.`

Referenced sections are `section 3.4`, lists (`sections 3.2, 3.4 and 3.6`) and ranges (`sections 3.2 to 3.5`) in the steps, each a heading `### 3.4 …` copied whole.

The build refuses, before any ledger, when: a named section is missing; the plan does not hold exactly one non-empty subsection whose heading ends in `Cross-cutting requirements` (write `None.` to declare none); a `depends_on` id is unknown or that phase has no acceptance or edit path; or an acceptance item names a `` Scenario `name` `` that the approved spec files do not hold. Named scenarios are copied into the brief.

`initialize` stores `<ledger dir>/briefs/<phase>.md` with its SHA-256; `_phase_task` reads it back, checks the digest and embeds it, without the plan path and without "Follow the approved plan". `encode_prompt(base, task, paths)` in `local.py` is used by `_prompt` and the size check: the encoded prompt with empty feedback, plus 200 bytes and `FEEDBACK_ALLOWANCE = 6000`, must fit `MAX_PROMPT_BYTES`. Retry feedback is cut to fit: check output, then role messages, then the end of the failure.

### 3.5 Terminal state and retries

`opencode_run.settled(data, session, cwd)` is true only when the export is this turn's (section 3.3), its last message has type `idle` with an `outcome` in `TERMINAL_OUTCOMES`, and `info.time.idle >= info.time.busy`. `TERMINAL_OUTCOMES` holds `succeeded` and only those other values that a captured 2.6.4 export shows (mb1). A non-empty outcome proves nothing.

Every started implementation turn that did not end `completed` (`failed`, `timed_out`, `stalled`, `cancelled`, `output_limit`, `incomplete`, `session_missing`, `session_invalid`, `compaction_failed`, `no_progress`, `limit_exceeded`, `capability_violation`) must settle before any further attempt or salvage. The controller polls every 2 s for up to 30 s (injected clock; ends at once on cancel). `Result` gains `settled: bool = True`. Otherwise: `settled = false`, `stop = "native session: the turn may still be running (<session or unknown>)"`, no retry, no salvage. A turn with no session id is unsettled. An outcome already in `POSSIBLY_ACTIVE` is kept, so its cause stays visible; `no_progress`, `limit_exceeded`, `capability_violation` and `compaction_failed` become `unsettled`, with the cause in `supervision.json`. `unsettled` joins `POSSIBLY_ACTIVE`. `capability_violation` always stops. A settled turn follows the one-retry rule.

Limit: a finished session does not prove that processes a tool started have ended; containment handles that (3.11).

### 3.6 Progress supervision and budgets

`src/tld/workers/progress.py`, pure: `Monitor(limits, *, cwd, edit_paths, read_paths, checks, baseline, digest, clock, used)` with `feed(chunk) -> str` and `report() -> dict`. It buffers partial lines and ignores what it cannot parse. The capability check runs for each event before `digest()`; a `digest()` failure is counted and never skips a rule.

Three separate measures:

| Measure | Counts |
|---|---|
| `discovery` | first completed read of each edit or read path |
| `modification` | a digest of the edit paths not seen before in the turn |
| `verified` | a shell call equal to a phase `verify` command exits 0 when the same command failed on the phase base |

The controller runs the phase's `verify` commands once on the base, before the first attempt, and stores the result (`baseline`). The baseline uses the gate name `baseline`; a command that timed out or was not reached is `unknown`. A command passing or `unknown` at baseline never counts. The legacy route runs none. `verified` is what the worker's stream showed; the controller's checks after the turn remain the proof.

Rules that stop (in `enforce` mode):

| Rule | Fires when | Outcome |
|---|---|---|
| `no_progress` | since the last change of any measure, requests > `no_progress_requests` and seconds > `no_progress_seconds` | `no_progress` |
| `repeated_read` | one identical `read`, `glob` or `grep` call more than `repeat_reads` times since the last progress | `no_progress` |
| `repeated_failure` | one signature (command, exit, `FAILED `/`ERROR ` lines) more than `repeat_failures` times, edits in between included | `no_progress` |
| phase budget | phase `requests > phase_max_requests`, `seconds > phase_max_seconds`, or output tokens over `phase_max_output_tokens` | `limit_exceeded` |
| `capability_violation` | `webfetch`, `websearch`, `subagent` or `task` completed, or `edit`/`write` completed outside `cwd` (stops in both modes) | `capability_violation` |

Checkpoints that record and tell the operator, without stopping: `assess` when phase time passes `assess_seconds` (with the three measures, and `unverified: true` when `verified` is zero); `inspect` when phase requests pass `inspect_requests` or compactions pass `inspect_compactions`. New digests move neither checkpoints nor budgets, so ineffective edits cannot postpone them.

**Budget accounting.** A phase budget is cumulative over every implementation attempt of that phase in one ledger: first try, retry, seeded recovery, repair and attempts after a resume. Time is the wall time of worker turns; controller checks, reviews and human waits do not count. The monitor writes the usage snapshot at turn start, every 30 s and at turn end; `_start` passes the sum of earlier attempts as `used`, and a phase with nothing left raises `NeedsHuman`. A started turn with no snapshot also raises it. Both apply only in `enforce` mode with a phase budget set. The preflight adds the `supervision` object to the `native` facts when configured, so a resume with other limits is refused. In `enforce` mode the turn deadline is the smaller of `deadline_seconds` and the time left. A new approval starts new counters.

**What the stream does not show.** Requests are counted from `step_finish`, so compaction summary requests and title requests are missed; a killed step reports no tokens. Compactions are counted from compaction errors and from compaction entries of the export where mb1 shows them; otherwise the count is recorded as `unknown` and `inspect_compactions` is inert.

**Context growth.** Each `step_finish` gives input plus cache-read tokens: the report keeps the first, largest and largest single increase. A completed `read` whose output exceeds `oversized_read_bytes` (default 40000) is recorded with path and size. tld cannot shorten a native read; guardrails are the brief, the agent card and the server's output limits where 2.6.4 has them (mb1).

Configuration key `supervision` (only these): `mode` (`record` default or `enforce`), `probed_opencode_version`, and positive integers `no_progress_requests`, `no_progress_seconds`, `repeat_reads`, `repeat_failures`, `assess_seconds`, `inspect_requests`, `inspect_compactions`, `oversized_read_bytes`, `phase_max_requests`, `phase_max_seconds`, `phase_max_output_tokens`. `enforce` needs `probed_opencode_version == opencode_version`.

`process.run` gains `watch`, called with every stdout chunk, the last before the pipes close included, and with `b""` when idle; a non-empty return ends the process. Each turn writes `<state>/supervision/<label>.json` (measures, checkpoints, counters, context, would_stop, rule, identity) and a journal event `supervision` when a rule or checkpoint fired.

Compaction count alone never stops a turn.

### 3.7 Compaction recovery

`compaction_error(stdout)` returns the message of the first `compaction.failed` error event. A failed turn with it has outcome `compaction_failed`. When it settled and the message contains `output token limit`, the controller takes the changes through the **same** checks as a completed turn: `_proposal` (shared Git state, refs, `Workspace.proposal`, evidence under `<state>/salvage/<label>/`), then `git.validate` of the staged commit. Any refusal stops for a human. `_try_phase` passes the changes as `Job.seed` to the one automatic retry: a new worktree, the same stored brief, the changes written uncommitted by `Workspace.seed` (edit paths only, no links), feedback listing the files. A path whose base content changed is not seeded. The old worktree stays. It counts as an attempt and inside the phase budgets. At most one seeded retry per phase; after a crash a resumed attempt starts clean. Another compaction message is an ordinary failed attempt.

Rejected: `-s` resume (compacts the same history again); the same worktree (possible second writer); forking OpenCode.

### 3.8 Report, evaluation mode and D5

`tld ops native-report --state <dir> [--json]`, read-only, classes every attempt: `delivered` (integrated and run state `verified`, `phase_verified`, `publishing` or `pr_open`), `integrated_undelivered`, `contained` (`no_progress`, `limit_exceeded`, `capability_violation`, `rejected_capability`, `rejected_scope`, `rejected_invariants`, `compaction_failed`, `unsettled`, `timed_out`, `stalled`, `output_limit`), `interrupted` (`abandoned`, `cancelled`), `failed` (all else). It shows usage per phase, and from delivered attempts proposes limits as 1.5 times the maximum, with the sample size and a warning below 5.

**Evaluation mode.** The native entry cannot run #144 as written: the organization profile requires `reflektor`, which native execution does not offer until #144 p8, and it runs a whole plan. `implement.py --runtime native --phase-eval` accepts only a plan-file approval whose manifest holds exactly one phase with no `depends_on`. It checks only the `implement_phase` roles, implements and integrates the phase through every phase gate, runs the `verify.dod` commands on the result and ends in state `phase_verified`. It allows 2 attempts for the phase and one resume, never runs final review or publication, and `--resume-publication` refuses it. The ledger records `phase_eval: true`; a resume whose flag differs is refused, publication checks the ledger, and the closing message never suggests publishing. No gate is dropped for what reaches main: the evaluation branch is merged only after the attended final gates (code, security, documentation, dod with `reflektor`) on the Claude route.

**D5 route.** (1) #144 Wave 1 is in main, by the owner's own integration; p9 and p14 need nothing else. (2) For each of p9 and p14 write an evaluation plan: its own slug and branch, the one phase copied verbatim with `depends_on: []`, the plan sections it names copied, and a `Cross-cutting requirements` subsection. (3) Run each with `--phase-eval` and its own approval. (4) Run the attended final gates.

**D5 may start** when: the seed `check` passes on the controller host with egress blocked; the deployment checklist of 3.11 is met; the mb1 and ma2 probes are recorded and `probed_opencode_version` is set; and the owner approved provisional limits. No number of earlier delivered attempts is required.

Proposed provisional limits, for owner approval: `assess_seconds` 3600, `inspect_requests` 200, `inspect_compactions` 4, `phase_max_seconds` 7200, `phase_max_requests` 300. Note that the successful historical p1 used 241 requests: a retry after such a first attempt has 59 left.

**D5 passes** when p9 and p14 are each actually delivered: `phase_verified` and the attended final gates with no unresolved blocking finding; at most two attempts per phase, counted across approvals; at most one recovery intervention per phase (any human action after the start gates other than confirming a shown result: a resume, a restart, a session stopped by hand). Containment without delivery is a failed evaluation. Delivered attempts from D5 and later runs refine the limits.

### 3.9 Dependencies on issue #144

No phase needs unreleased #144 work. #144 Wave 1 is implemented locally (owner information); it is not on origin and this plan neither contains nor assumes it.

- D5 needs Wave 1 in main (3.8). A full native #144 run needs #144 p8 and its predecessors; this plan does not.
- Shared files: Wave 1 edits `native_config.py` (p1), `opencode_run.py` (p2) and the install assets (p5); later #144 phases also edit `native.py`, `local.py`, `worktree.py`, `controller.py`. Whichever lands second merges; a phase that finds the code different stops.
- #144 should reuse `Job.seed`, include `unsettled` in its retry gate and revise its section 3.13.

### 3.10 Probes of the pinned OpenCode version

**mb1, before implementation,** with stock OpenCode 2.6.4, a tool-capable local model and no tld change. Save sanitised outputs under `docs/plans/150/evidence/` on the feature branch:
1. Server environment: start the server with a marker variable, `HOME` and `TMPDIR`; run a client with other values from a worktree; have the shell tool print them, `pwd`, `git rev-parse --show-toplevel` and `python3 -m pip config list` inside a venv with a `pip.conf`.
2. Terminal state: export after a succeeded turn, a turn cancelled during generation, one cancelled during a long shell call, a client killed by timeout, and a failed turn. Note whether the server-side process ended.
3. Compaction: force a failure (a model entry with a very small output limit) and a success; keep run output and export.
4. Output limits: a read of a 200 kB file; keep the event and any server setting that shortens it.

**ma2, after implementation:** one supervised turn in a seeded worktree that reads, edits, fails a command, asks for a denied tool and runs the trusted `verify.fast` command with egress blocked; `supervision.json` must count each and the command must pass. One cancel that settles. One forced compaction failure that recovers.

### 3.11 Infrastructure prerequisites, deployment and migration

Required before live confidential execution, none enforceable by tld:
- Gateway credentials on the server host that can route only to local models.
- Network containment: no egress for the controller user and the server except the gateway and package sources none needs; loopback stays.
- Protected evidence: the server runs in a container or mount namespace that exposes the worktree root and the repository it needs, never the controller state or the seed source. (The worktree root is mode 0700 and owned by the controller user, so a plain second user cannot do this.)
- No cloud reviewer credential readable by the controller or server. Attended final gates on the Claude route send code to a cloud model: run them elsewhere, only for repositories authorized for cloud review.
- Server environment: `python3`, `git`, `node` with the controller's versions on its `PATH`; no `PIP_*` variable or user `pip.conf` that overrides the venv; its own `HOME`, holding no secret.

Deployment: release tld and reinstall the OpenCode assets; a non-root controller user; build the seed, make it read-only, pin the digest; `verify_seconds` at least 900 for this repository; `deadline_seconds` at least `phase_max_seconds`; run `record` mode; probe (ma2); approve limits (ma3).

Compatibility: configuration version stays 1, new keys optional. Behaviour changes for every native run: settlement before retry, identity, the brief and its plan requirements (3.4). An interrupted run of an older release is not resumed. An older tld rejects a journal with the new events. Rollback: remove the keys, reinstall the previous release, finish or abandon open runs first.

## 4. ADRs

None (this repository has no ADR directory).

## 5. Manual steps

### Before implementation

**mb1 — Probe the pinned OpenCode 2.6.4 (about 90 minutes).**
1. On the host with OpenCode 2.6.4 and the local gateway, do the four probes of section 3.10 in a throwaway repository.
2. Remove tokens, host names and prompts that are not part of the probe from the outputs.
3. Commit them under `docs/plans/150/evidence/` on `feature/native-worker-reliability` with a `README.md` stating, per probe, what was run and seen.
4. Report: the terminal outcome values seen, whether the client environment reached the shell, and whether compaction entries appear in the export.

### After implementation

**ma1 — Verify this repository offline on the controller host (about 45 minutes).**
1. Check out the feature branch and run `tools/verify-seed/build <dir>` with network access.
2. Set `verify_seed`, `verify_seed_sha256` and `verify_seconds` in the native configuration (guide: https://github.com/tkcs-lab/tkcs-lab-devflow/blob/feature/native-worker-reliability/docs/guides/opencode-native-run.md).
3. With egress blocked and loopback up, run `python -m tld.workers.verify_seed check …`. Report pass or fail per command.

**ma2 — Meet the containment checklist and probe the built path (about 2 hours).**
1. Work through section 3.11 and record each item.
2. Run the ma2 probes of section 3.10. Report pass or fail for each. Set `probed_opencode_version` only when all pass.

**ma3 — Approve provisional D5 limits.**
1. Approve or change the limits of section 3.8, put them in `supervision`, set `mode` to `enforce`. Report the values.

## 6. Risks and open questions

| Risk | Effect | How it is recognised; what to do |
|---|---|---|
| 2.6.4 exports no terminal marker for a cancelled or failed turn | every abnormal turn needs a human | mb1; keep the gate; re-plan recovery |
| Cancelling the client does not stop the server turn | budgets cannot stop work | mb1; enforcement waits for a server-side stop |
| 2.6.4 event or export shapes differ | rules misread; recovery inert | mb1 and ma2; unknown shapes never stop a turn or prove settlement |
| Requests are undercounted | budgets later than intended | recorded limit; compare with gateway logs |
| The request budget is tight against history | a good retry stops | owner approves limits; calibrate |
| Workers share the server's environment | cross-worker contamination | no isolation claim; one worker at a time for D5 |
| A tool started by a turn outlives it | late writes in an old worktree | containment; old worktrees are never reused |
| Some tests need an unprivileged user or writable tool paths | ma1 fails on the host | report the test; never skip or weaken it |
| Evaluation mode is mistaken for delivery to main | unreviewed merge | never publishes; D5 needs the attended gates |
| #144 lands first | merge conflicts | phase stops; re-plan |

A worker that finds the named code different from section 2 or a brief stops with `status=blocked`.

## Implementation manifest

```yaml
plan_slug: native-worker-reliability
manifest_version: 2
feature_branch: feature/native-worker-reliability
tracking_issue: 150
spec_change: native-worker-reliability
max_parallel: 2
manual_before:
  - id: mb1-probe-opencode
    title: Probe server environment, terminal states, compaction and read limits on OpenCode 2.6.4
    why: settlement and environment design must rest on the pinned version, not on a beta
    done_when: docs/plans/150/evidence/ on the feature branch holds the four probes and a README stating what was seen
manual_after:
  - id: ma1-seed-offline-verify
    title: Build a verification seed and pass every verify command natively with egress blocked
    why: CI cannot show that the real host runs the checks offline
  - id: ma2-probe-runtime
    title: Meet the containment checklist and probe the built path on the pinned version
    why: containment and server-side behaviour are outside the tests
  - id: ma3-approve-limits
    title: Approve provisional D5 limits and enable enforcement
    why: budgets are an owner decision
verify_after_merge:
  - .venv/bin/python -m pytest -q -k native
final_checks:
  - "`tld plan deviations check --file docs/plans/150/deviations.md --plan docs/plans/150/plan.md --all` exits 0"
  - the changelog has entries under [Unreleased] and no new version heading
  - "`tld ops docs-index check --profile .tld/toolkit.yaml` exits 0"
  - "`tld ops spec validate --profile .tld/toolkit.yaml` exits 0 and `openspec/changes/native-worker-reliability` does not exist"
phases:
  - id: p1-verify-seed
    title: Seeded fresh-tree verification
    depends_on: []
    complexity: M
    touches: [src/tld/workers/verify_seed.py, src/tld/workers/native_config.py, src/tld/workers/repository.py, src/tld/workers/local.py, src/tld/workers/native.py, src/tld/workers/native_preflight.py, src/tld/implementation/controller.py, tests/core/test_verify_seed.py, tests/core/test_native_config.py, tests/core/test_native_controller.py]
    edit: [src/tld/workers/verify_seed.py, src/tld/workers/native_config.py, src/tld/workers/repository.py, src/tld/workers/local.py, src/tld/workers/native.py, src/tld/workers/native_preflight.py, src/tld/implementation/controller.py, tests/core/test_verify_seed.py, tests/core/test_native_config.py, tests/core/test_native_controller.py]
    read: [src/tld/workers/process.py, src/tld/workers/worktree.py]
    verify:
      - run: .venv/bin/python -m pytest -q -k verify_seed
      - run: .venv/bin/python -m pytest -q -k native
    brief: |
      Read first: docs/guides/opencode-native-run.md, docs/architecture/opencode-native.md
      Implement section 3.2 for fresh trees: the module, keys, NeedsHuman, Result.stop, _check (prepare-repo, then prepare-env), preflight. Not the worktree preparation, the check command or the scripts.
      1. native_config.load: the two optional keys with the path rules; NativeConfig defaults None.
      2. Tests with tiny shell scripts as the seed: a command that only calls .venv/bin/python passes in its own fresh tree; digest, link refusal, mismatch, read-only seed gives a writable copy; a first command writes into the seed copy, $HOME and .venv and the second sees the originals with the source digest unchanged; preparation failure and timeout stop for a human with no retry; cancel gives cancelled; expect_exit is not satisfied by a preparation failure; exit 0 inside prepare still runs the command; a changed tracked file stops; offline_command prepares nothing; without the keys the environment is today's.
      Stop with status=blocked when verify_commands no longer materializes a tree without .git.
    acceptance:
      - "Scenarios `Seeded offline check` and `Seed or preparation failure` pass as tests in tests/core/test_verify_seed.py"
      - without the new keys the existing native tests pass unchanged
  - id: p2-seed-tooling
    title: Seed scripts and the check command
    depends_on: [p1-verify-seed]
    complexity: M
    touches: [tools/verify-seed/build, tools/verify-seed/prepare-repo, tools/verify-seed/prepare-env, tests/core/test_verify_seed_tools.py, src/tld/workers/verify_seed.py]
    edit: [tools/verify-seed/build, tools/verify-seed/prepare-repo, tools/verify-seed/prepare-env, tests/core/test_verify_seed_tools.py, src/tld/workers/verify_seed.py]
    read: [tests/requirements.txt, src/tld/ops/spec.py, src/tld/profile/base.py]
    verify:
      - run: .venv/bin/python -m pytest -q -k verify_seed_tools
    brief: |
      Read first: docs/guides/opencode-native-run.md
      Write the three POSIX sh scripts of section 3.2 (0755, set -eu) and the check command line, loading the profile as `tld profile validate --resolved` does.
      Tests without network: build with stub python3, npm and tld on PATH produces the layout, downloads pip and setuptools besides the requirements, leaves no links and prints the matching digest; prepare-env installs a tiny wheel built by the test, writes pip.conf, and `python3 -m venv --upgrade-deps .venv && .venv/bin/python -m pip install -q -r tests/requirements.txt` then succeeds with HTTPS_PROXY and HTTP_PROXY pointing at a closed local port, and fails that way once pip.conf is removed and the wheel is needed; prepare-env fails when .venv is not ignored or a wheel is missing; prepare-repo commits tracked but ignored files and copies base; prepare-env does nothing without tests/requirements.txt; check runs a small repository with two commands, one that creates .venv and one that only uses it, both needing Git and the wheel.
    acceptance:
      - tests/core/test_verify_seed_tools.py passes and makes no network call
  - id: p3-worktree-env
    title: Offline worker worktree
    depends_on: [p1-verify-seed, p2-seed-tooling]
    complexity: S
    touches: [src/tld/workers/native.py, tests/adapters/opencode/test_native_reliability.py]
    edit: [src/tld/workers/native.py, tests/adapters/opencode/test_native_reliability.py]
    read: [src/tld/workers/verify_seed.py, src/tld/workers/local.py, tools/verify-seed/prepare-env]
    verify:
      - run: .venv/bin/python -m pytest -q -k native
    brief: |
      Read first: docs/architecture/opencode-native.md
      Implement the worktree preparation of section 3.2: after provision, verify and copy the seed to a controller temporary directory, run its bin/prepare-env with cwd the worktree, with TLD_VERIFY_SEED naming the copy. Never run prepare-repo there. A failure raises NeedsHuman.
      Create the joined test file of section 3.1. Tests: preparation failure only in a linked worktree gives zero turn.start, one attempt, state blocked, no result ref; a prepare-repo marker is absent and HEAD is the base; the prepared .venv holds pip.conf, `changes` does not hold it and `unexpected` holds the single entry `.venv/`. The acceptance scenario runs the reference prepare-env with a wheel built by the test, then the trusted install command in the worktree with an empty environment and the proxies pointing at a closed port.
    acceptance:
      - "Scenario `Offline worker worktree` passes in test_native_reliability.py"
  - id: p4-turn-identity
    title: Local model and session identity
    depends_on: [p3-worktree-env]
    complexity: M
    touches: [src/tld/workers/opencode_run.py, src/tld/workers/native.py, src/tld/workers/local.py, src/tld/implementation/controller.py, tests/core/test_opencode_run.py, tests/core/test_native_controller.py, tests/adapters/opencode/test_native_implement.py, tests/adapters/opencode/test_native_reliability.py]
    edit: [src/tld/workers/opencode_run.py, src/tld/workers/native.py, src/tld/workers/local.py, src/tld/implementation/controller.py, tests/core/test_opencode_run.py, tests/core/test_native_controller.py, tests/adapters/opencode/test_native_implement.py, tests/adapters/opencode/test_native_reliability.py]
    read: [tests/fixtures/opencode-native/session-export.json]
    verify:
      - run: .venv/bin/python -m pytest -q -k native
      - run: .venv/bin/python -m pytest -q -k opencode_run
    brief: |
      Read first: docs/architecture/opencode-native.md
      Implement section 3.3. Tests: a foreign model in a middle assistant message while info.model and the last message are local; phase, role, final review and timed-out turn; a wrong directory or id is unverified; records hold identity, a legacy ledger has none; the joined test shows one turn.start, one attempt, blocked, no result ref.
    acceptance:
      - "Scenario `Foreign model` passes for a phase, a role and the final review"
  - id: p5-progress-core
    title: Pure progress and budget monitor
    depends_on: []
    complexity: M
    touches: [src/tld/workers/progress.py, tests/core/test_progress.py]
    edit: [src/tld/workers/progress.py, tests/core/test_progress.py]
    read: [tests/fixtures/opencode-native/run-events.jsonl, src/tld/workers/opencode_run.py]
    verify:
      - run: .venv/bin/python -m pytest -q -k progress
    brief: |
      Read first: docs/architecture/opencode-native.md
      Implement the Monitor of section 3.6: measures, rules, checkpoints, budgets with used, context figures, report(). Tool fields: part.tool, part.state.status, part.state.input, exit at part.state.metadata.metadata.exit, output at part.state.output. A missing field ignores the event.
      Tests with a fake clock: every rule at the limit and one above; checkpoints never stop; a new digest restarts the no_progress window and a seen one does not; productive-slow and nonproductive share events and limits and differ only in digests; novel ineffective edits (a new digest and a different failure every time) never reset assess or budgets, record unverified at assess_seconds and stop at phase_max_requests; a command passing at baseline gives no verified progress, fail-at-baseline then pass gives it once; used plus this turn crosses a budget; compaction events alone never stop; denied call recorded; malformed event then forbidden tool still stops; a digest that raises still lets the capability stop and no_progress fire; write paths absolute, relative, ../, sibling prefix, symlink out; oversized read at and above the limit; context growth figures; replaying run-events.jsonl gives 2 requests and one completed shell call.
    acceptance:
      - "Scenarios `Record mode never stops`, `Productive slow worker continues`, `Novel ineffective edits`, `Repeated reads and repeated failures` and `Denied call` pass as tests"
  - id: p6-observe
    title: Live records and usage evidence
    depends_on: [p4-turn-identity, p5-progress-core]
    complexity: M
    touches: [src/tld/workers/process.py, src/tld/workers/native.py, src/tld/workers/native_config.py, src/tld/workers/local.py, src/tld/implementation/controller.py, tests/core/test_native_supervision.py, tests/core/test_native_config.py, tests/core/test_process_stall.py, tests/adapters/opencode/test_native_reliability.py]
    edit: [src/tld/workers/process.py, src/tld/workers/native.py, src/tld/workers/native_config.py, src/tld/workers/local.py, src/tld/implementation/controller.py, tests/core/test_native_supervision.py, tests/core/test_native_config.py, tests/core/test_process_stall.py, tests/adapters/opencode/test_native_reliability.py]
    read: [src/tld/workers/progress.py]
    verify:
      - run: .venv/bin/python -m pytest -q -k native
      - run: .venv/bin/python -m pytest -q -k process_stall
    brief: |
      Read first: docs/architecture/opencode-native.md
      Implement, from section 3.6: watch, the supervision key, Job.checks and Job.baseline filled by Implementation (one baseline run of the phase verify commands per phase), a Monitor in record mode for every implementation turn, supervision.json snapshots, the journal event. Only capability_violation stops in this phase.
      Tests: record mode writes would_stop and completes; snapshots exist at turn start and end; a forbidden tool and a stop step printed in one write before exit 0 give capability_violation, no commit, stop set, with and without a trailing newline and with no supervision key; the same after swapping an edit path for a symlink and back; an exception from watch is recorded and ends nothing; enforce without the matching probed version is refused. Joined: with one phase command passing on the base and one failing, the worker runs both successfully and verified is 1; the baseline runs once per phase across a retry and a resume; a seed failure in it stops before any turn.
    acceptance:
      - "Scenario `Forbidden completed action` passes in tests/core/test_native_supervision.py"
  - id: p7-settlement
    title: No new attempt until the earlier turn is finished
    depends_on: [p6-observe]
    complexity: M
    touches: [src/tld/workers/opencode_run.py, src/tld/workers/native.py, src/tld/workers/native_config.py, src/tld/implementation/controller.py, tests/core/test_opencode_run.py, tests/core/test_native_supervision.py, tests/core/test_native_controller.py, tests/adapters/opencode/test_native_implement.py, tests/adapters/opencode/test_native_reliability.py, tests/fixtures/opencode-native/**, src/tld/workers/local.py]
    edit: [src/tld/workers/opencode_run.py, src/tld/workers/native.py, src/tld/workers/native_config.py, src/tld/implementation/controller.py, tests/core/test_opencode_run.py, tests/core/test_native_supervision.py, tests/core/test_native_controller.py, tests/adapters/opencode/test_native_implement.py, tests/adapters/opencode/test_native_reliability.py, tests/fixtures/opencode-native/session-export-terminal.json, src/tld/workers/local.py]
    read: [docs/plans/150/evidence/README.md]
    verify:
      - run: .venv/bin/python -m pytest -q -k native
      - run: .venv/bin/python -m pytest -q -k opencode_run
    brief: |
      Read first: docs/architecture/opencode-native.md and the captured probes in docs/plans/150/evidence/
      Implement section 3.5. TERMINAL_OUTCOMES holds succeeded and only values a captured export shows; copy those exports, sanitised, into the fixture. Stop with status=blocked when the evidence directory is missing, or a cancelled turn leaves no terminal marker.
      Existing outcome assertions stay as they are. env.make in test_native_controller.py injects the settlement clock and sleep, so no test waits.
      Tests: unknown outcome, wrong id, wrong directory, idle before busy, last message not idle are not settled; for each abnormal outcome (failed, timed out, stalled, output limit, incomplete) an unsettled session starts no second turn and a settled one starts exactly one retry; a cancelled turn keeps the outcome `cancelled`, with settled true or false as its export shows; no session id is unsettled; export failure and never settling stop after 30 s of fake clock; a resume after an unsettled stop is refused with `this run stopped for a human decision` and starts no turn; a controller interrupted while polling leaves an open turn and the resume stops at the recovery gate; two workers, one cancelled while the other is blocked, the other completes with its own commit.
    acceptance:
      - "Scenarios `Session does not settle`, `Abnormal end before retry` and `Independent cancellation` pass as tests"
  - id: p8-enforce-budgets
    title: Enforced rules and cumulative phase budgets
    depends_on: [p7-settlement]
    complexity: M
    touches: [src/tld/workers/native.py, src/tld/workers/local.py, src/tld/implementation/controller.py, tests/core/test_native_supervision.py, tests/adapters/opencode/test_native_reliability.py, src/tld/workers/native_preflight.py, tests/adapters/opencode/test_native_implement.py]
    edit: [src/tld/workers/native.py, src/tld/workers/local.py, src/tld/implementation/controller.py, tests/core/test_native_supervision.py, tests/adapters/opencode/test_native_reliability.py, src/tld/workers/native_preflight.py, tests/adapters/opencode/test_native_implement.py]
    read: [src/tld/workers/progress.py, src/tld/workers/native_config.py]
    verify:
      - run: .venv/bin/python -m pytest -q -k native
    brief: |
      Read first: docs/architecture/opencode-native.md
      Implement enforce mode and the budget accounting of section 3.6: typed outcomes, Job.used from earlier attempts, the shortened turn deadline, NeedsHuman for an exhausted or unknown budget.
      Tests: nonproductive stopped and productive-slow not; read loop; repeated failure across edits; a budget used by attempt 1 limits attempt 2 and, after a resume, attempt 3; nothing left starts no turn; a started turn without a snapshot stops in enforce mode and still retries in record mode; changed limits refuse a resume; an edit-tool write outside the worktree stops.
    acceptance:
      - "Scenarios `Nonproductive worker is stopped` and `Budget spans attempts` pass as tests"
  - id: p9-phase-brief
    title: Self-contained immutable phase brief
    depends_on: [p8-enforce-budgets]
    complexity: M
    touches: [src/tld/implementation/brief.py, src/tld/implementation/controller.py, src/tld/workers/local.py, adapters/opencode/assets/tld-implementer.agent.md, tests/core/test_brief.py, tests/adapters/opencode/test_native_implement.py, tests/adapters/opencode/test_native_entry.py, tests/adapters/opencode/test_native_reliability.py]
    edit: [src/tld/implementation/brief.py, src/tld/implementation/controller.py, src/tld/workers/local.py, adapters/opencode/assets/tld-implementer.agent.md, tests/core/test_brief.py, tests/adapters/opencode/test_native_implement.py, tests/adapters/opencode/test_native_entry.py, tests/adapters/opencode/test_native_reliability.py]
    read: [src/tld/plan/manifest.py]
    verify:
      - run: .venv/bin/python -m pytest -q -k brief
      - run: .venv/bin/python -m pytest -q -k native
    brief: |
      Read first: docs/guides/opencode-native-run.md
      Implement section 3.4 for native runs: headings, fixed lines, refusals, size rule. The agent card says: work from the brief, do not read the plan, read large files in ranges. The native fixtures (test_native_entry, test_native_implement, test_native_reliability) pass v2_text(base=…) with a cross-cutting subsection added; the shared PLAN and legacy tests stay unchanged.
      Tests: the exact text for a plan with two dependencies, scenarios, lists and ranges of sections and a ### line inside a code fence; each refusal with no ledger, ref or gate; size at the limit and one byte over through the real Controller._prompt with non-ASCII text and maximal feedback; byte-identical brief on retry and resume; changed stored brief; no plan path; legacy task unchanged.
    acceptance:
      - "Scenarios `Stable brief`, `Incomplete contract` and `Unresolved or oversized brief` pass as tests"
  - id: p10-compaction-recovery
    title: One seeded retry after a compaction output-limit failure
    depends_on: [p9-phase-brief]
    complexity: M
    touches: [src/tld/workers/opencode_run.py, src/tld/workers/native.py, src/tld/workers/local.py, src/tld/workers/worktree.py, src/tld/implementation/controller.py, tests/core/test_native_worktree.py, tests/core/test_opencode_run.py, tests/adapters/opencode/test_native_reliability.py]
    edit: [src/tld/workers/opencode_run.py, src/tld/workers/native.py, src/tld/workers/local.py, src/tld/workers/worktree.py, src/tld/implementation/controller.py, tests/core/test_native_worktree.py, tests/core/test_opencode_run.py, tests/adapters/opencode/test_native_reliability.py]
    read: [src/tld/implementation/brief.py]
    verify:
      - run: .venv/bin/python -m pytest -q -k native
      - run: .venv/bin/python -m pytest -q -k opencode_run
    brief: |
      Read first: docs/architecture/opencode-native.md
      Implement section 3.7: compaction_error, Result.salvage, Job.seed, Workspace.seed.
      Tests, joined: attempt 1 edits A and emits compaction.failed; attempt 2 sees A before doing anything and edits B; the commit holds both, the brief is identical, the first worktree is unchanged, budgets add up. Salvage is refused and the run stops for: a changed shared ref, a changed Git config, an out-of-scope file, a protected path. Also: second failure ends with two turn.start; unsettled seeds nothing; moved base content and other messages are not seeded; deletion applies; a symlinked parent is refused.
    acceptance:
      - "Scenarios `Recovery succeeds`, `Recovery fails` and `Salvage passes every check` pass as tests"
  - id: p11-report
    title: tld ops native-report
    depends_on: [p8-enforce-budgets]
    complexity: S
    touches: [src/tld/ops/native_report.py, src/tld/cli.py, tests/core/test_native_report.py, tests/adapters/opencode/test_native_report_run.py, docs/reference/cli.md]
    edit: [src/tld/ops/native_report.py, src/tld/cli.py, tests/core/test_native_report.py, tests/adapters/opencode/test_native_report_run.py, docs/reference/cli.md]
    read: [src/tld/implementation/ledger.py, src/tld/workers/native_config.py, tests/adapters/opencode/test_native_reliability.py]
    verify:
      - run: .venv/bin/python -m pytest -q -k native_report
    brief: |
      Read first: docs/guides/opencode-native-run.md
      Implement the report of section 3.8, registered ("ops", "native-report") with its row in docs/reference/cli.md. Never write under --state.
      Tests: every outcome maps to one class; a contained attempt then a delivered one; a phase_verified ledger; limits from delivered only, warning at 4 not 5; one run of the real fake path is reported and the state is unchanged.
    acceptance:
      - "Scenario `Contained is not delivered` passes as a test"
  - id: p12-eval-phase
    title: Single-phase evaluation mode
    depends_on: [p10-compaction-recovery]
    complexity: M
    touches: [adapters/opencode/implement.py, src/tld/implementation/controller.py, src/tld/workers/native_preflight.py, tests/adapters/opencode/test_native_phase_eval.py]
    edit: [adapters/opencode/implement.py, src/tld/implementation/controller.py, src/tld/workers/native_preflight.py, tests/adapters/opencode/test_native_phase_eval.py]
    read: [adapters/opencode/plan.py, tests/adapters/opencode/test_native_entry.py]
    verify:
      - run: .venv/bin/python -m pytest -q -k native
    brief: |
      Read first: docs/guides/opencode-native-run.md
      Implement the evaluation mode of section 3.8.
      Tests through implement.run with fakes and a profile requiring reflektor at dod: accepted with --phase-eval and refused without it; a manifest with two phases or a dependency is refused; success ends phase_verified with dod commands run, no final review turn, no push and no pull request; --resume-publication refuses; a failing dod command ends blocked; a third attempt and a second resume are refused; a resume without the flag, and a normal run resumed with it, are refused; main prints that the evaluation ended and does not suggest --resume-publication.
    acceptance:
      - "Scenario `Phase evaluation never publishes` passes as a test"
  - id: p13-retire
    title: Guide, architecture, spec archive and changelog
    depends_on: [p2-seed-tooling, p3-worktree-env, p10-compaction-recovery, p11-report, p12-eval-phase]
    complexity: S
    touches: [docs/guides/opencode-native-run.md, docs/architecture/opencode-native.md, docs/README.md, CHANGELOG.md, openspec/**]
    edit: [docs/guides/opencode-native-run.md, docs/architecture/opencode-native.md, docs/README.md, CHANGELOG.md]
    read: []
    verify:
      - run: .venv/bin/python cli/tld ops docs-index check
      - run: .venv/bin/python cli/tld ops spec validate
    brief: |
      Read first: docs/guides/opencode-native-run.md, docs/architecture/opencode-native.md
      1. Guide: keys, seed build and check, the probes of section 3.10, the report, evaluation mode, the D5 route and limits of section 3.8, the checklist of section 3.11.
      2. Architecture doc: sections 3.2 to 3.7 as built.
      3. CHANGELOG.md [Unreleased]: one Added and one Changed entry.
      4. Spec, in order: reconcile openspec/changes/native-worker-reliability/ with the deviations file; `git diff --quiet $(git merge-base HEAD origin/main) origin/main -- openspec/specs` must exit 0, else stop blocked; `tld ops spec archive --profile .tld/toolkit.yaml native-worker-reliability`; validate; no TBD in openspec/specs; commit.
    acceptance:
      - "`tld ops spec validate` exits 0 and openspec/changes/native-worker-reliability does not exist"
      - "`tld ops docs-index check` exits 0"
```
