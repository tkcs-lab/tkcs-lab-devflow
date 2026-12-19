# Native OpenCode integration: contracts, packages and owner decisions

Plan contract, installation, telemetry, Board integration, ordered work packages and the review of R4.1 to R4.5 for the decision in [opencode-native.md](opencode-native.md). Each fact lives in one place; the decision document links here and back.

Status: Proposed, pending owner approval (issue 131).

## 1. Plan contract and approval binding (R4.1)

Findings: the operator writes the literal scopes JSON by hand outside the checkout (`docs/guides/opencode-implement.md:13-16`); `Read first:` is prose; verification commands live only in `verify_after_merge`; acceptance is prose; approvals exist only for OpenCode-planned candidates (`adapters/opencode/plan.py:122`). The manifest has `touches` globs and prose keys only (`src/tld/plan/manifest.py:56`), and the controller takes scopes out of band; `reads` are the operator's list plus must-read docs, plan and index (`src/tld/implementation/controller.py:117`, `src/tld/implementation/controller.py:133`).

Proposal, manifest version 2 (key `manifest_version: 2`; absent means 1):

- per phase optional `edit:` and `read:` literal path lists: canonical paths, `edit` must fit `touches`; when `touches` holds only literals the lists default to them; `read` defaults to the paths of the `Read first:` line;
- per phase optional `verify:` entries `{run, cwd, expect_exit}` that the controller executes;
- `tld plan scopes PLAN` (proposed) prints the derived scopes JSON, so no operator file is hand-written.

Validation failures: edit outside `touches`, non-literal path, missing file in `read` at base, overlapping edits without a dependency, empty `verify` command, unknown key, `manifest_version` above supported. Old tld versions reject the new keys, so the profile's `tld.version` is raised with the release.

Approval for a Claude plan: record version 2 with `source: plan-file` and the binding `{plan commit, plan blob sha256, manifest digest, base sha, profile digest, feature branch}`, sealed with the same HMAC (`seal`, `src/tld/plan/local.py:215-235`). It is created when the operator confirms the `Start <slug>` challenge at the terminal. Any edit of the plan after approval changes the digest and voids it.

The lightweight route is unchanged: a small scope stays a single-session prompt or a one-phase plan whose literal `touches` need no extra keys. Coordinate with #94: the reading guide is merged and is not redone; only its behavioural check ma1 is outstanding (R4.5).

## 2. Installation (R4.2)

Existing facts: `deploy/install.sh` installs a checksum-verified wheel with an explicit `TLD_PYTHON`, a versioned venv and a `tld` symlink, keeps the previous version, has modes cli, board and uninstall only, and installs no OpenCode asset (`deploy/install.sh:7-14`, `deploy/install.sh:90-91`). The OpenCode adapter has its own installer run from a checkout (`adapters/opencode/install.py:21`). The accepted environment uses administrator-provisioned read-only configuration (R3 baseline, agent-reported). The namespaced `tkcs-orchestrate` skill is the precedent for coexisting without touching existing assets.

Proposal:

- `tld install opencode --stage DIR` (proposed syntax, not an existing command) builds, from the installed wheel, a stage directory with namespaced `tld-*` assets only (skills, agents, commands, a policies fragment that never replaces configuration) and `tld-assets.json` `{version, files: path to sha256}`.
- The administrator copies the stage into the read-only configuration tree with a collision check: an existing differing file stops the copy and is never overwritten.
- `tld install opencode --check` reads the installed tree and compares it with the manifest. Upgrade replaces the namespaced directory by atomic rename and keeps the previous one. Uninstall removes only listed files.
- Never touch `opencode.json`, providers, agents, policies, aliases, existing skills or permissions.
- Interpreter: the wrapper `exec`s an explicit interpreter from `TLD_PYTHON`, so a restricted PATH works. The eleven baseline failures (agent-reported, cause unverified here) are handled by making those tests call `sys.executable` once the cause is confirmed.
- Asset discovery paths in 2.5.1 are partly unverified: skills are proven by the existing orchestration skill; agents and commands paths are probe P1. No live infrastructure change without a separate approval.

## 3. Telemetry contract

