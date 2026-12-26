"""Tree transfer and the holder of the verify runner (plan 153, section 3.4, phase p2-tree-holder)."""
import contextlib
import errno
import hashlib
import io
import json
import os
import socket
import stat
import struct
import tempfile
from pathlib import Path

import pytest

import verify_runner_support  # noqa: F401  (puts deploy/verify-runner on sys.path)
from tld.workers.repository import Blocked, File, check_inputs
from tld_verify_runner import holder, tree, wire

CAPS = tree.Caps(bytes=64 * 1024 * 1024)
NOW = 1_700_000_000_123_456_789
INPUTS = {"a.txt": File(0o644, b"alpha\n"), "sub/b.txt": File(0o644, b"bravo\n")}


# --- helpers ---

@contextlib.contextmanager
def opened(base, create=False):
    """Directory descriptors of base/project and base/home."""
    fds = {}
    try:
        for name in tree.ROOTS:
            path = Path(base) / name
            if create:
                path.mkdir(parents=True)
            fds[name] = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        yield fds
    finally:
        for fd in fds.values():
            os.close(fd)


def read_owned(path, info):
    """The bytes of a file, also when its mode denies the (non-root) owner read; mode and mtime are kept."""
    try:
        return Path(path).read_bytes()
    except PermissionError:
        os.chmod(path, stat.S_IMODE(info.st_mode) | stat.S_IRUSR)
        try:
            return Path(path).read_bytes()
        finally:
            os.chmod(path, stat.S_IMODE(info.st_mode))


def snapshot(base):
    """Every entry below base: type, content or link target, mode and mtime_ns."""
    result = {}
    for directory, dirs, files in os.walk(base):
        for name in dirs + files:
            path = os.path.join(directory, name)
            info = os.lstat(path)
            if stat.S_ISLNK(info.st_mode):
                value = ("symlink", os.readlink(path))
            elif stat.S_ISDIR(info.st_mode):
                value = ("dir", None)
            elif stat.S_ISREG(info.st_mode):
                value = ("file", read_owned(path, info))
            else:
                value = ("other", stat.S_IFMT(info.st_mode))
            result[os.path.relpath(path, base)] = (*value, stat.S_IMODE(info.st_mode), info.st_mtime_ns,
                                                   info.st_nlink if value[0] == "file" else 1)
    return result


def trees(base):
    """The two roots' contents; the root directories themselves are not part of a transfer."""
    return snapshot(Path(base) / "project"), snapshot(Path(base) / "home")


def write(path, data=b"", mode=0o644, mtime=NOW):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(mode)
    os.utime(path, ns=(mtime, mtime))
    return path


def build_client(base):
    """The controller's trees: two inputs, an old exit marker, a link and a nested directory."""
    write(base / "project" / "a.txt", b"alpha\n")
    write(base / "project" / "sub" / "b.txt", b"bravo\n")
    write(base / "project" / "d" / "x", b"in a directory\n")
    write(base / "project" / "f", b"a file\n")
    os.symlink("a.txt", base / "project" / "link")
    write(base / "home" / "exit-code", b"1")
    write(base / "home" / "seed" / "state", b"persisted\n")
    os.utime(base / "project" / "link", ns=(NOW, NOW), follow_symlinks=False)
    for directory in ("project/sub", "project/d", "project", "home/seed", "home"):
        os.utime(base / directory, ns=(NOW, NOW))


def exchange(tmp_path, command, build=build_client, caps=CAPS, accept=None):
    """Pack the client, unpack into a stage, run `command` on it, export and validate: (plan, spool, sent)."""
    client, stage = tmp_path / "client", tmp_path / "stage"
    build(client)
    with opened(client) as croots, opened(stage, create=True) as sroots:
        sent_stream = io.BytesIO()
        sent = tree.pack(sent_stream, croots, caps)
        sent_stream.seek(0)
        before = tree.unpack(sent_stream, sroots, caps)
        command(stage)
        export = io.BytesIO()
        tree.delta(export, before, sroots, caps)
    export.seek(0)
    spool = tempfile.TemporaryFile()
    records = tree.spool(export, spool, caps)
    return tree.validate(records, spool, sent, caps, accept=accept), spool, sent


def apply_to(base, plan, spool):
    with opened(base) as roots:
        tree.apply(plan, spool, roots)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def record(path, content=None, *, root="project", type="file", mode=0o644, mtime_ns=NOW, size=None, digest=None,
           target="", data=True, **override):
    """One stream record: the JSON object and the bytes that follow it."""
    if type == "file":
        content = b"" if content is None else content
        size = len(content) if size is None else size
        digest = sha(content) if digest is None else digest
    else:
        size, digest = (0 if size is None else size), ("" if digest is None else digest)
    obj = {"root": root, "path": path, "type": type, "mode": mode, "mtime_ns": mtime_ns, "size": size,
           "sha256": digest, "target": target, "data": data}
    obj.update(override)
    return obj, (content if type == "file" and data else b"")


def stream(*records, raw=None, trailing=b""):
    """A stream of `records`; `raw` replaces the JSON text of the record at the same index."""
    out = bytearray()
    for index, (obj, content) in enumerate(records):
        text = (raw or {}).get(index) or json.dumps(obj).encode()
        out += struct.pack(">I", len(text)) + text + content
    return bytes(out + struct.pack(">I", 0) + trailing)


def receive(data, sent=None, caps=CAPS, accept=None):
    spool = tempfile.TemporaryFile()
    records = tree.spool(io.BytesIO(data), spool, caps)
    return tree.validate(records, spool, sent or {}, caps, accept=accept), spool


class Hooked:
    """A stand-in for the `os` module of tree.py: named functions are replaced, everything else is os."""

    def __init__(self, **overrides):
        self.__dict__.update(overrides)

    def __getattr__(self, name):
        return getattr(os, name)


# --- round trip ---

