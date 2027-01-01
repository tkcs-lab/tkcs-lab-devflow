# The `tld` command line

Every toolkit script is reached through one command, `tld <group> <command> [args...]`. Each command hands
its arguments unchanged to the `main(argv)` of one module in `src/tld/`, so the arguments, output and exit
codes are those documented in the module's docstring. `tld --help` lists the commands and
`tld <group> <command> --help` prints a command's own help.

How to run it:

- From a checkout: `cli/tld ...` (puts `src/` on `sys.path`; Python 3.11+ and PyYAML).
- Installed: `pip install .` gives the console script `tld`.
- In the Claude Code plugin: `"${CLAUDE_PLUGIN_ROOT}/cli/tld" ...` (the plugin is sourced from the repository
  root). The hooks run `adapters/claude/hooks/<name>.py`, thin shims over the same modules.

The playbooks call these commands as `tld ...`; `tests/core/test_contracts.py` checks that every call in
`playbooks/` and `adapters/` names a command below with flags its `--help` lists. `tld <group> <command> --help` never
runs the command, also for the commands without their own argument parser (`dod exempt`, `guard allow-*`, the survey
modules). `tld --version` prints the running version, the one a profile's `tld.version` is checked against.

## Commands

| Command | Module | What it does |
|---|---|---|
| `tld profile validate [PROFILE] [--resolved] [--explain] [--ref REF] [--no-file-checks] [--root DIR]` | `tld.profile.validate` | resolve a profile (default `.tld/toolkit.yaml`: its org base, the built-in defaults and the default branch's guarded keys) and validate it against `schema/profile.schema.json`; `--resolved` prints the result, `--explain` prints each value with its source, `--ref REF` reads the profile and the files that decide the defaults from that git ref |
| `tld profile base check FILE` | `tld.profile.base` | check a base file (size, UTF-8, no anchors, allowed keys only, no chaining, no credential) before it is tagged; prints `base: OK` or the refusals (exit 1) |
| `tld profile base fetch [PROFILE] [--ref REF]` | `tld.profile.base` | fetch the base a profile extends (`tld.extends: <owner>/<repo>/<path>@<40-hex commit>`) by commit into `<git common dir>/tld/base/` and cache it; prints `no base` without `extends`; `--ref REF` reads the profile from that git ref of the current repository (for example the default branch, whose base the trusted copy needs) |
| `tld profile base latest SOURCE` | `tld.profile.base` | print `{"sha", "tag"}` of the newest version tag whose commit has `<owner>/<repo>/<path>`, else the default branch head and a null tag |
| `tld profile patch set-block PROFILE roles\|docs.website PROPOSAL [--answers F] [--write [--yes]]` | `tld.profile.patch` | merge the survey's proposal with the human's answers into one block; prints the diff, writes a changed block only with `--yes` (exit 4 otherwise), a block neither has is a no-op |
| `tld profile patch diff PROFILE PROPOSAL [--root DIR]` | `tld.profile.patch` | new, changed, same and stale keys of a proposal |
| `tld profile survey [ROOT] [--base FILE]` | `tld.profile.survey` | the survey and proposal behind `/setup`; `--base FILE` is a cached base profile (read-only, never fetched): its bot login is left out of the code owners and the proposal omits every key the base sets |
| `tld profile survey-docs [ROOT]` | `tld.profile.survey_docs` | the docs part of the survey |
| `tld profile survey-signals [ROOT]` | `tld.profile.survey_signals` | the signals part of the survey |
| `tld profile survey-proposal SIGNALS.json` | `tld.profile.survey_proposal` | turn survey signals into a proposal |
| `tld plan validate-manifest PLAN [--profile P] [--ref REF] [--base REF]` | `tld.plan.manifest` | validate a plan's implementation manifest; `--ref` is the branch the plan file is on: only `<main>` or the manifest's own `feature_branch` (`plan/<slug>` deprecated); `--base` checks that every version 2 `read` file exists at that commit, or is edited by a phase it depends on, or is in the plan's own bundle |
| `tld plan deviations init\|add\|check` | `tld.plan.deviations` | the orchestrator-owned `deviations.md` next to a plan: `init --plan --out` writes a pending section per phase, `add --file --section --tag (--text\|--none)` records one line, `check --file --plan [--done\|--all] [--scope-results]` lists pending sections and unrecorded out-of-scope paths |
| `tld plan summary-check FILE --kind plan\|issue\|pr [--deviations FILE] [--findings N] [--changed FILE]` | `tld.plan.summary` | checks the `## Summary` of a plan, a tracking-issue body or a pull-request body: placement, labels in order, word limit 350 / 350 / 175, hidden markup, and with `--deviations` that `None.` is not claimed over a non-empty deviations file, and with `--findings N` (only `--kind pr`) it checks the `## Non-blocking findings` section: exactly N rows, each fixed with a commit sha or declined with a reason; with `--changed FILE` (only `--kind pr`; one path per line) the `**Security:**` label must name every `.github/workflows/` and `.tld/toolkit.yaml` file the list holds; prints `summary: <problem>` lines (exit 1) or `summary: OK (<n> words)` |
| `tld plan handover FILE --kind plan\|issue --repo OWNER/NAME --plan-slug SLUG [--issue-url URL] [--plan-url URL] [--spec-url URL] [--command-prefix PREFIX]` | `tld.plan.handover` | prints the board hand-over of a finished plan as JSON: the `## Summary` word for word, the slug, the links and `<prefix> <plan URL>`, checked by the status-record rules and by the secret scan (every field, no `secret-scan:allow` opt-out); `--command-prefix` needs `--plan-url`; problems are `handover: <problem>` lines on stderr with nothing on stdout (exit 1), usage errors exit 2 |
| `tld plan scope-check check\|disposition\|record\|section ...` | `tld.plan.scope` | scope-drift checks of `/implement` |
| `tld plan check-url URL [--repo O/N] [--main B]` | `tld.plan.phases` | accept a plan URL `.../<plan-dir>/<n>/plan.md` only on this repository's main branch or a `<type>/<kebab>` feature branch (S14); `--plan-dir` (default `docs/plans`) names the plan directory; `plan/*` refs are deprecated (warning on stderr); prints owner, repo, ref, path, legacy |
| `tld plan check-commands PLAN --profile P` | `tld.plan.phases` | which `verify_after_merge` commands the profile trusts (a verify entry, a `verify.after_merge_allow` prefix, a `ci.dispatchable` dispatch); prints `{"trusted", "unknown"}` (S14), and the commands of the phases' verify entries |
| `tld plan branch-name --plan-slug S \| --review-slug S \| --manifest PLAN [--phase ID [--rev N] \| --fix N]` | `tld.plan.phases` | the branch names of the playbooks (C12) |
| `tld plan phase-status PLAN [--ref R] [--running ID]... [--approved ID]... [--repo DIR]` | `tld.plan.phases` | done (by `Plan-Phase` trailers on the branch's own, unreverted commits), approved (`Plan-Gate-Approved` trailers or `--approved`), gated, ready, waiting phases and the ones to start, as JSON |
| `tld plan scopes PLAN [--base REF] [--repo DIR]` | `tld.plan.phases` | the literal edit and read scopes of every phase of a manifest, as JSON; `edit` from the phase's `edit` list or its literal `touches`, `read` from its `read` list or its `Read first:` line; `--base REF` drops a version 1 `Read first:` path absent at REF (unless a phase it depends on edits it); `--repo DIR` is the checkout git runs in (default: the current directory) |
| `tld plan record-items PLAN [--add ID[=TITLE]]... [--check RECORD]` | `tld.plan.record_items` | prints the run record's items as one JSON list (every manifest phase, `final-review`, then each `--add`), or with `--check` (a record file, `-` for stdin) prints `items: missing <id>` per absent item (exit 1) or `items: ok (<n> expected)` (exit 0); exit 2 on bad input or an invalid or duplicate id |
| `tld plan active-run --kind make-plan\|implement --comments F --bot L [--record F --plan-slug S] [--self ID] [--now ISO] [--max-age-minutes N]` | `tld.plan.active` | is another run of the same plan or issue alive: `none`, `own`, `stale` (exit 0) or `active` (exit 4), from the tracking issue's comments and the board record |
| `tld roles required --profile P --at POINT [--changed F]` | `tld.roles.dispatch` | the roles required at a point, with their mode, as JSON |
| `tld roles verify --required F --report F` | `tld.roles.dispatch` | check a report against `tld roles required` |
| `tld roles reflektor-prepare --dest DIR --repo CLONE --base BASE` | `tld.roles.reflektor` | download the pinned Reflektor release (size and sha256 checked), refuse a repository whose .reflektor.json is not plain, unpack it; prints the path and the node path |
| `tld roles reflektor-check --report FILE --root CLONE` | `tld.roles.reflektor` | refuse a Reflektor report whose paths leave the clone |
| `tld roles reflektor-html (--file FILE \| --send --answer FILE --dest DIR)` | `tld.roles.reflektor` | add a Content-Security-Policy to a Reflektor page and check it against the pinned viewer; each literal secret-scan allow mark is replaced by `[secret-scan mark removed]`; --send checks a saved answer's page and copies it |
| `tld roles section --report FILE` | `tld.roles.section` | print the role report's change-report block, cleaned for a pull request body; exit 3 when there is none |
| `tld roles page-note --stage role\|check\|board\|send [--stderr FILE] [--sent]` | `tld.roles.page_note` | print the one line that says the HTML change report page was not stored, and why; built from fixed text, a known reason and a status |
| `tld roles change-report --report FILE [--note FILE]` | `tld.roles.page_note` | print the change-report block with the page note as its first line. Without a note, the output is that of `section --report`, except that block lines that look like a page note (the exact phrase and its spelling variants: case, spacing, markup, look-alike letters, digits and symbols; not paraphrases) are replaced by one fixed line `(a line that looked like a page note was removed)`. The block is cleaned and refused exactly as `section --report` does (same exit code and message). Exit 1 when the report file cannot be read (`tld roles: cannot read '<file>'`, as `section`), or when the note file exists but is not a page-note line, is longer than 1000 bytes or cannot be read; a missing or empty note file counts as no note; with a note and no usable block the note is printed alone and the exit code is 0 |
| `tld dod exempt` | `tld.dod.gate` | mark this checkout's session exempt from the dod-gate hook |
| `tld guard allow-profile` | `tld.guard.protect_paths` | let the session edit the profile for the next 2 hours |
| `tld guard allow-workflow-install FILE...` | `tld.guard.protect_paths` | let the session write `tld-land.yml` / `tld-release.yml` for the next 15 minutes |
| `tld guard allow-git-ops` | `tld.guard.protect_paths` | let a git-ops dispatch with `dry_run` false through for the next 10 minutes |
| `tld guard allow-release WORKFLOW-FILE` | `tld.guard.protect_paths` | let a dispatch of the release workflow with `dry_run` false through for the next 10 minutes |
| `tld guard allow-plan` | `tld.guard.protect_paths` | let every session in this checkout edit files for 8 hours (a plan-gate marker for /implement workers) |
| `tld guard end-allow` | `tld.guard.protect_paths` | end the profile, workflow-install, git-ops and release markers; it does not end the plan marker |
| `tld board server [--host H] [--port N] [--db F] [--insecure-cookie] [--api-port N] ...` | `tld.board.server` | serve the board: status records, asks, the owner's page ([board-server.md](../guides/board-server.md)) |
| `tld board backup backup\|verify\|restore ...` | `tld.board.backup` | consistent backup, verification and restore of the board database (online SQLite backup, mode 0600, atomic no-clobber publication, schema ceiling capped at the supported schema, offline-only restore); exit 1 refused, 2 bad command line |
| `tld board client health\|list\|get\|set\|delete\|put-report ...` | `tld.board.client` | status records on the board server |
| `tld board usage FILE\|- [--source final\|scheduled]` | `tld.board.usage_client` | send the newest rate-limit reading to the board's Usage page; exit 3 no board, 1 refused or not understood |
| `tld board ask-digest --repo OWNER/NAME [--since ISO] [--file FILE\|-] [--vocab FILE] [--now ISO]` | `tld.board.ask_digest` | digest the asks of one repository into clusters of similar questions (counts only for other projects); exit 3 no board, 1 the board, the file or the vocabulary cannot be read |
| `tld board ask FILE\|- [--fallback-issue O/R[#N]] [--mention LOGIN] [--profile P]` | `tld.board.inbox` | post an ask and print its id; exit 3 no board, 5 the fallback comment body is on stdout |
| `tld board answers ID [--wait S] [--interval S]` | `tld.board.inbox` | print the answers JSON; exit 3 still open, 4 cancelled; with --wait, an unreachable board is retried until the wait ends |
| `tld board answers --from-issue COMMENTS.json --ask FILE --self LOGIN [--owner LOGIN]... [--repo O/R] [--profile P]` | `tld.board.inbox` | the answers in the owner's (`--owner`, else `git.owner_login`, else the repository owner) or an admin's replies to a fallback comment, never `--self`'s (required); exit 3 incomplete, 2 no `--self` or no owner |
| `tld board answers --from-reply REPLY\|- --ask FILE` | `tld.board.inbox` | the answers in the owner's reply in the conversation; exit 3 incomplete, 2 with an id or --from-issue, or without --ask |
| `tld board cancel ID` | `tld.board.inbox` | cancel an open ask |
| `tld board ask-text FILE\|- [--id ID]` | `tld.board.inbox` | the ask as a chat message an attended session shows; the owner may answer there |
| `tld board validate-ask FILE` | `tld.board.ask` | validate an ask (`schema/ask.schema.json`) |
| `tld board mcp-stdio` | `tld.board.mcp_stdio` | MCP stdio bridge to the board server (the `tld-board` MCP server) |
| `tld board stale [FILE] [--now T]` | `tld.board.stale` | print the ids of hidden and dismissed status records |
| `tld board resolve FILE\|- --now T --reason TEXT` | `tld.board.resolve` | clear needs_you of a record whose pull requests are all merged or closed |
| `tld board build --title T --out F ...` | `tld.board.build` | build the self-contained board page |
| `tld board validate-record FILE [--doc-id ID]` | `tld.board.record` | validate a status record |
| `tld board project-slug OWNER/NAME` | `tld.board.record` | the project slug of a repository, the only `project` a record may have |
| `tld board record-id --repo OWNER/NAME (--run --plan-slug SLUG \| --command CMD (--session ID \| --unattended))` | `tld.board.record` | the document id of a status record: `<project>--run--<plan>`, `<project>--<command>--<session tail>`, or `<project>--<command>` when unattended |
| `tld research check-prompt FILE [--forbid TEXT]...` | `tld.research` | check a research prompt (length, sections, secrets, board values) before it is posted; exit 1 lists the problems |
| `tld research report --id ID --reply FILE\|- [--rest FILE]` | `tld.research` | the marked research report from the owner's reply; exit 3 no complete report, 1 wrong id, too long or no Answer line, 2 an unreadable reply, a bad --id or an unwritable --rest; --rest gets only the lines before the first start line (what follows a report may be web text) |
| `tld ops land-order [FILE] [--max N]` | `tld.ops.land_order` | order the open pull requests for `/land` |
| `tld ops pick-release --pattern RE ...` | `tld.ops.pick_release` | pick the newest eligible release tag |
| `tld ops native-report --state DIR [--json]` | `tld.ops.native_report` | read-only report of native attempts: delivered, integrated_undelivered, contained, interrupted, infrastructure, failed; usage per phase and limits proposed from delivered attempts |
| `tld ops release-prepare [--version X.Y.Z \| --bump patch\|minor\|major] [--date D] [--write] [--check [--base REF]]` | `tld.ops.release_prepare` | prepare a release: without a version print the current version, the candidates and the unreleased entry; with one (and `--write`) bump `release.version_files` and open the changelog's version heading; `--check --version X.Y.Z` verifies it, with `--base` also that only the changelog and the version lines changed since REF; exit 1 a problem, 2 a usage error |
| `tld ops release-check [--checks FILE\|-] [--status FILE] [--self NAME]... [--sha SHA]` | `tld.ops.release_check` | judge the check runs (and, with `--status`, the combined commit status) of a commit by the rule the `tld-release` workflow applies: the first line says `green`, `waiting` or `red`, then one `red:` or `waiting:` line per check; exit 0 green, 3 nothing red but a check still running, 1 red, 2 a usage error or unreadable input |
| `tld ops upstream-sync plan\|prepare ...` | `tld.ops.upstream_sync` | sync a fork to an upstream release |
| `tld ops deps-prepare --base REF --branch NAME --group REF... [--bot-ref REF...]` | `tld.ops.deps_prepare` | combine dependency update groups onto one local branch, lockfiles left for the lock commands; exit 3 nothing applied |
| `tld ops deps-body FILE` | `tld.ops.deps_body` | render the combined dependency pull request body from validated entries |
| `tld ops repo-admin validate-policy\|whoami\|audit\|apply\|latest-pin ...` | `tld.ops.repo_admin` | audit and update organisation and repository settings |
| `tld ops docs-index check\|inventory\|guide\|move ...` | `tld.ops.docs_index` | the docs index rules, doc moves and reading guide (`move` also rewrites the profile's paths; a dry run unless `--apply`; `guide` writes the entry file's reading guide only with `--write`) |
| `tld ops spec init\|new-change\|list\|validate\|archive [--profile FILE] [--root DIR]` | `tld.ops.spec` | the pinned OpenSpec CLI (installed once per `spec.version` into the cache, run with an allowlisted environment) |
| `tld ops sysml new-change\|check\|render\|archive [--profile FILE] [--root DIR]` | `tld.ops.sysml` | the architecture model in a documented subset of the SysML v2 notation: create and check a change, draw `docs/architecture.svg` and `docs/architecture.md`, archive a change into the model (pure Python; exit 1 findings or drift, 2 cannot run) |
| `tld install opencode apply [--dry-run] [--allow-downgrade] [--break-lock] \| check [--strict] \| remove [--break-lock] --target DIR` | `tld.install.opencode` | install, check or remove the namespaced `tld-` OpenCode skills, agents and commands in a configuration directory, with a manifest `tld-assets.json`, one exclusive writer lock and a recovery journal; refuses collisions before writing; `check` never writes, exits 3 when nothing is installed and with `--strict` also fails on a tld version that differs from the installed assets |
| `tld migrate [ROOT] [--write] [--defaults] [--answers FILE]` | `tld.ops.migrate` | move a claude-toolkit (devflow) repository to tld: prints the plan, `--write` applies and stages it, then validates the profile and prints the owner's checklist; it never follows a symbolic link; `--defaults` is the second mode, for a repository already on tld: it finds a docs index, ADR directory or similar file off its default path and, with `--write`, applies the answers in `--answers FILE` (a JSON mapping from each question id to its answer) ([migrating-from-claude-toolkit.md](../guides/migrating-from-claude-toolkit.md)) |
| `tld version show`, `tld --version` | `tld.cli` | print the running tld version |

## Migration from devflow

The scripts of the former `devflow` plugin (claude-toolkit) map to these commands:

| Old script | New command | New module |
|---|---|---|
| `scripts/validate_profile.py` | `tld profile validate` | `src/tld/profile/validate.py` |
| `scripts/profile_patch.py` | `tld profile patch` | `src/tld/profile/patch.py` |
| `scripts/profile_survey.py` | `tld profile survey` | `src/tld/profile/survey.py` |
| `scripts/survey_docs.py` | `tld profile survey-docs` | `src/tld/profile/survey_docs.py` |
| `scripts/survey_signals.py` | `tld profile survey-signals` | `src/tld/profile/survey_signals.py` |
| `scripts/survey_proposal.py` | `tld profile survey-proposal` | `src/tld/profile/survey_proposal.py` |
| `scripts/validate_manifest.py` | `tld plan validate-manifest` | `src/tld/plan/manifest.py` |
| `scripts/scope_check.py` | `tld plan scope-check` | `src/tld/plan/scope.py` |
| `scripts/agents.py required\|verify` | `tld roles required\|verify` | `src/tld/roles/dispatch.py` |
| `hooks/dod_gate.py --exempt` | `tld dod exempt` | `src/tld/dod/gate.py` |
| `hooks/protect_paths.py --allow-profile` / `--end-allow` | `tld guard allow-profile` / `end-allow` | `src/tld/guard/protect_paths.py` |
| `scripts/board_server.py` | `tld board server` | `src/tld/board/server.py` |
| `scripts/board_client.py` | `tld board client` | `src/tld/board/client.py` |
| `scripts/board_mcp_stdio.py` | `tld board mcp-stdio` | `src/tld/board/mcp_stdio.py` |
| `scripts/board_stale.py` | `tld board stale` | `src/tld/board/stale.py` |
| `scripts/build_board.py` | `tld board build` | `src/tld/board/build.py` |
| `scripts/validate_status_record.py` | `tld board validate-record` | `src/tld/board/record.py` |
| `scripts/board_store.py`, `scripts/board_mcp.py` | (library) | `src/tld/board/store.py`, `src/tld/board/mcp.py` |
| `scripts/land_order.py` | `tld ops land-order` | `src/tld/ops/land_order.py` |
| `scripts/pick_release.py` | `tld ops pick-release` | `src/tld/ops/pick_release.py` |
| `scripts/upstream_sync.py` | `tld ops upstream-sync` | `src/tld/ops/upstream_sync.py` |
| `scripts/repo_admin.py` | `tld ops repo-admin` | `src/tld/ops/repo_admin.py` |
| `scripts/docs_index.py` | `tld ops docs-index` | `src/tld/ops/docs_index.py` |
| `scripts/review_decisions.py` (+ `.html`) | removed: the decisions are a board ask (`tld board ask`) | |
| `hooks/no_merge.py`, `no_force_push.py`, `no_git_tag.py`, `secret_scan.py`, `protect_paths.py` | hook entries `adapters/claude/hooks/<name>.py` | `src/tld/guard/<name>.py` |
| `hooks/dod_gate.py` | hook entry `adapters/claude/hooks/dod_gate.py` | `src/tld/dod/gate.py` |
| `hooks/_common.py`, `_shell.py`, `_gitgh.py`, `_gitcfg.py`, `_ansi.py`, `_wrappers.py` | (library) | `src/tld/guard/_<name>.py` |
| `schema/*.json`, `templates/*`, `board/board.html`, `board/rules.js` | (data) | `src/tld/schema/`, `src/tld/templates/`, `src/tld/board/web/` |
| `board/Dockerfile` | (image) | `deploy/board/Dockerfile` |

The names changed with the move: `.claude/toolkit.yaml` is now `.tld/toolkit.yaml`, the plugin and skill
namespace `devflow:` is `tld:`, the environment variables `DEVFLOW_*` are `TLD_*`, the workflow templates
`devflow-*.yml` are `tld-*.yml`, the hooks' state lives under `.git/tld`, and the MCP server is `tld-board`.
Nothing reads the old names; `tld migrate` rewrites them in a repository that still uses them.
