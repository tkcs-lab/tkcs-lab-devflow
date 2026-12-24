"""Linked worktrees for native workers, shared-state comparison and proposal extraction.

Worktrees are never removed, pruned, reset, cleaned or stashed here; this module has no
``remove`` function. The owner removes a finished worktree by hand with ``git worktree remove``.

The worker controls its worktree's own Git index, so ``Workspace.proposal`` never reads it for a
decision: it compares the files on disk with ``base`` through a controller-owned temporary index.
"""
from __future__ import annotations

import hashlib
import os
import re
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path

from tld.workers.repository import (MAX_EDIT_BYTES, REGULAR, Blocked, Change, File, NeedsHuman, Repository,
                                    checked_changes, visible_path)

LABEL = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
BASE = re.compile(r"[0-9a-f]{40}")
MAX_UNEXPECTED = 100
ABSENT = "absent"


@dataclass(frozen=True)
class Proposal:
    changes: tuple
    unexpected: tuple


def _digest(data):
    return hashlib.sha256(data).hexdigest()


MAX_STATE_BYTES = 8 * 1024 * 1024  # bytes hashed per shared-state file; a larger file is marked by its size
MAX_HOOKS = 256


def _read(path):
    """Content digest of a regular file, read in bounded chunks without following links.

    A symlink is recorded as `link:<target>` and never read through; a special file is `special`. This is a detective
    consistency check of shared Git state, not an isolation boundary: the worker runs as the same user."""
    try:
        info = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return ABSENT
    if stat.S_ISLNK(info.st_mode):
        try:
            return "link:" + os.readlink(path)
        except OSError:
            return "link"
    if not stat.S_ISREG(info.st_mode):
        return "special"
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return ABSENT
    except OSError:
        return "link"  # O_NOFOLLOW refused: the path became a link after the lstat
    digest, seen = hashlib.sha256(), 0
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            return "special"
        while seen < MAX_STATE_BYTES:
            chunk = stream.read(min(65536, MAX_STATE_BYTES - seen))
            if not chunk:
                return digest.hexdigest()
            digest.update(chunk)
            seen += len(chunk)
        extra = stream.read(1)
    return digest.hexdigest() if not extra else f"oversize:{info.st_size}:{digest.hexdigest()}"


def _under(path, prefix):
    return path == prefix or path.startswith(prefix + "/")


def linked_parent(root, name):
    """A parent directory of `name` under `root` that is a link or not a directory (an absent one is fine: a seed
    creates it). The one check of the digest of the edit paths and of the seed."""
    here = Path(root)
    for part in Path(name).parts[:-1]:
        here = here / part
        try:
            info = os.lstat(here)
        except FileNotFoundError:
            return False
        except NotADirectoryError:
            return True
        if not stat.S_ISDIR(info.st_mode):
            return True
    return False


