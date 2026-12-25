"""Tree transfer between the controller and a verifier (plan 153, section 3.4).

Only directories, regular files and symbolic links travel. Every path below a root is reached by opening one
component at a time with O_NOFOLLOW from the root's directory descriptor; no string path of a tree is ever
joined and opened. A received stream is checked completely (`spool`, then the pure `validate`) before `apply`
writes anything.

Stream format, both directions: per record a four-byte big-endian length, that many bytes of JSON, then `size`
raw bytes when `data` is true and the record is a file; a zero length ends the stream.
"""
from __future__ import annotations

import errno
import hashlib
import json
import os
import secrets
import stat
import struct
from dataclasses import dataclass, replace
from typing import BinaryIO, Callable, Iterable, Iterator, Mapping

ROOTS = ("project", "home")
TYPES = ("dir", "file", "symlink")
KEYS = ("root", "path", "type", "mode", "mtime_ns", "size", "sha256", "target", "data")
JSON_TOTAL = 32 * 1024 * 1024   # record JSON of one stream, all records together
MTIME_MIN, MTIME_MAX = -(1 << 63), (1 << 63) - 1
CHUNK = 1 << 20
MARKER_MAX = 4096               # an unchanged exit marker is kept in memory while it is rewritten
_LENGTH = struct.Struct(">I")
_HEX = frozenset("0123456789abcdef")
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_CREATE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC


class TreeError(Exception):
    """A tree or a stream breaks a rule of section 3.4; nothing is skipped, masked or rebuilt."""


@dataclass(frozen=True)
class Caps:
    bytes: int
    records: int = 60000
    path_bytes: int = 4096
    depth: int = 100
    record_bytes: int = 16384


@dataclass(frozen=True)
class Entry:
    root: str
    path: str
    type: str
    mode: int
    mtime_ns: int
    size: int
    sha256: str
    target: str
    data: bool


Manifest = dict[tuple[str, str], Entry]


@dataclass(frozen=True)
class Plan:
    """The ordered, already checked changes of one export.

    deletions: sent entries that are gone, children first. puts: new or changed entries with their spool offset
    (-1 when no bytes travelled), parents first. unchanged: present entries equal to the sent ones. meta:
    directories whose mode and time are set after the puts, children first.
    """
    deletions: tuple[Entry, ...]
    puts: tuple[tuple[Entry, int], ...]
    unchanged: tuple[tuple[Entry, int], ...]
    meta: tuple[Entry, ...]


def _show(path: str) -> str:
    return ascii(path)[:120]


def _components(path: str) -> tuple[bytes, ...]:
    return tuple(os.fsencode(path).split(b"/"))


def _order(entry: Entry) -> tuple:
    return (ROOTS.index(entry.root) if entry.root in ROOTS else len(ROOTS), entry.root, _components(entry.path))


# --- checks shared by scanning and receiving ---

def _check_path(path: object, caps: Caps, what: str = "path") -> str:
    if not isinstance(path, str) or not path:
        raise TreeError(f"{what}: not a non-empty string")
    if "\0" in path:
        raise TreeError(f"{what}: NUL byte")
    try:
        encoded = os.fsencode(path)
    except UnicodeError:
        raise TreeError(f"{what}: not encodable") from None
    if os.fsdecode(encoded) != path:
        raise TreeError(f"{what}: not in its one encoded spelling")
    if len(encoded) > caps.path_bytes:
        raise TreeError(f"{what}: longer than the cap")
    if what == "path":
        parts = path.split("/")
        if any(part in ("", ".", "..") for part in parts):
            raise TreeError("path: absolute, empty, '.' or '..' component")
        if len(parts) > caps.depth:
            raise TreeError("path: deeper than the cap")
    return path


def _refuse_kind(info: os.stat_result, root: str, path: str) -> None:
    """Refuse every file kind and mode bit that does not travel (section 3.4)."""
    mode = info.st_mode
    where = f"in {root}: {_show(path)}"
    if stat.S_ISFIFO(mode):
        raise TreeError(f"fifo {where}")
    if stat.S_ISSOCK(mode):
        raise TreeError(f"socket {where}")
    if stat.S_ISCHR(mode) or stat.S_ISBLK(mode):
        raise TreeError(f"device {where}")
    if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode) or stat.S_ISLNK(mode)):
        raise TreeError(f"unknown file type {where}")
    if mode & stat.S_ISUID:
        raise TreeError(f"setuid bit {where}")
    if mode & stat.S_ISGID:
        raise TreeError(f"setgid bit {where}")
    if mode & stat.S_ISVTX:
        raise TreeError(f"sticky bit {where}")
    if stat.S_ISDIR(mode):
        if mode & stat.S_IRWXU != stat.S_IRWXU:
            raise TreeError(f"directory without owner rwx {where}")
    elif info.st_nlink != 1:
        raise TreeError(f"hard link {where}")


