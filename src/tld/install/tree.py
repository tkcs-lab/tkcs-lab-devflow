"""Apply the OpenCode asset set to a target: preflight, journal, atomic writes and ownership-safe cleanup."""

import hashlib
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

from tld.install import assets, lock, meta

_PLAIN = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
_SKILL_NAME = re.compile(r"""^name:\s*["']?(tld-[^"'\s]*)""")
_UNEXPECTED_TEMP = "unexpected temporary file"
FOREIGN_TEMP = (
    "unexpected temporary file, not one an interrupted tld write leaves; "
    "inspect it, remove it by hand, then rerun"
)
_TEMP_MODE = 0o644  # the mode write_atomic opens with (masked by the umask until its fchmod) and then sets
_replace = os.replace
_unlink = os.unlink
UNSAFE_DIR = "not owned by the running user or writable by others"
UNSAFE_DIR_READER = "writable by group or others"
_changes = 0


def changes() -> int:
    """How many changes (writes, deletions, folders) this process has made to a target so far."""
    return _changes


def _changed() -> None:
    global _changes
    _changes += 1


def remove_file(path) -> None:
    """Unlink one file and count it as a change (a missing file raises FileNotFoundError)."""
    _unlink(path)
    _changed()


class TargetError(Exception):
    """The target directory cannot be used."""


class Refused(Exception):
    """Apply refused: `problems` holds (path, reason) pairs; nothing was changed by the refusing check."""

    def __init__(self, problems):
        self.problems: list[tuple[str, str]] = list(problems)
        self.partial = False  # set when the refusal came after the run had already changed files
        super().__init__("; ".join(f"{path!r}: {reason!r}" for path, reason in self.problems))


@dataclass
class ApplyPlan:
    write: list
    remove: list
    unchanged: list
    old: dict | None
    new: dict
    recovering: str | None
    pending: dict | None = None

    @property
    def noop(self) -> bool:
        return not self.write and not self.remove and self.recovering is None and self.old == self.new


def _writable(target) -> bool:
    return os.access(target, os.W_OK)


def _owned(target) -> bool:
    return os.stat(target).st_uid == os.geteuid()


def check_target(target, *, write: bool) -> None:
    t = Path(target)
    if not t.is_absolute():
        raise TargetError(f"target must be an absolute path: {t}")
    if os.path.islink(t):
        raise TargetError(f"target is a symbolic link: {t}")
    if not t.is_dir():
        raise TargetError(f"target is not a directory: {t}")
    if write and not _writable(t):
        raise TargetError(f"target is not writable: {t} (check works on a read-only mount; apply and remove do not)")
    if write and not _owned(t):
        raise TargetError(f"target is not owned by the running user: {t}")
    if write and os.stat(t).st_mode & 0o022:
        raise TargetError(f"target is writable by group or others: {t}")


def safe(text: str) -> str:
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in str(text))


def _scan(root: Path, rel: str, out: list, depth: int = 0) -> None:
    try:
        mode = os.lstat(root / rel).st_mode
    except OSError:
        return
    if not stat.S_ISDIR(mode) or rel.endswith(assets.TEMP_SUFFIX) or depth > 64:
        out.append(rel)
        return
    try:
        names = sorted(os.listdir(root / rel))
    except OSError:
        out.append(rel)
        return
    for name in names:
        _scan(root, f"{rel}/{name}", out, depth + 1)


def namespace_entries(target) -> list[str]:
    """Every non-directory (and every `.tld-tmp` directory) in the reserved `tld-` names, sorted."""
    root = Path(target)
    out: list[str] = []
    for top in assets.TOP_DIRS + assets.SINGULAR_DIRS:
        try:
            if not stat.S_ISDIR(os.lstat(root / top).st_mode):
                continue
            names = sorted(os.listdir(root / top))
        except OSError:
            continue
        for name in names:
            if name.startswith("tld-"):
                _scan(root, f"{top}/{name}", out)
    return sorted(out)


def ancestors(rel: str) -> list[str]:
    parts = rel.split("/")[:-1]
    return ["/".join(parts[:i]) for i in range(1, len(parts) + 1)]


def _dir_state(target: Path, d: str, cache: dict, reader: bool = False) -> str:
    """Writer mode needs the running user as owner; reader mode (check) drops only that ownership rule."""
    if d not in cache:
        try:
            st = os.lstat(target / d)
        except (FileNotFoundError, NotADirectoryError):
            cache[d] = "absent"
        else:
            if stat.S_ISLNK(st.st_mode):
                cache[d] = "symbolic link"
            elif not stat.S_ISDIR(st.st_mode):
                cache[d] = "not a directory"
            elif st.st_mode & 0o022:
                cache[d] = UNSAFE_DIR_READER if reader else UNSAFE_DIR
            elif not reader and st.st_uid != os.geteuid():
                cache[d] = UNSAFE_DIR
            else:
                cache[d] = "ok"
    return cache[d]


