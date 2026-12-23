# Deterministic native worker reliability and execution supervision

> Historical record once merged: read it only to understand why a change was made.

## Summary

**Use it:** An operator builds a verification seed once, pins its digest in the native configuration and runs `implement.py --runtime native` as before. Each phase worker gets one self-contained brief. `tld ops native-report --state <dir>` shows what was delivered, what was only contained and which limits past runs support.

**Scope:** The native OpenCode runtime only. Offline verification in fresh trees, local-model identity, capability stops, phase briefs, progress supervision (records by default), one seeded retry after a compaction output-limit failure, and the report. The Claude route and the legacy sandbox route do not change. Nothing from issue #144 is assumed; native `reflektor` stays there, so a full native run of this repository still needs it. No new service, database, model, context-window or architecture-model change.

**Security:** A turn that used a non-local model, completed a network or subagent tool, or used an edit tool outside its worktree stops for a human. Verification seeds are digest-pinned and copied per command. Local Git transport is allowed only when a seed is configured. Network blocking, user separation and gateway routing remain infrastructure controls; the application cannot enforce them.

**Performance:** Each seeded verification command and each attempt gets its own environment, about two seconds plus the seed copy.

**Review focus:** Preparation as a separate controller step (3.2). When a stop may be retried (3.5). Supervision enforcement only after a probe on the pinned OpenCode version (3.6). Compaction recovery as a seeded new worktree, never a second writer (3.7).

## 1. Goal

Make the native execution environment reliable and measurable before the local model's engineering ability is judged (D5): checks that mean the same thing every time, a worker that knows exactly its task, stops that are deterministic and recorded, and reports that never count containment as delivery. Tracking issue: https://github.com/tkcs-lab/tkcs-lab-devflow/issues/150

## 2. Current state

Gap analysis against main at `5c28004`.

| Capability | Today | Verdict |
|---|---|---|
| One phase per worker, explicit base, edit and read paths | `Implementation._start`, `Job` (`src/tld/implementation/controller.py`) | exists |
| Controller owns commits and publication | `Workspace.proposal`, `Repository.stage`, `publication.py` | exists |
| Out-of-scope change detection | `rejected_scope`, `rejected_invariants`, `unexpected` (`src/tld/workers/worktree.py`) | exists |
| Verification commands in the task | `_phase_task` sends brief and acceptance, not commands | extend |
| Phase-only context | `_phase_task` says "Follow the approved plan"; the plan is in the read list | missing |
| Local model identity | configured models are checked (`native.py` `_work`); the model that answered is not | extend |
| Capability violations in a turn | run events are read only for session, text and the final `stop` (`opencode_run.decode`) | missing |
| Fresh-tree verification | `Controller.verify_commands` (`src/tld/workers/local.py`), environment in `NativeController._offline` | extend |
| Deadline, stall, output cap, cancel | `process.run`, `Handle.cancel` | exists |
| Progress measurement, typed budget stops | none; `process.run` buffers output and has no observer | missing |
| Attempt accounting | 2 attempts per wave, budget 4 per phase (`ATTEMPTS`, `ATTEMPT_BUDGET`) | reuse |
| Journal and ledger | typed append-only `native-journal.jsonl`, `ledger.py` | extend |
| Session recovery | resume abandons attempts and asks a human for possibly active sessions; `-s` is never used | reuse |
| Compaction failure | no error event is decoded; the turn is `failed` and retried from nothing | missing |
| Reliability telemetry | ledger attempt records only; no metrics or report | missing |

