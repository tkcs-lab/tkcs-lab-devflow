# Security policy

## Threat model

tld lets coding agents plan, implement and review changes in a repository. It defends the repository against two
kinds of agent: one that makes mistakes, and one that has been manipulated (by text in an issue, a file, a web
page or a tool result). Two layers, with different jobs:

- **GitHub is the control.** The rulesets `tld-main` (pull request with one approval, required checks, no force
  push, no deletion) and `tld-tags` (no tag except by the owner), an agent account with the `write` role (no
  admin, no bypass of the rulesets), and the environments `tld-agent` and `tld-release`, which keep `TLD_AGENT_TOKEN` and
  `TLD_RELEASE_TOKEN` on the default branch and behind the owner's approval. `tld ops repo-admin` audits and
  applies them ([docs/guides/admin.md](docs/guides/admin.md)). A manipulated agent cannot talk its way past them. With `admin_bypass: true` the owner (admin role, never the agent) may merge a pull request through `tld-main` in `pull_request` mode, required checks included, so the owner waits for green CI.
  Precisely: the `write` role *can* press merge on a pull request into the main branch, but only once `tld-main` is
  satisfied — an approval by the owner (the agent cannot approve its own pull request), the required checks green,
  stale approvals dismissed by a new push and the last push approved by someone other than its author. So the agent
  cannot get its own unreviewed change onto the main branch; what it can do is merge a pull request the owner has
  already approved, which the `no-merge` hook denies as a seatbelt.
