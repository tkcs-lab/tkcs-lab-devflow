# Native OpenCode integration: decision and runtime

Decision for running OpenCode as a persistent server with controller-created linked worktrees, behind the one existing deterministic controller. Planning stays with Claude. Contracts, work packages and owner decisions are in [opencode-native-delivery.md](opencode-native-delivery.md).

Status: Implemented (#143; decision issue 131). The implemented and validated target is OpenCode 2.6.4. The 2.5.1 figures below are the R3 baseline the decision was written against and are kept as history; where the guides give a 2.6.4 behavior, the guides win.

Revision checked: main `17f1444` (the cited code is unchanged since `f79c5da`, where the plan was verified; main has since moved to `035339f`, a change to `tests/requirements.txt` only). Owner baseline means the private master memory v7.27, accepted by the owner on 19 December 2026, cited as `(R3 baseline)`; it is not published and raw evidence is never copied. Facts not verified here say `unverified`, `agent-reported` or name a probe (P1 to P7, checked just in time by the gates G1 to G4 of [delivery 5](opencode-native-delivery.md#5-ordered-work-packages)).

## 1. Decision summary

- D1: one controller and one ledger; a runtime seam (`SessionRuntime`, `Workspace`) separates provisioning and execution from scheduling, gates and publication ([section 5](#5-target-architecture-and-the-runtime-boundary)).
- D2: the native persistent server is driven by `opencode run --server` first (flags beyond the R3-proven ones unverified, [section 5](#5-target-architecture-and-the-runtime-boundary)); the HTTP API replaces the subprocess later, behind the same seam.
- D3: the controller creates linked worktrees and checks invariants around every turn ([section 6](#6-worktree-safety-model)).
- D4: correction by a resumed session when eligible, otherwise a fresh worktree and session ([section 7](#7-execution-correction-and-resume-semantics)).
- D5: review bound to the exact commit; each cloud call explicitly authorized by an authenticated, exact-gate human answer, no fallback ([section 8](#8-exact-revision-review-and-verification-binding)).
- D6: plan contract v2 and a second approval source for Claude plans; manifest schema, approval record and installed tld versions are separate ([delivery 1](opencode-native-delivery.md#1-plan-contract-and-approval-binding-r41)).
- D7: namespaced `tld-*` assets applied by `tld install opencode` with a manifest and a recovery journal ([delivery 2](opencode-native-delivery.md#2-installation-r42)).
- D8: controller events written to a local journal; the already deployed `tkcs_workflow.py` helper stays the only exporter ([delivery 3](opencode-native-delivery.md#3-telemetry-contract)).
- D9: Board per-item session link and best-effort status reporting, kept apart from authenticated gate authorization ([delivery 4](opencode-native-delivery.md#4-board-integration-r44)).
- D10: freeze now, retire after R4.5 acceptance: the 1.19.6 adapter, quick and OpenCode planning. Hardware, model and context choices are frozen as the owner set them.

## 2. Baseline and evidence

Both tables restate the R3 acceptance of the owner; nothing here was re-measured by this repository.

| Proven (R3 baseline) | Figure or fact |
|---|---|
| Runtime and gateway (R3 baseline) | OpenCode 2.5.1 persistent server (v2 configuration), Bifrost 2.9.1 gateway, local Qwen4 at 64K context, one inference slot, Lean Harness v1.1 |
| Driving mode (R3 baseline) | `opencode run --server URL --model ALIAS --format json --title T` from a worker directory; native worktrees; session resume with `-s`; two concurrent coding sessions |
| R3.2 timing (R3 baseline) | launch to last worker exit 49 min 42 s; worker durations 49 min 12 s and 19 min 58 s; session overlap 19 min 52 s |
| R3.2 verification (R3 baseline) | independent verification about 30 min 54 s; full suites about 16 min and 24.5 min |
| R3.2 review (R3 baseline) | both independent cloud reviews ACCEPT, about 23 s and 33 s, about 0.13 USD together, through an explicitly selected alias, no automatic fallback |
| R3.2 gateway (R3 baseline) | 185 gateway requests, of which 182 local; an extra orchestrator-like local session produced 67.6 percent of local completion tokens (role inferred, not confirmed) |
| Contrast with this repository | the shipped contract is OpenCode 1.19.6: exact pin (`adapters/opencode/install.py:21`, `adapters/opencode/install.py:101-111`), snapshot of Git HEAD (`adapters/opencode/install.py:144`), one-shot `--pure run` (`adapters/opencode/worker.py:74-75`), administrator sandbox runner and loopback relay (`docs/architecture/opencode.md:46`, `docs/architecture/opencode.md:203`); none of it is the 2.5.1 runtime R3 proved |

| Not proven or observed defect | Consequence for the design |
|---|---|
| Not proven (R3 baseline): simultaneous inference, any throughput speedup | no capacity or time claim; parallelism limit in [section 7](#7-execution-correction-and-resume-semantics) |
| Not proven (R3 baseline): a real review-driven correction | correction path designed but acceptance-tested only by simulation until R4.5 |
| Not proven (R3 baseline): a reviewed dirty tree equals the committed bytes | review input from the commit only ([section 8](#8-exact-revision-review-and-verification-binding)) |
| Defects (R3 baseline): CLI late or hung while the session had completed (F08); acceptance separate from process completion (F05); unexpected second session (F09); cost 0 in OpenCode against gateway cost (F10); read-only reviewer agent not a strict boundary (F11) | session check after every turn, `orphan_sessions`, cost taken from the gateway only, reviewer runs in an empty directory |
| Earlier evaluation (R3 baseline, agent-reported): project identity and canonical-root confusion between a clone and linked worktrees; a session at the wrong revision; shared stash namespace misuse | W1 to W3 ([section 6](#6-worktree-safety-model)); probe P2 |
| Eleven baseline test failures, owner-attributed to `python3` missing from a restricted PATH (agent-reported, cause unverified here) | not repeated as fact; handled in [delivery 2](opencode-native-delivery.md#2-installation-r42) |

## 3. Reuse, replacement and retirement matrix

| Component | Source | Disposition | Reason |
|---|---|---|---|
| `ready_wave`, ledger, `Implementation` | `src/tld/implementation/controller.py:43-56`, `src/tld/implementation/ledger.py:15`, `src/tld/implementation/controller.py:80` | Reuse | dependency order, overlap rules, human gate alone, private ledger with exclusive lock already do the scheduling |
| `Repository` scope and `checked_changes` | `src/tld/workers/repository.py:48`, `src/tld/workers/repository.py:194` | Reuse | text only, 512 KiB, secret scan, no mode change; proposal built by the controller |
| `publication.py` | `src/tld/implementation/publication.py:87` | Reuse | resumable push, PR, review request, CI bound to the exact head |
| `finish.py` | `src/tld/implementation/finish.py:118` | Reuse | retirement, structural checks, strict JSON review verdict |
| `git.py` | `src/tld/implementation/git.py:14-17`, `src/tld/implementation/git.py:62-69` | Reuse | compare-and-swap ref advance and the integrate conflict check |
| `Verification`, `RoleGate`, role dispatch | `src/tld/workers/local.py:89`, `src/tld/workers/local.py:98`, `src/tld/implementation/controller.py:272` | Reuse | records already carry the commit |
| `quick_git.py` and `implement.GitHub` | `adapters/opencode/quick_git.py:28`, `adapters/opencode/implement.py:31` | Reuse | runtime-independent Git and GitHub transport |
| manifest, scope and phase validators | `src/tld/plan/manifest.py:56`, `src/tld/plan/scope.py:49`, `src/tld/plan/phases.py:226` | Reuse | extended additively by D6 |
| approval seal and `authenticated` | `src/tld/plan/local.py:215-235` | Reuse | HMAC seal, 24 hours, bound content |
| `Controller` in `workers/local.py` | `src/tld/workers/local.py:148` | Adapt | split provisioning and execution behind the seam of D1 |
| `Lifecycle` | `src/tld/workers/local.py:72-75` | Adapt | add session id and attempt |
| `process.py` supervisor | `src/tld/workers/process.py:15-21`, `src/tld/workers/process.py:26`, `src/tld/workers/process.py:66` | Adapt | longer deadlines, stall timeout |
| `load_approved` | `adapters/opencode/plan.py:122` | Adapt | second approval source (D6) |
| status-record `session` links | `src/tld/board/record.py:35` | Adapt | per-item session link (D9) |
| `OpenCode.prepare` and `OpenCode.report` | `adapters/opencode/worker.py:74-75`, `adapters/opencode/worker.py:78-114`, `adapters/opencode/worker.py:117-168` | Replace | v1 event grammar, one-shot, session ids discarded; replaced by the native driver (branch creation by `open_phase` moves to the controller) |
| snapshot `materialize` plus sandbox runner (native mode) | `src/tld/workers/repository.py:144` | Replace | by a controller-created linked worktree; legacy mode keeps it |
| Board refusal | `adapters/opencode/implement.py:117`, `adapters/opencode/worker.py:155-156`, `adapters/opencode/quick.py:473`, `adapters/opencode/plan.py:410` | Replace | best-effort reporting |
| `quick*.py`, `quick_plugin.mjs` | `adapters/opencode/quick.py:1`, `adapters/opencode/quick_bridge.py:1`, `adapters/opencode/quick_plugin.mjs:1` | Freeze | no new work; retire after R4.5 acceptance |
| `PlanningRuntime.propose` | `adapters/opencode/plan.py:151` | Freeze | planning stays with Claude |
| 1.19.6 contract | `adapters/opencode/install.py:21`, `adapters/opencode/permissions.json:1` | Freeze | retire after R4.5 acceptance |
| Exceptions to the freeze | `adapters/opencode/plan.py:122`, `adapters/opencode/quick.py:473`, `adapters/opencode/plan.py:410` | Adapt | edited only for D6 and D9 |
| `gateway.py`, exact-version pin | `adapters/opencode/gateway.py:19`, `adapters/opencode/install.py:101-111` | Retire | with the legacy adapter: the native server's provider configuration and the per-level alias replace the relay; the gateway virtual key replaces single-model enforcement |
| everything under `adapters/claude/`, `src/tld/plan/phases.py`, Claude remote-session route | `adapters/claude/mcp.json:1`, `src/tld/plan/phases.py:226` | Unchanged | the Claude route runs remote sessions with their own checkouts and imports nothing from the controller |

## 4. Alternatives considered

| Id | Alternative | Verdict |
|---|---|---|
| A | keep snapshot and sandbox, only bump the pin | Rejected: the sandbox runner is an administrator artifact absent from the accepted environment; the v1 plugin and event grammar do not exist in 2.5.1 (`adapters/opencode/worker.py:78-114`); R3 proved the persistent server works (R3 baseline) |
| B | native persistent sessions plus controller-created linked worktrees behind the existing controller | CHOSEN |
| C | HTTP API or SDK driver now | Rejected for now: experimental, 2.5.1 paths unverified (probe P5); kept as the later implementation of the same seam. Sources in [delivery 8](opencode-native-delivery.md#8-sources-and-provenance) |
| D | keep `tkcs-orchestrate` as the permanent controller | Rejected: a second scheduler with no ledger and no scope or revision gates; it stays a bootstrap skill until R4.5 |
| E | per-worker independent clones | Rejected as default: isolates refs but breaks cheap linking and was the setting of the observed project-identity confusion; allowed as the fallback if probe P2 fails |

## 5. Target architecture and the runtime boundary

| Layer | Role | Status |
|---|---|---|
| Claude plan | manifest and prose, written by `/tld:make-plan` | unchanged |
| Approval | sealed record bound to plan, base and profile (`src/tld/plan/local.py:215-235`); an integrity check, not an authority boundary (W8) | adapted (D6) |
| Controller core | scheduler, ledger, gates, publication (`src/tld/implementation/controller.py:80`) | reused |
| Runtime seam | `SessionRuntime` and `Workspace` protocols | new, proposed |
| Native OpenCode driver | supervised `opencode run --server`, later HTTP | new, proposed |
| Bifrost | gateway, per-level alias, virtual key (R3 baseline) | owner infrastructure, unchanged |
| Board | best-effort status, per-item session link | adapted (D9) |
| Telemetry | `telemetry.jsonl` journal beside the ledger; the deployed helper is the only exporter | new journal, proposed |

```mermaid
flowchart LR
  plan["Claude plan"] --> approval["Approval seal"]
  approval --> core
  subgraph core["Controller core"]
    sched["Scheduler"] --- ledger["Ledger"]
    ledger --- gates["Gates"]
    gates --- pub["Publication"]
  end
  core --> seam["Runtime seam"]
  seam --> driver["Native driver"]
  driver --> server["OpenCode server"]
  server --> gw["Gateway"]
  core --> board["Board"]
  core --> tel["telemetry.jsonl"]
```

- `SessionRuntime` protocol in core (new module `src/tld/workers/session.py`, proposed): `open(job, workspace) -> SessionHandle` returns the OpenCode session id; `turn(handle, prompt, deadline, cancel) -> TurnResult(events, final_text, state)` serves the first turn and corrections alike; `cancel(handle)`; `close(handle)`.
- `Workspace` protocol: `provision(base_sha, name) -> path`, `invariants(path) -> Digest`, `release(path)`.
- The legacy snapshot path implements the old `Runtime` (`src/tld/workers/local.py:62-70`) unchanged. The native path implements `SessionRuntime` plus a worktree `Workspace`. `Controller._execute` (`src/tld/workers/local.py:245`) chooses by the explicit flag `--runtime native`; the default stays legacy. There is no second scheduler, ledger or publication path.
- Native driver (D2): the first implementation runs `opencode run --server URL --model ALIAS --format json --title T [-s SESSION]` as a supervised subprocess whose working directory is the worktree. R3 proved on 2.5.1 only `run --server URL --model ALIAS --format json --title T` from a worker directory, native worktrees and `-s` resume (R3 baseline). The `--dir` flag (used by the 1.19.6 adapter, `adapters/opencode/worker.py:74-75`) is unverified on 2.5.1 and is not relied on (probe P2). The session id is read from the first JSON event, never from the title.
- After every turn the driver checks the session with `opencode session export ID --server URL` (the command comes from the R3 baseline; unverified on 2.5.1, probe P4). Process exit status alone is never acceptance (R3 baseline F05, F08). An unexpected second session (F09) is recorded as `orphan_sessions` in the ledger and reported.
- Server URL and model alias come from the operator's configuration outside the checkout. The HTTP API (`interrupt`, `wait`, events) replaces the subprocess only after probe P5 passes (and P4 for abort behaviour), behind the same protocol.
- Limits for native turns: attempt deadline 3600 s, stall limit 1800 s without a JSON event (one long generation lasted about 21 min in R3 history), kill by process group, reusing `src/tld/workers/process.py:26-66`.

**Built (#143).** R4.3a is built as the modules `native_config.py` (configuration and journal), `worktree.py` (linked worktrees, shared-state comparison, proposal), `opencode_run.py` (command line, events, session check), `native.py` (`NativeController`, a subclass of `Controller`) and `native_preflight.py` under `src/tld/workers/`, with `Implementation.execute(resume=...)`, `implement.py --runtime native` and the `tld-implementer` asset; the operator guide is [opencode-native-run.md](../guides/opencode-native-run.md). Departures from the text above, recorded in `docs/plans/143/deviations.md`:

- The `SessionRuntime` switch is the subclass `NativeController`, and the journal is `native-journal.jsonl`, not `telemetry.jsonl`.
- `--dir` does not exist on OpenCode 2.6.4, so the process working directory is the worktree (`dir_flag` stays false).
- The real session title is `tld-<run>-<task>-<seq>` while the ledger title is `tld-<approval id>-<label>`; orphans are found by the prefix `tld-<run_id>-<label>`.
- Native verification limits only seconds and log bytes, so a `setsid` descendant can outlive a timeout (an accepted risk).
- A resume records its deviation entry with the tag `retry` (text `Resume: ...`), and journal resume events list the inventory one line per worktree.
- The permission probe P6 moved to pack B after the implementer release, and `git worktree list` is not an invariant.

Review binding, correction rounds, concurrency acceptance, cloud review and telemetry export are R4.3b (issue 144).

## 6. Worktree safety model

- W1: the controller, not the model, runs `git worktree add --detach <worktree root>/<run>/<label> <base sha>` from the trusted checkout. The worktree root lies outside the canonical checkout. Every worktree is recorded in the ledger (`worktrees[]`: path, base, attempt). The controller never removes, prunes, resets, cleans or stashes anything; the owner removes a finished worktree by hand (see the [run guide](../guides/opencode-native-run.md#evidence)). The reason: the owner's checkout held dirty worktrees of unknown provenance (R3 baseline, agent-reported).
- W2: preflight on the canonical checkout: clean, expected branch, `HEAD` equals the approval's base after fetch. A mismatch blocks (an earlier session started at the wrong revision).
- W3: the session directory equals the worktree. The driver starts the process with the worktree as its working directory; whether 2.5.1 records that directory for the session, and whether `--dir` is accepted, is unverified (probe P2). Until P2 passes, the first line of every worker brief is `git rev-parse HEAD` with a stop on mismatch, and the controller compares the worktree `HEAD` after the turn.
- W4: invariants digest before and after each turn: `git for-each-ref` of the shared repository, `git worktree list`, repository and worktree config files, the content digest of the hooks (each hook hashed in bounded reads, a symlink recorded with its target and never followed; a detective consistency check, not isolation). Any change except the worktree's own files rejects the attempt (`rejection: invariants`) and preserves the worktree.
- W5: Git-backed proposal extraction by the controller only, never by a model or from the model's own diff. Inputs: the recorded base commit and the worktree, read with the isolated Git environment of `src/tld/workers/repository.py:63-72`, hooks disabled and the worktree index ignored (a worker's `git add` changes nothing). The controller enumerates tracked changes against the base (`git diff --raw -z --no-renames BASE`), untracked files and ignored files (`git status --porcelain=v2 --ignored -z`), then reads each listed path with `lstat`, no symlink followed.
  - Accepted into the proposal: a regular text file that is listed in the phase's literal edit scope, is not ignored, keeps its mode, and passes the size, secret and path rules of `checked_changes` (`src/tld/workers/repository.py:194`). `Repository.stage` (`src/tld/workers/repository.py:121`) builds the proposal commit from those bytes with a temporary index.
  - Rejected (`rejection: scope`): a tracked change outside the edit scope, a mode change, a symlink, submodule or special file, a binary or oversized file, a secret hit, an ignored file named in the edit scope, a moved `HEAD` (the worker committed or switched branch).
  - Unexpected and generated files (untracked or ignored outside the scope: caches, build output, virtual environments): never proposed, never deleted by the controller, listed by path and size in `attempt.unexpected[]` with a count in the report. More than 100 such entries or any inside `.git` rejects the attempt (`rejection: invariants`).
  - Preservation: a rejected, failed, interrupted or abandoned worktree is kept unmodified, with the digest of its raw diff, until the owner discards it; it is the evidence of the attempt. An accepted worktree is released only after the integration commit is recorded. `read_snapshot` (`src/tld/workers/repository.py:154`) is not used on a worktree: it rejects `.git` by design, which is why the Git enumeration replaces it for the native path.
- W6: workers never commit, push, switch branch, stash or edit Git configuration. Native permission rules deny those shell patterns; the detective control W4 backs it.
- W7: stale worktree: when `ledger.head` moved since the attempt base, the existing `git.integrate` conflict check (`src/tld/implementation/git.py:62-69`) decides. A conflict or an invariant failure starts a fresh worktree and session from the latest head (the existing second attempt, `ATTEMPTS = 2` at `src/tld/implementation/controller.py:18`).
- W8: threat model. The controller and the worker run as one operating-system user in the accepted container. Directory mode 0700 (`src/tld/implementation/ledger.py:23`) does not isolate them: any process of that user, including a model-driven shell, can read or rewrite the ledger, the telemetry journal and the approval key, and can alter Git state and configuration. Controller checks (W4, W5, re-verification) are therefore detective and catch model mistakes and accidents; they are not an authority boundary against a worker that acts deliberately. The native `external_directory` permission (a rejected external-directory request was observed in R3.2, R3 baseline) lowers the chance of accidents; it is a policy of the same runtime, not a boundary.
- The actual external authority boundary is outside that user: the GitHub rulesets (pull request with one approval, required checks, no force push, `SECURITY.md:9`), the owner's authenticated approval of the pull request and merge, and any credential the worker environment does not hold (the push token and the cloud-review alias are given to the controller step only, never exported to the session environment; with one user this limits exposure but does not prevent a deliberate read). Everything the sealed approval, the ledger or the `human[]` entries record is integrity evidence for the owner, not an authorization a hostile worker could not forge.

| Aspect | Legacy sandbox | Native worktree |
|---|---|---|
| Isolation unit | OS runner on a disposable copy | permission policy on a linked worktree |
| Who creates the commit | controller from checked bytes | controller from checked bytes, same |
| Ref safety | refs unreachable | shared object store, detective invariants W4 |
| State tamper resistance | separate runner | same user: no isolation, detective checks only; authority rests on GitHub and the owner |
| Network | offline verify copies | verification commands run by the controller in a scratch copy of the proposal commit, offline when the platform allows, otherwise documented |
| Cost | one fresh copy per job | one worktree per attempt, cheap |

A worktree is not an operating-system security boundary, and neither is mode 0700. Accepting that residual risk for the owner's private-project use is recommended, pending owner decision O1 ([delivery 7](opencode-native-delivery.md#7-unresolved-owner-decisions)); the isolating alternative is a controller under a separate user or host (O7).

## 7. Execution, correction and resume semantics

- Attempt states: `prepared`, `running`, `proposed`, `checked`, then `accepted` or `rejected`; a rejection may lead to `correcting`. Today an attempt is `running` then `integrated` (`src/tld/implementation/controller.py:201`, `src/tld/implementation/controller.py:333`).
- Counters are separate. An attempt is one worktree plus one session (`attempt.number`, total `attempts_total`). A correction round is a returned finding set (`correction_rounds`). Correction is a new attempt record `{kind: correction, mode: resumed|fresh, parent_attempt, round}` and counts in both. The existing `ATTEMPTS = 2` (`src/tld/implementation/controller.py:18`) bounds execution attempts only.
- Resume eligibility predicate R holds only when all hold: a session id is recorded; `session export` succeeds on the server (unverified on 2.5.1, probe P4); the worktree exists; its `HEAD` equals the attempt base; invariants W4 hold; correction rounds used are fewer than 2; every finding path lies inside the phase's authorized edit scope.
- R true: send the correction brief with `-s`. R false: a fresh worktree from the latest head and a new session; the brief carries the findings and the digest of the rejected diff, not a transcript. Both paths end in the same checks.

| Event | Handling | Counts as |
|---|---|---|
| Interruption (controller or server stops) | Built (#143): `implement.py --runtime native --resume` (see [Resuming](../guides/opencode-native-run.md#resuming) in the run guide) re-verifies approval, binding and that `refs/heads/<feature>` equals `ledger.head`, marks attempts left `running` as `abandoned`, records their sessions under `orphan_sessions`, preserves their worktrees, starts a fresh attempt from the head; never reuses an abandoned worktree | attempt in `attempts_total`, no correction round |
| Execution failure, timeout, cancel | one retry from the latest head, as today | execution attempt, within `ATTEMPTS` |
| Verification failure of the proposal | `rejected`; correction by R-true resume or fresh attempt with the failing evidence | correction round |
| Review finding (phase roles, final review) | same correction path; final-review repair rounds rise from one (`src/tld/implementation/controller.py:427-429`) to two, recommended, pending O4, each re-running gates and the final review for the new head | correction round, or repair round |
| Integration conflict (`git.integrate`, `src/tld/implementation/git.py:62-69`) or invariant failure | fresh worktree and session from the latest head; no findings sent | execution attempt, no correction round |

- Limits (proposed, pending O11): at most 2 correction rounds and at most 4 attempts in total per phase; exceeding either raises `HumanRequired` (`src/tld/implementation/controller.py:21`). Preserved worktrees stay until the owner discards them.
- Parallelism: `min(operator limit, manifest.max_parallel, 2)` (the cap today is `src/tld/implementation/controller.py:186`). Capacity is not tied to inference: one inference slot, sessions may queue at the gateway, and no simultaneous-inference or speedup claim is made (Not proven, R3 baseline).

## 8. Exact-revision review and verification binding

- Every verification record already carries `commit` (`src/tld/workers/local.py:89`); add `tree` (the tree SHA) and `attempt`.
- Review record `{commit, base, input_sha256, reviewer_alias, session_id, verdict, findings_sha256, authorized_by}`, stored in `ledger.final[]` (`src/tld/implementation/controller.py:391`).
- The review input is generated from the committed SHA only: `git diff base..commit`, the changed-file blobs from that commit and the evidence list, never a working tree. Its SHA-256 is recorded; this closes the R3 gap that a reviewed dirty tree was not proven equal to the commit (R3 baseline).
- The cloud reviewer runs from an empty scratch working directory (not `--dir`, unverified, probe P2) and receives the input as the prompt. The verdict is the strict JSON of `finish.review_findings` (`src/tld/implementation/finish.py:118`).
- A cloud call needs a `human[]` gate `cloud-review` (`src/tld/implementation/controller.py:167-173`) with evidence `{commit, input_sha256, alias, bytes}`. The answer must be authenticated and bound to exactly that gate ([delivery 4](opencode-native-delivery.md#4-board-integration-r44)); a status write never satisfies it. There is no automatic fallback: a missing alias or a failed call blocks and never substitutes a local model. The authorization covers one commit; any head change voids the verdict and requires a new review.
- The publication gate requires `review.commit == ledger.head` (`src/tld/implementation/publication.py:87`). Roles at `implement_phase` stay bound to the proposal commit through `RoleGate.commit` (`src/tld/workers/local.py:98`).

## 9. Compatibility and rollback

- All changes are additive: `--runtime native` is opt-in; the 1.19.6 path and its tests (`tests/adapters/opencode/test_worker.py:1`) stay green until R4.5 is accepted and the owner retires them.
- New manifest keys are optional, approval records of version 1 stay valid, the Board field is optional, and each work package ships alone ([delivery 5](opencode-native-delivery.md#5-ordered-work-packages)).
- Rollback of any package: do not pass `--runtime native`; rolling back the installed assets means applying the previous tld release with `tld install opencode apply --allow-downgrade`, or `remove` for the first release ([installation](opencode-native-delivery.md#2-installation-r42)).

## 10. Reliability and supervision as built (plan 150)

Added on the one controller, journal and ledger; no second orchestrator, service or database. The operator view is the [run guide](../guides/opencode-native-run.md); the plan is `docs/plans/150/plan.md` and where the code differs from it is `docs/plans/150/deviations.md`. All of it is native only: the Claude route and the legacy sandbox route do not change, and without the new configuration keys a run verifies and supervises as before, except for model identity, settlement, the phase brief, the baseline run of the phase verify commands, the supervision records, the capability stop and the administrator-provisioned runner, which apply to every native run.

### 10.1 Verification environment

`src/tld/workers/verify_seed.py` holds `digest(path)` (SHA-256 over sorted `<relpath>\0<755|644>\0<sha256>` lines of every regular file; a link or special file raises `Blocked`), `copy(source, target, expected)` (copy, then compare; a mismatch raises `NeedsHuman`) and the command line `digest <dir>` and `check --native-config --project --commit`. `Controller.verify_commands` calls `_check(tree, home, argv, run)`. `NativeController._offline` never runs a command itself: it hands it to the administrator-provisioned runner (`runner` in the native configuration, required; `native_config.checked_runner` refuses a missing or unusable one before the approval is read and in the controller constructor) as `runner worker-verify <tree> <home> - - -- <argv>`, the contract of the legacy route, with an environment built from nothing that keeps Git (and, with a seed, pip) off the network plus `TLD_WORKER_LIMITS`. With a seed configured, `_check` copies the seed to `home/seed` and has the runner run `bin/prepare-repo` then `bin/prepare-env` in the tree, each as its own invocation, before the command. The baseline run and `verify_seed check` use the same path. Isolation is the runner's: tld checks that it exists, not what it confines, so its acceptance is a deployment blocker. All three get `TLD_VERIFY_SEED`, `TLD_CACHE_DIR`, `PIP_NO_INDEX`, `PIP_FIND_LINKS` and `GIT_ALLOW_PROTOCOL`; `check_inputs` runs after preparation, so a script that edits a tracked file fails the check. Nothing is sourced and nothing is shared between commands. Every `worker-verify` call of both routes is converted at one point, `local.runner_result`: runner status 197, a runner that cannot be executed or is ended by a signal, and a call that reaches its time limit raise `InfrastructureStop(NeedsHuman)` with the cause `runner` or `timeout`; 126, 127, the output limit and every other exit stay results of the command. A time limit is never judged as the command's: tld's limit fires before the runner's and the output is untrusted, so nothing reliable tells a slow host from a slow command. `scratch_directory` keeps a failing cleanup from hiding the stop. `NeedsHuman(Blocked)` is new in `repository.py`; `HumanRequired` subclasses it and `_try_phase` never retries it. `Result.stop` carries its text, `NativeController._execute` catches it before its general handler, and `_accept_phase` raises `NeedsHuman(stop)`, or `InfrastructureStop` when the attempt carries `infrastructure`.

An implementation worktree is prepared after `provision`: the controller verifies and copies the seed to a temporary directory (the runner's home) and has the runner run `bin/prepare-env` with the worktree as its project. `.venv` (wheels in `.venv/seed/wheels`, `pip.conf` with `no-index` and `find-links`) is the only product, so the trusted install command then needs no variable and the server needs no access to controller state. `prepare-repo` never runs there. Rejected: a profile key for preparation (the script would come from a tree a worker can edit), a prebuilt shared `.venv` (contamination) and rewriting the trusted commands (weakens the gate). The scripts and the network-using `build` are in `tools/verify-seed/`. `build --hashes <manifest>` takes an operator-supplied hash manifest and downloads in pip's hash-checking mode (pip and setuptools included), refuses a wheel outside the manifest and requirements that do not resolve from it, and writes `PROVENANCE`; without it the build says that the digest proves integrity only. No lockfile is committed; the npm cache and the organization base are not hash-checked.

### 10.2 Identity and the phase brief

`opencode_run.export` serves `confirm` and the identity check; after every turn with a session id `NativeController` exports and `foreign_models` lists every assistant model outside `local_models` (a completed compaction message that names a model included; a message without a proper model is `unknown`). An export is this turn's only when `info.id` is the session and `info.location.directory` is the turn's directory. The clients (`opencode run`, `session export`) get `opencode_run.client_environment`: the allowlist plus `OPENCODE_PASSWORD`, which the dedicated server requires; nothing else the controller starts gets it. The controller and the server run in separate containers that share only the workspace and the network namespace, so a role or review turn works in `<worktree_root>/.snapshots/<random>/project` (the committed files of the revision, nothing else), written by descriptor without following links, compared by content, inode and change time after the turn (a change fails it; detection, not isolation) and removed. Role and review exports get the same capability check as implementation exports. A foreign model sets `stop`, a finished turn also gets `rejected_capability`, and the result records identity `verified` or `unverified`. The controller raises `NeedsHuman(stop)` for a phase, a role and the final review.

`src/tld/implementation/brief.py` is pure: `build` returns the brief of a phase (headings and refusals as in the guide). `initialize` stores `<ledger dir>/briefs/<phase>.md` with its SHA-256; `_phase_task` reads it back, checks the digest and embeds it. `encode_prompt(base, task, paths)` in `local.py` serves `_prompt` and the size check: the encoded prompt with empty feedback, plus 200 bytes and `FEEDBACK_ALLOWANCE` (6000), must fit `MAX_PROMPT_BYTES`; retry feedback is cut to fit (check output, then role messages, then the end of the failure).

### 10.3 Supervision, enforce mode and budgets

`src/tld/workers/progress.py` is pure: `Monitor(limits, cwd, edit_paths, read_paths, checks, baseline, digest, clock, used)` with `feed(chunk)` and `report()`. It buffers partial lines and ignores what it cannot parse for every progress and budget rule; the capability check runs for each event before `digest()` and fails closed: an allowlist of the implementer's tools (`ALLOWED_TOOLS`), a completed tool without a name, and an unparsable event that shows a completed tool outside the allowlist or none it can name. `export_violation` applies the same to the export, and an export it cannot check is itself a violation. The check is detective only. A failing `digest()` is counted and never skips a rule. `process.run` gains `watch`, called with every stdout chunk (the last before the pipes close included) and with `b""` when idle; a non-empty return ends the process. The measures, rules and checkpoints are as in the guide; the write tools are `edit`, `write`, `patch`, `apply_patch` and `multiedit` (names folded to lower case), and a write without a path is an unchecked write.

Mode `record` (default) records `would_stop` and the rule and stops only for `capability_violation`; mode `enforce` also stops for `no_progress` and `limit_exceeded`. `enforce` needs `probed_opencode_version` equal to `opencode_version`. `Implementation` fills `Job.checks` and `Job.baseline` (one run of the phase `verify` commands on the base per phase, before the first attempt) and `Job.used`.

**Budget accounting.** A phase budget is cumulative over every implementation attempt of the phase in one ledger. The snapshot `<state>/supervision/<label>.json` is written at turn start, every 30 seconds and at turn end, atomically and without following a link. It holds `usage` (this phase so far), `used` (the sum of earlier attempts, passed in by `_start`) and `own` (`usage` minus `used`: this turn alone). The report reads `own`. In `enforce` mode with a phase budget a phase with nothing left raises `NeedsHuman`, a started turn with no snapshot raises it too, and the turn deadline is the smaller of `deadline_seconds` and the time left. The preflight adds the `supervision` object to the `native` facts, so a resume with other limits is refused. Requests come from `step_finish`, so compaction and title requests are missed; compactions are the `compaction` messages of this turn's export, counted at turn end, else `unknown`; stream compaction errors are kept apart (`compaction_errors`). A checkpoint is announced the moment it first fires (`Monitor` `notify`): the controller writes the `supervision` journal event at once and queues one counts-only line for a writer thread (never under the controller lock or in the supervision callback, so a blocked stderr cannot hold up a turn, a cancel or shutdown); turn end journals only those not yet announced. Checkpoints never stop a turn.

### 10.4 Settlement

`opencode_run.terminal(data, session, cwd)` is the one terminal evidence: this turn's export whose last message is `idle` with an `outcome` in `TERMINAL_OUTCOMES` (`succeeded`, `interrupted`, `failed`, the values the 2.6.4 probe captured) and `info.time.idle >= info.time.busy`. `settled` is that evidence; `succeeded` and `confirm` (a proposal or a report) also need the outcome `succeeded` in the last message and in `info.outcome`; the captured exports pass in the tests. Every started implementation turn that did not end `completed` is polled every 2 seconds for up to 30 (injected clock; after a cancel it takes one export sample and the wait ends) before any retry or salvage. `Result.settled` is false and `stop` set otherwise: no retry, no salvage. A turn with no session id is unsettled. Outcomes already in `POSSIBLY_ACTIVE` keep their name; `no_progress`, `limit_exceeded`, `capability_violation` and `compaction_failed` become `unsettled` with the cause kept in the snapshot, and `unsettled` joins `POSSIBLY_ACTIVE`. `capability_violation` always stops. A finished session does not prove that a process a tool started has ended.

### 10.5 Compaction recovery and salvage

`compaction_error(stdout)` returns the message of the first `compaction.failed` error event; a failed turn with it is `compaction_failed`. When it settled and the message contains `output token limit`, the changes go through the same checks as a completed turn (`_proposal` with shared Git state, refs and `Workspace.proposal`, then `git.validate`), and also refuse a changed shared ref and an unverified identity; evidence goes under `<state>/salvage/<label>/`. `Result.salvage` carries the checked changes, `_try_phase` passes them as `Job.seed` to the one automatic retry, and `Workspace.seed` writes them uncommitted into a new worktree (edit paths only, no links, nothing whose base content changed). The first worktree is kept; the seeded attempt counts in the budgets, is never salvaged again and ends the phase's automatic attempts. Rejected: `-s` resume (compacts the same history again), the same worktree (a possible second writer), forking OpenCode.

### 10.6 Report and evaluation mode

`src/tld/ops/native_report.py` reads the ledger and the snapshots of `--state` (not the journal) and writes nothing. A snapshot counts only when its version, run id, label (and the attempt's session when recorded) and stage `end` match; otherwise the attempt's usage is unknown and proposes nothing. An attempt that an infrastructure stop ended carries `infrastructure` (the cause) and is the class `infrastructure`; a completed turn that was never judged (a parallel phase stopped the run) is `interrupted`, so neither counts as failed. `Implementation` takes `phase_eval`: the run needs the native runtime, a plan-file approval and a one-phase manifest with no `depends_on`; `_conclude` then runs only the `dod` commands on the head, the run ends `phase_verified`, and `EVAL_ATTEMPTS` (2) and `EVAL_RESUMES` (1) bound it. The ledger records `phase_eval`; a resume with another flag, `--resume-publication` and `--resume-ci` are refused, and `main` prints that the evaluation ended without suggesting publication.

### 10.7 Known limits

Worker tools run with the OpenCode server's environment, so tld claims no server-side isolation and confidentiality, network blocking, gateway credentials and protection of evidence are infrastructure controls. Requests are undercounted; a killed step reports no tokens; a read cannot be shortened. Events still in the pipe after a rule stop are not read (the export is still checked); a crashed open turn can be charged from a snapshot up to 30 seconds old; whether OpenCode records an invalid tool call as a completed `invalid` tool is an open probe item (tld treats it as a violation); the runner's isolation cannot be checked by tld; the controller's Git commands read the shared repository configuration, whose change is only detected after a turn; the seeding of a salvage can be raced by a same-user link swap of a parent directory; `publish()` relies on the caller's guard and the state name for a phase evaluation. The deviation records name the rest.