class _Budget:
    """Counts records and file bytes against the caps while scanning or receiving."""

    def __init__(self, caps: Caps):
        self.caps = caps
        self.records = 0
        self.bytes = 0
        self.json = 0

    def record(self, size: int) -> None:
        self.records += 1
        self.bytes += size
        if self.records > self.caps.records:
            raise TreeError("more records than the cap")
        if self.bytes > self.caps.bytes:
            raise TreeError("file sizes exceed the scratch cap")

    def json_bytes(self, size: int) -> None:
        if size > self.caps.record_bytes:
            raise TreeError("record larger than the cap")
        self.json += size
        if self.json > JSON_TOTAL:
            raise TreeError("record data exceeds the cap")


# --- descriptor walking ---

def _open_dir(dir_fd: int, name: str) -> int:
    try:
        return os.open(name, _DIR_FLAGS, dir_fd=dir_fd)
    except OSError as error:
        raise TreeError(f"cannot open a directory without following links: {_show(name)}"
                        f" ({errno.errorcode.get(error.errno, error.errno)})") from None


def _walk(root_fd: int, parts: Iterable[str]) -> int:
    """A new descriptor of the directory reached from `root_fd` through `parts`, never following a link."""
    fd = os.dup(root_fd)
    try:
        for part in parts:
            child = _open_dir(fd, part)
            os.close(fd)
            fd = child
    except BaseException:
        os.close(fd)
        raise
    return fd


def _lstat(dir_fd: int, name: str) -> os.stat_result | None:
    try:
        return os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return None


def _read_all(fd: int, size: int, sink: Callable[[bytes], object] | None = None) -> str:
    """Read exactly `size` bytes and the end of the file from `fd`; return their sha256."""
    digest = hashlib.sha256()
    left = size
    while left > 0:
        chunk = os.read(fd, min(CHUNK, left))
        if not chunk:
            raise TreeError("file shrank while it was read")
        digest.update(chunk)
        if sink is not None:
            sink(chunk)
        left -= len(chunk)
    if os.read(fd, 1):
        raise TreeError("file grew while it was read")
    return digest.hexdigest()


def _open_unreadable(dir_fd: int, name: str, root: str, path: str) -> int:
    """Open an owned regular file whose mode lacks owner read: the mode is lifted and restored on the inode only.

    The file is pinned with O_PATH|O_NOFOLLOW first; the mode is changed through its /proc descriptor link, which
    names that inode and no path of the tree.
    """
    handle = os.open(name, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)
    try:
        info = os.fstat(handle)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
            raise TreeError(f"cannot read file in {root}: {_show(path)}")
        _refuse_kind(info, root, path)
        link = f"/proc/self/fd/{handle}"
        mode = stat.S_IMODE(info.st_mode)
        os.chmod(link, mode | stat.S_IRUSR)
        try:
            fd = os.open(link, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        except BaseException:
            os.chmod(link, mode)
            raise
        try:
            os.chmod(link, mode)
        except BaseException:
            os.close(fd)
            raise
        return fd
    finally:
        os.close(handle)


def _open_file(dir_fd: int, name: str, root: str, path: str) -> tuple[int, os.stat_result]:
    try:
        try:
            fd = os.open(name, _READ_FLAGS, dir_fd=dir_fd)
        except PermissionError:
            fd = _open_unreadable(dir_fd, name, root, path)
    except OSError as error:
        raise TreeError(f"cannot read file in {root}: {_show(path)}"
                        f" ({errno.errorcode.get(error.errno, error.errno)})") from None
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode):
        os.close(fd)
        raise TreeError(f"file replaced while scanning in {root}: {_show(path)}")
    return fd, info


# --- scanning and sending ---