- **The hooks are a seatbelt.** The Claude Code hooks (`adapters/claude/hooks/`, policies in `src/tld/guard/`)
  deny merges, pushes to the main branch, force pushes, tags, writes of credential-like text and edits of protected
  paths before the tool call runs, and tell the agent what to do instead. They read a command, they do not run it:
  `python -c`, a script file or a Makefile target is out of their reach by design
  ([docs/architecture/hooks.md](docs/architecture/hooks.md#what-the-hooks-do-not-protect)). The protect lists and
  `hooks.disable` come from the profile on the remote's default branch (the branch the remote reports, fetched and
  pinned by commit SHA and origin URL), so a branch, a local ref or a repointed origin cannot switch a hook off.
  Every guarded key (`hooks.disable`, the protect lists, the three gates, the security posture, required roles) is
  clamped to the stricter of the working copy and the default branch's resolved profile (when one is reachable), because the profile is no
  longer protected from edits by default.
- **Workflows and the profile are editable by sessions.** `.tld/toolkit.yaml` and ordinary workflows are no longer on the
  default protect list; the release, land and git-ops workflows (and the profile's `release.workflow`, when a trusted copy is reachable) stay protected in
  code. A workflow edited on a pushed branch runs at once with the repository's Actions secrets, before anyone reads it,
  so secrets belong in environments limited to the default branch (`tld ops repo-admin` reports others as `secrets_scope`, but only when the policy has a `git_ops` section).
  A pull request that changes the profile or a workflow must name each file under **Security**, which `tld plan
  summary-check --changed` checks and the security review reads at the final review. That check is a review aid, not a
  control: a person still reads the diff. The markup refusal in the Summary is best-effort (strikethrough opened and closed
  across labels is not refused).
- **The org base profile is policy for every agent.** A repository may extend one base, pinned by a full commit that must
  be a version tag's commit or an ancestor of the base repository's default branch. The base takes only allow-listed keys
  (never `verify` commands, prompt text or feature sections), cannot chain, is refused when it holds token-like text,
  anchors or aliases, and is cached by hash under the git directory; hooks read the cache only and, without it, drop what the base adds
  (its extra protect paths included). `tld profile validate` refuses a repository that weakens a guarded
  key of its base unless the base lists it in `tld.allow_override` (the audit reports the refusal as `profile-invalid-extends` at
  warn, and an override the base allows as `profile-guarded-override` at info); at run time the hooks only keep the stricter of the
  working copy and the default branch's profile, and with no trusted copy (offline) a branch can switch a gate off in its
  own working copy. The residual risk is who can merge in the base repository: they change every repository after a
  pin bump, so the audit treats the base repository like any other and a bump is a reviewed pull request
  ([docs/guides/org-base.md](docs/guides/org-base.md)).
- **Known limits of this design** (open items recorded in docs/plans/90/deviations.md, not claims of protection): the
  profile's `release.workflow` and `git_ops.workflow` are protected in code only when a trusted copy is reachable (offline,
  the working copy names them; the fixed names `tld-land.yml`, `tld-release.yml` and `tld-git-ops.yml` always stay
  protected); `deps_prepare` and `release_prepare` ignore a missing base; with a trusted profile that is `None` or `{}` a custom `release.workflow` is unprotected (the fixed workflow names
  stay protected) while the gates stay on, and only the dod-gate falls back to the working copy, only when the trusted
  profile is not a mapping; setup copies test and CI
  commands found in the repository into `verify.fast` and `verify.dod` without a confirm of their own; the git-ops
  workflow does not yet check that GitHub's answer for a renamed repository is the one requested; the trusted-copy lookup
  also runs in repositories that never had a profile; the dod-gate takes `verify.dod` from the working tree when no
  default-branch copy is reachable (offline); `tld roles required` has no trusted floor then; wildcard git-ops allowlist entries can still match the old name of an excluded repository and dangling entries get no finding; and a session that can run commands can rewrite the base cache and its
  hash record, the same limit as the trusted-copy cache.
- **Untrusted text is data.** Only the owner and collaborators can give an instruction or answer an ask
  ([playbooks/policies/untrusted-text.md](playbooks/policies/untrusted-text.md)). An ask is answered only by the
  owner, logged in on the board; the session token cannot answer one ([docs/guides/board-server.md](docs/guides/board-server.md)).

Not in scope of the design: sessions without the plugin, a person at a terminal, a compromised owner account, and
the security of the runtime itself.

- **Repo-admin inheritance.** The repo-admin audit reads files pinned by commit from other repositories (`extends`)
  and each repository's override file with the owner's token. Each is checked for credentials and key class before it
  is merged. An override cannot loosen a guarded setting that the organisation policy (or a file it extends) sets,
  unless `repos.allow_loosen` in the run file allows it. A guarded key the organisation omits is not guarded, so list
  every key you care about. An override's `agent.agent_login`, `release.reviewer_login` and `release.environment`
  apply with a warning (an override's `release.environment` equal to the agent environment `tld-agent` is always
  dropped); its required status checks, workflow templates and `config_dirs.forbid` additions are not guarded. Only
  the policy file that is run can turn on an irreversible deletion or revocation (the switches listed under
  "Irreversible switches" in docs/guides/admin.md). File deletions through reviewed pull requests can come from a base
  or an override: a `config_dirs.forbid` entry (including one set by a base) and a workflow `remove`, which only an
  override sets (a base may set only `template` on a workflow entry). The guarded keys are listed in
  [docs/guides/admin.md](docs/guides/admin.md).

## Local OpenCode workers

The next two paragraphs describe the legacy runtime. For `--runtime native` see the last paragraph of this section.

The local controller authenticates approved plans and keeps the original checkout, approval store and
credentials outside worker contexts. Worker output supplies observations. The controller checks the Git
delta and records role and verification evidence before returning a phase proposal. The administrator's
runner enforces filesystem, network and process isolation. Verify that boundary on the intended host
using disposable repositories before using real credentials. [Runner and verification guide](docs/guides/opencode-workers.md)

The implementation ledger, Git refs and publication credential are controller-only. The controller checks
each phase's parent and literal paths, verifies integrated commits, and requires attended confirmation
before a guarded feature push. It binds the PR and CI observations to that exact head. GitHub still applies
the repository's rules and human review requirements. [Implementation guide](docs/guides/opencode-implement.md)

Under `--runtime native` none of the controller-side guarantees above hold (GitHub's rules and review requirements still apply). The controller and every worker run as one
operating-system user, with no sandbox and an open network. A worker can read and send out the publication
credential and any other credential in that user's reach, and can read or rewrite the ledger, the journal, the
approval key, Git state, the controller checkout and the configuration. The controller's checks (parent and delta,
re-verification, the shared-state comparison, a content digest of config, exclude, attributes and hooks that records symlinks without following them) and your manual release-commit and sha256 checks before each run and
resume (residual risk 6) catch accidents and model mistakes; none of them is an authority boundary. Authority sits in GitHub rulesets that cover every branch pattern, the
scope and expiry of the token, and your pull request review. The accepted limits are the same user, an open shell, an open network and any credential in that user's reach; one option
to narrow the publication credential without new infrastructure is to publish in a separate `--resume-publication` step
from a shell that alone holds the write token. Terminal confirmations gate only a controller nobody
has tampered with; they are detective like the other checks. See the residual risks in
[the native run guide](docs/guides/opencode-native-run.md#worktree-versus-sandbox-and-residual-risks) and W8 in
[the architecture](docs/architecture/opencode-native.md).

## The curl installer

`install.sh` (the curl line in [docs/guides/delivery.md](docs/guides/delivery.md)) downloads the release wheel
and checks it against `SHA256SUMS`. That file comes from the same release over the same TLS connection, so the check
shows integrity (a corrupt or truncated download), not authenticity (a tampered release). `install.sh` itself is
unverified, as with every `curl | sh`, and neither it nor `compose.yaml` is signed. PyYAML is installed from PyPI
without a hash. The release workflow's isolated build installs the setuptools of `[build-system]` in pyproject.toml (a
lower bound only) without hashes, and `pip install build` pulls unpinned dependencies, so a compromise there reaches
users through a correctly checksummed wheel. Releases should be made immutable (the owner
enables this once before the first release, see CONTRIBUTING.md), so assets cannot be replaced after publishing,
and the compose file pins the board image by digest because a ghcr tag can be overwritten. The digest pin protects
against a moved tag, not against a tampered release; the image is not signed.

The release workflow has two jobs. `build` has no environment: it checks the commit is green, runs the third-party
build code (pip, setuptools, the docker actions, QEMU, whose binfmt image is pinned by digest), pushes the board image
by digest without a tag, holds `packages: write` and `checks: read`, and never references `TLD_RELEASE_TOKEN`.
`publish` is behind the environment `tld-release`, the one approval of a run, and holds `TLD_RELEASE_TOKEN`, which can
create tags; it runs `gh`, docker and the shell, with no third-party build code on that runner. It checks the
downloaded `dist/` against `SHA256SUMS`, which catches a corrupt transfer but not a compromised `build` job, since that
job wrote the sums (the image digest it hands on is as untrusted, so the approval is the control: compare it with the digest in the registry, not with the summary `build` wrote), adds the image tags with the workflow token (`packages: write`) and only then makes the tag and the
release. An unapproved run moves no tag, but `build` runs without approval.

## What a report can be about

- A way past a GitHub-side control that tld sets up or documents (a ruleset, environment or workflow that lets an
  agent merge, tag or read a token it should not).
- A hook bypass for a form the hooks claim to handle (the guard corpus `tests/core/guard_cases.yaml` lists them);
  forms documented as out of reach are not vulnerabilities, but tell us if one is easy to close.
- A secret that gets past the secret scan in a form it claims to cover.
- The board server: authentication, the owner login, cross-site requests, an ask answered by anyone but the owner.
- A command, script or workflow template doing something its documentation does not say.

## How to report

Use GitHub private vulnerability reporting: open the repository's **Security** tab and choose **Report a
vulnerability**. Please do not open a public issue for a vulnerability.

A report should contain:

- The affected file, hook, command or workflow, and the version (`tld --version`, or `version` in
  `.claude-plugin/plugin.json`).
- The exact input, command or tool call that triggers the problem.
- What you expected, and what happened instead.
- The impact, in your own words, and a suggested fix if you have one.

Fixes are released as a new tag ([CHANGELOG.md](CHANGELOG.md)); only the newest release is supported.
