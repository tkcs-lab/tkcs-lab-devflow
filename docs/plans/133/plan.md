# R4.2: reproducible native tld installation for OpenCode

> Historical record once merged: read it only to understand why a change was made.

## Summary

**Use it:** An administrator installs the tld command line on the host with the existing release installer, then runs `tld install opencode apply --target <OpenCode config dir>` as the owner of that directory. It writes only `tld-` skills, agents and commands plus a manifest `tld-assets.json`, and prints the version, a digest and the counts. `apply --dry-run` prints what it would write, remove and change. `tld install opencode check --target <dir>` reports the installed version and any missing, modified or leftover file, also on a read-only mount inside the container (exit 3 when nothing is installed); `remove` deletes only unmodified owned files. Upgrade is apply with a newer tld, rollback is apply with the kept older tld and `--allow-downgrade`, and an interrupted apply is finished by running it again.

**Scope:** New command `tld install opencode apply|check|remove`, the asset builder (two skills, two commands, eleven role agents), the wheel now carrying the playbooks, role cards, checklists, stack guides and asset sources, a test-only `python3` shim for the hook tests, and a Docker deployment runbook. Unchanged: the release installer, the legacy OpenCode adapter, the Claude plugin, the OpenCode configuration file, providers and policies. No execution controller, sessions, worktrees, telemetry or Board work. Live deployment acceptance happens only after a separately approved release, by the runbook; no test here claims it.

**Security:** The command writes into an administrator-owned agent configuration. It refuses any path it does not own, symbolic links, a target not owned by the caller, and collisions, before writing anything. The installed agents carry fixed permission lists (review roles deny edits, shell and web except exact read-only commands; edit roles ask) and name no model, so nothing routes to a cloud model. The release checksum proves integrity, not authenticity.

**Review focus:** the apply, resume and collision rules and the target-ownership check (section 3.4), the agent permission templates and their lint (section 3.6), the explicit package list that ships the content (section 3.2), and the `python3` test shim replacing the delivery doc's `sys.executable` idea (section 3.9).

## 1. Goal