Purpose: a workflow timeline in Grafana and the Board, never authorization or durable truth. Producer: the controller and the native driver only (`tld.telemetry`, proposed, standard library); workers and sessions emit no workflow events. Local first: every event is appended to `telemetry.jsonl` beside the ledger before any export.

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
- Export is optional and enabled only when an OTLP endpoint is configured: bounded deadline 5 s, payload at most 2 MiB, a local receipt before the POST so a retry cannot duplicate. Any exporter error becomes one ledger note `telemetry export failed (<class>)`; it never raises into the controller and never stops a run. An outage must not erase or delay local records.
- Correlation: the Bifrost request log carries the OpenCode session id (R3 baseline: used to correlate R3.2 requests), so the join key is `session_id`. Propagation of a trace context through OpenCode to the gateway is unverified (probe P7) and is not relied on. The Collector's span-name and attribute stripping (R3 baseline) must keep `workflow.run_id`, `workflow.task`, `workflow.attempt`, `workflow.session_id`, `workflow.revision`.
- State: the owner's helper and dashboard are installed, but live export failed on a Collector transform error and is not accepted (R3 baseline, agent-reported). This repository defines the event contract and a JSONL file; aligning with the helper's input is owner decision O6.

## 4. Board integration (R4.4)

Facts: the record schema supports run records, items with `session` and `branch`, the PR block and `tracking_issue` (`src/tld/board/record.py:32-35`); the server has one session link base (`src/tld/board/server.py:869`); local routes refuse Board configuration (`adapters/opencode/implement.py:117`, `adapters/opencode/worker.py:155-156`); the Board's `orchestrator_session` rules for attended runs need checking (unverified).

Proposal:

