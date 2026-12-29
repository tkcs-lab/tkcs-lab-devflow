# Run an approved plan locally

Use this route after [attended Plan approval](opencode.md#attended-full-planning) or a `plan.py --approve-plan` approval of a Claude plan. The reviewed toolkit,
controller checkout, state directory and administrator-provisioned runner must be separate as described in
the [worker guide](opencode-workers.md). Resolve and cache the trusted profile and its base before starting.
Use the profile's scoped write identity with GitHub CLI and configure human reviewers through
`git.codeowners` or `git.owner_login`. Configure Git's author and committer identity in the trusted checkout.
Keep the pinned runtime and model route from the worker guide. Provide the preinstalled, profile-pinned
OpenSpec package when the plan declares a specification change. A delta that adds a capability
needs an explicit Purpose, which OpenSpec carries into the generated specification during archive.

A native runtime also exists: it runs the same approved plan on the persistent OpenCode server with the local model, in linked worktrees, inside the container. Its operator guide is [opencode-native-run.md](opencode-native-run.md); the command shape is `implement.py --runtime native --native-config FILE --approval ID --branch B --title T` (add `--resume` to continue an interrupted run). Without `--runtime` this guide applies unchanged.

Approve a Claude plan that is pushed on its feature branch, then run it from that plan commit:

```sh
python3 /path/to/toolkit/adapters/opencode/plan.py --approve-plan \
  --project /path/to/project --state-dir /private/tld-state \
  --branch feature/approved-branch --plan-path docs/plans/<n>/plan.md
```

Type the displayed `start <slug> <16 hex>` challenge to approve. It confirms every listed unknown verification command, so read each one and press Enter to stop if any is unexpected. Then run `implement.py --approval ID`
without `--scopes`: the controller derives each phase's literal `edit` and `read` scopes with the rules of
`tld plan scopes` (see the [plan contract](../reference/plan-contract.md)). It also adds the approved plan,
must-read files and configured docs index to every worker's reads. The controller runs spec and model
retirement itself, so the retirement phase can have an empty `edit` list. Phases serialize when their
explicit read and write paths overlap; record required dependencies in the plan anyway. Phase `verify`
commands run in the offline runner, so one that needs the network or tools the runner lacks fails there.
The local feature branch must not exist in the controller checkout.

For a version 1 plan whose `touches` hold globs, scopes cannot be derived. Pass `--scopes FILE`, a JSON
file outside the checkout and controller state, as the override (also valid for a Plan-session approval).
Use `edit` for explicitly authorized paths, including new files, and `read` for committed context. An edit
scope must fit the manifest's `touches` entries. Include archive destinations and generated architecture
docs in the manifest's retirement scope.

```json
{
  "behavior": {"edit": ["src/service.py"], "read": ["tests/test_service.py"]},
  "tests": {"edit": ["tests/test_service.py"], "read": ["src/service.py"]},
  "retirement": {"edit": [], "read": []}
}
```

```sh
python3 /path/to/toolkit/adapters/opencode/implement.py \
  --project /path/to/project --state-dir /private/tld-state \
  --approval APPROVAL_ID --branch feature/approved-branch \
  --sandbox /path/to/runner \
  --model-config /private/models.json --title 'Implement the approved workflow'
```

If the trusted base has a PR template, fill in its additional sections in a local Markdown file and
pass `--pr-template-notes`. The controller generates the Summary and approval-bound sections. Check
the complete body at the publication prompt.

Use `--openspec-package /path/to/@fission-ai/openspec` for a spec change. The runner must expose trusted Node
and the package read-only and support the Phase 4 offline verifier. The profile's verification commands
must run offline with preinstalled dependencies. Workers and verifiers receive Git snapshots without Git
metadata. Verification commands that need Git history, network access or other host capabilities require a
supported alternative under the trusted profile or a separate workflow.

The terminal asks for each manual-before item, any verification commands outside the trusted command
allowlist, human phase approvals, applicable DoD judgement and publication of the exact final commit.
Inspect the Git diff for the displayed commit when confirming a phase. For DoD judgement, check every
displayed manual or conditional item and confirm only after obtaining the required evidence. The controller
records this as human confirmation. OpenSpec, SysML, automated verification and role results have separate
evidence. The final review assesses the integrated diff and the plan's qualitative checks.

During implementation the controller uses local phase branches and one private detached plumbing
worktree. Only the final verified feature branch can leave the host. The private
`implement-APPROVAL_ID/ledger.json` holds worker IDs, diagnostics, commits, verification, approvals, findings
and attempted remote actions. Use `git show COMMIT` and the ledger to inspect proposals and review results.
Failed, unintegrated proposal refs stay available locally. A phase has one retry, and the final review has
one scoped repair round. A runner failure or a verification time limit stops the run with no retry, on this route
too (its default limit is 300 seconds). When recovery is exhausted or a phase run is interrupted, inspect the ledger and
retained Git refs before obtaining a fresh approval for another run. A ref or worktree that has been
modified outside the controller requires manual inspection.

If publication was interrupted before the PR was recorded, repeat the command with the same project,
state, approval and branch using `--resume-publication`. This still requires a current plan approval. An
ambiguous PR creation can be reconciled if GitHub already has the exact PR. When GitHub has no matching PR,
inspect the remote result before any manual recovery. After a PR has been recorded, use `--resume-ci` to
continue observing that exact head. The default CI wait comes from `ci.time_budget_minutes`. Use
`--ci-wait SECONDS` for a shorter observation. Pending, absent or failed CI is reported in the ledger and
requires follow-up. Red CI stays on the same PR for human triage. The controller requests human review once
and never approves, merges or enables auto-merge.

## Supported boundary

The route stops for a configured central board or project steward, a required role without a local
execution contract, a phase screenshot command, per-phase remote dispatch, or a required-role finding
that needs human disposition. A protected edit requires its own authorized workflow. The controller also
stops on an invalid, expired or changed approval before publishing. OpenSpec uses its archive date on the
host. Use the approved retirement scope to cover that destination. SysML uses the approval's UTC date.
Local verification and CI observations do not replace GitHub rulesets or required human approval.

## Verification

The end-to-end harness uses real Git and offline fixture commands with fake workers and GitHub. It covers
parallel and dependent phases, a failed check and retry, scope rejection, role and final gates, repair,
cleanup, exactly one PR and exact-head CI recovery. It invokes no model.

```sh
python -m pytest tests/adapters/opencode/test_implement.py tests/core/test_local_workers.py -q
```

Before live use, perform the [host isolation checks](opencode-workers.md#verification-on-the-target-host).
Verify the installed model route, runner limits, preinstalled dependencies, repository rules and scope of
the GitHub identity on a disposable repository. Exercise real push, PR, review and CI with the scoped
identity there before using it on a live project.
