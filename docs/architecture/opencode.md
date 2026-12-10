# OpenCode adapter contract

Session 01 supports attended inspection and planning through the Linux launcher in
[`adapters/opencode/`](../../adapters/opencode/). The Python core, profile resolution, and neutral playbooks
remain the shared interfaces. The Claude plugin keeps its own runtime mapping, packaging, and hooks. This
adapter is distributed through the toolkit checkout. The core wheel and Claude installer remain separate.
Run tld commands, including profile validation, from the original checkout outside OpenCode.

## Release and lifecycle

The exact supported CLI release is **1.19.6**. The contract targets the native terminal interface with the v1
`agent`, `permission`, and `provider` configuration accepted by that binary. OpenCode also ships parallel v2
surfaces. Its v2 configuration compatibility conversion and event types differ from the v1 plugin and session
interfaces. This adapter makes no SDK, plugin, event-stream, or hook dependency. The version check accepts
exactly `1.19.6`, including neither another v1 release nor a `2.x` CLI. Changing the pin requires rechecking
actual config resolution, permissions, and provider requests.

1. Start the session through the launcher. It selects the native **Plan** agent. Inspect the repository with
   the built-in read and search tools and propose a plan in chat. Ask the attending operator directly for
   decisions. Native plan-file storage is disabled by the adapter's final `edit: deny` rule. This includes
   both the `.opencode/plans/*.md` exception and the runtime-data plan directory.
2. The operator can switch the active primary agent with the native agent selector (Tab by default). **Build**
   is available for inspection with the same permission policy. The switch records neither repository approval
   nor permission to implement. The experimental `plan_exit` tool is excluded, and there is no assumption of
   a corresponding CLI event. Record and approve implementation through the repository's existing process.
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

| OpenCode capability or tld action | Status | Session 01 behavior |
| --- | --- | --- |
| Plan and Build selection | Native | Operator selects the primary agent. Both remain read-only for implementation. |
| Repository inspection | Native | Read and search are available through the tool policy. |
| `ask_human` | Mapped | Native Question or chat for the attending operator. Steps that require a board ask, durable answers or an authenticated owner stop. |
| `notify_human` | Mapped | Current attended reply only. No background delivery. |
| `environment_name` | Mapped | The optional name is unavailable. |
| `read_usage` | Mapped | Account-wide utilization is unavailable. |
| `start_worker` | Deferred | Native subtasks lack the fresh-checkout, branch and completion contract. |
| `read_worker` | Deferred | Requires the worker implementation. |
| `message_worker` | Deferred | Requires worker identity and doorbell handling. |
| `stop_worker` | Deferred | Requires the worker implementation. |
| `wait_for_workers` | Deferred | Requires wake, timer and worker lifecycle tests. |
| `check_in` | Deferred | Requires wake, timer and worker lifecycle tests. |
| `run_role` | Deferred | Shared cards are references. A required role needs a fresh review context and a verified report. |
| `run_helper` | Deferred | A read-only fresh context is not dispatched. |
| `schedule_wakeup` | Deferred | No timer or re-entry driver. |
| `watch_command` | Deferred | No shell execution, background watcher or exit callback. |
| `github.issue_read` | Unsupported | Operator handoff. |
| `github.issue_create` | Unsupported | Operator handoff. |
| `github.issue_update` | Unsupported | Operator handoff. |
| `github.issue_comment` | Unsupported | Operator handoff. |
| `github.issue_search` | Unsupported | Operator handoff. |
| `github.pr_list` | Unsupported | Operator handoff. |
| `github.pr_read` | Unsupported | Operator handoff. |
| `github.pr_create` | Unsupported | Operator handoff. |
| `github.pr_update` | Unsupported | Operator handoff. |
| `github.pr_update_branch` | Unsupported | Operator handoff. |
| `github.pr_subscribe` | Unsupported | No PR event subscription. |
| `github.branch_create` | Unsupported | Operator handoff. |
| `github.file_put` | Unsupported | Operator handoff. |
| `github.branch_list` | Unsupported | Operator handoff. |
| `github.workflow_dispatch` | Unsupported | Operator handoff. |
| `github.workflow_runs` | Unsupported | Operator handoff. |
| `github.workflow_run` | Unsupported | Operator handoff. |
| `github.job_logs` | Unsupported | Operator handoff. |
| `github.commit_checks` | Unsupported | Operator handoff. |
| `github.collaborator_permission` | Unsupported | Operator handoff. |
| `github.attach_repo` | Unsupported | Operator handoff. |
| `identity` | Unsupported | There is no authenticated GitHub identity. |
| `show_human` | Unsupported | The operator receives text in the terminal. |
| `secrets_help` | Unsupported | This profile takes no credential inputs. |

## Session 02 handover

Start with the exact installed configuration, version check, and effective-permission and local-gateway tests
in `tests/adapters/opencode/`. Keep the read-only tests when adding enforcement. Verify v1 or v2 interception
and approval semantics against a pin before using them. Define what authorizes a transition to implementation
and how it stays bound to the repository, branch and approved plan. Exercise denied paths, role and worker
lifecycle, GitHub gates, and failure handling on disposable repositories before exposing enforced quick or
implement commands. Follow the [installation guide](../guides/opencode.md) for reproducible checks and their scope.