def test_round_trip_keeps_files_modes_times_empty_dirs_links_and_non_utf8_names(tmp_path):
    source, dest = tmp_path / "source", tmp_path / "dest"
    project = source / "project"
    for mode in range(0o1000):
        write(project / "modes" / f"m{mode:03o}", f"{mode}\n".encode(), mode, NOW + mode)
    (project / "empty" / "nested").mkdir(parents=True)
    os.symlink("../modes/m644", project / "empty" / "rel")
    os.symlink("/nowhere/at/all", project / "dangling")
    raw = os.fsdecode(b"caf\xe9-\xff.txt")
    write(project / raw, b"\x00\xffnot text")
    os.symlink(os.fsdecode(b"\xfe-target"), project / os.fsdecode(b"link-\x80"))
    write(source / "home" / "exit-code", b"0", 0o600)
    (project / "empty").chmod(0o750)
    for path in (project / "empty" / "nested", project / "empty", project / "modes", project):
        os.utime(path, ns=(NOW - 7, NOW - 7))
    for link in (project / "empty" / "rel", project / "dangling"):
        os.utime(link, ns=(NOW - 3, NOW - 3), follow_symlinks=False)
    os.utime(project / "empty", ns=(NOW - 11, NOW - 11))

    with opened(source) as sroots, opened(dest, create=True) as droots:
        data = io.BytesIO()
        sent = tree.pack(data, sroots, CAPS)
        data.seek(0)
        received = tree.unpack(data, droots, CAPS)

    assert received == sent
    assert snapshot(dest / "project") == snapshot(project)
    assert snapshot(dest / "home") == snapshot(source / "home")
    assert sent[("project", raw)].sha256 == sha(b"\x00\xffnot text")
    assert {stat.S_IMODE(os.lstat(dest / "project" / "modes" / f"m{m:03o}").st_mode) for m in range(0o1000)} \
        == set(range(0o1000))


def test_scan_lists_parents_before_children_in_byte_order(tmp_path):
    write(tmp_path / "b" / "z")
    write(tmp_path / "a")
    write(tmp_path / os.fsdecode(b"\xff"))
    write(tmp_path / "B")
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        paths = [entry.path for entry in tree.scan(fd, "project", CAPS)]
    finally:
        os.close(fd)
    assert paths == ["B", "a", "b", "b/z", os.fsdecode(b"\xff")]


# --- what does not travel ---

def make_fifo(project):
    os.mkfifo(project / "pipe")


def make_socket(project):
    here = os.getcwd()
    os.chdir(project)
    try:
        sock = socket.socket(socket.AF_UNIX)
        sock.bind("sock")
        sock.close()
    finally:
        os.chdir(here)


def make_hard_link(project):
    os.link(project / "a.txt", project / "second")


def make_outside_hard_link(project):
    os.link(project / "a.txt", project.parent.parent / "outside-name")


def make_mode(name, mode, directory=False):
    def make(project):
        path = project / name
        if directory:
            path.mkdir()
        else:
            write(path, b"x")
        path.chmod(mode)
    return make


REFUSED_KINDS = [
    ("hard link", make_hard_link, "hard link"),
    ("hard link outside the roots", make_outside_hard_link, "hard link"),
    ("fifo", make_fifo, "fifo"),
    ("socket", make_socket, "socket"),
    ("setuid", make_mode("suid", 0o4755), "setuid"),
    ("setgid", make_mode("sgid", 0o2755), "setgid"),
    ("sticky", make_mode("sticky", 0o1777, directory=True), "sticky"),
    ("sticky file", make_mode("stickyfile", 0o1644), "sticky"),
    ("directory without owner rwx", make_mode("closed", 0o500, directory=True), "directory without owner rwx"),
    ("directory without owner write", make_mode("nowrite", 0o577, directory=True), "directory without owner rwx"),
]


@pytest.mark.parametrize("make, reason", [case[1:] for case in REFUSED_KINDS], ids=[c[0] for c in REFUSED_KINDS])
def test_scan_and_pack_refuse_kinds_that_do_not_travel(tmp_path, make, reason):
    base = tmp_path / "trees"
    write(base / "project" / "a.txt", b"alpha\n")
    (base / "home").mkdir()
    make(base / "project")
    with opened(base) as roots:
        with pytest.raises(tree.TreeError, match=reason):
            tree.scan(roots["project"], "project", CAPS)
        out = io.BytesIO()
        with pytest.raises(tree.TreeError, match=reason):
            tree.pack(out, roots, CAPS)
    assert out.getvalue() == b""


def test_scan_refuses_more_records_than_the_cap(tmp_path):
    for index in range(4):
        write(tmp_path / f"f{index}")
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(tree.TreeError, match="more records"):
            tree.scan(fd, "project", tree.Caps(bytes=100, records=3))
        write(tmp_path / "big", b"x" * 101)
        with pytest.raises(tree.TreeError, match="scratch cap"):
            tree.scan(fd, "project", tree.Caps(bytes=100))
    finally:
        os.close(fd)


def test_scan_refuses_a_sparse_file_larger_than_the_cap(tmp_path):
    with open(tmp_path / "sparse", "wb") as handle:
        handle.truncate(1 << 30)
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(tree.TreeError, match="scratch cap"):
            tree.scan(fd, "project", tree.Caps(bytes=512 * 1024 * 1024))
    finally:
        os.close(fd)


# --- pack options ---

def test_pack_only_sends_the_named_files_and_their_parents_and_skips_absent_ones(tmp_path):
    base = tmp_path / "trees"
    write(base / "project" / ".gitignore", b".venv/\n")
    write(base / "project" / "tests" / "requirements.txt", b"pyyaml\n")
    write(base / "project" / "tests" / "secret_source.py", b"CANARY-SOURCE\n")
    write(base / "project" / "src" / "module.py", b"CANARY-MODULE\n")
    write(base / "home" / "seed" / "bin" / "prepare-env", b"#!/bin/sh\n", 0o755)
    head = b"ref: refs/heads/main\n"
    extra = [(tree.Entry("project", ".git", "dir", 0o755, NOW, 0, "", "", True), b""),
             (tree.Entry("project", ".git/HEAD", "file", 0o644, NOW, len(head), sha(head), "", True), head)]
    with opened(base) as roots:
        out = io.BytesIO()
        sent = tree.pack(out, roots, CAPS, only={"project": [".gitignore", "tests/requirements.txt", "absent.txt"]},
                         extra=extra)
    assert sorted(path for root, path in sent if root == "project") == [
        ".git", ".git/HEAD", ".gitignore", "tests", "tests/requirements.txt"]
    assert ("home", "seed/bin/prepare-env") in sent
    assert b"CANARY" not in out.getvalue()
    with opened(tmp_path / "dest", create=True) as roots:
        out.seek(0)
        tree.unpack(out, roots, CAPS)
    assert (tmp_path / "dest" / "project" / ".git" / "HEAD").read_bytes() == head


