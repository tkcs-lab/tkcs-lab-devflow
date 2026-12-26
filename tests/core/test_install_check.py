"""Engine tests of `tld.install.state`: check and remove (the apply fixtures come from test_install_tree)."""
import builtins
import io
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import ROOT
from test_install_tree import (  # noqa: F401  (target is a fixture)
    AGENT, NOTES, OTHER, SKILL, TMP, UP1, UP2, V1, V2, COMMAND,
    _counting, fresh_upgrade, journal_state, snap, target, write_journal,
)
from tld.install import assets, lock, meta, state, tree

LOOKALIKES = {
    "agents/.tld-tmp-1": b"x",
    "agents/notes.tld-tmp": b"y",
    "agents/tkcs-x.md": b"z",
    "commands/helper.md": b"c",
}


def install(t, files=V1, version="1.0.0"):
    tree.apply(t, files, version)


def full_snap(t):
    out = {}
    for p in sorted(Path(t).rglob("*")):
        st = p.lstat()
        data = p.read_bytes() if stat.S_ISREG(st.st_mode) else None
        out[p.relative_to(t).as_posix()] = (data, stat.S_IMODE(st.st_mode), st.st_mtime_ns)
    return out


def test_install_check_reports_problems(target):
    install(target)
    assert state.check(target).problems == []
    (target / NOTES).unlink()
    (target / AGENT).write_bytes(b"edited\n")
    (target / "agents/tld-x.md").write_bytes(b"x")
    (target / "agent").mkdir()
    (target / "agent/tld-z.md").write_bytes(b"z")
    res = state.check(target)
    assert res.problems == [
        (AGENT, "modified"),
        (NOTES, "missing"),
        ("agent/tld-z.md", "unlisted"),
        ("agents/tld-x.md", "unlisted"),
    ]
    assert res.manifest["version"] == "1.0.0" and res.journal is None


def test_install_check_reports_modified_implementer(tmp_path):
    t = tmp_path / "t"
    t.mkdir()
    tree.apply(t, assets.build(), "1.0.0")
    assert state.check(t).problems == []
    path = t / "agents/tld-implementer.md"
    path.write_text(path.read_text().replace("effect: allow", "effect: deny", 1))
    assert ("agents/tld-implementer.md", "modified") in state.check(t).problems


def test_install_check_leftover_and_unreadable(target):
    install(target)
    write_journal(target, journal_state(V1, "1.0.0"), journal_state(V2, "2.0.0"))
    (target / "commands").mkdir()
    (target / (COMMAND + TMP)).write_bytes(b"half")
    (target / (AGENT + ".other" + TMP)).write_bytes(b"x")
    assert state.check(target).problems == [
        (assets.PENDING, "pending"),
        (AGENT + ".other" + TMP, "unlisted"),
        (COMMAND + TMP, "leftover"),
    ]
    (target / assets.PENDING).unlink()
    (target / assets.MANIFEST).write_text("{not json")
    res = state.check(target)
    assert res.manifest is None
    assert res.problems[0] == (assets.MANIFEST, "unreadable")
    assert {p for p, label in res.problems[1:]} >= {SKILL, AGENT} and {l for _, l in res.problems[1:]} == {"unlisted"}


def test_install_check_interrupted_apply_is_visible(tmp_path, monkeypatch):
    for i in range(1, 8):
        t = fresh_upgrade(tmp_path, f"t{i}")
        assert state.check(t).problems == []
        _counting(monkeypatch, fail_at=i)
        with pytest.raises(OSError):
            tree.apply(t, UP2, "2.0.0")
        monkeypatch.undo()
        res = state.check(t)
        assert (assets.PENDING, "pending") in res.problems, i
        assert res.problems
        tree.apply(t, UP2, "2.0.0")
        assert state.check(t).problems == []


