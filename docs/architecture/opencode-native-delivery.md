# Native OpenCode integration: contracts, packages and owner decisions

Plan contract, installation, telemetry, Board integration, ordered work packages and the review of R4.1 to R4.5 for the decision in [opencode-native.md](opencode-native.md). Each fact lives in one place; the decision document links here and back.

Status: Proposed, pending owner approval (issue 131).

## 1. Plan contract and approval binding (R4.1)

Findings: the operator writes the literal scopes JSON by hand outside the checkout (`docs/guides/opencode-implement.md:13-16`); `Read first:` is prose; verification commands live only in `verify_after_merge`; acceptance is prose; approvals exist only for OpenCode-planned candidates (`adapters/opencode/plan.py:122`). The manifest has `touches` globs and prose keys only (`src/tld/plan/manifest.py:56`), and the controller takes scopes out of band; `reads` are the operator's list plus must-read docs, plan and index (`src/tld/implementation/controller.py:117`, `src/tld/implementation/controller.py:133`).

Proposal, manifest version 2 (key `manifest_version: 2`; absent means 1):

- per phase optional `edit:` and `read:` literal path lists: canonical paths, `edit` must fit `touches`; when `touches` holds only literals the lists default to them; `read` defaults to the paths of the `Read first:` line;
- per phase optional `verify:` entries `{run, cwd, expect_exit}` that the controller executes;
- `tld plan scopes PLAN` (proposed) prints the derived scopes JSON, so no operator file is hand-written.

Validation failures: edit outside `touches`, non-literal path, missing file in `read` at base, overlapping edits without a dependency, empty `verify` command, unknown key, `manifest_version` above supported.

Approval for a Claude plan: record version 2 with `source: plan-file` and the binding `{plan commit, plan blob sha256, manifest digest, base sha, profile digest, feature branch}`, sealed with the same HMAC (`seal`, `src/tld/plan/local.py:215-235`). It is created when the operator confirms the `Start <slug>` challenge at the terminal. Any edit of the plan after approval changes the digest and voids it.

Three versions, never conflated, each with its own compatibility rule:

- `manifest_version` (plan file schema): absent means 1; 2 adds `edit`, `read` and `verify`. A tld that does not know a key rejects the plan (`src/tld/plan/manifest.py:56`); a newer tld reads version 1 plans unchanged.
- Approval record `version` (`src/tld/plan/local.py:20`): today 1, accepted only when equal (`src/tld/plan/local.py:230-231`). Version 2 adds `source` and the plan-file binding. A tld that knows only 1 rejects a version 2 record (fail closed); a newer tld still verifies version 1 records of OpenCode-planned candidates. No record is rewritten.
- Installed `tld` version: the profile's `tld.version` range (`.tld/toolkit.yaml:5`), raised in the release that first understands manifest 2 and approval 2. The three advance independently; a plan states only `manifest_version`.

Authorization binding: the approval digest covers the manifest digest, which covers every `verify` entry, so a verify entry changed after approval voids it. Trusted verification-command handling: a `verify` command is data until trusted. It is sorted like `verify_after_merge` (`tld plan check-commands`, `src/tld/plan/phases.py:330`) against the main branch's profile, never a branch copy. An unknown command is listed verbatim in the `Start <slug>` challenge and runs only if the operator confirms that exact text, recorded in the approval. `cwd` is a relative path inside the worktree and `expect_exit` an integer. The controller, not the worker, runs the command in a scratch copy of the proposal commit with a scrubbed environment (no credentials, no plan-supplied variables); no worker-written file is ever read as a command.

The lightweight route is unchanged: a small scope stays a single-session prompt or a one-phase plan whose literal `touches` need no extra keys. Coordinate with #94: the reading guide is merged and is not redone; only its behavioural check ma1 is outstanding (R4.5).

## 2. Installation (R4.2)

Existing facts: `deploy/install.sh` installs a checksum-verified wheel with an explicit `TLD_PYTHON`, a versioned venv and a `tld` symlink, keeps the previous version, has modes cli, board and uninstall only, and installs no OpenCode asset (`deploy/install.sh:7-14`, `deploy/install.sh:90-91`). The OpenCode adapter has its own installer run from a checkout (`adapters/opencode/install.py:21`). The accepted environment uses administrator-provisioned read-only configuration (R3 baseline, agent-reported). The namespaced `tkcs-orchestrate` skill is the precedent for coexisting without touching existing assets.

