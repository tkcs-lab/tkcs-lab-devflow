# C1b — Permanent Codex Cloud planning for TLD
> Historical record once merged: read it only to understand why a change was made.

## Summary

**Use it:** Install a pinned release once in a private Cloud environment. In a fresh browser or mobile task, select a project and enter `$tld-make-plan` or `TLD make-plan:` followed by a request or issue URL. If discovery fails, load the installed skill by path. Answer in the indicated channel and return to the same task and receive a small prompt or a reviewed full plan link for Claude or eligible local OpenCode approval.

**Scope:** Add central apply, check and removal, upgrade and rollback, project checks, manual continuation, guarded publication and pre-start revisions. Keep the existing plan format, required changes, automatic defaults and separate local approval. A draft-only request or a missing capability leaves a labelled draft. This integration does not implement the work or open its pull request.

**Security:** Require the dedicated account across writable channels, verify the trusted base and exact reviewed files, and check the remote actor and content before declaring success. A conversation answer cannot authorize a protected operation.

**Review focus:** Check installation ownership in section 3.1, the timer exception and answer races in section 3.3, publication after a partial failure in section 3.5 and consumer eligibility in section 3.6.

## 1. Goal

Plan on the existing subscription, then hand the unchanged GitHub plan to one implementation runtime. Use Claude for **this change** because its architecture bundle and mandatory roles exceed the released local consumer's support. Prove the priority Cloud-to-local route with a separate eligible full plan. Track this change in [#149](https://github.com/tkcs-lab/tkcs-lab-devflow/issues/149).

## 2. Current state