@pytest.mark.slow
def test_install_check_never_healthy_while_locked_or_pending(target):
    install(target)
    (target / assets.LOCK).write_text(json.dumps({"pid": 1, "host": "h", "since": "2026-01-01T00:00:00Z"}))
    assert state.check(target).problems == [(assets.LOCK, "locked")]
    (target / assets.LOCK).write_text("garbage")
    assert (assets.LOCK, "locked") in state.check(target).problems
    (target / assets.LOCK).unlink()
    write_journal(target, journal_state(V2, "2.0.0"), journal_state(V2, "2.0.0"))
    problems = state.check(target).problems
    assert (assets.PENDING, "pending") in problems and (assets.PENDING, "unreadable") in problems
    (target / assets.PENDING).unlink()
    (target / assets.MANIFEST).unlink()
    for f in V1:
        (target / f).unlink()
    write_journal(target, None, journal_state(V1, "1.0.0"))
    res = state.check(target)
    assert res.manifest is None and res.problems == [(assets.PENDING, "pending")]


def test_install_check_rereads_journal(target, monkeypatch):
    install(target)
    real = meta.load_manifest

    def sneaky(t):
        out = real(t)
        write_journal(Path(t), journal_state(V1, "1.0.0"), journal_state(V2, "2.0.0"))
        return out

    monkeypatch.setattr(meta, "load_manifest", sneaky)
    res = state.check(target)
    assert (assets.PENDING, "pending") in res.problems
    assert res.journal is not None and res.journal["to"]["version"] == "2.0.0"


def test_install_check_writes_nothing(target, monkeypatch):
    install(target)
    (target / NOTES).unlink()
    (target / "agents/tld-x.md").write_bytes(b"x")
    before = full_snap(target)
    expected = state.check(target).problems

    def boom(*a, **k):
        raise AssertionError("check wrote")

    real_open, real_os_open = builtins.open, os.open

    def guarded_open(file, mode="r", *a, **k):
        if any(c in str(mode) for c in "wax+"):
            boom()
        return real_open(file, mode, *a, **k)

    def guarded_os_open(path, flags, *a, **k):
        if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
            boom()
        return real_os_open(path, flags, *a, **k)

    with monkeypatch.context() as m:
        for name in ("replace", "rename", "unlink", "mkdir", "rmdir", "chmod"):
            m.setattr(os, name, boom)
        m.setattr(os, "open", guarded_os_open)
        m.setattr(builtins, "open", guarded_open)
        m.setattr(io, "open", guarded_open)
        assert state.check(target).problems == expected
    assert expected and full_snap(target) == before


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores read-only modes")
def test_install_check_read_only_mount(target):
    install(target)
    (target / NOTES).unlink()
    expected = state.check(target).problems
    paths = sorted(Path(target).rglob("*"), reverse=True)
    try:
        for p in paths + [target]:
            p.chmod(0o555 if p.is_dir() else 0o444)
        assert state.check(target).problems == expected == [(NOTES, "missing")]
    finally:
        for p in [target] + sorted(Path(target).rglob("*")):
            p.chmod(0o755 if p.is_dir() else 0o644)


NOBODY = 65534


def unprivileged_tree(tmp_path_factory_dir):
    """A world-traversable folder owned by an unprivileged user, for a child that has dropped root."""
    import tempfile

    base = Path(tempfile.mkdtemp(prefix="tld-ro-"))
    base.chmod(0o755)
    return base


def run_unprivileged(code: str, *args: str, uid: int = NOBODY):
    """Run `python -c code args` as an unprivileged uid; only possible (and only needed) when the suite runs as root."""
    def drop():
        os.setgroups([])
        os.setgid(uid)
        os.setuid(uid)

    env = {"PATH": os.environ["PATH"], "PYTHONDONTWRITEBYTECODE": "1"}
    code = f"import sys; sys.path.insert(0, {str(ROOT / 'src')!r}); " + code
    return subprocess.run(
        [sys.executable, "-I", "-c", code, *args], capture_output=True, text=True, timeout=60, env=env, preexec_fn=drop
    )


@pytest.mark.skipif(os.geteuid() != 0, reason="only root can drop to an unprivileged uid; other runs use the plain test")
def test_install_check_read_only_mount_as_unprivileged_uid(target):
    install(target)
    (target / NOTES).unlink()
    expected = state.check(target).problems
    base = unprivileged_tree(None)
    try:
        t = base / "cfg"
        shutil.copytree(target, t, symlinks=True)
        for p in [base, t, *t.rglob("*")]:
            os.chown(p, NOBODY, NOBODY, follow_symlinks=False)
        for p in sorted(t.rglob("*"), reverse=True) + [t]:
            p.chmod(0o555 if p.is_dir() else 0o444)
        code = "import sys; from tld.install import state; print(state.check(sys.argv[1]).problems)"
        done = run_unprivileged(code, str(t))
        assert done.returncode == 0, done.stderr
        assert done.stdout.strip() == str(expected) == str([(NOTES, "missing")])
        denied = run_unprivileged("import os,sys; open(os.path.join(sys.argv[1], 'x'), 'w')", str(t))
        assert denied.returncode != 0 and "PermissionError" in denied.stderr, "the mount really is read-only"
    finally:
        shutil.rmtree(base, ignore_errors=True)