def test_pack_only_refuses_a_linked_parent(tmp_path):
    base = tmp_path / "trees"
    write(base / "elsewhere" / "requirements.txt", b"CANARY\n")
    (base / "project").mkdir()
    (base / "home").mkdir()
    os.symlink("../elsewhere", base / "project" / "tests")
    with opened(base) as roots, pytest.raises(tree.TreeError, match="parent is not a directory"):
        tree.pack(io.BytesIO(), roots, CAPS, only={"project": ["tests/requirements.txt"]})


def test_pack_refuses_an_extra_record_that_collides_or_lies(tmp_path):
    base = tmp_path / "trees"
    write(base / "project" / "a.txt", b"alpha\n")
    (base / "home").mkdir()
    with opened(base) as roots:
        collide = [(tree.Entry("project", "a.txt", "file", 0o644, NOW, 1, sha(b"x"), "", True), b"x")]
        with pytest.raises(tree.TreeError, match="collides"):
            tree.pack(io.BytesIO(), roots, CAPS, extra=collide)
        lie = [(tree.Entry("project", "b.txt", "file", 0o644, NOW, 1, sha(b"x"), "", True), b"y")]
        with pytest.raises(tree.TreeError, match="does not match"):
            tree.pack(io.BytesIO(), roots, CAPS, extra=lie)


# --- the export ---

def test_delta_sends_bytes_only_for_new_or_changed_entries(tmp_path):
    def command(stage):
        write(stage / "project" / "a.txt", b"changed\n")
        os.chmod(stage / "project" / "f", 0o600)
        write(stage / "home" / "exit-code", b"0")
        write(stage / "project" / "new.txt", b"new\n")
        os.remove(stage / "project" / "d" / "x")

    plan, spool, sent = exchange(tmp_path, command)
    changed = {entry.path: offset >= 0 for entry, offset in plan.puts}
    assert changed["a.txt"] and changed["new.txt"] and changed["exit-code"]
    assert changed["f"] is False                     # a mode change carries no bytes
    assert [entry.path for entry in plan.deletions] == ["d/x"]
    assert ("project", "sub/b.txt") in {(entry.root, entry.path) for entry, _ in plan.unchanged}


# --- validation: nothing is written ---

def base_records():
    return [record("sub", type="dir", mode=0o755), record("a.txt", b"alpha\n"), record("sub/b.txt", b"bravo\n"),
            record("link", type="symlink", mode=0o777, target="a.txt"),
            record("exit-code", b"0", root="home")]


def with_record(*extra, drop=()):
    records = [item for item in base_records() if item[0]["path"] not in drop]
    return records + list(extra)


def test_the_base_export_is_valid():
    plan, _ = receive(stream(*base_records()))
    assert len(plan.puts) == 5


def bad(name, data, reason, caps=CAPS, sent=None):
    return pytest.param(data, reason, caps, sent, id=name)


SENT_A = {("project", "a.txt"): tree.Entry("project", "a.txt", "file", 0o644, NOW, 6, sha(b"alpha\n"), "", True)}
DUP_JSON = (b'{"root":"project","path":"z","type":"dir","mode":493,"mode":493,"mtime_ns":0,"size":0,'
            b'"sha256":"","target":"","data":true}')
SHORT = stream(record("short", b"0123456789"))[:-14]
INVALID = [
    bad("duplicate record", stream(*with_record(record("a.txt", b"alpha\n"))), "duplicate path"),
    bad("two spellings of the same bytes",
        stream(*with_record(record("\u00e9"), record("\udcc3\udca9"))), "spelling"),
    bad("duplicate JSON key", stream(*with_record(record("z", type="dir")), raw={5: DUP_JSON}),
        "duplicate JSON key"),
    bad("bool for an integer", stream(*with_record(record("z", mode=True))), "mode"),
    bad("bool for a size", stream(*with_record(record("z", type="dir", size=False))), "size"),
    bad("mtime_ns above int64", stream(*with_record(record("z", mtime_ns=1 << 63))), "mtime_ns"),
    bad("mtime_ns below int64", stream(*with_record(record("z", mtime_ns=-(1 << 63) - 1))), "mtime_ns"),
    bad("float mtime_ns", stream(*with_record(record("z", mtime_ns=1.5))), "mtime_ns"),
    bad("missing parent", stream(*with_record(record("nodir/x"))), "parent missing"),
    bad("child under a file", stream(*with_record(record("a.txt/x"))), "parent missing or not a directory"),
    bad("child under a symlink", stream(*with_record(record("link/x"))), "parent missing or not a directory"),
    bad("wrong sha256", stream(*with_record(record("z", b"zulu", digest=sha(b"other")))), "sha256"),
    bad("short data", SHORT, "stream ended"),
    bad("trailing data", stream(*base_records(), trailing=b"x"), "trailing"),
    bad("data longer than size", stream(*with_record(record("z", b"zulu", size=2))), "record larger|stream ended|JSON|keys"),
    bad("data false that differs from the sent manifest",
        stream(record("a.txt", b"other!", data=False)), "differs from the sent", sent=SENT_A),
    bad("data false for an entry never sent", stream(record("new.txt", b"x", data=False)), "differs from the sent"),
    bad("absolute path", stream(*with_record(record("/etc/passwd"))), "absolute"),
    bad("dot-dot path", stream(*with_record(record("../outside"))), "'..'"),
    bad("dot-dot inside a path", stream(*with_record(record("sub/../../outside"))), "'..'"),
    bad("dot path", stream(*with_record(record("./a"))), "'.'"),
    bad("empty component", stream(*with_record(record("sub//c"))), "empty"),
    bad("trailing slash", stream(*with_record(record("sub/"))), "empty"),
    bad("NUL in a path", stream(*with_record(record("a\0b"))), "NUL"),
    bad("NUL in a link target", stream(*with_record(record("l2", type="symlink", target="a\0b"))), "NUL"),
    bad("cap: records", stream(*base_records()), "more records", tree.Caps(bytes=1 << 20, records=4)),
    bad("cap: bytes", stream(*with_record(record("big", b"x" * 90))), "scratch cap", tree.Caps(bytes=100)),
    bad("cap: size field", stream(*with_record(record("big", type="dir", size=101))), "size", tree.Caps(bytes=100)),
    bad("cap: path bytes", stream(*with_record(record("p" * 40))), "longer than the cap",
        tree.Caps(bytes=1 << 20, path_bytes=32)),
    bad("cap: link target bytes", stream(*with_record(record("l2", type="symlink", target="t" * 40))),
        "longer than the cap", tree.Caps(bytes=1 << 20, path_bytes=32)),
    bad("cap: depth", stream(*with_record(record("sub/c", type="dir", mode=0o755), record("sub/c/d"))),
        "deeper", tree.Caps(bytes=1 << 20, depth=2)),
    bad("cap: record bytes", stream(*with_record(record("q" * 300))), "record larger",
        tree.Caps(bytes=1 << 20, record_bytes=256)),
    bad("unknown type", stream(*with_record(record("z", type="fifo"))), "type"),
    bad("mode above 0o777", stream(*with_record(record("z", mode=0o1777))), "mode"),
    bad("setuid mode", stream(*with_record(record("z", mode=0o4755))), "mode"),
    bad("negative mode", stream(*with_record(record("z", mode=-1))), "mode"),
    bad("directory without owner rwx", stream(*with_record(record("z", type="dir", mode=0o500))), "owner rwx"),
    bad("unknown root", stream(*with_record(record("z", root="etc"))), "root"),
    bad("extra key", stream(*with_record(record("z", inode=5))), "keys"),
    bad("missing key", stream(*with_record(({k: v for k, v in record("z")[0].items() if k != "target"}, b"")),
                              ), "keys"),
    bad("negative size", stream(*with_record(record("z", type="dir", size=-1))), "size"),
    bad("file with a link target", stream(*with_record(record("z", target="a.txt"))), "target"),
    bad("symlink without a target", stream(*with_record(record("z", type="symlink"))), "link target"),
    bad("directory with a hash", stream(*with_record(record("z", type="dir", digest="0" * 64))), "sha256"),
    bad("upper-case hash", stream(*with_record(record("z", b"q", digest=sha(b"q").upper()))), "sha256"),
    bad("not an object", struct.pack(">I", 2) + b"[]" + struct.pack(">I", 0), "keys"),
    bad("not UTF-8", struct.pack(">I", 2) + b"\xff\xfe" + struct.pack(">I", 0), "JSON"),
    bad("NaN", stream(*with_record(record("z")), raw={5: json.dumps(record("z", mode=0)[0]).replace(
        '"mode": 0', '"mode": NaN').encode()}), "constant"),
]