def parent_problem(target: Path, rel: str, cache: dict, *, reader: bool = False):
    """The first unsafe ancestor of `rel` as (dir, reason), else None; a cache must not mix reader and writer modes."""
    for d in ancestors(rel):
        state = _dir_state(target, d, cache, reader)
        if state == "absent":
            return None
        if state != "ok":
            return (d, state)
    return None


def check_parents(target, rel: str) -> None:
    """Refuse when an ancestor of `rel` is a link or not a directory, or resolves outside the target."""
    root = Path(target)
    problem = parent_problem(root, rel, {})
    if problem:
        raise Refused([problem])
    base = os.path.realpath(root)
    real = os.path.realpath(root / os.path.dirname(rel))
    if real != base and not real.startswith(base + os.sep):
        raise Refused([(rel, "outside the target")])


def _same_regular_file(fd: int, before: os.stat_result) -> bool:
    """True when the open descriptor is a regular file and the very file the earlier lstat saw."""
    now = os.fstat(fd)
    return stat.S_ISREG(now.st_mode) and (now.st_dev, now.st_ino) == (before.st_dev, before.st_ino)


def current(target: Path, rel: str):
    path = target / rel
    try:
        before = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return "absent", None
    mode = before.st_mode
    if stat.S_ISLNK(mode):
        return "link", None
    if not stat.S_ISREG(mode):
        return "special", None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            if not _same_regular_file(f.fileno(), before):
                return "special", None
            h = hashlib.sha256()
            while chunk := f.read(65536):
                h.update(chunk)
    except OSError:
        return "special", None
    return "file", h.hexdigest()


def read_regular(path: Path, limit: int = 1 << 20) -> bytes | None:
    """The first `limit` bytes of a regular file (never through a link or into a FIFO), else None."""
    try:
        before = os.lstat(path)
        if not stat.S_ISREG(before.st_mode):
            return None
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            if not _same_regular_file(f.fileno(), before):
                return None
            return f.read(limit)
    except OSError:
        return None


def _front_matter_name(path: Path) -> bool:
    try:
        before = os.lstat(path)
        if not stat.S_ISREG(before.st_mode):
            return False
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            if not _same_regular_file(f.fileno(), before):
                return False
            lines = f.read(65536).decode("utf-8", "replace").splitlines()
    except OSError:
        return False
    if not lines or lines[0].strip() != "---":
        return False
    for line in lines[1:]:
        if line.strip() == "---":
            return False
        if _SKILL_NAME.match(line):
            return True
    return False


def _foreign_skills(target: Path) -> list[str]:
    found = []
    for top in ("skills", "skill"):
        try:
            names = sorted(os.listdir(target / top)) if stat.S_ISDIR(os.lstat(target / top).st_mode) else []
        except OSError:
            continue
        for name in names:
            if name.startswith("tld-"):
                continue
            try:
                real_dir = stat.S_ISDIR(os.lstat(target / top / name).st_mode)
            except OSError:
                continue
            rel = f"{top}/{name}/SKILL.md"
            if real_dir and _front_matter_name(target / rel):
                found.append(rel)
    return found


def _newer(old: str, new: str) -> bool:
    """True when `new` is lower than `old`, or either cannot be compared."""
    if _PLAIN.fullmatch(old) and _PLAIN.fullmatch(new):
        return tuple(map(int, new.split("."))) < tuple(map(int, old.split(".")))
    return True


def _load(target: Path):
    try:
        old = meta.load_manifest(target)
    except meta.MetadataError as e:
        raise Refused([(assets.MANIFEST, f"unreadable: {safe(e)}")]) from None
    try:
        pend = meta.load_journal(target)
    except meta.MetadataError as e:
        raise Refused([(assets.PENDING, f"unreadable: {safe(e)}")]) from None
    mode = None
    if pend is not None:
        try:
            mode = meta.bind(old, pend)
        except meta.MetadataError as e:
            raise Refused([(assets.PENDING, safe(e))]) from None
    return old, pend, mode


def _overlaps(paths) -> list[tuple[str, str]]:
    have = set(paths)
    return [
        (p, "a file and a folder under one name")
        for p in sorted(have)
        if any(d in have for d in ancestors(p))
    ]