CODER = 10001  # the OpenCode container's `coder` uid and gid


@pytest.mark.skipif(os.geteuid() != 0, reason="only root can drop to an unprivileged uid; other runs use the plain test")
def test_install_check_admin_owned_tree_as_coder_uid(target):
    """An administrator-owned tree (here root) passes check as uid 10001; apply and remove still refuse and write nothing."""
    install(target, assets.build(), tld_version())
    base = unprivileged_tree(None)
    try:
        t = base / "cfg"
        shutil.copytree(target, t, symlinks=True)
        for p in [t, *t.rglob("*")]:
            os.chown(p, 0, 0, follow_symlinks=False)
        cli = "import sys; from tld.cli import main; sys.exit(main(['install','opencode',*sys.argv[1:]]))"
        before = full_snap(t)
        for strict in ([], ["--strict"]):
            done = run_unprivileged(cli, "check", "--target", str(t), *strict, uid=CODER)
            assert (done.returncode, done.stderr) == (0, ""), done.stdout
            assert "problem" not in done.stdout and "ok: tld-assets" in done.stdout
        for command in ("apply", "remove"):
            done = run_unprivileged(cli, command, "--target", str(t), uid=CODER)
            assert done.returncode == 1 and "target is not writable" in done.stderr, done.stderr
        assert full_snap(t) == before
        os.chown(t, CODER, CODER)  # the root is the writer's own; the folders below still belong to the administrator
        before = full_snap(t)
        for command in ("apply", "remove"):
            done = run_unprivileged(cli, command, "--target", str(t), uid=CODER)
            assert done.returncode == 1, done.stderr
            assert "refused: agents: not owned by the running user or writable by others" in done.stderr
        assert full_snap(t) == before
        done = run_unprivileged(cli, "check", "--target", str(t), "--strict", uid=CODER)
        assert done.returncode == 0, done.stdout
    finally:
        shutil.rmtree(base, ignore_errors=True)


def tld_version():
    import tld

    return tld.__version__


def test_install_remove_keeps_unrelated(target):
    for rel, data in LOOKALIKES.items():
        (target / rel).parent.mkdir(parents=True, exist_ok=True)
        (target / rel).write_bytes(data)
    (target / "skills/tld-empty").mkdir()
    before = snap(target)
    install(target)
    res = state.remove(target)
    assert sorted(res.removed) == sorted(V1) and res.kept == [] and res.left_in_place == []
    assert not (target / assets.MANIFEST).exists() and not (target / assets.LOCK).exists()
    assert snap(target) == before


def test_install_remove_keeps_modified(target):
    install(target)
    (target / AGENT).write_bytes(b"mine\n")
    res = state.remove(target)
    assert res.kept == [AGENT] and sorted(res.removed) == sorted([NOTES, SKILL])
    manifest = meta.load_manifest(target)
    assert manifest["files"] == {AGENT: assets.hashes(V1)[AGENT]} and manifest["version"] == "1.0.0"
    assert (target / AGENT).read_bytes() == b"mine\n" and not (target / SKILL).exists()
    (target / AGENT).write_bytes(V1[AGENT])
    res = state.remove(target)
    assert res.removed == [AGENT] and res.kept == []
    assert not (target / assets.MANIFEST).exists() and not (target / AGENT).exists()


def test_install_remove_leaves_unlisted_entries(target):
    install(target)
    (target / "agents/tld-x.md").write_bytes(b"x")
    (target / "skills/tld-old").mkdir()
    (target / "skills/tld-old/notes.txt").write_bytes(b"n")
    res = state.remove(target)
    assert res.left_in_place == ["agents/tld-x.md", "skills/tld-old/notes.txt"] and res.kept == []
    assert (target / "agents/tld-x.md").exists() and (target / "skills/tld-old/notes.txt").exists()
    assert not (target / assets.MANIFEST).exists()