@pytest.mark.parametrize("data, reason, caps, sent", INVALID)
def test_validate_refuses_an_invalid_export_and_nothing_is_written(tmp_path, data, reason, caps, sent):
    build_client(tmp_path / "client")
    before = snapshot(tmp_path / "client")
    with pytest.raises(tree.TreeError, match=reason):
        plan, spool = receive(data, sent, caps)
        apply_to(tmp_path / "client", plan, spool)
    assert snapshot(tmp_path / "client") == before


def test_validate_refuses_record_data_beyond_the_json_total(monkeypatch):
    monkeypatch.setattr(tree, "JSON_TOTAL", 600)
    with pytest.raises(tree.TreeError, match="record data exceeds"):
        receive(stream(*base_records()))


@pytest.mark.parametrize("case", ["duplicate path", "wrong content hash", "path outside its root",
                                  "absolute path outside its root"])
def test_an_inconsistent_result_writes_nothing(tmp_path, case):
    """Scenario `An inconsistent result`: a duplicate path, a wrong hash or a path outside its root."""
    exported = {
        "duplicate path": with_record(record("a.txt", b"evil\n")),
        "wrong content hash": with_record(record("z", b"zulu", digest=sha(b"yankee"))),
        "path outside its root": with_record(record("../escape", b"evil\n")),
        "absolute path outside its root": with_record(record(str(tmp_path / "escape"), b"evil\n")),
    }[case]
    build_client(tmp_path / "client")
    before = snapshot(tmp_path)
    with pytest.raises(tree.TreeError):
        plan, spool = receive(stream(*exported))
        apply_to(tmp_path / "client", plan, spool)
    assert snapshot(tmp_path) == before
    assert not (tmp_path / "escape").exists()


def test_validate_asks_accept_for_every_change_and_deletion(tmp_path):
    asked = []

    def accept(entry):
        asked.append((entry.root, entry.path))
        return True

    def command(stage):
        write(stage / "project" / "a.txt", b"changed\n")
        os.remove(stage / "project" / "f")

    exchange(tmp_path, command, accept=accept)
    assert sorted(asked) == [("project", "a.txt"), ("project", "f")]


def test_validate_refuses_a_change_that_accept_rejects_and_nothing_is_written(tmp_path):
    def command(stage):
        write(stage / "project" / "outside-venv", b"x")
        write(stage / "home" / "exit-code", b"0")

    with pytest.raises(tree.TreeError, match="not accepted"):
        exchange(tmp_path, command, accept=lambda entry: entry.path.startswith(".venv/"))
    pristine = tmp_path / "pristine"
    build_client(pristine)
    assert snapshot(tmp_path / "client") == snapshot(pristine)


def test_unpack_refuses_data_false_records_and_an_existing_path(tmp_path):
    with opened(tmp_path / "a", create=True) as roots:
        with pytest.raises(tree.TreeError, match="data: false"):
            tree.unpack(io.BytesIO(stream(record("x", b"1", data=False))), roots, CAPS)
    with opened(tmp_path / "b", create=True) as roots:
        write(tmp_path / "b" / "project" / "x", b"old")
        with pytest.raises(tree.TreeError, match="already exists"):
            tree.unpack(io.BytesIO(stream(record("x", b"1"))), roots, CAPS)
    with opened(tmp_path / "c", create=True) as roots:
        with pytest.raises(tree.TreeError, match="parent missing"):
            tree.unpack(io.BytesIO(stream(record("sub/x", b"1"), record("sub", type="dir", mode=0o755))),
                        roots, CAPS)


# --- apply ---

def test_apply_makes_the_client_equal_to_the_stage_and_writes_the_marker(tmp_path):
    def command(stage):
        project = stage / "project"
        write(project / "a.txt", b"changed\n", 0o600)
        (project / "sub" / "b.txt").unlink()
        (project / "sub" / "deeper").mkdir()
        write(project / "sub" / "deeper" / "c", b"c", 0o755)
        os.utime(project / "sub", ns=(NOW + 5, NOW + 5))
        write(stage / "home" / "exit-code", b"0", 0o644, NOW + 9)

    plan, spool, _ = exchange(tmp_path, command)
    apply_to(tmp_path / "client", plan, spool)
    assert trees(tmp_path / "client") == trees(tmp_path / "stage")
    assert (tmp_path / "client" / "home" / "exit-code").read_bytes() == b"0"


