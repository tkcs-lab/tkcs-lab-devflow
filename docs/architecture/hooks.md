# Guardrail hooks

The `tld` plugin ships Claude Code hooks that turn the "never do X" rules in the commands into
checks that run before a tool call (`PreToolUse`), before a session stops (`Stop`) and when a prompt is submitted (`UserPromptSubmit`). They live in the
plugin (`adapters/claude/hooks/hooks.json`, scripts called through `${CLAUDE_PLUGIN_ROOT}`), so every
repository that enables the plugin gets them without a per-repository copy. Project facts come from
[`.tld/toolkit.yaml`](../reference/profile-reference.md); the scripts contain none.

**Branch protection and GitHub rulesets stay the hard control.** A hook is a fast seatbelt, not a
boundary: it stops the agent a minute after the mistake instead of a day later, and it tells the agent
what to do instead. Anything it cannot read it cannot stop (see
[what the hooks do not protect](#what-the-hooks-do-not-protect)); the GitHub-side rulesets and an agent
account with the `write` role are what actually hold (`rulesets` and `agent` in [admin.md](../guides/admin.md)). That
account can merge a pull request into the main branch only once `tld-main` is satisfied (the owner's approval, green
required checks, stale approvals dismissed, the last push approved by someone other than its author), so it cannot land
its own unreviewed change; the hook also stops it from merging a pull request the owner already approved.

## Neutral core, Claude adapter

The policy is a runtime-neutral core (`src/tld/guard/`), and the Claude hooks are a thin adapter over
it. The core takes an **`Action`** — `shell` (a command), `write` (a path and the text it would write),
`github_op` (an operation name and its arguments), `stop` or `prompt` (the text the user submitted) — and returns a **`Decision`**: `allow`,
`deny` (with the reason) or `error` (a non-blocking problem). Pure policy functions, one per guard,
decide; nothing in the core knows a tool's name.

`adapters/claude/hooks/claude_adapter.py` is the only Claude-specific part. It parses the PreToolUse /
Stop / UserPromptSubmit JSON into an `Action` (mapping `Bash`, `Write`/`Edit`/`MultiEdit`/`NotebookEdit`, and the
`mcp__…__*` GitHub tools), supplies the Claude-specific extra protected paths (`~/.claude/**`,
`.claude/settings*.json`, `.claude/hooks/**`, `.mcp.json`) and `CLAUDE_PLUGIN_ROOT` to the core, and
turns the `Decision` back into exit code 2 / stderr / a `systemMessage`. The entry scripts are one-line
shims; `CLAUDE_PROJECT_DIR` and `stop_hook_active` are read only here.

## The hooks

| Hook | Event, tools | Denies | Why | One denied, one allowed |
|---|---|---|---|---|
| `no-merge` | PreToolUse: `Bash`, and the GitHub MCP tools that merge, approve or write to a branch | pull request merges, approvals, auto-merge, any push to the main branch | A human merges; a session opens the pull request and stops | `gh pr merge 12`, `git push origin HEAD:main`; `git push -u origin feature/x`, `git merge origin/main` |
| `no-force-push` | PreToolUse: `Bash` | `git push` with `--force`, `-f`, `--force-with-lease`, `--force-if-includes`, a `+` refspec; deleting a branch by push | History on origin is append-only; branches are deleted by the owner | `git push -f origin x`, `git push origin :old`; `git push -u origin x`, `git branch -d old` |
| `no-git-tag` | PreToolUse: `Bash`, GitHub MCP `actions_run_trigger` | creating, moving, deleting or pushing tags; dispatching the release workflow without `dry_run=true` and without the release marker (never with `skip_checks` other than `false`, never with inputs it cannot read); a real git-ops run without the confirm marker | Tags are cut only by the release workflow, which the owner approves in GitHub | `git tag v2`, `git push --tags`; `git tag -l`, `git describe`, `git ls-remote --tags` |
| `secret-scan` | PreToolUse: `Write`, `Edit`, `MultiEdit`, `NotebookEdit` | content that looks like a credential | A secret in a file ends up in history | a GitHub token or a private key block; `API_KEY = os.environ["API_KEY"]` |
| `protect-paths` | PreToolUse: `Write`, `Edit`, `MultiEdit`, `NotebookEdit`, `Bash` | edits to paths the resolved profile lists, and to the workflows only tld's own steps write | Some files are changed by people or by tools, not by hand | `echo x > .env`; `echo x > .env.example` |
| `plan-gate` | PreToolUse: `Write`, `Edit`, `MultiEdit`, `NotebookEdit`, `Bash`, the GitHub MCP content-write tools (`push_files`, `create_or_update_file`, `delete_file`); UserPromptSubmit (on by default) | writes into the repository from a session no tld command started | A chat message must not start an implementation | `echo x > README.md`; `ls` |
| `board-gate` | UserPromptSubmit, PostToolUse (`Bash`, the `board_set`, `board_ask`, timer, worker, pull-request and issue-comment tools), Stop (on by default) | ending a turn before the status record is written, or after an ask, a worker change, a pull request or a push left it unwritten, or an ask before its timer is armed, once each | A session that skips its record is not on the board | stop after `/tld:docs x` with no record write; stop after `board_set` succeeded |
| `model-check` | SessionStart, UserPromptSubmit | nothing (a `systemMessage` warning only) | The most expensive level is easy to forget | strong session + `/tld:implement x` warns; strong session + `/tld:make-plan x` does not |
| `env-check` | SessionStart, UserPromptSubmit | nothing (a `systemMessage` warning only) | A session started in the wrong environment works with the wrong network, variables and credentials | a cloud session whose `TLD_ENVIRONMENT` is `Default` with a profile that lists `TLD` warns; with `TLD` it is silent |
| `dod-gate` | Stop | stopping while `verify.dod` is red (on by default) | Work is not done until the definition of done passes | stop with a failing test; stop after `/dod` is green |

A denial is exit code 2 with the reason on stderr, which Claude Code hands back to the agent. Every message says what to do
instead, for example `Open a pull request from your feature branch and stop; a human reviews and merges it.`

### `no-merge`

Denies, in a Bash command: `gh pr merge` (any flags, including `--auto`), `gh pr review --approve` / `-a`,
`gh api` calls to the merge endpoint (`pulls/<n>/merge`), to the review endpoints with `event=APPROVE`, to
`merges` with the main branch as base, to `git/refs/heads/<main>`, to `contents/...` that commit to the main
branch (no `branch` field means the default branch), GraphQL mutations that merge, enable auto-merge, move
a ref or approve (a GraphQL `--input` file, or a `-F query=@file` field, is read; one that cannot be read, such as stdin, is denied), a `gh alias`
(could hide a merge), a `curl` to the merge endpoint, `gh api` calls that fast-forward or merge upstream into the
main branch (`merge-upstream`) or rename it, `gh repo sync` of the main branch (or with `--force`), and a `git push`
whose refspec or destination is the main branch (`git.main_branch`): `git push origin main`, `HEAD:main`,
`HEAD:refs/heads/main`, `+x:main`, `:main`, a pattern such as `refs/heads/*:refs/heads/*`, `--all`, `--branches`,
`--mirror`. A destination known only at run time (`git push origin "$BRANCH"`, `HEAD:$B`, `HEAD:$(echo main)`)
is denied on any branch, because it could resolve to the main branch (S2); so is the matching refspec
`git push origin :`, which pushes every branch that exists on both sides, the main branch among them (S5).

A `git push` without a refspec (`git push`, `git push origin`) is resolved from the git configuration, as git would:
the remote (`--repo`, `branch.<b>.pushRemote`, `remote.pushDefault`, `branch.<b>.remote`, else `origin`), then
`remote.<name>.push`, then `push.default` (`simple` and `current` push the current branch, `upstream` the configured
upstream, `nothing` nothing). It is denied when the result is the main branch, and also when the destination cannot be
determined (a mirror remote, a pattern or a run-time value in `remote.<name>.push`, `matching`, a detached `HEAD`, no
upstream, or a failed `git` lookup). A `-c remote.*`, `-c push.*` or `-c branch.*` option on the push is denied, because it
changes where the push writes. `git send-pack`, `git http-push` and `git subtree push` are checked like `git push`.

It also catches the merge and approve forms the review found open: a `curl` / `gh api` to the merge
endpoint, a GraphQL `mergePullRequest` / `enablePullRequestAutoMerge` / `mergeBranch` / `updateRef` (read
from `-f query=`, `-F query=@file` or `--input`), a review with `--approve` or `--approve=true`, and a
`DELETE` / `POST` / `PUT` to the contents API on the main branch (S11).

It also covers the GitHub MCP tools sessions use where there is no `gh`: `merge_pull_request`,
`enable_pr_auto_merge`, `pull_request_review_write` with `event: APPROVE`, and `push_files` /
`create_or_update_file` / `delete_file` on the main branch.

It does **not** block local `git merge`. `/implement` merges phase branches and `origin/<main>` into the feature
branch, and `/land` merges on its own `chore/land-*` branch. `git merge origin/main` on a feature branch and
`git merge --no-ff origin/<phase branch>` are tested as allowed.

### `no-force-push`

Denies `git push` with `--force`, `-f` (also inside a cluster such as `-fu`), `--force-with-lease[=...]`,
`--force-if-includes`, any unambiguous abbreviation of those (git accepts `--force-w`), a refspec starting with
`+`, a refspec starting with `:`, and `--delete`, `-d`, `--prune`, `--mirror`. It also denies the API forms of branch
deletion: `gh api -X DELETE .../git/refs/heads/...` and `gh pr close --delete-branch`. A word that is only known at run time
(`git push "$OPT" origin x`) where a push option could stand is denied, because it could be `--force`. Local `git branch -d`,
`git fetch --prune`, `git revert` and `git merge --abort` are fine.

### `no-git-tag`

Denies `git tag <name>` (and `-a`, `-s`, `-f`, `-d`, `-m`, ...), `git push --tags`, `--follow-tags`, `git push origin tag <name>`,
`refs/tags/...` refspecs, `git push origin <name>` when `<name>` is a tag in the local repository (a bare name is a tag
push only if the repository has such a tag), a push that tags through configuration (`push.followTags=true`, a
`remote.<name>.push` that names `refs/tags/`, or a `-c remote.*.push` / `-c remote.*.mirror` option), `git update-ref
refs/tags/...` and `git update-ref --stdin` (its input cannot be read), `gh release create` / `delete`, `gh release edit
--tag`, and the API calls that create or move tag refs, tag objects and releases or edit or delete a release — through `gh api`
and (S22) through `curl`, `wget`, `http` / `xh` too (`POST .../releases`, `PATCH` / `DELETE .../releases/<id>`,
`.../git/tags`, `.../git/refs/tags/...`, and `.../git/refs` with a `refs/tags/` body or one read from a file); a `GET`
stays allowed.

Tags have one route (D13): the release workflow, approved by the owner in GitHub; git-ops makes no tags. A session may
dispatch it (`tld-release.yml`, the profile's `release.workflow`; a workflow under another name is guarded only once the profile names it) only with `dry_run=true` (exactly), or with `dry_run=false`
while `tld guard allow-release <workflow-file>` ran in the last 10 minutes (like S12; the release skill runs it after the
owner's yes). A `skip_checks` other than exactly `false`, `gh api --input`, every `curl` dispatch and any dynamic or glob
word are denied even with the marker. The marker is a step, not a control: a lexical hook cannot read every shell form;
the controls are the owner's merge and publish approval. A numeric workflow id (`gh workflow run 123456`, `.../workflows/123456/dispatches`, `run_workflow` with a numeric `workflow_id`)
is denied (S10), and so is `actions_run_trigger` with `rerun_workflow_run` / `rerun_failed_jobs`. `git push origin tags/v1`, a `refs/tags/` source and a bare name that is a local tag are tag pushes and denied (S9).
Other workflows, such as those in `ci.dispatchable`, stay allowed. Reading stays allowed: `git tag -l`, `--list`, `-n`,
`--contains`, `--points-at`, `--merged`, `-v`, `git describe`, `git fetch --tags`, `git ls-remote --tags`, `gh release list`.
**Real git-ops runs (S12).** A git-ops dispatch (`tld-git-ops.yml` or `git_ops.workflow`; `gh workflow run`, `gh api`
dispatches, MCP `run_workflow`) with `dry_run` false, or with inputs it cannot read, is denied unless
`tld guard allow-git-ops` was run in the last 10 minutes; the git-ops playbook runs it after the user's yes.

### `secret-scan`

Scans what a `Write`, `Edit`, `MultiEdit` or `NotebookEdit` call would write (not what it removes) for private key
blocks, AWS, GitHub, Google, Slack, Stripe, Anthropic, OpenAI-style, npm, PyPI, SendGrid and Azure storage credentials,
and for generic assignments: a name ending in `key`, `token` or `secret` (`API_KEY`, `client_secret`, `apiKey`,
`deploy-token`) set to a literal of at least 20 characters with a digit, a letter and Shannon entropy of at least 3.5
bits per character that is not an obvious placeholder (`example`, `changeme`, `your-...`, `xxxx`) and not a `public`
key. A name ending in `password`, `passwd` or `pwd` needs only 12 characters (a digit, a letter, entropy of at least 3.0).
It also matches credentials in a URL (`scheme://user:password@host`), `Bearer` tokens of 20 or more characters and JSON web
tokens. The message names the pattern and the line, never the value:

```
tld secret-scan: blocked: line 12 of the new file content for src/cfg.py looks like a GitHub token (pattern: github-token).
The value is not shown. Do not write a credential into a file: read it from the environment or a secret store ...
```

It also matches GitLab tokens (`glpat-`), Stripe restricted keys (`rk_live_`), and names whose secret word
is a whole token rather than the ending — `API_KEY_1`, `SECRET_KEY_BASE` — while leaving a label such as
`secret_name` and any `public` / `pubkey` name alone (S16).

For a test fixture or a documented example, build the value at run time, or end the line with `secret-scan:allow`; the mark must be the last thing on the line. `scan_text(text, skip_marked=False)` scans every line and ignores the mark; `tld roles reflektor-html` uses it, and so does the check of a base profile (`tld profile base check`), so a mark never hides a token in a base; a base is also refused for any key whose name looks like a secret, whatever its value.
A line of more than a million characters is not checked for generic assignments. A secret a Bash command writes to
a file is now scanned too (S16): the hook reads the heredoc / herestring body and the words of a command that
redirects to a file or pipes to `tee` (`echo ghp_… > f`, `cat <<EOF > .env`). A secret that only passes through a
command's output or arguments without being written to a file is still not seen.

### `protect-paths`

Denies edits to the paths in `hooks.protect_paths`. The path is checked as written and with symlinks resolved. In Bash
the hook sees redirections (`>`, `>>`, `>|`, `&>`, `2>`), `tee`, `sed -i`, `perl -i`, `cp`, `mv`, `install`, `ln`, `rm`,
`unlink`, `shred`, `truncate`, `touch`, `dd of=`, `git rm`, `git mv`, `git checkout -- <path>` and `git restore <path>`. It
also covers the write forms the review found open (S17): `git apply` (the files named inside the patch), `patch`,
`git checkout <ref> <path>` without the `--`, and a redirection target that is a `$VAR` the same command line set
(`F=.env; echo x > $F`). It
expands globs against the file system and `{a,b}` braces (up to 64 results, more is denied), and follows `cd`. A write
whose target is a hard link to a protected file is denied (same device and inode, found by walking the repository), and so
is `ln` with a protected file as its source, since a link would let a later write through. `git config` writes to
`alias.*`, `remote.*`, `push.*`, `branch.*`, `url.*`, `include*` and `core.hooksPath` keys are denied, because they can
redirect pushes or run commands (S17), in the old syntax and in git 2.46's subcommands (`git config set|unset
[--all] <key>`, `rename-section`, `remove-section`, `edit`; S19).

**Whole directories (S21).** A command that writes a directory as a whole is checked as such: `git checkout <ref> --
<dir>` (or without `--`), `git restore --source <ref> <dir>` (a `:/` pathspec is the root), `cp -r` / `-a` and `rsync
-r` / `-a` of a directory, `tar x` (`-C`, `--strip-components`) and `unzip` (`-d`). When the source tree or the archive
can be read, every file it would write is checked; otherwise the target directory is denied when it is the repository
root, lies in a protected tree, would hold a protected path (`.github` holds `.github/workflows/**`) or holds an
existing protected file. `git checkout -- .` and `git restore .` (from the index, no other ref) stay allowed, and so
does extracting outside the repository. `patch` and `git apply` reading the diff from `<` or `-i` are checked against
the files named in it. A program that writes a file itself (`npm install` updating its lockfile, a Python one-liner)
is not seen, which is why lockfiles are protected from hand edits and not from tools.

**The changelog.** With `docs.changelog` in the profile, the hook also guards that file. The release workflow takes the
version from the `## [X.Y.Z]` heading, so that heading is the human gate of a release. With the default `unreleased`
policy lines under `docs.changelog.section` pass, and a Write, Edit or MultiEdit that adds a version heading
(`## [1.2.0]`, `## 1.2.0`) the file does not already have is denied unless the change is a changelog-only change.
`policy: release-only` denies every edit of the file (Write tools and the visible Bash writes) unless the change is a
changelog-only change. Changelog-only means the commits since `origin/<main>` and the working tree change nothing but the
changelog file, so a release is two separate pull requests: the changelog, and the version bump. The hook does not check
which section an edit lands in, and a Bash write is checked only for `release-only`. The key is read from the trusted
copy of the profile when there is one.

Default list (a list in the profile replaces it): `.env`, `.env.*`, `*.lock`, `package-lock.json`, `go.sum`. The profile
(`.tld/toolkit.yaml`) and ordinary workflows (`.github/workflows/**`) are **not** on it any more: a session may edit them,
and the pull request that does must name each changed profile or workflow file under **Security** (`tld plan summary-check
--changed`, checked by `implement` and `quick`), and the security review treats the diff as a trust-boundary change.
Always protected in code, whatever the lists say: `.git/config`, `.git/hooks/**`, `.git/tld/**` (the markers), `.git/refs/**`,
`.git/packed-refs`, `.git/info/**` and `.git/objects/**` (what the trusted ref and its profile are read from; S18), anything under
`$CLAUDE_PLUGIN_ROOT` (the installed plugin), and the **guarded workflows** (`guarded_workflows(ctx)`): the land and release
workflows by name (`tld-land.yml`, `tld-release.yml`), `tld-git-ops.yml` and the workflow files the trusted profile names as
`release.workflow` (tld's own is `release.yml`, which holds the release token) and `git_ops.workflow`. Protected on their
absolute path, wherever the write lands (S8): `~/.gitconfig` and `~/.config/git/**` (git's own configuration), and the files the
Claude adapter adds — `~/.claude/**`, `.claude/settings.json`, `.claude/settings.local.json`, `.claude/hooks/**` and `.mcp.json`,
since a session that edits Claude Code's own configuration could switch the hooks off. Always allowed, whatever the profile says:
`.env.example`, `.env.sample`, `.env.template`, `.env.dist`; add your own with `hooks.protect_paths_allow`. A denied
profile-listed path is not edited by hand: the session reports "protected-change: <path> - <why>" with the diff, the owner
approves it, and it lands as one pull request to the main branch (playbooks/policies/protected-changes.md); a repository or base
that adds the profile or workflows back to the list gets the same flow for them. `tld guard allow-workflow-install <file>`
(run by `/land` step 4) lets one guarded workflow file through for 15 minutes, until `tld guard end-allow`; `repo-admin`
installs through the API and needs no marker.

**Why the list shrank, and what replaces it.** A branch's edited workflow runs as soon as it is pushed, with the repository's
Actions secrets, before anyone reads it; secrets held in an environment limited to the default branch stay safe (the release,
agent and git-ops tokens). So the audit has a `secrets_scope` check, the guarded workflows stay protected in code, and the
Security rule above makes each such change visible in the pull request. The rule is a review aid, not a control: a pull
request body can still be wrong about what it changes; the owner's review and the rulesets are the control
([SECURITY.md](../../SECURITY.md)).

Patterns: one without a slash matches the file name at any depth (`*.lock`); one with a slash is anchored at the
repository root (`.github/workflows/**`); `**` crosses directories, `*` and `?` do not; a trailing slash means a directory.
Paths outside the repository are not this hook's business.

**The `/setup` exemption.** `/setup` writes `.tld/toolkit.yaml`; the path is no longer on the default list, so the marker matters only where a repository or a base lists the profile again. Before its first write it runs
`"${CLAUDE_PLUGIN_ROOT}/cli/tld" guard allow-profile`, which writes the marker
`protect-paths-profile.json` into `<git dir>/tld/` (so it is per checkout and never committed). For two hours from
that moment the hook lets the path `.tld/toolkit.yaml` (exactly) through and nothing else: `.env*`, lockfiles and
workflow files stay denied. After its last write `/setup` runs `tld guard end-allow`, which removes the marker; a marker that
is forgotten lapses after the two-hour TTL. This is a convention like the `dod-gate` marker below: any session that can run a command can write the
marker. Branch protection and the pull request review stay the hard control.

### `dod-gate`

On by default (`hooks.dod_gate.enabled: false` switches it off; `tld profile validate` refuses `false` (and the audit reports it) when a base turns the gate on without listing it in `tld.allow_override`; the hook applies the resolved, clamped value and does not re-check the base (see "Under a base" in [Disabling a hook](#disabling-a-hook))). A repository with no profile is never gated. The Stop hook runs the `verify.dod` commands
(each in its `cwd`, all of them, so the report is complete) and, if any fails, blocks the stop and hands the failing
commands and the tail of their output back to the agent. Rules that keep it from getting in the way:

- **Nothing to check, nothing run.** It does nothing when the working tree is clean and `HEAD` has no commit that
  `origin/<main>` lacks, so a question-and-answer session never runs the gate.
- **Not run twice on the same tree.** A passing run, and a give-up, are remembered per session and tree
  (`HEAD`, status and diff); the next stop of an unchanged tree is allowed without a rerun.
- **No endless loop.** It honours `stop_hook_active` (Claude Code sets it when the session is already continuing because a
  Stop hook blocked it) and counts failed attempts per session. After `hooks.dod_gate.max_attempts` failed attempts
  (default 3) it lets the session stop and shows the user a message saying that the definition of done is still red, which
  commands failed and why it gave up. If the counter cannot be saved and `stop_hook_active` is set, it also lets the
  session stop. After a give-up the gate comes back only when the tree changes.
- **The commands come from the default branch.** `verify.dod` and `hooks.dod_gate.max_attempts` are read from the resolved
  profile on the remote's default branch when that copy is available, and from the working tree only when no such copy is
  available (no origin, no network, nothing fetched yet). The profile is no longer protected and the commands run without a
  prompt, so a branch must not be able to replace them; a notice says when the working copy differs. This departs from the
  plan's text, which left the gate reading the working tree. Known limits: with an origin but no reachable trusted copy the
  working tree's `verify.dod` runs (the offline fallback), the trust lookup also runs in repositories that never had a
  profile, and a trusted profile that is `None` or `{}` leaves a custom `release.workflow` unprotected (only the fixed names `tld-land.yml`, `tld-release.yml` and `tld-git-ops.yml` stay protected) while the gates stay on, and only the dod-gate falls back to the working copy, and only when the trusted profile is not a mapping (an empty `{}` is used as is).
- **Missing keys fail loudly.** With the gate on and no `verify.dod`, or no `git.main_branch`, it blocks with
  `toolkit.yaml: missing required key '...'`. A profile error of any kind (a malformed `hooks.dod_gate`, a `max_attempts`
  outside 1..10, a malformed `hooks.disable`) counts as a failed attempt and its message ends with `(attempt N of M)`.
  After the limit (`max_attempts`, or 3 when that value is itself invalid) the gate lets the session stop and shows the
  message in `systemMessage`, so it gives up after the attempt limit also for profile errors.

### `model-check`

On by default; never denies. Warns when a `/tld:<command>` starts in a session on the strong (most expensive) level and the
command is meant for a lower one.

- **Levels by model family.** `opus` is strong, `sonnet` standard, `haiku` fast (case-insensitive substring of the model
  string); any other string is unknown. A command's level is the `model:` front matter of its wrapper; a skill or a command
  without it is standard.
- **Session level.** From the newest assistant entry of the transcript, else the level stored at session start (the
  SessionStart event's `model`, kept per session under the state directory). The SessionStart run only records it and
  installs or fetches nothing. Unknown: silent.
- **Output.** `systemMessage` only, no `additionalContext`, so the model does not repeat it. `hooks.disable: [model-check]`
  turns it off; the setting is looked up only when it would warn.
- **Limits.** After a strong command such as `/tld:make-plan` the next prompt may be warned though the session model is
  lower (the warning says so). A session with no `model` in its start event and no assistant entry yet is silent.

### `env-check`

- **The key.** `runtime.environments` of the working tree's profile: a non-empty list of environment names. Silent without
  the key and when it is malformed.
- **The name.** The variable `TLD_ENVIRONMENT`, which the owner sets in each working environment's settings to that
  environment's name. It is trimmed and compared ignoring case. The runtime puts no name into the container, so the
  variable is the only source a hook has.
- **When.** At SessionStart and for a prompt that starts a tld command, only when `CLAUDE_CODE_REMOTE` is `true`. Local
  sessions are silent. The warning repeats after a compaction (the session starts again).
- **Output.** `systemMessage` only; it never denies and adds no context. Control and format characters are removed from
  the names and they are cut at 100 characters. `hooks.disable: [env-check]` turns it off; that list is looked up only
  when the hook would warn.
- **Limits.** The variable is the environment's own claim, so a duplicated or renamed environment keeps a stale name; that
  is why every command also asks the runtime for the name in step 5 of
  [profile.md](../../playbooks/policies/profile.md). Whether the claude.ai app shows a SessionStart message is not known.

### `plan-gate`

On by default (`hooks.plan_gate.enabled: false` switches it off; `tld profile validate` refuses `false` (and the audit reports it) when a base turns the gate on without listing it in `tld.allow_override`; the hook applies the resolved, clamped value and does not re-check the base (see "Under a base" in [Disabling a hook](#disabling-a-hook))). A plain chat message must not start an implementation:
while a session has no plan, a write into the repository is denied and the agent is told that work outside the
repository is not blocked and to propose `/tld:make-plan` or `/tld:quick` (the `ask` skill, `/tld:ask`, says how).

- **Opens per session, from the prompt hook.** A prompt that starts with any tld command or skill except `ask` and
  `runtime` (`/tld:<name>` or `/<name>`) opens that session id; `OPENING` is exactly the known commands without those
  two (a test pins it). `/tld:open <what to do>` is the owner's way to open a session without a plan, for an operational or
  one-off task; the hook sees only that a prompt starts with `/tld:open` and cannot tell a typed prompt from a scheduled task's
  stored prompt. `/tld:ask` and `/tld:runtime` neither open it nor add context. A skill the model starts itself does not pass
  through `UserPromptSubmit`, so it cannot open the gate. The prompt may also arrive expanded
  (`<command-name>/tld:<name></command-name>` after any leading `<system-reminder>` blocks), which opens it too; a
  literal `</system-reminder>` inside reminder text cannot be told apart, accepted because the marker is a deliberate
  step, not a control.
- **A prompt is never blocked and never erased** (exit 0 always). In a closed session it gets one sentence of context
  (`PROMPT_CONTEXT` in `src/tld/guard/plan_gate.py`): this session has no plan, so writes to files inside the repository
  are denied; answering, research, read-only commands and work outside the repository (a clone elsewhere, a remote
  branch, an issue) are not blocked by the gate; a change request is restated and `/tld:make-plan` (or `/tld:quick`)
  proposed; a prompt that starts with `/tld:open` opens the session without a plan. A problem shows as a `systemMessage`.
- **Denied** in a closed session: `Write`, `Edit`, `MultiEdit`, `NotebookEdit`, a Bash command that writes inside the
  repository (targets from the extractor in `src/tld/guard/_writes.py`, built on the `protect-paths` function `written_paths`), and the GitHub MCP tools
  `push_files`, `create_or_update_file`, `delete_file`. **Not denied:** writes outside the repository or under `.git/`,
  read-only commands, `create_pull_request`.
- **Branch switch.** `git checkout <name>` and `git checkout -b <new> [<start>]` are allowed in a closed session when the
  one word they name is plainly a ref: no `--`, no write redirect, only the options `-q -f -b -B --orphan -t --track
  --no-track -d --detach -m --merge --guess --no-guess --progress --no-progress` (any other option word, also a combined
  or abbreviated one such as `-qp`, `-2` or `--patc`, makes it a path command), at most one positional word, and that
  word is not a variable, has none of `* ? [ { : \`, and names no existing path from the command's directory.
  `protect-paths` keeps treating every positional as a path (it uses `written_paths` unchanged). One accepted false deny: `git
  checkout <existing-file>` is treated as a path, as it may be.
- **Workers.** An `/implement` worker's first prompt is a brief, so its brief tells it to run `tld guard allow-plan`,
  which writes `plan-gate-open.json` into `<git dir>/tld/` (per checkout, 8 hours; `tld guard end-allow` keeps it). A
  prompt containing `tld guard allow-plan` gets no context, and a prompt with a line starting `tld-worker: ` (no slash
  command, with a session id) also opens the session. A quick session opens like any other command; its workers open through the tld-worker: line and rule 0.
- **Lifetime.** The session record (`<git dir>/tld/plan-gate/`, named by a hash of the session id) lapses 24 hours after
  last use; every use refreshes it. No session id and no marker: the gate allows. `enabled` is the resolved value and a gate the default branch turns on stays on (the trusted
  copy OR the working copy, see the clamp below); `hooks.disable` is the trusted list; a malformed value counts as on and never raises.

Decisions: (1) opens per session from the prompt hook, not from a marker the playbooks write: a skill the model starts
itself would open it, a marker survives in a reused container, `end-allow` would close it half-way. (2) A prompt is never
blocked. (3) It extracts targets with `protect_paths.written_paths`, as `protect-paths` does, and only skips a plain branch switch. (4) It covers the GitHub content-write tools. (5) A gate is on when the default branch's resolved profile or the working
copy has it on (this replaces the earlier rule that read `enabled` from the working tree only, which a branch could use to
switch the gate off now that the profile is not protected).

### `board-gate`

On by default (`hooks.board_gate.enabled: false` switches it off; `tld profile validate` refuses `false` (and the audit reports it) when a base turns the gate on without listing it in `tld.allow_override`; the hook applies the resolved, clamped value and does not re-check the base (see "Under a base" in [Disabling a hook](#disabling-a-hook))). The gate covers the commands that always write a status
record (`make-plan`, `implement`, `quick`, `review`, `setup`, `migrate`, `land`, `deps`, `upstream`, `ci`, `questions`), `docs` only in its
`init` and `tidy` modes and `spec` and `sysml` only in their `init` mode (`/tld:docs` and `/tld:docs check` write none, so they neither open the state nor block). A
session that one of them started must write its status record to the board once before it ends a turn. The gate also
blocks once per ask that got no timer, and once per change (an ask, a worker start or stop, a pull request, a push) that
left the record unwritten; this holds for every record-writing command, not only `make-plan` and `implement`. It is a
nudge, not a control.

- **Three events.** `UserPromptSubmit`: a prompt that starts with one of those commands (for `docs`: with `init` or `tidy`) opens a record of the session
  (`written` false). `PostToolUse` (matcher `Bash|mcp__.*tld-board.*__(board_set|board_ask)|ScheduleWakeup|CronCreate|mcp__.*__(send_later|create_trigger|add_issue_comment|issue_write|create_session|archive_session|create_pull_request)`):
  a successful record write sets `written` (the `board_set` tool returned an object with an `id` and a `version`, or a
  `tld board client set` command printed one) and clears the changes before it. A successful `board_ask`, a `tld board ask`
  command, or an issue comment or issue body that starts with `<!-- tld-ask -->` counts an ask. A timer tool
  (`ScheduleWakeup`, `CronCreate`, `send_later`, `create_trigger`) arms the timer. `create_session`, `archive_session`,
  `create_pull_request`, a `git push` command and a `gh pr create` command count a change. A failed MCP tool call (`isError` is boolean true) counts nothing; a Bash command counts by its text, whatever its exit status. A record write is applied after the other events of the same action, so a command that pushes and then writes the record leaves nothing unwritten. It never denies.
  `Stop`: in this order, the first rule that fires blocks **once** per sequence number: (1) an ask with no timer after it
  (needs no board); (2) with a configured board (`TLD_BOARD_URL` and `TLD_BOARD_TOKEN`), no record written yet, with a message
  that says how to write the record (the `board_set` tool, or `tld board client set <id> -` when the tool is missing or
  fails); (3) with a configured board and a record written, a change since the last record write.
- **State.** `<git dir>/tld/board-gate/<hash>.json`, named by a hash of the session id (`command`, `opened_at`,
  `written`, `blocked`, `write_seq`, `dirty_seq`, `dirty_blocked_seq`, `ask_seq`, `timer_seq`, `timer_blocked_seq`);
  `opened_at` is refreshed on every save, so it lapses after 24 hours without any save. Each save writes a uniquely named temporary file and replaces the state atomically, and the load, change and save of one hook event run under a file lock (no lock where `flock` is missing), so parallel tool calls do not lose updates. No session id: nothing is written and nothing blocks.
- **Fails open.** No board configured, a malformed `hooks.board_gate`, an unreadable state file, any error: allow. The hook
  never calls the board. The timer rule needs no board; the first-record and change rules do. `stop_hook_active` no longer
  lets a stop through, because every rule blocks once per sequence, so with no new ask or change in between, a chain of stops ends after at most two blocks (the timer rule, then the first-record or the change rule). `enabled` follows the same trusted-OR-working rule as the other gates, `hooks.disable` is the trusted list, read only on
  `Stop`, so a malformed `hooks.disable` can never make it block.
- **The block messages** (the guard runner puts `tld board-gate: ` in front; `{command}` comes from the state file):
  - `MESSAGE`: `this session was started by /tld:{command} and has not written its status record to the board. Write it now: use the board_set tool, or when that tool is missing or fails run "tld board client set <id> - " with the record on stdin (the id comes from "tld board record-id"). If the board cannot be reached, say so in your final reply and stop. If the playbook says to write no record yet, say so and stop. This check blocks only once.`
  - `DIRTY_MESSAGE`: `this session was started by /tld:{command} and has changed things since its last status record: it asked a question, started or stopped a worker, opened a pull request or pushed. Write the record now: use the board_set tool, or when that tool is missing or fails run "tld board client set <id> - " with the record on stdin. Set updated_at, the state of every item that changed, and every extra item (a fix, a revision, a second review) that started. If the board cannot be reached, say so in your final reply and stop. If the playbook says to write no record yet, say so and stop. This check blocks only once per change.`
  - `TIMER_MESSAGE`: `this session posted an ask and armed no timer after it. Arm it now with schedule_wakeup (60 minutes when the answer watch runs, else 10 minutes), write its time into last_event as "timer <ISO time>" and write the record, unless the playbook says to write no record yet. If this run is unattended (no person started it), a timer is not needed: say so and stop. This check blocks only once per ask.`
- **Rejected alternatives.** (1) The board client and the MCP bridge writing the marker: the bridge may not inherit the
  session id, outlives `/clear` and has to pair replies to requests. (2) The hook asking the board: it would need the
  network and a token inside a hook, and a record cannot be tied to a hook session id, because `orchestrator_session`
  is the cloud id and the hook sees a different one. (3) A per-turn "wrote no record this turn" rule: it blocks plain chat
  turns. (4) Closing the gate on a final status: the hook cannot read the record that `tld board client set -` takes on
  stdin. (5) A staleness timer: it misses "asked, then no write".
- **Matcher and tool names, as built.** The `PostToolUse` matcher is an unanchored regex, so it also matches names such as
  `ScheduleWakeupX`; the adapter maps only exact tool names and returns no action for the others, so they count nothing. The
  timer and worker tool names are accepted from any MCP server (`mcp__.*__send_later`, `mcp__.*__create_session`), not
  only the ones this runtime ships.

## How the dod-gate recognises a session

The question is which sessions the gate must **not** block. The `/implement` orchestrator legitimately stops at
`human_gate` phases, at check-ins and when it halts with a one-line error; its child phase sessions are single-session work
that ends with `/dod` and should be gated. `/make-plan` and `/review` write documents, `/land` only merges pull request
branches on an integration branch.

Decision: **a session is gated unless it marked itself exempt.** A command that is not code work runs, once, right after the
profile is loaded:

```
"${CLAUDE_PLUGIN_ROOT}/cli/tld" dod exempt
```

`tld dod exempt` writes `<git dir>/tld/dod-gate-exempt.json` (inside `.git`, so it is never committed). The marker is per checkout:

- `/implement` (the orchestrator), `/make-plan`, `/review` and `/land` write it. Each says so in its "Guardrail hooks"
  paragraph.
- `/implement` child phase sessions run in a fresh clone in which no command wrote it, so they are gated. So is a session
  where a person simply works with Claude.
- The marker lapses 24 hours after the exempt session last stopped; every Stop of an exempt session refreshes it, so an
  orchestrator that keeps stopping stays exempt, and a marker left in a reused container does not switch the gate off for the
  next session for long.
- `/deps` and `/upstream` are not exempt: they already require `verify.dod` to pass before they push, so the gate agrees
  with them. `/docs` is not exempt either.

Why a marker the command writes instead of detecting the command from the transcript: it needs no knowledge of Claude
Code's transcript format, it is one line to audit, and a command that forgets it fails safe (the gate blocks a few times,
then gives up). Not marking is the default, so work done outside any command is gated.

## Configuration

All hook settings are optional and live in the profile's `hooks` section; the resolved profile fills the defaults below
(`tld profile validate --resolved` prints the whole `hooks` section; the hook scripts read it through the same resolver).

```yaml
hooks:
  disable: []                # names of hooks to switch off in this repository
  protect_paths:             # replaces the default list when set
    - .env
    - ".env.*"
    - "*.lock"
    - package-lock.json
    - go.sum
  protect_paths_allow: []    # exceptions on top of the built-in ones
  dod_gate:
    enabled: true            # on by default; false switches it off
    max_attempts: 3          # 1..10; a value outside that range is a profile error
  plan_gate:
    enabled: true            # no writes into the repository from a session no tld command started
  board_gate:
    enabled: true            # a record-writing tld command cannot end its turn before it wrote its board record once
```

Project facts the hooks read from elsewhere in the profile: `git.main_branch` (`no-merge` when it sees a `git push` or a
call that could write to the main branch, and `dod-gate`; it is detected from `origin/HEAD` when the profile does not write
it), `verify.dod` (`dod-gate`) and `release.workflow` and `git_ops.workflow` (the guarded workflows). A hook needs a key only
when it needs the fact: `gh pr merge` is denied in a repository with no profile. A `git push` (any branch) is also denied
there, because deciding whether it targets the main branch needs `git.main_branch`. When the key cannot be resolved the hook
blocks with `toolkit.yaml: missing required key 'git.main_branch'`, the same message the commands give. Plugins are enabled
per Claude Project, so every repository in a Project that enables `tld` needs a main branch the hooks can resolve: the profile's key or the
branch `origin/HEAD` names.

Reference: [profile-reference.md](../reference/profile-reference.md).

### Disabling a hook

`hooks.disable` is the escape hatch, per repository and off by default:

```yaml
hooks:
  disable: [protect-paths]   # any of no-merge, no-force-push, no-git-tag, secret-scan, protect-paths, dod-gate, plan-gate, model-check, board-gate, env-check
```

`hooks.disable`, the protect lists and the gate settings are read from the **trusted copy** of the profile, not from the
working tree alone, so a session cannot switch a guardrail off by editing its own files, moving a local ref or repointing
origin (S1, S18, S19). The trusted copy is the profile on the **remote's default branch**, the one `git ls-remote --symref
<origin url> HEAD` reports — never the working tree's `git.main_branch`, which any branch can set. Its commit is fetched when
missing (`git fetch --no-tags <origin url> +refs/heads/<default>:refs/tld/trusted`) and the result is cached for ten minutes
in `<git dir>/tld/trusted.json`: origin's URL, the default branch and the commit SHA. The profile is read from that SHA, and
`refs/tld/trusted` must still point at it. The hook's git calls run with `GIT_NO_REPLACE_OBJECTS=1`, without hooks and
without the `ext::` transport, and ignore `GIT_DIR`-style variables.

**The trusted copy is resolved, not raw.** The default branch's profile goes through the same resolver as the working copy
(`tld.profile.resolve.for_hook`): its own keys over the base it pins over the built-in defaults, with the files that decide
the defaults read at the trusted commit, never the working tree. **The base is read from the cache only.** A hook never
fetches (the trust lookup already spends up to 12 of the 15 seconds a hook may take). When the base is not cached, nothing from
it applies: `hooks.disable` is the repository's own list, protect lists are the built-ins plus the repository's, the gates
follow the defaults (on), and the notice says `the base <source>@<sha7> is not cached here; run tld profile validate to
fetch it`. That is more protection for `hooks.disable`, `protect_paths_allow` and the gates, but **less** for a base's own extra `hooks.protect_paths` entries, which do not apply until the base is cached (the trusted copy is resolved the same way, so the clamp does not restore them); `tld profile validate` (the playbooks' first step) fills the cache. A
planted file in `.git/tld/base/` is the same documented limit as `trusted.json`: `.git/tld/**` is always protected, and a
cache entry whose hash does not match is treated as missing.

**The clamp.** `merge.clamp(trusted, merged, branch)` takes the stricter of the working copy and the default branch's
resolved profile for every guarded key: `hooks.disable` is the trusted list (a branch cannot add a disable), a gate is on
when either copy has it on, `roles.posture.security` takes the higher rank, `hooks.protect_paths` the union,
`hooks.protect_paths_allow` the intersection with the trusted list, and every trusted `roles.required` entry keeps its
points and `blocking`. Each weakened key gets a warning, `toolkit.yaml: warning: '<key>' is weaker here than on <branch>
(the remote default branch); the <branch> value applies until this change is merged`. The profile is no longer protected,
so this is what keeps a phase worker from dropping a required role or turning a gate off for the final review. With no
trusted copy (no origin, offline) there is no clamp, the warning says `no trusted copy of the profile (<problem>); guarded
keys are taken from this working tree`, and the hooks keep the rule of the next paragraph. A branch that points `tld.extends`
elsewhere, or removes it, keeps its own non-guarded values; its guarded keys are still clamped.

The URL recorded at the first lookup is kept: when origin's URL (after `insteadOf` rewriting) is a different one later
— `git config remote.origin.url`, a `url.*.insteadOf`, a swap of remotes by renaming — the trusted copy is treated as
unavailable. (A person who really moved the repository deletes `<git dir>/tld/trusted.json`.) The destructive guards
also deny the commands that would do it: `git remote set-url|add|rename|remove` touching origin (either side of a
rename), `git config [set] remote.origin.url|pushurl`, `url.*.insteadOf` / `pushInsteadOf` writes and section renames
onto `remote.origin`, and `-c remote.origin.url` / `-c url.*.insteadOf` on a command. To keep the ref what the lookup
made it they deny writes to `refs/tld/*`, `refs/replace/*`, `refs/remotes/origin/<main>` and `refs/heads/<main>`
(`update-ref`, `branch -f`, `fetch` refspecs, `symbolic-ref`, a push to `.` or another local path, any push to
`refs/tld/`, `refs/replace/` or `refs/remotes/`), `git replace` except its listing forms, and shell writes into the git
directory's `refs`, `packed-refs`, `objects`, `info`, `hooks`, `config` and `tld`. When the working tree's `hooks`
section differs from the trusted one the guard shows a notice and applies only the stricter value.

When no trusted copy can be read — no remote, no network, no commit yet, a remote without a default branch, a moved
URL or ref — **nothing is disabled** and the protect lists are the built-in defaults plus the working tree's
`protect_paths` (an allow list is never taken from the working tree, so it can only add protection, never remove it).
A push or ref write is checked against every name the main branch may have: the working tree's `git.main_branch`, the
remote's default branch (remembered from the last lookup), the trusted profile's `git.main_branch` and the local
`origin/HEAD`; with an origin whose default branch is not known at all, also `main` and `master`. The GitHub rulesets
stay the control.

The list must be a list of names; anything else, in the working tree or the trusted copy, is a profile error (see
Parsing).

**Under a base.** A base that switches a hook or gate on, requires a role or protects a path expects the repository not to
weaken it unless the base lists the key in `tld.allow_override`. `tld profile validate` reports a refused override as an
error; the audit reports it as `profile-invalid-extends` (warn) and an allowed one as `profile-guarded-override` (info); the hooks do **not** re-check the base's floor at run time: they keep the stricter of the working copy and the
default branch's resolved profile, so a weaker value already on the default branch (or any value with no trusted copy)
stands until validate or the audit reports it. See [org-base.md](../guides/org-base.md).

It is a profile change: the pull request must name `.tld/toolkit.yaml` under Security, the clamp keeps the old value until it is merged, and a person reviews it. Prefer a narrower tool
first: `hooks.protect_paths_allow` for one more allowed path, a `secret-scan:allow` line mark for one false positive.
`no-merge`, `no-force-push` and `no-git-tag` have no narrower switch on purpose.

## Parsing and compatibility

How a command is parsed, and the commands of the playbooks the guards must allow, are in
[hooks-parsing.md](hooks-parsing.md).

## What the hooks do not protect

- **`board-gate` is a nudge:** a session that can write files can write its state file.
- **A second run of the same command.** No hook can see another session, so make-plan and implement check the tracking issue's comments and the board record themselves (`tld plan active-run`); two runs that start before the first one's start comment is visible can both pass the check, and a run that sits more than two hours without a comment or a board update counts as dead.
- **Sessions without the plugin.** Hooks exist only where `tld` is enabled. A session that does not load the plugin, a
  person at a terminal, another tool, and a CI job are not covered.
- **Branch protection and CI remain the hard enforcement.** Require a pull request, required reviews, status checks, no
  force pushes and no deletions on the main branch, and a release workflow that owns tags (`tld-main`, `tld-tags`).
  The hooks make the agent stop early; the rules make sure nothing gets through if the agent, a plugin setting or a
  hook is wrong.
- **Anything a parser cannot see.** The hooks read the command, they do not run it. Code the parser cannot follow —
  `python -c "os.system('git push --force')"`, a script file run with `bash script.sh`, a Makefile target — is **out of
  reach of the seatbelt** and deliberately not closed; the GitHub rulesets reject the push whatever launched it.
  Expansions are not evaluated (a variable spliced mid-word is not noticed, though a whole dynamic destination or command
  word is denied), and `curl` / `gh api` are checked only for the merge, approve, ref, contents and dispatch endpoints.
- **Writes the agent does not make through its tools:** a secret in Bash output or in a command line that is not written
  to a file, or in a commit message.
- **The base cache.** `<git dir>/tld/base/` holds the exact bytes of the pinned base. A session that can run a command can
  write there: a file whose hash does not match its record is treated as missing, but a session that rewrites both the file
  and its record is not seen. This is the same documented limit as `trusted.json`, and `.git/tld/**` is always protected
  against the edit tools. An uncached base drops the base's extra protect paths in a hook. Anyone who can merge in the base repository
  changes every repository after a pin bump; the audit treats the base repository like any other and a pin bump is a
  reviewed pull request.
- **Offline, the profile's workflows.** `release.workflow` and `git_ops.workflow` are protected in code only from the trusted
  copy; with none, the working copy names them (the fixed names `tld-land.yml`, `tld-release.yml` and `tld-git-ops.yml`
  stay protected). Per consumer, a trusted profile that is `None` or `{}` leaves a custom `release.workflow` unprotected (only the fixed names `tld-land.yml`, `tld-release.yml` and `tld-git-ops.yml` stay protected) while the gates stay on, and only the dod-gate falls back to the working copy, and only when the trusted profile is not a mapping (an empty `{}` is used as is).
- **Known limits of the base work** (also: without a trusted copy a branch can switch a gate off in its own working copy, `tld roles required` has no trusted floor when no default-branch copy is reachable, `deps_prepare` and `release_prepare` still ignore a missing base, and the Security-line markup refusal is best-effort) (recorded as open items of plan 90): the commands that setup copies from CI into
  `verify.fast` and `verify.dod` are not confirmed first and `verify.fast` runs before the pull request exists; the
  `tld-git-ops.yml` workflow does not yet check that the repository GitHub returns for a renamed repository is the one
  requested (it edits a guarded workflow, so it is an owner decision); the trust lookup runs in repositories that never had a
  profile; and the dod-gate falls back to the working copy when no trusted copy is reachable.
- **A hook switched off** in the trusted copy of the profile on the remote default branch, or a profile edited by
  someone who may edit it. A branch that changes `git.main_branch` in its own working tree only adds a protected name:
  the trusted branch is the one the remote reports.
- **The first lookup.** The origin URL is recorded the first time a guard runs in a checkout, so an origin changed
  before that (by a person, or by a program the parser cannot see) is the one trusted. A later hidden change of the
  URL or of `refs/tld/trusted` only makes the trusted copy unavailable, which switches every guard on.
- **The plan-gate.** Subagent session ids and a scheduled task's stored prompt are unverified: either may be denied
  writes while the gate is on. Not seen: `tar x`, `unzip` and `rsync` destinations, and commands that change the tree
  without a visible target (`git stash pop`, `git reset --hard`, `git pull`, `git merge`, `git cherry-pick`, scripts).
  Accepted false deny: `git checkout <existing-file>` is read as a path. Not seen (allowed): `git checkout <name>` where
  the name is a tracked file deleted from the working tree (git restores it); `git checkout .`, `git checkout -- .` and
  `git restore .` (the repository root is not counted as a write, as before); an unresolved `$VAR` argument;
  `git checkout -f [<ref>]` and `git switch -f`, which discard uncommitted edits. Not covered: `create_pull_request`, `gh api` contents
  calls. A cloud session may not load plugin hooks.
- **A hook that has a bug.** The destructive hooks fail closed; the others fail open.

## Installing and checking

Requirements: `python3` 3.11 or newer and PyYAML on the session's `PATH`; the hooks use nothing else. Without PyYAML the
hooks behave as if there were no profile (the reason is `PyYAML is not installed`), so the destructive hooks deny every
`git push` that needs `git.main_branch`, while `protect-paths` and `dod-gate` fall back to their defaults or do nothing.

To confirm the hooks are loaded in a session, run `/hooks` and look for the `tld` entries, or run
`git tag probe`: with `no-git-tag` active the call is denied with `tld no-git-tag: blocked` and no tag is created.

Loading the hooks from plugins that a Claude Project syncs into a cloud session is **not verified end to end** (see
[delivery.md](../guides/delivery.md)). The tests exercise the scripts directly, not Claude Code's loading of `hooks.json`.

## Tests

`python -m pytest tests -q -n auto --dist worksteal` covers each hook with a table of allowed and denied inputs (including the bypass forms above), run
through the same code path as the script (JSON in, exit code and stderr out), plus a subprocess contract test per script. Tokens in the
`secret-scan` tests are assembled at run time, so the repository never contains a credential-looking string.