def test_install_remove_refuses_while_pending(target):
    d12 = journal_state(V1, "1.0.0")["digest"][:12]
    text = f"pending apply of 1.0.0 ({d12}): finish it with that same version of apply; remove cannot run"
    write_journal(target, None, journal_state(V1, "1.0.0"))
    before = snap(target)
    with pytest.raises(tree.Refused) as e:
        state.remove(target)
    assert e.value.problems == [(assets.PENDING, text)] and "another" not in text
    assert snap(target) == before
    (target / assets.PENDING).unlink()
    install(target)
    write_journal(target, journal_state(V1, "1.0.0"), journal_state(V2, "2.0.0"))
    d12 = journal_state(V2, "2.0.0")["digest"][:12]
    with pytest.raises(tree.Refused) as e:
        state.remove(target)
    assert e.value.problems == [
        (assets.PENDING, f"pending apply of 2.0.0 ({d12}): finish it with that same version of apply; remove cannot run")
    ]
    assert (target / AGENT).exists()


def test_install_remove_parent_symlink_refused_before_deleting(target, tmp_path):
    install(target)
    out = tmp_path / "out"
    (target / "skills/tld-a").rename(out)
    os.symlink(out, target / "skills/tld-a")
    with pytest.raises(tree.Refused) as e:
        state.remove(target)
    assert ("skills/tld-a", "symbolic link") in e.value.problems
    assert (target / AGENT).exists() and (out / "SKILL.md").exists() and (out / "notes.md").exists()
    assert (target / assets.MANIFEST).exists()


def test_install_remove_rejects_bad_metadata(target):
    install(target)
    good = json.loads((target / assets.MANIFEST).read_text())
    bad_listing = dict(good, files={**good["files"], "opencode.json": "0" * 64})
    bad_digest = dict(good, digest="f" * 64)
    cases = [
        (assets.MANIFEST, bad_listing, None),
        (assets.MANIFEST, bad_digest, None),
        (assets.PENDING, good, "journal"),
    ]
    for name, content, kind in cases:
        install_dir = target
        if kind == "journal":
            write_journal(install_dir, journal_state(V2, "2.0.0"), journal_state(V2, "2.0.0"))
            # a valid journal that does not match the installed manifest
        else:
            (install_dir / assets.MANIFEST).write_text(json.dumps(content))
        before = snap(target)
        with pytest.raises(tree.Refused) as e:
            state.remove(target)
        [(path, reason)] = e.value.problems
        assert path == name and reason.startswith("unreadable: "), reason
        assert snap(target) == before
        if kind == "journal":
            (target / assets.PENDING).unlink()
        (target / assets.MANIFEST).write_text(json.dumps(good))


KILL = """
import os, sys
from tld.install import tree, state
real, n = tree._unlink, [0]
def hook(p):
    n[0] += 1
    if n[0] == 2:
        os._exit(9)
    real(p)
tree._unlink = hook
state.remove(sys.argv[1])
"""


def test_install_remove_interrupted(target, tmp_path):
    install(target)
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    assert subprocess.run([sys.executable, "-c", KILL, str(target)], env=env, timeout=30).returncode == 9
    assert (target / assets.LOCK).exists() and (target / assets.MANIFEST).exists()
    assert len([f for f in V1 if (target / f).exists()]) == 2
    with pytest.raises(lock.Locked, match="stale lock"):
        state.remove(target)
    res = state.remove(target, break_lock=True)
    assert sorted(res.removed) == sorted(V1) and res.kept == []
    assert not (target / assets.MANIFEST).exists() and not (target / assets.LOCK).exists()
    assert not list(target.rglob("tld-*"))
    assert res.left_in_place == []
    with pytest.raises(tree.TargetError, match="not installed"):
        state.remove(target)


def test_install_remove_refusal_after_deletions_is_marked_partial(target, monkeypatch):
    install(target)
    (target / AGENT).write_bytes(b"mine\n")
    (target / (assets.MANIFEST + TMP)).unlink(missing_ok=True)

    def taken(*a):
        raise FileExistsError

    monkeypatch.setattr(tree, "write_atomic", taken)
    with pytest.raises(tree.Refused) as e:
        state.remove(target)
    assert e.value.partial is True and not (target / SKILL).exists()


