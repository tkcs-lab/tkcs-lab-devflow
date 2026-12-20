# R4.2: reproducible native tld installation for OpenCode

> Historical record once merged: read it only to understand why a change was made.

## Summary

**Use it:** An administrator installs tld on the host with the existing release installer, then runs `tld install opencode apply --target <OpenCode config dir>` as the owner of that directory. It writes only `tld-` skills, agents and commands plus a manifest, one writer at a time (`--break-lock` after a killed run); `--dry-run` shows the changes. `check --target <dir>` reports the installed version and any missing, modified, unlisted or pending state, also on a read-only mount (`--strict` also fails when the running tld differs from the assets; exit 3 when nothing is installed). `remove` deletes only unmodified owned files. Upgrade and rollback are apply with the matching tld (`--allow-downgrade`); an interrupted apply is finished by running it again.

**Scope:** New command `tld install opencode apply|check|remove`, the asset builder (two skills, two commands, eleven role agents), the wheel now carrying the playbooks, role cards, checklists, stack guides and asset sources, an opt-in `python3` shim for 23 named hook tests, and a Docker runbook that keeps the host tld, the container tld and the assets at one version. Installing the whole set is recoverable, not atomic, so the runbook requires a quiet period. Unchanged: the release installer, the legacy adapter, the Claude plugin, the OpenCode configuration, providers and policies. No execution controller, sessions, telemetry or Board work. Live acceptance (discovery, a permission probe, persistence across container recreation, the container test baseline) happens only after a separately approved release; no test here claims it.

**Security:** The command writes into an administrator-owned configuration. It refuses foreign, modified, linked and unlisted `tld-` entries before writing, never deletes a file because its name looks like the installer's, validates its manifest and journal before trusting them, and serializes writers with a lock. Agents carry fixed permissions and name no model, so each runs on the configuration's default model, which is not assumed local. The checksum proves integrity, not authenticity.

**Review focus:** the metadata validation, lock and journal binding (sections 3.3, 3.4), the reserved namespace and ownership-safe cleanup (3.4), the live acceptance and version synchronization (3.10), the agent permission templates (3.6), and the opt-in shim (3.9).

## 1. Goal