def test_apply_replaces_a_directory_by_a_file_and_the_reverse(tmp_path):
    def command(stage):
        project = stage / "project"
        (project / "d" / "x").unlink()
        (project / "d").rmdir()
        write(project / "d", b"now a file\n")
        (project / "f").unlink()
        write(project / "f" / "y", b"now inside a directory\n")
        os.utime(project / "f", ns=(NOW + 1, NOW + 1))

    plan, spool, _ = exchange(tmp_path, command)
    apply_to(tmp_path / "client", plan, spool)
    assert trees(tmp_path / "client") == trees(tmp_path / "stage")
    assert (tmp_path / "client" / "project" / "d").read_bytes() == b"now a file\n"
    assert (tmp_path / "client" / "project" / "f" / "y").read_bytes() == b"now inside a directory\n"


def test_apply_keeps_an_unchanged_marker(tmp_path):
    plan, spool, _ = exchange(tmp_path, lambda stage: write(stage / "project" / "a.txt", b"changed\n"))
    apply_to(tmp_path / "client", plan, spool)
    assert (tmp_path / "client" / "home" / "exit-code").read_bytes() == b"1"
    assert trees(tmp_path / "client") == trees(tmp_path / "stage")


def test_apply_removes_an_old_marker_the_export_does_not_hold(tmp_path):
    plan, spool, _ = exchange(tmp_path, lambda stage: (stage / "home" / "exit-code").unlink())
    apply_to(tmp_path / "client", plan, spool)
    assert not (tmp_path / "client" / "home" / "exit-code").exists()


@pytest.mark.parametrize("occurrence", [1, 2], ids=["while walking to a child", "while setting directory times"])
def test_a_directory_swapped_for_a_symlink_during_apply_changes_nothing_outside(tmp_path, monkeypatch, occurrence):
    outside = tmp_path / "outside"
    write(outside / "b.txt", b"outside canary\n")
    before_outside = snapshot(outside)

    def command(stage):
        write(stage / "project" / "sub" / "b.txt", b"changed\n")
        write(stage / "home" / "exit-code", b"0")

    plan, spool, _ = exchange(tmp_path, command)
    project = tmp_path / "client" / "project"
    real_open = os.open
    fired = []

    def hooked_open(path, flags, *args, **kwargs):
        if path == "sub" and flags & os.O_DIRECTORY:
            fired.append(path)
            if len(fired) == occurrence:
                os.rename(project / "sub", project / "sub-moved")
                os.symlink(outside, project / "sub")
        return real_open(path, flags, *args, **kwargs)

    with opened(tmp_path / "client") as roots:
        monkeypatch.setattr(tree, "os", Hooked(open=hooked_open))
        with pytest.raises(tree.TreeError, match="without following links"):
            tree.apply(plan, spool, roots)
        monkeypatch.undo()
    assert len(fired) >= occurrence
    assert snapshot(outside) == before_outside
    assert not (tmp_path / "client" / "home" / "exit-code").exists()


def test_a_parent_swapped_for_a_symlink_before_a_rename_is_refused(tmp_path, monkeypatch):
    """The swap happens on the exact rename call: the file goes into the opened directory, never outside."""
    outside = tmp_path / "outside"
    outside.mkdir()

    def command(stage):
        write(stage / "project" / "sub" / "b.txt", b"changed\n")

    plan, spool, _ = exchange(tmp_path, command)
    project = tmp_path / "client" / "project"
    real_rename = os.rename
    fired = []

    def hooked_rename(src, dst, *args, **kwargs):
        if dst == "b.txt" and not fired:
            fired.append(dst)
            os.rename(project / "sub", project / "sub-moved")
            os.symlink(outside, project / "sub")
        return real_rename(src, dst, *args, **kwargs)

    with opened(tmp_path / "client") as roots:
        monkeypatch.setattr(tree, "os", Hooked(rename=hooked_rename))
        with contextlib.suppress(tree.TreeError):
            tree.apply(plan, spool, roots)
        monkeypatch.undo()
    assert fired
    assert list(outside.iterdir()) == []
    assert (project / "sub-moved" / "b.txt").read_bytes() == b"changed\n"


FAULTY = ("open", "mkdir", "rename", "unlink", "rmdir", "symlink", "fchmod", "utime", "write", "pread", "read",
          "stat", "fstat", "listdir", "readlink", "dup")


def faulty_command(stage):
    project = stage / "project"
    write(project / "a.txt", b"changed\n", 0o600)
    (project / "d" / "x").unlink()
    (project / "d").rmdir()
    write(project / "d", b"now a file\n")
    (project / "f").unlink()
    write(project / "f" / "y", b"inside\n")
    os.chmod(project / "sub" / "b.txt", 0o640)
    (project / "link").unlink()
    os.symlink("sub/b.txt", project / "link")
    (project / "newdir").mkdir()
    write(stage / "home" / "exit-code", b"0")


def run_with_fault(tmp_path, monkeypatch, fail_at):
    """Apply with an injected EIO at call number `fail_at` of FAULTY; return (raised, calls, marker unlink call)."""
    plan, spool, _ = exchange(tmp_path, faulty_command)
    counter = {"n": 0, "marker": None}

    def wrap(name):
        real = getattr(os, name)

        def call(*args, **kwargs):
            counter["n"] += 1
            if name == "unlink" and args and args[0] == "exit-code" and counter["marker"] is None:
                counter["marker"] = counter["n"]
            if counter["n"] == fail_at:
                raise OSError(errno.EIO, "injected")
            return real(*args, **kwargs)
        return call

    raised = None
    with opened(tmp_path / "client") as roots:
        monkeypatch.setattr(tree, "os", Hooked(**{name: wrap(name) for name in FAULTY}))
        try:
            tree.apply(plan, spool, roots)
        except Exception as error:  # noqa: BLE001 - any exception is a runner failure
            raised = error
        finally:
            monkeypatch.undo()
    return raised, counter["n"], counter["marker"]