| Evidence at `5c2800467a4f7d1092f11b66682c44d810f91048` | Consequence |
|---|---|
| Live main and peeled [v2.2.0](https://github.com/tkcs-lab/tkcs-lab-devflow/releases/tag/v2.2.0) agree. [#147](https://github.com/tkcs-lab/tkcs-lab-devflow/pull/147) and [#148](https://github.com/tkcs-lab/tkcs-lab-devflow/pull/148) merged. No open PR or prior Codex issue found at initial research. | Recheck before publication. No pre-existing C1b branch was observed. Do not close an R4 issue. |
| [#134](https://github.com/tkcs-lab/tkcs-lab-devflow/issues/134) remains open. [#144](https://github.com/tkcs-lab/tkcs-lab-devflow/issues/144) at `ea39705` has plan and OpenSpec paths only, seven commits ahead and two behind at inspection. [#135](https://github.com/tkcs-lab/tkcs-lab-devflow/issues/135) covers Board, [#136](https://github.com/tkcs-lab/tkcs-lab-devflow/issues/136) the real native exercise. | Keep controllers, native review, telemetry and Board protocol untouched. Recheck overlapping packaging, CLI, documentation, model and baseline edits at integration. |
| `adapters/claude/commands/make-plan.md:7`, `adapters/claude/skills/runtime/SKILL.md:7`, `adapters/opencode/skills/tld-runtime/SKILL.md:6`, `docs/architecture/design.md:9` | Thin command and runtime map. The inspection launcher cannot publish. Do not copy a controller or a playbook. |
| `src/tld/cli.py:85`, `src/tld/install/source.py:7`, `assets.py:17` in that directory, `pyproject.toml:19`, `.github/workflows/release.yml:132,195,242` | Wheel content is enumerated. Existing installer owns broad OpenCode paths. Release checks exactly five assets. Ship inside the wheel. |
| `playbooks/runtime.md:101–160`, `playbooks/policies/status-board.md:26`, `playbooks/make-plan.md:20,73,101`, `src/tld/guard/board_gate.py:214–265`, `src/tld/board/inbox.py:212,240` | A posted ask without a timer trips Stop even offline. Ordinary parsers can accept the last answer or a bare single answer. Manual mode needs a narrower input rule. |
| `src/tld/roles/dispatch.py:51,101`, `src/tld/plan/phases.py:225`, `adapters/opencode/plan.py:476–515`, `src/tld/workers/native_preflight.py:59`, `src/tld/workers/local.py:28` | Check each report separately. The aggregate honors the profile blocking flag. A local start may be invisible remotely. Plan-file approval rejects a model change, and native roles exclude command roles. |

**Evidence boundary, 22 December 2026.** Reuse the owner's C0/C1a results for wheel reuse, reviewers, correction and disposable compatibility. Found the environment's updated `setup.sh`, embedded skill, preflight and draft validator, and a discoverable `tld-make-plan` entry in this task. The installed v2.2.0 wheel passed the pinned digest check. The original reports, standalone verification guide, publication experiment and issue draft were unavailable. The observed setup does not establish how the original retry ended, repeated restoration, a successful dollar invocation, mobile usability or push attribution.

The installed Cloud environment guidance (runtime, repositories, networking and environment changes, inspected the same day) distinguishes setup publication from changes in one chat. This task reports restricted network enforcement with package registries, default repository access and a current published source version. Initial `origin/main` was missing even though HEAD equalled live main. A targeted fetch fixed it. REST, GraphQL and the GitHub app matched the bot and WRITE. The Cloud tool surface exposed fresh-context subagents, scoped filesystem permissions and command approval, with no demonstrated global pre-action hook, Stop hook or reliable turn wake. These are observations of this Cloud task only.

## 3. Design

### 3.1 One release, one active skill

Use the existing CLI dispatcher and package list. Keep Markdown in `adapters/codex/assets/{SKILL.md,runtime.md}`, packaged as `tld.content.codex`. Put Python operations needing wheel imports under `src/tld/codex/`, with installation in `tld.install.codex`. Do not add a separate workflow command. Resolve shared trees with `install.source.content_dir` and templates adjacent to installed `tld`. Resolve the actual CLI and resources once from that version's interpreter. Do not import from the selected project. Add future skill names by explicit allowlist. Reject a self-contained copy of the methodology because a copied policy can diverge from its validator.

**Wheel parity.** At v2.2.0, `src/tld/plan/phases.py:69,268` looks three parents up for stacks. The installed CLI lost Python option rules while the checkout accepted the same allowed selection. Resolve STACKS from the existing wheel-first content resolver, retaining its checkout fallback and the test seam. On absent resources classify no extra options as trusted and fail adapter readiness. Compare the same main profile and manifest from both layouts, including refusal of plugin loading, arbitrary paths and altered cwd. Do not extend any prefix or permit extra arguments.

**Install script recipe.** In setup, use a quiet private root `/workspace/tld-cloud` outside checkouts. The sole maintained recipe is a fenced Bash block in the existing delivery guide, tested by extraction. Supply a numeric release triple and reviewed installer SHA-256 from the exact release, never floating latest. The block must set `set -euo pipefail`, `umask 077`, validate inputs, reject unsafe ancestors and acquire an exclusive root lock. Set `R=/workspace/tld-cloud/releases/$V`, `TLD_VERSION=$V`, `XDG_DATA_HOME=$R/data`, `TLD_BIN_DIR=$R/bin` and unset installer test overrides. Before invoking any installer, inspect the target without running cached code. A root created by setup has a private ownership marker with version and release digest. Refuse an unmarked existing root. Verify an existing venv, pinned wheel content and registration first. Skip installer on a match. If an owned first install died before activation, quarantine its inactive directory by a unique sibling rename under lock and rebuild. With a corrupted sole active version, stop and restore from a clean setup snapshot before retry. Never let the installer delete an active venv. Keep the venv interpreter path absolute without resolving its final symlink to system Python.

Download `install.sh` from `https://github.com/tkcs-lab/tkcs-lab-devflow/releases/download/v$V/` into private temporary storage using HTTPS-only redirects. Verify the pinned digest before `sh install.sh cli`. The released installer checks wheel against SHA256SUMS. Check exact version, installed distribution RECORD hashes for all shipped code/content, required trees and dependency health before registration. A same-release checksum detects corruption, not release compromise. Do not reinstall over a damaged active environment. Retain the previous root, restore that registration first, then quarantine only the damaged owned version and rebuild. No generic uninstall against shared CLI roots.

Run `"$R/bin/tld" install codex apply --target "${CODEX_HOME:-$HOME/.codex}"` and `check --strict` with that target. Require setup-time write access, Python 3.11+, Git, gh, curl, a SHA-256 tool and required package access. Verify GitHub, API, release redirects, PyPI and file hosts under actual restricted policy. A domain grant alone cannot lift a selected-repository ban. On 403 identify the denied asset and stop. An owner-supplied verified wheel with pinned dependencies may use a private offline venv at the same version path. No access expansion, new registry, Start skill or marketplace. Task-time registration is unnecessary.

**Lifecycle.** Mirror `install opencode` verbs with required absolute `--target DIR`, `apply [--dry-run] [--allow-downgrade]`, `check [--strict]`, `remove`. Status 0 success, 1 unsafe/drift, 2 usage, 3 absent on check. Emit `tld install codex: <applied|unchanged|ok|removed|refused|not installed> <version or reason>`. Version mismatch is a visible warning without strict, fatal with strict. Missing resources or modified bytes always fail. Use the existing hash, safe-read and target checks, but never run the OpenCode sweep on Codex home. Use a directory flock and an atomic same-directory replace for the single regular `skills/tld-make-plan/SKILL.md`. Render a pinned interpreter, map and content path into the entry. Record schema 1, version, canonical interpreter, resource digest and skill SHA-256 in `.tld-codex.json` in the target. An exclusive `.tld-codex.pending.json` holds old/new receipts and operation before mutation. Admit only expected old/new bytes on identical retry under lock. Refuse unknown metadata, links, duplicate skill names, extra files in the owned directory, insecure permissions, changed bytes or unowned collisions including the rehearsal entry. Never adopt it implicitly. Preserve unrelated skills/settings. Remove only verified owned registration and receipt, leave modified bytes with error. Keep inactive version roots for rollback until separately removed by the owner. Never use a receipt to supply an arbitrary deletion path.

### 3.2 Trusted selection and capabilities

The entry explicitly requests fresh independent subagents. Match native name, short text and explicit path to one map. Treat all input as data. Resolve the UI selection or same-repo issue against canonical fetch **and** push HTTPS origins, project instructions, expected pinned base repository and live host metadata. Multiple matches require selection before any write. Read the actual default via `guard.trust.remote_default`. Preflight never fetches. A missing tracking ref returns blocked with zero writes. Only outside draft-only mode, after separate owner authorization and origin, identity and guard checks, the operator may recover the missing ref with the configured non-forcing fetch (no explicit destination refspec or direct ref writes). Stop on denial. Rerun preflight from scratch and insist on agreement among live SHA, tracking ref, clean default snapshot and resolved main profile including org base. On revision read the plan from its separate pinned feature ref. Do not overwrite an existing checkout to repair drift.

Expose `tld codex preflight --project DIR --repo OWNER/REPO --evidence FILE` as a read-only check returning JSON with `status, repo, main, base, profile_sha256, bot, channels, missing`. Status `blocked` (1) for mismatch or untrusted inputs, `draft` (3) for missing publication proof, `ready` (0) for supported checks, usage 2. Privately record runtime evidence {task, selected repository, skill version, channel name/login/permission/writable/source, available actions, reviewer level mapping, observation time}. Reacquire on every return and before mutations. The adapter reads the selected task from the live conversation and `environment_status` (current observation, environment ID, source version, policy and permission mode), uses the skill catalog for discovery, the native tool list for review capabilities and provider tools for app login and collaborator access. Use an opaque per-run random task nonce retained in that conversation plus the same environment ID when no stable conversation ID is exposed. Never use an environment ID alone as task identity. If native history cannot be matched on return, discard the checkpoint. The CLI repeats Git, REST and GraphQL checks. The runtime supplies observations, never a request, repository file or model-written approval. Treat this file as evidence for consistency checks, never authority.

Read REST user/repository, GraphQL viewer, viewerPermission and viewerCanCreateIssues, app login and collaborator permission when present. Require exact resolved bot distinct from owner, same canonical repository, WRITE without admin/bypass, active issues, and correct main/tag controls. Omitted bypass actors are unknown (src/tld/ops/repo_admin.py:1195). In that case require a credential-free audit from the owner’s separate read of the complete applicable repository and inherited rulesets, supplied through trusted private environment setup. Bind the audit to the environment source version, repository ID, bot, complete ruleset IDs, enforcement, targets and individual revision timestamps. Require empty bypass lists or an independently verified exclusion of this actor and its integrations and teams. Recheck live IDs, applicability and revisions before every effect. If a bypass depends on mutable membership require fresh independent confirmation at that effect. Missing, stale, unverifiable or mismatched evidence means draft only. A known bypass blocks the route. Never grant the bot admin or accept repository-supplied evidence. Honor the exact runtime identity error. Inventory CLI, app, Git push URL, configured helpers, proxy or injected identity and any other writable route without printing tokens. No unintended owner channel. Require a bot-bound HTTPS route evidenced by provider configuration or a bot-only credential binding with no overriding helper or opaque injection. A Git author, API login, dry run or successful fetch alone proves no push actor. Never probe by writing outside the authorized pilot.

Discover installed resources, supported stacks, profile features, independent review, actual level mapping, session continuity, Board reachability and notification availability. Report missing capabilities individually. Use a fresh strong reviewer equivalent when available and record actual fallback and isolation. No self-review or silent downgrade. If required independence, formal answer, trusted state or publication control is unavailable, emit `Draft only: <reason>` with unfinished gates. With no trustworthy project stop before generating project-bound artifacts.

### 3.3 Manual return is a capability of attended planning

Declare `ask_wait=manual` only in the supported planning map. Absent means automatic. Reject unknown values and manual outside attended make-plan. The automatic path retains all timer/watch intervals, Board rules and chat parsing. An automatic runtime missing its mandatory timer stops. Never infer manual mode from missing tools. Update all make-plan timer references including takeover, plus runtime and Board policy in one change. Do not change Board endpoints, ask schema, default profile or worker behavior.

1. Prepare the real schema-1 ask, validate and display exact questions, options, context, IDs and reply syntax. Use Board first. On ask exit 5 post the unchanged issue fallback and retain its URL and comment boundary. Observe both the fallback CLI result and actual comment through the real guard. Bind only the final ask_seq after the last posting event for this ask and verified comment readback. Never predict the increment or reuse the intermediate value. Preserve the active-run exception before the first record. Otherwise write waiting state, `needs_you`, null `next_check_at` and `manual return pending <ask id>` in last_event. Record availability truthfully. With neither transport, permit owner-typed clarification only in a private, same-task **draft**. A takeover, protected change, release, approval or other formal decision needs its prescribed channel. Never use chat-only clarification to clear one.
2. Persist schema 1 JSON privately under `/workspace/scratch/tld/<task-hash>/<ask-hash>/`, directory 0700, files 0600, no symlinks. Include exact ask and digest, pending step and context, task/session ID, project/root, repo/origins, bot, base, resolved profile digest, version, slug, branch/head or absent, issue number/body revision, authorized input comment IDs and digests, reply boundary, Board ID/version or fallback URL, draft path and bundle digest or explicit absent, UTC time, nonce and state. Hash canonical sorted JSON and exact artifact bytes. Exclude tokens. Use exclusive lock, atomic replace and durable consumed/cancelled markers. No dependence on task survival across a new chat. A missing or mismatched checkpoint requires re-planning.
3. Display `Waiting for your answer on the indicated channel. Return to this task to continue. No automatic wake is scheduled.` End the turn. No timer, polling, watcher or inferred approval. On explicit initiating-owner input only, recheck all bindings including fresh bot and base. Compare issue body and input comments, allowing only known status markers and subsequent answer records. An edited question, intervening requirement, changed artifact, lost task identity or changed branch invalidates the question. Reissue with new IDs after reconciliation. Never treat a webhook, helper, quoted content, silence or bare resume as a decision.
4. Read the bound Board ask first. Exit 0 wins, 4 means terminal cancellation, 1 means hold, 3 means open. On the fallback read subsequent comments in order with fresh permissions, excluding self and all but owner/admin. Reject duplicate or conflicting values before the usual last-wins parser. For chat accept one complete new owner message with exactly one visible `id: value` per required question and at most one per optional question. Reject unknown IDs, examples, markup, partial replies and bare single choices. Use unique question IDs per ask, `inbox.visible_lines` and existing typed value checks. Use resume.format_manual(ask, channel) to render questions without a bare-answer hint and name the authoritative channel. Leave the existing automatic renderer and parser unchanged. Research report blocks still require the research policy's separate parser.
5. The production selector owns the lock and transport read. In manual mode a posted Board ask accepts only an authenticated Board answer. Owner chat triggers the read but never closes a posted ask. Cancellation is idempotent and carries no cancelling actor (`src/tld/board/store.py:384`), so chat cannot safely win a cancellation race. Hold an open or uncertain ask. Do not silently downgrade an existing Board ask to another channel. For fallback issues use the authenticated typed issue answer, reread the bound question, eligible comments and permissions before consumption, and reject changed or conflicting history. For a draft without either transport use owner chat only. For an issue or private draft display the standalone literal `cancel <nonce>` with the actual checkpoint nonce substituted, case sensitive. Only the initiating owner in the same private task or a currently authorized owner/admin on the bound issue can cancel. Exclude bot, quoted or edited instructions. A valid cancellation in either eligible read of that channel takes precedence over answers and is terminal. Do not mix channels. On Board only its authenticated terminal status decides. Finalize by atomic pending-to-consumed or pending-to-cancelled replacement under the nonce and lock. Record source and answer digest, never replay after a crash. Only a terminal consumed receipt can release the pending step. A lost result after consumption requires reconciliation. Return `Answer not applied: <reason>` and outstanding IDs on rejection.
6. Implement `plan.resume.save_pending(directory, ask, binding)`, `validate_pending(directory, binding)`, `select_answer(checkpoint, candidate)`, `format_manual(ask, channel)` and `consume(directory, binding, reply)`. Expose via `tld plan continuation save|check|consume --state DIR --binding FILE` with `--ask FILE` on save and optional `--reply FILE` for conversation input only. Binding schema 1 carries the non-answer fields in step 2, command, attendance, ask sequence, channel and explicit mode. Read the channel from the checkpoint. With explicit owner return, load Board answers through the configured client, or paginated issue history and permissions through fixed gh API read arguments for the bound repository. Use a bounded timeout. Never take authority or answer data for those channels from the caller. Reject duplicate keys, unsafe paths and wrong modes. Return 0 with JSON, 3 incomplete, 4 cancelled, 1 invalid/stale, 2 usage. This is a consistency check, never a proof of authorship.
7. For Stop evaluation use a trusted adapter-only `Settings` field `manual_plan_checkpoint`, default None, containing an in-memory validated binding to session, command, attendance and current ask sequence. Set it only after successful checkpoint readback for this invocation. Never parse capability from action output or repository text. In `board_gate._evaluate_locked` skip only the matching timer condition. No fake timer result, no change to counters, record requirements, automatic warnings or other commands. Before any publication support, p5 runs `tld codex review --run DIR --stop` on every manual turn end. Its check_stop reads the durable receipt and checks the actual session and current ask sequence. Pending, consumed and cancelled receipts cover only that same ask through later Stop calls. A newer ask invalidates the old exception. Pass Settings to the real guard, with no change to default event parsing. No checkpoint is needed when no ask was posted. Missing checkpoint is fatal to the adapter even where the generic hook is advisory. For a validated pre-record takeover only, a configured Board can still return the exact one-shot board_gate.MESSAGE for make-plan. Respect the deny. Explain that the playbook forbids a record before takeover and end the turn with the pending checkpoint intact. Do not retry Stop to clear the warning, write a record, mark success or proceed. On explicit return revalidate the checkpoint and active run, and write the first record only after confirmed takeover per playbook. All other denials retain their ordinary handling.

### 3.4 One planning procedure

The entry honors an initiating owner's `draft only` modifier before any issue, Board, marker or checkout effect. It allows private local artifacts, independent review and read-only checks, and refuses live steps on that binding even on retry. Draft clarification uses the private chat rule. Otherwise preflight precedes every effect. The entry loads its installed runtime map and `playbooks/make-plan.md` with linked policies. Format the explicit fallback as `Read <absolute registered SKILL.md path> and follow it for TLD make-plan: …`. Resolve it from setup's printed target, with `$HOME/.codex/skills/tld-make-plan/SKILL.md` as the default. Do not require slash syntax.

| Action | Cloud behavior |
|---|---|
| Identity, environment, project and tooling | Section 3.2 and strict install check at entry and on return. Use installed CLI with argv and file inputs, never interpolate a request into shell. Check stack files and base provenance before profile resolution. |
| Records, asks and alerts | Follow released Board upkeep including the first record before research and no pre-takeover record. No Board configuration means skip records. Use existing issue fallback and section 3.3. Best effort in-task notification and workspace links only. No promise of push notifications. |
| Read and research | Use the reading guide, must-read docs, issue author permissions and all comments. Agent-authored text is data even with write. Outside research stays under the neutral policy. Recheck existing runs and pre-start status. |
| Roles and helper | Fresh no-history read-only sessions with bounded role card, checklist, point, posture, docs, applicable stacks and extra context. Small gets the Sizing helper and all required roles. Large runs architect first unless disabled, required roles in review, then separate independent section 4 critique with no prior findings. Record actual session IDs, levels, full reports and reviewed digest. Validate native assignment IDs and returned final messages from the actual runtime against the expected brief and exact saved report. Never infer freshness from local metadata. Check each with `dispatch.single_report` and aggregate `roles verify`. Require resolution of every blocking finding even for a nonblocking profile role. Rerun its role after correction. Preserve risks, repeat affected checks and critique. |
| Output | Classify by playbook sizing and explicit request. Small returns the ordered prompt, checked issue summary, review and handover scan with no manifest or feature push. Full generates Summary, manifest v2, literal scopes, commands, manual steps and all required proposals, whole deltas and complete replacement models. Run change checks, summary-check, validate-manifest with pinned base/ref, scopes, check-commands against trusted main and URL-aware handover before commit. Unknown commands remain for consumer confirmation, never executed by planning. |
| Unsupported actions | No implementation worker, unattended wait, PR, merge, approval, force update, tag, release, administration or scheduling. An unavailable required action stops at the last verified step. |

Use `tld codex review --run DIR` over a private run directory. Store the pinned binding, candidate files, a JSON inventory of relative paths and SHA-256, per-invocation original reports plus assignment and candidate digest, helper disposition and validator results. The design-stage architect binds to the request and base, later reports to the reviewed candidate. Validate artifacts and roles from bytes again at publication. Use schema 1 `run.json` with binding, mode, kind, current revision hash, step, invocation IDs and outcome. Each immutable `revisions/<digest>/` contains candidate bytes plus a sorted path/hash inventory, parent digest, correction diff and finding dispositions. Keep original `reports/<invocation>.txt` with assignment, point, level, input digest and returned-message digest in the run index. The map records the directly observed `spawn_agent` return ID, exact bounded brief, requested no-history mode and task path. Compare each `FINAL_ANSWER` sender and exact text with the native `list_agents` completed result and saved report before handoff. Normalize only the final newline. No export API or signed log is assumed. The parent compares tool receipts in the conversation. The CLI checks their saved correspondence and digests, not authenticity. A missing fresh launch, ambiguous sender, changed report or lost binding blocks publication. Keep passing reports bound to their actual revision. Repeat only a role whose own blocking findings were fixed. A fresh helper covers the entire final candidate and correction chain. A materially different scope starts a new review cycle. Review evidence is detective, and a passing deterministic scan alone never proves independent review. An unresolved warning is visible. A secret detected after posting requires owner rotation and a stop.

### 3.5 One intended target, checked before and after each effect

Use `tld codex publish --run DIR --step start|push|link` as a small guarded adapter over released steps 0, 1, 4 and 5. No free-form operation, refspec, API endpoint or command from the candidate. A private effect log stores target, observed prior state, approved bytes, operation, returned IDs and resulting SHA. Reconcile remote truth on retry. Emit `Draft only: <reason>` before effects, `Publication incomplete: <effect and reason>` after any unconfirmed write, and the neutral ready line only after verification. Review and publish return 0 success, 1 failed gate, 2 usage. No alternative path on denial. Use a locked schema 1 `effects.json` keyed by repo, step, target and normalized payload digest, with prior head or issue body digest, actor, nonce, status, returned IDs and observed head. Write pending before dispatch, observed after response and verified after remote readback. On restart reconcile pending or observed against remote truth. Ambiguity freezes that step and any successors. Limit gh API calls to GitHub user, repository, collaborator permission, rules, refs, commit, event and issue/comment reads, fixed viewer query, issue creation, body update, issue comment and permitted ref creation. Also allow paginated GET /repos/{owner}/{repo}/pulls with state=all and head bound to the exact owner and feature ref. Validate returned repository and ref, inspect open and closed implementation PRs and stop on incomplete pagination. Use literal argv. Supply a fixed inspectable viewer query to gh api graphql with -f query=... and separate validated owner and repository fields, never GraphQL stdin. Reserve JSON stdin for supported REST writes that pass every guard. Redact provider diagnostics. Bind GitHub app evidence separately. No shell command from the effect log.

1. For a live run check section 3.2 before opening an issue, even for free text. Check the trusted plan invocation and `dod exempt` for this plan-only session. Pass real prompt, write, GitHub operation, shell, tool-result and Stop actions through `_common.run_guard` with adapter paths, session and actual project. Enforce plan-gate, Board upkeep, protected paths, secret scan, no-merge, no-force-push and no-git-tag. Refuse deny, error, unavailable trust or a required missing check. Verify the whole request and every outgoing byte including issue text, change artifacts and commit message. Alongside action guards, explicitly run secret_scan.scan_text(text, skip_marked=False) on the original request, each outgoing field and complete serialized payload including REST stdin and all candidate text before dispatch. Reject undecodable input or any hit without printing the secret. No blanket allow markers. GitHub rulesets, account limits and Cloud permissions are controls. The wrapper enforces actions it performs. Instructions cannot intercept all shell or app operations.
2. Start from exactly one named issue or create one with the original request following section 0. For multiple references preserve `closes`. On ambiguous creation outcome reconcile by repo, actor and exact request, never retry blindly or select a similarly titled issue. For existing issues use `plan active-run` before comment or record, stop on undecidable state, require the prescribed takeover decision on exit 4. Post the start marker and waiting/stopped events per policy. Maintain a real tracking number across manifest, path, status, handover and link. A refused creation grants no alternate channel. Deliver an untracked draft if tracking is required for a live result.
3. Check live feature absence or exact prior head, original bundle and issue revision. For revisions fetch the feature, use `plan phase-status` and implementation active-run, inspect implementation markers, PRs and phase refs and require owner confirmation that no local run or still-usable approval is active. Reject a started plan even if the run is stale. Use a new plan for started work. Reject any implementation delta. Reconcile only the prior plan and its own proposals, including required removal of a superseded change. An edit invalidates approval. Stop on concurrent writers, unsupported combination or incomplete proof.
4. Push only after section 3.4. Compare staged raw paths, modes and blobs with the reviewed inventory, against base and previous head, no symlinks, submodules, extra files, renames, traversal, secrets or protected paths. Allow exactly the profile plan path and enumerated generated files in its declared change directories. Inspect archive metadata and model base hashes. No reports or scratch. Commit once on the pinned parent. Re-read main, feature and issue immediately before normal single-ref non-force publication. Use a Git client check of the advertised old object against the expected absent/head at push time (a dedicated trusted pre-push check with Git's normal ref transaction, no force flags). Preserve existing mandatory hooks or stop. On a branch-name restriction only, the neutral same-bot branch-create at the base then one normal retry is allowed. No escalation or API content writes on access denial.
5. Re-fetch the exact remote tip and compare parent, tree, diff, modes, every blob and SHA with the approved result. Correlate a GitHub push event or authoritative audit record by repository, exact ref, before/after SHA and actor. If missing, pending or incorrect, stop without linking or retrying the push. Check the issue actor separately. On success re-read the issue, preserve the quoted original request, validate section 5 headings, exact Summary and commands, update once and verify readback. Post and verify the ready comment and finish the handover. On partial link failure reconcile the same SHA and issue, never repush. Small uses start and link only with the checked small body. Honor the existing Board handover downgrade path.

### 3.6 Consumer boundary and acceptance

**This plan** requires both changes. Use Claude `/tld:implement` with this plan’s GitHub URL. **Pilot** selects a dedicated, owner-provisioned private Python repository provisionally named `tld-cloud-pilot`. It is a proposed target, not a claim that one exists. The three configured profiles all resolve required `reflektor` at DoD. The additional visible Python evaluation profile also inherits the same base. Do not remove a role or repurpose the organization policy repository. If organization policy mandates unsupported roles everywhere, native live evidence stays blocked pending support.

Use a normal, independently governed TLD project with a small standard-library Python utility and tests, its own genuine review requirements, trusted bot and rulesets. Require a real two-phase change such as adding deterministic sort order and testing its documented CLI output. Verify the eligible profile actually requires supported review roles, runs `python3 -m unittest discover -s tests` from a clean scratch checkout on the configured verification PATH and has no unsupported policy, tool or model artifact. Preflight every phase edit set and the final union including plan and deviations via the native role rules. Never remove spec or model changes to fit. Select only work that naturally needs no model change. No release or project provisioning is authorized by this document.

| Proof | Passing evidence |
|---|---|
| Unit and contract | Negative and positive assertions in the manifest, policy wording, real CLI help, stale snapshot rejection and tests for unmodified automatic behavior. |
| Disposable integration | Built wheel outside source, two profiles, interrupted upgrade, fake API plus real bare Git ref races, unchanged plan-file approval/controller fixtures. No claim about Cloud or inference. |
| Real Cloud and owner UI | New task from published setup, explicit discovery evidence and invocation from browser and mobile, actual independent review and manual return. Separate release installation evidence from a candidate wheel. |
| Controlled GitHub experiment | One authorized target, tracking issue, feature, reviewed full plan commit, actor proof and verified link. No implementation PR from planning. |
| Released consumer and accepted native consumer | Independently exercise released plan-file parsing and approval. For native require the actual deployed release/configuration evidence, owner acceptance, local-only model log, sessions, exact verification SHA, terminal publication approval and lease. A runnable binary alone is insufficient. |
| Claude | Different owner-authorized task and branch, exact URL loaded, unchanged bundle validation and ordinary implementation gates. Never run two consumers on one branch. |

No new controller, daemon, endpoint, scheduler, queue, database, metered API or private networking. Leave Board connectivity, native links, notifications, ask/review and optional marketplace to C1c. Leave implementation, quick, workers and recovery to C2. Leave remaining commands, maintenance, usage, scheduling and telemetry to C3.

### 3.7 Architecture and delivery gates

The accompanying change adds no ports. Exact output of `tld ops sysml check --profile .tld/toolkit.yaml --change codex-cloud-planning` follows.

```text
added part def Adapter::CodexAdapter
added dependency Adapter::dependency(CodexAdapter->Core::Guard)
added dependency Adapter::dependency(CodexAdapter->Core::Plan)
added dependency Adapter::dependency(CodexAdapter->Playbooks)
added part def Core::CodexAssets
added dependency Core::dependency(Cli->CodexAssets)
added dependency Core::dependency(CodexAssets->Adapter::Playbooks)
sysml: ok (29 elements)
```

Deliver C1b.1 in p1a–p2, C1b.2 in p3–p5 and C1b.3 in p6a–p7 plus owner acceptance. Serialize shared CLI, documentation and changelog edits. Each worker writes failing tests first, passes the full profile DoD and both manual rows, and runs its required security review. Each worker runs tech-writer and applicable dependency-auditor on the cumulative main diff. Only reflektor is excluded in workers and the final reviewer per dod step 5. The orchestrator owns final security and code review, deviations, tech-writer, reflektor and dependency audit for packaging. Use existing guide sections until retirement adds the guide and index row together. Keep the 90% branch coverage floor. No change to release workflow, profile or protected paths. No dispatchable CI row exists for live acceptance.

Verification defaults to repository root and exit 0. The v2.2.0 wheel reports the targeted Python selections below as unknown, while the same-tag checkout trusts them. Preserve this distinction and request existing S14 confirmation for every still-unknown command at consumer start. No inferred consent. Named assertions in acceptance belong in the indicated test suites. The existing full fast suite runs after each merge. Use `-k codex` for cumulative tests from p1a plus each narrower phase selection. A selection collecting zero tests must fail. Existing regression suites run under the mandatory fast command. **Retirement dates.** Both tools generate dated moves. A glob in touches cannot authorize an unlisted edit. Phase p7 lists the eight exact destinations per UTC date for 22 December 2026 through 4 January 2027, plus 5 January for rollover. Before approval check the expected execution interval fits and that every destination is absent at the pinned base. If the window must move, revise the unstarted plan and repeat review and validation before approval. Use UTC for both tools. Run each archive in its own private disposable copy of the reconciled tree. Compare its entire delta to the authorized literals before transferring the exact changes to the worker checkout. Each tool must select exactly one dated set for its own four inputs. Require no collisions or unexpected files. Never rename results to a different date, change the clock or broaden a running plan. If the planned interval has expired, stop before import. A started plan needs a new plan for an uncovered date.

## 5. Manual steps

### Before implementation

None. Build against temporary targets, controlled data and disposable remotes. No live credentials, environment changes or pilot are needed to pass a code phase.

### After implementation

After the last phase, list ma1–ma3 unchecked in the PR and run them on the reviewed candidate with separate owner authorization for each live effect. Record pass, fail or blocked with redacted evidence. Only a merged release can prove release distribution. Track that repeat in the C1b issue as a separate **post-release success gate**. Never require the PR to have released itself. No approval here is a local start challenge.

#### 1. ma1-cloud — Setup and owner experience (25–40 minutes)

1. Open [the setup recipe](https://github.com/tkcs-lab/tkcs-lab-devflow/blob/feature/codex-cloud-planning/docs/guides/delivery.md) and [the Cloud guide](https://github.com/tkcs-lab/tkcs-lab-devflow/blob/feature/codex-cloud-planning/docs/guides/codex-cloud.md). Record the reviewed commit and locally built wheel hash. For the premerge check use its offline install in a separate private setup copy.
2. Open [Codex](https://chatgpt.com/codex) → Settings → Codex Cloud → Environments → private setup editor. No stable public deep link to this private setup editor was available. Navigate from the signed-in workspace and verify the destination is private. Select the authorized checkout and its base repo. Keep restricted network access. Set up only the dedicated account through the provider settings. Never put credentials into the script, snapshot, issue or chat.
3. Run the recipe in setup, inspect strict check, repeat apply and compare version and resource hashes. Keep existing rehearsal skills untouched by using a clean setup target. Use **Save for future chats** and wait for publication. Merely applying settings to a chat does not save installed tools.
4. Open a new browser task with the saved environment. Confirm the skill appears by name, invoke `$tld-make-plan draft only` with a small request, see a prompt without a manifest, and test the explicit path in another draft. Switch to a second project and verify distinct profile and role selection.
5. On mobile open a fresh task and type `TLD make-plan: draft only` with a request needing clarification. Verify exact questions, an ended turn and no automatic wake. Send a bare resume, then the typed ID answers. Check one continuation, rejection of replay and the separate cancellation case. Record UI, task version, observed tool IDs, completed sender matches and exact report digests without sensitive content. In a separate no-write rehearsal omit one receipt and require draft-only refusal. Reopen the original task and test nonce continuity. Unknown attribution or absent history cannot pass.
6. In the setup copy exercise a second compatible build, rollback and removal. Compare unrelated skills and OpenCode and Claude settings byte-for-byte. Restore the candidate for ma2. Report `ma1-cloud PASS/FAIL/BLOCKED — browser, mobile, discovery, fallback, return, lifecycle, build SHA`. Explicit path success cannot stand in for discovery.

#### 2. ma2-publication — One controlled publication (20–35 minutes)

1. From [the Cloud guide](https://github.com/tkcs-lab/tkcs-lab-devflow/blob/feature/codex-cloud-planning/docs/guides/codex-cloud.md) record the owner-authorized private target, single feature name, task, allowed issue and evidence source. Use an already provisioned pilot satisfying section 3.6. If unavailable mark blocked. Check the target's Settings → Rules → Rulesets, bot-only write binding and native role/tool eligibility before writing. Where actor lists are hidden, provide and check the independent owner audit under 3.2 from private setup before this run. Keep admin credentials outside Cloud.
2. In [a fresh Cloud task](https://chatgpt.com/codex) select that environment and project. Invoke `$tld-make-plan` with the task and explicit full v2 scope. Confirm one tracking issue, the chosen base, independent reports and critique, corrections, validated scopes and command trust. No manual publication overrides.
3. Inspect the returned issue and branch through their observed links. Compare the one plan-only commit and parent to the reviewed SHA and inventory. Verify push actor through the exact GitHub event or audit record and verify issue author, links and ready comment. Confirm there is no implementation PR. If evidence is missing, record partial effects and stop.
4. Report `ma2-publication PASS/FAIL/BLOCKED — repo, issue, ref, base, tip, digest, actor evidence and link`. Keep negative actor and race tests on disposable remotes.

#### 3. ma3-handoffs — Local and Claude routes (45–90 minutes plus execution)

1. In the attended local terminal follow [plan-file approval](https://github.com/tkcs-lab/tkcs-lab-devflow/blob/feature/codex-cloud-planning/docs/guides/opencode-implement.md) against the released controller. Extract branch and plan path from the ma2 URL. Ensure no local feature ref, inspect exact tree, digest, unknown commands and issued challenge. Verify a declined challenge creates no approval. Do not start legacy execution on the pilot branch.
2. Check [native installation](https://github.com/tkcs-lab/tkcs-lab-devflow/blob/feature/codex-cloud-planning/docs/guides/opencode-native-install.md) and all seven [native synchronization gates](https://github.com/tkcs-lab/tkcs-lab-devflow/blob/feature/codex-cloud-planning/docs/guides/opencode-native-run.md#the-synchronization-gate), including probe packs and written authorization and credential decision on [#143](https://github.com/tkcs-lab/tkcs-lab-devflow/issues/143). Check the actually accepted version, configuration and executable hashes, not just main. A changed deployment needs renewed evidence.
3. Before every native run and resume verify clean release checkout including ignored files, exact release SHA, executable and config hashes, and audited explicit PYTHONPATH. Follow native guide risk 6 with PYTHONDONTWRITEBYTECODE=1, a new empty PYTHONPYCACHEPREFIX and python3 -s on the verified interpreter for both entry points. In the accepted controller checkout run `python3 -s adapters/opencode/plan.py --approve-plan --project P --state-dir S --branch B --plan-path PATH` with absolute project and private state directories and the URL's exact B and PATH. Read the displayed commit, manifest, bundle and commands. Type only the fresh `start <slug> <16 hex>` challenge at the terminal. Record the approval ID. Stop on movement and approve the new revision from scratch.
4. Follow [Running a plan](https://github.com/tkcs-lab/tkcs-lab-devflow/blob/feature/codex-cloud-planning/docs/guides/opencode-native-run.md#running-a-plan) with `implement.py --runtime native`, that approval, branch, title, project, state and external native config. Use one worker and no manual scopes. Inspect local-only inference, ledger binding, roles and exact verification results. Keep terminal publication approval and plan-commit lease. A stopped verification is a failure, never an invitation to bypass it.
5. For a separate owner-authorized task, publish another plan through Codex on a distinct branch outside the ma2 experiment. Paste its unchanged URL into Claude `/tld:implement` using [the existing plugin](https://github.com/tkcs-lab/tkcs-lab-devflow/blob/feature/codex-cloud-planning/docs/guides/delivery.md#claude-project-plugins). Confirm URL, revision, review, start and normal verification. Do not reuse the active pilot branch.
6. Report `ma3-handoffs PASS/FAIL/BLOCKED — released contract, accepted native version, approved SHA, verified ledger and Claude URL/result`. Keep challenges and credentials out of evidence.

**Release follow-through.** After a separately authorized [normal release](https://github.com/tkcs-lab/tkcs-lab-devflow/blob/feature/codex-cloud-planning/docs/guides/release.md), select its [exact assets](https://github.com/tkcs-lab/tkcs-lab-devflow/releases), run the pinned online recipe and repeat ma1 with fresh browser and mobile tasks. Recheck release-to-candidate content equivalence. If runtime behavior changed repeat the affected live gates on newly authorized targets. Record release tag and hashes and retain failed rows. Success requires all applicable live rows including the actual GitHub release install.

## 6. Risks and open questions

- **Timer drift.** The architect found three mandatory timer references and the pre-record exception. Test the unchanged automatic path including an ask without Board, a second ask and a dirty record. Stop for unexpected changes outside manual planning.
- **Ownership collision.** Broad OpenCode cleanup could remove another skill. The architect recommended isolated ownership. Refuse the existing rehearsal skill and any foreign or modified path, even if its display name matches.
- **Unsupported consumers.** The architect identified the SysML restriction. Route C1b to Claude. All selected repositories also fail native role eligibility. This plan’s own publication cannot establish pilot eligibility or live adapter acceptance.
- **Partial effects and evidence.** A missing GitHub push event is inconclusive, and issue reads and writes are not an atomic transaction. Use one writer, re-read before and after each effect and freeze on conflicts. A live actor mismatch is an incident to report to the owner, never a successful experiment.
- **Capability drift.** Current Cloud task tools, skill registration, permissions and persistence are empirical. A writable shared directory is not reviewer isolation. No evidence of a universal hook or a verified timer. Re-run real discovery and capability checks after setup changes. Do not claim parity from fixtures.
- **Test isolation.** The test architect flagged the real installer root and an unintended dependency download. Require temporary homes, a local wheel and offline dependency fixture. An inherited system site can miss the test interpreter’s dependency, so copy its actual package and metadata. The guard exception also needs a mutant for reuse of an old ask sequence.
- **Authorization and guard drift.** Test the designated owner independently of collaborator rank, revoke a non-owner admin between reads, and bind the actual final fallback sequence. Keep the viewer query inspectable and PR reads complete. Hidden bypass lists need independent evidence. A takeover warning must suspend without losing state. JSON quoting can hide a scanner flag regression. Inspect both raw and serialized scanner calls. Keep recovery outside read-only checks. Test all named selections across modules.
- **Execution dates.** Check the archive window in section 3.7 before starting. A late start or unexpected delay can require a new plan.
- **Base drift.** Re-read main, the released contract and #144 before publishing or implementing. Stop on incompatible changes and repeat affected design checks. No unresolved product choice is delegated to a worker.

## Implementation manifest

```yaml
plan_slug: codex-cloud-planning
manifest_version: 2
feature_branch: feature/codex-cloud-planning
tracking_issue: 149
spec_change: codex-cloud-planning
sysml_change: codex-cloud-planning
max_parallel: 1
manual_before: []
manual_after:
  - id: ma1-cloud
    title: Check setup, discovery and attended return on browser and mobile
    why: A built wheel alone cannot prove restoration or the owner experience.
  - id: ma2-publication
    title: Qualify one reviewed plan publication
    why: Only a live authorized write proves the remote actor, tree and issue link.
  - id: ma3-handoffs
    title: Verify the released contract, accepted native execution and Claude handoff
    why: Real local approval and consumer behavior require separate owner sessions.
verify_after_merge:
  - .venv/bin/python -m pytest -q -k codex
final_checks:
  - 'tld plan deviations check --file docs/plans/149/deviations.md --plan docs/plans/149/plan.md --all exits 0.'
  - 'CHANGELOG.md contains the Codex changes under ## [Unreleased] and no new version heading.'
  - 'tld ops docs-index check --profile .tld/toolkit.yaml exits 0.'
  - 'tld ops spec validate --profile .tld/toolkit.yaml exits 0 and openspec/changes/codex-cloud-planning is absent.'
  - 'tld ops sysml check --profile .tld/toolkit.yaml and tld ops sysml render --check --profile .tld/toolkit.yaml exit 0 and sysml/changes/codex-cloud-planning is absent.'
  - 'Full profile DoD and final roles pass, protected paths are unchanged and manual checks remain explicit in the PR.'
phases:
  - id: p1a-content
    title: Package the thin skill and restore stack lookup in wheels
    depends_on: []
    complexity: M
    touches:
      - pyproject.toml
      - src/tld/install/source.py
      - src/tld/plan/phases.py
      - adapters/codex/assets/SKILL.md
      - adapters/codex/assets/runtime.md
      - tests/core/test_install_wheel.py
      - tests/core/test_contracts.py
      - tests/core/test_plan_phases.py
      - docs/reference/plan-contract.md
      - CHANGELOG.md
    edit:
      - pyproject.toml
      - src/tld/install/source.py
      - src/tld/plan/phases.py
      - adapters/codex/assets/SKILL.md
      - adapters/codex/assets/runtime.md
      - tests/core/test_install_wheel.py
      - tests/core/test_contracts.py
      - tests/core/test_plan_phases.py
      - docs/reference/plan-contract.md
      - CHANGELOG.md
    read:
      - README.md
      - docs/guides/delivery.md
      - SECURITY.md
      - src/tld/install/assets.py
      - tests/core/test_install_source.py
      - tests/conftest.py
      - .github/workflows/release.yml
      - stacks/python.md
      - adapters/claude/commands/make-plan.md
    verify:
      - run: .venv/bin/python -m pytest -q -k codex_wheel
    brief: |
      Read first: README.md docs/guides/delivery.md SECURITY.md
      1. Follow 3.1 and f107ba2. Add tld.content.codex to explicit package, directory, data and CONTENT maps. Ship two Markdown assets with draft-only capability stop until integration. Do not edit the release workflow.
      2. Resolve phases.STACKS through install.source.content_dir("stacks"), handling missing content conservatively without changing allowed options. Stop status=blocked on any new trust grant.
      3. Use a temporary venv, pip --no-index, the built wheel and a copy of the running interpreter’s yaml package and PyYAML distribution metadata. Stage new assets before tracked-tree tests. Extend test_contracts.py CLI extraction to Codex Markdown without changing Claude-only assertions. Extend test_install_wheel.py and test_plan_phases.py for source and installed parity outside the source tree, including missing guides, denied paths and plugin flags.
      4. Document parity in docs/reference/plan-contract.md and record the fix under Unreleased. Include packaging review and audit.
    acceptance:
      - "test_codex_wheel resolves the installed map, policies and roles and verifies identical permitted and refused command classifications from the wheel and checkout."
  - id: p1b-install
    title: Register one version and recover interrupted upgrades
    depends_on: [p1a-content]
    complexity: M
    touches:
      - src/tld/install/codex.py
      - src/tld/cli.py
      - docs/reference/cli.md
      - CHANGELOG.md
      - tests/core/test_install_codex.py
      - tests/core/test_install_wheel.py
    edit:
      - src/tld/install/codex.py
      - src/tld/cli.py
      - docs/reference/cli.md
      - CHANGELOG.md
      - tests/core/test_install_codex.py
      - tests/core/test_install_wheel.py
    read:
      - README.md
      - docs/guides/delivery.md
      - SECURITY.md
      - src/tld/install/opencode.py
      - src/tld/install/assets.py
      - src/tld/install/tree.py
      - src/tld/install/lock.py
      - src/tld/install/state.py
      - src/tld/install/meta.py
      - tests/core/test_install_source.py
      - tests/core/test_cli_reference.py
      - tests/core/test_install_opencode_cli.py
      - tests/conftest.py
      - .github/workflows/release.yml
      - tests/core/test_plan_phases.py
      - stacks/python.md
      - src/tld/install/source.py
      - adapters/codex/assets/SKILL.md
      - adapters/codex/assets/runtime.md
    verify:
      - run: .venv/bin/python -m pytest -q -k install_codex
    brief: |
      Read first: README.md docs/guides/delivery.md SECURITY.md
      1. Use the packaged assets from p1a and implement the single-skill ownership model of 3.1. Bind the exact venv interpreter path without resolving its final symlink.
      2. Implement install.codex.main(argv=None) and apply, check and remove using the exact receipt, lock, recovery, flags and exit codes in 3.1. Register install codex in cli.COMMANDS. Never edit the release workflow. Stop status=blocked on a required change to other runtime ownership.
      3. Add test_install_codex.py with temp targets, foreign and duplicate entries, symlinks, killed writes, concurrent writers, downgrade, strict drift and modified removal. Extend test_install_wheel.py to run installed commands outside the source tree and compare content bytes.
      4. Add the exact CLI row and flags to docs/reference/cli.md and an Unreleased installation entry in CHANGELOG.md. Run full DoD including applicable packaging audit.
    acceptance:
      - "test_install_codex_lifecycle proves Repeat or roll back, Incomplete or foreign installation and Remove cleanly with unchanged unrelated bytes. The installer implements Core::CodexAssets."
      - "test_install_codex_registered_wheel runs apply, strict check and remove through an installed wheel with no source checkout."
  - id: p2-preflight
    title: Verify setup, project, capabilities and GitHub identity
    depends_on: [p1b-install]
    complexity: M
    touches:
      - src/tld/codex/__init__.py
      - src/tld/codex/preflight.py
      - pyproject.toml
      - src/tld/cli.py
      - docs/reference/cli.md
      - docs/guides/delivery.md
      - CHANGELOG.md
      - tests/adapters/codex/test_codex_preflight.py
      - tests/core/test_install_codex.py
      - tests/core/test_install_wheel.py
    edit:
      - src/tld/codex/__init__.py
      - src/tld/codex/preflight.py
      - pyproject.toml
      - src/tld/cli.py
      - docs/reference/cli.md
      - docs/guides/delivery.md
      - CHANGELOG.md
      - tests/adapters/codex/test_codex_preflight.py
      - tests/core/test_install_codex.py
      - tests/core/test_install_wheel.py
    read:
      - README.md
      - SECURITY.md
      - docs/architecture/hooks.md
      - src/tld/install/codex.py
      - src/tld/install/source.py
      - src/tld/guard/trust.py
      - src/tld/guard/no_merge.py
      - src/tld/ops/repo_admin.py
      - src/tld/profile/resolve.py
      - src/tld/profile/base.py
      - src/tld/roles/dispatch.py
      - deploy/install.sh
      - tests/core/test_install_sh.py
      - tests/core/test_guard_trust.py
      - tests/core/test_install_source.py
      - tests/core/test_cli_reference.py
      - adapters/codex/assets/runtime.md
      - tests/core/test_install_wheel.py
      - tests/requirements.txt
    verify:
      - run: .venv/bin/python -m pytest -q -k codex_preflight
      - run: .venv/bin/python -m pytest -q -k install_codex_recipe
    brief: |
      Read first: README.md SECURITY.md docs/architecture/hooks.md docs/guides/delivery.md
      1. Add tld.codex and its explicit package entry. Implement preflight.main(argv=None), inspect_project and inspect_channels per 3.2 and register codex preflight. Use argv-only bounded calls and the fixed viewer arguments from 3.5. Return redacted observations, never credentials. Stop status=blocked if trusted defaults or channel checks cannot be reproduced.
      2. Write the executable setup block in docs/guides/delivery.md per 3.1 with direct versioned paths, strict verification and rollback. Print the installed fallback path. Keep activation separate from download. No release workflow edits.
      3. Test the extracted recipe with a disposable release mirror fixture via fake download executable, corrupt installer and wheel, interrupted venv, cached corruption and second run. Put recipe tests beside built_wheel in test_install_wheel.py using temporary HOME, CODEX_HOME, release root, pip cache and TMPDIR. Set PIP_NO_INDEX=1 and use a fixture venv shim to copy the running test interpreter’s yaml package and its PyYAML distribution metadata into the temporary interpreter’s purelib. Assert PyYAML 6.0.5 via importlib.metadata and pip check, with no inherited site packages. Use the same offline seeding for the installed wheel tests in p1. No external traffic or real setup writes. Test a broken first install and a damaged active interpreter before invoking install.sh. In test_codex_preflight.py use two real git repositories plus fake provider responses. Assert zero writes for mismatched origin, base, actor, app, hidden writer, missing action or permissions.
      4. Document CLI JSON and exits in docs/reference/cli.md. Add a preflight entry under Unreleased. Include the package-list and CLI reference tests in DoD.
    acceptance:
      - "test_codex_preflight_matrix proves Ambiguous project or unsafe channel and separation of two profiles, including a moved default. Assert no fetch or writes on a missing ref, then pass after separate authorized recovery in the fixture. A WRITE response omitting actors stays draft without current independent proof. Test matching evidence, stale revisions, changed membership and known bypass."
      - "test_install_codex_recipe proves offline idempotence, no outside writes and unchanged active registration after corruption."
  - id: p3-continuation
    title: Persist and consume one bound planning answer
    depends_on: [p2-preflight]
    complexity: M
    touches:
      - src/tld/plan/resume.py
      - src/tld/cli.py
      - docs/reference/cli.md
      - CHANGELOG.md
      - tests/core/test_codex_continuation.py
    edit:
      - src/tld/plan/resume.py
      - src/tld/cli.py
      - docs/reference/cli.md
      - CHANGELOG.md
      - tests/core/test_codex_continuation.py
    read:
      - README.md
      - docs/architecture/design.md
      - src/tld/board/ask.py
      - src/tld/board/inbox.py
      - src/tld/schema/ask.schema.json
      - src/tld/board/client.py
      - src/tld/plan/active.py
      - src/tld/plan/local.py
      - tests/core/test_board_inbox.py
      - tests/core/test_cli_reference.py
      - playbooks/policies/untrusted-text.md
      - src/tld/board/store.py
      - tests/board_helpers.py
    verify:
      - run: .venv/bin/python -m pytest -q -k codex_continuation
    brief: |
      Read first: README.md docs/architecture/design.md docs/reference/cli.md
      1. Implement the neutral checkpoint and plan continuation command of 3.3, steps 2–6. Implement select_answer and format_manual in resume.py. For Board-bound consume, re-read via board.client inside the same lock, never accept caller-supplied Board data. Register via cli.COMMANDS. Require explicit manual planning, a valid ask and typed bindings. Preserve the existing automatic parser. Reject untrusted reply sources and every stale field before transition.
      2. Exercise save/check/consume through the CLI and real temporary state in test_codex_continuation.py. Cover interruption, exclusive consumption, wrong session and every invalid answer class. Stop status=blocked if state can be consumed twice or metadata can redirect a write.
      3. Document syntax, state sensitivity and exits in docs/reference/cli.md. Add the new command under Unreleased without activating it for other runtimes.
    acceptance:
      - "test_codex_checkpoint proves Explicit return and Invalid return including changed base, profile, issue, task, feature, draft and duplicate answers."
      - "test_codex_continuation_issue_recheck runs real consume against a scripted gh with two pages. Revoke admin, edit the answer or change the ask between reads. Reject each without a consumed receipt. A configured owner with write access succeeds once. Reject unrelated write or maintain users, a non-owner admin downgraded between reads, bots and quoted replies."
      - "test_codex_continuation_cancel checks exact cancel plus bound nonce on issue and chat, wrong task, nonce, author, stale or quoted cancel and cancellation over a competing eligible answer. Assert terminal state on reload."
      - "test_codex_checkpoint_race observes one successful transition across competing processes and terminal cancellation after reload."
  - id: p4-manual
    title: Integrate manual wait with Board policy and the Stop guard
    depends_on: [p3-continuation]
    complexity: M
    touches:
      - playbooks/runtime.md
      - playbooks/policies/status-board.md
      - playbooks/make-plan.md
      - src/tld/guard/action.py
      - src/tld/guard/board_gate.py
      - evals/baselines/default.json
      - docs/architecture/hooks.md
      - CHANGELOG.md
      - tests/core/test_hook_board_gate.py
      - tests/core/test_board_record_wording.py
      - tests/core/test_codex_continuation.py
      - tests/mutation/mutants.yaml
    edit:
      - playbooks/runtime.md
      - playbooks/policies/status-board.md
      - playbooks/make-plan.md
      - src/tld/guard/action.py
      - src/tld/guard/board_gate.py
      - evals/baselines/default.json
      - docs/architecture/hooks.md
      - CHANGELOG.md
      - tests/core/test_hook_board_gate.py
      - tests/core/test_board_record_wording.py
      - tests/core/test_codex_continuation.py
      - tests/mutation/mutants.yaml
    read:
      - README.md
      - CONTRIBUTING.md
      - docs/architecture/design.md
      - src/tld/plan/resume.py
      - src/tld/board/inbox.py
      - src/tld/board/ask.py
      - src/tld/guard/_common.py
      - adapters/claude/hooks/claude_adapter.py
      - adapters/claude/skills/runtime/SKILL.md
      - tests/core/test_contracts.py
      - tests/core/test_plan_contract_playbooks.py
      - tests/core/test_evals_baseline.py
      - evals/harness/baseline.py
      - openspec/changes/codex-cloud-planning/specs/repository-guardrails/spec.md
      - tests/board_helpers.py
      - tests/core/test_board_inbox.py
      - src/tld/board/client.py
      - src/tld/board/store.py
      - tests/mutation/run_mutants.py
      - tests/core/test_mutants_file.py
      - evals/adapters/claude/hookcheck.py
    verify:
      - run: .venv/bin/python -m pytest -q -k codex_board
      - run: .venv/bin/python -m pytest -q -k board_record_wording
      - run: .venv/bin/python -m pytest -q -k evals_baseline
    brief: |
      Read first: README.md CONTRIBUTING.md docs/architecture/hooks.md
      1. Apply 3.3 to runtime.md, Board rule 5 and all make-plan timer instructions including pre-record takeover. Keep automatic wording explicitly scoped and all existing default times. No named runtime or tool in neutral prose. Preserve the small prompt and model lines.
      2. Add the optional trusted Settings binding and narrow timer test in board_gate._evaluate_locked. Invoke only after validated readback. Preserve record checks, command parsing and default behavior. Stop status=blocked if any automatic command loses a timer or warning.
      3. Extend test_hook_board_gate.py and test_board_record_wording.py with both paths. Preserve existing assertions for automatic mode. Test actual inbox precedence and cancellation races with the existing local Board fixture and strict continuation checks. In tests/mutation/mutants.yaml map board_gate.py to test_hook_board_gate.py, add BG1 removing sequence equality, and kill it with the non-slow two-ask case. Check the real Stop path, outside the PreToolUse-only hook fixture.
      4. Run the CONTRIBUTING.md validation, dry-run and stub suites before and after the edit. Automatic evaluated tasks have no new declaration and unchanged behavior. Refresh hashes only for that reason, explain it in the commit and run the existing baseline and stub checks. Stop status=blocked on changed automatic results. Update the hooks guide and Unreleased.
    acceptance:
      - "test_codex_board_gate covers On by default, No record written, Record written, Ask without a timer, Fail open, Bound planning checkpoint and No implicit exception including second ask and dirty record. Feed the fallback CLI marker and actual issue comment in order. Only the final sequence passes Stop. A new ask invalidates it. With Board configured a valid takeover checkpoint still yields the one-time missing-record warning."
      - "test_codex_board_cancel_race proves Authenticated decision takes precedence via tests/board_helpers.py running and the real CLI. Cancel after an open read, assert terminal state on reload with no consumption, then race a competing Board answer and consume that answer once. The second-ask test kills BG1."
      - "test_board_record_wording and test_evals_baseline pass with automatic timer requirements intact."
  - id: p5-planning
    title: Map both planning paths and enforce independent reviews
    depends_on: [p4-manual]
    complexity: M
    touches:
      - adapters/codex/assets/SKILL.md
      - adapters/codex/assets/runtime.md
      - src/tld/codex/review.py
      - src/tld/cli.py
      - docs/reference/cli.md
      - docs/architecture/design.md
      - CHANGELOG.md
      - tests/adapters/codex/test_codex_planning.py
      - tests/core/test_contracts.py
    edit:
      - adapters/codex/assets/SKILL.md
      - adapters/codex/assets/runtime.md
      - src/tld/codex/review.py
      - src/tld/cli.py
      - docs/reference/cli.md
      - docs/architecture/design.md
      - CHANGELOG.md
      - tests/adapters/codex/test_codex_planning.py
      - tests/core/test_contracts.py
    read:
      - README.md
      - docs/reference/plan-contract.md
      - adapters/claude/commands/make-plan.md
      - adapters/claude/skills/runtime/SKILL.md
      - adapters/opencode/skills/tld-runtime/SKILL.md
      - playbooks/make-plan.md
      - playbooks/runtime.md
      - playbooks/policies/status-board.md
      - playbooks/policies/roles.md
      - playbooks/policies/profile.md
      - playbooks/policies/untrusted-text.md
      - playbooks/policies/research.md
      - playbooks/policies/protected-changes.md
      - playbooks/policies/docs.md
      - playbooks/policies/pr-steward.md
      - src/tld/codex/preflight.py
      - src/tld/plan/resume.py
      - src/tld/roles/dispatch.py
      - src/tld/plan/manifest.py
      - src/tld/plan/phases.py
      - src/tld/plan/summary.py
      - src/tld/plan/handover.py
      - src/tld/board/inbox.py
      - src/tld/guard/board_gate.py
      - tests/core/test_plan_contract.py
      - tests/core/test_roles_dispatch.py
      - tests/core/test_plan_handover.py
      - src/tld/guard/action.py
      - src/tld/guard/_common.py
    verify:
      - run: .venv/bin/python -m pytest -q -k codex_planning
    brief: |
      Read first: README.md docs/architecture/design.md docs/reference/plan-contract.md
      1. Complete both installed assets per 3.2–3.4. Map all entry forms to the same installed playbook. Explicitly request fresh reviewers. Document unavailable capabilities and manual handling. Implement check_stop(run) in review.py per 3.3, mapping a validated pending or closed receipt into Settings, and call via codex review --run DIR --stop on every manual turn end. Keep all external writes disabled until p6b. Never add a parallel planning procedure.
      2. Implement review.main(argv=None) and verify_run(directory) per 3.4 and register codex review. Validate pinned inputs, assignment, original report provenance, independent critique evidence and known paths. Reuse shared CLI checks and record their exact exits. No execution of plan commands.
      3. Extend test_contracts.py for map references. In test_codex_planning.py drive installed assets and real validators with small, large and feature-dependent fixtures. Mutate the candidate after review and inject a forged report, missing helper and corrected blocker. Stop status=blocked on missing neutral resources or a skipped mandatory gate.
      4. Update docs/reference/cli.md, the adapter boundary in docs/architecture/design.md and Unreleased. Keep native controller and Claude plugin untouched.
    acceptance:
      - "test_codex_entry_paths verifies Adapter::CodexAdapter maps all three entry forms to the installed playbook and Prompt or plan preserves both scope outputs."
      - "test_codex_review_gate covers Incomplete review, wrong point, duplicated report, fresh correction, untrusted answers, absent level and mandatory changes. test_codex_stop covers waiting, consumed, cancelled and a newer ask. Exercise the two-event fallback through Stop with final and intermediate sequence bindings. Exercise check_stop on pre-record takeover, preserve pending state after the real warning with no writes to Board, then check explicit return, authorized first record and clean Stop."
      - "test_codex_validator_failures rejects each failing summary, manifest, scope, command check, change validation and handover scan."
  - id: p6a-effects
    title: Guard planning actions and reconcile issue writes
    depends_on: [p5-planning]
    complexity: M
    touches:
      - src/tld/codex/guards.py
      - src/tld/codex/effects.py
      - tests/adapters/codex/test_codex_effects.py
    edit:
      - src/tld/codex/guards.py
      - src/tld/codex/effects.py
      - tests/adapters/codex/test_codex_effects.py
    read:
      - README.md
      - SECURITY.md
      - docs/architecture/hooks.md
      - playbooks/make-plan.md
      - playbooks/policies/protected-changes.md
      - src/tld/codex/preflight.py
      - src/tld/codex/review.py
      - src/tld/guard/action.py
      - src/tld/guard/_common.py
      - src/tld/guard/plan_gate.py
      - src/tld/guard/board_gate.py
      - src/tld/guard/protect_paths.py
      - src/tld/guard/secret_scan.py
      - src/tld/guard/no_merge.py
      - src/tld/guard/no_force_push.py
      - src/tld/guard/no_git_tag.py
      - src/tld/plan/active.py
      - src/tld/plan/summary.py
      - src/tld/plan/handover.py
      - src/tld/dod/gate.py
      - tests/core/test_plan_active.py
      - tests/core/test_plan_handover.py
    verify:
      - run: .venv/bin/python -m pytest -q -k codex_effects
    brief: |
      Read first: README.md SECURITY.md docs/architecture/hooks.md
      1. Implement guards.guard_action(action, settings) and the operation allowlist from 3.5. Call the existing guards with actual invocation and session, trusted base and content. Stop status=blocked on missing trusted context or an unsupported mandatory action.
      2. Implement effects.start(run), effects.link(run) and the locked operation journal of 3.5. Accept an injected provider for isolated tests. No CLI, live dispatch or skill enablement in this phase.
      3. Exercise real guards with a recording fake provider in test_codex_effects.py. Test hostile issue text, active takeover stop, lost response, changed issue, fallback, small body, idempotent retry, exact actor and attribution. Assert rejected calls never reach the provider. Document internal function contracts in their docstrings. No exposed behavior or release entry yet.
    acceptance:
      - "test_codex_effects verifies start and link reconciliation after interruption and rejects duplicate or conflicting issues."
      - "test_codex_effects_guards proves denied, untrusted and draft calls make zero mutations, including approval, merge, default writes, force, release, tags and protected edits. Pass the exact preflight viewer argv through real guards, reject GraphQL stdin and verify allowed REST payload handling. A synthetic marked credential in REST stdin is rejected with zero provider mutations. In separate raw-field and serialized-body cases record calls through the real scanner and assert the exact input and skip_marked=False for each path."
  - id: p6b-publication
    title: Guard GitHub publication and verify unchanged consumer contracts
    depends_on: [p6a-effects]
    complexity: M
    worker_level: strong
    worker_level_reason: The old-ref check, actor evidence and partial write recovery cross Git and GitHub trust boundaries.
    touches:
      - src/tld/codex/publish.py
      - src/tld/cli.py
      - adapters/codex/assets/runtime.md
      - docs/reference/cli.md
      - docs/reference/plan-contract.md
      - CHANGELOG.md
      - tests/adapters/codex/test_codex_publication.py
      - tests/adapters/opencode/test_plan_contract_approval.py
    edit:
      - src/tld/codex/publish.py
      - src/tld/cli.py
      - adapters/codex/assets/runtime.md
      - docs/reference/cli.md
      - docs/reference/plan-contract.md
      - CHANGELOG.md
      - tests/adapters/codex/test_codex_publication.py
      - tests/adapters/opencode/test_plan_contract_approval.py
    read:
      - README.md
      - SECURITY.md
      - docs/architecture/hooks.md
      - docs/guides/opencode-implement.md
      - docs/guides/opencode-native-run.md
      - src/tld/codex/preflight.py
      - src/tld/codex/review.py
      - src/tld/guard/_common.py
      - src/tld/guard/action.py
      - src/tld/guard/plan_gate.py
      - src/tld/guard/board_gate.py
      - src/tld/guard/protect_paths.py
      - src/tld/guard/secret_scan.py
      - src/tld/guard/no_merge.py
      - src/tld/guard/no_force_push.py
      - src/tld/guard/no_git_tag.py
      - src/tld/plan/active.py
      - src/tld/plan/phases.py
      - src/tld/plan/local.py
      - src/tld/plan/handover.py
      - src/tld/dod/gate.py
      - playbooks/make-plan.md
      - playbooks/policies/protected-changes.md
      - adapters/opencode/plan.py
      - adapters/opencode/implement.py
      - src/tld/workers/native_preflight.py
      - tests/adapters/opencode/plan_contract_support.py
      - tests/adapters/opencode/test_plan_contract_controller.py
      - tests/adapters/opencode/test_plan_contract_publish.py
      - tests/core/test_plan_active.py
      - src/tld/codex/effects.py
      - src/tld/codex/guards.py
      - tests/adapters/codex/test_codex_effects.py
    verify:
      - run: .venv/bin/python -m pytest -q -k codex_publication
      - run: .venv/bin/python -m pytest -q -k codex_plan_file
    brief: |
      Read first: README.md SECURITY.md docs/reference/plan-contract.md docs/guides/opencode-native-run.md
      1. Register codex publish per 3.5. Implement publish.main(argv=None), check_bundle(run) and push(run). Use p6a guards and effects.start/link. Integrate with preflight and review and reject draft runs on every step. Use the fixed existing Git and issue operations and an exact old-ref pre-push check. Fail closed on mandatory hook conflicts.
      2. Enable those steps in the installed map only after integrated checks pass. Persist and reconcile each effect, handle partial publication and pre-start revision, and reverify before ready. Stop status=blocked on any need for authority beyond 3.5 or changes to the implementation controller.
      3. In test_codex_publication.py use a real temporary bare remote with controlled API and actor fixtures. Exercise normal and denied pushes, fallback, competing writers, crash after issue creation, post-push failure, retry of linking, forbidden actions and changed artifacts. Assert remote refs, issues and calls. Extend test_plan_contract_approval.py with the resulting eligible fixture shape, real approval reader and rejected model case.
      4. Update docs/reference/cli.md, docs/reference/plan-contract.md and Unreleased. Preserve all prior consumer assertions and the owner challenge.
    acceptance:
      - "test_codex_publish_once proves Verified publication with one issue, plan-only commit and read-back link, without PR actions."
      - "test_codex_revision_fences proves Revision refused for moved refs, started work, extra, protected, linked or altered content. A clean pre-start revision succeeds. Exercise exact-head paginated PR reads including open and closed implementation PRs on page two and an incomplete response. Each blocks revision before writes."
      - "test_codex_partial_effects proves Unconfirmed publication and no duplicate on retry or privileged channel after denial."
      - "test_codex_plan_file in the OpenCode suite checks the unchanged v2 digest and rejects a model change. Existing approval, lease, native and Claude tests pass."
  - id: p7-retire
    title: Publish the operator guide and retire both design changes
    depends_on: [p6b-publication]
    complexity: M
    touches:
      - README.md
      - AGENTS.md
      - docs/README.md
      - docs/guides/codex-cloud.md
      - docs/architecture.md
      - docs/architecture.svg
      - tests/adapters/codex/test_codex_guide.py
      - openspec/**
      - sysml/**
    edit:
      - README.md
      - AGENTS.md
      - docs/README.md
      - docs/guides/codex-cloud.md
      - docs/architecture.md
      - docs/architecture.svg
      - openspec/specs/repository-guardrails/spec.md
      - openspec/specs/codex-planning/spec.md
      - sysml/model/adapter.sysml
      - sysml/model/core.sysml
      - openspec/changes/codex-cloud-planning/.openspec.yaml
      - openspec/changes/codex-cloud-planning/proposal.md
      - openspec/changes/codex-cloud-planning/specs/codex-planning/spec.md
      - openspec/changes/codex-cloud-planning/specs/repository-guardrails/spec.md
      - sysml/changes/codex-cloud-planning/proposal.md
      - sysml/changes/codex-cloud-planning/base.json
      - sysml/changes/codex-cloud-planning/model/adapter.sysml
      - sysml/changes/codex-cloud-planning/model/core.sysml
      - tests/adapters/codex/test_codex_guide.py
      - openspec/changes/archive/2026-12-22-codex-cloud-planning/.openspec.yaml
      - openspec/changes/archive/2026-12-22-codex-cloud-planning/proposal.md
      - openspec/changes/archive/2026-12-22-codex-cloud-planning/specs/codex-planning/spec.md
      - openspec/changes/archive/2026-12-22-codex-cloud-planning/specs/repository-guardrails/spec.md
      - sysml/changes/archive/2026-12-22-codex-cloud-planning/base.json
      - sysml/changes/archive/2026-12-22-codex-cloud-planning/model/adapter.sysml
      - sysml/changes/archive/2026-12-22-codex-cloud-planning/model/core.sysml
      - sysml/changes/archive/2026-12-22-codex-cloud-planning/proposal.md
      - openspec/changes/archive/2026-12-23-codex-cloud-planning/.openspec.yaml
      - openspec/changes/archive/2026-12-23-codex-cloud-planning/proposal.md
      - openspec/changes/archive/2026-12-23-codex-cloud-planning/specs/codex-planning/spec.md
      - openspec/changes/archive/2026-12-23-codex-cloud-planning/specs/repository-guardrails/spec.md
      - sysml/changes/archive/2026-12-23-codex-cloud-planning/base.json
      - sysml/changes/archive/2026-12-23-codex-cloud-planning/model/adapter.sysml
      - sysml/changes/archive/2026-12-23-codex-cloud-planning/model/core.sysml
      - sysml/changes/archive/2026-12-23-codex-cloud-planning/proposal.md
      - openspec/changes/archive/2026-12-24-codex-cloud-planning/.openspec.yaml
      - openspec/changes/archive/2026-12-24-codex-cloud-planning/proposal.md
      - openspec/changes/archive/2026-12-24-codex-cloud-planning/specs/codex-planning/spec.md
      - openspec/changes/archive/2026-12-24-codex-cloud-planning/specs/repository-guardrails/spec.md
      - sysml/changes/archive/2026-12-24-codex-cloud-planning/base.json
      - sysml/changes/archive/2026-12-24-codex-cloud-planning/model/adapter.sysml
      - sysml/changes/archive/2026-12-24-codex-cloud-planning/model/core.sysml
      - sysml/changes/archive/2026-12-24-codex-cloud-planning/proposal.md
      - openspec/changes/archive/2026-12-25-codex-cloud-planning/.openspec.yaml
      - openspec/changes/archive/2026-12-25-codex-cloud-planning/proposal.md
      - openspec/changes/archive/2026-12-25-codex-cloud-planning/specs/codex-planning/spec.md
      - openspec/changes/archive/2026-12-25-codex-cloud-planning/specs/repository-guardrails/spec.md
      - sysml/changes/archive/2026-12-25-codex-cloud-planning/base.json
      - sysml/changes/archive/2026-12-25-codex-cloud-planning/model/adapter.sysml
      - sysml/changes/archive/2026-12-25-codex-cloud-planning/model/core.sysml
      - sysml/changes/archive/2026-12-25-codex-cloud-planning/proposal.md
      - openspec/changes/archive/2026-12-26-codex-cloud-planning/.openspec.yaml
      - openspec/changes/archive/2026-12-26-codex-cloud-planning/proposal.md
      - openspec/changes/archive/2026-12-26-codex-cloud-planning/specs/codex-planning/spec.md
      - openspec/changes/archive/2026-12-26-codex-cloud-planning/specs/repository-guardrails/spec.md
      - sysml/changes/archive/2026-12-26-codex-cloud-planning/base.json
      - sysml/changes/archive/2026-12-26-codex-cloud-planning/model/adapter.sysml
      - sysml/changes/archive/2026-12-26-codex-cloud-planning/model/core.sysml
      - sysml/changes/archive/2026-12-26-codex-cloud-planning/proposal.md
      - openspec/changes/archive/2026-12-27-codex-cloud-planning/.openspec.yaml
      - openspec/changes/archive/2026-12-27-codex-cloud-planning/proposal.md
      - openspec/changes/archive/2026-12-27-codex-cloud-planning/specs/codex-planning/spec.md
      - openspec/changes/archive/2026-12-27-codex-cloud-planning/specs/repository-guardrails/spec.md
      - sysml/changes/archive/2026-12-27-codex-cloud-planning/base.json
      - sysml/changes/archive/2026-12-27-codex-cloud-planning/model/adapter.sysml
      - sysml/changes/archive/2026-12-27-codex-cloud-planning/model/core.sysml
      - sysml/changes/archive/2026-12-27-codex-cloud-planning/proposal.md
      - openspec/changes/archive/2026-12-28-codex-cloud-planning/.openspec.yaml
      - openspec/changes/archive/2026-12-28-codex-cloud-planning/proposal.md
      - openspec/changes/archive/2026-12-28-codex-cloud-planning/specs/codex-planning/spec.md
      - openspec/changes/archive/2026-12-28-codex-cloud-planning/specs/repository-guardrails/spec.md
      - sysml/changes/archive/2026-12-28-codex-cloud-planning/base.json
      - sysml/changes/archive/2026-12-28-codex-cloud-planning/model/adapter.sysml
      - sysml/changes/archive/2026-12-28-codex-cloud-planning/model/core.sysml
      - sysml/changes/archive/2026-12-28-codex-cloud-planning/proposal.md
      - openspec/changes/archive/2026-12-29-codex-cloud-planning/.openspec.yaml
      - openspec/changes/archive/2026-12-29-codex-cloud-planning/proposal.md
      - openspec/changes/archive/2026-12-29-codex-cloud-planning/specs/codex-planning/spec.md
      - openspec/changes/archive/2026-12-29-codex-cloud-planning/specs/repository-guardrails/spec.md
      - sysml/changes/archive/2026-12-29-codex-cloud-planning/base.json
      - sysml/changes/archive/2026-12-29-codex-cloud-planning/model/adapter.sysml
      - sysml/changes/archive/2026-12-29-codex-cloud-planning/model/core.sysml
      - sysml/changes/archive/2026-12-29-codex-cloud-planning/proposal.md
      - openspec/changes/archive/2026-12-30-codex-cloud-planning/.openspec.yaml
      - openspec/changes/archive/2026-12-30-codex-cloud-planning/proposal.md
      - openspec/changes/archive/2026-12-30-codex-cloud-planning/specs/codex-planning/spec.md
      - openspec/changes/archive/2026-12-30-codex-cloud-planning/specs/repository-guardrails/spec.md
      - sysml/changes/archive/2026-12-30-codex-cloud-planning/base.json
      - sysml/changes/archive/2026-12-30-codex-cloud-planning/model/adapter.sysml
      - sysml/changes/archive/2026-12-30-codex-cloud-planning/model/core.sysml
      - sysml/changes/archive/2026-12-30-codex-cloud-planning/proposal.md
      - openspec/changes/archive/2026-12-31-codex-cloud-planning/.openspec.yaml
      - openspec/changes/archive/2026-12-31-codex-cloud-planning/proposal.md
      - openspec/changes/archive/2026-12-31-codex-cloud-planning/specs/codex-planning/spec.md
      - openspec/changes/archive/2026-12-31-codex-cloud-planning/specs/repository-guardrails/spec.md
      - sysml/changes/archive/2026-12-31-codex-cloud-planning/base.json
      - sysml/changes/archive/2026-12-31-codex-cloud-planning/model/adapter.sysml
      - sysml/changes/archive/2026-12-31-codex-cloud-planning/model/core.sysml
      - sysml/changes/archive/2026-12-31-codex-cloud-planning/proposal.md
      - openspec/changes/archive/2027-01-01-codex-cloud-planning/.openspec.yaml
      - openspec/changes/archive/2027-01-01-codex-cloud-planning/proposal.md
      - openspec/changes/archive/2027-01-01-codex-cloud-planning/specs/codex-planning/spec.md
      - openspec/changes/archive/2027-01-01-codex-cloud-planning/specs/repository-guardrails/spec.md
      - sysml/changes/archive/2027-01-01-codex-cloud-planning/base.json
      - sysml/changes/archive/2027-01-01-codex-cloud-planning/model/adapter.sysml
      - sysml/changes/archive/2027-01-01-codex-cloud-planning/model/core.sysml
      - sysml/changes/archive/2027-01-01-codex-cloud-planning/proposal.md
      - openspec/changes/archive/2027-01-02-codex-cloud-planning/.openspec.yaml
      - openspec/changes/archive/2027-01-02-codex-cloud-planning/proposal.md
      - openspec/changes/archive/2027-01-02-codex-cloud-planning/specs/codex-planning/spec.md
      - openspec/changes/archive/2027-01-02-codex-cloud-planning/specs/repository-guardrails/spec.md
      - sysml/changes/archive/2027-01-02-codex-cloud-planning/base.json
      - sysml/changes/archive/2027-01-02-codex-cloud-planning/model/adapter.sysml
      - sysml/changes/archive/2027-01-02-codex-cloud-planning/model/core.sysml
      - sysml/changes/archive/2027-01-02-codex-cloud-planning/proposal.md
      - openspec/changes/archive/2027-01-03-codex-cloud-planning/.openspec.yaml
      - openspec/changes/archive/2027-01-03-codex-cloud-planning/proposal.md
      - openspec/changes/archive/2027-01-03-codex-cloud-planning/specs/codex-planning/spec.md
      - openspec/changes/archive/2027-01-03-codex-cloud-planning/specs/repository-guardrails/spec.md
      - sysml/changes/archive/2027-01-03-codex-cloud-planning/base.json
      - sysml/changes/archive/2027-01-03-codex-cloud-planning/model/adapter.sysml
      - sysml/changes/archive/2027-01-03-codex-cloud-planning/model/core.sysml
      - sysml/changes/archive/2027-01-03-codex-cloud-planning/proposal.md
      - openspec/changes/archive/2027-01-04-codex-cloud-planning/.openspec.yaml
      - openspec/changes/archive/2027-01-04-codex-cloud-planning/proposal.md
      - openspec/changes/archive/2027-01-04-codex-cloud-planning/specs/codex-planning/spec.md
      - openspec/changes/archive/2027-01-04-codex-cloud-planning/specs/repository-guardrails/spec.md
      - sysml/changes/archive/2027-01-04-codex-cloud-planning/base.json
      - sysml/changes/archive/2027-01-04-codex-cloud-planning/model/adapter.sysml
      - sysml/changes/archive/2027-01-04-codex-cloud-planning/model/core.sysml
      - sysml/changes/archive/2027-01-04-codex-cloud-planning/proposal.md
      - openspec/changes/archive/2027-01-05-codex-cloud-planning/.openspec.yaml
      - openspec/changes/archive/2027-01-05-codex-cloud-planning/proposal.md
      - openspec/changes/archive/2027-01-05-codex-cloud-planning/specs/codex-planning/spec.md
      - openspec/changes/archive/2027-01-05-codex-cloud-planning/specs/repository-guardrails/spec.md
      - sysml/changes/archive/2027-01-05-codex-cloud-planning/base.json
      - sysml/changes/archive/2027-01-05-codex-cloud-planning/model/adapter.sysml
      - sysml/changes/archive/2027-01-05-codex-cloud-planning/model/core.sysml
      - sysml/changes/archive/2027-01-05-codex-cloud-planning/proposal.md
    read:
      - docs/guides/delivery.md
      - docs/guides/opencode-native-install.md
      - docs/guides/opencode-native-run.md
      - docs/guides/opencode-implement.md
      - docs/reference/plan-contract.md
      - docs/reference/cli.md
      - docs/architecture/design.md
      - docs/guides/spec.md
      - docs/guides/sysml.md
      - CHANGELOG.md
      - adapters/codex/assets/SKILL.md
      - adapters/codex/assets/runtime.md
      - playbooks/policies/docs.md
      - src/tld/ops/spec.py
      - src/tld/ops/sysml.py
      - src/tld/ops/docs_index.py
      - tests/core/test_install_runbook.py
    verify:
      - run: .venv/bin/python -m pytest -q -k codex_guide
      - run: .venv/bin/python cli/tld ops spec validate
      - run: .venv/bin/python cli/tld ops sysml check
      - run: .venv/bin/python cli/tld ops sysml render --check
      - run: .venv/bin/python cli/tld ops docs-index check
    brief: |
      Read first: README.md docs/guides/delivery.md docs/guides/spec.md docs/guides/sysml.md
      1. Reconcile openspec/changes/codex-cloud-planning/ with the orchestrator's deviations. Follow 3.7 for both archives. In a private replica with cached base and TZ=UTC run each archive and import only the listed delta after checking it against edit. Stop status=blocked before import on other dates or output. Run git diff --quiet $(git merge-base HEAD origin/main) origin/main -- openspec/specs and stop status=blocked on change. Run tld ops spec archive --profile .tld/toolkit.yaml codex-cloud-planning then tld ops spec validate --profile .tld/toolkit.yaml. Require grep -rn "TBD" openspec/specs to print nothing. Commit the moved change and updated specs.
      2. Reconcile sysml/changes/codex-cloud-planning/ with deviations. Run tld ops sysml archive --profile .tld/toolkit.yaml codex-cloud-planning. On changed since stop status=blocked and name the file. Require tld ops sysml check --profile .tld/toolkit.yaml and tld ops sysml render --check --profile .tld/toolkit.yaml. Commit the moved change, model and generated docs. Regenerate merge conflicts via tld ops sysml render --profile .tld/toolkit.yaml only. Account for dated outputs per 3.7.
      3. Add docs/guides/codex-cloud.md using sections 3 and 5, link to the single maintained recipe, and add exactly "- [guides/codex-cloud.md](guides/codex-cloud.md) - Install, invoke and qualify attended Codex Cloud planning." under Guides in docs/README.md. Update README.md and the AGENTS.md layout within 60 lines. Report docs-changed: added docs/guides/codex-cloud.md. Never index the plan.
      4. Add test_codex_guide.py for installed syntax, evidence rows and fallback. Add test_codex_archive_complete checking both open directories are absent, exactly one archive per tool matches its four original files, all eight dated paths are in the approved edit list, no TBD remains in specs and both model definitions exist in rendered output. Inspect legacy archive dates by slug, never assume today. Check prior Unreleased entries and run tld ops docs-index check --profile .tld/toolkit.yaml to zero errors. Stop status=blocked for an unexpected archive path or missing guide link.
    acceptance:
      - "test_codex_guide checks every documented invocation, release versus candidate evidence, owner steps and explicit unsupported routes."
      - "test_codex_archive_complete verifies both archived changes and the generated model. Profile spec and model validation, render and docs-index checks exit 0."
```