def plan_apply(target, files: dict[str, bytes], version: str, *, allow_downgrade: bool = False) -> ApplyPlan:
    target = Path(target)
    if not files:
        raise ValueError("no files to install")
    for path in files:
        if not assets.OWNED.match(path):
            raise ValueError(f"not an owned path: {path!r}")
    new = assets.manifest(version, files)
    new_hashes = new["files"]
    old, pend, mode = _load(target)
    old_files = old["files"] if old else {}
    pend_to = pend["to"]["files"] if pend else {}
    problems: list[tuple[str, str]] = []

    states = [old_files, new_hashes] + ([pend["from"]["files"] if pend["from"] else {}, pend_to] if pend else [])
    all_paths = sorted(set().union(*states))
    problems += _overlaps(all_paths)
    if pend and (pend["to"]["version"] != version or pend["to"]["digest"] != new["digest"]):
        to = pend["to"]
        problems.append(
            (assets.PENDING, f"pending apply of {to['version']} ({to['digest'][:12]}): finish it with that same version first")
        )
    if old and version != old["version"] and _newer(old["version"], version) and not allow_downgrade:
        both = _PLAIN.fullmatch(old["version"]) and _PLAIN.fullmatch(version)
        reason = (
            f"installed {old['version']} is newer than {version}: use --allow-downgrade"
            if both
            else f"cannot compare versions {old['version']} and {version}: use --allow-downgrade"
        )
        problems.append((assets.MANIFEST, reason))

    known = set(all_paths)
    for entry in namespace_entries(target):
        if entry.split("/", 1)[0] in assets.SINGULAR_DIRS:
            problems.append((entry, "tld entry in a singular folder"))
        elif entry in known:
            continue
        elif entry.endswith(assets.TEMP_SUFFIX) and entry[: -len(assets.TEMP_SUFFIX)] in pend_to:
            reason = temp_problem(target, entry)
            if reason:
                problems.append((entry, reason))
        elif entry.endswith(assets.TEMP_SUFFIX) and assets.OWNED.match(entry[: -len(assets.TEMP_SUFFIX)]):
            problems.append((entry, _UNEXPECTED_TEMP))
        else:
            problems.append((entry, "unlisted tld- entry"))
    for tmp in (assets.temp_name(assets.MANIFEST), assets.temp_name(assets.PENDING)):
        reason = temp_problem(target, tmp)
        if reason:
            problems.append((tmp, reason))
    for rel in _foreign_skills(target):
        problems.append((rel, "skill name tld-... is reserved"))

    cache: dict = {}
    blocked = set()
    for path in all_paths:
        problem = parent_problem(target, path, cache)
        if problem:
            blocked.add(path)
            if problem not in problems:
                problems.append(problem)

    pend_hashes = pend_to
    write, unchanged, remove = [], [], []
    for path in sorted(new_hashes):
        if path in blocked:
            continue
        n, oh = new_hashes[path], old_files.get(path)
        kind, c = current(target, path)
        if kind == "absent":
            write.append(path)
        elif kind == "link":
            problems.append((path, "symbolic link"))
        elif kind == "special":
            problems.append((path, "not a regular file"))
        elif (oh is not None and c == n) or (c == n and pend_hashes.get(path) == n):
            unchanged.append(path)
        elif oh is not None and c == oh:
            write.append(path)
        else:
            problems.append((path, "foreign file" if oh is None else "modified since install"))
    for path in sorted(set(old_files) - set(new_hashes)):
        if path in blocked:
            continue
        kind, c = current(target, path)
        if kind == "link":
            problems.append((path, "symbolic link"))
        elif kind == "special":
            problems.append((path, "not a regular file"))
        elif kind == "file":
            if c == old_files[path]:
                remove.append(path)
            else:
                problems.append((path, "modified since install"))
    if problems:
        raise Refused(problems)
    return ApplyPlan(write, remove, unchanged, old, new, mode, pend)


def write_atomic(target, rel: str, data: bytes) -> None:
    """Write `rel` through its one temporary name; an existing temporary name raises FileExistsError."""
    root = Path(target)
    check_parents(root, rel)
    path, tmp = root / rel, root / assets.temp_name(rel)
    fd = os.open(tmp, assets.CREATE_FLAGS, 0o644)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            os.fchmod(f.fileno(), 0o644)
        _replace(tmp, path)
        _changed()
    except BaseException:
        try:
            _unlink(tmp)
        except OSError:
            pass
        raise
    dfd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


def _put(target: Path, rel: str, data: bytes) -> None:
    try:
        write_atomic(target, rel, data)
    except FileExistsError:
        raise Refused([(assets.temp_name(rel), _UNEXPECTED_TEMP)]) from None