def _describe(dir_fd: int, name: str, root: str, path: str, info: os.stat_result, budget: _Budget) -> Entry:
    _check_path(path, budget.caps)
    _refuse_kind(info, root, path)
    mode = stat.S_IMODE(info.st_mode)
    if stat.S_ISDIR(info.st_mode):
        budget.record(0)
        return Entry(root, path, "dir", mode, info.st_mtime_ns, 0, "", "", True)
    if stat.S_ISLNK(info.st_mode):
        target = os.readlink(name, dir_fd=dir_fd)
        _check_path(target, budget.caps, "link target")
        budget.record(0)
        return Entry(root, path, "symlink", mode, info.st_mtime_ns, 0, "", target, True)
    fd, opened = _open_file(dir_fd, name, root, path)
    try:
        if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
            raise TreeError(f"file replaced while scanning in {root}: {_show(path)}")
        _refuse_kind(opened, root, path)
        budget.record(opened.st_size)
        digest = _read_all(fd, opened.st_size)
    finally:
        os.close(fd)
    return Entry(root, path, "file", stat.S_IMODE(opened.st_mode), opened.st_mtime_ns, opened.st_size, digest, "",
                 True)


def _scan_dir(dir_fd: int, root: str, prefix: str, budget: _Budget, out: list[Entry]) -> None:
    for name in sorted(os.listdir(dir_fd), key=os.fsencode):
        path = f"{prefix}/{name}" if prefix else name
        info = _lstat(dir_fd, name)
        if info is None:
            raise TreeError(f"entry vanished while scanning in {root}: {_show(path)}")
        entry = _describe(dir_fd, name, root, path, info, budget)
        out.append(entry)
        if entry.type == "dir":
            child = _open_dir(dir_fd, name)
            try:
                opened = os.fstat(child)
                if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
                    raise TreeError(f"directory replaced while scanning in {root}: {_show(path)}")
                _scan_dir(child, root, path, budget, out)
            finally:
                os.close(child)


def _scan(root_fd: int, root_name: str, budget: _Budget) -> list[Entry]:
    out: list[Entry] = []
    _scan_dir(root_fd, root_name, "", budget, out)
    return out


def scan(root_fd: int, root_name: str, caps: Caps) -> list[Entry]:
    """Every entry below the root, parents before children; a kind that does not travel raises TreeError."""
    return _scan(root_fd, root_name, _Budget(caps))


def _scan_only(root_fd: int, root: str, paths: Iterable[str], budget: _Budget) -> list[Entry]:
    """The named paths (a directory with its contents) and their parents; absent paths are skipped."""
    found: dict[str, Entry] = {}
    for wanted in paths:
        parts = _check_path(wanted, budget.caps).split("/")
        fd = os.dup(root_fd)
        try:
            for index, part in enumerate(parts):
                path = "/".join(parts[:index + 1])
                info = _lstat(fd, part)
                if info is None:
                    break
                last = index == len(parts) - 1
                if not last and not stat.S_ISDIR(info.st_mode):
                    raise TreeError(f"parent is not a directory in {root}: {_show(path)}")
                if path not in found:
                    found[path] = _describe(fd, part, root, path, info, budget)
                if found[path].type != "dir":
                    break
                child = _open_dir(fd, part)
                os.close(fd)
                fd = child
                if last:
                    below: list[Entry] = []
                    _scan_dir(fd, root, path, budget, below)
                    for entry in below:
                        found.setdefault(entry.path, entry)
        finally:
            os.close(fd)
    return list(found.values())


class _Buffered:
    def __init__(self, out: BinaryIO):
        self._out = out
        self._buffer = bytearray()

    def write(self, data: bytes) -> None:
        self._buffer += data
        if len(self._buffer) >= CHUNK:
            self.flush()

    def flush(self) -> None:
        if self._buffer:
            self._out.write(bytes(self._buffer))
            self._buffer.clear()
        flush = getattr(self._out, "flush", None)
        if flush is not None:
            flush()