class Workspace:
    def __init__(self, repo, root: Path, run_id: str, feature_ref: str):
        if not RUN_ID.fullmatch(run_id) or ".." in run_id:
            raise Blocked("native worktree: bad run id")
        self.repo = repo
        self.root = Path(root)
        self.run_id = run_id
        self.feature_ref = feature_ref
        self._dirs = {}

    # -- provisioning -------------------------------------------------------------------------

    def provision(self, label, base) -> Path:
        if not isinstance(label, str) or not LABEL.fullmatch(label):
            raise Blocked("native worktree: bad label")
        if not isinstance(base, str) or not BASE.fullmatch(base):
            raise Blocked("native worktree: bad base commit")
        self.repo.catalog(base)
        run_dir = self.root / self.run_id
        existed = run_dir.exists()
        run_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not existed:
            run_dir.chmod(0o700)
        info = os.lstat(run_dir)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise Blocked("native worktree: unsafe run directory")
        target = run_dir / label
        if os.path.lexists(target):
            raise Blocked("native worktree: path exists")
        self.repo.git("worktree", "add", "--detach", str(target), base)
        tree = Repository(target, self.repo.profile)
        if tree.git("rev-parse", "HEAD").decode().strip() != base:
            raise Blocked("native worktree: HEAD is not the base commit")
        common = tree.git("rev-parse", "--path-format=absolute", "--git-common-dir").decode().strip()
        gitdir = tree.git("rev-parse", "--path-format=absolute", "--absolute-git-dir").decode().strip()
        self._dirs[self._key(target)] = (Path(common), Path(gitdir))
        return target

    @staticmethod
    def _key(path):
        return str(Path(path).absolute())

    def seed(self, path, base, changes) -> tuple[str, ...]:
        """Write the checked changes of an earlier attempt into this freshly provisioned worktree, uncommitted (plan 150,
        section 3.7). Returns the paths written, a deletion included.

        A change whose base content in the worktree is not the content it was made from is skipped: the base moved, and
        the worker starts that file from the new base. A link in a parent directory, or a path that is not a visible
        regular file path, is refused with `NeedsHuman` before anything is written. The path is
        written by descriptor, each parent opened without following a link, so a parent swapped for a link between the
        check and the write is refused too. No Git state is touched."""
        try:
            self._dirs[self._key(path)]
        except KeyError:
            raise Blocked("native worktree: not provisioned here") from None
        root = Path(path)
        if not isinstance(base, str) or not BASE.fullmatch(base):
            raise Blocked("native worktree: bad base commit")
        rows = sorted(changes, key=lambda change: change.path)
        for change in rows:
            if not isinstance(change, Change) or not isinstance(change.path, str) or not visible_path(change.path):
                raise NeedsHuman("native seed: a path is not a visible regular file path")
            if linked_parent(root, change.path):
                raise NeedsHuman(f"native seed: a link in the parent directories of {change.path}")
        todo = []
        for change in rows:
            try:
                current = self._read_file(root, change.path)
            except Blocked as error:
                raise NeedsHuman(f"native seed: {error}") from None
            if current == change.before:
                todo.append(change)
        for change in todo:
            self._put(root, change)
        return tuple(change.path for change in todo)

    @staticmethod
    def _put(root, change):
        """Write one change, walking the parent directories by descriptor with `O_NOFOLLOW`: a parent swapped for a
        link after the check is refused, never followed."""
        parts = Path(change.path).parts
        link = NeedsHuman(f"native seed: a link in the parent directories of {change.path}")
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        fd = os.open(root, flags)
        try:
            for part in parts[:-1]:
                if change.after is not None:
                    try:
                        os.mkdir(part, 0o755, dir_fd=fd)
                    except FileExistsError:
                        pass
                try:
                    inner = os.open(part, flags, dir_fd=fd)
                except FileNotFoundError:
                    raise NeedsHuman(f"native seed: cannot write {change.path}: a parent directory is gone") from None
                except OSError:  # a link or a file where a directory was checked
                    raise link from None
                os.close(fd)
                fd = inner
            try:
                if change.after is None:
                    os.unlink(parts[-1], dir_fd=fd)
                    return
                mode = os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC | (os.O_TRUNC if change.before
                                                                      else os.O_CREAT | os.O_EXCL)
                out = os.open(parts[-1], mode, 0o600, dir_fd=fd)
            except OSError as error:
                raise NeedsHuman(f"native seed: cannot write {change.path}: {error.strerror or error}") from None
            with os.fdopen(out, "wb") as stream:
                os.fchmod(stream.fileno(), change.after.mode)
                stream.write(change.after.data)
        finally:
            os.close(fd)

    # -- shared Git state ---------------------------------------------------------------------

    def shared_state(self, path) -> dict:
        try:
            common, gitdir = self._dirs[self._key(path)]
        except KeyError:
            raise Blocked("native worktree: not provisioned here") from None
        state = {
            "config": _read(common / "config"),
            "info/exclude": _read(common / "info" / "exclude"),
            "info/attributes": _read(common / "info" / "attributes"),
            "HEAD": _read(gitdir / "HEAD"),
            "config.worktree": _read(gitdir / "config.worktree"),
            "commondir": _read(gitdir / "commondir"),
            "gitdir": _read(gitdir / "gitdir"),
            "gitfile": _read(Path(path) / ".git"),
        }
        lines = []
        hooks = common / "hooks"
        if os.path.islink(hooks):  # the directory itself is never read through a link
            names = []
            lines.append(f"dir:{_read(hooks)}")
        else:
            try:
                with os.scandir(hooks) as entries:
                    names = sorted(entry.name for entry in entries)
            except (FileNotFoundError, NotADirectoryError):
                names = []
        if len(names) > MAX_HOOKS:
            lines.append(f"too-many:{len(names)}")
            names = names[:MAX_HOOKS]
        for name in names:  # content, not size: a same-size rewrite of a hook changes the digest
            lines.append(f"{name}:{_read(common / 'hooks' / name)}")
        state["hooks"] = _digest("\n".join(lines).encode())
        return state

    @staticmethod
    def compare(before, after) -> list[str]:
        return [f"native invariants: {name} changed"
                for name in sorted(before.keys() | after.keys()) if before.get(name) != after.get(name)]

    def _controller_ref(self, name):
        ref = self.feature_ref
        if not ref.startswith("refs/"):
            ref = "refs/heads/" + ref
        return name == ref or name.startswith(ref + "--")

    def refs(self) -> str:
        out = self.repo.git("for-each-ref", "--format=%(refname) %(objectname)").decode()
        return "".join(line + "\n" for line in out.splitlines() if not self._controller_ref(line.split(" ", 1)[0]))

    @staticmethod
    def refs_diff(before, after) -> str:
        def parse(text):
            return dict(line.split(" ", 1) for line in text.splitlines() if " " in line)

        old, new = parse(before), parse(after)
        lines = []
        for name in sorted(old.keys() | new.keys()):
            if name not in old:
                lines.append(f"added {name} {new[name]}")
            elif name not in new:
                lines.append(f"removed {name} {old[name]}")
            elif old[name] != new[name]:
                lines.append(f"moved {name} {old[name]} {new[name]}")
        return "".join(line + "\n" for line in lines)

    # -- proposal -----------------------------------------------------------------------------

    def proposal(self, path, base, scope, profile=None, evidence=None) -> Proposal:
        profile = profile or self.repo.profile
        scope = set(scope)
        try:
            common, gitdir = self._dirs[self._key(path)]
        except KeyError:
            raise Blocked("native worktree: not provisioned here") from None
        if not stat.S_ISDIR(os.lstat(path).st_mode):
            raise Blocked("native invariants: the worktree root is not a directory")
        tree = Repository(Path(path), profile)
        if (Path(tree.git("rev-parse", "--path-format=absolute", "--git-common-dir").decode().strip()) != common
                or Path(tree.git("rev-parse", "--path-format=absolute", "--absolute-git-dir").decode().strip())
                != gitdir):
            raise Blocked("native invariants: the git directory moved")
        # Step 2: HEAD must be the detached base commit.
        head = tree.git("rev-parse", "HEAD").decode().strip()
        try:
            tree.git("symbolic-ref", "-q", "HEAD")
        except Blocked:
            symbolic = False
        else:
            symbolic = True
        if symbolic or head != base:
            raise Blocked("native invariants: the worktree commit moved")
        # Step 3: the worker's own view, for evidence only.
        if evidence is not None:
            self._capture(tree, base, Path(evidence))
        # Step 5: a controller-owned index equal to the base tree.
        with tempfile.TemporaryDirectory() as tmp:
            index = Path(tmp) / "index"
            tree.git("read-tree", base, index=index)
            out = tree.git(f"--attr-source={base}", "-c", "core.attributesFile=/dev/null", "-c", "core.autocrlf=false",
                           "-c", "core.excludesFile=/dev/null", "-c", "submodule.recurse=false",
                           "--no-optional-locks", "status", "--ignore-submodules=all", "--porcelain=v2",
                           "-z", "--no-renames", "--ignored=traditional", "--untracked-files=normal", index=index)
        # Step 6: classify.
        root = Path(path)
        candidates, deleted, unexpected, modified = set(), [], [], []
        for record in out.split(b"\0")[:-1]:
            text = os.fsdecode(record)
            kind = text[:1]
            if kind == "1":
                fields = text.split(" ", 8)
                xy, name = fields[1], fields[8]
                if xy not in {".M", ".D", ".T"}:
                    raise Blocked(f"native scope: unsupported change type for {name}")
                self._not_git(name)
                if name not in scope:
                    checked_changes({name: File(0o644, b"0")}, {name: File(0o644, b"1")}, scope, profile)
                    raise Blocked("worker changed a path outside its approved scope")
                (deleted if xy == ".D" else modified).append(name)
            elif kind == "?":
                name = text[2:]
                self._not_git(name)
                self._untracked(root, name, scope, candidates, unexpected)
            elif kind == "!":
                name = text[2:]
                self._not_git(name)
                bare = name.rstrip("/")
                if any(_under(item, bare) or _under(bare, item) for item in scope):
                    raise Blocked(f"native scope: ignored path in scope: {bare}")
                unexpected.append(self._entry(root, name))
            else:
                raise Blocked(f"native scope: unsupported change type for {text[2:]}")
            if len(unexpected) > MAX_UNEXPECTED:
                raise Blocked("native invariants: more than 100 unexpected entries")
        # Step 7: read each candidate once without following links.
        changed = candidates | set(modified) | set(deleted)
        after = {}
        for name in sorted(changed):
            data = self._read_file(root, name)
            if data is not None:
                after[name] = data
        # Step 8: check and return.
        catalog = self.repo.catalog(base)
        for name in changed:
            if name in catalog and catalog[name][0] not in REGULAR:
                raise Blocked(f"native scope: link or special file: {name}")
        before = self.repo.files(catalog, changed)
        changes = checked_changes(before, after, scope, profile)
        return Proposal(changes, tuple(unexpected))

    @staticmethod
    def _not_git(name):
        if _under(name.rstrip("/"), ".git"):
            raise Blocked("native invariants: path inside .git")

    @staticmethod
    def _entry(root, name):
        try:
            size = os.lstat(root / name.rstrip("/")).st_size
        except OSError:
            size = -1
        return {"path": name, "size": size}

    def _untracked(self, root, name, scope, candidates, unexpected):
        if not name.endswith("/"):
            if name in scope:
                candidates.add(name)
            else:
                unexpected.append(self._entry(root, name))
            return
        if not any(item.startswith(name) for item in scope):
            unexpected.append(self._entry(root, name))
            return
        other = False

        def walk(directory, prefix):
            nonlocal other
            with os.scandir(directory) as children:
                for child in sorted(children, key=lambda c: c.name):
                    rel = prefix + child.name
                    info = child.stat(follow_symlinks=False)
                    if stat.S_ISDIR(info.st_mode):
                        if any(item.startswith(rel + "/") for item in scope):
                            walk(child.path, rel + "/")
                        else:
                            other = True
                    elif rel in scope:
                        candidates.add(rel)
                    elif stat.S_ISLNK(info.st_mode) and any(item.startswith(rel + "/") for item in scope):
                        raise Blocked(f"native scope: link or special file: {rel}")
                    else:
                        other = True

        walk(root / name.rstrip("/"), name)
        if other:
            unexpected.append(self._entry(root, name))

    @staticmethod
    def _read_file(root, name):
        """Return the file's bytes and mode, or None when it is absent."""
        current = root
        parts = name.split("/")
        for index, part in enumerate(parts):
            current = current / part
            try:
                info = os.lstat(current)
            except FileNotFoundError:
                return None
            last = index == len(parts) - 1
            if stat.S_ISLNK(info.st_mode) or (not last and not stat.S_ISDIR(info.st_mode)):
                raise Blocked(f"native scope: link or special file: {name}")
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise Blocked(f"native scope: link or special file: {name}")
        try:
            fd = os.open(current, os.O_RDONLY | os.O_NOFOLLOW)
        except OSError:
            raise Blocked(f"native scope: link or special file: {name}") from None
        with os.fdopen(fd, "rb") as stream:
            opened = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
                raise Blocked(f"native scope: link or special file: {name}")
            data = stream.read(MAX_EDIT_BYTES + 1)
        return File(stat.S_IMODE(opened.st_mode), data)

    @staticmethod
    def _capture(tree, base, evidence):
        sections = []
        try:
            for title, args in (
                ("ls-files -s", ("--no-optional-locks", "ls-files", "-s", "-z")),
                ("diff --cached --raw", ("--no-optional-locks", "diff", "--cached", "--raw", "-z", "--no-renames", base)),
                ("status --porcelain=v2", ("-c", "core.attributesFile=/dev/null", "-c", "core.autocrlf=false",
                                          "-c", "submodule.recurse=false", "--no-optional-locks", "status",
                                          "--ignore-submodules=all", "--porcelain=v2", "-z")),
            ):
                sections.append(f"## {title}\n" + tree.git(*args).decode(errors="replace").replace("\0", "\n"))
        except Blocked as error:
            sections.append(f"evidence_error: {error}")
        try:
            evidence.mkdir(parents=True, exist_ok=True)
            if evidence.is_symlink():
                return
            fd = os.open(evidence / "worker-index.txt", os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "w", errors="replace") as stream:
                stream.write("\n".join(sections) + "\n")
        except OSError:
            pass