Why this repository cannot verify itself natively (#144 section 3.13), measured on 2026-12-23 in fresh trees without network: the reused `.venv` is one of four causes. The others are the missing `.git` directory (tests use Git; the org base profile is cached only under `.git`), `GIT_ALLOW_PROTOCOL=""` (tests use local remotes) and the OpenSpec npm cache. A preparation step in the throwaway tree took about 2 s and made the test files that had failed for the first three causes pass, except three install tests that switch to an unprivileged user and could not reach a root-owned temporary tree in the research sandbox. OpenSpec from a seeded cache was not tried.

OpenCode facts. Captured 2.6.4 evidence (`docs/plans/143/evidence/`): the JSON stream carries `tool_use` (tool name, input, status) and `step_finish` (tokens); only the `shell` tool was captured. Observed on the 2.x beta `0.0.0-beta-19271` against a fake model on 2026-12-23, not on 2.6.4: a failed compaction emits `{"type":"error","error":{"type":"compaction.failed","message":"Compaction summary reached the output token limit"}}` and the client exits 1; resuming the same session compacted the same history again; a new session worked. There is no abort or compact subcommand. Cancelling the client before the first token stopped the server turn; a cancel during generation is unproven.

No D0–D3 data or historical run numbers were available (owner decision: budgets are provisional).

## 3. Design

### 3.1 Cross-cutting requirements

- Extend the one controller, journal and ledger. No second orchestrator, state machine, service or database.
- Change the native runtime only. A run without the new configuration keys behaves as today, except for sections 3.3 and 3.4 and the built-in capability stop of 3.5.
- Tests use the fake `opencode` and temporary repositories. No test calls a live model or the network.
- A stop or rejection never yields a proposal, and is never recorded as delivery.
- Do not touch Wave 2 worktrees or anything under the operator's worktree root that the run did not create.
- Errors name the rule that failed. Never truncate an approved requirement.

Fixtures the ask requires, and the tests that hold them:

| Fixture | Test | Phase |
|---|---|---|
| Productive but slow, nonproductive, repeated reads, repeated repairs | `test_progress.py` (rules), `test_native_supervision.py` (live) | p5, p6 |
| Compaction failure and recovery | `test_native_reliability.py` | p7 |
| Unauthorized scope changes | existing `test_native_scope_and_invariant_outcomes`, plus a write outside the worktree | p6 |
| Independent cancellation | `test_native_supervision.py` | p6 |
| Verification environment isolation | `test_verify_seed.py` | p1 |

`tests/adapters/opencode/test_native_reliability.py` is the joined level: a scriptable fake `opencode` driven through `implement.run` with the real `NativeController`, one script per worktree label and one session id per turn. Fakes wait on files, not sleeps.

### 3.2 Verification environment

Two optional native configuration keys, both or neither: `verify_seed` (absolute directory, outside the checkout, the controller state, `worktree_root` and every `verify_path` entry) and `verify_seed_sha256`.

New module `src/tld/workers/verify_seed.py`:
- `digest(path) -> str`: SHA-256 over the sorted lines `<relpath>\0<755|644>\0<sha256 of bytes>\n` of every regular file. A symlink or special file raises `Blocked("verify seed: links and special files are not allowed: <relpath>")`.
- `copy(source, target, expected)`: copies, then compares `digest(target)`; mismatch raises `NeedsHuman("verify seed: digest differs from verify_seed_sha256")`.
- `python -m tld.workers.verify_seed digest <dir>` prints the digest.

Seed layout: `bin/prepare-repo`, `bin/prepare-env` (operator-owned executables), plus data such as `wheels/`, `cache/`, `base/`.

`NeedsHuman(Blocked)` is new in `src/tld/workers/repository.py`; `HumanRequired` in the controller becomes its subclass, and `_try_phase` never retries a `NeedsHuman`.

`Controller.verify_commands` calls a new method `_check(tree, home, argv, run)` that defaults to `_offline`. `NativeController._check` with a seed: copy the seed to `home/seed`; run `bin/prepare-repo` then `bin/prepare-env` with cwd `tree`, each as its own `process.run` with `verify_seconds`; then run the command. All three get, besides today's environment: `TLD_VERIFY_SEED=<home>/seed`, `TLD_CACHE_DIR=<home>/seed/cache`, `PIP_NO_INDEX=1`, `PIP_FIND_LINKS=<home>/seed/wheels`, `GIT_ALLOW_PROTOCOL=file`. A non-zero or timed-out preparation raises `NeedsHuman("verification environment: <script> failed: <last 500 bytes of stderr>")`; a cancelled one returns the cancelled exit. Nothing is sourced, so a script cannot end the command's shell. `offline_command` (used by retirement and structural checks, which read the tree back) never prepares.

For an implementation worktree, after `provision`, `NativeController` copies the seed to `<state>/seed/<label>` and runs only `bin/prepare-env` with cwd the worktree, so the worker can run its verification commands. `prepare-repo` must never run there. Its environment is the check environment of this section with `HOME` and `TMPDIR` set to `<state>/seed/<label>/home`. The worker can then run `.venv/bin/python …` commands; it cannot install anything. A failure raises `NeedsHuman`. After `prepare-repo` and `prepare-env` in a scratch tree the controller runs `check_inputs`; a changed tracked file raises `NeedsHuman`.

`Result` gains `stop: str = ""`: a reason that needs a human. `NativeController._execute` catches `NeedsHuman` before its general handler (a `Blocked` is a `ValueError`) and sets `stop`; `_accept_phase` raises `NeedsHuman(result.stop)`.

`python -m tld.workers.verify_seed check --native-config <file> --project <checkout> --commit <sha>` runs every `verify.fast` and `verify.dod` entry of the resolved profile through `NativeController.verify_commands` at that commit, prints one pass or fail line per command and exits 1 on any failure.

The native preflight checks the digest and adds `verify_seed_sha256` to the `native` facts, so a resume with another seed is refused.

Reference scripts in `tools/verify-seed/`: `prepare-repo` (`git init -q -b main`, `git add -A -f`, one commit with a fixed `tld-verify` identity, then copy `$TLD_VERIFY_SEED/base` to `.git/tld/base` when present), `prepare-env` (when `$TLD_VERIFY_SEED/wheels` and `tests/requirements.txt` exist: `python3 -m venv .venv` and `.venv/bin/python -m pip install -q -r tests/requirements.txt`, so the requirements of the commit under test are what gets installed and a missing wheel fails), and `build <dir>` (the only step that needs network: `pip download -r tests/requirements.txt -d <dir>/wheels`; `TLD_CACHE_DIR=<dir>/cache` with `tld ops spec validate`, then delete every `node_modules/.bin`; `tld profile base fetch` and copy the cached `*.yaml` and `*.json` to `<dir>/base`; copy the two scripts to `<dir>/bin`; print the digest).

Rejected: a profile key `verify.prepare` (schema change, and the script would come from the tree a worker can edit); a sourced script (an `exit 0` in it passes a check that never ran); a shared prebuilt `.venv` (contamination between runs); changing the fresh tree itself (weakens its meaning for every repository).

### 3.3 Local model identity

`opencode_run.export(config, session, *, cwd, env) -> dict | None` wraps today's export call; `confirm` uses it. `opencode_run.foreign_models(data, allowed) -> list[str]` returns every `<providerID>/<id>` of an assistant message that is not in `local_models`. After every turn with a session id, whatever its result, `NativeController` exports and checks. A foreign model sets `Result.stop = "native identity: model <name> is not in local_models"`; a turn that finished also gets outcome `rejected_capability`, and a turn that did not finish keeps its outcome, so it stays listed as possibly active. No export gives `identity: unverified` (a completed turn already fails without an export). `export` takes `cancel` and `seconds`; after a cancel it is bounded to 5 s. Identity is recorded on every result record, review and role turns included.

The controller raises `NeedsHuman(result.stop)` for a phase attempt (`_accept_phase`), a role (`_roles`) and the final review (`_finalize`).

`Job` gains `checks: tuple[str, ...] = ()`, filled by `Implementation._start` with the profile's `verify.fast` entries and the phase's `verify` commands; section 3.6 uses it. Cloud review identity does not exist in the native route on main; #144 adds it. Until then every native turn, reviews included, must be local.

### 3.4 Phase brief

New module `src/tld/implementation/brief.py`, pure: `build(plan_text, data, phase_row, edits, reads, checks) -> str`. The text holds, in this order and with fixed headings: phase id and title; `Steps` (the manifest brief); `Acceptance`; `Verification commands` (the profile's `verify.fast` entries, then the phase's `verify` entries, followed by the line `The environment is already prepared: skip any step that creates a virtual environment or installs packages.`); `Edit paths`; `Read paths` (without the plan file); `Referenced plan sections`; `Cross-cutting requirements`; `Dependency contracts` (for each `depends_on` phase: id, title, its edit files and its acceptance items); and the fixed lines `Do not read the plan file. Inspect only what a step needs. The edit_paths of the task override the list above.`

Referenced sections are the dotted references in the steps: `section 3.4`, lists (`sections 3.2, 3.4 and 3.6`) and ranges (`sections 3.2 to 3.5`, every number between); each must be a heading `### 3.4 …` of the plan, copied whole. A missing one raises `Blocked("phase brief: section <n> named by <phase> is not in the plan")`. Cross-cutting requirements are the subsection whose heading ends in `Cross-cutting requirements`; when there is none the brief says `None recorded.`

`Implementation.__init__` builds every brief when `native` is set, so the preflight probe refuses before a ledger exists. `initialize` writes `<ledger dir>/briefs/<phase id>.md` and records its SHA-256; `_phase_task` reads it back, checks the digest (`Blocked("phase brief: the stored brief changed")`) and embeds it in the task JSON as `brief`, without `plan` and without "Follow the approved plan". Size rule: `local.py` gains a pure `encode_prompt(base, task, paths) -> str`, used by `_prompt` and by the brief check, so both measure the same bytes. With empty feedback, the encoded prompt plus 200 bytes for the native base-check line plus `FEEDBACK_ALLOWANCE = 6000` must be at most `MAX_PROMPT_BYTES`, else `Blocked("phase brief: <phase> needs <n> bytes; the limit is <m>")`. Retry feedback is cut until the encoded prompt fits: first the check `stdout` and `stderr`, then `role_messages`, then the end of `failure`. The legacy route keeps today's task. The agent card `tld-implementer.agent.md` says: work from the brief; do not read the plan.

Rejected: a new manifest key for contracts (a schema change that older releases refuse); giving the worker a brief file (it would have to live outside the worktree or enter the diff).

### 3.5 Stops, retries and settlement

`opencode_run.settled(data) -> bool`: the export's `info.outcome` is a non-empty string, or `info.time.idle` is greater than `info.time.busy`. After a turn that the controller stopped or that failed on compaction (`no_progress`, `limit_exceeded`, `capability_violation`, `compaction_failed`), it polls the export every 2 s, each export bounded by the time left of 30 s (injectable clock and sleep, ends at once on cancel). Not settled, an export failure, or no session id: the outcome becomes `unsettled` and `Result.stop = "native session: the stopped turn may still be running (<session or unknown>)"`. Only `unsettled` is added to `native_config.POSSIBLY_ACTIVE`: a settled turn is finished and is not listed as an orphan. `capability_violation` always sets `stop`; a settled `no_progress`, `limit_exceeded` or `compaction_failed` is a failed attempt under the existing one-retry rule. `timed_out` and `stalled` keep today's behaviour.

### 3.6 Progress supervision

New module `src/tld/workers/progress.py`, pure and model-independent: `Monitor(limits, *, cwd, edit_paths, read_paths, checks, digest, clock)`, `feed(chunk: bytes) -> str` (the rule that stops the turn, or `""`; an empty chunk only advances time) and `report() -> dict`. It buffers partial lines and ignores lines it cannot parse. It calls `digest()` after each completed tool event and at most once every 5 s on empty chunks. `feed` checks `capability_violation` for each event before it calls `digest()`. An exception from `digest()` is caught inside the Monitor, counted in the report and gives no progress credit; it never skips an event or a rule.

Progress, which resets the no-progress windows: (a) `digest()` of the edit paths returns a value never seen in this turn; (b) a shell call equal to one of `checks` exits 0, credited once per check; (c) the first completed read of each edit or read path. Everything else is activity.

Rules:

| Rule | Fires when | Outcome |
|---|---|---|
| `no_progress` | since the last progress, requests > `no_progress_requests` and seconds > `no_progress_seconds` (both configured) | `no_progress` |
| `repeated_read` | one identical `read`, `glob` or `grep` call completes more than `repeat_reads` times since the last progress | `no_progress` |
| `repeated_failure` | one signature (command, exit code, set of lines starting `FAILED ` or `ERROR `) occurs more than `repeat_failures` times; counted across edits; cleared when that command passes or its set changes | `no_progress` |
| `max_requests` | `step_finish` count > `max_requests` | `limit_exceeded` |
| `max_output_tokens` | output plus reasoning tokens > `max_output_tokens` | `limit_exceeded` |
| `capability_violation` | a tool `webfetch`, `websearch`, `subagent` or `task` completed, or an `edit` or `write` completed on a path outside `cwd` | `capability_violation` |

A denied or failed forbidden call is recorded only. Compaction events are recorded and never a rule. Elapsed time is bounded by the existing `deadline_seconds`.

Optional native configuration key `supervision`, an object with only these keys: `mode` (`record` default, or `enforce`), `probed_opencode_version`, and positive integers `no_progress_requests`, `no_progress_seconds`, `max_requests`, `max_output_tokens`, `repeat_reads`, `repeat_failures`. `enforce` needs `probed_opencode_version == opencode_version`, else `Blocked("native config: supervision enforce needs probed_opencode_version equal to opencode_version")`. In `record` mode `feed` returns `""` for every rule except `capability_violation`, and the report lists each rule's first `would_stop` with its counters.

`process.run` gains `watch: Callable[[bytes], str] | None = None`, called with every stdout chunk as it is read, the last one before the pipes close included, and with `b""` on idle loop turns; a non-empty return ends the process with state `failed` and reason `stopped by supervision: <rule>`; an exception from `watch` is recorded in the report and stops nothing. `digest` hashes the edit paths with `Workspace._read_file` (no symlinks, bounded). Each turn writes `<state>/evidence/<label>/supervision.json` (mode, limits, counters, totals, elapsed, longest gaps, would_stop, rule, identity) and, when a rule fired or would have, one journal event `supervision` with the rule as `outcome`.

### 3.7 Compaction recovery

`opencode_run.compaction_error(stdout) -> str` returns the message of the first `error` event of type `compaction.failed`, else `""`. A failed turn with such an event has outcome `compaction_failed` (or `unsettled`, section 3.5). When it settled and the message contains `output token limit`, the controller takes the worktree's checked changes through `Workspace.proposal` into `Result.salvage` (a refused proposal sets `stop`). `_try_phase` passes them as `Job.seed` to the one automatic retry: a new worktree, the same brief, the changes written uncommitted by `Workspace.seed(path, changes)` (only edit paths, no symlinks), and feedback that lists the files. A path whose content at the new base differs from the salvaged change's `before` is not seeded. The old worktree stays. At most one seeded retry per phase; after a crash the seed is not restored and a resumed attempt starts clean. A compaction failure with another message is an ordinary failed attempt.

Rejected: `-s` resume of the same session (it compacts the same history again); a new session in the same worktree (the server turn may still write there, and two turns per attempt break the journal's resume rules); forking OpenCode or a compaction engine of our own. The operator may also raise the model's output limit or adjust OpenCode's compaction settings; that needs no context-window change and no code.

### 3.8 Report and D5 readiness

`tld ops native-report --state <dir> [--json]` (`src/tld/ops/native_report.py`, read-only) reads each `implement-*/ledger.json`, its journal and `supervision.json` files. Classes: `delivered` (attempt `integrated` and run state `verified`, `publishing` or `pr_open`), `integrated_undelivered`, `contained` (outcomes `no_progress`, `limit_exceeded`, `capability_violation`, `rejected_capability`, `rejected_scope`, `rejected_invariants`, `compaction_failed`, `unsettled`, `timed_out`, `stalled`, `output_limit`), `interrupted` (`abandoned`, `cancelled`), `failed` (every other outcome, `incomplete`, `unavailable`, `session_missing` and `session_invalid` included). From delivered attempts only it proposes each limit as 1.5 times the observed maximum, rounded up, with the sample size, a warning below 5, and how many delivered attempts each current limit would have stopped.

D5 may start when all of these hold: every `verify` command of the profile passes on the controller host through the seeded native verification with egress blocked; the probes of ma2 are recorded and `probed_opencode_version` is set; at least 5 delivered attempts were recorded and `enforce` limits come from the report; no delivered attempt carries a would-stop under those limits; identity was `verified` for every counted turn; D5 results report delivery and containment separately.

### 3.9 Dependencies on issue #144

No phase needs unreleased #144 work. No #144 phase has started.

- Needed for a full native run of this repository, not for this plan: #144 p8 (native `reflektor`, with p1, p2, p5, p6, p7 before it). This plan claims only that the verification commands pass in native verification.
- Overlaps that #144 must be revised against: its p1, p2, p6, p10 to p13 and p15 edit `native_config.py`, `opencode_run.py`, `native.py`, `local.py`, `worktree.py`, `controller.py`. Its `seeded` mode can reuse `Job.seed`; its retry gate must include `unsettled`; its section 3.13 wording ("cannot run natively") changes.
- Not used here: `session_resume`, correction rounds, cloud review identity, telemetry export.

### 3.10 Infrastructure prerequisites, deployment and migration

Controls the application cannot enforce: egress blocking for the controller user and the OpenCode server; separate users or a container so a worker cannot edit the seed, briefs, ledger or evidence (digests detect some changes and prevent none); gateway routing that offers only local models; the OpenCode permission configuration.

Deployment checklist: release tld and reinstall the OpenCode assets (preflight needs equal versions); `python3`, `git`, `node`, `npm` on `verify_path`, the same Python version as the wheels; build the seed with `tools/verify-seed/build`, make it read-only for the worker user, pin its digest; run in `record` mode; probe (ma2); enable `enforce` (ma3).

Backward compatibility: configuration version stays 1 and the new keys are optional. An interrupted run made by an older release is not resumed (already true: the installation facts differ). An older tld rejects a journal with the new events. Rollback: remove the keys and reinstall the previous release; finish or abandon open runs first.

### 3.11 Probe of the pinned OpenCode version

Three runs against the operator's native server, recorded in the guide:
1. One turn that reads a file, edits it, runs a failing command and asks for a denied tool: `supervision.json` must count each event.
2. One cancel during generation: the session export must show the turn as finished within 30 s.
3. One forced compaction failure (a model entry with a very small output limit): the run output must hold the `compaction.failed` error event.

`probed_opencode_version` is set only when all three pass.

## 4. ADRs

None (this repository has no ADR directory).

## 5. Manual steps

### Before implementation

None.

### After implementation

**ma1 — Build a seed and verify this repository offline (about 30 minutes).**
1. On the controller host, check out the feature branch.
2. Run `tools/verify-seed/build /opt/tld-seed` with network access. It prints the digest.
3. Add `verify_seed` and `verify_seed_sha256` to the native configuration (guide: https://github.com/tkcs-lab/tkcs-lab-devflow/blob/feature/native-worker-reliability/docs/guides/opencode-native-run.md).
4. As the controller user with egress blocked, run `python -m tld.workers.verify_seed check --native-config <file> --project <checkout> --commit <head sha>`.
5. Report: pass or fail per command.

**ma2 — Probe the pinned OpenCode (about 45 minutes).**
1. With the native server running, do the three runs of the guide's "Probe" section (section 3.11).
2. Check each pass condition there.
3. Report: pass or fail for each of the three. Do not set `probed_opencode_version` when one fails.

**ma3 — Calibrate before D5 (after at least 5 delivered attempts).**
1. Run `tld ops native-report --state <dir>`.
2. Copy the proposed limits into `supervision`, set `probed_opencode_version`, set `mode` to `enforce`.
3. Report the sample size and the limits.

## 6. Risks and open questions

| Risk | Effect | How it is recognised; what to do |
|---|---|---|
| 2.6.4 event shapes differ from the beta and the capture | rules never fire or misread | ma2; unknown shapes never stop a turn; enforcement stays off |
| The export never shows a stopped turn as finished | every stop needs a human | ma2; fail-safe; do not weaken `settled` |
| 2.6.4 reports compaction failure differently | recovery is inert | ma2; adjust `compaction_error` in a follow-up |
| Limits come from too few successes | false stops | report warns below 5; record mode first |
| A worker as the same user edits seed or evidence | false results | digests detect seed changes; needs user separation |
| Some tests need an unprivileged user or writable tool paths | ma1 fails on the host | report the test; do not skip or weaken it |
| A tool is missing on `verify_path` | `NeedsHuman` at preparation | the message names the script and stderr |
| #144 merges first after all | conflicts in shared files | the worker reports `status=blocked`; re-plan |
| A brief misses context the plan has elsewhere | worker deviates | cross-cutting section and named sections; `Deviations:` lines |

A worker that finds the named code different from section 2 or a brief stops with `status=blocked`.

## Implementation manifest

```yaml
plan_slug: native-worker-reliability
manifest_version: 2
feature_branch: feature/native-worker-reliability
tracking_issue: 150
spec_change: native-worker-reliability
max_parallel: 2
manual_after:
  - id: ma1-seed-offline-verify
    title: Build a verification seed and pass every verify command natively with egress blocked
    why: CI cannot show that the real host runs the checks offline
  - id: ma2-probe-opencode
    title: Probe events, cancel and compaction failure on the pinned OpenCode version
    why: event shapes and stop behaviour are only observed on a beta and a fake
  - id: ma3-calibrate-limits
    title: Set enforce limits from the report before D5
    why: budgets are provisional until real delivered runs exist
verify_after_merge:
  - .venv/bin/python -m pytest -q -k native
final_checks:
  - "`tld plan deviations check --file docs/plans/150/deviations.md --plan docs/plans/150/plan.md --all` exits 0"
  - the changelog has entries under [Unreleased] and no new version heading
  - "`tld ops docs-index check --profile .tld/toolkit.yaml` exits 0"
  - "`tld ops spec validate --profile .tld/toolkit.yaml` exits 0 and `openspec/changes/native-worker-reliability` does not exist"
phases:
  - id: p1-verify-seed
    title: Seeded, prepared native verification and worktree environment
    depends_on: []
    complexity: M
    touches: [src/tld/workers/verify_seed.py, src/tld/workers/native_config.py, src/tld/workers/repository.py, src/tld/workers/local.py, src/tld/workers/native.py, src/tld/workers/native_preflight.py, src/tld/implementation/controller.py, tests/core/test_verify_seed.py, tests/core/test_native_config.py, tests/core/test_native_controller.py, tests/adapters/opencode/test_native_reliability.py]
    edit: [src/tld/workers/verify_seed.py, src/tld/workers/native_config.py, src/tld/workers/repository.py, src/tld/workers/local.py, src/tld/workers/native.py, src/tld/workers/native_preflight.py, src/tld/implementation/controller.py, tests/core/test_verify_seed.py, tests/core/test_native_config.py, tests/core/test_native_controller.py, tests/adapters/opencode/test_native_reliability.py]
    read: [src/tld/workers/process.py, src/tld/workers/worktree.py]
    verify:
      - run: .venv/bin/python -m pytest -q -k verify_seed
      - run: .venv/bin/python -m pytest -q -k native
    brief: |
      Read first: docs/guides/opencode-native-run.md, docs/architecture/opencode-native.md
      Implement section 3.2 except the `check` command.
      1. Create src/tld/workers/verify_seed.py with digest, copy and the `digest <dir>` command line.
      2. Add NeedsHuman(Blocked) to repository.py; make HumanRequired in controller.py subclass it; in _try_phase re-raise every NeedsHuman without a retry.
      3. Add the optional keys verify_seed and verify_seed_sha256 to native_config.load (both or neither) with the path rules of section 3.2, and to NativeConfig with default None.
      4. In local.py add Controller._check(tree, home, argv, run) returning self._offline(...) and call it from verify_commands.
      5. Add Result.stop in local.py, catch NeedsHuman in NativeController._execute, raise it from _accept_phase. In native.py override _check, give _offline an optional extra environment, and prepare the worktree environment after provision. Never call prepare from offline_command.
      6. In native_preflight.check verify the digest and add verify_seed_sha256 to the facts only when configured.
      7. Tests with two tiny shell scripts as the seed: digest, link refusal, mismatch, per-command isolation, preparation failure starts no retry, expect_exit with a preparation failure, a script doing `exit 0` in prepare still runs the command, no seed means today's environment.
      8. Isolation tests: the first command appends in place to an existing seed file and writes to $HOME and .venv; the second sees the original bytes and no leftover, and the source digest is unchanged. Two worktree labels get separate copies. A read-only seed (0444 files, 0555 directories) has the pinned digest and its copy is writable and removable. Preparation timeout stops for a human, cancel gives `cancelled`, offline_command with a seed prepares nothing, a preparation that changes a tracked file stops for a human.
      9. Create tests/adapters/opencode/test_native_reliability.py (section 3.1) with `test_worktree_preparation_failure_starts_no_retry` (prepare-env exits 1 only in a linked worktree: zero turn.start, one attempt, state blocked) and `test_prepare_repo_never_runs_in_the_worktree` (its marker is absent, HEAD is the base).
      Stop with status=blocked when verify_commands no longer materializes a tree without .git, or offline_command is not the caller of _offline.
    acceptance:
      - "Scenario `Seeded offline check` passes as a test in tests/core/test_verify_seed.py"
      - "Scenario `Seed or preparation failure` passes in test_native_reliability.py: one ledger attempt, state blocked, no phase result ref"
      - without the new keys the existing native tests pass unchanged
  - id: p5-progress-core
    title: Pure progress monitor over run events
    depends_on: []
    complexity: S
    touches: [src/tld/workers/progress.py, tests/core/test_progress.py]
    edit: [src/tld/workers/progress.py, tests/core/test_progress.py]
    read: [tests/fixtures/opencode-native/run-events.jsonl, src/tld/workers/opencode_run.py]
    verify:
      - run: .venv/bin/python -m pytest -q -k progress
    brief: |
      Read first: docs/architecture/opencode-native.md
      Implement the Monitor of section 3.6: progress kinds, the rule table, record and enforce behaviour, report().
      1. A dataclass Supervision(mode, probed_opencode_version, six optional limits) and class Monitor with feed and report.
      2. Tool fields: part.tool, part.state.status, part.state.input (command, or path or filePath), exit at part.state.metadata.metadata.exit, output at part.state.output. A missing or odd field means the event is ignored.
      3. Tests with a fake clock and hand-written event lines:
         - every rule, parametrised at the limit (no stop) and one above it (stop with that rule);
         - no_progress: only requests exceeded, only seconds, then both; only the last stops;
         - productive-slow and nonproductive share one event list and one enforce-mode limit set and differ only in the digest values;
         - digest A, B, A gives no second credit for A; a command alternating pass and fail is credited once; the same failing test after different edits fires repeated_failure;
         - many compaction errors alone, in enforce mode with every limit set, stop nothing;
         - denied call recorded; forbidden completed tool; a malformed event followed by a forbidden tool still stops;
         - write paths: absolute inside, relative inside, `../`, a sibling with the same prefix, a symlink leading out, a missing path;
         - replaying tests/fixtures/opencode-native/run-events.jsonl gives 2 requests, 154 output tokens, one completed shell call;
         - a `digest` that always raises: a forbidden completed tool still stops, also after other events in the same chunk, and no_progress still fires;
         - partial lines, unknown events, digest cadence.
      No import from native.py, controller.py or any model name.
    acceptance:
      - "Scenarios `Record mode never stops`, `Productive slow worker continues`, `Repeated reads and repeated failures` and `Denied call` pass as tests in tests/core/test_progress.py"
  - id: p2-seed-tooling
    title: Reference seed scripts and the seed check command
    depends_on: [p1-verify-seed]
    complexity: M
    touches: [tools/verify-seed/build, tools/verify-seed/prepare-repo, tools/verify-seed/prepare-env, tests/core/test_verify_seed_tools.py, src/tld/workers/verify_seed.py]
    edit: [tools/verify-seed/build, tools/verify-seed/prepare-repo, tools/verify-seed/prepare-env, tests/core/test_verify_seed_tools.py, src/tld/workers/verify_seed.py]
    read: [tests/requirements.txt, src/tld/ops/spec.py, src/tld/profile/base.py]
    verify:
      - run: .venv/bin/python -m pytest -q -k verify_seed_tools
    brief: |
      Read first: docs/guides/opencode-native-run.md
      Write the three POSIX sh scripts of section 3.2, mode 0755, `set -eu`. build copies the other two into <dir>/bin.
      Add the `check` command line of section 3.2 to verify_seed.py, loading the profile as `tld profile validate --resolved` does.
      Tests, with no network: prepare-env installs a tiny wheel built by the test and .venv/bin/python imports it; build with stub python3, npm and tld on PATH produces the section 3.2 layout with no links and prints the digest `verify_seed digest` returns; one test runs the reference scripts through `check` on a small repository whose verify command needs Git and that wheel.
      Also: run prepare-repo in a temporary tree (tracked but ignored files are committed, base is copied); run prepare-env with no wheels (does nothing) and with an empty wheels directory and a requirements file naming a package (fails); `sh -n` on build.
    acceptance:
      - tests/core/test_verify_seed_tools.py passes and makes no network call
      - "`sh -n tools/verify-seed/build` exits 0 (asserted by a test)"
  - id: p3-turn-safety
    title: Local model identity and human stops
    depends_on: [p1-verify-seed]
    complexity: M
    touches: [src/tld/workers/opencode_run.py, src/tld/workers/native.py, src/tld/workers/local.py, src/tld/implementation/controller.py, tests/core/test_opencode_run.py, tests/core/test_native_controller.py, tests/adapters/opencode/test_native_implement.py, tests/adapters/opencode/test_native_reliability.py]
    edit: [src/tld/workers/opencode_run.py, src/tld/workers/native.py, src/tld/workers/local.py, src/tld/implementation/controller.py, tests/core/test_opencode_run.py, tests/core/test_native_controller.py, tests/adapters/opencode/test_native_implement.py, tests/adapters/opencode/test_native_reliability.py]
    read: [tests/fixtures/opencode-native/session-export.json]
    verify:
      - run: .venv/bin/python -m pytest -q -k native
      - run: .venv/bin/python -m pytest -q -k opencode_run
    brief: |
      Read first: docs/architecture/opencode-native.md
      Implement section 3.3 and the function settled of section 3.5.
      1. opencode_run: add export, foreign_models, settled; confirm uses export.
      2. local.Job: add checks and fill it in Implementation._start.
      3. native._after: export after every turn with a session; set stop, and rejected_capability for a finished turn; record identity.
      4. controller: raise NeedsHuman(stop) in _accept_phase, _roles and _finalize; store stop in result_record.
      5. Tests: the foreign model is in one middle assistant message while info.model and the last message are local; cases phase turn, required role, final review (rejected_capability, no commit, no further turn) and timed-out turn (outcome kept, stop set). A failed export on a failed turn keeps today's outcome. The ledger records of a phase, a role and the final review hold `identity: verified`, a failed turn whose export fails holds `unverified`, a legacy ledger has no `identity` key. In test_native_reliability.py assert one turn.start for the phase, one ledger attempt, state blocked, no result ref.
    acceptance:
      - "Scenario `Foreign model` passes for a phase attempt, a role and the final review, joined in test_native_reliability.py"
  - id: p4-phase-brief
    title: Self-contained immutable phase brief
    depends_on: [p3-turn-safety]
    complexity: M
    touches: [src/tld/implementation/brief.py, src/tld/implementation/controller.py, adapters/opencode/assets/tld-implementer.agent.md, tests/core/test_brief.py, tests/adapters/opencode/test_native_implement.py, src/tld/workers/local.py]
    edit: [src/tld/implementation/brief.py, src/tld/implementation/controller.py, adapters/opencode/assets/tld-implementer.agent.md, tests/core/test_brief.py, tests/adapters/opencode/test_native_implement.py, src/tld/workers/local.py]
    read: [src/tld/plan/manifest.py]
    verify:
      - run: .venv/bin/python -m pytest -q -k brief
      - run: .venv/bin/python -m pytest -q -k native
    brief: |
      Read first: docs/guides/opencode-native-run.md
      Implement section 3.4 exactly (headings, fixed lines, error texts, size rule), native runs only.
      1. brief.build in the new module; section extraction by `### <n.m> ` headings, ending at the next `##` or `###` heading outside a code fence.
      2. controller: build in __init__, write and digest in initialize, read back in _phase_task, cut feedback to FEEDBACK_ALLOWANCE.
      3. Change the agent card sentence as section 3.4 says.
      4. Tests:
         - test_brief_whole_text: the exact expected text for a plan with two depends_on phases, profile and phase checks, a cross-cutting section, single, list and range references including 3.1 and 3.10, and a `### 3.5` line inside a code fence;
         - test_brief_builds_for_a_real_plan: every phase of a copy of docs/plans/150/plan.md written to a temporary directory builds and holds each named section;
         - size tests call the real Controller._prompt with quotes, newlines and non-ASCII text just under the limit plus maximal feedback; one byte over is refused with no ledger, no feature ref and no confirm gate;
         - retry and resume compare job.task's brief byte for byte with the first attempt; changed stored brief; unresolved section refused with no ledger; the brief holds no plan path; legacy task unchanged.
    acceptance:
      - "Scenarios `Stable brief` and `Unresolved or oversized brief` pass as tests"
      - a test asserts the native task holds no plan path
  - id: p6-supervision-wiring
    title: Live supervision, settlement, evidence and typed outcomes
    depends_on: [p3-turn-safety, p5-progress-core]
    complexity: M
    touches: [src/tld/workers/process.py, src/tld/workers/native.py, src/tld/workers/native_config.py, tests/core/test_native_supervision.py, tests/core/test_native_config.py, tests/core/test_process_stall.py, tests/core/test_native_controller.py, tests/adapters/opencode/test_native_reliability.py]
    edit: [src/tld/workers/process.py, src/tld/workers/native.py, src/tld/workers/native_config.py, tests/core/test_native_supervision.py, tests/core/test_native_config.py, tests/core/test_process_stall.py, tests/core/test_native_controller.py, tests/adapters/opencode/test_native_reliability.py]
    read: [src/tld/workers/progress.py, src/tld/workers/worktree.py, src/tld/workers/opencode_run.py]
    verify:
      - run: .venv/bin/python -m pytest -q -k native
      - run: .venv/bin/python -m pytest -q -k process_stall
    brief: |
      Read first: docs/architecture/opencode-native.md
      Implement sections 3.5 and 3.6 except the Monitor itself.
      1. process.run: the watch argument.
      2. native_config: the supervision key, the enforce rule, the journal event `supervision`, `unsettled` in POSSIBLY_ACTIVE.
      3. native.py: a Monitor for every implementation turn (record mode with no limits when the key is absent), digest over edit paths, typed outcomes, settlement polling with injectable clock and sleep, supervision.json.
      4. supervision.json holds identity. In test_native_controller.py the assertions that `evidence` does not exist become "no refs.txt and no worker-index.txt".
      5. test_native_supervision.py: nonproductive stopped; productive-slow not stopped (same limits, real edits); read loop; repeated failure across edits; record mode writes would_stop and completes; an unexpected exception from `watch` does not end the process and is recorded in supervision.json; settled on the third poll; never settled stops after 30 s of fake clock; export failure and no session id are unsettled; independent cancellation (both signal ready, A is cancelled while B is blocked, then B is released; B completes with its own commit, session and supervision.json); `unsettled` is in POSSIBLY_ACTIVE. The Monitor clock is injected through NativeController.
      6. A completed forbidden tool and a normal stop step printed in one write before exit 0 still gives capability_violation, no commit and stop set; repeat without a trailing newline, in record mode and with no supervision key. A fake that replaces an edit path with a symlink, completes a forbidden tool, restores the file and exits 0 gives capability_violation, no commit and stop set.
      7. test_native_reliability.py: a settled no_progress starts exactly one retry; capability_violation and unsettled start none; a resume after an unsettled turn stops at the recovery gate.
    acceptance:
      - "Scenarios `Nonproductive worker is stopped`, `Forbidden completed action`, `Session does not settle` and `Independent cancellation` pass as tests in tests/core/test_native_supervision.py"
      - "`enforce` without the matching probed_opencode_version is refused by a test"
  - id: p7-compaction-recovery
    title: One seeded retry after a compaction output-limit failure
    depends_on: [p4-phase-brief, p6-supervision-wiring]
    complexity: M
    touches: [src/tld/workers/opencode_run.py, src/tld/workers/native.py, src/tld/workers/local.py, src/tld/workers/worktree.py, src/tld/implementation/controller.py, tests/core/test_native_worktree.py, tests/adapters/opencode/test_native_implement.py, tests/adapters/opencode/test_native_reliability.py, tests/core/test_opencode_run.py]
    edit: [src/tld/workers/opencode_run.py, src/tld/workers/native.py, src/tld/workers/local.py, src/tld/workers/worktree.py, src/tld/implementation/controller.py, tests/core/test_native_worktree.py, tests/adapters/opencode/test_native_implement.py, tests/adapters/opencode/test_native_reliability.py, tests/core/test_opencode_run.py]
    read: [src/tld/implementation/brief.py, src/tld/workers/native_config.py]
    verify:
      - run: .venv/bin/python -m pytest -q -k native
      - run: .venv/bin/python -m pytest -q -k opencode_run
    brief: |
      Read first: docs/architecture/opencode-native.md
      Implement section 3.7.
      1. opencode_run.compaction_error; native._after types compaction_failed for a failed turn that holds it.
      2. Result.salvage and Job.seed (tuples of Change, default empty); Workspace.seed with no-follow writes.
      3. controller._try_phase: seed the one retry; record the flag on the attempt.
      4. test_compaction_recovery_end_to_end, a phase with two edit files: attempt 1 edits A, emits compaction.failed and exits 1; attempt 2 records A's content before doing anything and edits only B. Assert the recorded content is the salvaged one, the integrated commit holds A and B, the brief is byte-identical, two attempts are recorded, the first worktree is unchanged.
      5. Also: second failure ends with exactly two turn.start events; refused proposal and unsettled stop; a resumed attempt after a crash starts clean; moved base content and another compaction message are not seeded; Workspace.seed applies a deletion and refuses a symlinked parent; compaction_error unit tests.
    acceptance:
      - "Scenarios `Recovery succeeds` and `Recovery fails` pass as tests"
      - a test shows the first worktree still exists with its content
  - id: p8-report
    title: tld ops native-report
    depends_on: [p6-supervision-wiring]
    complexity: S
    touches: [src/tld/ops/native_report.py, src/tld/cli.py, tests/core/test_native_report.py, tests/adapters/opencode/test_native_report_run.py, docs/reference/cli.md]
    edit: [src/tld/ops/native_report.py, src/tld/cli.py, tests/core/test_native_report.py, tests/adapters/opencode/test_native_report_run.py, docs/reference/cli.md]
    read: [tests/adapters/opencode/test_native_reliability.py, src/tld/implementation/ledger.py, src/tld/workers/native_config.py]
    verify:
      - run: .venv/bin/python -m pytest -q -k native_report
    brief: |
      Read first: docs/guides/opencode-native-run.md
      Implement the command of section 3.8 and register ("ops", "native-report") in cli.py like its neighbours. Never write under --state. Add the command's row to docs/reference/cli.md (tests/core/test_cli_reference.py requires it). test_native_report_run.py runs the report on the state of a real fake-opencode run with one contained and one delivered attempt and checks the state is unchanged. Unit tests build ledger, journal and supervision.json files by hand, including a contained attempt followed by a delivered one and an integrated phase of a blocked run.
    acceptance:
      - "Scenario `Contained is not delivered` passes as a test"
      - limits are 1.5 times the maximum of delivered attempts rounded up, a larger contained attempt changes nothing, the warning shows at 4 samples and not at 5, the would-have-stopped count is exact
      - every outcome the controller can write maps to exactly one class
  - id: p9-retire
    title: Guide, architecture, spec archive and changelog
    depends_on: [p2-seed-tooling, p7-compaction-recovery, p8-report]
    complexity: S
    touches: [docs/guides/opencode-native-run.md, docs/architecture/opencode-native.md, docs/README.md, CHANGELOG.md, openspec/**]
    edit: [docs/guides/opencode-native-run.md, docs/architecture/opencode-native.md, docs/README.md, CHANGELOG.md]
    read: []
    verify:
      - run: .venv/bin/python cli/tld ops docs-index check
      - run: .venv/bin/python cli/tld ops spec validate
    brief: |
      Read first: docs/guides/opencode-native-run.md, docs/architecture/opencode-native.md
      1. Guide: the new configuration keys, building a seed and the `check` command of section 3.2, a section "Probe" with section 3.11, the report and D5 readiness of section 3.8, the checklist and controls of section 3.10.
      2. Architecture doc: the design of sections 3.2 to 3.7 of the plan as built.
      3. CHANGELOG.md [Unreleased]: one Added and one Changed entry.
      4. Update the docs/README.md row of the guide only if its description no longer covers it.
      5. Spec, in this order: (1) reconcile openspec/changes/native-worker-reliability/ with the deviations file; (2) `git diff --quiet $(git merge-base HEAD origin/main) origin/main -- openspec/specs` must exit 0, otherwise stop with status=blocked; (3) `tld ops spec archive --profile .tld/toolkit.yaml native-worker-reliability`; (4) `tld ops spec validate --profile .tld/toolkit.yaml` must exit 0; (5) `grep -rn "TBD" openspec/specs` prints nothing; (6) commit the moved change and specs.
    acceptance:
      - "`tld ops spec validate --profile .tld/toolkit.yaml` exits 0 and openspec/changes/native-worker-reliability does not exist"
      - "`tld ops docs-index check --profile .tld/toolkit.yaml` exits 0"
```