def _encode(entry: Entry, caps: Caps) -> bytes:
    record = {key: getattr(entry, key) for key in KEYS}
    payload = json.dumps(record, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    if len(payload) > caps.record_bytes:
        raise TreeError(f"record larger than the cap in {entry.root}: {_show(entry.path)}")
    return _LENGTH.pack(len(payload)) + payload


def _send_file(out: _Buffered, roots: Mapping[str, int], entry: Entry) -> None:
    parts = entry.path.split("/")
    parent = _walk(roots[entry.root], parts[:-1])
    try:
        fd, info = _open_file(parent, parts[-1], entry.root, entry.path)
    finally:
        os.close(parent)
    try:
        _refuse_kind(info, entry.root, entry.path)
        if info.st_size != entry.size:
            raise TreeError(f"file changed while sending in {entry.root}: {_show(entry.path)}")
        if _read_all(fd, entry.size, out.write) != entry.sha256:
            raise TreeError(f"file changed while sending in {entry.root}: {_show(entry.path)}")
    finally:
        os.close(fd)


def _check_totals(entries: list[Entry], caps: Caps) -> None:
    if len(entries) > caps.records:
        raise TreeError("more records than the cap")
    if sum(entry.size for entry in entries) > caps.bytes:
        raise TreeError("file sizes exceed the scratch cap")


def pack(out: BinaryIO, roots: Mapping[str, int], caps: Caps, only: Mapping[str, Iterable[str]] | None = None,
         extra: Iterable[tuple[Entry, bytes]] = ()) -> Manifest:
    """Send the roots as one stream and return what was sent.

    only: {root: paths} limits that root to these paths and their parents; absent paths are skipped.
    extra: (Entry, bytes) records that exist only in the stream.
    """
    budget = _Budget(caps)
    entries: list[Entry] = []
    for name in sorted(roots, key=lambda root: (ROOTS.index(root) if root in ROOTS else len(ROOTS), root)):
        if name not in ROOTS:
            raise TreeError("unknown root")
        if only is not None and name in only:
            entries += _scan_only(roots[name], name, only[name], budget)
        else:
            entries += _scan(roots[name], name, budget)
    payloads: dict[tuple[str, str], bytes] = {}
    keys = {(entry.root, entry.path) for entry in entries}
    for entry, data in extra:
        if entry.root not in roots or (entry.root, entry.path) in keys:
            raise TreeError(f"extra record collides or has no root: {_show(entry.path)}")
        _check_static(entry, caps)
        if entry.type == "file" and (len(data) != entry.size or hashlib.sha256(data).hexdigest() != entry.sha256):
            raise TreeError(f"extra record does not match its bytes: {_show(entry.path)}")
        entry = replace(entry, data=True)
        keys.add((entry.root, entry.path))
        payloads[(entry.root, entry.path)] = data
        entries.append(entry)
    _check_totals(entries, caps)
    entries.sort(key=_order)
    sink = _Buffered(out)
    for entry in entries:
        sink.write(_encode(entry, caps))
        if entry.type == "file":
            key = (entry.root, entry.path)
            if key in payloads:
                sink.write(payloads[key])
            else:
                _send_file(sink, roots, entry)
    sink.write(_LENGTH.pack(0))
    sink.flush()
    return {(entry.root, entry.path): entry for entry in entries}


def _same_content(entry: Entry, before: Entry | None) -> bool:
    return (before is not None and before.type == entry.type and before.size == entry.size
            and before.sha256 == entry.sha256 and before.target == entry.target)


def delta(out: BinaryIO, before: Manifest, roots: Mapping[str, int], caps: Caps) -> None:
    """Send the complete present state: bytes only for new or changed entries; a missing entry is a deletion.

    The whole tree is scanned before the first byte is written, so a refused entry sends nothing.
    """
    budget = _Budget(caps)
    entries: list[Entry] = []
    for name in ROOTS:
        if name in roots:
            entries += _scan(roots[name], name, budget)
    _check_totals(entries, caps)
    sink = _Buffered(out)
    for entry in entries:
        entry = replace(entry, data=not _same_content(entry, before.get((entry.root, entry.path))))
        sink.write(_encode(entry, caps))
        if entry.data and entry.type == "file":
            _send_file(sink, roots, entry)
    sink.write(_LENGTH.pack(0))
    sink.flush()


# --- receiving ---

def _no_duplicates(pairs: list[tuple[str, object]]) -> dict:
    result: dict = {}
    for key, value in pairs:
        if key in result:
            raise TreeError("duplicate JSON key")
        result[key] = value
    return result


def _no_constant(name: str) -> None:
    raise TreeError("JSON constant not allowed")


def _exact(inp: BinaryIO, size: int) -> bytes:
    chunks: list[bytes] = []
    while size > 0:
        chunk = inp.read(min(size, CHUNK))
        if not chunk:
            raise TreeError("stream ended inside a record")
        chunks.append(chunk)
        size -= len(chunk)
    return b"".join(chunks)


def _int(value: object, low: int, high: int, what: str) -> int:
    if type(value) is not int or not low <= value <= high:
        raise TreeError(f"{what}: not an integer in range")
    return value


def _check_static(entry: Entry, caps: Caps) -> None:
    """Every rule one record must meet by itself."""
    if entry.root not in ROOTS:
        raise TreeError("root: unknown")
    _check_path(entry.path, caps)
    if entry.type not in TYPES:
        raise TreeError("type: unknown")
    _int(entry.mode, 0, 0o777, "mode")
    _int(entry.mtime_ns, MTIME_MIN, MTIME_MAX, "mtime_ns")
    _int(entry.size, 0, caps.bytes, "size")
    if type(entry.sha256) is not str or type(entry.target) is not str:
        raise TreeError("sha256 and target: not strings")
    if type(entry.data) is not bool:
        raise TreeError("data: not a boolean")
    if entry.type == "file":
        if len(entry.sha256) != 64 or not set(entry.sha256) <= _HEX or entry.target:
            raise TreeError("file: sha256 or target malformed")
    else:
        if entry.size or entry.sha256:
            raise TreeError(f"{entry.type}: carries a size or sha256")
        if entry.type == "dir":
            if entry.target:
                raise TreeError("dir: carries a link target")
            if entry.mode & 0o700 != 0o700:
                raise TreeError("dir: directory without owner rwx")
        else:
            _check_path(entry.target, caps, "link target")


def _records(inp: BinaryIO, caps: Caps) -> Iterator[Entry]:
    """Parse the records of a stream; the caller reads `size` data bytes after each file record with data."""
    budget = _Budget(caps)
    while True:
        (length,) = _LENGTH.unpack(_exact(inp, _LENGTH.size))
        if length == 0:
            if inp.read(1):
                raise TreeError("trailing bytes after the end of the stream")
            return
        budget.json_bytes(length)
        payload = _exact(inp, length)
        try:
            record = json.loads(payload.decode("utf-8"), object_pairs_hook=_no_duplicates,
                                parse_constant=_no_constant)
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise TreeError("record is not valid JSON") from None
        if type(record) is not dict or set(record) != set(KEYS):
            raise TreeError("record: unknown or missing keys")
        entry = Entry(**record)
        _check_static(entry, caps)
        budget.record(entry.size)
        yield entry


def _copy_out(inp: BinaryIO, size: int, write: Callable[[bytes], object]) -> str:
    digest = hashlib.sha256()
    left = size
    while left > 0:
        chunk = inp.read(min(left, CHUNK))
        if not chunk:
            raise TreeError("stream ended inside file data")
        digest.update(chunk)
        write(chunk)
        left -= len(chunk)
    return digest.hexdigest()


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view):]


