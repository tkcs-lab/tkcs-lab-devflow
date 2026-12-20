"""Check and remove the installed OpenCode assets: a read-only report and an ownership-safe removal."""

import os
import stat
from dataclasses import dataclass, field
from pathlib import Path

from tld.install import assets, lock, meta, tree
from tld.install.tree import Refused, TargetError


@dataclass
class CheckResult:
    manifest: dict | None = None
    journal: dict | None = None
    problems: list = field(default_factory=list)


@dataclass
class RemoveResult:
    removed: list = field(default_factory=list)
    kept: list = field(default_factory=list)
    left_in_place: list = field(default_factory=list)


_UNREADABLE = object()


def _read_journal(root: Path):
    try:
        return meta.load_journal(root)
    except meta.MetadataError:
        return _UNREADABLE


def _link_in_parents(root: Path, rel: str) -> bool:
    """True when an ancestor of `rel` is a symbolic link or not a directory (read-only look, no ownership rule)."""
    for d in tree._ancestors(rel):
        try:
            mode = os.lstat(root / d).st_mode
        except OSError:
            return False
        if not stat.S_ISDIR(mode):
            return True
    return False


def check(target) -> CheckResult:
    """Report the state of `target` without writing anything; any problem means it is not healthy."""
    root = Path(target)
    res = CheckResult()
    problems = res.problems

    def add(path: str, label: str) -> None:
        if (path, label) not in problems:
            problems.append((path, label))

    lock1 = lock.read(root)
    try:
        journal = meta.load_journal(root)
    except meta.MetadataError:
        journal = None
        problems.append((assets.PENDING, "unreadable"))
        journal_bad = True
    else:
        journal_bad = False
    try:
        manifest = meta.load_manifest(root)
    except meta.MetadataError:
        manifest = None
        problems.insert(0, (assets.MANIFEST, "unreadable"))
    res.manifest, res.journal = manifest, journal

    if lock1 is not None:
        add(assets.LOCK, "locked")
    bound = False
    if journal is not None:
        add(assets.PENDING, "pending")
        try:
            meta.bind(manifest, journal)
            bound = True
        except meta.MetadataError:
            add(assets.PENDING, "unreadable")

    listed = dict(manifest["files"]) if manifest else {}
    for path in sorted(listed):
        kind, current = (
            ("link", None) if _link_in_parents(root, path) else tree._current(root, path)
        )
        if kind == "absent":
            add(path, "missing")
        elif kind != "file" or current != listed[path]:
            add(path, "modified")

    dir_cache: dict = {}
    for path in sorted(listed):
        problem = tree._parent_problem(root, path, dir_cache)
        if problem and problem[1] == tree.UNSAFE_DIR:
            add(problem[0], "folder not owned by the running user or writable by others")

    known = set(listed)
    justified = set()
    if bound:
        for state in (journal["from"], journal["to"]):
            if state:
                known |= set(state["files"])
        justified = {assets.temp_name(q) for q in journal["to"]["files"]}
    leftovers = []
    for entry in tree.namespace_entries(root):
        if entry in known:
            continue
        if entry in justified and tree._current(root, entry)[0] == "file":
            leftovers.append(entry)
        else:
            add(entry, "unlisted")
    for entry in leftovers:
        add(entry, "leftover")

    lock2 = lock.read(root)
    journal2 = _read_journal(root)
    if lock2 != lock1:
        add(assets.LOCK, "locked")
    if journal2 != (_UNREADABLE if journal_bad else journal):
        if journal2 is _UNREADABLE:
            add(assets.PENDING, "unreadable")
        else:
            add(assets.PENDING, "pending")
            if journal is None:
                res.journal = journal2
    return res


def _pending_refusal(journal: dict) -> Refused:
    to = journal["to"]
    return Refused(
        [
            (
                assets.PENDING,
                f"pending apply of {tree._safe(to['version'])} ({to['digest'][:12]}): "
                "finish it with that same version of apply; remove cannot run",
            )
        ]
    )


def remove(target, *, break_lock: bool = False) -> RemoveResult:
    """Delete the owned files whose hash still matches the manifest; keep modified ones; leave other entries."""
    root = Path(target)
    tree.check_target(root, write=True)
    with lock.held(root, break_lock=break_lock):
        try:
            journal = meta.load_journal(root)
        except meta.MetadataError as e:
            raise Refused([(assets.PENDING, f"unreadable: {tree._safe(e)}")]) from None
        try:
            manifest = meta.load_manifest(root)
        except meta.MetadataError as e:
            raise Refused([(assets.MANIFEST, f"unreadable: {tree._safe(e)}")]) from None
        if journal is not None:
            try:
                meta.bind(manifest, journal)
            except meta.MetadataError as e:
                raise Refused([(assets.PENDING, f"unreadable: {tree._safe(e)}")]) from None
            raise _pending_refusal(journal)
        if manifest is None:
            raise TargetError(f"not installed: no {assets.MANIFEST} in {root}")
        listed = manifest["files"]

        problems: list[tuple[str, str]] = []
        for path in sorted(listed):
            try:
                tree.check_parents(root, path)
            except Refused as e:
                problems += [p for p in e.problems if p not in problems]
                continue
            kind, _ = tree._current(root, path)
            if kind == "link":
                problems.append((path, "symbolic link"))
            elif kind == "special":
                problems.append((path, "not a regular file"))
        tmp = assets.temp_name(assets.MANIFEST)
        try:
            tree.check_parents(root, tmp)
            if tree._current(root, tmp)[0] not in ("absent", "file"):
                problems.append((tmp, "unexpected temporary file"))
        except Refused as e:
            problems += e.problems
        if problems:
            raise Refused(problems)

        before = tree.changes()
        try:
            return _delete_owned(root, listed, manifest, tmp)
        except Refused as e:
            e.partial = tree.changes() > before
            raise


def _delete_owned(root: Path, listed: dict, manifest: dict, tmp: str) -> RemoveResult:
    tree._drop_temp(root, tmp)
    result = RemoveResult()
    for path in sorted(listed):
        tree.check_parents(root, path)
        kind, current = tree._current(root, path)
        if kind == "absent":
            result.removed.append(path)
        elif kind == "file" and current == listed[path]:
            try:
                tree._unlink(root / path)
                tree._changed()
            except FileNotFoundError:
                pass
            result.removed.append(path)
        else:
            result.kept.append(path)
    tree._sweep(root, set(listed))
    result.left_in_place = [e for e in tree.namespace_entries(root) if e not in listed]
    if not result.kept:
        tree.check_parents(root, assets.MANIFEST)
        tree._unlink(root / assets.MANIFEST)
        tree._changed()
    else:
        kept = {p: listed[p] for p in result.kept}
        new = {
            "schema": assets.MANIFEST_SCHEMA,
            "tool": "tld",
            "version": manifest["version"],
            "digest": assets.digest(kept),
            "files": kept,
        }
        try:
            tree.write_atomic(root, assets.MANIFEST, assets.dump(new))
        except FileExistsError:
            raise Refused([(tmp, "unexpected temporary file")]) from None
    return result
