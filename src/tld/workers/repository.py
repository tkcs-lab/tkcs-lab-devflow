"""Controlled snapshots and controller-only Git import of checked bytes."""
from __future__ import annotations

import os
import stat
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from tld.guard import protect_paths, secret_scan, trust
from tld.guard._changelog import VERSION_HEADING
from tld.guard._common import Ctx, guarded_workflows
from tld.guard.action import Action
from tld.guard.quick import canonical_path
from tld.plan import local

MAX_BYTES = 128 * 1024**2
MAX_FILES = 20_000
MAX_EDIT_BYTES = 512 * 1024
REGULAR = {"100644": 0o644, "100755": 0o755}
CONTROLLER_PATHS = (".tld", ".tld/**", ".github/workflows/**", ".claude/**", ".env", ".env.*")


class Blocked(ValueError):
    """The controller could not validate the requested operation or its result."""


class NeedsHuman(Blocked):
    """A stop that only a human can resolve: the controller never retries it."""


class InfrastructureStop(NeedsHuman):
    """A verification call gave no result of its command: `cause` is "runner" or "timeout"."""

    def __init__(self, cause, message):
        super().__init__(message)
        self.cause = cause


@dataclass(frozen=True)
class File:
    mode: int
    data: bytes


@dataclass(frozen=True)
class Change:
    path: str
    before: File | None
    after: File | None


def visible_path(path):
    name = Path(path).name
    return (canonical_path(path) and ".git" not in path.lower().split("/")
            and not (name == ".env" or name.startswith(".env.") or name.endswith(".env")))


class Repository:
    def __init__(self, project: Path, profile: dict):
        self.project = project.resolve(strict=True)
        self.profile = profile
        if self.git("rev-parse", "--show-toplevel").decode().rstrip("\n") != str(self.project):
            raise Blocked("the worker controller requires the trusted Git checkout root")
        root = str(self.project)
        action = Action("write", root, root)
        trusted = trust.Trusted(profile, True)
        self.guarded = guarded_workflows(Ctx(action, root, profile, _trusted=trusted,
                                             _trusted_resolved=(profile, True)))

    def git(self, *args, data=None, index=None):
        # The controller supplies the checkout and its local Git identity. No worker
        # environment, worktree configuration, text filter or Git hook is used.
        env = {
            "PATH": os.defpath, "LANG": "C.UTF-8", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": "",
            "GIT_TERMINAL_PROMPT": "0",
        }
        if index is not None:
            env["GIT_INDEX_FILE"] = str(index)
        result = subprocess.run(["git", *trust.SAFE_OPTS, "--literal-pathspecs", "-C", self.project, *args],
                                input=data or b"",
                                env=env, capture_output=True, timeout=30)
        if result.returncode:
            raise Blocked(f"controller git {args[0]} failed (exit {result.returncode})")
        return result.stdout

    def catalog(self, commit):
        if not trust.SHA_RE.fullmatch(commit) or self.git("cat-file", "-t", commit) != b"commit\n":
            raise Blocked("worker snapshot requires a full commit ID")
        entries = {}
        for record in self.git("ls-tree", "-r", "-l", "-z", commit).split(b"\0")[:-1]:
            header, raw_path = record.split(b"\t", 1)
            mode, _, oid, size = header.decode("ascii").split()
            path = os.fsdecode(raw_path)
            entries[path] = (mode, oid, int(size) if mode in REGULAR else 0)
        if len(entries) > MAX_FILES:
            raise Blocked("Git tree exceeds the local file count limit")
        return entries

    def check_scope(self, catalog, paths):
        for path in paths:
            if (not visible_path(path) or local.protected(path, self.profile, self.guarded)
                    or any(protect_paths.matches(pattern, path) for pattern in CONTROLLER_PATHS)):
                raise Blocked(f"protected or unsupported worker path: {path!r}")
            if path in catalog and catalog[path][0] not in REGULAR:
                raise Blocked(f"worker scope includes a non-regular Git entry: {path!r}")
            parents = Path(path).parents
            if (any(parent.as_posix() in catalog for parent in parents)
                    or any(other.startswith(path + "/") for other in catalog)):
                raise Blocked(f"worker scope collides with a Git tree entry: {path!r}")

    def files(self, catalog, selected):
        entries = [(p, *catalog[p]) for p in sorted(catalog.keys() if selected is None else selected & catalog.keys())
                   if visible_path(p) and catalog[p][0] in REGULAR]
        if sum(size for _, _, _, size in entries) > MAX_BYTES:
            raise Blocked("Git snapshot exceeds the local byte limit")
        payload = self.git("cat-file", "--batch", data="".join(oid + "\n" for _, _, oid, _ in entries).encode())
        offset, files = 0, {}
        for path, mode, oid, size in entries:
            header = f"{oid} blob {size}\n".encode()
            if payload[offset:offset + len(header)] != header:
                raise Blocked("Git snapshot did not return the expected blob")
            start = offset + len(header)
            end = start + size
            files[path] = File(REGULAR[mode], payload[start:end])
            if payload[end:end + 1] != b"\n":
                raise Blocked("Git snapshot returned a truncated blob")
            offset = end + 1
        return files

    def stage(self, base, changes, message):
        """Write only supplied bytes to a temporary index. Return an unreferenced commit."""
        with tempfile.TemporaryDirectory(prefix="tld-index-") as scratch:
            index = Path(scratch) / "index"
            self.git("read-tree", base, index=index)
            rows = []
            for change in changes:
                mode, oid = "0", "0" * len(base)
                if change.after is not None:
                    mode = f"100{change.after.mode:o}"
                    oid = self.git("hash-object", "-w", "--stdin", data=change.after.data).decode().strip()
                rows.append(f"{mode} {oid}\t{change.path}\0")
            self.git("update-index", "-z", "--index-info", data="".join(rows).encode(), index=index)
            tree = self.git("write-tree", index=index).decode().strip()
            if self.changed(base, tree) != tuple(sorted(change.path for change in changes)):
                raise Blocked("controller Git index differs from the checked changes")
            return self.git("commit-tree", tree, "-p", base, "-m", message).decode().strip()

    def changed(self, base, tree):
        changes = self.git("diff-tree", "-r", "--no-commit-id", "--name-only", "--no-renames", "-z", base, tree)
        return tuple(sorted(os.fsdecode(path) for path in changes.split(b"\0")[:-1]))