Proposal (superseded by "Built (#133)" below wherever they differ: `--stage DIR`, `--check`, the stage directory, versioned upgrade and the `TLD_PYTHON` wrapper were not built):

- `tld install opencode --stage DIR` (proposed syntax, not an existing command) builds, from the installed wheel, a stage directory with namespaced `tld-*` assets only (skills, agents, commands, a policies fragment that never replaces configuration) and `tld-assets.json` `{version, files: path to sha256}`.
- The administrator copies the stage into the read-only configuration tree with a collision check: an existing differing file stops the copy and is never overwritten.
- `tld install opencode --check` reads the installed tree and compares it with the manifest and reports a partial or mixed tree without repairing it. Upgrade installs a new versioned directory and keeps the previous one (atomicity assumptions below). Uninstall removes only listed files.
- Never touch `opencode.json`, providers, agents, policies, aliases, existing skills or permissions.
- Atomicity and rollback assumptions (all unverified until gate G1): the administrator can write the read-only configuration tree and `tld` cannot; stage and target share one filesystem; assets live in versioned directories `tld-<version>/` selected by a `tld-current` symlink that is replaced by renaming a temporary symlink, atomic for that one name only (a directory rename over a non-empty directory is not atomic and is not used); OpenCode follows the symlink when it discovers assets (P1); whether a running server reloads assets or needs a restart is unknown (P1), and a restart is an infrastructure change needing separate approval. A multi-file copy is never atomic for a running server. Rollback repoints the symlink to the kept previous directory and runs `--check`; where the symlink route is unusable, rollback is a documented manual copy of the previous directory.
- Interpreter: the wrapper `exec`s an explicit interpreter from `TLD_PYTHON`, so a restricted PATH works. The eleven baseline failures (agent-reported, cause unverified here) are handled by making those tests call `sys.executable` once the cause is confirmed.
- Asset discovery paths in 2.5.1 are partly unverified: the existing orchestration skill is evidence for the skills path only; agents and commands paths are probe P1. Generated agent permissions, skill and command discovery and the read-only behaviour of review agents are not proven by static or unit tests; they must be verified on the deployed OpenCode runtime (live acceptance steps 6 and 7 and the `$ARGUMENTS` check in `docs/guides/opencode-native-install.md`) before R4.3 execution is authorized. No live infrastructure change without a separate approval.