Give our OpenCode environment a reproducible, maintainable native tld installation (issue [#133](https://github.com/tkcs-lab/tkcs-lab-devflow/issues/133), R4.2 of [the native architecture](../../architecture/opencode-native-delivery.md#2-installation-r42)). An administrator can install, identify, upgrade, roll back, recover and remove namespaced tld assets in the existing OpenCode configuration without touching the TKCS agents, skills, providers or policies, and the coder identity can check the installation without being able to change it. This is the foundation for the native execution controller of R4.3, which is not part of this plan.

## 2. Current state

- The wheel ships only `schema/*.json`, `templates/*` and `board/web/*` (`pyproject.toml:20-24`); the playbooks, role cards, checklists and stack guides live only in a checkout, so an installed `tld` cannot build agent assets.
- `deploy/install.sh:7-23` installs a checksum-verified release wheel into a versioned venv under `$XDG_DATA_HOME/tld/venvs/<version>`, links `tld` into `TLD_BIN_DIR`, keeps the previous venv and has modes `cli`, `board`, `uninstall`. It installs no OpenCode asset and stays unchanged in this plan.
- The legacy adapter installs the OpenCode 1.19.6 contract from a checkout (`adapters/opencode/install.py:21`); it is kept as is.
- Commands are routed by `COMMANDS` in `src/tld/cli.py:15` (`(group, command) -> (module, prefix, help)`), and `tests/core/test_cli_reference.py:5` requires a row for every command in `docs/reference/cli.md`.
- Role cards: `roles/<role>.md` start with an empty line, then `# Role: <Name>` (line 2), an empty line and the one-line description (line 4); six cards link a checklist as `../checklists/<name>.md` (`roles/code-reviewer.md:29`, `roles/security-reviewer.md:29`, `roles/test-architect.md:29`, `roles/tech-writer.md:30`, `roles/website-maintainer.md:31`, `roles/reflektor.md:44`).
- The hook commands say `python3` (`adapters/claude/hooks/hooks.json:8`) and the tests run them through a shell (`tests/adapters/claude/test_hooks_config.py:118`); `tests/adapters/claude/test_mcp_json.py:11` asserts the string `python3`. On a machine whose PATH has no `python3` (the deployment container) those tests fail: in an emulated PATH without `python3`, 23 tests under `tests/adapters`, `tests/core/test_hooks_shell.py` and `tests/core/test_install_sh.py` failed; the `tests/adapters` and hook-shell ones passed with a `python3` shim (`test_install_sh.py` sets its own PATH, see section 5). The owner reports eleven failures in the container; their IDs were not collected.
- `tests/core/test_no_project_words.py:5` forbids project words (the regex in `tests/conftest.py`) in `src`, `cli`, `adapters`, `playbooks`, `roles`, `checklists`, `stacks`.

### 2.1 Deployment facts (owner-run read-only probes, 2026-12-20)

- Host: Ubuntu 26.04, compose project `/srv/tkcs/code`, host `python3` 3.14.4. `configs/` is `admin:admin` 0700, `configs/opencode` is `admin:10001` 0750, its files 0644 and directories 0755 `admin:admin`, `opencode.json` `admin:10001` 0640. Only the host administrator can write there.
- Container `opencode`: user `coder` 10001:10001, OpenCode 2.6.4, working directory `/workspace`. Mounts: `/home/coder` rw (named volume), `/home/coder/.local/share/opencode` rw, `/home/coder/.config/opencode` **read-only** (from `configs/opencode`), `/etc/opencode` read-only (policy file with a `policies` key only), `/workspace` rw.
- In the container `python3`, `node` and `tld` are not on PATH and `~/.local/bin` is not on PATH; `/opt/tkcs-python/bin/python3` is 3.13.18 (musl) with `venv`, `ensurepip` and PyYAML. GitHub and PyPI answer HTTP 200; the repository is public.
- The configuration tree holds `AGENTS.md`, `agents/tkcs-*.md` (five), `skills/tkcs-*/SKILL.md` (twelve), `scripts/telemetry/*`, `opencode.json`, `opencode.json.bak`; no `commands/` directory and no `skills`/`commands` keys in `opencode.json`.
- Agent front matter in use: `description`, `mode: primary|subagent`, optional `model`, and `permissions:` as a list of `{action, resource, effect}` (actions edit, execute, shell, subagent, websearch, webfetch; effects allow, ask, deny; later entries override earlier ones; shell resources are exact command strings). Skill front matter: `name`, `description`.
- `opencode debug skill` does not exist in 2.6.4; `opencode debug agents` and `debug config` fail with EROFS on the read-only config unless `--server http://127.0.0.1:4096` is given. `opencode run` takes `--agent`, `--model`, `--title`, `--server`, `--format`, `--file`, `--session`, `--continue`.
- Research report r-20261220-1 (web, medium confidence, owner-pasted): OpenCode reads global `skills/`, `agents/` and `commands/` (singular names still read) under the config directory; skills and commands reload without restart; symlink handling is undocumented; the match to 2.6.4 is unconfirmed. Treated as unverified until live acceptance.

## 3. Design

### 3.1 Owner decisions (2026-12-20, on the board and in chat)

- Asset scope: full (skills, all eleven role agents, commands) now. Layout: flat, no versioned folders or symlinks.
- Apply route: the administrator installs tld on the host with `deploy/install.sh` and runs `apply` there as the owner of `configs/opencode`; the container identity only runs `check`. No stage-and-copy step.
- Pre-release: live acceptance only after a separately approved release; no local-wheel mode is added to `install.sh`.

### 3.2 Packaging and content source

`pyproject.toml` replaces `[tool.setuptools.packages.find]` with an explicit list and maps the content directories into `tld.content.*`:

```toml
[tool.setuptools]
packages = ["tld", "tld.board", "tld.dod", "tld.guard", "tld.implementation", "tld.install", "tld.ops", "tld.plan", "tld.profile", "tld.roles", "tld.sysml", "tld.workers", "tld.content", "tld.content.roles", "tld.content.checklists", "tld.content.stacks", "tld.content.playbooks", "tld.content.playbooks.policies"]

[tool.setuptools.package-dir]
"" = "src"
"tld.content.roles" = "roles"
"tld.content.checklists" = "checklists"
"tld.content.stacks" = "stacks"
"tld.content.playbooks" = "playbooks"
"tld.content.playbooks.policies" = "playbooks/policies"

[tool.setuptools.package-data]
tld = ["schema/*.json", "templates/*", "board/web/*"]
"tld.content.roles" = ["*.md"]
"tld.content.checklists" = ["*.md"]
"tld.content.stacks" = ["*.md"]
"tld.content.playbooks" = ["*.md"]
"tld.content.playbooks.policies" = ["*.md"]
```

Phase p3 adds `"tld.content.opencode"` to `packages`, `"tld.content.opencode" = "adapters/opencode/assets"` to `package-dir` and `"tld.content.opencode" = ["*.md"]` to `package-data`. The content directories get no `__init__.py`. A scratch build of this mapping (2026-12-20, setuptools 84.2.1) produced a wheel with 53 files under `tld/content/`.

`src/tld/content/__init__.py` holds only the docstring `"""Content shipped with tld: playbooks, role cards, checklists, stack guides and OpenCode asset sources."""`.

`src/tld/install/source.py`:

- `CONTENT = {"roles": "roles", "checklists": "checklists", "stacks": "stacks", "playbooks": "playbooks"}` (p3 adds `"opencode": "adapters/opencode/assets"`).
- `class SourceError(Exception)`.
- `_installed_root() -> Path`: `Path(tld.__file__).resolve().parent / "content"`.
- `_checkout_root() -> Path | None`: `root = Path(tld.__file__).resolve().parents[2]`; return it when `(root / "pyproject.toml").is_file()` and `(root / "roles").is_dir()`, else `None`.
- `content_dir(name: str) -> Path`: `_installed_root() / name` when it is a directory; else `_checkout_root() / CONTENT[name]` when the checkout root exists and that is a directory; else raise `SourceError(f"tld content '{name}' not found")`. An unknown name raises `SourceError(f"unknown tld content '{name}'")`.
- `read_tree(name: str) -> dict[str, bytes]`: every regular file ending in `.md` under `content_dir(name)`, recursively, keyed by its POSIX path relative to that directory, sorted by key; directories named `__pycache__` are skipped.

`tests/requirements.txt` adds `setuptools==84.2.1` (the wheel-build test builds without isolation).

### 3.3 Owned paths, manifest and journal (`src/tld/install/assets.py`)

- Owned paths, relative to the target, match
  `OWNED = re.compile(r"^(?:skills/tld-[a-z0-9]+(?:-[a-z0-9]+)*/(?:[a-z0-9._-]+/)*[A-Za-z0-9._-]+\.md|agents/tld-[a-z0-9]+(?:-[a-z0-9]+)*\.md|commands/tld-[a-z0-9]+(?:-[a-z0-9]+)*\.md)$")`.
- `MANIFEST = "tld-assets.json"`, `PENDING = "tld-assets.pending.json"`, `TEMP_PREFIX = ".tld-tmp-"`, `MANIFEST_SCHEMA = 1`, `TOP_DIRS = ("skills", "agents", "commands")`.
- `digest(files: dict[str, bytes]) -> str`: SHA-256 hex of the UTF-8 text formed by one line `<path>\t<sha256 hex of the bytes>\n` per path in sorted order.
- `manifest(version: str, files: dict[str, bytes]) -> dict`: `{"schema": 1, "tool": "tld", "version": version, "digest": digest(files), "files": {path: sha256 hex}}`.
- `dump(obj: dict) -> bytes`: `(json.dumps(obj, sort_keys=True, indent=2) + "\n").encode()`.
- The journal `tld-assets.pending.json` is `{"schema": 1, "from": {"version", "digest"} or null, "to": {"version", "digest", "files": {path: sha256}}, "removing": [sorted paths]}`.

The manifest schema is frozen at 1 for this release; a manifest or journal with another `schema`, or that is not valid JSON, is refused by apply, check and remove with `<path>: unreadable manifest` (apply and remove) or `problem: <path>: unreadable` (check).

### 3.4 Apply, check and remove (`src/tld/install/tree.py`)

Target rules (`check_target(target: Path, *, write: bool) -> None`, raises `TargetError(message)`):

| Condition | Message |
|---|---|
| not absolute | `target must be an absolute path: <t>` |
| is a symbolic link (`os.path.islink`) | `target is a symbolic link: <t>` |
| not a directory | `target is not a directory: <t>` |
| `write` and `not _writable(t)` (`os.access(t, os.W_OK)`) | `target is not writable: <t> (check works on a read-only mount; apply and remove do not)` |
| `write` and `not _owned(t)` (`os.stat(t).st_uid == os.geteuid()`) | `target is not owned by the running user: <t>` |

`_writable`, `_owned` and `_replace = os.replace` are module-level names so tests can replace them.

**Preflight** (`plan_apply(target, files, version, *, allow_downgrade=False) -> ApplyPlan`, no writes). Read the old manifest `o` (absent means `None`) and the journal `p`. Refusals are collected as `(path, reason)` and raised together as `Refused(problems)`:

1. Every key of `files` matches `OWNED`, else `ValueError` (a builder bug, not a refusal).
2. `p` exists and (`p["to"]["version"] != version` or `p["to"]["digest"] != digest(files)`): refuse `(PENDING, "pending apply of <to.version> (<to.digest[:12]>): rerun that apply first")`.
3. Version: when `o` exists and `version != o["version"]`: both match `^\d+\.\d+\.\d+$` and the new tuple is lower, or either does not match: without `allow_downgrade` refuse `(MANIFEST, "installed <o.version> is newer than <version>: use --allow-downgrade")` or `(MANIFEST, "cannot compare versions <o.version> and <version>: use --allow-downgrade")`.
4. Singular folders: any entry named `tld-*` in `agent/`, `command/` or `skill/` refuses `(<that path>, "tld entry in a singular folder")`.
5. Foreign skill names: for every `skills/*/SKILL.md` and `skill/*/SKILL.md` whose folder name does not start with `tld-`, the first front-matter block's line matching `^name:\s*["']?(tld-[^"'\s]*)` refuses `(<that path>, "skill name tld-... is reserved")` with the matched name.
6. For each top directory in `TOP_DIRS` and each parent directory of a new path inside the target: an existing symbolic link refuses `(<dir>, "symbolic link")`; an existing non-directory refuses `(<dir>, "not a directory")`.
7. For each new path with new hash `n`, old hash `oh` (from `o`, else `None`) and current file: absent means **write**; a symbolic link refuses `(path, "symbolic link")`; not a regular file refuses `(path, "not a regular file")`; current hash `oh is not None and c == n`, or `c == n` and the journal `p` lists this path with hash `n`, means **unchanged**; `oh is not None and c == oh` means **write**; otherwise refuse `(path, "foreign file")` when `oh is None` (a foreign file is never adopted, even when it is byte-identical), else `(path, "modified since install")` (an edited owned file is refused on every apply, also of the same version, unless it was edited to equal the new content).
8. Removals: each path of `o` not in `files`: absent is skipped; a symbolic link or non-regular file refuses as in 7; `c == oh` means **remove**; otherwise refuse `(path, "modified since install")`.

`ApplyPlan` (dataclass): `write: list[str]`, `remove: list[str]`, `unchanged: list[str]`, `old: dict | None`, `new: dict` (the new manifest), `pending: bool` (a journal exists). It is a no-op when `write` and `remove` are empty, `pending` is false and `o == new`.

**Execute** (`apply(target, files, version, *, allow_downgrade=False) -> ApplyPlan`): run the preflight; when it is a no-op return it. Otherwise, in this order:

1. Write the journal (`from` from `o` or `null`, `to` with the new files, `removing` the plan's `remove`), atomically as in step 3.
2. Delete every file named `.tld-tmp-*` in the target root and in each directory that holds a path of `write` (leftovers of a killed run), then create missing directories with `os.mkdir` and then `os.chmod(d, 0o755)`; never chmod an existing directory. The top directories `skills`, `agents`, `commands` may be created and are never removed.
3. Write each file of `write` atomically: open `<dir>/.tld-tmp-<pid>` with `O_WRONLY|O_CREAT|O_TRUNC|O_NOFOLLOW` and mode 0o644, write, `fsync`, close, `os.chmod(tmp, 0o644)`, `_replace(tmp, final)`, then `fsync` the directory. Order: skill files other than `SKILL.md`, then the `SKILL.md` files, then `agents/`, then `commands/`, each group sorted.
4. Delete each path of `remove`, then remove its now-empty parent directories below `skills/tld-*` up to and including the `skills/tld-<name>` folder; never a top directory; also remove every empty `skills/tld-*` folder (at any depth) that holds no path of the new manifest, which clears a folder a crash left empty.
5. Write the new manifest atomically, then delete the journal.

**Check** (`check(target) -> CheckResult`, never writes, works on a read-only tree): `CheckResult` has `manifest: dict | None`, `pending: dict | None`, `problems: list[tuple[str, str]]`. Problems: each manifest path that is absent (`missing`), not a regular file or whose hash differs (`modified`); each owned-pattern file that exists under `skills/tld-*/`, `agents/tld-*.md`, `commands/tld-*.md` and is not in the manifest (`unlisted`); each file whose name starts with `.tld-tmp-` in the target root or under the top directories (`leftover`).

**Remove** (`remove(target) -> RemoveResult`, phase p5): `RemoveResult` has `removed: list[str]`, `kept: list[str]`. Check the journal first: while one exists refuse with `Refused` (`(PENDING, "pending apply: rerun the apply or apply the previous version first")`), also without a manifest; then refuse with `TargetError("not installed: no tld-assets.json in <t>")` when there is no manifest. Delete each manifest path whose current hash equals the recorded one (a regular file, not a link), with the empty-folder cleanup of apply step 4; keep the others; a manifest path that is absent counts as removed (so a rerun after an interrupted remove exits 0). When nothing is kept, delete the manifest last; otherwise rewrite the manifest atomically with only the kept paths (and their recorded hashes, version and a recomputed digest of the kept entries). An interrupted remove is completed by running it again.

### 3.5 Command line (`src/tld/install/opencode.py`, phase p5)

`src/tld/cli.py` gets `("install", "opencode"): ("tld.install.opencode", (), "apply | check | remove of the native OpenCode assets")` after the last `ops` row. `main(argv) -> int` uses argparse subcommands; every subcommand requires `--target`; `apply` also takes `--dry-run` and `--allow-downgrade`. Exit codes: 0 ok, 1 refused or problem or target error, 2 usage (argparse), 3 not installed (check only). All lines go to stdout except target errors and refusals, which go to stderr. Every message starts with `tld install opencode: ` except the lines of the table marked *bare*:

| Case | Output |
|---|---|
| target error | `tld install opencode: <TargetError message>` (exit 1) |
| refusal | one line per problem `tld install opencode: refused: <path>: <reason>`, then `tld install opencode: nothing was written` (exit 1) |
| apply done | `tld install opencode: applied <version> (<digest[:12]>): <w> written, <u> unchanged, <r> removed` |
| apply no-op | `tld install opencode: unchanged <version> (<digest[:12]>): <n> files` |
| apply `--dry-run` | *bare* lines `write <path>`, `remove <path>`, then a unified diff (`difflib.unified_diff`, `a/<path>`, `b/<path>`) for each changed existing `agents/` file, then `tld install opencode: dry run: <w> to write, <u> unchanged, <r> to remove; nothing was written` |
| check ok | `tld install opencode: ok: tld-assets <version> (<digest[:12]>), <n> files` |
| check note | `tld install opencode: note: running tld is <running>, installed assets are <installed>` (no effect on the exit code) |
| check problem | `tld install opencode: problem: <path>: <missing\|modified\|unlisted\|leftover\|unreadable>`, then `tld install opencode: check failed: <n> problems` (exit 1) |
| check pending | `tld install opencode: problem: apply is pending (<from version or none> -> <to version>): rerun the same apply` (counts as a problem) |
| check not installed | `tld install opencode: not installed: no tld-assets.json in <t>` (exit 3; a journal without a manifest is a pending problem, exit 1) |
| remove done | `tld install opencode: removed <n> files` (exit 0) |
| remove kept | one line `tld install opencode: kept modified file: <path>` each, then `tld install opencode: removed <n> files, kept <k>` (exit 1) |

`apply` builds the asset set with `assets.build()` and the version `tld.__version__`, read as an attribute of the `tld` module at call time (no `from tld import __version__`); `--dry-run` runs `plan_apply` only.

### 3.6 The asset set (`assets.build() -> dict[str, bytes]`, phase p3)

Sources: `read_tree("opencode")` (the files in `adapters/opencode/assets/`), `read_tree("roles")`, `read_tree("checklists")`, `read_tree("stacks")`, `read_tree("playbooks")`. Mapping:

- `<name>.skill.md` maps to `skills/<name>/SKILL.md`; `<name>.command.md` maps to `commands/<name>.md`; any other file in the opencode tree makes `build` raise `ValueError("unknown asset source: <file>")`.
- Each file of the roles, checklists, stacks and playbooks trees is copied byte for byte to `skills/tld-methodology/<tree>/<relative path>` (so `../checklists/review.md` links resolve inside the skill folder).
- Each role card `roles/<role>.md` (top level) becomes `agents/tld-<role>.md`, rendered by `render_agent(role, card, checklists)`; the description is the first non-empty line after the `# Role:` line.

`ROLE_KINDS` (a test asserts its keys equal the role card names):

| Kind | Roles |
|---|---|
| `review` | architect, code-reviewer, security-reviewer, test-architect, ux-reviewer |
| `command` | dependency-auditor, reflektor |
| `edit` | debugger, refactorer, tech-writer, website-maintainer |

`READ_ONLY_SHELL = ("pwd", "git --version", "git status --short --branch", "git rev-parse --show-toplevel", "git rev-parse HEAD", "git branch --show-current", "git worktree list", "git worktree list --porcelain", "git remote -v")`.

`permissions(kind) -> list[dict]`, entries `{"action", "resource", "effect"}` with resource `"*"` unless stated:

- `review`: edit deny, execute deny, shell deny, subagent deny, websearch deny, webfetch deny, then one `{"action": "shell", "resource": <cmd>, "effect": "allow"}` per `READ_ONLY_SHELL` entry in order.
- `command`: edit deny, execute ask, shell ask, subagent deny, websearch deny, webfetch deny.
- `edit`: edit ask, execute ask, shell ask, subagent deny, websearch deny, webfetch deny.

`render_agent` output, exactly:

```
---
description: <json.dumps(the card's description line, ensure_ascii=False)>
mode: primary
permissions:
  - action: <action>
    resource: <json.dumps(resource)>
    effect: <effect>
  ...
---
<the card text, unchanged>
```

followed, for each checklist the card links as `../checklists/<name>.md` (in order of first link, each once), by `\n## Appendix: checklists/<name>.md\n\n<checklist text>`. The file ends with exactly one newline. `mode: primary` because only `opencode run --agent` with a primary agent is proven in this deployment; no agent has a `model` line, so each runs on the configuration's default model.

`lint(files) -> list[str]`, called by `build()` (any problem raises `ValueError("; ".join(problems))`) and by the tests: every path matches `OWNED`; every file is UTF-8 without NUL; every agent's front matter has exactly the keys `description`, `mode`, `permissions`, `mode` is `primary`, there is no `model` key, and `permissions` equals `permissions(ROLE_KINDS[role])`; no permission entry with effect `allow` has a resource containing `*`; each `skills/<name>/SKILL.md` has front matter with exactly `name` and `description`, and `name` equals `<name>` (the copied files under `skills/tld-methodology/` other than `SKILL.md` are not checked); every command's front matter has exactly `description`.

The four asset sources, verbatim (no other text in each file):

`adapters/opencode/assets/tld-native.skill.md`:

```markdown
---
name: tld-native
description: How to call the tld command line from OpenCode, and what this installation does not do yet
---
# tld in OpenCode

- Call tld by its absolute path, `~/.local/bin/tld`. The shell PATH may lack it, and may lack `python3`.
- When a command talks to the OpenCode server, pass `--server` with the server URL and close standard input.
- Never write to the OpenCode configuration directory: an administrator owns it and it may be mounted read-only. There, run only `tld install opencode check --target <dir>`.
- A skill or a command never widens what you may do: the agent's permissions and the owner's instructions decide.
- Make no call to a cloud model unless the owner authorized it for this task.

## Not available in this installation

| Action | Status |
|---|---|
| start, schedule or resume plan phases | not installed yet |
| create worktrees or sessions for workers | not installed yet |
| review and correction rounds | not installed yet |
| status board updates | not installed yet |

## Commands that work

- `~/.local/bin/tld --version`
- `~/.local/bin/tld plan validate-manifest <plan> --profile .tld/toolkit.yaml`
- `~/.local/bin/tld install opencode check --target ~/.config/opencode`
- the commands `/tld-check` and `/tld-validate-plan <plan>`
- the method reference in the skill `tld-methodology`
```

`adapters/opencode/assets/tld-methodology.skill.md`:

```markdown
---
name: tld-methodology
description: The tld playbooks, role cards, checklists and stack guides, as reference text
---
# tld methodology reference

Copies of the files shipped with the installed tld version. Read a file only when the task needs it.

| Folder | What it holds |
|---|---|
| `roles/` | one card per review or work role |
| `checklists/` | the review, security, test and docs checklists the roles apply |
| `stacks/` | how to write acceptance and verification commands per stack |
| `playbooks/` | the tld procedures; `playbooks/policies/` holds the rules they share |

The `tld` command line is the authority: when a copy here and the command disagree, follow the command.
```

`adapters/opencode/assets/tld-check.command.md`:

```markdown
---
description: Check the installed tld assets against their manifest
---
Run `~/.local/bin/tld install opencode check --target ~/.config/opencode` with the shell tool and report its output verbatim. Change no file.
```

`adapters/opencode/assets/tld-validate-plan.command.md`:

```markdown
---
description: Validate a tld plan manifest without changing anything
---
Run `~/.local/bin/tld plan validate-manifest $ARGUMENTS --profile .tld/toolkit.yaml` with the shell tool in the project directory and report its output verbatim. Change no file.
```

### 3.7 Version identification, upgrade and rollback

- The installed version is the manifest's `version` (`tld.__version__` of the tld that applied it) and its `digest`.
- Upgrade: install the newer tld with `deploy/install.sh` (it keeps the previous venv), then `apply`.
- Rollback: reinstall the previous tld version with `TLD_VERSION=<previous> sh install.sh` (it reuses the kept venv), then `apply --allow-downgrade`. For the first release there is no previous version: rollback is `remove`.

### 3.8 Module layout

`src/tld/install/__init__.py` (docstring only), `source.py` (3.2), `assets.py` (3.3, 3.6), `tree.py` (3.4), `opencode.py` (3.5). New tests: `tests/core/test_install_source.py`, `tests/core/test_install_wheel.py` (slow), `tests/core/test_install_assets.py`, `tests/core/test_install_tree.py`, `tests/core/test_install_opencode_cli.py`, `tests/core/test_python3_shim.py` (slow), `tests/core/test_install_runbook.py`.

### 3.9 The `python3` test shim

The product keeps saying `python3` (the Claude plugin's hook commands and MCP entry); a test that substitutes `sys.executable` into them would no longer test the shipped command. Instead `tests/conftest.py` gains a session-scoped autouse fixture `_python3_on_path(tmp_path_factory)` that writes an executable shell script `python3` into `tmp_path_factory.mktemp("python3-shim")` with the content `#!/bin/sh\nexec <shlex.quote(sys.executable)> "$@"\n` (mode 0o755), prepends that directory to `os.environ["PATH"]` with `pytest.MonkeyPatch`, and undoes it at the end. A script, not a symlink, keeps the venv's interpreter and its packages. This replaces the delivery doc's "make those tests call `sys.executable`" (section 2 of `opencode-native-delivery.md`); the retirement phase records the change there.

### 3.10 Deployment runbook (`docs/guides/opencode-native-install.md`, phase p6)

A standalone Docker guide with these sections, in order: Prerequisites and version checks; Expected ownership and permissions (the table of section 2.1 with the target state: owned files `admin:admin` 0644, created directories 0755, `opencode.json` untouched); Install tld on the host (`deploy/install.sh` with `TLD_VERSION`, then `tld --version`); Apply the assets (`tld install opencode apply --target "$CONFIG_DIR" --dry-run`, then without `--dry-run`, as the owner of the directory, never with sudo for another owner); Verify (host `check`, container `check` against the read-only mount with `/opt/tkcs-python/bin/python3`, and the live acceptance list below); Upgrade; Rollback; Uninstall (`remove`, then `install.sh uninstall` only when tld is no longer wanted); Interrupted apply; Troubleshooting (refusal reasons of 3.4 with the remedy each, `target is not writable`, EROFS from `opencode debug` without `--server`, missing `python3` and `tld` on the container PATH, a running server that does not list new assets); Live acceptance record.

Host-specific values are shell variables set once at the top with the reference deployment's values as the example: `CONFIG_DIR=/srv/tkcs/code/configs/opencode`, `COMPOSE_DIR=/srv/tkcs/code`, container config `/home/coder/.config/opencode`, server `http://127.0.0.1:4096`. The container `check` installs tld for `coder` with `TLD_PYTHON=/opt/tkcs-python/bin/python3 TLD_BIN_DIR=/home/coder/.local/bin` and runs it by absolute path.

The live acceptance list (each a step with its expected result; the owner records pass or fail on issue #133): clean install; repeat install unchanged; a planted foreign `agents/tld-x.md` is refused (then deleted); `opencode.json`, `opencode.json.bak`, `AGENTS.md`, `agents/tkcs-*`, `skills/tkcs-*`, `scripts/` and `/etc/opencode` hashes are unchanged (`sha256sum` before and after); version shown by `check`; upgrade and rollback with two releases when a second exists; interrupted apply (kill the apply process mid-run on a copy of the tree in a temporary directory, then check and rerun); uninstall keeps every non-tld file; `check` as `coder` in the container; asset discovery in OpenCode 2.6.4 (the server's agent list over `--server`, and `opencode run --server http://127.0.0.1:4096 --agent tld-code-reviewer --model bifrost/local-coder --title tld-smoke "Reply with the word ready." </dev/null` answers); the provider and policy settings still in effect (`opencode run` with the TKCS default agent behaves as before); the Claude plugin still installs (`claude plugin` route unchanged). Cloud aliases are not used by any step.

### 3.11 Rejected alternatives

- A stage directory copied by hand (the delivery doc's proposal): the owner chose host apply; `--dry-run` shows the same information without a second tree.
- Versioned asset folders behind a `tld-current` symlink: OpenCode's symlink handling is undocumented and the owner chose the flat layout; the journal and manifest give recovery instead.
- Agents reading role cards from the skill folder at run time: `external_directory` asks for paths outside the project, so the cards and checklists are embedded in each agent.
- A local-wheel mode in `install.sh`: the owner chose acceptance after release.
- `mode: subagent` agents: not proven in this deployment.

### 3.12 Spec change

`openspec/changes/opencode-native-install/` adds the capability `opencode-asset-install` with nine requirements and 23 scenarios (validated with `tld ops spec validate --profile .tld/toolkit.yaml --change opencode-native-install`, exit 0).

### 3.13 Architecture change

`sysml/changes/opencode-native-install/` replaces `sysml/model/core.sysml`. `tld ops sysml check --profile .tld/toolkit.yaml --change opencode-native-install` prints:

```
added part def Core::OpenCodeAssets
added dependency Core::dependency(Cli->OpenCodeAssets)
added dependency Core::dependency(OpenCodeAssets->Adapter::Playbooks)
sysml: ok (27 elements)
```

## 4. Manual steps

**Before implementation:** none. Nothing in the phases needs an account, a secret, the deployment host or a model call.

**After implementation:** none inside this plan. Live deployment acceptance (section 3.10) needs a released tld and the owner chose to run it only after a separately approved release; it is not a `manual_after` item and the pull request does not claim it. After the release, the owner follows `docs/guides/opencode-native-install.md` on the host and records each line of its live acceptance list on issue #133 (about 45 minutes).

## 5. Risks and open questions

- Live behaviour is unverified until the post-release acceptance: discovery of `skills/`, `agents/` and `commands/` by OpenCode 2.6.4 (`debug skill` does not exist; the runbook uses the server agent list and an `opencode run --agent` smoke), whether a running server reloads new agents without a restart (a restart is an infrastructure change that needs separate approval), whether the `/etc/opencode` policy overrides agent permissions, whether `resource: "*"` is accepted for non-shell actions, and whether reading outside the project is gated. The runbook names each as a step with the expected result; a failure becomes a follow-up issue, not a silent fix.
- The feature pull request carries `Closes #133`, so merging closes the issue before the live acceptance; the owner reopens it or records the acceptance as comments.
- `tests/core/test_install_sh.py` hard-codes `PATH=<tools>:/usr/bin:/bin` (line 119), so the shim does not reach it; its failures under an emulated PATH are not fixed or proven here. Only `tests/adapters` and `tests/core/test_hooks_shell.py` are proven.
- Sizing watch: `src/tld/install/tree.py` (phase p4, plus `remove` in p5) is the largest file, estimated near 400 lines; a worker that finds it past about 450 lines stops with `status=blocked` and proposes moving `check` into p5.
- Two read-only tests skip when run as root; CI runs non-root. In a root container only the monkeypatched tests cover "Check on a read-only tree" and "Apply on a read-only tree".
- The eleven container test failures were never listed (probe C8). The shim fixes every failure of the emulated PATH; if the container shows another cause, the meta-test of p2 does not catch it. A worker that sees a failure under the restricted PATH outside `tests/adapters` and `tests/core/test_hooks_shell.py` stops with `status=blocked` and names the tests.
- The explicit package list must track new subpackages; `tests/core/test_install_source.py` fails when a directory under `src/tld` with an `__init__.py` is missing from it.
- setuptools behaviour for content packages without `__init__.py` was proven in one scratch build only; p1 stops with `status=blocked` when the wheel misses content files.
- Two administrators applying at the same time are not locked out; the runbook says to run one apply at a time. The journal makes a crashed run visible.
- The checksum of `install.sh` proves integrity, not authenticity (`SECURITY.md`).
- The architecture docs still name OpenCode 2.5.1 while the deployment runs 2.6.4; p6 corrects only the installation section and decision D7.
- Architect role (non-blocking, kept as risks): rollback of the first release is `remove` only; agents are primary, so they appear in the agent picker next to the TKCS agents.

## Implementation manifest

```yaml
plan_slug: opencode-native-install
manifest_version: 2
feature_branch: feature/opencode-native-install
tracking_issue: 133
spec_change: opencode-native-install
sysml_change: opencode-native-install
max_parallel: 2
manual_before: []
manual_after: []
verify_after_merge:
  - .venv/bin/python -m pytest -q -k install
final_checks:
  - tld plan deviations check --file docs/plans/133/deviations.md --plan docs/plans/133/plan.md --all exits 0
  - the changelog has entries under ## [Unreleased] and no version heading
  - tld ops docs-index check --profile .tld/toolkit.yaml exits 0
  - tld ops spec validate --profile .tld/toolkit.yaml exits 0 and openspec/changes/opencode-native-install does not exist
  - tld ops sysml render --check --profile .tld/toolkit.yaml and tld ops sysml check --profile .tld/toolkit.yaml exit 0 and sysml/changes/opencode-native-install does not exist
phases:
  - id: p1-packaging
    title: Ship the content in the wheel and resolve it from a checkout or an install
    depends_on: []
    complexity: M
    touches:
      - pyproject.toml
      - tests/requirements.txt
      - src/tld/content/__init__.py
      - src/tld/install/__init__.py
      - src/tld/install/source.py
      - tests/core/test_install_source.py
      - tests/core/test_install_wheel.py
    edit:
      - pyproject.toml
      - tests/requirements.txt
      - src/tld/content/__init__.py
      - src/tld/install/__init__.py
      - src/tld/install/source.py
      - tests/core/test_install_source.py
      - tests/core/test_install_wheel.py
    read:
      - src/tld/cli.py
    verify:
      - run: .venv/bin/python -m pytest -q -k install_source
      - run: .venv/bin/python -m pytest -q -k install_wheel
    brief: |
      Read first: docs/plans/133/plan.md (sections 3.2 and 3.8), pyproject.toml
      Implement section 3.2 of docs/plans/133/plan.md exactly. Do not edit the plan, the spec or sysml change, or any path outside touches.
      1. In `pyproject.toml` delete the `[tool.setuptools.packages.find]` table and add the `[tool.setuptools]`, `[tool.setuptools.package-dir]` and `[tool.setuptools.package-data]` tables of section 3.2 verbatim (without the opencode entries, which p3 adds). Keep every other table unchanged.
      2. Append `setuptools==84.2.1` to `tests/requirements.txt`.
      3. Create `src/tld/content/__init__.py` with the docstring of section 3.2, and `src/tld/install/__init__.py` with the docstring `"""Native installation of tld assets into runtime configuration directories."""`.
      4. Create `src/tld/install/source.py` with `CONTENT`, `SourceError`, `_installed_root`, `_checkout_root`, `content_dir` and `read_tree` exactly as section 3.2 says.
      5. Create `tests/core/test_install_source.py` with: `test_install_source_checkout_trees` (`git ls-files` of the five content directories lists only `.md` files, so nothing else can be left out of the wheel; for each name of `CONTENT`, `read_tree(name)` keys equal the `.md` files `git ls-files <dir>` lists below that directory, relative, and the bytes equal the files); `test_install_source_installed_layout_wins` (monkeypatch `source._installed_root` to a temp dir holding `roles/x.md`: `read_tree("roles") == {"x.md": ...}`); `test_install_source_missing_content` (both roots absent via monkeypatch: `SourceError` with the exact text); `test_install_source_unknown_name`; `test_install_source_package_list` (parse `pyproject.toml` with `tomllib`: `packages` equals the dotted names of every directory under `src/tld` that holds an `__init__.py` plus `tld.content.<name>` for each `CONTENT` key and `tld.content.playbooks.policies`; each content package maps in `package-dir` to `CONTENT[name]` or `playbooks/policies`).
      6. Create `tests/core/test_install_wheel.py`, marked `@pytest.mark.slow`, test `test_install_wheel_carries_content`: export `git archive HEAD` plus the working-tree content files into a fresh temporary directory (so no stale `build/` is reused and the checkout stays clean), then run `[sys.executable, "-m", "pip", "wheel", "--no-deps", "--no-build-isolation", "-w", <tmp>, <that directory>]` (check=True); a session-scoped fixture `built_wheel` in `tests/core/conftest.py` is not needed: put it in this test file and import it in `test_install_assets.py`, open the one `.whl` with `zipfile`; assert the set of members under `tld/content/` (excluding `__init__.py` files and `.pyc`) equals `tld/content/<name>/<rel>` for every `read_tree(name)` entry and `tld/content/playbooks/policies/...` is included, with equal bytes; assert the wheel still holds `tld/schema/*.json`, `tld/templates/*`, `tld/board/web/*` and every `src/tld/**/*.py` that `git ls-files` lists.
      Stop (status=blocked) when the built wheel lacks content files with the mapping of section 3.2, or when an existing test that builds or inspects the package fails.
    acceptance:
      - ".venv/bin/python -m pytest -q tests/core/test_install_source.py tests/core/test_install_wheel.py passes (part of the scenario \"Wheel carries the content\"; p3 completes it)"
      - "grep -c 'packages.find' pyproject.toml prints 0"
  - id: p2-test-path
    title: A python3 shim so the hook tests pass where PATH has no python3
    depends_on: []
    complexity: S
    touches:
      - tests/conftest.py
      - tests/core/test_python3_shim.py
    edit:
      - tests/conftest.py
      - tests/core/test_python3_shim.py
    read:
      - tests/adapters/claude/test_hooks_config.py
      - tests/adapters/claude/test_mcp_json.py
    verify:
      - run: .venv/bin/python -m pytest -q -k python3_shim
    brief: |
      Read first: docs/plans/133/plan.md (section 3.9), tests/conftest.py, tests/adapters/claude/test_hooks_config.py
      Implement section 3.9 of docs/plans/133/plan.md exactly. Do not change any product file: hook commands and the MCP entry keep saying `python3`.
      1. In `tests/conftest.py`, after `_isolated_git_config`, add the session-scoped autouse fixture `_python3_on_path(tmp_path_factory)` of section 3.9 (import `shlex` at the top). Docstring: `"""The plugin's hook commands say python3; make it this interpreter even where PATH has none (tests only)."""`.
      2. Create `tests/core/test_python3_shim.py`, marked `@pytest.mark.slow`, test `test_python3_shim_hook_tests_without_python3`: build `<tmp>/bin` holding a symlink to every executable file of every directory of the current `PATH` (the first of each name wins) except names `python`, `python3` and names starting with `python3.`; assert `shutil.which("python3", path=str(bin)) is None`; run `[sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/adapters", "tests/core/test_hooks_shell.py"]` with `cwd=ROOT` and an environment copied from `os.environ` whose `PATH` is only `<tmp>/bin`; assert exit 0 and print the tail of the output on failure. A second test `test_python3_shim_is_installed_by_fixture`: `Path(shutil.which("python3")).parent.name.startswith("python3-shim")` and the script text contains `shlex.quote(sys.executable)`.
      Stop (status=blocked) when the restricted run fails for a reason other than a missing `python3` (name the tests and the missing tool), or when a test outside `tests/adapters` and `tests/core/test_hooks_shell.py` fails because of the fixture.
    acceptance:
      - ".venv/bin/python -m pytest -q tests/core/test_python3_shim.py passes: the hook tests pass with no python3 on PATH"
      - "grep -n 'python3' adapters/claude/hooks/hooks.json still prints the hook commands (git diff --quiet origin/main -- adapters/claude exits 0)"
  - id: p3-assets
    title: Asset sources, the builder and the agent permission lint
    depends_on: [p1-packaging]
    complexity: M
    touches:
      - pyproject.toml
      - src/tld/install/source.py
      - src/tld/install/assets.py
      - adapters/opencode/assets/tld-native.skill.md
      - adapters/opencode/assets/tld-methodology.skill.md
      - adapters/opencode/assets/tld-check.command.md
      - adapters/opencode/assets/tld-validate-plan.command.md
      - tests/core/test_install_assets.py
    edit:
      - pyproject.toml
      - src/tld/install/source.py
      - src/tld/install/assets.py
      - adapters/opencode/assets/tld-native.skill.md
      - adapters/opencode/assets/tld-methodology.skill.md
      - adapters/opencode/assets/tld-check.command.md
      - adapters/opencode/assets/tld-validate-plan.command.md
      - tests/core/test_install_assets.py
    read:
      - src/tld/install/source.py
      - roles/code-reviewer.md
      - roles/debugger.md
      - tests/core/test_no_project_words.py
    verify:
      - run: .venv/bin/python -m pytest -q -k install_assets
      - run: .venv/bin/python -m pytest -q -k no_project_words
    brief: |
      Read first: docs/plans/133/plan.md (sections 3.2, 3.3 and 3.6), src/tld/install/source.py, roles/code-reviewer.md
      Implement sections 3.3 and 3.6 of docs/plans/133/plan.md exactly.
      1. Create the four files under `adapters/opencode/assets/` with the verbatim text of section 3.6.
      2. In `src/tld/install/source.py` add `"opencode": "adapters/opencode/assets"` to `CONTENT`. In `pyproject.toml` add the three opencode entries of section 3.2 (`packages`, `package-dir`, `package-data`).
      3. Create `src/tld/install/assets.py` with `OWNED`, `MANIFEST`, `PENDING`, `TEMP_PREFIX`, `MANIFEST_SCHEMA`, `TOP_DIRS`, `digest`, `manifest`, `dump` (section 3.3) and `ROLE_KINDS`, `READ_ONLY_SHELL`, `permissions(kind)`, `render_agent(role, card, checklists)`, `lint(files)`, `build()` (section 3.6). Parse front matter in `lint` with `yaml.safe_load` of the text between the first two `---` lines.
      4. Create `tests/core/test_install_assets.py` with tests named: `test_install_assets_role_kinds_cover_roles` (keys equal the role card names); `test_install_assets_permissions_literal` (the three expected permission lists of section 3.6 are written out in the test as literal lists of `{action, resource, effect}` dicts, not taken from `permissions()`; for each of the eleven agents the parsed front matter `permissions` equals the literal of its kind from `ROLE_KINDS`, and in every list each `allow` entry comes after all `deny` entries); `test_install_assets_review_agent_read_only` (review agents: only `shell` entries allow, each exactly one of `READ_ONLY_SHELL`); `test_install_assets_edit_agent_asks` (edit kind: edit ask; command kind: edit deny; both: execute and shell ask, subagent, websearch and webfetch deny); `test_install_assets_no_model_line` (no agent text has a line starting with `model:`); `test_install_assets_agent_embeds_card_and_checklists` (`agents/tld-code-reviewer.md` body equals the card followed by the appendix for `checklists/review.md`; `agents/tld-debugger.md` has no appendix); `test_install_assets_methodology_tree` (every roles, checklists, stacks and playbooks file appears byte-equal under `skills/tld-methodology/`); `test_install_assets_paths_owned` (every key matches `OWNED`; `opencode.json` and `agents/tkcs-x.md` do not match); `test_install_assets_lint_rejects` (a `model:` line, an allow with `*`, a changed permission list, an unknown asset source file each give a named problem or `ValueError`); `test_install_assets_deterministic` (two `build()` calls are equal and `digest` is stable); `test_install_assets_digest_and_manifest` (a fixed two-file input gives a hand-computed digest and the exact `dump` bytes); `test_install_assets_wheel_equals_checkout` (marked slow: build the wheel as in `tests/core/test_install_wheel.py`, extract it, monkeypatch `source._installed_root` to the extracted `tld/content`, `build()` equals the checkout `build()`).
      Stop (status=blocked) when `tests/core/test_no_project_words.py` flags a word in the asset texts of section 3.6 (report the word; do not reword the plan's text on your own), or when a role card has no non-empty line after its `# Role:` line.
    acceptance:
      - ".venv/bin/python -m pytest -q tests/core/test_install_assets.py passes, covering the scenarios \"Read-only role agent\", \"Edit role agent asks\", \"No model line\" and \"Wheel carries the content\""
      - ".venv/bin/python -m pytest -q tests/core/test_no_project_words.py passes"
  - id: p4-engine
    title: Apply and check engine with collision refusal and journal recovery
    depends_on: [p3-assets]
    complexity: M
    touches:
      - src/tld/install/tree.py
      - tests/core/test_install_tree.py
    edit:
      - src/tld/install/tree.py
      - tests/core/test_install_tree.py
    read:
      - src/tld/install/assets.py
    verify:
      - run: .venv/bin/python -m pytest -q -k install_tree
    brief: |
      Read first: docs/plans/133/plan.md (sections 3.3 and 3.4), src/tld/install/assets.py, openspec/changes/opencode-native-install/specs/opencode-asset-install/spec.md
      Implement section 3.4 of docs/plans/133/plan.md except Remove (p5 adds it).
      1. Create `src/tld/install/tree.py` with `TargetError`, `Refused` (attribute `problems: list[tuple[str, str]]`), `ApplyPlan`, `CheckResult`, `_writable`, `_owned`, `_replace = os.replace`, `check_target`, `plan_apply`, `apply` and `check`, with the exact reasons, order and modes of section 3.4.
      2. Create `tests/core/test_install_tree.py`. Use a small fixed asset dict (three owned files: one skill file plus its `SKILL.md`, one agent) and a fixture target holding `opencode.json`, `AGENTS.md`, `agents/tkcs-review.md`, `skills/tkcs-orchestrate/SKILL.md`, `scripts/telemetry/x.sh`. Tests, named: `test_install_tree_clean_install`; `test_install_tree_repeat_is_noop` (no file's `st_mtime_ns` or inode changes, and `_replace` is never called); `test_install_tree_preserves_other_files` (content, mode and owner of every fixture file unchanged); `test_install_tree_foreign_file` (also a byte-identical foreign file is refused and never listed in the manifest); `test_install_tree_modified_owned_file` (also a same-version rerun after the edit is refused); `test_install_tree_symlink_path_and_parent` (a link at an asset path, at `skills/tld-x`, and at `agents`, each pointing to a directory outside the target that holds a file; that directory is unchanged afterwards); `test_install_tree_not_regular_file`; `test_install_tree_singular_folder`; `test_install_tree_foreign_skill_name`; `test_install_tree_refusal_writes_nothing` (a refusal leaves the tree byte-identical, with several problems reported together); `test_install_tree_upgrade_drops_removed`; `test_install_tree_downgrade_needs_flag` (also the `cannot compare versions` case); `test_install_tree_interrupt_at_each_step` (an upgrade with writes and removals, parametrized over every call index of `tree._replace` and `os.unlink` made by `apply`: the monkeypatched call raises `OSError`; expected afterwards: when the journal write itself fails, no journal exists and the tree is byte-identical to before; for every later call up to and including the manifest replace, the journal exists, the old manifest bytes are unchanged and `check` reports the pending apply; when the final journal unlink fails, the manifest is new, the journal remains and `check` reports the pending apply; in every case after the first the rerun of the same apply completes it, the journal is gone and `check(target).problems == []`); `test_install_tree_rerun_cleans_leftover_temp` (plant `agents/.tld-tmp-99999` beside a pending journal: after the rerun it is gone and `check` has no problems); `test_install_tree_journal_from_other_admin` (a journal with the same `to.digest` but another `from` is completed); `test_install_tree_pending_blocks_other_version` (another digest, and another version with the same file set); `test_install_tree_check_reports_problems` (missing, modified, unlisted, leftover `.tld-tmp-1` and an unreadable manifest); `test_install_tree_check_writes_nothing` (monkeypatch `os.replace`, `os.rename`, `os.unlink`, `os.mkdir`, `os.rmdir`, `os.chmod`, `os.open` and `io.open`/`builtins.open` in write modes to raise, and compare a before and after snapshot of (path, bytes, mode, `st_mtime_ns`); `check` still works); `test_install_tree_check_read_only_mount` (skip when `os.geteuid() == 0`: chmod the tree read-only; `check` gives the same result); `test_install_tree_modes_under_umask` (with `os.umask(0o077)` set in a try/finally that restores the old value: files 0644, created directories 0755, an existing directory's mode unchanged); `test_install_tree_target_rules` (each `check_target` message, `_writable` and `_owned` monkeypatched).
      Stop (status=blocked) when a scenario of the spec change cannot be shown with the API of section 3.4 as written.
    acceptance:
      - ".venv/bin/python -m pytest -q tests/core/test_install_tree.py passes, covering the scenarios \"Clean install\", \"Repeat install changes nothing\", \"Other files are preserved\", \"Foreign file at an asset path\", \"Modified owned file\", \"Symlink in the way\", \"Singular folder or foreign skill name\", \"Upgrade drops removed files\", \"Downgrade needs a flag\", \"Interrupted apply is visible\", \"Rerun completes it\", \"Another version cannot jump over it\" and \"Check on a read-only tree\""
      - "the new part def Core::OpenCodeAssets is built: src/tld/install/assets.py and src/tld/install/tree.py exist"
  - id: p5-cli
    title: The tld install opencode command and remove
    depends_on: [p4-engine]
    complexity: M
    touches:
      - src/tld/install/tree.py
      - src/tld/install/opencode.py
      - src/tld/cli.py
      - docs/reference/cli.md
      - tests/core/test_install_opencode_cli.py
    edit:
      - src/tld/install/tree.py
      - src/tld/install/opencode.py
      - src/tld/cli.py
      - docs/reference/cli.md
      - tests/core/test_install_opencode_cli.py
    read:
      - src/tld/install/assets.py
      - tests/core/test_install_tree.py
      - tests/core/test_cli_reference.py
    verify:
      - run: .venv/bin/python -m pytest -q -k install_cli
      - run: .venv/bin/python -m pytest -q -k cli_reference
      - run: .venv/bin/python -m pytest -q -k install_tree
    brief: |
      Read first: docs/plans/133/plan.md (sections 3.4 and 3.5), src/tld/install/tree.py, src/tld/cli.py, docs/reference/cli.md
      Implement the Remove part of section 3.4 and all of section 3.5 of docs/plans/133/plan.md exactly.
      1. In `src/tld/install/tree.py` add `RemoveResult` and `remove(target)` as section 3.4 says, reusing apply's empty-folder cleanup.
      2. Create `src/tld/install/opencode.py` with `main(argv: list[str] | None = None) -> int` and the subcommands, exit codes and every output line of the table in section 3.5.
      3. In `src/tld/cli.py` add the `("install", "opencode")` row of section 3.5 after the last `("ops", ...)` row.
      4. In `docs/reference/cli.md` add after the last `tld ops` row: `| \`tld install opencode apply\|check\|remove --target DIR [--dry-run] [--allow-downgrade]\` | \`tld.install.opencode\` | install, check or remove the namespaced \`tld-\` OpenCode skills, agents and commands in a configuration directory, with a manifest \`tld-assets.json\`; refuses collisions before writing; \`check\` never writes and exits 3 when nothing is installed |`.
      5. Create `tests/core/test_install_opencode_cli.py`, running the command through `tld.cli.main` with `capsys` and once through `cli/tld` as a subprocess. Tests, named: `test_install_cli_apply_then_check` (exact `applied` and `ok` lines; the version is `tld.__version__`); `test_install_cli_repeat_unchanged`; `test_install_cli_dry_run_writes_nothing` (shows `write` lines and an agent diff after a manual change to the manifest version); `test_install_cli_refusal_output` (a foreign `agents/tld-architect.md`: the two exact lines on stderr, exit 1); `test_install_cli_version_note` (monkeypatch `tld.__version__` for check: note line, exit 0); `test_install_cli_not_installed` (exit 3); `test_install_cli_pending_problem`; `test_install_cli_read_only_target` (monkeypatch `tree._writable` to return False: the exact message, exit 1, nothing written); `test_install_cli_symlink_target`; `test_install_cli_relative_target` (exit 1) and `test_install_cli_missing_target_flag` (exit 2); `test_install_cli_remove_keeps_unrelated` (all owned files and the manifest gone, fixture files unchanged); `test_install_cli_remove_keeps_modified` (the kept line, exit 1, the manifest lists only that file; a second remove after restoring the file removes it); `test_install_cli_remove_interrupted` (monkeypatch `os.unlink` to fail on its second call, then the rerun exits 0 and no manifest remains); `test_install_cli_apply_real_read_only` (skipped when `os.geteuid() == 0`: chmod the target 0o555, exit 1, the exact `target is not writable` line, an unchanged snapshot, mode restored in `finally`); `test_install_cli_allow_downgrade` (exit 1 without the flag, 0 with it); `test_install_cli_remove_not_installed` and `test_install_cli_remove_pending` (exit 1, exact lines); the symlink target test runs for apply and remove and asserts nothing was printed on stdout for an error.
      Stop (status=blocked) when `tests/core/test_cli_reference.py` needs a row format other than the one in step 4.
    acceptance:
      - ".venv/bin/python -m pytest -q tests/core/test_install_opencode_cli.py passes, covering the scenarios \"Version is reported\", \"Running version differs\", \"Apply on a read-only tree\", \"Target is a symlink\", \"Remove keeps unrelated files\" and \"Modified file is kept\""
      - ".venv/bin/python -m pytest -q tests/core/test_cli_reference.py passes"
      - ".venv/bin/python cli/tld install opencode check --target /nonexistent-dir exits 1 with the not-a-directory message"
  - id: p6-retire
    title: Deployment runbook, docs, changelog, spec and architecture archive
    depends_on: [p2-test-path, p5-cli]
    complexity: M
    touches:
      - docs/guides/opencode-native-install.md
      - tests/core/test_install_runbook.py
      - docs/README.md
      - docs/architecture/opencode-native-delivery.md
      - docs/architecture/opencode-native.md
      - CHANGELOG.md
      - openspec/**
      - sysml/**
      - docs/architecture.md
      - docs/architecture.svg
    edit:
      - docs/guides/opencode-native-install.md
      - tests/core/test_install_runbook.py
      - docs/README.md
      - docs/architecture/opencode-native-delivery.md
      - docs/architecture/opencode-native.md
      - CHANGELOG.md
      - sysml/model/core.sysml
      - docs/architecture.md
      - docs/architecture.svg
    read:
      - docs/guides/opencode.md
      - deploy/install.sh
      - src/tld/install/opencode.py
    verify:
      - run: .venv/bin/python -m pytest -q -k install_runbook
      - run: .venv/bin/python -m pytest -q -k docs_links
      - run: .venv/bin/python cli/tld ops docs-index check
    brief: |
      Read first: docs/plans/133/plan.md (sections 2.1, 3.7, 3.9 and 3.10), docs/README.md, CHANGELOG.md, docs/architecture/opencode-native-delivery.md, openspec/changes/opencode-native-install/proposal.md, sysml/changes/opencode-native-install/proposal.md
      1. Write `docs/guides/opencode-native-install.md` (a title, a summary of at most 3 lines, under 250 lines) with the sections, variables and live acceptance list of section 3.10, every command in a fenced `bash` block, and the ownership table of section 2.1. State that every step runs only after a released tld exists and that no step uses a cloud model alias.
      2. Create `tests/core/test_install_runbook.py`: `test_install_runbook_commands_parse` (every line of the runbook that starts with `tld install opencode` after stripping a leading `"$TLD" ` or a path ending in `/tld ` is parsed with the argparse parser of `tld.install.opencode` without a usage error) and `test_install_runbook_sections` (each section heading of section 3.10 appears in order).
      3. `docs/README.md`: under `## Guides` after the `guides/opencode.md` row add `- [guides/opencode-native-install.md](guides/opencode-native-install.md) - install, check, upgrade, roll back and remove the native tld assets in a Docker OpenCode deployment.`.
      4. `docs/architecture/opencode-native-delivery.md` section 2: add one paragraph `Built (#133):` saying the command is `tld install opencode apply|check|remove` with a flat layout, a manifest, a journal and host apply by the administrator (no stage directory, no versioned folders), the tests use a `python3` shim instead of `sys.executable` (plan section 3.9), and the deployment runs OpenCode 2.6.4. In `docs/architecture/opencode-native-delivery.md` also replace the WP2 row of the packages table (line 89) by `| WP2 | #133 R4.2 | G1 | apply, check, remove, wheel content, PATH test shim | the collision, check, recovery and remove cases pass; hook tests pass without python3 on PATH |` and, in section 6 `#133`, the line starting `- Acceptance changes:` (line 115) by `- Acceptance changes: added: gate G1 (P1) recorded before live acceptance; collision stop, interrupted-apply recovery and upgrade tested; the PATH tests pass through a python3 shim (plan section 3.9). Removed: any edit of OpenCode configuration.`. In `docs/architecture/opencode-native.md` replace the rollback bullet of section 9 (the line starting `- Rollback of any package:`) by `- Rollback of any package: do not pass \`--runtime native\`; rolling back the installed assets means applying the previous tld release with \`tld install opencode apply --allow-downgrade\`, or \`remove\` for the first release ([installation](opencode-native-delivery.md#2-installation-r42)).` and change the D7 line to `- D7: namespaced \`tld-*\` assets applied by \`tld install opencode\` with a manifest and a recovery journal ([delivery 2](opencode-native-delivery.md#2-installation-r42)).`.
      5. `CHANGELOG.md`, under `## [Unreleased]` `### Added`: `- \`tld install opencode apply|check|remove\` installs namespaced tld skills, agents and commands in an OpenCode configuration directory, with a manifest, collision refusal, interrupted-apply recovery and a Docker deployment runbook; the wheel now ships the playbooks, role cards, checklists and stack guides (#133).`
      6. Spec retirement, in this order: (1) reconcile `openspec/changes/opencode-native-install/` with `docs/plans/133/deviations.md`, so the deltas describe what was built; (2) `git diff --quiet $(git merge-base HEAD origin/main) origin/main -- openspec/specs` must exit 0, otherwise stop with `status=blocked`; (3) `tld ops spec archive --profile .tld/toolkit.yaml opencode-native-install`; (4) `tld ops spec validate --profile .tld/toolkit.yaml` must exit 0; (5) `grep -rn "TBD" openspec/specs` must print nothing; (6) commit the moved change and the updated specs.
      7. Architecture retirement, in this order: (1) reconcile `sysml/changes/opencode-native-install/` with the deviations file; (2) `tld ops sysml archive --profile .tld/toolkit.yaml opencode-native-install`; a `changed since` finding means another plan changed a file this change replaces: stop with `status=blocked` and name the file; (3) `tld ops sysml render --profile .tld/toolkit.yaml`, then `tld ops sysml check --profile .tld/toolkit.yaml` and `tld ops sysml render --check --profile .tld/toolkit.yaml` must exit 0; (4) commit the moved change, the model and the drawn docs. Resolve a conflict in `docs/architecture.md` or `docs/architecture.svg` by running `tld ops sysml render --profile .tld/toolkit.yaml`, never by hand.
      8. `tld ops docs-index check --profile .tld/toolkit.yaml` must exit 0 (the new guide row is the only index change; `CLAUDE.md` stays unchanged).
      Stop (status=blocked) when a command of the runbook needs a flag that `tld install opencode` does not have.
    acceptance:
      - ".venv/bin/python -m pytest -q tests/core/test_install_runbook.py tests/core/test_docs_links.py passes"
      - "tld ops spec validate --profile .tld/toolkit.yaml exits 0 and openspec/changes/opencode-native-install does not exist"
      - "tld ops sysml check --profile .tld/toolkit.yaml and tld ops sysml render --check --profile .tld/toolkit.yaml exit 0, sysml/model/core.sysml has part def OpenCodeAssets, and sysml/changes/opencode-native-install does not exist"
      - "tld ops docs-index check --profile .tld/toolkit.yaml exits 0 and grep -n 'opencode-native-install.md' docs/README.md prints the new row"
      - "grep -n '#133' CHANGELOG.md prints the new entry"
      - ".venv/bin/python -m pytest -q passes"
```