def _set_meta(fd: int, entry: Entry) -> None:
    os.fchmod(fd, entry.mode)
    os.utime(fd, ns=(entry.mtime_ns, entry.mtime_ns))


def _tmp_name() -> str:
    return f".tvr-{secrets.token_hex(8)}"


def unpack(inp: BinaryIO, roots: Mapping[str, int], caps: Caps) -> Manifest:
    """Write a stream into empty roots: parents come first, every record carries its data."""
    manifest: Manifest = {}
    seen: set[tuple[str, bytes]] = set()
    dirs: list[Entry] = []
    for entry in _records(inp, caps):
        if entry.root not in roots:
            raise TreeError("root: not offered")
        if not entry.data:
            raise TreeError("data: false in an import")
        key = (entry.root, os.fsencode(entry.path))
        if key in seen:
            raise TreeError("duplicate path")
        seen.add(key)
        parts = entry.path.split("/")
        if len(parts) > 1:
            parent = manifest.get((entry.root, "/".join(parts[:-1])))
            if parent is None or parent.type != "dir":
                raise TreeError("parent missing or not a directory")
        parent_fd = _walk(roots[entry.root], parts[:-1])
        try:
            name = parts[-1]
            if entry.type == "dir":
                os.mkdir(name, 0o700, dir_fd=parent_fd)
                dirs.append(entry)
            elif entry.type == "symlink":
                os.symlink(entry.target, name, dir_fd=parent_fd)
                os.utime(name, ns=(entry.mtime_ns, entry.mtime_ns), dir_fd=parent_fd, follow_symlinks=False)
            else:
                fd = os.open(name, _CREATE_FLAGS, 0o600, dir_fd=parent_fd)
                try:
                    if _copy_out(inp, entry.size, lambda chunk: _write_all(fd, chunk)) != entry.sha256:
                        raise TreeError("sha256 does not match the data")
                    _set_meta(fd, entry)
                finally:
                    os.close(fd)
        except FileExistsError:
            raise TreeError("an imported path already exists") from None
        finally:
            os.close(parent_fd)
        manifest[(entry.root, entry.path)] = entry
    for entry in sorted(dirs, key=_order, reverse=True):
        _dir_meta(roots[entry.root], entry)
    return manifest