def _mine(st: os.stat_result) -> bool:
    return st.st_uid == os.geteuid()


def temp_problem(target, tmp: str):
    """None when `tmp` is absent or carries every mark of a write_atomic leftover, else the refusal reason.

    write_atomic creates the file with O_EXCL and O_NOFOLLOW as the running user, mode 0644 masked by the umask
    until its fchmod to 0644, and never links it: so a leftover is a regular file with one link, owned by the
    running user, whose mode keeps owner read and write and has no bit outside 0644, no larger than the metadata cap.
    """
    try:
        st = os.lstat(Path(target) / tmp)
    except (FileNotFoundError, NotADirectoryError):
        return None
    if not stat.S_ISREG(st.st_mode):
        return _UNEXPECTED_TEMP
    mode = stat.S_IMODE(st.st_mode)
    if (
        st.st_nlink != 1
        or not _mine(st)
        or mode & ~_TEMP_MODE
        or mode & 0o600 != 0o600
        or st.st_size > meta.MAX_BYTES
    ):
        return FOREIGN_TEMP
    return None


def drop_temp(target: Path, tmp: str) -> None:
    """Delete the leftover temporary file `tmp` of an interrupted write; refuse anything else of that name."""
    check_parents(target, tmp)
    problem = temp_problem(target, tmp)
    if problem:
        raise Refused([(tmp, problem)])
    if os.path.lexists(target / tmp):
        remove_file(target / tmp)


def _mkdirs(target: Path, rels) -> None:
    for d in sorted({d for rel in rels for d in ancestors(rel)}, key=lambda d: (d.count("/"), d)):
        if os.path.lexists(target / d):
            continue
        check_parents(target, d)
        try:
            os.mkdir(target / d, 0o700)
        except FileExistsError:
            continue
        _changed()
        fd = os.open(target / d, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fchmod(fd, 0o755)
        finally:
            os.close(fd)


def sweep(target: Path, removed) -> None:
    dirs = {d for rel in removed for d in ancestors(rel) if d.startswith("skills/tld-")}
    for d in sorted(dirs, key=lambda d: (-d.count("/"), d)):
        check_parents(target, d)
        try:
            os.rmdir(target / d)
            _changed()
        except OSError:
            pass


def _order(path: str):
    if path.startswith("skills/"):
        return (1 if path.count("/") == 2 and path.endswith("/SKILL.md") else 0, path)
    return (2 if path.startswith("agents/") else 3, path)


def _execute(target: Path, plan: ApplyPlan, files: dict[str, bytes]) -> None:
    old_files = plan.old["files"] if plan.old else {}
    drop_temp(target, assets.temp_name(assets.PENDING))
    if plan.pending is None:
        journal = {
            "schema": assets.MANIFEST_SCHEMA,
            "from": meta.state_of(plan.old) if plan.old else None,
            "to": meta.state_of(plan.new),
            "removing": sorted(set(old_files) - set(files)),
        }
        _put(target, assets.PENDING, assets.dump(journal))
    _mkdirs(target, plan.write)
    for rel in sorted(plan.pending["to"]["files"]) if plan.pending else []:
        drop_temp(target, assets.temp_name(rel))
    for rel in plan.write:
        if os.path.lexists(target / assets.temp_name(rel)):
            raise Refused([(assets.temp_name(rel), _UNEXPECTED_TEMP)])
    for rel in sorted(plan.write, key=_order):
        _put(target, rel, files[rel])
    for rel in plan.remove:
        check_parents(target, rel)
        kind, digest = current(target, rel)
        if kind == "absent":
            continue
        if kind != "file" or digest != old_files[rel]:
            raise Refused([(rel, "modified since install")])
        try:
            remove_file(target / rel)
        except FileNotFoundError:
            pass
    sweep(target, set(old_files) - set(files))
    if plan.recovering != "finish":
        drop_temp(target, assets.temp_name(assets.MANIFEST))
        _put(target, assets.MANIFEST, assets.dump(plan.new))
    remove_file(target / assets.PENDING)


def apply(
    target, files: dict[str, bytes], version: str, *, allow_downgrade: bool = False, break_lock: bool = False
) -> ApplyPlan:
    target = Path(target)
    check_target(target, write=True)
    with lock.held(target, break_lock=break_lock):
        plan = plan_apply(target, files, version, allow_downgrade=allow_downgrade)
        if not plan.noop:
            before = _changes
            try:
                _execute(target, plan, files)
            except Refused as e:
                e.partial = _changes > before
                raise
    return plan
