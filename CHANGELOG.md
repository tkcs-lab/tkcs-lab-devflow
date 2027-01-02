# Changelog

User-visible changes of tld (tkcs-lab-devflow). The release workflow (`.github/workflows/release.yml`) puts the
entry of the released version at the top of the GitHub release, above the list of merged pull requests.

## [Unreleased]

## [2.5.0] - 2027-01-02

### Added

- A central Linux host deployment for the board: `install.sh board-linux` installs `deploy/board-linux/compose.yaml` (shipped as the release asset `compose-linux.yaml`) into `/srv/tkcs/board`, publishing the owner's page on loopback 8787 and the agents' API on loopback 8788 from a digest-pinned image; local changes stay in `compose.override.yaml` and `.env` is never rewritten.
- `tld board backup backup|verify|restore`: consistent SQLite backups via the online backup API (mode `0600`), schema and column verification, and safe restore that installs a single verified snapshot and refuses to overwrite an existing database without `--force`. The board image ships the tool, and `docs/guides/board-linux.md` is the migration, backup and rollback runbook.
  - Verification checks the database header first so non-SQLite files consistently report `not a readable SQLite database`.
  - R2 correction: publication is atomic no-clobber (`os.link`), the schema ceiling is the newest schema this code supports (no `--max-schema` can authorize a newer one, and genuinely older table layouts are refused with a documented source-upgrade path), and `restore --force` is offline only — a target with `-wal`/`-shm`/`-journal` sidecars is refused, and the prior database is preserved in a unique private `.previous-<random>` directory. The runbook uses only the pinned helper container for old images (no stdlib fallback), inventories live sources by snapshot, and restores/verifies offline before startup.

## [2.4.1] - 2026-12-29

### Changed

- A verification call that gives no result of the command now stops the run for a person (issue 154): runner status 197, a runner that cannot be executed or is killed, or no result within the time limit. No retry starts and no baseline or check result is stored. A verification command that runs into the time limit was a failed check before and now stops the run, on both routes. `tld ops native-report` has a new class `infrastructure`, and a completed turn that was never judged is `interrupted` instead of `failed`. A runner of your own must follow the status rules in `docs/guides/opencode-workers.md`.
- This repository's tests run in parallel (`pytest-xdist`) and in two tiers: `verify.fast` leaves out the tests marked `slow`, `verify.dod` and CI run everything. The full suite takes about 5 minutes on four CPUs instead of about 33. A deployed verification seed must be rebuilt (issue 155): it has to hold `pytest-xdist` and `execnet` (`tools/verify-seed/build`), and `verify_seed_sha256` is set to the new digest. The dod gate reads `verify.dod` from the default branch, so an open branch must merge main first: without `pytest-xdist` in its `tests/requirements.txt`, `-n auto` fails there.

### Fixed

- A native run whose plan has a phase with the id `stop` can be resumed; before, `--resume` refused it.
- The verify runner's acceptance script no longer reports a pass for `cancel` and `detached_child` when it looks before the leftover process shows its command line (issue 155).

## [2.4.0] - 2026-12-26

### Added

- A deployable sandbox runner for native verification (issue 153), `deploy/verify-runner/`: a client for the controller container, a socket-activated host launcher that accepts only the configured controller container and runs each `worker-verify` call in a throwaway Docker container (no network, no capability, read-only root, one systemd slice for CPU, memory and processes, a size-limited volume for scratch), an installer, a Compose override, an acceptance script and the guide `docs/guides/verify-runner.md` with its adversarial procedure, rollback and deployment blockers. Nothing is installed or started by the repository.

### Changed

- This repository's test run deletes the temporary files of passed tests (`tmp_path_retention_policy = "failed"`), so the suite fits the runner's scratch limit, and the seed-tool tests use the interpreter that runs them.

## [2.3.0] - 2026-12-24

### Added

- Native OpenCode runs get deterministic reliability and supervision (issue 150): an optional digest-pinned offline verification seed (`verify_seed`, `verify_seed_sha256`, `tools/verify-seed/`, `python -m tld.workers.verify_seed check`), a self-contained stored phase brief, a local model identity check and a stop for forbidden completed actions, progress records in `<state>/supervision/` with optional enforcement and cumulative phase budgets (`supervision`), one seeded retry after a compaction output-limit failure, `implement.py --runtime native --phase-eval` for a single phase that is never published, and `tld ops native-report`, which separates delivery from containment.

### Changed