def spool(inp: BinaryIO, spool_file: BinaryIO, caps: Caps) -> list[tuple[Entry, int]]:
    """Receive a whole stream into `spool_file`; return each entry with its data offset (-1 without data)."""
    result: list[tuple[Entry, int]] = []
    spool_file.seek(0, os.SEEK_END)
    for entry in _records(inp, caps):
        offset = -1
        if entry.data and entry.type == "file":
            offset = spool_file.tell()
            _copy_out(inp, entry.size, spool_file.write)
        result.append((entry, offset))
    spool_file.flush()
    return result


def _spooled_sha(spool_file: BinaryIO, offset: int, size: int) -> str:
    digest = hashlib.sha256()
    fd = spool_file.fileno()
    position, end = offset, offset + size
    while position < end:
        chunk = os.pread(fd, min(CHUNK, end - position), position)
        if not chunk:
            raise TreeError("spool shorter than its records")
        digest.update(chunk)
        position += len(chunk)
    return digest.hexdigest()


def _parent(path: str) -> str | None:
    head, _, _ = path.rpartition("/")
    return head or None


def validate(records: list[tuple[Entry, int]], spool_file: BinaryIO, sent: Manifest, caps: Caps, *,
             accept: Callable[[Entry], bool] | None = None) -> Plan:
    """Check a whole received stream against the sent manifest and return the plan; writes nothing."""
    if len(records) > caps.records:
        raise TreeError("more records than the cap")
    present: dict[tuple[str, str], tuple[Entry, int]] = {}
    encoded: set[tuple[str, bytes]] = set()
    total = 0
    for entry, offset in records:
        _check_static(entry, caps)
        key = (entry.root, entry.path)
        bkey = (entry.root, os.fsencode(entry.path))
        if key in present or bkey in encoded:
            raise TreeError("duplicate path")
        present[key] = (entry, offset)
        encoded.add(bkey)
        total += entry.size
        if total > caps.bytes:
            raise TreeError("file sizes exceed the scratch cap")
        if entry.data:
            if entry.type == "file":
                if type(offset) is not int or offset < 0:
                    raise TreeError("file data missing")
                if _spooled_sha(spool_file, offset, entry.size) != entry.sha256:
                    raise TreeError("sha256 does not match the data")
            elif offset != -1:
                raise TreeError("data offset on a record without bytes")
        else:
            if offset != -1:
                raise TreeError("data offset on a record without data")
            if not _same_content(entry, sent.get(key)):
                raise TreeError("data false for an entry that differs from the sent one")
    for (root, path), (entry, _) in present.items():
        parent = _parent(path)
        if parent is not None:
            above = present.get((root, parent))
            if above is None or above[0].type != "dir":
                raise TreeError("parent missing or not a directory")
    deletions = [entry for key, entry in sent.items() if key not in present]
    puts: list[tuple[Entry, int]] = []
    unchanged: list[tuple[Entry, int]] = []
    for key, (entry, offset) in present.items():
        before = sent.get(key)
        same = (_same_content(entry, before) and before is not None and before.mode == entry.mode
                and before.mtime_ns == entry.mtime_ns)
        (unchanged if same else puts).append((entry, offset))
    if accept is not None:
        for entry in [*deletions, *(entry for entry, _ in puts)]:
            if not accept(entry):
                raise TreeError(f"change not accepted in {entry.root}: {_show(entry.path)}")
    meta: dict[tuple[str, str], Entry] = {}
    for entry in [*deletions, *(entry for entry, _ in puts)]:
        if entry.type == "dir" and (entry.root, entry.path) in present:
            meta[(entry.root, entry.path)] = present[(entry.root, entry.path)][0]
        parent = _parent(entry.path)
        above = present.get((entry.root, parent)) if parent else None
        if above is not None and above[0].type == "dir":
            meta[(entry.root, parent)] = above[0]
    return Plan(deletions=tuple(sorted(deletions, key=_order, reverse=True)),
                puts=tuple(sorted(puts, key=lambda item: _order(item[0]))),
                unchanged=tuple(sorted(unchanged, key=lambda item: _order(item[0]))),
                meta=tuple(sorted(meta.values(), key=_order, reverse=True)))


