# OpenCode adapter contract

Session 01 supports attended inspection and planning through the Linux launcher in
[`adapters/opencode/`](../../adapters/opencode/). The Python core, profile resolution, and neutral playbooks
remain the shared interfaces. The Claude plugin keeps its own runtime mapping, packaging, and hooks. This
adapter is distributed through the toolkit checkout. The core wheel and Claude installer remain separate.
Session 02 adds a separate attended Build quick controller. Phase 3 adds attended full-plan approval.
Phase 4 adds the local worker controller and its pinned non-interactive adapter. Run installation and profile
validation from the original checkout outside OpenCode.

A reassessment for native OpenCode 2.5.1 sessions and worktrees is proposed in [opencode-native.md](opencode-native.md); this document describes the pinned 1.19.6 adapter that exists today.

## Release and lifecycle

The exact supported CLI release is **1.19.6**. The contract targets the native terminal interface with the v1
`agent`, `permission`, and `provider` configuration accepted by that binary. OpenCode also ships parallel v2
surfaces. Its v2 configuration compatibility conversion and event types differ from the v1 plugin and session
interfaces. The read-only launcher has no plugin dependency. Quick uses only the pinned v1 pre-action and
post-action plugin events. The version check accepts
exactly `1.19.6`, including neither another v1 release nor a `2.x` CLI. Changing the pin requires rechecking
actual config resolution, permissions, and provider requests.

1. Start the session through the launcher. It selects the native **Plan** agent. Inspect the repository with
   the built-in read and search tools and propose a plan in chat. Ask the attending operator directly for
   decisions. Native plan-file storage is disabled by the adapter's final `edit: deny` rule. This includes
   both the `.opencode/plans/*.md` exception and the runtime-data plan directory.
2. The operator can switch the active primary agent with the native agent selector (Tab by default). **Build**
   is available for inspection with the same permission policy. The switch records neither repository approval
   nor permission to implement. The experimental `plan_exit` tool is excluded, and there is no assumption of
   a corresponding CLI event. Full-plan approval uses the separate attended planning controller.
3. A step requiring implementation, a worker, a required role report, or a remote mutation stops here. The
   operator can take the proposed plan to an implementation runtime where the applicable gates are enforced.

The allowlist covers Read, Glob, Grep, the attended Question tool, and the `tld-runtime` skill. The skill links
back to the neutral playbooks and roles. The launcher exposes the shared policies and checklists by reference
from the toolkit checkout. Shell, edit/write/patch, task delegation, remote tools, sharing, plugins and language
servers are disabled in this launch path. These are native tool permissions, with the operator and GitHub
rulesets still responsible for repository policy. The launcher creates an isolated temporary OpenCode home,
discards inherited configuration and credentials, ignores project config and external skill discovery, and
refuses system-managed OpenCode settings because they load after the inline contract. It opens a temporary
snapshot of regular files from Git `HEAD`, excluding symlinks, Git metadata and `.env` files. This keeps native
project bookkeeping away from the original checkout and prevents checkout symlinks from reaching files outside
it. The session, snapshot and history are discarded on exit. Direct `opencode` invocation uses the operator's
regular setup.

Inference goes through a temporary loopback relay with a private per-launch route to the single configured
Bifrost chat endpoint. It rejects browser-origin requests and upstream redirects while passing the streaming
response through. Bifrost's own upstream routing remains the gateway operator's responsibility.