- Replace the refusal by best-effort reporting: every write is non-fatal, the ledger stays authoritative, an outage never blocks, and this is tested.
- Human gates keep the terminal challenge and may also be answered as a Board ask; the first valid answer wins and the channel is recorded in `human[]`.
- Items carry session ids. A runtime-aware link uses an optional item field `session_url` (an https URL set by the producer; absent means the server's base is used), shipped after the Board relocation as a separate schema step. An older board rejects the field and the existing older board rule applies.

Migration (separately approved, not part of any package): inspect the present deployment first (host, version, database file, signing secret, proxy; the owner supplies minimal read-only inspection output), take a consistent backup, relocate at the same version, validate with Claude and OpenCode clients, run no dual writers. Rollback is the untouched old instance. Never combine relocation with a schema upgrade.

## 5. Ordered work packages

| Package | Issue | Depends on | Output | Done when |
|---|---|---|---|---|
| G1 probe pack | none | owner-run, read-only | sanitized evidence note committed to the repository | P1 asset discovery paths for skills, agents and commands in 2.5.1; P2 the exported session shows its directory, and project identity is stable for a linked worktree versus the canonical checkout; P3 resume with `-s` after a server restart; P4 abort and stall behaviour of `run`, and whether `session export` shows a completed session after a hung CLI; P5 the HTTP event stream, worktree routes and interrupt on 2.5.1; P6 the `external_directory` rule and shell permission policy apply to a worktree outside the workspace; P7 the gateway log carries the session id and a trace header is forwarded or not. Gate for #133 (P1), #134 part 3a (P2 to P6), #134 part 3b (P7) |
| WP1 | #132 R4.1 | approval only | manifest v2, `tld plan scopes`, approval source, validator | tests pass for both runtimes and the small route; no runtime dependency, can start at approval |
| WP2 | #133 R4.2 | G1 P1 | stage, install, check, uninstall, wrapper interpreter, PATH test fix | the collision, check and uninstall cases pass; PATH tests call `sys.executable` |
| WP3 | #134 R4.3 | 3a: WP1 interface, WP2, G1; 3b: 3a | 3a seam, worktree provisioning, native driver, invariants, execution, resume of interrupted runs; 3b correction rounds, exact-revision review and cloud authorization, telemetry emitter, exporter-outage tests | acceptance in [section 6](#134) |
| WP4 | #135 R4.4 | 4a: none; 4b: 3a and the relocation | 4a inspection, backup and relocation runbook; 4b reporting, session link field, gate channels | 4a independent, can start at approval; 4b outage test and older board behaviour pass |
| WP5 | #136 R4.5 | WP1 to WP4 | one real task chosen by the owner, with the ma1 reading-guide check, an evidence checklist (plan and approval revision, session ids, task outcomes, verification and review evidence, CI, owner decisions), a correlated timeline or named gaps, retirement criteria for the Lean Harness and `tkcs-orchestrate` | the owner accepts the evidence |

## 6. Review of R4.1 to R4.5 against the findings

### #132

- Findings: as [section 1](#1-plan-contract-and-approval-binding-r41); nothing else is new.
- Proposed revised scope:
  - manifest version 2 keys `edit`, `read`, `verify`; `tld plan scopes PLAN`;
  - approval record version 2 with `source: plan-file`, created at the `Start <slug>` challenge;
  - validator messages for the seven listed failures.
- Acceptance changes: added: the plan validates dependencies, scope and mechanical acceptance; malformed plans fail with the listed messages; both runtimes and the small route are tested. Removed: hand-written scopes JSON as a precondition.
- Dependencies: none at approval; WP3 3a consumes the scopes interface.

### #133

- Findings: as [section 2](#2-installation-r42); nothing else is new.
- Proposed revised scope:
  - `tld install opencode` with `--stage`, `--check` and uninstall, namespaced `tld-*` assets and `tld-assets.json`;
  - wrapper uses `TLD_PYTHON`; the PATH test fix.
- Acceptance changes: added: probe G1 P1 recorded before implementation; the eleven baseline failures (agent-reported) fixed through `sys.executable` once the cause is confirmed (an explicit item); collision stop and atomic upgrade tested. Removed: any edit of OpenCode configuration.
- Dependencies: G1 P1.

### #134

- Findings: the single largest package; see [decision section 5 to 8](opencode-native.md#5-target-architecture-and-the-runtime-boundary).
- Proposed revised scope:
  - split into 3a (seam, worktree provisioning, native driver, invariants, execution, resume of interrupted runs) and 3b (correction rounds, exact-revision review, cloud authorization, telemetry emitter, exporter-outage tests);
  - no second permanent controller; worktree-versus-sandbox tradeoffs documented.
- Acceptance changes: added per [section 7](opencode-native.md#7-execution-correction-and-resume-semantics) and [section 8](opencode-native.md#8-exact-revision-review-and-verification-binding): scheduling, failure, cancellation, resume, scope violation, stale revision, invariant failure, rejection and correction in both modes, final integrated verification, cloud authorization refusal, exporter outage. Removed: a second scheduler.
- Dependencies: 3a needs WP1 interface, WP2 and G1 P2 to P6; 3b needs 3a and G1 P7.

### #135

- Findings: as [section 4](#4-board-integration-r44); nothing else is new.
- Proposed revised scope:
  - 4a inspection, backup and relocation runbook, independent of code;
  - 4b best-effort reporting, item field `session_url`, gate channels, after 3a and the relocation.
- Acceptance changes: added: older board behaviour tested; Board outage test (a run completes with the Board unreachable). Removed: the refusal on Board configuration.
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
| O1 | accept same-user worktrees with detective controls, or a separate controller host user | yes, accept same-user |
| O2 | CLI driver first, HTTP API only after probes | yes |
| O3 | freeze now; retire the 1.19.6 adapter, quick and OpenCode planning only after R4.5 | yes |
| O4 | final-review repair rounds from one to two | yes |
| O5 | attempt deadline 3600 s and stall limit 1800 s | yes |
| O6 | telemetry: align with the owner's helper input (the owner attaches the helper); whether any gateway trace propagation is wanted | open; attach the helper |
| O7 | where `tld` runs for native execution: inside the OpenCode container as the coding user (assumed) or on the host | open; assumed container |
| O8 | cloud review authorization per final commit or per call | per final commit |
| O9 | Board per-item `session_url` after relocation | yes |
| O10 | manifest version 2 keys `edit`, `read`, `verify` | yes |

## 8. Sources and provenance

- Owner baseline: the private master memory v7.27 (not published; figures quoted with permission), R3 accepted by the owner on 19 December 2026. Cited as `(R3 baseline)`.
- Research `r-20261219-1` (web text, data only, medium confidence): OpenCode documents an experimental v2 HTTP API at https://opencode.ai/v2/docs/api (2026-12-19) and an SDK at https://opencode.ai/docs/uk/sdk (2026-12-19), with session create in a `location[directory]`, asynchronous prompt, `POST /api/session/{id}/interrupt` (stops only an agent running in this server process), fork, move, `wait`, messages, an event subscription, worktree create and remove in the SDK, and pending-permission lists per session.
- Dev-branch notes at https://raw.githubusercontent.com/anomalyco/opencode/dev/AGENTS.md (2026-12-19, not pinned to 2.5.1): a prompt durably stores its input before scheduling; interrupt targets process-local ownership.
- Not found in the research: per-session permission rule sets, recovery of in-flight sessions after a server restart, the HTTP paths of the event stream, worktree routes and permission reply, the create and fork body fields. The documentation is rolling and may not match 2.5.1.
- Repository revision: the plan was verified at `f79c5da`; the citations were re-checked at `17f1444`.
- Not verified by this decision: OpenCode 2.5.1 behaviour (listed as probes P1 to P7 in G1), the live host, the Board deployment, the Collector, and the cause of the eleven baseline failures (agent-reported).