def materialize(root, files):
    root.mkdir()
    for path, file in files.items():
        dest = root / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("xb") as stream:
            stream.write(file.data)
        dest.chmod(file.mode)


def read_snapshot(root):
    if not stat.S_ISDIR(root.lstat().st_mode):
        raise Blocked("worker replaced the snapshot root")
    files, total, count = {}, 0, 0

    def walk(directory):
        nonlocal total, count
        with os.scandir(directory) as children:
            for child in children:
                path = Path(child.path).relative_to(root).as_posix()
                count += 1
                info = child.stat(follow_symlinks=False)
                if count > 2 * MAX_FILES or not visible_path(path) or len(path.split("/")) > 100:
                    raise Blocked("worker snapshot has an unsafe path or exceeds its entry limit")
                if stat.S_ISDIR(info.st_mode):
                    walk(child.path)
                    continue
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise Blocked("worker snapshot contains a link or special file")
                total += info.st_size
                if total > MAX_BYTES:
                    raise Blocked("worker snapshot exceeds the local byte limit")
                mode = stat.S_IMODE(info.st_mode)
                files[path] = File(mode, Path(child.path).read_bytes())

    walk(root)
    return files


def check_inputs(root, expected):
    """Verify that pinned-profile checks left the committed inputs intact."""
    for path, file in expected.items():
        target = root / path
        info = target.lstat()
        if (target.resolve() != target or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != file.mode or info.st_size != len(file.data)
                or target.read_bytes() != file.data):
            raise Blocked("a verification command changed an input file")


def checked_changes(before, after, scope, profile):
    changes = []
    changelog = profile.get("docs", {}).get("changelog", {})
    for path in sorted(before.keys() | after.keys()):
        old, new = before.get(path), after.get(path)
        if old == new:
            continue
        if path not in scope:
            raise Blocked("worker changed a path outside its approved scope")
        if new and ((old and new.mode != old.mode) or (old is None and new.mode & ~0o666)):
            raise Blocked("worker changed a file mode or added an executable")
        contents = [file.data for file in (old, new) if file is not None]
        if any(len(content) > MAX_EDIT_BYTES or b"\0" in content for content in contents):
            raise Blocked("worker changes must be bounded UTF-8 text")
        text = new.data.decode() if new else ""
        previous = old.data.decode() if old else ""
        if secret_scan.scan_text(text, skip_marked=False):
            raise Blocked("worker change contains credential-like text")
        if path == changelog.get("file") and (changelog.get("policy") == "release-only"
                or VERSION_HEADING.findall(text) != VERSION_HEADING.findall(previous)):
            raise Blocked("worker cannot change the release changelog")
        changes.append(Change(path, old, File(0o644, new.data) if new and old is None else new))
    return tuple(changes)