# --- applying ---

def _rmtree(dir_fd: int, name: str) -> None:
    """Remove a directory and its contents by descriptor, never following a link."""
    fd = _open_dir(dir_fd, name)
    try:
        for child in os.listdir(fd):
            info = os.stat(child, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                _rmtree(fd, child)
            else:
                os.unlink(child, dir_fd=fd)
    finally:
        os.close(fd)
    os.rmdir(name, dir_fd=dir_fd)


def _remove(dir_fd: int, name: str, info: os.stat_result) -> None:
    if stat.S_ISDIR(info.st_mode):
        _rmtree(dir_fd, name)
    else:
        os.unlink(name, dir_fd=dir_fd)


def _remove_if_present(root_fd: int, path: str) -> None:
    """Remove the entry at `path`, whatever it is; the first call is the unlink itself for a top-level name."""
    parts = path.split("/")
    if len(parts) == 1:
        parent = root_fd
    else:
        try:
            parent = _walk(root_fd, parts[:-1])
        except TreeError:
            return  # a missing or replaced parent holds no marker reachable without a link
    try:
        try:
            os.unlink(parts[-1], dir_fd=parent)
        except FileNotFoundError:
            pass
        except IsADirectoryError:
            _rmtree(parent, parts[-1])
    finally:
        if parent != root_fd:
            os.close(parent)


def _dir_meta(root_fd: int, entry: Entry) -> None:
    parts = entry.path.split("/")
    parent = _walk(root_fd, parts[:-1])
    try:
        fd = _open_dir(parent, parts[-1])
    finally:
        os.close(parent)
    try:
        _set_meta(fd, entry)
    finally:
        os.close(fd)


def _copy_spooled(spool_file: BinaryIO, offset: int, entry: Entry, fd: int) -> None:
    digest = hashlib.sha256()
    position, end = offset, offset + entry.size
    while position < end:
        chunk = os.pread(spool_file.fileno(), min(CHUNK, end - position), position)
        if not chunk:
            raise TreeError("spool shorter than its records")
        digest.update(chunk)
        _write_all(fd, chunk)
        position += len(chunk)
    if digest.hexdigest() != entry.sha256:
        raise TreeError("spool changed after validation")


def _put(root_fd: int, entry: Entry, offset: int, spool_file: BinaryIO | None, data: bytes | None = None) -> None:
    parts = entry.path.split("/")
    parent = _walk(root_fd, parts[:-1])
    name = parts[-1]
    try:
        info = _lstat(parent, name)
        if entry.type == "dir":
            if info is not None and not stat.S_ISDIR(info.st_mode):
                os.unlink(name, dir_fd=parent)
                info = None
            if info is None:
                os.mkdir(name, 0o700, dir_fd=parent)
            return  # mode and time are set in the meta pass, after the children
        if entry.type == "file" and offset < 0 and data is None:
            if info is None or not stat.S_ISREG(info.st_mode):
                raise TreeError(f"entry to update is missing in {entry.root}: {_show(entry.path)}")
            fd, opened = _open_file(parent, name, entry.root, entry.path)
            try:
                if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino) or opened.st_nlink != 1 \
                        or opened.st_size != entry.size:
                    raise TreeError(f"entry changed before its update in {entry.root}: {_show(entry.path)}")
                _set_meta(fd, entry)
            finally:
                os.close(fd)
            return
        if entry.type == "symlink" and info is not None and stat.S_ISLNK(info.st_mode) \
                and os.readlink(name, dir_fd=parent) == entry.target:
            os.utime(name, ns=(entry.mtime_ns, entry.mtime_ns), dir_fd=parent, follow_symlinks=False)
            return
        tmp = _tmp_name()
        try:
            if entry.type == "symlink":
                os.symlink(entry.target, tmp, dir_fd=parent)
                os.utime(tmp, ns=(entry.mtime_ns, entry.mtime_ns), dir_fd=parent, follow_symlinks=False)
            else:
                fd = os.open(tmp, _CREATE_FLAGS, 0o600, dir_fd=parent)
                try:
                    if data is not None:
                        if len(data) != entry.size or hashlib.sha256(data).hexdigest() != entry.sha256:
                            raise TreeError("kept marker does not match its record")
                        _write_all(fd, data)
                    else:
                        _copy_spooled(spool_file, offset, entry, fd)  # type: ignore[arg-type]
                    _set_meta(fd, entry)
                finally:
                    os.close(fd)
            if info is not None and stat.S_ISDIR(info.st_mode):
                _rmtree(parent, name)
            os.rename(tmp, name, src_dir_fd=parent, dst_dir_fd=parent)
        except BaseException:
            try:
                os.unlink(tmp, dir_fd=parent)
            except OSError:
                pass
            raise
    finally:
        os.close(parent)