def test_an_apply_that_fails_at_any_step_leaves_no_exit_code(tmp_path, monkeypatch):
    raised, calls, marker = run_with_fault(tmp_path / "clean", monkeypatch, fail_at=0)
    assert raised is None and calls > 40 and marker is not None
    for fail_at in range(1, calls + 1):
        work = tmp_path / f"fail{fail_at}"
        raised, _, _ = run_with_fault(work, monkeypatch, fail_at)
        assert raised is not None, fail_at
        if fail_at == marker:
            continue  # the removal of the old marker itself failed: test_a_failing_marker_removal_changes_nothing_else
        assert not (work / "client" / "home" / "exit-code").exists(), fail_at


def test_a_failing_marker_removal_changes_nothing_else(tmp_path, monkeypatch):
    raised, _, marker = run_with_fault(tmp_path / "clean", monkeypatch, fail_at=0)
    pristine = tmp_path / "pristine"
    build_client(pristine)
    raised, _, _ = run_with_fault(tmp_path / "fail", monkeypatch, fail_at=marker)
    assert isinstance(raised, OSError)
    assert snapshot(tmp_path / "fail" / "client") == snapshot(pristine)


def test_apply_refuses_a_marker_that_is_not_a_regular_file(tmp_path):
    def command(stage):
        (stage / "home" / "exit-code").unlink()
        os.symlink("/elsewhere", stage / "home" / "exit-code")

    plan, spool, _ = exchange(tmp_path, command)
    with pytest.raises(tree.TreeError, match="exit marker"):
        apply_to(tmp_path / "client", plan, spool)
    assert not os.path.lexists(tmp_path / "client" / "home" / "exit-code")


def test_apply_refuses_a_spool_changed_after_validation(tmp_path):
    plan, spool, _ = exchange(tmp_path, lambda stage: write(stage / "project" / "a.txt", b"changed\n"))
    offset = next(offset for entry, offset in plan.puts if entry.path == "a.txt")
    os.pwrite(spool.fileno(), b"X", offset)
    with pytest.raises(tree.TreeError, match="spool changed"):
        apply_to(tmp_path / "client", plan, spool)
    assert not (tmp_path / "client" / "home" / "exit-code").exists()


# --- the holder ---

class Script:
    """A read-only stream of byte strings; a callable in between runs when the reader reaches it."""

    def __init__(self, *parts):
        self.parts = list(parts)
        self.buffer = b""

    def read(self, size=-1):
        while not self.buffer and self.parts:
            part = self.parts.pop(0)
            if callable(part):
                part()
            else:
                self.buffer = part
        size = len(self.buffer) if size < 0 else size
        data, self.buffer = self.buffer[:size], self.buffer[size:]
        return data


def frame(kind, payload=b""):
    out = io.BytesIO()
    wire.send(out, kind, payload)
    return out.getvalue()


def import_frames(client, caps=CAPS):
    out = io.BytesIO()
    with opened(client) as roots:
        sent = tree.pack(wire.FrameWriter(out, wire.IMPORT_DATA), roots, caps)
    wire.send(out, wire.IMPORT_END)
    return out.getvalue(), sent


def run_holder(tmp_path, command, after=None):
    """Client tree -> holder.serve -> (frames after K as a stream, sent manifest, holder status)."""
    client, stage = tmp_path / "client", tmp_path / "stage"
    build_client(client)
    stage.mkdir()
    data, sent = import_frames(client)
    stdout = io.BytesIO()
    script = Script(data, lambda: command(stage), frame(wire.EXPORT_NOW) if after is None else after)
    status = holder.serve(stage, script, stdout, CAPS)
    stdout.seek(0)
    assert wire.recv(stdout) == (wire.READY, b"")
    return stdout, sent, status


def client_apply(tmp_path, stdout, sent):
    """The client side: spool, validate and apply the export, or return the refusal reason."""
    position = stdout.tell()
    first = wire.recv(stdout)
    if first is not None and first[0] == wire.EXPORT_REFUSED:
        return first[1].decode()
    stdout.seek(position)
    spool = tempfile.TemporaryFile()
    records = tree.spool(wire.FrameReader(stdout, wire.EXPORT_DATA, wire.EXPORT_END), spool, CAPS)
    assert wire.recv(stdout) is None
    plan = tree.validate(records, spool, sent, CAPS)
    apply_to(tmp_path / "client", plan, spool)
    return None


def changed_content(stage):
    write(stage / "project" / "a.txt", b"ALPHA\n")


def same_size_mtime_restored(stage):
    path = stage / "project" / "a.txt"
    info = os.stat(path)
    path.write_bytes(b"ALPHA\n")
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))


def mode_change(stage):
    os.chmod(stage / "project" / "a.txt", 0o755)


def deleted_input(stage):
    os.remove(stage / "project" / "a.txt")


def symlink_to_identical_bytes(stage):
    project = stage / "project"
    write(project / "a.copy", b"alpha\n")
    os.remove(project / "a.txt")
    os.symlink("a.copy", project / "a.txt")


def parent_swapped_for_symlink(stage):
    project = stage / "project"
    os.rename(project / "sub", project / "sub.real")
    os.symlink("sub.real", project / "sub")


def fifo(stage):
    os.mkfifo(stage / "project" / "pipe")


def hard_link_before(stage):
    os.link(stage / "project" / "a.txt", stage / "project" / "0-link")


def hard_link_after(stage):
    os.link(stage / "project" / "a.txt", stage / "project" / "z-link")


def unchanged(stage):
    pass


ROUND_TRIPS = [
    ("a deleted input", deleted_input, FileNotFoundError),
    ("changed content", changed_content, Blocked),
    ("a same-size edit with mtime restored", same_size_mtime_restored, Blocked),
    ("a mode change", mode_change, Blocked),
    ("a symlink to identical bytes", symlink_to_identical_bytes, Blocked),
    ("a parent directory swapped for a symlink", parent_swapped_for_symlink, Blocked),
    ("a fifo", fifo, "fifo"),
    ("a hard link sorting before the input", hard_link_before, "hard link"),
    ("a hard link sorting after the input", hard_link_after, "hard link"),
    ("an unchanged run", unchanged, None),
]