def test_install_remove_refusal_before_any_change_is_not_partial(target):
    install(target)
    (target / (assets.MANIFEST + TMP)).mkdir()
    with pytest.raises(tree.Refused) as e:
        state.remove(target)
    assert e.value.partial is False and (target / SKILL).exists()


def test_install_check_reports_unsafe_parent_folder(target, monkeypatch):
    install(target)
    label = "folder writable by group or others"
    (target / "agents").chmod(0o775)
    before = snap(target)
    assert state.check(target).problems == [("agents", label)]
    assert snap(target) == before
    (target / "agents").chmod(0o755)
    assert state.check(target).problems == []
    # Intended change (fix-2 item 1): check is a reader and no longer requires the folders to be owned by the
    # running user; apply and remove (writers) still refuse such a folder.
    monkeypatch.setattr(os, "geteuid", lambda: os.stat(target).st_uid + 1)
    assert state.check(target).problems == []
    monkeypatch.setattr(tree, "_owned", lambda p: True)  # the root passes; the folders below belong to "someone else"
    writer = "not owned by the running user or writable by others"
    with pytest.raises(tree.Refused) as e:
        tree.apply(target, V2, "2.0.0")
    assert ("agents", writer) in e.value.problems
    with pytest.raises(tree.Refused) as e:
        state.remove(target)
    assert ("agents", writer) in e.value.problems
    assert snap(target) == before


def test_install_check_reader_ignores_owner_writer_still_refuses(target, capsys, monkeypatch):
    """Runs everywhere: an owner other than the running user is fine for check, never for apply or remove."""
    from tld.cli import main

    install(target, assets.build(), tld_version())
    before = full_snap(target)
    monkeypatch.setattr(os, "geteuid", lambda: os.stat(target).st_uid + 1)
    assert tree.parent_problem(target, "agents/tld-x.md", {}, reader=True) is None
    assert tree.parent_problem(target, "agents/tld-x.md", {}) == ("agents", tree.UNSAFE_DIR)
    for strict in ([], ["--strict"]):
        assert main(["install", "opencode", "check", "--target", str(target), *strict]) == 0
        assert "problem" not in capsys.readouterr().out
    monkeypatch.setattr(tree, "_owned", lambda p: True)
    assert main(["install", "opencode", "remove", "--target", str(target)]) == 1
    assert "refused: agents: not owned by the running user or writable by others" in capsys.readouterr().err
    assert full_snap(target) == before


def test_install_modules_share_helpers_through_public_names():
    import re

    src = ROOT / "src" / "tld" / "install"
    for name in ("state.py", "opencode.py"):
        assert not re.search(r"\b(tree|lock|meta)\._\w+", (src / name).read_text()), name
    for name in ("tree.py", "lock.py", "meta.py"):
        text = (src / name).read_text()
        assert "_CREATE" not in text and "def _state" not in text, name
    assert all(callable(getattr(tree, n)) for n in ("current", "sweep", "drop_temp", "ancestors", "safe", "parent_problem", "remove_file"))


@pytest.mark.parametrize("kind", ["hard link", "mode 0666", "mode 0755", "other owner", "oversize"])
def test_install_remove_preserves_a_foreign_manifest_temp(target, monkeypatch, kind):
    from test_install_tree import make_foreign

    install(target)
    tmp = assets.MANIFEST + TMP
    make_foreign(target / tmp, kind, monkeypatch)
    content = (target / tmp).read_bytes()
    before = full_snap(target)
    with pytest.raises(tree.Refused) as e:
        state.remove(target)
    assert e.value.problems == [(tmp, tree.FOREIGN_TEMP)] and e.value.partial is False
    assert full_snap(target) == before and (target / tmp).read_bytes() == content


def test_install_remove_cleans_its_own_leftover_manifest_temp(target):
    from test_install_tree import make_leftover

    install(target)
    make_leftover(target / (assets.MANIFEST + TMP))
    res = state.remove(target)
    assert sorted(res.removed) == sorted(V1) and not res.kept
    assert not (target / (assets.MANIFEST + TMP)).exists() and not (target / assets.MANIFEST).exists()