Give our OpenCode environment a reproducible, maintainable native tld installation (issue [#133](https://github.com/tkcs-lab/tkcs-lab-devflow/issues/133), R4.2 of [the native architecture](../../architecture/opencode-native-delivery.md#2-installation-r42)). An administrator can install, identify, upgrade, roll back, recover and remove namespaced tld assets in the existing OpenCode configuration without touching the TKCS agents, skills, providers or policies, and the coder identity can check the installation without being able to change it. This is the foundation for the native execution controller of R4.3, which is not part of this plan.

## 2. Current state

- The wheel ships only `schema/*.json`, `templates/*` and `board/web/*` (`pyproject.toml:20-24`); the playbooks, role cards, checklists and stack guides live only in a checkout, so an installed `tld` cannot build agent assets.
- `deploy/install.sh:7-23` installs a checksum-verified release wheel into a versioned venv under `$XDG_DATA_HOME/tld/venvs/<version>`, links `tld` into `TLD_BIN_DIR`, keeps the previous venv and has modes `cli`, `board`, `uninstall`. It installs no OpenCode asset and stays unchanged in this plan.
- The legacy adapter installs the OpenCode 1.19.6 contract from a checkout (`adapters/opencode/install.py:21`); it is kept as is.
- Commands are routed by `COMMANDS` in `src/tld/cli.py:15` (`(group, command) -> (module, prefix, help)`), and `tests/core/test_cli_reference.py:5` requires a row for every command in `docs/reference/cli.md`.
- Role cards: `roles/<role>.md` start with an empty line, then `# Role: <Name>` (line 2), an empty line and the one-line description (line 4); six cards link a checklist as `../checklists/<name>.md` (`roles/code-reviewer.md:29`, `roles/security-reviewer.md:29`, `roles/test-architect.md:29`, `roles/tech-writer.md:30`, `roles/website-maintainer.md:31`, `roles/reflektor.md:44`).
- The hook commands say `python3` (`adapters/claude/hooks/hooks.json:8`) and the tests run them through a shell; `tests/adapters/claude/test_mcp_json.py:11` asserts the string `python3`. With a PATH that has the usual tools and no `python3` (reproduced 2026-12-20), exactly 23 tests fail: `tests/adapters/claude/test_evals_hooks.py::test_payload_follows_the_documented_shape`, the 21 `test_evals_hooks.py::test_real_hooks[*]` cases and `tests/adapters/claude/test_hooks_config.py::test_every_hook_command_runs_as_written`; the rest of `tests/adapters` and `tests/core/test_hooks_shell.py` pass. The owner reports eleven failures in the container; their IDs were never collected and may be different tests, so the 23 and the eleven are not the same fact.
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

### 3.3 Owned paths, metadata and lock

`src/tld/install/assets.py` (phase p3):

- Owned paths, relative to the target, match
  `OWNED = re.compile(r"^(?:skills/tld-[a-z0-9]+(?:-[a-z0-9]+)*/(?:[a-z0-9._-]+/)*[A-Za-z0-9._-]+\.md|agents/tld-[a-z0-9]+(?:-[a-z0-9]+)*\.md|commands/tld-[a-z0-9]+(?:-[a-z0-9]+)*\.md)$")`.
- `MANIFEST = "tld-assets.json"`, `PENDING = "tld-assets.pending.json"`, `LOCK = "tld-assets.lock"`, `TEMP_SUFFIX = ".tld-tmp"`, `MANIFEST_SCHEMA = 1`, `TOP_DIRS = ("skills", "agents", "commands")`, `SINGULAR_DIRS = ("agent", "command", "skill")`, `ROOT_FILES = (MANIFEST, PENDING, LOCK)`.
- `hashes(files: dict[str, bytes]) -> dict[str, str]`: path to SHA-256 hex of the bytes. `digest(hashes: dict[str, str]) -> str`: SHA-256 hex of the UTF-8 text of one line `<path>\t<hash>\n` per path in sorted order.
- `manifest(version: str, files: dict[str, bytes]) -> dict`: `{"schema": 1, "tool": "tld", "version": version, "digest": digest(h), "files": h}` with `h = hashes(files)`.
- `dump(obj: dict) -> bytes`: `(json.dumps(obj, sort_keys=True, indent=2) + "\n").encode()`.
- `temp_name(path: str) -> str`: `path + TEMP_SUFFIX`. The installer writes a file only through this one deterministic temporary name, so every temporary file of a transaction is known from the journal; no other name is ever treated as the installer's.

A state is `{"version", "digest", "files": {path: hash}}`. The manifest `tld-assets.json` is `{"schema": 1, "tool": "tld", <a state>}`. The journal `tld-assets.pending.json` is `{"schema": 1, "from": <a state> or null, "to": <a state>, "removing": [sorted paths]}`. The schema is frozen at 1 for this release.

`src/tld/install/meta.py` (phase p4) validates them before any code trusts them:

- `VERSION_RE = r"^\d+\.\d+\.\d+(?:[-+.][0-9A-Za-z.+-]+)?$"`, `HASH_RE = r"^[0-9a-f]{64}$"`, `class MetadataError(Exception)`.
- `check_state(obj, what) -> dict`: exactly the keys `version`, `digest`, `files`; version matches `VERSION_RE`; `files` is a non-empty object whose every key fully matches `OWNED` and whose every value matches `HASH_RE`; `digest` matches `HASH_RE` and equals `assets.digest(files)`. Each failure raises `MetadataError("<what>: <reason>")` with a reason from `not an object`, `unexpected or missing keys`, `bad version`, `bad file entry <path>`, `digest does not match files`.
- `load_manifest(target) -> dict | None`: `None` when the file is absent; a symbolic link or non-regular file, invalid JSON, a key set other than `schema`, `tool`, `version`, `digest`, `files`, `schema != 1`, `tool != "tld"` or a failing `check_state` raises `MetadataError`.
- `load_journal(target) -> dict | None`: the same for the journal: keys exactly `schema`, `from`, `to`, `removing`; `from` is `null` or a valid state, `to` a valid state, and `removing` equals `sorted(set(from.files) - set(to.files))` (empty without `from`).
- `bind(manifest, journal) -> str`: `"resume"` when the installed manifest is the journal's `from` state (no manifest when `from` is `null`), `"finish"` when it equals the journal's `to` state (the new manifest was written and only the journal removal is left); anything else raises `MetadataError("installed state matches neither the previous nor the intended state of the pending apply")`. States are equal when version, digest and files are equal.

`src/tld/install/lock.py` (phase p4) is the one exclusive writer lock, a file and no daemon:

- `class Locked(Exception)` carries the message.
- `held(target, *, break_lock=False)` is a context manager used by `apply` and `remove` around the whole preflight and execution. It creates `<target>/tld-assets.lock` with `os.open(..., O_WRONLY|O_CREAT|O_EXCL|O_NOFOLLOW, 0o644)`, `os.fchmod(fd, 0o644)` (so the umask cannot hide it from `check` run by another user) and writes `{"pid", "host", "since"}` (`os.getpid()`, `socket.gethostname()`, a UTC ISO-8601 time). On exit it deletes the file only when its content still names this process.
- When the file exists: a reader that finds it empty or truncated retries the read up to 5 times, 0.1 s apart (the creator may be between create and write); a `PermissionError` raises `Locked("locked (the lock file is not readable): the holder is probably another user's install")`; content that is still unreadable or malformed raises `Locked("unreadable lock file: remove it by hand once no install is running")`; a holder on this host whose pid is alive (`os.kill(pid, 0)` does not raise `ProcessLookupError`) or on another host raises `Locked("locked by pid <pid> on <host> since <since>")`; a holder on this host whose pid is gone raises `Locked("stale lock from pid <pid> on <host> since <since> (not running): confirm no install is running, then rerun with --break-lock")`. With `break_lock=True` only the stale case is overridden: the file is deleted and created again with `O_EXCL` (a failure there raises the live-holder message); a live or foreign-host holder and an unreadable file still refuse.
- `read(target) -> dict | None` returns the parsed lock content for `check` (`None` when absent, `{"unreadable": True}` when malformed).

### 3.4 Apply, check and remove (`src/tld/install/tree.py`)

**The guarantee.** Replacing one file is atomic (a temporary file in the same directory and `os.replace`). Installing the whole set is not: with the flat layout there is no single switch, so a reader can see a mix of old and new files until apply finishes. What apply guarantees is recoverability: the journal names the old and the intended state before the first file changes, any interruption leaves the journal (and, after a killed process, the lock), `check` reports that state as a problem and never as healthy, and rerunning the same apply completes it. The runbook therefore requires no active tld or OpenCode work during a deployment change and a passing `check --strict` on the host and in the container before work resumes.

Target rules (`check_target(target: Path, *, write: bool) -> None`, raises `TargetError(message)`):

| Condition | Message |
|---|---|
| not absolute | `target must be an absolute path: <t>` |
| is a symbolic link (`os.path.islink`) | `target is a symbolic link: <t>` |
| not a directory | `target is not a directory: <t>` |
| `write` and `not _writable(t)` (`os.access(t, os.W_OK)`) | `target is not writable: <t> (check works on a read-only mount; apply and remove do not)` |
| `write` and `not _owned(t)` (`os.stat(t).st_uid == os.geteuid()`) | `target is not owned by the running user: <t>` |

`_writable`, `_owned`, `_replace = os.replace` and `_unlink = os.unlink` are module-level names so tests can replace them (`tree.py` deletes only through `_unlink`; `lock.py` uses its own `os.unlink`).

**The reserved namespace.** `namespace_entries(target) -> list[str]` returns, sorted, the relative path of every file, symbolic link or other non-directory below the target that lives in the reserved namespace: any entry whose name starts with `tld-` directly under `agents/`, `commands/` or `skills/` (everything below such an entry, recursively, for a folder), and every entry named `tld-*` directly under `agent/`, `command/` or `skill/` (the singular folders). Empty directories are not entries, except a directory whose name ends in `.tld-tmp` (a temporary name that is not a regular file is always an entry). Apply, check and remove all use this one function, so they agree. Membership proves nothing about ownership: only a path listed in a valid manifest or journal is owned, and deletion needs the recorded hash to match as well.

**Preflight** (`plan_apply(target, files, version, *, allow_downgrade=False) -> ApplyPlan`, no writes). Load the old manifest `o` and the journal `p` (`None` when absent) with `meta`; a `MetadataError` becomes `Refused([(MANIFEST or PENDING, "unreadable: <reason>")])`. When `p` exists, `mode = meta.bind(o, p)` (an inconsistent pair is refused as `(PENDING, "<error text>")`). Let `new = assets.hashes(files)`. Refusals are collected as `(path, reason)` and raised together as `Refused(problems)`:

1. Every key of `files` matches `OWNED`, else `ValueError` (a builder bug, not a refusal).
2. `p` exists and (`p["to"]["version"] != version` or `p["to"]["digest"] != digest(new)`): refuse `(PENDING, "pending apply of <to.version> (<to.digest[:12]>): finish it with that same version first")`. There is no way around a pending transaction other than finishing it.
3. Version: when `o` exists and `version != o["version"]`: both match `^\d+\.\d+\.\d+$` and the new tuple is lower, or either does not match: without `allow_downgrade` refuse `(MANIFEST, "installed <o.version> is newer than <version>: use --allow-downgrade")` or `(MANIFEST, "cannot compare versions <o.version> and <version>: use --allow-downgrade")`.
4. The namespace: `known` is the union of the paths of `o`, of both states of `p` and of `files`. Each namespace entry that is below a singular folder is refused `(<path>, "tld entry in a singular folder")`. Each other entry not in `known` is refused `(<path>, "unlisted tld- entry")`, except a temporary file `<q>.tld-tmp` where `q` is in `p.to.files` and the entry is a regular file (a leftover of the pending transaction, deleted by execute step 2 whatever its path is classified as); a temporary file of an owned path without that justification is refused `(<path>, "unexpected temporary file")`. Files that merely look like installer files (for example `.tld-tmp-1` or `notes.tld-tmp`, or any name outside the namespace) and empty directories are not entries and are never touched.
5. Foreign skill names: for every `skills/*/SKILL.md` and `skill/*/SKILL.md` whose folder name does not start with `tld-`, the first front-matter block's line matching `^name:\s*["']?(tld-[^"'\s]*)` refuses `(<that path>, "skill name tld-... is reserved")`.
6. Parent paths of everything the transaction touches: for each path of `files`, of `o`, and of both states of `p`, and each of its ancestors below the target (`skills`, `skills/tld-x`, ...): an existing symbolic link refuses `(<dir>, "symbolic link")` and an existing non-directory refuses `(<dir>, "not a directory")`; absent ancestors are fine. Removals and recovery are checked exactly like writes.
7. For each path of `files` with new hash `n`, old hash `oh` (from `o`, else `None`) and current file (`lstat`): absent means **write**; a symbolic link refuses `(path, "symbolic link")`; not a regular file refuses `(path, "not a regular file")`; with current hash `c`: `oh is not None and c == n`, or `c == n` and `p` lists this path with hash `n`, means **unchanged**; `oh is not None and c == oh` means **write**; otherwise refuse `(path, "foreign file")` when `oh is None` (a foreign file is never adopted, even byte-identical), else `(path, "modified since install")` (an edited owned file is refused on every apply, also of the same version, unless it was edited to equal the new content).
8. Removals: each path of `o` not in `files`: absent is skipped; a symbolic link or non-regular file refuses as in 7; `c == oh` means **remove**; otherwise refuse `(path, "modified since install")`.

`ApplyPlan` (dataclass): `write`, `remove`, `unchanged` (lists of paths), `old: dict | None`, `new: dict` (the new manifest), `recovering: str | None` (`None`, `"resume"` or `"finish"`). It is a no-op when `write` and `remove` are empty, `recovering` is `None` and `o == new`.

**Execute** (`apply(target, files, version, *, allow_downgrade=False, break_lock=False) -> ApplyPlan`): `check_target(write=True)`, then inside `lock.held(target, break_lock=break_lock)` run the preflight; when it is a no-op return it. Before every write, delete and directory removal, `_check_parents(target, path)` looks at each ancestor with `lstat` and raises `Refused` on a symbolic link or non-directory (a changed tree between preflight and action stops the run, it never follows a link). In this order:

1. Delete a leftover `tld-assets.pending.json.tld-tmp` (a regular file; anything else is refused), then write the journal `{"from": o state or null, "to": the new state, "removing": the plan's remove list}` through `write_atomic`; when `p` already exists keep it unchanged.
2. Create missing directories with `os.mkdir` and then `os.chmod(d, 0o755)`; never chmod an existing directory. `skills`, `agents`, `commands` may be created and are never removed. For each path of `to.files` of a pending journal whose temporary name exists as a regular file, delete it (the preflight justified it in step 4); for a path of `write` whose temporary name exists otherwise, refuse.
3. Write each file of `write` with `write_atomic`: create `<path>.tld-tmp` with `os.open(..., O_WRONLY|O_CREAT|O_EXCL|O_NOFOLLOW, 0o644)`, write, `fsync`, close, `os.chmod(tmp, 0o644)`, `_replace(tmp, path)`, `fsync` the directory; when an exception (not a kill) interrupts it, it deletes its own temporary file before re-raising. Order: skill files other than `SKILL.md`, then the `SKILL.md` files, then `agents/`, then `commands/`, each group sorted.
4. Delete each path of `remove`, then, for every path of `o` that is not in `files` (also those already absent after an interruption), `os.rmdir` its parents upward as long as each is a directory below the target that is a prefix of an owned path of `o` and that starts at or below `skills/tld-<name>`; `os.rmdir` of a non-empty directory is ignored, so an unexpected file keeps its folder. Nothing else is swept: an empty folder or a file that no manifest lists is never deleted.
5. Delete a leftover `tld-assets.json.tld-tmp` (a regular file; anything else is refused), write the new manifest with `write_atomic`, then delete the journal. In `"finish"` mode only the journal is deleted. A `FileExistsError` from the exclusive create of any temporary file during execute becomes `Refused([(<path>, "unexpected temporary file")])`.

**Check** (`check(target) -> CheckResult`, `src/tld/install/state.py`, phase p6; never writes and works on a read-only tree): `CheckResult` has `manifest: dict | None`, `journal: dict | None`, `problems: list[tuple[str, str]]`. It reads the lock, the journal and the manifest, hashes every file, and then reads the lock and the journal again. Problems, in this order: an unreadable manifest or journal (`unreadable`); a lock file (`locked`: a writer is running, or died and left it); a journal (`pending`); a journal that disagrees with the manifest (`unreadable`, via `meta.bind`); each manifest path that is absent (`missing`) or not a regular file or whose hash differs (`modified`); each namespace entry that is in neither the manifest nor either state of a bound journal, other than a journal-justified temporary file (`q.tld-tmp` for `q` in the journal's `to.files`), that is `unlisted` (the same known set as apply); each journal-justified temporary file that is `leftover`; and `locked` or `pending` again when the second reads differ from the first (a writer started during the check). A lock file that cannot be read (`PermissionError`) counts as `locked`. A check with any problem is never healthy.

**Remove** (`remove(target, *, break_lock=False) -> RemoveResult`, `src/tld/install/state.py`, phase p6): `RemoveResult` has `removed`, `kept` and `left_in_place` (lists of paths). Inside `lock.held`: first the journal (a `MetadataError` from `meta` becomes `Refused([(<file>, "unreadable: <reason>")])`, as in apply), while one exists refuse with `Refused([(PENDING, "pending apply of <to.version> (<to.digest[:12]>): finish it with that same version of apply; remove cannot run")])`, also without a manifest; then `TargetError("not installed: no tld-assets.json in <t>")` when there is no manifest. Preflight all manifest paths like apply (parents, symbolic links and non-regular files refuse the whole remove before anything is deleted). Then delete each manifest path whose current hash equals the recorded one; keep the others (`kept`); a manifest path that is absent counts as removed (so a rerun after an interrupted remove exits 0); remove the empty parent folders of every manifest path, absent ones included, with apply step 4's rule; delete a leftover regular `tld-assets.json.tld-tmp` first (anything else is refused). Namespace entries that no manifest lists stay and are reported in `left_in_place`; they never change the exit code and are never deleted. When nothing is kept, delete the manifest last; otherwise rewrite it atomically with only the kept paths, their recorded hashes, the version and a recomputed digest. An interrupted remove leaves the lock and is completed by `--break-lock` and a rerun.

### 3.5 Command line (`src/tld/install/opencode.py`, phase p6)

`src/tld/cli.py` gets `("install", "opencode"): ("tld.install.opencode", (), "apply | check | remove of the native OpenCode assets")` after the last `ops` row. `main(argv) -> int` uses argparse subcommands; every subcommand requires `--target`; `apply` also takes `--dry-run` and `--allow-downgrade`; `apply` and `remove` take `--break-lock`; `check` takes `--strict`. Exit codes: 0 ok, 1 refused or problem or target error, 2 usage (argparse), 3 not installed (check only). All lines go to stdout except target errors and refusals, which go to stderr. Every message starts with `tld install opencode: ` except the lines of the table marked *bare*:

| Case | Output |
|---|---|
| target error | `tld install opencode: <TargetError message>` (exit 1) |
| refusal | one line per problem `tld install opencode: refused: <path>: <reason>`, then `tld install opencode: nothing was written` (exit 1) |
| lock | `tld install opencode: refused: tld-assets.lock: <Locked message of section 3.3>`, then `tld install opencode: nothing was written` (exit 1) |
| apply done | `tld install opencode: applied <version> (<digest[:12]>): <w> written, <u> unchanged, <r> removed` |
| apply no-op | `tld install opencode: unchanged <version> (<digest[:12]>): <n> files` |
| apply `--dry-run` | *bare* lines `write <path>`, `remove <path>`, then a unified diff (`difflib.unified_diff`, `a/<path>`, `b/<path>`) for each changed existing `agents/` file, then `tld install opencode: dry run: <w> to write, <u> unchanged, <r> to remove; nothing was written` |
| check ok | `tld install opencode: ok: tld-assets <version> (<digest[:12]>), <n> files` |
| check note | `tld install opencode: note: running tld is <running>, installed assets are <installed>` (no effect on the exit code) |
| check strict | with `--strict` the note becomes the problem `tld install opencode: problem: version: running tld is <running>, installed assets are <installed>` |
| check problem | `tld install opencode: problem: <path>: <missing\|modified\|unlisted\|leftover\|unreadable\|locked>`, then `tld install opencode: check failed: <n> problems` (exit 1) |
| check pending | `tld install opencode: problem: apply is pending (<from version or none> -> <to version>): rerun the same apply (after a killed run: with --break-lock)` (counts as a problem) |
| check not installed | `tld install opencode: not installed: no tld-assets.json in <t>` (exit 3 only when there is also no journal and no lock; a journal or a lock without a manifest is a problem, exit 1) |
| remove done | `tld install opencode: removed <n> files` (exit 0) |
| remove pending | `tld install opencode: refused: tld-assets.pending.json: pending apply of <to.version> (<digest[:12]>): finish it with that same version of apply; remove cannot run`, then `tld install opencode: nothing was written` (exit 1) |
| remove left | one line `tld install opencode: left in place (not owned): <path>` for each unlisted namespace entry (no effect on the exit code) |
| remove kept | one line `tld install opencode: kept modified file: <path>` each, then `tld install opencode: removed <n> files, kept <k>` (exit 1) |

`apply` builds the asset set with `assets.build()` and the version `tld.__version__`, read as an attribute of the `tld` module at call time (no `from tld import __version__`); `--dry-run` runs `plan_apply` only and takes no lock.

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

followed, for each checklist the card links as `../checklists/<name>.md` (in order of first link, each once), by `\n## Appendix: checklists/<name>.md\n\n<checklist text>`. The file ends with exactly one newline. `mode: primary` because only `opencode run --agent` with a primary agent is proven in this deployment; no agent has a `model` line, so each runs on the configuration's default model. That is not a guarantee of local inference: the installer does not control the default, and every smoke run in the runbook passes `--model bifrost/local-coder` explicitly.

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
- The host tld, the container `coder`'s tld and the installed assets must carry the same version; section 3.10 fixes the order, and `check --strict` fails when they differ.
- Upgrade: install the newer tld with `deploy/install.sh` (it keeps the previous venv), then `apply`.
- Rollback: reinstall the previous tld version with `TLD_VERSION=<previous> sh install.sh` (it reuses the kept venv), then `apply --allow-downgrade`. For the first release there is no previous version: rollback is `remove`.

### 3.8 Module layout

`src/tld/install/__init__.py` (docstring only), `source.py` (3.2), `assets.py` (3.3, 3.6), `meta.py` and `lock.py` (3.3), `tree.py` (3.4: apply), `state.py` (3.4: check and remove) and `opencode.py` (3.5). New tests: `tests/core/test_install_source.py`, `tests/core/test_install_wheel.py` (slow), `tests/core/test_install_assets.py`, `tests/core/test_install_meta.py`, `tests/core/test_install_lock.py`, `tests/core/test_install_tree.py` (apply), `tests/core/test_install_check.py` (check and remove), `tests/core/test_install_opencode_cli.py`, `tests/core/test_python3_shim.py` (slow), `tests/core/test_install_runbook.py`.

### 3.9 The `python3` test shim

The product keeps saying `python3` (the Claude plugin's hook commands and MCP entry); a test that substitutes `sys.executable` into them would no longer test the shipped command, and a PATH change for the whole suite would hide tests of a genuinely missing interpreter. The shim is therefore opt-in and narrow. `tests/conftest.py` gains:

- `SHIM_TESTS`, a literal tuple of `(file, test function name)`: `("tests/adapters/claude/test_evals_hooks.py", "test_payload_follows_the_documented_shape")`, `("tests/adapters/claude/test_evals_hooks.py", "test_real_hooks")` and `("tests/adapters/claude/test_hooks_config.py", "test_every_hook_command_runs_as_written")`, and `shim_applies(relpath: str, name: str) -> bool` that is true exactly for those pairs (`name` is the item's `originalname`, so every parameter case matches). These are the 23 tests that fail when PATH has no `python3`, reproduced on 2026-12-20 with a PATH that has the usual tools and no `python3`: `test_evals_hooks.py::test_payload_follows_the_documented_shape`, the 21 `test_evals_hooks.py::test_real_hooks[*]` cases and `test_hooks_config.py::test_every_hook_command_runs_as_written`. `tests/core/test_hooks_shell.py` and the rest of `tests/adapters` pass without a shim. No existing test asserts a missing `python3`.
- a session-scoped fixture `python3_shim(tmp_path_factory) -> Path` that writes an executable script `python3` into `tmp_path_factory.mktemp("python3-shim")` with the content `#!/bin/sh\nexec <shlex.quote(sys.executable)> "$@"\n` (mode 0o755) and returns the directory (a script, not a symlink, keeps the venv's interpreter and packages);
- an autouse function-scoped fixture `_python3_on_path(request, monkeypatch)` that does nothing unless `shim_applies(<the test file path relative to the repository root, POSIX>, request.node.originalname)`; then it requests `python3_shim` through `request.getfixturevalue` and prepends that directory to `PATH` for that one test. (A mark added in `pytest_collection_modifyitems` would be too late to add a fixture, so the decision is made inside an autouse fixture.)

The shim does not touch `tests/core/test_install_sh.py`, which sets its own PATH (`tests/core/test_install_sh.py:119`). The eleven historical container failures are a separate, unresolved fact: their IDs are unknown and may differ from the 23 above (a musl Python, other missing tools). The runbook's container baseline step (section 3.10) records the real list. This replaces the delivery doc's "make those tests call `sys.executable`"; the retirement phase records the change there.

### 3.10 Deployment runbook (`docs/guides/opencode-native-install.md`, phase p7)

A standalone Docker guide with these section headings, in order: `Prerequisites and version checks`; `Quiet period`; `Ownership and permissions`; `Install tld (host and container)`; `Apply the assets`; `Verify`; `Upgrade`; `Rollback`; `Uninstall`; `Interrupted apply and stale lock`; `Troubleshooting`; `Live acceptance`; `Acceptance record`.

- **Variables.** Host-specific values are shell variables set once at the top, with the reference deployment's values as the example: `CONFIG_DIR=/srv/tkcs/code/configs/opencode`, `COMPOSE_DIR=/srv/tkcs/code`, `CONTAINER_CONFIG=/home/coder/.config/opencode`, `SERVER=http://127.0.0.1:4096`, and `TLD_VERSION=<X.Y.Z>` (the one version everything is installed at).
- **Quiet period.** Apply, remove, upgrade and rollback change files that a running OpenCode server may read at any moment, and the flat layout has no atomic switch (section 3.4). The guide requires: no active tld or OpenCode session or run uses the tld assets (the owner confirms it; the guide does not stop or restart anything); the change is made; `check --strict` passes on the host and in the container; only then does work resume.
- **Version synchronization.** Three things carry a version: the administrator's host tld, the container `coder`'s tld, and the installed assets (the manifest). They must be equal. For install, upgrade and rollback the order is: install `TLD_VERSION` on the host (`deploy/install.sh`), install the same `TLD_VERSION` for `coder` in the container (`TLD_PYTHON=/opt/tkcs-python/bin/python3 TLD_BIN_DIR=/home/coder/.local/bin`, run by absolute path; `/home/coder` is the `agent-home` volume), apply on the host, then run `tld --version` on both sides and `check --strict` on both sides. `check` alone only reports a differing CLI as a note; `check --strict` turns it into a failure, so a mismatch can never pass the acceptance. After the owner-approved recreation of the container (a restart: separate approval, never done by this guide), `tld --version` and `check --strict` must pass again as `coder`, which proves the CLI and the read-only config mount persist.
- **Apply.** `tld install opencode apply --target "$CONFIG_DIR" --dry-run`, then without `--dry-run`, as the owner of the directory (never with sudo for another owner). A refusal changes nothing; each reason has a remedy under Troubleshooting.
- **Interrupted apply and stale lock.** `check` shows `locked` and `pending`; confirm no install runs; `apply ... --break-lock` with the same tld version finishes it; `check --strict` passes. A second administrator never needs `--break-lock` while the first run is alive. A resumed downgrade repeats `--allow-downgrade`. Before every apply the guide has the administrator take a backup (`cp -a "$CONFIG_DIR" "$BACKUP"`, a directory the admin owns); when a journal cannot be finished (an asset was edited during the window, or the manifest was deleted by hand), the manual procedure is: restore the backup, or move the journal aside after reading it, then run `check`.
- **Collisions are tested on a scratch copy.** The collision, interruption and uninstall exercises run on `cp -a "$CONFIG_DIR" "$SCRATCH"` (a temporary directory the admin owns), never by planting files in the live tree.

The live acceptance list (each a step with its expected result; the owner records pass or fail on issue #133; no step uses a cloud alias, and every inference smoke run passes `--model bifrost/local-coder` explicitly):

1. Baseline before any change: host `tld`/`python3` versions, container versions; a hash list made with `find "$CONFIG_DIR" /srv/tkcs/code/configs/opencode-policy -type f -exec sha256sum {} +` (the config tree and the policy tree, `opencode.json` and `opencode.json.bak` included) saved before and compared after.
2. Container test baseline: as `coder`, clone the release tag into a writable directory under `/home/coder`, create a venv with `/opt/tkcs-python/bin/python3`, install `tests/requirements.txt`, run the full `pytest -q -p no:cacheprovider tests` (the slow tests included); record the failing test IDs as the new container baseline. The release already carries the shim, so the 23 of section 3.9 are not expected to fail, and the historical eleven cannot be reproduced from this tag; any failure that remains is a new fact to report. No inference is called.
3. Scratch copy (`SCRATCH=$(mktemp -d)`, copied from `$CONFIG_DIR`, and `rm -rf "$SCRATCH"` afterwards because it holds `opencode.json`): a planted `agents/tld-code-reviewer.md` is refused as a foreign file; a planted `agents/tld-x.md` (not an asset path) is refused by apply as an unlisted entry, reported by `check` as `unlisted`, and left in place by `remove`; a symbolic link and a stray `<asset>.tld-tmp` are refused; look-alike files (`.tld-tmp-1`, an empty `skills/tld-old/`) are preserved; a lock file naming a live process (the guide gives the literal commands: start `sleep 600`, write the JSON lock with its pid, host and a time) refuses apply and remove, a lock naming an exited pid is refused until `--break-lock` and then recovered by a rerun (the `kill -9` of a real apply is covered by `test_install_tree_killed_process_recovery`, since a manual apply ends in milliseconds); `remove` keeps every non-tld file.
4. Live clean install, repeat install (unchanged), and the step 1 hashes unchanged.
5. Versions: host, container and manifest equal; `check --strict` exit 0 on the host and as `coder` against the read-only mount.
6. Discovery on OpenCode 2.6.4: find the list routes from the server's own route documentation (probe, recorded), then confirm the server lists all eleven `tld-` agents, both skills (`tld-native`, `tld-methodology`) and both commands (`tld-check`, `tld-validate-plan`). When the assets are not listed, record "not listed, may need a restart" and do not restart anything. Where a list route cannot be found, record "not observable" and use the weaker evidence of an `opencode run --agent tld-code-reviewer --model bifrost/local-coder` smoke that names the skill; do not count it as discovery of commands.
7. Permission enforcement for a read-only review agent: with `--agent tld-code-reviewer --model bifrost/local-coder` in a throwaway directory (`mkdir -p /workspace/tld-probe && cd /workspace/tld-probe`, removed afterwards), not the `/workspace` root, one run asks it to create `/workspace/tld-probe/edit.txt` with its edit tool and one asks it to run `touch /workspace/tld-probe/shell.txt`. Expected: neither file exists afterwards and the run shows an attempted tool call that was denied (use `--format json` tool events or the server log as evidence); when the model never attempts the tool, record the step as inconclusive, not as pass; one allowed command (`pwd`) still works. Record what OpenCode actually did, including whether the `*` resource is accepted for non-shell actions, whether the `/etc/opencode` policy changes the outcome and whether reading outside `/workspace` is gated. Remove any probe file found and report it as a failure.
8. Inference smoke with the TKCS default agent and `--model bifrost/local-coder` behaves as before (provider and policy settings preserved). An agent without a `model` line takes the configuration's default model, which the installer does not control, so no step relies on it for local inference.
9. Upgrade and rollback with two releases when a second exists, each with the version synchronization above.
10. Persistence across the owner-approved container recreation (above).
11. `remove` is not run on the live tree unless the owner decides to uninstall.

The acceptance record is a table of these eleven steps with pass, fail or not observable, the observed behaviour for step 6 to 8, and the date; the owner posts it on issue #133.

### 3.11 Rejected alternatives

- A stage directory copied by hand (the delivery doc's proposal): the owner chose host apply; `--dry-run` shows the same information without a second tree.
- Versioned asset folders behind a `tld-current` symlink: OpenCode's symlink handling is undocumented and the owner chose the flat layout; the journal and manifest give recovery instead.
- Agents reading role cards from the skill folder at run time: `external_directory` asks for paths outside the project, so the cards and checklists are embedded in each agent.
- A local-wheel mode in `install.sh`: the owner chose acceptance after release.
- `mode: subagent` agents: not proven in this deployment.
- Sweeping every `.tld-tmp-*` file and every empty `tld-*` folder: names prove nothing about ownership; temporary files have one deterministic name per owned path and folders are removed only when they held an owned file.
- A lock daemon, a transaction framework or automatic stale-lock breaking: a lock file with an explicit `--break-lock` is enough for one administrator.
- A PATH shim for the whole test suite: it would hide real missing-interpreter behaviour; the shim is opt-in for 23 named tests.

### 3.12 Spec change

`openspec/changes/opencode-native-install/` adds the capability `opencode-asset-install` with twelve requirements and 33 scenarios (validated with `tld ops spec validate --profile .tld/toolkit.yaml --change opencode-native-install`, exit 0).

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

**After implementation:** none inside this plan. Live deployment acceptance (section 3.10) needs a released tld and the owner chose to run it only after a separately approved release; it is not a `manual_after` item and the pull request does not claim it. After the release, the owner follows `docs/guides/opencode-native-install.md` on the host and records each of its eleven live acceptance steps on issue #133 (about 90 minutes including the container test baseline; the container recreation step needs a separate approval).

## 5. Risks and open questions

- Live behaviour is unverified until the post-release acceptance (section 3.10): how OpenCode 2.6.4 lists skills and commands (`debug skill` does not exist; the route is found by probe, and "not observable" is a recordable result), whether a running server reloads new assets without a restart (a restart is an infrastructure change that needs separate approval), whether the `/etc/opencode` policy overrides agent permissions, whether `resource: "*"` is accepted for non-shell actions, and whether reading outside the project is gated. Static YAML tests prove the files, not these behaviours; the acceptance record, not the tests, states the effective behaviour. A failure becomes a follow-up issue, not a silent fix.
- The default model of an agent without a `model` line is the configuration's default and may not be local; no test or doc here claims otherwise, and every smoke run names `bifrost/local-coder`.
- Installing the whole set is recoverable, not atomic. A running OpenCode can read a mix of old and new assets until apply finishes; the quiet period in the runbook is a procedure, not something the tool can enforce.
- Two administrators breaking the same stale lock at the same moment can both proceed; the tool assumes one administrator, and the runbook says so.
- The lock is a file: after a killed process it stays until `--break-lock`, deliberately manual. A lock on a network filesystem or in a different container (another host name) is never broken by the tool.
- The feature pull request carries `Closes #133`, so merging closes the issue before the live acceptance; the owner reopens it or records the acceptance as comments.
- The container test baseline (live step 2) may fail to install test requirements on musl Python 3.13 (wheels); that is recorded, not worked around in this plan. The eleven container failures remain unlisted until that step runs; the 23 reproduced emulated-PATH failures are a different, narrower fact. `tests/core/test_install_sh.py` sets its own PATH and is not affected by the shim.
- Two read-only tests skip when run as root; CI runs non-root. In a root container only the monkeypatched tests cover "Check on a read-only tree" and "Apply on a read-only tree".
- The explicit package list must track new subpackages; `tests/core/test_install_source.py` fails when a directory under `src/tld` with an `__init__.py` is missing from it.
- setuptools behaviour for content packages without `__init__.py` was proven in one scratch build only; p1 stops with `status=blocked` when the wheel misses content files.
- The checksum of `install.sh` proves integrity, not authenticity (`SECURITY.md`).
- The architecture docs still name OpenCode 2.5.1 while the deployment runs 2.6.4; p7 corrects only the installation section, decision D7 and the rollback bullet.
- Rollback of the first release is `remove` only; agents are primary, so they appear in the agent picker next to the TKCS agents.
- Sizing: the engine is split over p4 (metadata, lock), p5 (apply in `tree.py`) and p6 (check and remove in `state.py`, the CLI), which makes seven phases instead of the six first accepted; the owner's revision grew the engine past one M phase. A worker whose file passes about 450 lines stops with `status=blocked`.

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
      5. Create `tests/core/test_install_source.py` with: `test_install_source_checkout_trees` (`git ls-files` of the five content directories lists only `.md` files, so nothing else can be left out of the wheel; for each name of `CONTENT`, `read_tree(name)` keys equal the `.md` files `git ls-files <dir>` lists below that directory, relative, and the bytes equal the files); `test_install_source_installed_layout_wins` (monkeypatch `source._installed_root` to a temp dir holding `roles/x.md`: `read_tree("roles") == {"x.md": ...}`); `test_install_source_missing_content` (both roots absent via monkeypatch: `SourceError` with the exact text); `test_install_source_unknown_name`; `test_install_source_package_list` (parse `pyproject.toml` with `tomllib`: there is no `packages.find` table; `packages` equals the dotted names of every directory under `src/tld` that holds an `__init__.py` plus `tld.content.<name>` for each `CONTENT` key and `tld.content.playbooks.policies`; each content package maps in `package-dir` to `CONTENT[name]` or `playbooks/policies`).
      6. Create `tests/core/test_install_wheel.py`, marked `@pytest.mark.slow`, test `test_install_wheel_carries_content`: export `git archive HEAD` plus the working-tree content files into a fresh temporary directory (so no stale `build/` is reused and the checkout stays clean), then run `[sys.executable, "-m", "pip", "wheel", "--no-deps", "--no-build-isolation", "-w", <tmp>, <that directory>]` (check=True); a session-scoped fixture `built_wheel` in `tests/core/conftest.py` is not needed: put it in this test file and import it in `test_install_assets.py`, open the one `.whl` with `zipfile`; assert the set of members under `tld/content/` (excluding `__init__.py` files and `.pyc`) equals `tld/content/<name>/<rel>` for every `read_tree(name)` entry and `tld/content/playbooks/policies/...` is included, with equal bytes; assert the wheel still holds `tld/schema/*.json`, `tld/templates/*`, `tld/board/web/*` and every `src/tld/**/*.py` that `git ls-files` lists.
      Stop (status=blocked) when the built wheel lacks content files with the mapping of section 3.2, or when an existing test that builds or inspects the package fails.
    acceptance:
      - ".venv/bin/python -m pytest -q tests/core/test_install_source.py tests/core/test_install_wheel.py passes (part of the scenario \"Wheel carries the content\"; p3 completes it)"
  - id: p2-test-path
    title: A narrowly scoped python3 shim for the tests of the shipped hook commands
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
      - tests/adapters/claude/test_evals_hooks.py
    verify:
      - run: .venv/bin/python -m pytest -q -k python3_shim
    brief: |
      Read first: docs/plans/133/plan.md (section 3.9), tests/conftest.py, tests/adapters/claude/test_hooks_config.py
      Implement section 3.9 of docs/plans/133/plan.md exactly. Do not change any product file: hook commands and the MCP entry keep saying `python3`. Do not make the shim global: it applies only to the tests of `SHIM_TESTS`.
      1. In `tests/conftest.py`, after `_isolated_git_config`, add `SHIM_TESTS`, `shim_applies`, the session-scoped fixture `python3_shim` and the autouse fixture `_python3_on_path` of section 3.9 (import `shlex` at the top). Docstring of `python3_shim`: `"""The plugin's hook commands say python3; this directory holds a python3 that runs this interpreter (tests only, opt-in)."""`.
      2. Create `tests/core/test_python3_shim.py` with: `test_python3_shim_hook_tests_without_python3` (marked `@pytest.mark.slow`: build `<tmp>/bin` holding a symlink to every executable file of every directory of the current `PATH` (the first of each name wins) except names `python`, `python3` and names starting with `python3.`; assert `shutil.which("python3", path=str(bin)) is None`; run `[sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/adapters/claude/test_evals_hooks.py", "tests/adapters/claude/test_hooks_config.py", "tests/adapters/claude/test_mcp_json.py", "tests/core/test_python3_shim.py::test_python3_shim_unlisted_probe"]` with `cwd=ROOT` and an environment copied from `os.environ` whose `PATH` is only `<tmp>/bin` plus `SHIM_PROBE_EXPECT_NONE=1`; assert exit 0 and print the tail of the output on failure; the listed tests pass only because the fixture put the shim on PATH, and the probe proves an unlisted test still sees the real absence); `test_python3_shim_unlisted_probe` (a plain test: `which = shutil.which("python3")`; assert `which` is not below a directory named `python3-shim*`; when the environment variable `SHIM_PROBE_EXPECT_NONE` is `1` also assert `which is None`); `test_python3_shim_matching_rule` (`shim_applies` is true for the three listed pairs and false for another test of `test_evals_hooks.py`, for another test of `test_hooks_config.py` and for `test_mcp_json.py`; and a subprocess `pytest --collect-only -q tests/adapters tests/core/test_hooks_shell.py` whose collected node ids, with parameters removed, give exactly 23 collected items (not de-duplicated) for which `shim_applies` is true); `test_python3_shim_hook_commands_unchanged` (`adapters/claude/hooks/hooks.json` still has `python3` as the first word of every hook command, and `.mcp.json` of the Claude adapter still says `python3`), `test_python3_shim_script_runs_this_interpreter` (the script text contains `shlex.quote(sys.executable)`, and running it with `-c "import sys; print(sys.prefix)"` prints `sys.prefix`).
      Stop (status=blocked) when the restricted run fails for a reason other than a missing `python3` (name the tests and the missing tool), or when the fixture changes the outcome of a test outside `SHIM_TESTS`.
    acceptance:
      - ".venv/bin/python -m pytest -q tests/core/test_python3_shim.py passes: the listed hook tests pass with no python3 on PATH and an unlisted test still sees it missing"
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
      3. Create `src/tld/install/assets.py` with `OWNED`, `MANIFEST`, `PENDING`, `LOCK`, `TEMP_SUFFIX`, `MANIFEST_SCHEMA`, `TOP_DIRS`, `SINGULAR_DIRS`, `ROOT_FILES`, `hashes`, `digest`, `manifest`, `dump`, `temp_name` (section 3.3; `meta.py` and `lock.py` of section 3.3 belong to p4) and `ROLE_KINDS`, `READ_ONLY_SHELL`, `permissions(kind)`, `render_agent(role, card, checklists)`, `lint(files)`, `build()` (section 3.6). Parse front matter in `lint` with `yaml.safe_load` of the text between the first two `---` lines.
      4. Create `tests/core/test_install_assets.py` with tests named: `test_install_assets_role_kinds_cover_roles` (keys equal the role card names); `test_install_assets_permissions_literal` (the three expected permission lists of section 3.6 are written out in the test as literal lists of `{action, resource, effect}` dicts, not taken from `permissions()`; for each of the eleven agents the parsed front matter `permissions` equals the literal of its kind from `ROLE_KINDS`, and in every list each `allow` entry comes after all `deny` entries); `test_install_assets_review_agent_read_only` (review agents: only `shell` entries allow, each exactly one of `READ_ONLY_SHELL`); `test_install_assets_edit_agent_asks` (edit kind: edit ask; command kind: edit deny; both: execute and shell ask, subagent, websearch and webfetch deny); `test_install_assets_no_model_line` (no agent text has a line starting with `model:`; no asset text claims that the default model is local); `test_install_assets_agent_embeds_card_and_checklists` (`agents/tld-code-reviewer.md` body equals the card followed by the appendix for `checklists/review.md`; `agents/tld-debugger.md` has no appendix); `test_install_assets_methodology_tree` (every roles, checklists, stacks and playbooks file appears byte-equal under `skills/tld-methodology/`); `test_install_assets_paths_owned` (every key matches `OWNED`; `opencode.json` and `agents/tkcs-x.md` do not match); `test_install_assets_lint_rejects` (a `model:` line, an allow with `*`, a changed permission list, an unknown asset source file each give a named problem or `ValueError`); `test_install_assets_deterministic` (two `build()` calls are equal and `digest` is stable); `test_install_assets_digest_and_manifest` (a fixed two-file input gives hand-computed hashes, a hand-computed digest from `digest(hashes(files))` and the exact `dump` bytes; `temp_name("agents/tld-a.md") == "agents/tld-a.md.tld-tmp"`); `test_install_assets_wheel_equals_checkout` (marked slow: build the wheel as in `tests/core/test_install_wheel.py`, extract it, monkeypatch `source._installed_root` to the extracted `tld/content`, `build()` equals the checkout `build()`).
      Stop (status=blocked) when `tests/core/test_no_project_words.py` flags a word in the asset texts of section 3.6 (report the word; do not reword the plan's text on your own), or when a role card has no non-empty line after its `# Role:` line.
    acceptance:
      - ".venv/bin/python -m pytest -q tests/core/test_install_assets.py passes, covering the scenarios \"Read-only role agent\", \"Edit role agent asks\", \"No model line\" and \"Wheel carries the content\""
      - ".venv/bin/python -m pytest -q tests/core/test_no_project_words.py passes"
  - id: p4-meta-lock
    title: Metadata validation and the writer lock
    depends_on: [p3-assets]
    complexity: S
    touches:
      - src/tld/install/meta.py
      - src/tld/install/lock.py
      - tests/core/test_install_meta.py
      - tests/core/test_install_lock.py
    edit:
      - src/tld/install/meta.py
      - src/tld/install/lock.py
      - tests/core/test_install_meta.py
      - tests/core/test_install_lock.py
    read:
      - src/tld/install/assets.py
    verify:
      - run: .venv/bin/python -m pytest -q -k install_meta
      - run: .venv/bin/python -m pytest -q -k install_lock
    brief: |
      Read first: docs/plans/133/plan.md (section 3.3), src/tld/install/assets.py
      Implement the `meta.py` and `lock.py` parts of section 3.3 of docs/plans/133/plan.md exactly. Do not edit assets.py.
      1. Create `src/tld/install/meta.py` with the names, rules and messages of section 3.3.
      2. Create `src/tld/install/lock.py` with the names, rules and messages of section 3.3.
      3. Create `tests/core/test_install_meta.py`: `test_install_meta_manifest_roundtrip` (`assets.manifest` then `dump` then `load_manifest` gives the same dict); `test_install_meta_manifest_rejects` (parametrized: schema 2, tool other, extra key, missing key, bad version, a path `opencode.json`, a path `agents/../x.md`, a hash of 63 characters, a digest that does not match, empty files, not JSON, a symbolic link in place of the file: each raises `MetadataError` with the reason text of section 3.3); `test_install_meta_journal_rejects` (`removing` not equal to from minus to, a `from` digest that does not match its files, a missing `to`, a non-owned path in `from.files`, an unsorted `removing`, `from: null` with a non-empty `removing`); `test_install_meta_bind` (resume for the previous state, finish for the intended state, for `from: null` with no manifest, and `MetadataError` for a third state, and for `from: null` with a manifest present that differs from `to`).
      4. Create `tests/core/test_install_lock.py`: `test_install_lock_exclusive_and_released` (a second `held` in the same process raises `Locked`; the file is gone after the block and after an exception in it); `test_install_lock_live_holder_refused` (a subprocess run with `PYTHONPATH=src` that runs `held`, prints `ready` and waits on stdin; the parent reads that line with a timeout before asserting: the message names its pid and the host, also with `break_lock=True`); `test_install_lock_stale_needs_break` (a subprocess takes the lock, prints `ready` and is killed with SIGKILL and reaped with `wait()`: without the flag the exact stale message, with `break_lock=True` the lock is taken; a lock written with another host name or an unreadable lock refuses even with the flag); `test_install_lock_empty_file_window` (deterministic: `lock.time.sleep` is monkeypatched so its first call writes the complete JSON; a lock file that is empty for the first reads and complete after is read as the live holder, never as `unreadable`; one that stays empty is `unreadable`), `test_install_lock_permission_error_is_locked` (the read is monkeypatched to raise `PermissionError`, so it also works as root) and `test_install_lock_mode_ignores_umask` (with `os.umask(0o077)` the file is 0644), `test_install_lock_release_keeps_foreign_lock` (the lock file replaced by another holder's content during the block is not deleted at exit).
      Stop (status=blocked) when a rule of section 3.3 cannot be shown with the API as written.
    acceptance:
      - ".venv/bin/python -m pytest -q -k install_meta passes (the metadata rules behind \"Inconsistent recovery metadata is refused\")"
      - ".venv/bin/python -m pytest -q -k install_lock passes, covering the scenarios \"Second writer is refused\" and \"Stale lock needs an explicit break\" at the engine level"
  - id: p5-apply
    title: Apply engine with collision refusal, ownership-safe cleanup and journal recovery
    depends_on: [p4-meta-lock]
    complexity: M
    touches:
      - src/tld/install/tree.py
      - tests/core/test_install_tree.py
    edit:
      - src/tld/install/tree.py
      - tests/core/test_install_tree.py
    read:
      - src/tld/install/assets.py
      - src/tld/install/meta.py
      - src/tld/install/lock.py
    verify:
      - run: .venv/bin/python -m pytest -q -k install_tree
    brief: |
      Read first: docs/plans/133/plan.md (section 3.4), src/tld/install/meta.py, src/tld/install/lock.py, openspec/changes/opencode-native-install/specs/opencode-asset-install/spec.md
      Implement section 3.4 of docs/plans/133/plan.md exactly, except `check` and `remove` (p6 adds them in `state.py`).
      1. Create `src/tld/install/tree.py` with `TargetError`, `Refused` (attribute `problems: list[tuple[str, str]]`), `ApplyPlan`, `_writable`, `_owned`, `_replace = os.replace`, `_unlink = os.unlink`, `check_target`, `namespace_entries`, `check_parents`, `write_atomic`, `plan_apply` and `apply`, with the exact reasons, order and modes of section 3.4. `check_parents`, `namespace_entries` and `write_atomic` are public names because p6 imports them.
      2. Create `tests/core/test_install_tree.py`. Use a small fixed asset dict (three owned files: one skill file plus its `SKILL.md`, one agent) and a fixture target holding `opencode.json`, `AGENTS.md`, `agents/tkcs-review.md`, `skills/tkcs-orchestrate/SKILL.md`, `scripts/telemetry/x.sh`. Tests, named: `test_install_tree_clean_install`; `test_install_tree_repeat_is_noop` (no regular file other than the lock changes its bytes, mode, inode or `st_mtime_ns`, directory mtimes are not compared, `_replace` is never called, and the lock file is gone); `test_install_tree_preserves_other_files` (content, mode and owner of every fixture file unchanged); `test_install_tree_foreign_file` (also a byte-identical foreign file is refused and never listed in the manifest); `test_install_tree_modified_owned_file` (also a same-version rerun after the edit is refused); `test_install_tree_symlink_path_and_parent` (a link at an asset path, at `skills/tld-x`, and at `agents`, each pointing to a directory outside the target that holds a file; that directory is unchanged afterwards); `test_install_tree_not_regular_file`; `test_install_tree_singular_folder`; `test_install_tree_foreign_skill_name`; `test_install_tree_unlisted_namespace_entry` (`agents/tld-x.md`, `skills/tld-old/notes.txt` and a file below `commands/tld-dir/` are each refused as `unlisted tld- entry`; `namespace_entries` lists them; nothing is written); `test_install_tree_unexpected_temp_file` (the fixed dict's agent is `agents/tld-architect.md`; `agents/tld-architect.md.tld-tmp` with no journal is refused as `unexpected temporary file`, and so is a directory of that name even with a journal); `test_install_tree_lookalikes_preserved` (`.tld-tmp-1` in the root and in `agents/`, `agents/notes.tld-tmp`, an empty `skills/tld-old/` and an unrelated empty folder: apply succeeds and all of them are byte-identical or still present afterwards; a later upgrade that removes an owned file also leaves them); `test_install_tree_refusal_writes_nothing` (a refusal leaves the tree byte-identical, with several problems reported together, and no lock or temp file remains); `test_install_tree_upgrade_drops_removed` (only directories that held the removed owned files are removed, and only when empty: a user file added in such a skill folder is the unlisted refusal before any change); `test_install_tree_downgrade_needs_flag` (also the `cannot compare versions` case); `test_install_tree_interrupt_at_each_step` (an upgrade with writes and removals on the fixed fixture; a dry pass with counting wrappers around `tree._replace` and `tree._unlink` gives the number `n` of calls, and the test asserts `n` equals a literal written into it, so a change of the step count is deliberate; then, for each index in `range(n)` in a loop inside the test, a fresh target is built and the wrapper raises `OSError` at that call. Expected afterwards: when the journal write itself fails, no journal and no temporary file exist and the tree is byte-identical to before; for every later call up to and including the manifest replace, the journal exists, the old manifest bytes are unchanged and `meta.bind` reports `resume`; when the final journal unlink fails the manifest is new and `meta.bind` reports `finish`; no lock file remains in any case, because the exception releases it; in every case after the first the rerun of the same apply completes it, the journal is gone and the tree equals a clean install of the new version); `test_install_tree_killed_process_recovery` (a subprocess run with `PYTHONPATH=src` applies with `tree._replace` patched to `os._exit(9)` at call 1, 2 and 3 and at the manifest replace (all four leave a state that `meta.bind` reports as `resume`, or no journal for call 1); the parent calls `Popen.wait()` so the child is reaped. For call 1 the lock and a `tld-assets.pending.json.tld-tmp` remain and no journal exists; for the others the lock and the journal remain. The same apply is then refused with the stale-lock text; with `break_lock=True` it completes, the journal and every temporary file are gone and the tree equals a clean install); `test_install_tree_interrupted_after_manifest` (a subprocess with `tree._unlink` patched to `os._exit(9)` at the journal deletion, so the new manifest is in place: `meta.bind` reports `finish`; after `break_lock=True` the rerun deletes the journal and writes no asset); `test_install_tree_rerun_cleans_own_temp` (a temporary file of a `to.files` path, including one whose asset is already current, `agents/tld-architect.md.tld-tmp` left by the killed run is deleted by the rerun, and the same name as a directory or a link is refused as `unexpected temporary file`; an `agents/tld-architect.md.tld-tmp` that is a directory or a link is refused); `test_install_tree_pending_blocks_other_version` (another digest, and another version with the same file set); `test_install_tree_inconsistent_metadata_refused` (a journal whose `from` is neither the installed manifest nor `to`, a journal with a wrong digest, a journal listing a non-owned path, a manifest edited to another version while the journal exists: each refused with the exact text, nothing written); `test_install_tree_journal_parent_symlink` (a pending journal whose `from.files` lists a path below `skills/tld-x` while `skills/tld-x` is a symbolic link to an outside directory: the recovery is refused and the outside directory is unchanged); `test_install_tree_removal_parent_symlink` (an upgrade whose removal path sits below a symbolic link is refused before any change); `test_install_tree_concurrent_writers` (two threads call `apply` on the same fresh target; `tree._replace` is wrapped so the first caller to reach it blocks on an `Event` until the other thread has raised `Locked`, then the event is set: exactly one thread returns, exactly one raises `Locked` (`Event.wait(timeout=10)` and `join(timeout=10)` are asserted not to have timed out, so a regression fails instead of hanging), and the result equals a clean install; a second case holds the lock in a live subprocess and `apply` raises `Locked`); `test_install_tree_parent_swapped_during_apply` (at `_replace` call 2 the folder `skills/tld-a` is replaced by a symbolic link to an outside directory: `Refused`, and the outside directory is unchanged); `test_install_tree_write_atomic_exclusive` (a pre-existing temporary file or link at the temporary name makes `write_atomic` raise and the link target is unchanged); `test_install_tree_modes_under_umask` (with `os.umask(0o077)` set in a try/finally that restores the old value: files 0644, created directories 0755, an existing directory's mode unchanged); `test_install_tree_target_rules` (each `check_target` message, `_writable` and `_owned` monkeypatched).
      Stop (status=blocked) when a scenario of the spec change cannot be shown with the API of section 3.4 as written, or when `tree.py` grows past about 450 lines (name what grew).
    acceptance:
      - ".venv/bin/python -m pytest -q -k install_tree passes, covering the scenarios \"Clean install\", \"Repeat install changes nothing\", \"Other files are preserved\", \"Look-alike files and folders are preserved\", \"Foreign file at an asset path\", \"Modified owned file\", \"Symlink in the way\", \"Singular folder or foreign skill name\", \"Unlisted entry in the reserved namespace\" (apply side), \"Unexpected temporary file\", \"Upgrade drops removed files\", \"Downgrade needs a flag\", \"Rerun completes it\", \"Interrupted after the new manifest\", \"Another version cannot jump over it\", \"Inconsistent recovery metadata is refused\", \"Second writer is refused\" and \"Stale lock needs an explicit break\" (apply side)"
      - "the new part def Core::OpenCodeAssets is built: src/tld/install/assets.py, meta.py, lock.py and tree.py exist"
  - id: p6-state-cli
    title: Check and remove, and the tld install opencode command
    depends_on: [p5-apply]
    complexity: M
    touches:
      - src/tld/install/state.py
      - src/tld/install/opencode.py
      - src/tld/cli.py
      - docs/reference/cli.md
      - tests/core/test_install_check.py
      - tests/core/test_install_opencode_cli.py
    edit:
      - src/tld/install/state.py
      - src/tld/install/opencode.py
      - src/tld/cli.py
      - docs/reference/cli.md
      - tests/core/test_install_check.py
      - tests/core/test_install_opencode_cli.py
    read:
      - src/tld/install/assets.py
      - src/tld/install/meta.py
      - src/tld/install/lock.py
      - src/tld/install/tree.py
      - tests/core/test_install_tree.py
      - tests/core/test_cli_reference.py
    verify:
      - run: .venv/bin/python -m pytest -q -k install_check
      - run: .venv/bin/python -m pytest -q -k install_cli
      - run: .venv/bin/python -m pytest -q -k cli_reference
    brief: |
      Read first: docs/plans/133/plan.md (sections 3.4 and 3.5), src/tld/install/tree.py, src/tld/install/lock.py, src/tld/cli.py, docs/reference/cli.md
      Implement `check` and `remove` of section 3.4 and all of section 3.5 of docs/plans/133/plan.md exactly.
      1. Create `src/tld/install/state.py` (it calls `meta.load_manifest`, `meta.load_journal` and `tree._unlink` through the module attributes, never by `from ... import`, so tests can patch them) with `CheckResult`, `check`, `RemoveResult` and `remove` as section 3.4 says, importing `namespace_entries`, `check_parents`, `write_atomic`, `Refused` and `TargetError` from `tree` and `held` from `lock`.
      2. Create `src/tld/install/opencode.py` with `main(argv: list[str] | None = None) -> int` and the subcommands, flags (`--target`, `--dry-run`, `--allow-downgrade`, `--break-lock` on apply and remove, `--strict` on check), exit codes and every output line of the table in section 3.5. `Locked` and `Refused` and `TargetError` print as the table says.
      3. In `src/tld/cli.py` add the `("install", "opencode")` row of section 3.5 after the last `("ops", ...)` row.
      4. In `docs/reference/cli.md` add after the last `tld ops` row: `| \`tld install opencode apply\|check\|remove --target DIR [--dry-run] [--allow-downgrade] [--break-lock] [--strict]\` | \`tld.install.opencode\` | install, check or remove the namespaced \`tld-\` OpenCode skills, agents and commands in a configuration directory, with a manifest \`tld-assets.json\`, one exclusive writer lock and a recovery journal; refuses collisions before writing; \`check\` never writes, exits 3 when nothing is installed and with \`--strict\` also fails on a tld version that differs from the installed assets |`.
      5. Create `tests/core/test_install_check.py` (engine level, using p5's fixtures): `test_install_check_reports_problems` (missing, modified, an unlisted `agents/tld-x.md`, an unlisted singular-folder entry, a journal-justified `.tld-tmp` as `leftover`, an unreadable manifest, each with its exact label); `test_install_check_interrupted_apply_is_visible` (after the p5 interruption at each step, `check` reports `pending` and has problems; after the rerun it has none); `test_install_check_never_healthy_while_locked_or_pending` (a lock file alone, a journal alone, and a journal that disagrees with the manifest each give problems); `test_install_check_rereads_journal` (monkeypatch the manifest read to create a journal in the middle of the check: the result has the `pending` problem); `test_install_check_writes_nothing` (monkeypatch `os.replace`, `os.rename`, `os.unlink`, `os.mkdir`, `os.rmdir`, `os.chmod`, `os.open` and `io.open`/`builtins.open` in write modes to raise, and compare a before and after snapshot of (path, bytes, mode, `st_mtime_ns`); `check` still works); `test_install_check_read_only_mount` (skip when `os.geteuid() == 0`: chmod the tree read-only; same result); `test_install_remove_keeps_unrelated` (all owned files and the manifest gone, every other file and the look-alikes unchanged); `test_install_remove_keeps_modified` (the kept file, the manifest lists only it, a second remove after restoring the file removes it); `test_install_remove_leaves_unlisted_entries` (an unlisted `agents/tld-x.md` and `skills/tld-old/notes.txt` stay, are reported in `left_in_place`, and the exit code is not affected); `test_install_remove_refuses_while_pending` (the exact text, no mention of applying another version; also with a journal and no manifest); `test_install_remove_parent_symlink_refused_before_deleting` (nothing was deleted); `test_install_remove_rejects_bad_metadata` (a manifest listing `opencode.json`, a manifest with a wrong digest and a journal that disagrees with the manifest: `remove` raises `Refused` with an `unreadable: ...` reason (`remove` converts `MetadataError` itself, so none reaches the CLI as a traceback), and a snapshot of the tree is unchanged); `test_install_remove_interrupted` (a subprocess killed with `os._exit` after the second unlink: the lock remains; `break_lock=True` and a rerun exit with everything removed and no manifest).
      6. Create `tests/core/test_install_opencode_cli.py`, running the command through `tld.cli.main` with `capsys` and once through `cli/tld` as a subprocess. Tests, named: `test_install_cli_apply_then_check` (exact `applied` and `ok` lines; the version is `tld.__version__`); `test_install_cli_repeat_unchanged`; `test_install_cli_dry_run_writes_nothing` (shows `write` lines and an agent diff after a manual change to the manifest version, and creates no lock file); `test_install_cli_refusal_output` (a foreign `agents/tld-architect.md`: the two exact lines on stderr, exit 1, nothing on stdout); `test_install_cli_version_note` (monkeypatch `tld.__version__` for check: note line, exit 0); `test_install_cli_strict_version_mismatch` (the same with `--strict`: the `problem: version:` line, exit 1; equal versions pass with `--strict`); `test_install_cli_not_installed` (exit 3); `test_install_cli_pending_and_lock_problems` (a journal without a manifest exits 1, not 3, with the exact `problem: apply is pending (...)` line; a lock file alone exits 1 with the `locked` problem); `test_install_cli_lock_messages` (a live-holder subprocess and a killed one: the exact live and stale lines on stderr, exit 1; `--break-lock` completes the stale case; `--break-lock` never overrides a live holder); `test_install_cli_read_only_target` (monkeypatch `tree._writable` to return False: the exact message, exit 1, nothing written); `test_install_cli_apply_real_read_only` (skipped when `os.geteuid() == 0`: chmod the target 0o555, exit 1, the exact `target is not writable` line, an unchanged snapshot, mode restored in `finally`); `test_install_cli_symlink_target` (for apply and remove, nothing printed on stdout for the error); `test_install_cli_relative_target` (exit 1) and `test_install_cli_missing_target_flag` (exit 2); `test_install_cli_allow_downgrade` (exit 1 without the flag, 0 with it); `test_install_cli_remove_done_and_kept` (the done line; the kept line and exit 1); `test_install_cli_remove_not_installed` and `test_install_cli_remove_pending` (exit 1, exact lines).
      Stop (status=blocked) when `tests/core/test_cli_reference.py` needs a row format other than the one in step 4.
    acceptance:
      - ".venv/bin/python -m pytest -q -k install_check passes, covering the scenarios \"Interrupted apply is visible\", \"Check never reports a partial state as healthy\", \"Check on a read-only tree\", \"Remove keeps unrelated files\", \"Modified file is kept\", \"Remove refuses while an apply is pending\" and, on the check and remove side, \"Unlisted entry in the reserved namespace\""
      - ".venv/bin/python -m pytest -q -k install_cli passes, covering the scenarios \"Version is reported\", \"Running version differs\", \"Strict check fails on a version mismatch\", \"Apply on a read-only tree\" and \"Target is a symlink\", and the CLI form of \"Second writer is refused\" and \"Stale lock needs an explicit break\""
      - ".venv/bin/python -m pytest -q -k cli_reference passes"
  - id: p7-retire
    title: Deployment runbook, docs, changelog, spec and architecture archive
    depends_on: [p2-test-path, p6-state-cli]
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
      - openspec/specs/opencode-asset-install/spec.md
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
      - run: .venv/bin/python -m pytest -q
    brief: |
      Read first: docs/plans/133/plan.md (sections 2.1, 3.7, 3.9 and 3.10), docs/README.md, CHANGELOG.md, docs/architecture/opencode-native-delivery.md, openspec/changes/opencode-native-install/proposal.md, sysml/changes/opencode-native-install/proposal.md
      1. Write `docs/guides/opencode-native-install.md` (a title, a summary of at most 3 lines, under 250 lines) with the sections, variables and live acceptance list of section 3.10, every command in a fenced `bash` block, and the ownership table of section 2.1. State that every step runs only after a released tld exists, that no step uses a cloud model alias, that every `opencode run` line passes `--model bifrost/local-coder` and `--server "$SERVER"`, and that the restart for the persistence step needs the owner's separate approval.
      2. Create `tests/core/test_install_runbook.py`: `test_install_runbook_commands_parse` (every line of the runbook that starts with `tld install opencode` after stripping a leading `"$TLD" ` or a path ending in `/tld ` is parsed with the argparse parser of `tld.install.opencode` without a usage error) `test_install_runbook_sections` (each section heading of section 3.10 appears in order) and `test_install_runbook_safety` (every line with `opencode run` contains `--model bifrost/local-coder` and `--server`; the text never contains `cloud-reviewer`; `check --strict` appears for the host and for the container; `--break-lock` is described only under `Interrupted apply and stale lock`; the eleven live acceptance steps are numbered 1 to 11).
      3. `docs/README.md`: under `## Guides` after the `guides/opencode.md` row add `- [guides/opencode-native-install.md](guides/opencode-native-install.md) - install, check, upgrade, roll back and remove the native tld assets in a Docker OpenCode deployment.`.
      4. `docs/architecture/opencode-native-delivery.md` section 2: add one paragraph `Built (#133):` saying the command is `tld install opencode apply|check|remove` with a flat layout, a manifest, a journal and host apply by the administrator (no stage directory, no versioned folders), the tests use a `python3` shim instead of `sys.executable` (plan section 3.9), and the deployment runs OpenCode 2.6.4. In `docs/architecture/opencode-native-delivery.md` also replace the WP2 row of the packages table (line 89) by `| WP2 | #133 R4.2 | G1 | apply, check, remove, wheel content, PATH test shim | the collision, check, recovery and remove cases pass; hook tests pass without python3 on PATH |` and, in section 6 `#133`, the line starting `- Acceptance changes:` (line 115) by `- Acceptance changes: added: gate G1 (P1) recorded before live acceptance; collision stop, interrupted-apply recovery and upgrade tested; the PATH tests pass through a python3 shim (plan section 3.9). Removed: any edit of OpenCode configuration.`. In `docs/architecture/opencode-native.md` replace the rollback bullet of section 9 (the line starting `- Rollback of any package:`) by `- Rollback of any package: do not pass \`--runtime native\`; rolling back the installed assets means applying the previous tld release with \`tld install opencode apply --allow-downgrade\`, or \`remove\` for the first release ([installation](opencode-native-delivery.md#2-installation-r42)).` and change the D7 line to `- D7: namespaced \`tld-*\` assets applied by \`tld install opencode\` with a manifest and a recovery journal ([delivery 2](opencode-native-delivery.md#2-installation-r42)).`.
      5. `CHANGELOG.md`, under `## [Unreleased]` `### Added`: `- \`tld install opencode apply|check|remove\` installs namespaced tld skills, agents and commands in an OpenCode configuration directory, with a manifest, collision refusal, a writer lock, interrupted-apply recovery and a Docker deployment runbook; the wheel now ships the playbooks, role cards, checklists and stack guides (#133).`
      6. Spec retirement, in this order: (1) reconcile `openspec/changes/opencode-native-install/` with `docs/plans/133/deviations.md`, so the deltas describe what was built; (2) `git diff --quiet $(git merge-base HEAD origin/main) origin/main -- openspec/specs` must exit 0, otherwise stop with `status=blocked`; (3) `tld ops spec archive --profile .tld/toolkit.yaml opencode-native-install`; (4) `tld ops spec validate --profile .tld/toolkit.yaml` must exit 0; (5) `grep -rn "TBD" openspec/specs` must print nothing; (6) commit the moved change and the updated specs.
      7. Architecture retirement, in this order: (1) reconcile `sysml/changes/opencode-native-install/` with the deviations file; (2) `tld ops sysml archive --profile .tld/toolkit.yaml opencode-native-install`; a `changed since` finding means another plan changed a file this change replaces: stop with `status=blocked` and name the file; (3) `tld ops sysml render --profile .tld/toolkit.yaml`, then `tld ops sysml check --profile .tld/toolkit.yaml` and `tld ops sysml render --check --profile .tld/toolkit.yaml` must exit 0; (4) commit the moved change, the model and the drawn docs. Resolve a conflict in `docs/architecture.md` or `docs/architecture.svg` by running `tld ops sysml render --profile .tld/toolkit.yaml`, never by hand.
      8. `tld ops docs-index check --profile .tld/toolkit.yaml` must exit 0 (the new guide row is the only index change; `CLAUDE.md` stays unchanged).
      Stop (status=blocked) when a command of the runbook needs a flag that `tld install opencode` does not have.
    acceptance:
      - ".venv/bin/python -m pytest -q tests/core/test_install_runbook.py tests/core/test_docs_links.py passes"
      - "docs/guides/opencode-native-install.md has the eleven live acceptance steps of section 3.10, including discovery of both skills, both commands and all role agents, the read-only agent permission probe, version synchronization on host and container, the container test baseline and persistence across container recreation"
      - "tld ops spec validate --profile .tld/toolkit.yaml exits 0 and openspec/changes/opencode-native-install does not exist"
      - "tld ops sysml check --profile .tld/toolkit.yaml and tld ops sysml render --check --profile .tld/toolkit.yaml exit 0, sysml/model/core.sysml has part def OpenCodeAssets, and sysml/changes/opencode-native-install does not exist"
      - "tld ops docs-index check exits 0 and grep -n 'opencode-native-install.md' docs/README.md prints the new row"
      - "grep -n '#133' CHANGELOG.md prints the new entry"
      - ".venv/bin/python -m pytest -q passes"
```