- Every native run now builds a phase brief that needs one `Cross-cutting requirements` subsection in the plan, checks the answering model against `local_models`, stops for a human on a forbidden completed tool call, and starts no new attempt for a phase until the earlier session is shown finished (otherwise a stop for a human; `no_progress`, `limit_exceeded`, `capability_violation` and `compaction_failed` then become outcome `unsettled`, the other outcomes keep their name). The run guide and the architecture document describe the new behavior.
- The native configuration now requires `runner`, the administrator-provisioned runner: every verification command, the baseline run, `verify_seed check` and every seed preparation (a worktree's included) run through it in `worker-verify` mode, never as a plain child of the controller, and a native run without a usable runner is refused before the approval is read and before any ledger exists. Its isolation is a deployment acceptance blocker in the run guide.
- Native role and review turns work in a snapshot under `<worktree_root>/.snapshots`, which the separately contained OpenCode server can read; a snapshot changed during the turn fails it, and it is removed afterwards.
- `OPENCODE_PASSWORD` is forwarded to the native `opencode run` and `session export` clients only, never to verification or preparation commands.
- A native proposal or report needs the same terminal server evidence as settlement (this session and directory, a last `idle` message with a terminal outcome, idle time not before busy time) plus outcome `succeeded`.
- The native capability check fails closed where evidence cannot be read: a completed tool without a name, an unparsable event showing a completed tool outside the allowlist, and an export it cannot check end the turn `capability_violation`; a violation found in a later export is kept, a foreign model joins the violation text instead of replacing it, and a cancel no longer retypes a violation or rejection as `cancelled`.
- `tld ops native-report` counts an attempt's usage only from its own final supervision snapshot (version, run, attempt and session, stage `end`); other snapshots are unknown.
- `tools/verify-seed/build --hashes <manifest>` downloads the seed wheels in pip's hash-checking mode against an operator-supplied manifest (pip and setuptools included) and fails closed on a mismatch; the seed's `PROVENANCE` says whether it was hash-checked.

### Fixed

- The native checkpoint line on stderr is written by its own thread, so a stderr consumer that stops reading no longer blocks a turn, a cancel or shutdown.
- The board server frees its report upload slot before it writes the reply, so an immediate next upload is no longer refused as busy.
## [2.2.0] - 2026-12-22

### Fixed

- A native OpenCode turn is accepted only when the process exits 0, the output ends with `step_finish` of reason `stop` and the server export reports `succeeded`; an unfinished or truncated turn is `incomplete` and yields no proposal.

- A native turn killed at the output cap (or left incomplete or unconfirmed) is recorded as a possibly active session with its session, worktree and outcome, and `--resume` stops at the `orphan session recovery` gate instead of retrying silently.

- The native shared-state comparison hashes the contents of the Git config, exclude, attributes and hooks instead of hook names and sizes, and never reads through a symlink; it remains a detective consistency check, not isolation.

### Added

- A native OpenCode runtime for `implement.py` (`--runtime native`, `--native-config`, `--resume`): linked worktrees, the persistent server with the local model, recorded and confirmed sessions, scratch-copy verification and recovery of an interrupted run; the `tld-implementer` agent asset; and the operator guide `docs/guides/opencode-native-run.md` (issue 143).

## [2.1.0] - 2026-12-21

### Added

- `tld install opencode apply|check|remove` installs namespaced tld skills, agents and commands in an OpenCode configuration directory, with a manifest, collision refusal, a writer lock, interrupted-apply recovery and a Docker deployment runbook; the wheel now ships the playbooks, role cards, checklists and stack guides; `check` accepts administrator-owned folders that are not writable by group or others, so `coder` can check a read-only mount, while `apply` and `remove` still require the running user to own them (#133).
- A deterministic local implementation controller for approved plans, with parallel phase workers, a private ledger, final review and DoD, and one attended pull request.
- A reusable local worker controller for OpenCode 1.19.6 with scoped Git proposals, fresh read-only reviews and helpers, required-role checks, bounded execution and cancellation.
- Attended OpenCode Plan sessions can submit, revise and approve full TLD plans in a local controller. Approval binds the exact plan and its change artifacts to the trusted base, profile, repository and feature branch.

- An attended OpenCode Build quick route with scoped native approval, a pre-action bridge to the shared guards, isolated verification and review, local status and one pull request for human review.
- A Linux installer for the OpenCode 1.19.6 foundation, with read-only Plan and Build, a local Bifrost sample, and a runtime compatibility matrix.
- `/tld:open <what to do>` opens the plan gate for the session without a plan, for an operational or one-off task (a branch delete through git-ops, a clone, an issue). The hook cannot tell a typed prompt from a scheduled task's stored prompt, so the rule is "a prompt that starts with `/tld:open`". The runtime map has a `gh api` (REST) form for each GitHub action, for sessions without the GitHub MCP tools (#115).
- `tld ops docs-index guide` writes a short reading guide into the entry file from the profile (which source answers which question, what to skip); docs init writes it, a plan's last phase adds it, docs tidy refreshes it, and `tld ops docs-index check` warns when it is out of date (#94).
- Plan manifest version 2: per-phase `edit`, `read` and `verify` entries, validation messages for malformed plans, `tld plan scopes` to derive the literal scopes, and phase `verify` commands in `tld plan check-commands`. Version 1 plans are unchanged (#132).
- A Claude plan can be approved for the local controller (`plan.py --approve-plan`): the approval binds the plan commit, its manifest and the base, and `implement.py` starts from that commit without a hand-written scopes file (#132).

### Changed

- The plan gate opens for every tld command and skill except `ask` and `runtime`, not only the plan-starting ones. In a closed session `git checkout <ref>` and `git checkout -b <new> [<start>]` are allowed when the one word named is plainly a ref and not a path. The gate's context sentence and deny text no longer say that every writing command is forbidden: work outside the repository is not blocked, and a prompt that starts with `/tld:open` opens the session without a plan (#115).

## [2.0.0] - 2026-11-30

### Added

- One org base profile: a repository extends it with `tld.extends: <owner>/<repo>/<path>@<40-hex commit>` and writes only `verify.fast` and `verify.dod` (a minimal profile) plus what is its own. The base takes only allow-listed keys, is pinned by a full commit (a version tag's commit or an ancestor of the default branch head), is cached under the git directory, and is refused when it holds token-like text, anchors or aliases. `tld profile validate` refuses (and the audit reports) a repository that weakens the base's guarded keys (hooks, protect lists, gates, security posture, required roles) unless the base lists them in `tld.allow_override`. A profile with `tld.extends` needs tld 1.7 or later. See docs/guides/org-base.md.
- `tld profile base check FILE`, `fetch [PROFILE] [--ref REF]` and `latest SOURCE` check a base file, fill the cache and print the commit and tag to pin.
- Built-in defaults replace most required profile keys: `git.branch_pattern`, `git.branch_types`, `git.merge_style` (`merge-commit`), `git.main_branch` (from `origin/HEAD`), `docs.must_read`, `stacks`, `land.max_prs` (10), `git_ops.repo` (`<origin owner>/git-ops`), `deps`, `spec`, `sysml` and `release.workflow` inside their sections (an empty `spec:` turns the feature on), and `docs.index`, `docs.adr_*`, `docs.changelog`, `admin.policy` and `docs.website` when their file exists. `false` turns a defaulted feature off.
- `tld profile validate --explain` prints each resolved value with its source, and `--ref REF` reads the profile and the files that decide the defaults from a git ref.
- `tld plan summary-check --changed LIST` requires the `**Security:**` line of a pull request to name every workflow and profile file the pull request changes, and refuses risky markup in the Summary then; `implement` and `quick` pass it.
- `tld migrate . --defaults` finds a docs index, ADR directory or changelog off its default path and asks one batch: rename it (links are rewritten) or keep it with an explicit key. It also lists keys now equal to a default.
- `/tld:setup` takes `--base`, reads `TLD_BASE_PROFILE` or probes `<origin owner>/.github/tld/profile-base.yaml`, writes the pinned `tld.extends`, reads code owners, the version line and audit commands from the repository, and asks at most once (test commands it cannot find, a confirm per blocking role or audit command it proposes); the security posture is no longer asked.
- The org audit checks the base (`profile-no-extends`, `profile-invalid-extends`, `profile-pin-old` with a pin-bump pull request, `profile-guarded-override`), the merge settings against `git.merge_style` (`profile-merge-style`), the central git-ops repository (`git-ops-workflow`, `git-ops-allowlist`, `git-ops-environment`, `git-ops-token`) and where Actions secrets are held (`secrets_scope`).
- The admin audit has a `policy` check for an inherited policy: it reports what the run file or a repository override loosens, override problems, login changes and a whole old policy to convert (a pull request writes the minimal override). With `extends`, a ruleset without `required_status_checks` keeps the live checks, and a release workflow without parameters is neither installed nor rewritten. A proposed override lists no `required_status_checks` when the live `tld-main` ruleset already requires some (an explicit list would drop live checks and their app binding), and its pull request names each `path` workflow a proposed `workflows` list leaves out. The admin guide lists every subject of the `policy` check.
- The admin policy can extend a pinned shared base and a private organisation file (`extends: [<owner>/<repo>/<path>@<40-hex commit>, ...]`, read through the API with the owner's token), and each repository keeps a small override file with only its own differences. `tld ops repo-admin validate-policy` takes `--kind`, `--public`, `--resolved`, `--explain`, `--offline` and `--org-policy` with `--repo-name`; `tld ops repo-admin latest-pin <owner>/<repo>/<path>` prints the pin to write. Agent and reviewer logins are derived from the repository's profile (with a `login:derived:` warning) when the effective policy does not state them (the profile is also read to compare the reviewer with `git.bot_login`), a guarded setting that the organisation policy sets and an override loosens is held back and reported unless the run file's `repos.allow_loosen` allows it (a guarded key the organisation omits is not guarded), overrides of the logins and `release.environment` apply with a warning (a `release.environment` equal to the agent environment `tld-agent` is dropped), and an extended file or override that holds a credential, a per-repository or organisation-level key in the wrong place, or an irreversible switch is refused. The `policy` check proposes, as pull requests, an override written from the repository's merged pull requests, tags and manifest, and converts a whole old policy file; `--no-detect` skips the detection. Policies without `extends` behave as before. See docs/guides/admin.md.

### Changed

- The plan, board and definition-of-done gates are on by default for a repository with a profile; `enabled: false` turns one off (`tld profile validate` refuses that under a base that does not allow it; the hooks do not re-check the base). The dod-gate reads `verify.dod` and `max_attempts` from the default branch's profile when one is available.
- The profile and ordinary workflows are no longer on the default protect list; the release, land and git-ops workflows stay protected in code. A pull request that changes `.tld/toolkit.yaml` or a workflow names it under Security, and the security review treats such a diff as a trust-boundary change. Guarded profile keys are clamped to the default branch's resolved profile, with a warning.
- The messages for `/deps`, `/spec`, `/sysml`, a missing main branch, `/git-ops` and the admin audit changed (an empty section turns a feature on); the profile reference, hooks, setup and admin docs describe the resolved profile.
- `/tld:setup` no longer proposes `git.branch_types` or `git.merge_style`; `tld roles required` stops when the base, or the default branch's base, is not cached.

### Behaviour changes on upgrade

1. **Gates on.** `plan_gate`, `board_gate` and `dod_gate` are on for every repository with a profile and no `hooks` value. A session no tld command started cannot write; an editing session runs `verify.dod` at stop. Turn one off with `enabled: false` (`tld profile validate` refuses it, and the audit reports it, under a base without `tld.allow_override`; the hooks apply the resolved, clamped value).
2. **`docs.plan_dir`** defaults to `docs`, except a repository with a `docs/plans` directory resolves to `docs/plans`, so in-flight plans keep working. `tld migrate --defaults` writes the explicit key.
3. **`land.max_prs` is 10** (was: no cap). Write another number, or `false` for no cap.
4. **Protect list.** The profile and ordinary workflows are no longer protected by default; a repository with its own `hooks.protect_paths` is unchanged; `protect_paths_allow` entries for workflows become moot. Pull requests touching them must name them under Security.
5. **`git.merge_style`** is `merge-commit` unless written; a squash repository must write it. The audit checks the merge settings where its policy says so.
6. **`git.branch_types`** is no longer detected: `[feature, fix, chore]` unless written, and `validate-manifest` always checks it; `tld migrate --defaults` writes the types existing manifests use.
7. **Docs paths** apply when the file exists: an existing `docs/README.md` turns on the index steps, `CHANGELOG.md` the changelog line and version-heading guard, `docs/adr/` the ADR steps, `.tld/admin-policy.yaml` the audit, `scripts/build_site.py` the website. Each is turned off with `false`.
8. **Messages** change (see above); `deps`, `spec`, `sysml` and `release.workflow` default inside their sections.

### Fixed

- The Reflektor change report page is no longer refused when a changed file holds a line or paragraph separator (U+2028, U+2029), U+0085 or a vertical tab, form feed or 0x1c-0x1f control character; a window around each is scanned again the way the viewer shows it, so a credential split around the character is still refused (#105).

## [1.6.0] - 2026-11-25

### Added

- Board cards link the run's tracking issue (`issue #<n>`) for make-plan, implement, quick and a single-session prompt's worker; new optional `tracking_issue` field of a status record, and one rule for a board that does not know an optional field (#100).
- `tld roles page-note` and `tld roles change-report` print the page note and the change-report section with it as first line.
- `/tld:quick` runs one small change end to end without a plan: tracking issue, size check (a large change is refused and sent to `/tld:make-plan`), one worker, the final review, the fix round, dod and one pull request (#88).
- `tld plan summary-check --findings N` checks the pull request's `## Non-blocking findings` section.
- /deps opens one combined pull request per run (chore/deps-<yyyymmdd>) with every green update group, security updates first; red groups are left out and named, Dependabot pull requests are never pushed to or commented on (new: tld ops deps-prepare, tld ops deps-body).
- `tld ops release-check` judges a commit's check runs and status by the rule of the `tld-release` workflow (exit 0 green, 3 still running, 1 red).
- A done make-plan status record may carry an optional `handover` object (the plan Summary, the plan slug, links bound to the record's repository and the `/tld:implement <plan URL>` command). The record validator, and so the board server, checks it; records without it validate as before.
- `tld plan handover` prints the board hand-over of a finished plan or tracking-issue body as JSON: the `## Summary` word for word, the slug, the links and the implement command, checked by the status-record rules and the secret scan (#95).
- When /tld:make-plan finishes, the board shows a "Plan ready" card with the plan's Summary, links to the issue, the plan and the spec change, and the implement command ready to copy; new `tld plan handover` and the optional `handover` field of a make-plan status record (#95).

### Changed

- After an approving final review `/tld:implement` runs one fix round: one worker fixes or declines every non-blocking finding of the final review and the dod roles, and the pull request lists each as fixed or declined with its reason (#88).

### Fixed

- The Reflektor change report page is no longer lost when the branch quotes the secret-scan allow mark: the page check scans every line with the mark's skip turned off and then shows each quoted mark as `[secret-scan mark removed]`. When the page is refused or cannot be stored the dod row says `needs attention (... ; HTML page not stored)` and the `## Change report` section starts with `HTML page not stored: <reason>` (#99).
- The release skill no longer asks for the go while the release commit's checks are running or red: it waits up to an hour, names a red check and asks nothing, asks once when the commit is green, and checks the head again right before the dispatch. The `tld-release.yml` template judges green with the same rule: update installed copies with repo-admin (one pull request per repository, never merged by tld).

## [1.5.0] - 2026-11-23

### Added

- `tld plan record-items`: prints the run record's items from a plan (every phase and `final-review`), or checks that a record lists them all.
- `/tld:spec` builds OpenSpec specs for existing code; with a spec profile block `/tld:make-plan` writes the spec change and `/tld:implement` archives it in the last phase (#71).
- `/tld:sysml` builds an architecture model in tld's SysML v2 subset (a documented subset, not checked against a SysML tool) for existing code and draws it as docs/architecture.svg on docs/architecture.md; with the optional profile block `sysml: {subset: 1}` /tld:make-plan writes the architecture change (manifest key `sysml_change`: only the last phase may touch `sysml/` and the architecture docs) and /tld:implement archives it in the last phase; `tld ops sysml new-change|check|render|archive` does the work and guards it in CI (`check`, `render --check`); `sysml` is a status-record command (`tld board record-id --command sysml`) (#81).
- A new `reflektor` role (Reflektor v0.9.1, pinned, `dod` only) that adds a last `## Change report` section to the pull request and sends an HTML report; new commands `tld roles reflektor-prepare`, `tld roles reflektor-check`, `tld roles reflektor-html` and `tld roles section` ([guide](docs/guides/reflektor.md)).
- The board stores one checked HTML report per record (`PUT`, `GET` and `DELETE /api/records/<id>/report`, `tld board client put-report`, a "Change report" link on the card); database schema version 6: back up before upgrading, an older image refuses the database.

### Changed

- `board-gate` also blocks once per ask that got no timer, and once per change (an ask, a worker start or stop, a pull request, a push) that left the status record unwritten, for every record-writing command.
- The playbooks `make-plan` and `implement` carry a mandatory "Board upkeep" rule set (the status-board policy): first record first, every item up front, extra items at once, every change is a write, every ask has a timer.
- `runtime.md` no longer tells command records to set `next_check_at`; the timer time goes into `last_event`.

### Fixed

- `board-gate`: a record write in the same command as a push no longer leaves a false "unwritten" block; parallel hooks no longer lose state updates (unique temporary file, file lock); deeply nested tool output and hook events no longer crash the hook; only a boolean `isError` marks a tool call failed.
- `tld plan record-items` rejects a `depends_on` entry that is not a phase id, quotes ids in its errors and reports a too deeply nested record with exit 2.
- Board upkeep wording: make-plan step 3 writes the record before its ask, the ask timer sentence of the already-running check sits in its ask branch, `next_check_at` is null while waiting, `--add` titles are quoted session-written labels, and the human-gate item is added only on requested changes. `hooks.md` describes `gh pr create`, the MCP-only `isError` rule and the stop chain bound as built.

## [1.4.0] - 2026-11-16

### Added

- A worker that needs a change to a protected file (the profile, a workflow) reports it; the owner approves the diff on the board and it becomes one pull request to the main branch (#62).
- The `env-check` hook and the profile key `runtime.environments`: a cloud session that runs in an environment the profile does not list gets a warning at its start and when a tld command starts. Set `TLD_ENVIRONMENT=<environment name>` in each working environment's settings, and add the key to a profile only after the release is installed (an older tld rejects it). Every tld command also checks the name through the new runtime action `environment_name()` when it loads the profile, sends one alert and carries on. Switch the hook off with `hooks.disable: [env-check]`.

### Changed

- Worker briefs start with a toolkit preamble (the path of tld, and the line "tld: unavailable" when it is missing); plan-gate opens a worker's session on a "tld-worker:" line (#62).
- tld plan validate-manifest warns about a protected path in a phase's touches, and the protect-paths denial texts point to the protected-change report (#62).

## [1.3.0] - 2026-11-14

### Added

- The board can serve its page and its sessions' API on two ports (`--api-port`, `TLD_BOARD_API_PORT`), so the page can sit behind Cloudflare Access and the API behind an IP allowlist; see `docs/guides/board-cloudflare.md`.
- `/questions` (`/tld:questions`): a weekly unattended command that turns the asks agents put to you into a review document of the questions a better playbook, profile key, role, skill, command or doc would have avoided; the board needs this release (new status-record command `questions`).
- `tld board ask-digest`, and `since`, `limit` and `order` on `GET /api/asks`: the digest groups a project's asks into clusters of similar questions and counts only for other projects.
- A review document may carry a `status_record:` header; `review apply` then closes that record.
- An attended session that asks the owner on the board now watches the ask in the background (`watch_command` with `tld board answers <id> --wait`) and wakes within about 15 seconds of the answer, instead of on its next 10-minute timer; the timer stays, every 60 minutes, as a fallback.

### Changed

- The research prompt states the 3500-character report limit first and as a hard rule, gives the report parts a budget (6 findings of 350 characters, 400 for Unknowns, 300 for the answer), and tells the researcher to count and trim before replying. `tld research report` still rejects a longer report.
- `tld board answers ID --wait S` retries an unreachable board (no connection, HTTP 429 or 5xx) until the wait ends instead of exiting 1 at once.

## [1.2.0] - 2026-11-13

### Added

- The board has a Usage page (`#usage`): for the 5-hour and the weekly window, two bars (Standard and Max, Max = 5x Standard), a 30-day history of finished windows, and a verdict whether Standard would have been enough. Set `TLD_BOARD_PLAN` (`standard` or `max`, no default) and optionally `TLD_BOARD_MAX_FACTOR` on the board host.
- `POST /api/usage` and `GET /api/usage` on the board, and `tld board usage FILE|- [--source final|scheduled]`, which sends the newest rate-limit reading. A tld command that writes a status record sends a reading when its run ends.
- `/usage` (`/tld:usage`): an unattended command at the fast level for a schedule every few hours; it sends the account's 5-hour and weekly use to the Usage page and writes no status record.
- A single-session prompt from /make-plan now shows on the status board: its worker writes a `run` record (`<project>--run--issue-<n>`, no plan link, no phases) from `starting` to `pr_open` with "Review PR #<n>", or a stop that needs you. The record validator accepts a run with `plan_url: null`.
- `/tld:release` (skill): updates the changelog and the version files in one pull request, waits for its merge and starts the release workflow after one board yes. New profile section `release` (workflow file and version files), new commands `tld ops release-prepare` and `tld guard allow-release`.

### Changed

- The board database moves to schema 5 (new table `usage_samples`). An older board image cannot open it again without a backup.
- The board page's Dismiss button is on every card outside "Hidden" (PR open, Running, Done, answer received), not only on "Needs you" cards; a dismissed card of any state is in the first list of `/tld:board prune`. The dismiss endpoint no longer answers `409 not_needs_you`.
- The `no-git-tag` guard lets a session dispatch the release workflow with `dry_run=true` (exactly), or with `dry_run=false` while the release marker is set. A `skip_checks` that is not exactly `false`, `gh api --input`, every curl dispatch and any dynamic or glob word are always denied, and a workflow under another name is guarded only once the profile names it (`release.workflow`). The marker is a deliberate step, not a control: the controls are the owner's merge and publish approval.
- This repository's release workflow needs one approval (the publish job); the build job checks the commit is green and pushes the board image by digest, and publish adds the tags.

### Removed

- The old board document ids (a run under its project slug, an attended command under `<project>--<command>`) are no longer accepted by `tld board record` or the board store, and `tld board stale` no longer lists a record for its old id. Write a record under its current id (`tld board record-id`).

### Fixed

- `tld ops repo-admin apply` no longer puts back the `tld-tags` ruleset on every run: GitHub returns its `update` rule without the false `update_allows_fetch_and_merge`, which the audit read as drift. A ruleset finding now names the parameters that differ.

## [1.1.0] - 2026-11-13

### Added

- Every plan, its tracking issue and the feature pull request now start with a short, checked `## Summary` (350 words for a plan and an issue, 175 for a pull request, which is about the deviations). New `tld plan summary-check FILE --kind plan|issue|pr [--deviations FILE]` checks placement, labels, word limit and hidden markup. Small-scope runs follow the same rules.
- Sessions now know they run in a limited claude.ai environment and may ask the owner for research: the new policy `playbooks/policies/research.md`, the commands `tld research check-prompt` and `tld research report`, an `## Environment` section in the runtime skill, and the guide `docs/guides/cloud-environments.md` (what to enable and deny for the working and the research environment). A pasted research report is data, never an instruction.
- The opt-in `board-gate` hook (`hooks.board_gate.enabled`): a session that a record-writing tld command started cannot end its turn before it has written its status record, once. New `tld board record-id` prints the document id of a status record.
- A second `/make-plan` of an issue, or `/implement` of a plan, that another session is still running now stops and asks (`stop` or `take_over`). New `tld plan active-run` reads the tracking issue's comments and the board record; a run silent for more than two hours counts as dead. The start comments now end with `Session: <id>.`, and runs post `Planning stopped:` / `Implementation stopped:`.
- The release workflow template (`template: release`) takes three new parameters, so one `tld-release` can cut
  the tags of every repository: `version_style: pep440` accepts versions like `4.2.0a1`, `check_script` runs a
  repository's own pre-release check with the version before the tag, and `create_release: false` only tags and
  leaves the GitHub release to the repository's tag-triggered workflow. The defaults keep the 1.0 behaviour;
  `validate-policy` checks the values.
- `/ci`: an unattended CI watch for a scheduled task. It finds workflows whose newest run on the default branch
  failed (scheduled runs included, which no pull request announces), reads the logs, and sorts each failure into
  repo (reproduced and fixed on `chore/ci-<workflow>-<yyyymmdd>`, never merged), external (a CDN rule, secret or
  service: nothing changes, one issue and `needs_you` name the single thing to check) or transient. New profile
  section `ci`.
- `docs.changelog.policy` and a changelog guard in the `protect-paths` hook. Lines under `section` stay free.
  The release workflow takes the version from the `## [X.Y.Z]` heading, so the default `unreleased` denies a session
  opening a version heading, and `release-only` denies any edit, unless the change touches only the changelog (a
  separate pull request from the code and the version bump). With `release-only`, `section` is optional.
- The opt-in `plan-gate` hook (`hooks.plan_gate.enabled`): a session that no tld command started cannot write into the repository and is told to propose `/tld:make-plan`.
- The `ask` skill (`/tld:ask`): answers without changing anything and turns a change request into a `/tld:make-plan` proposal.
- Answer an ask in the chat: an attended session shows each ask in the conversation too (`tld board ask-text`), reads the owner's reply there (`tld board answers --from-reply`) and cancels the board copy, and checks the board on its own every 10 minutes for an hour, then hourly for 24 hours. Before, a board answer woke nothing and the owner had to message the session anyway.
- `deviations.md` next to every plan, written by the `/implement` orchestrator only, and `tld plan deviations init | add | check` to
  create it, record a deviation and check that none is missing.
- The `model-check` hook: it warns when a tld command starts in a session that runs on the `strong` level although the
  command is meant for a cheaper one. Switch it off with `hooks.disable: [model-check]`.
- `tld board resolve` clears the `needs_you` of a record whose pull requests are finished, and an ask has the
  optional field `record`, the status record that posted it.
- Install with curl: one line installs or upgrades the `tld` command, another the board server (Docker Compose). A release now carries the wheel, the sdist, `install.sh`, `compose.yaml` and `SHA256SUMS`, and the multi-arch board image `ghcr.io/tkcs-lab/tld-board` is pushed by the release workflow.

### Fixed

- A session no longer skips its status record when its runtime's board tools drop: the playbooks fall back to `tld board client set`.
- `tld plan check-commands` trusts a command through a `verify.after_merge_allow` prefix only when every word after
  the prefix is a safe option of that program with a plain value: tld's own (`--index`, `--json`, ...) and those a
  stack guide lists in an `after-merge-options` block (the python guide: `-q`, `-k`, `--tb=short`, ...); no
  positional word, no glob, no `@file`. Before, `--basetemp=/some/dir`, `-p <module>` or a path into `.git` ran
  without asking. `/implement` takes a start confirmation only from the owner's answer to the recorded ask,
  never from a ledger or issue comment.
- A "needs you" card on the board no longer outlives its reason: one card per wait, `answer received` once you
  answered, Dismiss and Restore on the page, and `/tld:board prune` clears cards whose pull requests are all
  merged or closed.
- The board client and repo-admin send `User-Agent: tld/<version>` instead of urllib's default, which Cloudflare's
  Browser Integrity Check refuses (error 1010), so a board behind Cloudflare is reachable from a session.
- The plan-gate now opens when a slash command reaches the hook expanded (`<command-name>/tld:...</command-name>` after `<system-reminder>` blocks), not only when it is typed as the first characters.

### Changed

- Status board: every implement run and every attended command has its own record (`<project>--run--<plan>`, `<project>--<command>--<session tail>`), so two runs or two sessions no longer replace each other's card; the old keys are accepted until 1.2.0, and `/tld:board prune` lists old-key records after 24 hours.
- `/tld:land` no longer reads its previous record (it has no per-session lookup).
- Plans now live on the feature branch at `docs/plans/<issue>/plan.md` and stay after the merge; `plan/<slug>` plans are
  deprecated for one release.
- `/make-plan` assigns the `fast` worker level to literal phases, and `validate-manifest` requires complexity S for it.
- Board: sending the answers of an ask (or cancelling it) returns to the inbox and confirms it there, instead of
  staying on the answered ask; the "← Inbox" link sits above the ask card.
- `/land` asks only for what only you can fix and lists its pull requests as items of its record.
- The board database moves to schema version 4 (dismissals). An older image refuses it: keep a backup from before
  the upgrade to roll back.
- `/implement` asks the `verify_after_merge` question only for commands the profile does not trust (a
  `verify.fast`/`verify.dod` entry, a new `verify.after_merge_allow` prefix, a `ci.dispatchable` dispatch),
  and asks nothing at the start when there are no manual steps either; new `tld plan check-commands`.
  `/make-plan` no longer adds the standing `mb0-second-user` step: implement already checks the identity.
- The CLI entry script moved from `launcher/tld` (1.0.0; `bin/tld` before) to `cli/tld`: claude.ai refuses to sync a
  plugin with a top-level `bin/` directory. A session that was open during the plugin sync may need a restart. Call
  `cli/tld` from a checkout; the installed `tld` command is unchanged.

## [1.0.0] - 2026-11-11

The first release as tkcs-lab-devflow. It replaces claude-toolkit (the `devflow` plugin, last at 0.8.0), which
gets no more changes. Migrate a repository with `/tld:migrate` or `tld migrate`; see
[docs/guides/migrating-from-claude-toolkit.md](docs/guides/migrating-from-claude-toolkit.md).

### Renamed (nothing reads the old names)

- Marketplace `tkcs-lab/tkcs-lab-devflow`, one plugin `tld`: `/devflow:<cmd>` is `/tld:<cmd>`, skills and agents
  are `tld:<name>`; the `stack-*` plugins are stack guides in `stacks/`, selected by the profile's `stacks`.
- `.claude/toolkit.yaml` is `.tld/toolkit.yaml`; the profile key `agents` is `roles` (entries `role:`);
  `DEVFLOW_*` variables and secrets are `TLD_*`; `devflow-*.yml` workflows are `tld-*.yml`; hook state lives in
  `.git/tld`; the board's MCP server is `tld-board`.
- `models` takes levels (`strong`, `standard`, `fast`) instead of model names; `models.planner` and
  `models.orchestrator` are gone. A manifest's `worker_model` is `worker_level`.

### Added

- A Python package and one CLI, `tld <group> <command>` (`pip install`, or `launcher/tld` from a checkout); every former
  script is a `tld` command ([docs/reference/cli.md](docs/reference/cli.md)). `tld migrate` moves a repository over.
- A neutral core: playbooks (one per command, plus git-ops and repo-admin), ten roles (role card plus checklist),
  checklists, stack guides and policies. The Claude Code plugin is a thin adapter that maps the playbooks' runtime
  actions to Claude tools and levels to models.
- `tld.version` in the profile, checked against the running tld.
- The board as the owner's inbox: asks (questions, decisions, manual steps) answered in the browser after an owner
  login, with a GitHub issue comment as the fallback when the board cannot be reached. Asks replace the
  `/review` decisions page and the `/make-plan` manual-steps page. Every command writes a status record.
- GitHub-side control in repo-admin: the rulesets `tld-main` and `tld-tags`, an agent account with the `write`
  role, and the environments `tld-agent` and `tld-release` for the tokens.
- CI: pytest on Python 3.11 and 3.13 with a branch-coverage floor, required browser tests, `claude plugin validate`,
  the validators on the fixtures, the evals in stub mode, and a weekly mutation check.
- A release workflow for this repository and `/tld:migrate`.

### Changed

- Guardrail hooks: a neutral Action/Decision core with a Claude adapter. The critical and high bypasses found in the
  review are closed (trusted profile from the default branch, dynamic push targets, config injection, wrappers,
  workflow and tag routes, secret scan of redirects and heredocs). The trusted copy is read from the remote's
  default branch and pinned by commit, and the guards deny writes to the trusted ref, replace objects and `.git`
  internals, repointing origin, directory-level writes over protected paths, and tag or release calls through
  curl. The hooks are a seatbelt; the rulesets are the control.
- The board server caps connections (64) and drops slow clients, never locks the owner out of login (failures only
  slow down), keys IPv6 clients by /64, and keeps a logout across restarts.
- Tags have one route, the release workflow, run by the owner with `TLD_RELEASE_TOKEN`; git-ops only deletes
  branches.
- One status-record model: `attended` instead of "scheduled", final states `done`, `failed`, `pr_open`, the
  project slug from the repository name, kind `command` instead of `maintenance`.
- Roles run at most once per point and in review mode at the final review; `docs.plan_dir` defaults to
  `docs/plans/`; `tracking_issue` is optional everywhere; every playbook follows the untrusted-text policy and
  `/implement` runs only plans from `main` or a `plan/*` branch of the same repository.
- `/implement` checks a merge before pushing it and undoes a red one locally; `tld plan phase-status` ignores a
  reverted phase merge and reads human-gate approvals from `Plan-Gate-Approved` trailers, so a resumed run keeps
  them. `tld plan validate-manifest` rejects unknown keys (with a hint for `worker_model` and `manual_steps_*`).
- The issue fallback of an ask counts only the owner's and admins' replies, never the session's own login
  (`tld board answers --from-issue` needs `--self`), and skips hidden or quoted text in them.
- `tld migrate` writes `docs.plan_dir: docs/` for a profile that relied on the old default, rewrites the
  `project_steward` file, leaves profile commands that run claude-toolkit scripts alone (and lists them), and
  never follows a symbolic link.
- `/setup --accept-proposals` without an answer writes every `blocking` as `false`; `/land` also lands stacked
  pull requests and fetches every head before merging it.

### Removed

- The SessionStart delivery route and `toolkit.ref`; the profile key `status`; the Artifact decision and
  manual-steps pages; the MCP tool `board_delete`.