@pytest.mark.parametrize("command, outcome", [case[1:] for case in ROUND_TRIPS], ids=[c[0] for c in ROUND_TRIPS])
def test_round_trip_through_the_holder(tmp_path, command, outcome):
    """Scenario `A changed input is visible`: after apply, check_inputs sees every change to an input."""
    stdout, sent, status = run_holder(tmp_path, command)
    assert status == 0
    before = snapshot(tmp_path / "client")
    before_project, before_home = trees(tmp_path / "client")
    refused = client_apply(tmp_path, stdout, sent)
    project = tmp_path / "client" / "project"
    if isinstance(outcome, str):
        assert refused is not None and refused.startswith("export refused: ") and outcome in refused
        assert snapshot(tmp_path / "client") == before
        check_inputs(project, INPUTS)
    elif outcome is None:
        assert refused is None
        assert trees(tmp_path / "client") == (before_project, before_home)
        check_inputs(project, INPUTS)
    else:
        assert refused is None
        with pytest.raises(outcome) as caught:
            check_inputs(project, INPUTS)
        assert type(caught.value) is outcome
        assert snapshot(tmp_path / "client" / "project") == snapshot(tmp_path / "stage" / "project")


def test_holder_creates_the_three_stage_directories(tmp_path):
    run_holder(tmp_path, unchanged)
    assert sorted(path.name for path in (tmp_path / "stage").iterdir()) == ["home", "project", "tmp"]
    assert (tmp_path / "stage" / "home" / "exit-code").read_bytes() == b"1"


def test_holder_stops_without_export_on_abort_or_end_of_stream(tmp_path):
    stdout, _, status = run_holder(tmp_path / "abort", unchanged, after=frame(wire.ABORT))
    assert status == 1 and wire.recv(stdout) is None
    stdout, _, status = run_holder(tmp_path / "eof", unchanged, after=b"")
    assert status == 1 and wire.recv(stdout) is None


def test_holder_answers_an_unexpected_frame_with_a_failure(tmp_path):
    stdout, _, status = run_holder(tmp_path, unchanged, after=frame(wire.RESULT, b"{}"))
    assert status == 1
    assert wire.recv(stdout) == (wire.FAILURE, b"holder: unexpected frame")


def test_holder_refuses_a_bad_import_with_one_failure_line(tmp_path):
    stage = tmp_path / "stage"
    stage.mkdir()
    bad_import = frame(wire.IMPORT_DATA, stream(record("../escape", b"x\n"))) + frame(wire.IMPORT_END)
    stdout = io.BytesIO()
    assert holder.serve(stage, Script(bad_import), stdout, CAPS) == 1
    stdout.seek(0)
    kind, payload = wire.recv(stdout)
    assert kind == wire.FAILURE and payload.startswith(b"import refused: ")
    assert not (tmp_path / "escape").exists()


def test_holder_refusal_reason_is_one_printable_line_of_at_most_200_bytes(tmp_path):
    def evil_fifo(stage):
        os.mkfifo(stage / "project" / ("\x1b[31m\n" + "x" * 200))

    stdout, _, status = run_holder(tmp_path, evil_fifo)
    kind, payload = wire.recv(stdout)
    assert status == 0 and kind == wire.EXPORT_REFUSED
    assert len(payload) <= 200 and all(0x20 <= byte <= 0x7e for byte in payload)
    assert payload.startswith(b"export refused: fifo in project")
    assert wire.recv(stdout) is None


def test_reason_line_cuts_and_replaces():
    assert holder.reason_line("a\nb\x00c\u00e9" + "z" * 300) == b"a b c zzz" + b"z" * 191


@pytest.mark.parametrize("args", [[], ["abc"], ["0"], ["012"], ["\u00b2"], ["1", "2"], ["-5"]])
def test_holder_main_refuses_a_bad_argument(args, capsysbinary):
    assert holder.main(args) == 2
    out = io.BytesIO(capsysbinary.readouterr().out)
    assert wire.recv(out)[0] == wire.FAILURE


def test_holder_main_serves_slash_stage_with_the_scratch_cap(monkeypatch):
    seen = {}

    def fake_serve(stage, stdin, stdout, caps):
        seen.update(stage=stage, caps=caps)
        return 0

    monkeypatch.setattr(holder, "serve", fake_serve)
    assert holder.main(["536870912"]) == 0
    assert seen == {"stage": Path("/stage"), "caps": tree.Caps(bytes=536870912)}


# --- review follow-ups: marker metadata, nested JSON, races in the scan, the unreadable-file fallback ---

def test_apply_rewrites_a_marker_whose_bytes_are_the_same_but_mode_and_time_changed(tmp_path):
    def command(stage):
        marker = stage / "home" / "exit-code"
        marker.chmod(0o600)
        os.utime(marker, ns=(NOW + 42, NOW + 42))

    plan, spool, _ = exchange(tmp_path, command)
    assert [(entry.path, offset) for entry, offset in plan.puts] == [("exit-code", -1)]
    apply_to(tmp_path / "client", plan, spool)
    marker = tmp_path / "client" / "home" / "exit-code"
    assert marker.read_bytes() == b"1"
    assert stat.S_IMODE(marker.stat().st_mode) == 0o600 and marker.stat().st_mtime_ns == NOW + 42
    assert trees(tmp_path / "client") == trees(tmp_path / "stage")


def test_deeply_nested_json_is_a_tree_error():
    nested = b"[" * 16000
    data = struct.pack(">I", len(nested)) + nested + struct.pack(">I", 0)
    with pytest.raises(tree.TreeError, match="not valid JSON"):
        receive(data)


def test_holder_answers_deeply_nested_json_with_a_failure_line(tmp_path):
    stage = tmp_path / "stage"
    stage.mkdir()
    nested = b"[" * 16000
    bad_import = frame(wire.IMPORT_DATA, struct.pack(">I", len(nested)) + nested + struct.pack(">I", 0)) \
        + frame(wire.IMPORT_END)
    stdout = io.BytesIO()
    assert holder.serve(stage, Script(bad_import), stdout, CAPS) == 1
    stdout.seek(0)
    assert wire.recv(stdout) == (wire.FAILURE, b"import refused: record is not valid JSON")


def swap_file_for_other_file(path):
    write(path.with_name("replacement"), b"alpha\n")
    os.rename(path.with_name("replacement"), path)


def swap_file_for_fifo(path):
    path.unlink()
    os.mkfifo(path)


def swap_file_for_symlink(path):
    path.unlink()
    os.symlink("/etc/hostname", path)


