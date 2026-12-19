# Native OpenCode integration: decision and runtime

Decision for running OpenCode 2.5.1 as a persistent server with controller-created linked worktrees, behind the one existing deterministic controller. Planning stays with Claude. Contracts, work packages and owner decisions are in [opencode-native-delivery.md](opencode-native-delivery.md).

Status: Proposed, pending owner approval (issue 131).

Revision checked: main `17f1444` (the cited code is unchanged since `f79c5da`, where the plan was verified; main has since moved to `035339f`, a change to `tests/requirements.txt` only). Owner baseline means the private master memory v7.27, accepted by the owner on 19 December 2026, cited as `(R3 baseline)`; it is not published and raw evidence is never copied. Facts not verified here say `unverified`, `agent-reported` or name a probe (P1 to P7, [probe pack](opencode-native-delivery.md#5-ordered-work-packages)).

## 1. Decision summary

- D1: one controller and one ledger; a runtime seam (`SessionRuntime`, `Workspace`) separates provisioning and execution from scheduling, gates and publication ([section 5](#5-target-architecture-and-the-runtime-boundary)).
- D2: the native persistent server is driven by `opencode run --server` first; the HTTP API replaces the subprocess later, behind the same seam.
- D3: the controller creates linked worktrees and checks invariants around every turn ([section 6](#6-worktree-safety-model)).
- D4: correction by a resumed session when eligible, otherwise a fresh worktree and session ([section 7](#7-execution-correction-and-resume-semantics)).
- D5: review bound to the exact commit; each cloud call explicitly authorized, no fallback ([section 8](#8-exact-revision-review-and-verification-binding)).
- D6: plan contract version 2 and a second approval source for Claude plans ([delivery 1](opencode-native-delivery.md#1-plan-contract-and-approval-binding-r41)).
- D7: namespaced `tld-*` assets in a two-phase install ([delivery 2](opencode-native-delivery.md#2-installation-r42)).
- D8: telemetry events emitted by the controller, local file first, exporter optional ([delivery 3](opencode-native-delivery.md#3-telemetry-contract)).
- D9: Board per-item session link and best-effort reporting instead of refusal ([delivery 4](opencode-native-delivery.md#4-board-integration-r44)).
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
| Approval | sealed record bound to plan, base and profile (`src/tld/plan/local.py:215-235`) | adapted (D6) |
| Controller core | scheduler, ledger, gates, publication (`src/tld/implementation/controller.py:80`) | reused |
| Runtime seam | `SessionRuntime` and `Workspace` protocols | new, proposed |
| Native OpenCode driver | supervised `opencode run --server`, later HTTP | new, proposed |
| Bifrost | gateway, per-level alias, virtual key (R3 baseline) | owner infrastructure, unchanged |
| Board | best-effort status, per-item session link | adapted (D9) |
| Telemetry | `telemetry.jsonl` beside the ledger, optional export | new, proposed |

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
- Native driver (D2): the first implementation drives `opencode run --server URL --model ALIAS --format json --title T --dir WORKTREE [-s SESSION]` as a supervised subprocess (proven in R3 on 2.5.1, R3 baseline). The session id is read from the first JSON event, never from the title.
- After every turn the driver checks the session with `opencode session export ID --server URL` (the command comes from the R3 baseline; unverified on 2.5.1, probe P4). Process exit status alone is never acceptance (R3 baseline F05, F08). An unexpected second session (F09) is recorded as `orphan_sessions` in the ledger and reported.
- Server URL and model alias come from the operator's configuration outside the checkout. The HTTP API (`interrupt`, `wait`, events) replaces the subprocess only after probes P4 and P5 pass, behind the same protocol.
- Limits for native turns: attempt deadline 3600 s, stall limit 1800 s without a JSON event (one long generation lasted about 21 min in R3 history), kill by process group, reusing `src/tld/workers/process.py:26-66`.

## 6. Worktree safety model

- W1: the controller, not the model, runs `git worktree add --detach <worktree root>/<run>/<phase>-<attempt> <base sha>` from the trusted checkout. The worktree root lies outside the canonical checkout. Every worktree is recorded in the ledger (`worktrees[]`: path, base, attempt); only recorded worktrees are ever removed. Never `prune`, `reset`, `clean` or `stash` anything else (the owner's checkout held dirty worktrees of unknown provenance, R3 baseline, agent-reported).
- W2: preflight on the canonical checkout: clean, expected branch, `HEAD` equals the approval's base after fetch. A mismatch blocks (an earlier session started at the wrong revision).
- W3: the session directory equals the worktree. The driver passes `--dir`, and probe P2 must show the exported session directory. Until then the first line of every worker brief is `git rev-parse HEAD` with a stop on mismatch, and the controller compares the worktree `HEAD` after the turn.
- W4: invariants digest before and after each turn: `git for-each-ref` of the shared repository, `git worktree list`, repository and worktree config files, the hooks directory listing. Any change except the worktree's own files rejects the attempt (`rejection: invariants`) and preserves the worktree.
- W5: proposal extraction by the controller only. `read_snapshot` (`src/tld/workers/repository.py:154`) is extended to accept the single root `.git` link file of a linked worktree (a regular file whose content is `gitdir:` plus the recorded path) and skip it. Then the same `checked_changes` (`src/tld/workers/repository.py:194`), scope, size, secret and mode rules apply. `Repository.stage` (`src/tld/workers/repository.py:121`) builds the proposal commit from checked bytes with a temporary index. Git runs with the isolated environment of `src/tld/workers/repository.py:63-72` and hooks disabled.
- W6: workers never commit, push, switch branch, stash or edit Git configuration. Native permission rules deny those shell patterns; the detective control W4 backs it.
- W7: stale worktree: when `ledger.head` moved since the attempt base, the existing `git.integrate` conflict check (`src/tld/implementation/git.py:62-69`) decides. A conflict or an invariant failure starts a fresh worktree and session from the latest head (the existing second attempt, `ATTEMPTS = 2` at `src/tld/implementation/controller.py:18`).
- W8: the controller and the worker share one operating-system user in the accepted container. The ledger (directory mode 0700, `src/tld/implementation/ledger.py:23`) and the approval key are therefore protected only by that mode, the native `external_directory` permission (a rejected external-directory request was observed in R3.2, R3 baseline) and re-verification: the controller trusts no worker-written file and re-runs every check itself. Delivery needs a human gate plus the GitHub rulesets, the hard control (`SECURITY.md:9`).

| Aspect | Legacy sandbox | Native worktree |
|---|---|---|
| Isolation unit | OS runner on a disposable copy | permission policy on a linked worktree |
| Who creates the commit | controller from checked bytes | controller from checked bytes, same |
| Ref safety | refs unreachable | shared object store, detective invariants W4 |
| State tamper resistance | separate runner | same user, mode 0700 plus re-verification |
| Network | offline verify copies | verification commands run by the controller in a scratch copy of the proposal commit, offline when the platform allows, otherwise documented |
| Cost | one fresh copy per job | one worktree per attempt, cheap |

A worktree is not an operating-system security boundary. Accepting it for the owner's private-project use is recommended, pending owner decision O1 ([delivery 7](opencode-native-delivery.md#7-unresolved-owner-decisions)).

## 7. Execution, correction and resume semantics

- Attempt states: `prepared`, `running`, `proposed`, `checked`, then `accepted` or `rejected`; a rejection may lead to `correcting`. Today an attempt is `running` then `integrated` (`src/tld/implementation/controller.py:201`, `src/tld/implementation/controller.py:333`).
- Correction is a new attempt record `{kind: correction, mode: resumed|fresh, parent_attempt, round}`.
- Resume eligibility predicate R holds only when all hold: a session id is recorded; `session export` succeeds on the server; the worktree exists; its `HEAD` equals the attempt base; invariants W4 hold; rounds used are fewer than 2; every finding path lies inside the phase's authorized edit scope.
- R true: send the correction brief with `-s`. R false: a fresh worktree from the latest head and a new session; the brief carries the findings and the digest of the rejected diff, not a transcript. Both paths end in the same checks.
- Limits: two correction rounds per phase, then `HumanRequired` (`src/tld/implementation/controller.py:21`). Final-review repair rounds rise from one (`src/tld/implementation/controller.py:427-429`) to two, recommended, pending O4; each re-runs gates and the final review for the new head.
- Interrupted execution: `tld implement --resume` (proposed) re-verifies approval, binding and that `refs/heads/<feature>` equals `ledger.head`; marks attempts left `running` as `abandoned`; records their sessions under `orphan_sessions`; starts fresh attempts from the head. It never reuses an abandoned worktree. Today there is no resume of execution (`src/tld/implementation/controller.py:153`).
- Parallelism: `min(operator limit, manifest.max_parallel, 2)` (the cap today is `src/tld/implementation/controller.py:186`). Capacity is not tied to inference: one inference slot, sessions may queue at the gateway, and no simultaneous-inference or speedup claim is made (Not proven, R3 baseline).

## 8. Exact-revision review and verification binding

- Every verification record already carries `commit` (`src/tld/workers/local.py:89`); add `tree` (the tree SHA) and `attempt`.
- Review record `{commit, base, input_sha256, reviewer_alias, session_id, verdict, findings_sha256, authorized_by}`, stored in `ledger.final[]` (`src/tld/implementation/controller.py:391`).
- The review input is generated from the committed SHA only: `git diff base..commit`, the changed-file blobs from that commit and the evidence list, never a working tree. Its SHA-256 is recorded; this closes the R3 gap that a reviewed dirty tree was not proven equal to the commit (R3 baseline).
- The cloud reviewer runs with `--dir` set to an empty scratch directory and receives the input as the prompt. The verdict is the strict JSON of `finish.review_findings` (`src/tld/implementation/finish.py:118`).
- A cloud call needs a `human[]` gate `cloud-review` (`src/tld/implementation/controller.py:167-173`) with evidence `{commit, input_sha256, alias, bytes}`. There is no automatic fallback: a missing alias or a failed call blocks and never substitutes a local model. The authorization covers one commit; any head change voids the verdict and requires a new review.
- The publication gate requires `review.commit == ledger.head` (`src/tld/implementation/publication.py:87`). Roles at `implement_phase` stay bound to the proposal commit through `RoleGate.commit` (`src/tld/workers/local.py:98`).

## 9. Compatibility and rollback

- All changes are additive: `--runtime native` is opt-in; the 1.19.6 path and its tests (`tests/adapters/opencode/test_worker.py:1`) stay green until R4.5 is accepted and the owner retires them.
- New manifest keys are optional, approval records of version 1 stay valid, the Board field is optional, and each work package ships alone ([delivery 5](opencode-native-delivery.md#5-ordered-work-packages)).
- Rollback of any package: do not pass `--runtime native`, or restore the previous namespaced asset directory.