Built (#133): the command is `tld install opencode apply|check|remove` with a flat layout, a manifest, a journal and host apply by the administrator (no stage directory, no versioned folders); the tests use a `python3` shim instead of `sys.executable` (plan section 3.9); and the deployment runs OpenCode 2.6.4. The runbook is [the native install guide](../guides/opencode-native-install.md).

## 3. Telemetry contract

Purpose: a workflow timeline in Grafana and the Board, never authorization or durable truth. A helper, `tkcs_workflow.py`, is already deployed with its own input contract. That contract is not in this repository and was not available to this review (unverified), so this document defines no exporter. It defines the facts the controller can record in a local journal and requires that the deployed helper stays the only exporter: no second OTLP client, no duplicate spans. Producer: the controller and the native driver append to `telemetry.jsonl` beside the ledger before any helper call (`tld.telemetry`, proposed, standard library); workers and sessions emit no workflow events. The field and event names below are provisional: where the helper's contract names a field, event or attribute differently, the helper's contract wins and this table is mapped to it.

| Field | Meaning |
|---|---|
| `run_id` | ledger run id |
| `task_id` | phase id |
| `attempt` | number and kind |
| `role` | implement, verify, review, correct, integrate |
| `session_id` | OpenCode session id when one exists |
| `phase` | lifecycle point |
| `outcome` | completed, failed, cancelled, timed_out, rejected, accepted, blocked |
| `revision` | 40-hex commit: base, proposal or head |
| `ts` | nanoseconds |

Event names are fixed: `run.start`, `run.end`, `task.start`, `attempt.start`, `attempt.end`, `verify.end`, `review.start`, `review.end`, `integrate`, `correction`, `gate.wait`.

- Privacy: no prompts, completions, tool arguments, file paths, source, credentials or free text. Run and session ids are trace attributes only, never metric labels; revisions only as attributes.
- Hand-off to the helper: the controller calls it once per event, or the helper reads the journal; which one is owner decision O6 and follows the helper's contract. Either way it is optional, idempotent through a local receipt, and bounded (bounded deadline 5 s, payload at most 2 MiB). Any failure becomes one ledger note `telemetry export failed (<class>)`; it never raises into the controller, never stops a run and never delays or erases the journal.
- Correlation: the Bifrost request log carries the OpenCode session id (R3 baseline: used to correlate R3.2 requests), so the join key is `session_id`. Propagation of a trace context through OpenCode to the gateway is unverified (probe P7) and is not relied on. Whether the helper keeps the attributes `workflow.run_id`, `workflow.task`, `workflow.attempt`, `workflow.session_id` and `workflow.revision` through the Collector's span-name and attribute stripping (R3 baseline) is unverified here.
- State: the helper and dashboard are installed and offline tests pass, but live export failed on a Collector transform error and is not accepted (R3 baseline, agent-reported). Nothing here changes that. Aligning names with the helper and any gateway trace propagation are owner decision O6.

## 4. Board integration (R4.4)

Facts: the record schema supports run records, items with `session` and `branch`, the PR block and `tracking_issue` (`src/tld/board/record.py:32-35`); the server has one session link base (`src/tld/board/server.py:869`); local routes refuse Board configuration (`adapters/opencode/implement.py:117`, `adapters/opencode/worker.py:155-156`); the Board's `orchestrator_session` rules for attended runs need checking (unverified).

Proposal:

- Status reporting is best-effort: replace the refusal by best-effort reporting, every write non-fatal, the ledger authoritative, an outage never blocking, and tested. A status write carries no authority: the session token lets a session write records and post, read and cancel asks (`playbooks/policies/status-board.md:14`), so a record can say anything.
- Gate authorization is separate, authenticated and exact. A human gate is satisfied only by the terminal challenge at the controller, or by an answer to a Board ask that the owner gave logged in on the Board's page (policy: only the owner answers an ask, `playbooks/policies/status-board.md:14`; enforcement in the server is unverified here). The ask carries `{ask id, run_id, gate, commit, evidence digest}`. The controller reads the answer itself and accepts it only when it names that exact gate, commit and digest and the ask is open and unexpired; a status record, a session message or an answer after a head change never counts and is re-asked. The first valid answer wins and the channel is recorded in `human[]`. Whether a Board answer can carry the digest is unverified; #135 part 4b checks it, and if it cannot, only the terminal answers gates.
- Items carry session ids. A runtime-aware link uses an optional item field `session_url` (an https URL set by the producer; absent means the server's base is used), shipped after the Board relocation as a separate schema step. An older board rejects the field and the existing older board rule applies.

Migration (separately approved, not part of any package): inspect the present deployment first (host, version, database file, signing secret, proxy; the owner supplies minimal read-only inspection output), take a consistent backup, relocate at the same version, validate with Claude and OpenCode clients, run no dual writers. Rollback is the untouched old instance. Never combine relocation with a schema upgrade.

## 5. Ordered work packages

| Package | Issue | Depends on | Output | Done when |
|---|---|---|---|---|
| G1 | none | owner-run, read-only, just before WP2 | evidence note for P1: asset discovery paths for skills, agents and commands in 2.5.1; symlink and reload behaviour of the asset directory | gates WP2 only |
| G2 | none | owner-run, read-only, just before 3a worktrees | evidence note for P2 (the exported session shows its directory; project identity is stable for a linked worktree versus the canonical checkout; `--dir` accepted or not) and P6 (the `external_directory` rule and shell permission policy apply to a worktree outside the workspace) | gates 3a worktree provisioning; a P2 failure selects option E (clones) |
| G3 | none | owner-run, read-only, just before the 3a driver | evidence note for P3 (resume with `-s` after a server restart) and P4 (abort and stall behaviour of `run`; whether `session export` shows a completed session after a hung CLI) | gates the 3a driver and resume |
| G4 | none | owner-run, read-only, only if trace propagation is wanted | evidence note for P7: the gateway log carries the session id and a trace header is forwarded or not | gates trace propagation only, not 3b |
| WP1 | #132 R4.1 | approval only | manifest v2, `tld plan scopes`, approval source, validator | tests pass for both runtimes and the small route; no runtime dependency, can start at approval |
| WP2 | #133 R4.2 | G1 | apply, check, remove, wheel content, PATH test shim | the collision, check, recovery and remove cases pass; hook tests pass without python3 on PATH |
| WP3 | #134 R4.3 | 3a: WP1 interface, WP2, G2, G3; 3b: 3a | 3a seam, worktree provisioning, native driver, invariants, execution, resume of interrupted runs; 3b correction rounds, exact-revision review and cloud authorization, telemetry emitter, exporter-outage tests | acceptance in [section 6](#134) |
| WP4 | #135 R4.4 | 4a: none; 4b: 3a and the relocation | 4a inspection, backup and relocation runbook; 4b reporting, session link field, gate channels | 4a independent, can start at approval; 4b outage test and older board behaviour pass |
| WP5 | #136 R4.5 | WP1 to WP4 | one real task chosen by the owner, with the ma1 reading-guide check, an evidence checklist (plan and approval revision, session ids, task outcomes, verification and review evidence, CI, owner decisions), a correlated timeline or named gaps, retirement criteria for the Lean Harness and `tkcs-orchestrate` | the owner accepts the evidence |

P5 (HTTP event stream, worktree routes and interrupt on 2.5.1) has no gate: it is run only if an HTTP driver is ever proposed, and no package depends on it. A gate is run when its package is about to start, not before approval; a failed gate blocks only that package. Every package reports local test results and exact-head GitHub CI on separate lines; neither substitutes for the other.

## 6. Review of R4.1 to R4.5 against the findings

### #132

- Findings: as [section 1](#1-plan-contract-and-approval-binding-r41); nothing else is new.
- Proposed revised scope:
  - manifest version 2 keys `edit`, `read`, `verify`; `tld plan scopes PLAN`;
  - manifest, approval record and installed tld versions kept separate; trusted `verify` handling via the main profile;
  - approval record version 2 with `source: plan-file`, created at the `Start <slug>` challenge;
  - validator messages for the seven listed failures.
- Acceptance changes: added: the plan validates dependencies, scope and mechanical acceptance; malformed plans fail with the listed messages; both runtimes and the small route are tested. Removed: hand-written scopes JSON as a precondition.
- Dependencies: none at approval; WP3 3a consumes the scopes interface.

### #133

- Findings: as [section 2](#2-installation-r42); nothing else is new.
- Proposed revised scope:
  - `tld install opencode` with `--stage`, `--check` and uninstall, namespaced `tld-*` assets and `tld-assets.json` (superseded by "Built (#133)": built as `apply|check|remove`);
  - wrapper uses `TLD_PYTHON`; the PATH test fix (superseded by "Built (#133)": the tests use a `python3` shim).
- Acceptance changes: added: gate G1 (P1) recorded before live acceptance; collision stop, interrupted-apply recovery and upgrade tested; the PATH tests pass through a python3 shim (plan section 3.9). Removed: any edit of OpenCode configuration.
- Dependencies: G1.

### #134

- Findings: the single largest package; see [decision section 5 to 8](opencode-native.md#5-target-architecture-and-the-runtime-boundary).
- Proposed revised scope:
  - split into 3a (seam, worktree provisioning, native driver, invariants, execution, resume of interrupted runs) and 3b (correction rounds, exact-revision review, cloud authorization, telemetry emitter, exporter-outage tests);
  - no second permanent controller; worktree-versus-sandbox tradeoffs documented.
- Acceptance changes: added per [section 7](opencode-native.md#7-execution-correction-and-resume-semantics) and [section 8](opencode-native.md#8-exact-revision-review-and-verification-binding): scheduling, failure, cancellation, resume, scope violation, unexpected and generated files, stale revision, invariant failure, rejection and correction in both modes, separate attempt and correction counters, final integrated verification, cloud authorization refusal, exporter outage. Removed: a second scheduler.
- Dependencies: 3a needs WP1 interface, WP2, G2 and G3; 3b needs 3a (G4 only for trace propagation).

### #135

- Findings: as [section 4](#4-board-integration-r44); nothing else is new.
- Proposed revised scope:
  - 4a inspection, backup and relocation runbook, independent of code;
  - 4b best-effort reporting, item field `session_url`, gate channels, after 3a and the relocation.
- Acceptance changes: added: older board behaviour tested; Board outage test (a run completes with the Board unreachable); a status write never satisfies a gate, an answer for another commit or digest is refused. Removed: the refusal on Board configuration.
- Dependencies: 4a none; 4b needs 3a and the relocation.

### #136

- Findings: as the WP5 row of [section 5](#5-ordered-work-packages); nothing else is new.
- Proposed revised scope:
  - one real task selected by the owner, run end to end with the native route;
  - the ma1 reading-guide check of #94, an evidence checklist and a correlated timeline or named gaps;
  - retirement criteria for the Lean Harness and `tkcs-orchestrate`.
- Acceptance changes: added: the owner selects the task and authorizes cloud calls, publication, merge and retirement separately. Removed: none.
- Dependencies: WP1 to WP4.

## 7. Unresolved owner decisions

| Id | Decision | Recommendation |
|---|---|---|
| O1 | accept same-user worktrees as detective controls only (residual risk, authority rests on GitHub and the owner, see W8 in opencode-native.md), or a controller under a separate user or host | accept for private use; separate user if the repository or credentials are ever shared |
| O2 | CLI driver first, HTTP API only after probes | yes |
| O3 | freeze now; retire the 1.19.6 adapter, quick and OpenCode planning only after R4.5 | yes |
| O4 | final-review repair rounds from one to two | yes |
| O5 | attempt deadline 3600 s and stall limit 1800 s | yes |
| O6 | telemetry: map the journal to the deployed `tkcs_workflow.py` contract (the owner attaches the helper), keep it the only exporter, and decide whether any gateway trace propagation is wanted | open; attach the helper |
| O7 | where `tld` runs for native execution: inside the OpenCode container as the coding user (assumed) or on the host | open; assumed container |
| O8 | cloud review authorization per final commit or per call | per final commit |
| O9 | Board per-item `session_url` after relocation | yes |
| O10 | manifest version 2 keys `edit`, `read`, `verify` | yes |
| O11 | attempt budget: at most 2 correction rounds and 4 attempts in total per phase, counted separately | yes |

## 8. Sources and provenance

- Owner baseline: the private master memory v7.27 (not published; figures quoted with permission), R3 accepted by the owner on 19 December 2026. Cited as `(R3 baseline)`.
- Research `r-20261219-1` (web text, data only, medium confidence): OpenCode documents an experimental v2 HTTP API at https://opencode.ai/v2/docs/api (2026-12-19) and an SDK at https://opencode.ai/docs/uk/sdk (2026-12-19), with session create in a `location[directory]`, asynchronous prompt, `POST /api/session/{id}/interrupt` (stops only an agent running in this server process), fork, move, `wait`, messages, an event subscription, worktree create and remove in the SDK, and pending-permission lists per session.
- Dev-branch notes at https://raw.githubusercontent.com/anomalyco/opencode/dev/AGENTS.md (2026-12-19, not pinned to 2.5.1): a prompt durably stores its input before scheduling; interrupt targets process-local ownership.
- Not found in the research: per-session permission rule sets, recovery of in-flight sessions after a server restart, the HTTP paths of the event stream, worktree routes and permission reply, the create and fork body fields. The documentation is rolling and may not match 2.5.1.
- Repository revision: the plan was verified at `f79c5da`; citations were re-checked at `17f1444` and again at the head of this revision. The `tkcs_workflow.py` contract was not available and is unverified.
- Not verified by this decision: OpenCode 2.5.1 behaviour (probes P1 to P7, gates G1 to G4), the live host, the Board deployment, the Collector, and the cause of the eleven baseline failures (agent-reported).