SCAN_RACES = [
    ("file replaced by another file", swap_file_for_other_file, "replaced while scanning"),
    ("file replaced by a fifo", swap_file_for_fifo, "replaced while scanning"),
    ("file replaced by a symlink", swap_file_for_symlink, "cannot read file"),
]


@pytest.mark.parametrize("swap, reason", [case[1:] for case in SCAN_RACES], ids=[c[0] for c in SCAN_RACES])
def test_holder_scan_refuses_a_file_swapped_between_lstat_and_open(tmp_path, monkeypatch, swap, reason):
    real_open = os.open
    fired = []

    def hooked_open(path, flags, *args, **kwargs):
        if path == "a.txt" and flags == tree._READ_FLAGS and not fired:
            fired.append(path)
            swap(tmp_path / "stage" / "project" / "a.txt")
        return real_open(path, flags, *args, **kwargs)

    def command(stage):
        monkeypatch.setattr(tree, "os", Hooked(open=hooked_open))

    stdout, _, status = run_holder(tmp_path, command)
    monkeypatch.undo()
    assert fired
    kind, payload = wire.recv(stdout)
    assert status == 0 and kind == wire.EXPORT_REFUSED and reason in payload.decode()
    assert wire.recv(stdout) is None


def test_holder_scan_refuses_a_directory_swapped_before_its_descriptor_is_compared(tmp_path, monkeypatch):
    real_open = os.open
    fired = []

    def hooked_open(path, flags, *args, **kwargs):
        if path == "sub" and flags & os.O_DIRECTORY and not fired:
            fired.append(path)
            project = tmp_path / "stage" / "project"
            os.rename(project / "sub", project / "sub-old")
            (project / "sub").mkdir()
        return real_open(path, flags, *args, **kwargs)

    stdout, _, status = run_holder(tmp_path, lambda stage: monkeypatch.setattr(tree, "os", Hooked(open=hooked_open)))
    monkeypatch.undo()
    assert fired
    kind, payload = wire.recv(stdout)
    assert kind == wire.EXPORT_REFUSED and b"directory replaced while scanning" in payload


def changed_while_sent(tmp_path, monkeypatch, big):
    real_open = os.open
    opens = []

    def hooked_open(path, flags, *args, **kwargs):
        if path == "a.txt" and flags == tree._READ_FLAGS:
            opens.append(path)
            if len(opens) == 2:  # the scan read it once; this is the send
                (tmp_path / "stage" / "project" / "a.txt").write_bytes(b"ALPHA\n")
        return real_open(path, flags, *args, **kwargs)

    def command(stage):
        write(stage / "project" / "a.txt", b"other\n")  # changed, so its bytes are sent
        if big:
            write(stage / "project" / "0-big", b"b" * (2 * tree.CHUNK))  # sorts first and fills the send buffer
        monkeypatch.setattr(tree, "os", Hooked(open=hooked_open))

    stdout, _, status = run_holder(tmp_path, command)
    monkeypatch.undo()
    assert len(opens) == 2
    frames = []
    while (item := wire.recv(stdout)) is not None:
        frames.append(item)
    return status, frames


def test_a_file_changed_after_export_bytes_went_out_is_a_failure_not_a_refusal(tmp_path, monkeypatch):
    status, frames = changed_while_sent(tmp_path, monkeypatch, big=True)
    assert status == 1
    assert frames[-1] == (wire.FAILURE, b"export failed: file changed while sending in project: 'a.txt'")
    assert frames[:-1] and {kind for kind, _ in frames[:-1]} == {wire.EXPORT_DATA}


def test_a_file_changed_before_any_export_byte_went_out_is_a_refusal(tmp_path, monkeypatch):
    status, frames = changed_while_sent(tmp_path, monkeypatch, big=False)
    assert status == 0
    assert frames == [(wire.EXPORT_REFUSED, b"export refused: file changed while sending in project: 'a.txt'")]


def deny_first_read_open(monkeypatch, name):
    """Make the first plain read open of `name` fail as it does for an owner without read permission."""
    real_open, real_chmod = os.open, os.chmod
    events = []

    def hooked_open(path, flags, *args, **kwargs):
        if path == name and flags == tree._READ_FLAGS and "denied" not in events:
            events.append("denied")
            raise PermissionError(errno.EACCES, "denied")
        return real_open(path, flags, *args, **kwargs)

    def hooked_chmod(path, mode, *args, **kwargs):
        events.append(("chmod", str(path).startswith("/proc/self/fd/"), mode))
        return real_chmod(path, mode, *args, **kwargs)

    monkeypatch.setattr(tree, "os", Hooked(open=hooked_open, chmod=hooked_chmod))
    return events


def test_an_owner_unreadable_file_is_read_through_its_descriptor_and_its_mode_restored(tmp_path, monkeypatch):
    write(tmp_path / "locked", b"secret bytes", 0o200)
    events = deny_first_read_open(monkeypatch, "locked")
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        entries = tree.scan(fd, "project", CAPS)
    finally:
        os.close(fd)
        monkeypatch.undo()
    assert events == ["denied", ("chmod", True, 0o600), ("chmod", True, 0o200)]
    assert entries[0].sha256 == sha(b"secret bytes") and entries[0].mode == 0o200
    assert stat.S_IMODE(os.stat(tmp_path / "locked").st_mode) == 0o200
    assert os.stat(tmp_path / "locked").st_mtime_ns == NOW


def test_the_unreadable_fallback_refuses_a_symlink_and_a_file_of_another_owner(tmp_path, monkeypatch):
    write(tmp_path / "file", b"x", 0o200)
    os.symlink("file", tmp_path / "link")
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        events = deny_first_read_open(monkeypatch, "link")
        with pytest.raises(tree.TreeError, match="cannot read file"):
            tree._open_file(fd, "link", "project", "link")
        monkeypatch.undo()
        assert events == ["denied"]  # refused before any mode was touched
        events = deny_first_read_open(monkeypatch, "file")
        monkeypatch.setattr(tree.os, "geteuid", lambda: os.geteuid() + 1, raising=False)
        with pytest.raises(tree.TreeError, match="cannot read file"):
            tree._open_file(fd, "file", "project", "file")
        monkeypatch.undo()
    finally:
        os.close(fd)
    assert not any(isinstance(event, tuple) for event in events)  # no mode was touched
    assert stat.S_IMODE(os.stat(tmp_path / "file").st_mode) == 0o200