def _delete(root_fd: int, entry: Entry) -> None:
    parts = entry.path.split("/")
    parent = _walk(root_fd, parts[:-1])
    try:
        info = _lstat(parent, parts[-1])
        if info is None:
            raise TreeError(f"entry to delete is missing in {entry.root}: {_show(entry.path)}")
        _remove(parent, parts[-1], info)
    finally:
        os.close(parent)


def _read_marker(root_fd: int, entry: Entry) -> bytes:
    if entry.type != "file" or entry.size > MARKER_MAX:
        raise TreeError("unchanged exit marker is not a small file")
    parts = entry.path.split("/")
    parent = _walk(root_fd, parts[:-1])
    try:
        fd, info = _open_file(parent, parts[-1], entry.root, entry.path)
    finally:
        os.close(parent)
    try:
        chunks: list[bytes] = []
        if info.st_nlink != 1 or info.st_size != entry.size \
                or _read_all(fd, entry.size, chunks.append) != entry.sha256:
            raise TreeError("unchanged exit marker differs from its record")
    finally:
        os.close(fd)
    return b"".join(chunks)


def apply(plan: Plan, spool_file: BinaryIO, roots: Mapping[str, int], *,
          last: tuple[str, str] = ("home", "exit-code")) -> None:
    """Apply a validated plan. An old marker at `last` is removed first and the new one is written last.

    Any exception leaves no marker behind, so a half-applied result never passes.
    """
    marker_put = next(((entry, offset) for entry, offset in plan.puts if (entry.root, entry.path) == last), None)
    kept = next((entry for entry, _ in plan.unchanged if (entry.root, entry.path) == last), None)
    kept_bytes = None
    try:
        if kept is not None:
            kept_bytes = _read_marker(roots[last[0]], kept)
        elif marker_put is not None and marker_put[1] < 0 and marker_put[0].type == "file":
            # Same bytes, new mode or time: no bytes travelled, so the old ones are kept to be rewritten.
            kept_bytes = _read_marker(roots[last[0]], marker_put[0])
    finally:
        _remove_if_present(roots[last[0]], last[1])
    if marker_put is not None and marker_put[0].type != "file":
        raise TreeError("the exit marker is not a regular file")
    for entry in plan.deletions:
        if (entry.root, entry.path) != last:
            _delete(roots[entry.root], entry)
    for entry, offset in plan.puts:
        if (entry.root, entry.path) != last:
            _put(roots[entry.root], entry, offset, spool_file)
    for entry in plan.meta:
        _dir_meta(roots[entry.root], entry)
    if marker_put is not None:
        _put(roots[last[0]], marker_put[0], marker_put[1], spool_file, kept_bytes)
    elif kept is not None:
        _put(roots[last[0]], kept, -1, None, kept_bytes)
    if (marker_put or kept) is not None:
        parent = _parent(last[1])
        above = next((entry for entry in plan.meta if (entry.root, entry.path) == (last[0], parent)), None)
        if above is not None:
            _dir_meta(roots[last[0]], above)