Upstream references are the [pinned agents docs](https://github.com/anomalyco/opencode/blob/v1.19.6/packages/web/src/content/docs/agents.mdx),
[permission docs](https://github.com/anomalyco/opencode/blob/v1.19.6/packages/web/src/content/docs/permissions.mdx),
[config precedence](https://github.com/anomalyco/opencode/blob/v1.19.6/packages/web/src/content/docs/config.mdx),
[tool registry](https://github.com/anomalyco/opencode/blob/v1.19.6/packages/opencode/src/tool/registry.ts), and
[v2 compatibility loader](https://github.com/anomalyco/opencode/blob/v1.19.6/packages/opencode/src/config/v2-compat.ts).

## Compatibility matrix

Native is a pinned OpenCode feature. Mapped is an attended or optional fallback with its limits below.
Deferred needs follow-up enforcement and tests. Unsupported is outside this launch path. A playbook step that
requires a contract the mapping cannot supply must report the block.

| OpenCode capability or tld action | Status | Runtime behavior |
| --- | --- | --- |
| Plan and Build selection | Native | The inspection launcher keeps both read-only. The full-plan controller selects Plan with one submission path. Quick selects Build for scoped edits. |
| Repository inspection | Native | Read and search are available through the tool policy. |
| `ask_human` | Mapped | Native Question for design decisions and Quick's scope and finish decisions. Full-plan approval uses the controller terminal. Central-board asks stop. |
| `notify_human` | Mapped | Current attended reply only. No background delivery. |
| `environment_name` | Mapped | The optional name is unavailable. |
| `read_usage` | Mapped | Account-wide utilization is unavailable. |
| `start_worker` | Mapped | The local controller starts a pinned process on a fresh snapshot at a Git commit. All ref operations remain with the controller. |
| `read_worker` | Mapped | The worker handle exposes typed events and the checked result. |
| `message_worker` | Unsupported | Local callers use lifecycle events and start a fresh invocation for another brief. |
| `stop_worker` | Mapped | A handle cancels the supervised sandbox invocation. |
| `wait_for_workers` | Mapped | The local controller waits on its handles. |
| `check_in` | Deferred | Re-entry after controller exit and implementation scheduling are outside the current layer. |
| `run_role` | Mapped | Local roles use fresh execution and the shared role gate. Edit mode requires an explicit path scope. Unsupported required roles block. |
| `run_helper` | Mapped | The local controller starts a fresh read-only context. |
| `schedule_wakeup` | Deferred | No timer or re-entry driver. |
| `watch_command` | Deferred | No shell execution, background watcher or exit callback. |
| `github.issue_read` | Mapped | Quick reads an explicitly named open issue after checking its author. |
| `github.issue_create` | Mapped | The controller can create one tracking issue after native approval. |
| `github.issue_update` | Unsupported | Operator handoff. |
| `github.issue_comment` | Unsupported | Operator handoff. |
| `github.issue_search` | Unsupported | Operator handoff. |
| `github.pr_list` | Unsupported | Operator handoff. |
| `github.pr_read` | Mapped | Quick reads its PR to verify the reported head and open state. |
| `github.pr_create` | Mapped | Only the controller can open the run's one verified PR. |
| `github.pr_update` | Mapped | The controller requests the configured code owners' review. |
| `github.pr_update_branch` | Unsupported | Operator handoff. |
| `github.pr_subscribe` | Unsupported | No PR event subscription. |
| `github.branch_create` | Mapped | The controller creates one local feature ref, then pushes the exact verified commit. |
| `github.file_put` | Unsupported | Operator handoff. |
| `github.branch_list` | Unsupported | Operator handoff. |
| `github.workflow_dispatch` | Unsupported | Operator handoff. |
| `github.workflow_runs` | Unsupported | Operator handoff. |
| `github.workflow_run` | Unsupported | Operator handoff. |
| `github.job_logs` | Unsupported | Operator handoff. |
| `github.commit_checks` | Mapped | The controller reads check runs and commit statuses for the exact published head. |
| `github.collaborator_permission` | Mapped | The controller checks the tracking issue author's permission. |
| `github.attach_repo` | Unsupported | Operator handoff. |
| `identity` | Mapped | The controller verifies the trusted profile's scoped write account. OpenCode has no GitHub credentials. |
| `show_human` | Unsupported | The operator receives text in the terminal. |
| `secrets_help` | Unsupported | This profile takes no credential inputs. |

## Quick authority and lifecycle

The controller is an attended implementation of [the local quick playbook](../../playbooks/local-quick.md).
It compares the advertised origin default branch with the profile at that exact commit, resolves the cached
pinned base and fixes the approved path list before launch. The worker sees a disposable archive. The controller
owns the original checkout, the Git object store for publication, the status file and the scoped GitHub identity.

The primary session must complete the controller's exact native scope question. The bridge pairs the before and
after events using the runtime's session and call IDs and checks the structured answer. Approval binds the
repository, base SHA, feature branch, tracking issue, session, expiry and exact file paths. The authorization is
held in the controller and closes on Finish, Stop or expiry. The answer to a different question, prose in a
prompt, a branch switch and a child session confer no authority. The controller requires a clean runtime exit
after the native Finish decision before importing any content for publication.

The central board and Claude gates keep their existing behavior. Quick uses a private, per-run local status file
from preflight through CI. It refuses to run with central board environment variables set. It uses no shared
session marker, plan marker, DoD exemption or board bypass. The controller checks the complete proposed diff,
runs fast verification and DoD, and requires fresh reports from the applicable roles. It allows one in-scope fix
round. Unsupported required roles, policy rows or verification failures block publication.

### Pinned event coverage

| Surface | Handling |
| --- | --- |
| Native `write` and `edit` | Before-hook maps the absolute path and proposed text to a neutral write. Direct edits require the scoped grant. Full file content is rescanned before import, including text assembled by multiple edits. |
| Native `bash` | Before-hook maps a Bash event, if presented, to a neutral shell action. Native policy disables Bash for quick. The grant never authorizes shell effects. |
| Native `apply_patch`, custom tools, MCP and task | Patch and unexpected tool names fail closed. Native task delegation and remote tools are disabled. New runtime tools require explicit review before enablement. |
| Native `question` | Before-hook pairs the exact approval and Finish prompts with successful after-hook replies. Missing, rejected, stale or mismatched approval leaves the run unpublishable. Other questions after approval can inform the session. |
| Git and GitHub | Available only to the controller. It applies the neutral Git and GitHub shell guards and uses fixed request shapes for tracking, feature push, PR creation, review requests and status reads. Workers have no GitHub tools. |
| Plugin error or missing hook | A malformed event, non-allow verdict, transport failure or timeout aborts the tool when the plugin is active. OpenCode can proceed without a plugin that failed to load. Absent paired native decisions, the controller refuses all publication. |

The hooks see named tool actions. They cannot mediate TUI shell and command-template shell routes, runtime
internals, side effects of verifiers or subprocesses, or another process that shares the worker's privileges.
The config disables the interactive shell, formatter, LSP, task delegation and external tools. Verification
commands run in a separate sandbox on a disposable copy. The controller imports only checked text at approved
paths. OS isolation protects the machine and other files, and GitHub protects repository state.

## Attended full-plan approval

The [planning controller](../../adapters/opencode/plan.py) resolves the canonical origin's live default branch
and commit, then reads the resolved profile at that SHA, including its cached pinned base. It gives native Plan
an archive of that commit, a fresh runtime home and the same loopback model relay as Quick. It starts with
the operator's request, intended branch and classification of spec and architecture impact. The planner uses
native Question for design decisions. Native edit permission allows one JSON handoff file under the disposable
runtime home. The snapshot is mounted read-only. The runner isolates the process and supplies a separate PTY.
Plan receives no GitHub credentials, Git metadata, approval state, or approval transport.

After the sandbox terminates, the controller accepts one bounded UTF-8 JSON submission containing
`plan` (Markdown), `files` (repo-relative file-to-text map for change artifacts) and `sysml_remove` (a list
of model-relative files to delete). Duplicate JSON and YAML keys, YAML aliases, unsafe text, path traversal
and unexpected artifact paths block approval. The controller applies the existing manifest and Summary
validators and the shared scope matcher. It checks dependency and phase fences, scope shape and protected paths,
branch naming, phase sizing fields, acceptance item types, and manual step fields. The trusted classifications
determine which change declarations and artifacts must be present. The controller validates OpenSpec with the
profile-pinned release in an offline verifier sandbox and composes and checks SysML with TLD's model validator.
It generates the SysML base record and includes it in the candidate reviewed by the operator.

Required planning roles come from the trusted profile. Multi-phase plans also get an architect review when
enabled. Fresh read-only sessions review the checked candidate and the controller checks their report lines.
Reviewers and the operator assess the work estimates, mechanical acceptance, whether the proposed scopes cover
the design, whether the impact classifications are correct, and whether the manual instructions can be followed.
The controller displays all reviewed files and reports before issuing a terminal challenge. An invalid or
rejected attempt can restart Plan with diagnostics or operator feedback. A revision always goes through
validation, review and a new challenge. Quick's native scope question and grant remain confined to Quick's
bounded edits. A native agent change, a model reply, a worker report or text in a repository is data for the
controller and carries no implementation authorization.

### Approved-plan contract for Phases 4 and 5

The trusted controller calls `load_approved(project, state_root, approval_id, intended_branch)` immediately
before starting implementation. Its version 1 return value contains the approval ID, decision, operator UID,
approval timestamp, destination plan path, checked planning-role reports, and the complete candidate. The
binding contains the canonical origin URL, controller checkout root, default branch, base commit, resolved
profile SHA-256, feature branch and impact classifications. The candidate digest covers the plan text, all
artifact paths and text, and model removals. Digests use sorted-key compact UTF-8 JSON. The private controller
store signs the entire record with HMAC-SHA-256 and writes the envelope atomically. Both the key and records
stay outside all sandboxes. A copied record only has authority in the store that can authenticate it and the
bound checkout. The trust boundary includes the operator account, trusted checkout, reviewed toolkit,
administrator's sandbox, and controller host. Access to the signing key confers controller authority.

Loading fails closed on missing, fabricated, modified or expired evidence, a different intended branch,
an unavailable remote or trusted profile, or any mismatch with the currently advertised default branch and
base SHA. Approval expires 24 hours after the decision. While the advertised base or resolved profile differs from the
recorded pin, the controller requires a fresh plan and approval even if planned paths are unaffected. The
comparison uses current state. If the remote restores the exact original pin, the unchanged record can pass
again until it expires. A change to plan or artifact contents requires approval of a new record. The controller must consume the returned candidate
verbatim and verify the corresponding Git blobs whenever it uses a materialized copy.

This section describes the version 1 record. A plan-file approval (record version 2) starts from a child of the plan commit with the same tree and needs the remote branch to equal the plan commit; see [the plan contract](../reference/plan-contract.md#plan-file-approval-and-the-start-from-the-plan-commit).

## Local worker execution

The [local execution guide](../guides/opencode-workers.md) describes the Phase 4 APIs and runner contract.
`open_phase` authenticates the Phase 3 record, independently checks the selected concrete paths, and
compare-and-creates the intended local branch at a controller commit containing the approved bundle. Its
parent is the approved base. The controller checks the materialized blobs against the approval before
creating the ref. Existing branches stop, as do dependencies and manual-before steps requiring evidence.

The core executes a bounded set of concurrent workers. Each sees a new snapshot at the selected commit
with its own runtime home. The adapter runs pinned `opencode run --format json` with the approved level's
local model and a single-model relay. The OS runner enforces isolation, including read-only review and helper
contexts. The controller interprets the event stream and process state, compares the disposable tree, and
creates candidate Git commits from checked bytes using a temporary index. Worker output supplies no
approval or completion status. Required role reports are checked against the assigned role and point.
Verification runs on independent offline copies and records command exit evidence tied to the candidate SHA.

## Deterministic implementation

The [local implementation controller](../guides/opencode-implement.md) authenticates the planning
approval and verifies the materialized Git blobs. TLD core owns the dependency scheduler, phase
states, local ledger, Git integration, final gates and publication state machine. The OpenCode
adapter provides the existing local runtime, attended confirmations and a guarded GitHub transport.

A wave is selected in manifest order from phases with integrated prerequisites. Explicit read/write
overlap and path-prefix conflicts prevent concurrency. A human-gated phase runs by itself. Each
worker gets the wave base and validated literal paths. The controller applies applicable roles and
fast checks before integrating in manifest order. A proposal can advance from an older wave base
only when the controller can replay the same bytes and modes over untouched inputs. The integration
candidate passes fast and approved post-integration checks before compare-and-swap updates the feature
ref. The controller retains failed proposals and retries once from the latest integrated head.

The controller owns retirement, the deviations file, final verification, role dispatch and the
publication summary. The worker's final review response supplies a structured qualitative verdict
and findings. One repair round can address findings assigned to explicit authorized paths, after
which final gates rerun. Required-role findings without a supported disposition stop for human
triage. The operator confirms applicable manual evidence and authorizes publication for the final SHA.

The private ledger and approval store are trusted host state. The detached integration worktree holds
Git metadata. The runtime sees neither of those, the feature checkout, credentials nor other worker
state. The controller publishes only a guarded non-force update of the final feature ref. It creates
one PR, records uncertain writes before sending them and checks the exact head on every CI observation.
It only requests review from trusted human accounts and relies on GitHub rulesets to enforce landing.

The next phase should use the existing approval binding and execution ledger when integrating new
entry points. Keep worker execution, Git import and human gates in core and runtime bridges in adapters.
Before broadening support for project steward, board, post-publication repairs or richer role evidence,
specify and test how each requirement is enforced. Use the fake GitHub seam for deterministic tests
and keep host isolation and live repository checks separate.

Keep the pinned tests for inspection, Quick and Plan when extending the adapter. Before enabling the local
controllers, run the disposable-repository checks in the [Quick guide](../guides/opencode-quick.md) and
the isolation checks in the [Plan guide](../guides/opencode.md#attended-full-planning).
