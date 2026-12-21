import json
import os
import shutil
import stat
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from conftest import ROOT
from tld.install import assets, lock, meta, tree

SKILL = "skills/tld-a/SKILL.md"
NOTES = "skills/tld-a/notes.md"
AGENT = "agents/tld-architect.md"
OLD_SKILL_B = "skills/tld-b/SKILL.md"
COMMAND = "commands/tld-run.md"
TMP = assets.TEMP_SUFFIX

V1 = {SKILL: b"skill 1\n", NOTES: b"notes 1\n", AGENT: b"agent 1\n"}
V2 = {SKILL: b"skill 2\n", AGENT: b"agent 2\n", COMMAND: b"run 2\n"}
UP1 = {**V1, OLD_SKILL_B: b"b 1\n"}
UP2 = V2
OTHER = {
    "opencode.json": (b'{"a": 1}\n', 0o640),
    "AGENTS.md": (b"# agents\n", 0o644),
    "agents/tkcs-review.md": (b"review\n", 0o600),
    "skills/tkcs-orchestrate/SKILL.md": (b"orch\n", 0o644),
    "scripts/telemetry/x.sh": (b"#!/bin/sh\n", 0o755),
}


@pytest.fixture
def target(tmp_path):
    t = tmp_path / "cfg"
    t.mkdir(mode=0o755)
    for rel, (data, mode) in OTHER.items():
        p = t / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        p.chmod(mode)
    return t


def snap(t, times=False):
    out = {}
    for p in sorted(Path(t).rglob("*")):
        rel = p.relative_to(t).as_posix()
        st = p.lstat()
        if stat.S_ISLNK(st.st_mode):
            out[rel] = ("l", os.readlink(p))
        elif stat.S_ISDIR(st.st_mode):
            out[rel] = ("d",)
        else:
            extra = (st.st_ino, st.st_mtime_ns) if times else ()
            out[rel] = ("f", p.read_bytes(), stat.S_IMODE(st.st_mode)) + extra
    return out


def clean(tmp_path, files, version):
    t = tmp_path / "clean"
    t.mkdir()
    for rel, (data, mode) in OTHER.items():
        p = t / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        p.chmod(mode)
    tree.apply(t, files, version)
    return t


def refusal(t, files=V1, version="1.0.0", **kw):
    with pytest.raises(tree.Refused) as e:
        tree.apply(t, files, version, **kw)
    return e.value.problems


def outside(tmp_path):
    out = tmp_path / "outside"
    out.mkdir()
    (out / "keep.md").write_text("keep\n")
    return out


def journal_state(files, version):
    return {"version": version, "digest": assets.digest(assets.hashes(files)), "files": assets.hashes(files)}


def write_journal(t, old, new, removing=None):
    j = {
        "schema": 1,
        "from": old,
        "to": new,
        "removing": sorted(set(old["files"]) - set(new["files"])) if old else [],
    }
    (t / assets.PENDING).write_bytes(assets.dump(j))


def test_install_tree_clean_install(target):
    plan = tree.apply(target, V1, "1.0.0")
    assert sorted(plan.write) == sorted(V1)
    for rel, data in V1.items():
        assert (target / rel).read_bytes() == data
    m = meta.load_manifest(target)
    assert m == assets.manifest("1.0.0", V1)
    assert not (target / assets.LOCK).exists() and not (target / assets.PENDING).exists()
    assert not list(target.rglob("*" + TMP))


def test_install_tree_repeat_is_noop(target, monkeypatch):
    tree.apply(target, V1, "1.0.0")
    before = snap(target, times=True)
    monkeypatch.setattr(tree, "_replace", lambda *a: pytest.fail("replace called"))
    plan = tree.apply(target, V1, "1.0.0")
    assert plan.noop
    assert snap(target, times=True) == before
    assert not (target / assets.LOCK).exists()


def test_install_tree_preserves_other_files(target):
    owners = {rel: (os.stat(target / rel).st_uid, os.stat(target / rel).st_gid) for rel in OTHER}
    tree.apply(target, V1, "1.0.0")
    for rel, (data, mode) in OTHER.items():
        st = os.stat(target / rel)
        assert (target / rel).read_bytes() == data
        assert stat.S_IMODE(st.st_mode) == mode
        assert (st.st_uid, st.st_gid) == owners[rel]


def test_install_tree_foreign_file(target):
    (target / "agents").mkdir(exist_ok=True)
    (target / AGENT).write_bytes(V1[AGENT])
    before = snap(target)
    assert (AGENT, "foreign file") in refusal(target)
    assert snap(target) == before
    assert not (target / assets.MANIFEST).exists()
    (target / AGENT).write_bytes(b"other\n")
    assert (AGENT, "foreign file") in refusal(target)


def test_install_tree_modified_owned_file(target):
    tree.apply(target, V1, "1.0.0")
    (target / SKILL).write_bytes(b"edited\n")
    before = snap(target)
    assert refusal(target) == [(SKILL, "modified since install")]
    assert refusal(target, V2, "2.0.0") == [(SKILL, "modified since install")]
    assert snap(target) == before


def test_install_tree_symlink_path_and_parent(target, tmp_path):
    out = outside(tmp_path)
    before_out = snap(out)
    tree.apply(target, V1, "1.0.0")
    (target / AGENT).unlink()
    os.symlink(out / "keep.md", target / AGENT)
    assert (AGENT, "symbolic link") in refusal(target)
    (target / AGENT).unlink()
    (target / AGENT).write_bytes(V1[AGENT])
    shutil.rmtree(target / "skills/tld-a")
    os.symlink(out, target / "skills/tld-a")
    assert ("skills/tld-a", "symbolic link") in refusal(target)
    os.unlink(target / "skills/tld-a")
    shutil.rmtree(target / "agents")
    os.symlink(out, target / "agents")
    assert ("agents", "symbolic link") in refusal(target)
    os.unlink(target / "agents")
    os.symlink(out, target / "skills/tld-x")
    assert ("skills/tld-x", "unlisted tld- entry") in refusal(target)
    assert snap(out) == before_out


def test_install_tree_not_regular_file(target):
    (target / "agents").mkdir(exist_ok=True)
    os.mkfifo(target / AGENT)
    assert (AGENT, "not a regular file") in refusal(target)
    os.unlink(target / AGENT)
    (target / AGENT).mkdir()
    assert (AGENT, "not a regular file") in refusal(target)


def test_install_tree_singular_folder(target):
    (target / "skill/tld-q").mkdir(parents=True)
    (target / "skill/tld-q/SKILL.md").write_text("x\n")
    (target / "agent").mkdir()
    (target / "agent/tld-y.md").write_text("x\n")
    problems = dict(refusal(target))
    assert problems["skill/tld-q/SKILL.md"] == "tld entry in a singular folder"
    assert problems["agent/tld-y.md"] == "tld entry in a singular folder"
    assert not (target / assets.MANIFEST).exists()


def test_install_tree_foreign_skill_name(target):
    p = target / "skills/other/SKILL.md"
    p.parent.mkdir()
    p.write_text("---\nname: 'tld-sneaky'\ndescription: x\n---\nbody\n")
    ok = target / "skills/fine/SKILL.md"
    ok.parent.mkdir()
    ok.write_text("---\nname: fine\n---\nname: tld-body\n")
    assert refusal(target) == [("skills/other/SKILL.md", "skill name tld-... is reserved")]
    assert not (target / assets.MANIFEST).exists()


def test_install_tree_unlisted_namespace_entry(target):
    for rel in ("agents/tld-x.md", "skills/tld-old/notes.txt", "commands/tld-dir/deep/f.md"):
        (target / rel).parent.mkdir(parents=True, exist_ok=True)
        (target / rel).write_text("x\n")
    expect = ["agents/tld-x.md", "commands/tld-dir/deep/f.md", "skills/tld-old/notes.txt"]
    assert tree.namespace_entries(target) == expect
    before = snap(target)
    assert refusal(target) == [(e, "unlisted tld- entry") for e in expect]
    assert snap(target) == before


def test_install_tree_unexpected_temp_file(target):
    (target / "agents").mkdir(exist_ok=True)
    t = target / (AGENT + TMP)
    t.write_text("x\n")
    assert refusal(target) == [(AGENT + TMP, "unexpected temporary file")]
    t.unlink()
    t.mkdir()
    assert refusal(target) == [(AGENT + TMP, "unexpected temporary file")]
    t.rmdir()
    # a pending journal does not excuse a directory of that name
    write_journal(target, None, journal_state(V1, "1.0.0"))
    t.mkdir()
    assert (AGENT + TMP, "unexpected temporary file") in refusal(target)


def test_install_tree_lookalikes_preserved(target):
    (target / "agents").mkdir(exist_ok=True)
    keep_files = {".tld-tmp-1": b"a", "agents/.tld-tmp-1": b"b", "agents/notes.tld-tmp": b"c"}
    for rel, data in keep_files.items():
        (target / rel).write_bytes(data)
    for d in ("skills/tld-old", "unrelated/empty"):
        (target / d).mkdir(parents=True)
    tree.apply(target, UP1, "1.0.0")
    for rel, data in keep_files.items():
        assert (target / rel).read_bytes() == data
    assert (target / "skills/tld-old").is_dir() and (target / "unrelated/empty").is_dir()
    tree.apply(target, UP2, "2.0.0")
    assert not (target / "skills/tld-b").exists()
    for rel, data in keep_files.items():
        assert (target / rel).read_bytes() == data
    assert (target / "skills/tld-old").is_dir() and (target / "unrelated/empty").is_dir()


def test_install_tree_refusal_writes_nothing(target):
    (target / "agents").mkdir(exist_ok=True)
    (target / AGENT).write_bytes(b"foreign\n")
    (target / "commands").mkdir()
    (target / "commands/tld-z.md").write_text("z\n")
    before = snap(target)
    problems = refusal(target)
    assert len(problems) >= 2
    assert snap(target) == before
    assert not list(target.rglob("*" + TMP)) and not (target / assets.LOCK).exists()


def test_install_tree_upgrade_drops_removed(target):
    tree.apply(target, UP1, "1.0.0")
    (target / "skills/tld-b/user.txt").write_text("mine\n")
    before = snap(target)
    assert refusal(target, UP2, "2.0.0") == [("skills/tld-b/user.txt", "unlisted tld- entry")]
    assert snap(target) == before
    (target / "skills/tld-b/user.txt").unlink()
    plan = tree.apply(target, UP2, "2.0.0")
    assert plan.remove == [NOTES, OLD_SKILL_B]
    assert not (target / "skills/tld-b").exists()
    assert (target / "skills").is_dir() and (target / "skills/tld-a").is_dir()
    assert meta.load_manifest(target)["version"] == "2.0.0"
    assert snap(target) == snap(clean(target.parent, UP2, "2.0.0"))


def test_install_tree_downgrade_needs_flag(target):
    tree.apply(target, V2, "2.0.0")
    before = snap(target)
    assert refusal(target, V1, "1.0.0") == [
        (assets.MANIFEST, "installed 2.0.0 is newer than 1.0.0: use --allow-downgrade")
    ]
    assert snap(target) == before
    tree.apply(target, V1, "1.0.0", allow_downgrade=True)
    assert meta.load_manifest(target)["version"] == "1.0.0"
    assert not (target / COMMAND).exists()
    tree.apply(target, V1, "1.0.0-rc1", allow_downgrade=True)
    assert refusal(target, V1, "1.0.0") == [
        (assets.MANIFEST, "cannot compare versions 1.0.0-rc1 and 1.0.0: use --allow-downgrade")
    ]


def _counting(monkeypatch, fail_at=None, calls=None):
    state = {"n": 0}
    real_replace, real_unlink = tree._replace, tree._unlink

    def wrap(real):
        def inner(*args):
            i = state["n"]
            state["n"] += 1
            if calls is not None:
                calls.append(args[-1] if real is real_replace else args[0])
            if i == fail_at:
                raise OSError("injected")
            return real(*args)

        return inner

    monkeypatch.setattr(tree, "_replace", wrap(real_replace))
    monkeypatch.setattr(tree, "_unlink", wrap(real_unlink))
    return state


def fresh_upgrade(tmp_path, name):
    t = tmp_path / name
    t.mkdir()
    (t / "opencode.json").write_text("{}\n")
    tree.apply(t, UP1, "1.0.0")
    return t


def test_install_tree_interrupt_at_each_step(tmp_path, monkeypatch):
    dry = fresh_upgrade(tmp_path, "dry")
    state = _counting(monkeypatch)
    tree.apply(dry, UP2, "2.0.0")
    assert state["n"] == 8
    expected = snap(dry)
    for i in range(state["n"]):
        t = fresh_upgrade(tmp_path, f"t{i}")
        old_manifest = (t / assets.MANIFEST).read_bytes()
        before = snap(t)
        _counting(monkeypatch, fail_at=i)
        with pytest.raises(OSError):
            tree.apply(t, UP2, "2.0.0")
        assert not (t / assets.LOCK).exists()
        if i == 0:
            assert snap(t) == before
            assert not (t / assets.PENDING).exists() and not list(t.rglob("*" + TMP))
        else:
            journal = meta.load_journal(t)
            assert journal is not None
            if i < 7:
                assert (t / assets.MANIFEST).read_bytes() == old_manifest
                assert meta.bind(meta.load_manifest(t), journal) == "resume"
            else:
                assert meta.bind(meta.load_manifest(t), journal) == "finish"
            monkeypatch.undo()
            tree.apply(t, UP2, "2.0.0")
            assert not (t / assets.PENDING).exists() and not list(t.rglob("*" + TMP))
            e2 = {k: v for k, v in expected.items()}
            assert snap(t) == e2
        monkeypatch.undo()


KILL = """
import os, sys, json
from tld.install import tree
files = {k: v.encode() for k, v in json.loads(sys.argv[2]).items()}
which, at = sys.argv[3], int(sys.argv[4])
count = [0]
real = getattr(tree, which)
def hook(*a):
    count[0] += 1
    if count[0] == at:
        os._exit(9)
    return real(*a)
setattr(tree, which, hook)
tree.apply(sys.argv[1], files, sys.argv[5])
"""


def run_kill(t, files, which, at, version="1.0.0"):
    payload = json.dumps({k: v.decode() for k, v in files.items()})
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    p = subprocess.Popen([sys.executable, "-c", KILL, str(t), payload, which, str(at), version], env=env)
    assert p.wait(timeout=30) == 9


@pytest.mark.parametrize("at", [1, 2, 3, 5])
def test_install_tree_killed_process_recovery(target, tmp_path, at):
    run_kill(target, V1, "_replace", at)
    assert (target / assets.LOCK).exists()
    if at == 1:
        assert not (target / assets.PENDING).exists()
        assert (target / (assets.PENDING + TMP)).exists()
    else:
        journal = meta.load_journal(target)
        assert meta.bind(meta.load_manifest(target), journal) == "resume"
    with pytest.raises(lock.Locked, match="stale lock"):
        tree.apply(target, V1, "1.0.0")
    tree.apply(target, V1, "1.0.0", break_lock=True)
    assert not (target / assets.PENDING).exists() and not (target / assets.LOCK).exists()
    assert not list(target.rglob("*" + TMP))
    assert snap(target) == snap(clean(tmp_path, V1, "1.0.0"))


def test_install_tree_interrupted_after_manifest(target, monkeypatch):
    run_kill(target, V1, "_unlink", 1)
    journal = meta.load_journal(target)
    assert meta.bind(meta.load_manifest(target), journal) == "finish"
    monkeypatch.setattr(tree, "_replace", lambda *a: pytest.fail("asset written"))
    plan = tree.apply(target, V1, "1.0.0", break_lock=True)
    assert plan.recovering == "finish" and plan.write == []
    assert not (target / assets.PENDING).exists() and not (target / assets.LOCK).exists()


def pending_install(t, files=V1):
    (t / "agents").mkdir(exist_ok=True)
    write_journal(t, None, journal_state(files, "1.0.0"))


def test_install_tree_rerun_cleans_own_temp(target, tmp_path):
    pending_install(target)
    (target / "agents/tld-architect.md").write_bytes(V1[AGENT])
    (target / (AGENT + TMP)).write_bytes(b"half")
    tree.apply(target, V1, "1.0.0")
    assert not list(target.rglob("*" + TMP))
    assert snap(target) == snap(clean(tmp_path, V1, "1.0.0"))
    shutil.rmtree(target)
    target.mkdir()
    pending_install(target)
    (target / (AGENT + TMP)).mkdir()
    assert (AGENT + TMP, "unexpected temporary file") in refusal(target)
    (target / (AGENT + TMP)).rmdir()
    os.symlink(target / "opencode.json", target / (AGENT + TMP))
    assert (AGENT + TMP, "unexpected temporary file") in refusal(target)


def test_install_tree_pending_blocks_other_version(target):
    pending_install(target)
    before = snap(target)
    other = {**V1, AGENT: b"changed\n"}
    assert refusal(target, other, "1.0.0")[0][0] == assets.PENDING
    problems = refusal(target, V1, "1.0.1")
    assert problems == [
        (
            assets.PENDING,
            f"pending apply of 1.0.0 ({assets.digest(assets.hashes(V1))[:12]}): finish it with that same version first",
        )
    ]
    assert snap(target) == before


def test_install_tree_inconsistent_metadata_refused(target):
    tree.apply(target, V1, "1.0.0")
    st1, st2 = journal_state(V1, "1.0.0"), journal_state(V2, "2.0.0")
    neither = {"version": "9.0.0", "digest": st2["digest"], "files": st2["files"]}
    nomatch = "installed state matches neither the previous nor the intended state of the pending apply"
    P = assets.PENDING

    write_journal(target, neither, st2)
    assert refusal(target, V2, "2.0.0") == [(P, nomatch)]
    bad = dict(st2, digest="0" * 64)
    write_journal(target, st1, bad)
    assert refusal(target, V2, "2.0.0") == [(P, f"unreadable: {P} to: digest does not match files")]
    foreign = {"version": "2.0.0", "files": {"agents/other.txt": "0" * 64}}
    foreign["digest"] = assets.digest(foreign["files"])
    write_journal(target, st1, {**foreign, "files": foreign["files"]})
    assert refusal(target, V2, "2.0.0") == [(P, f"unreadable: {P} to: bad file entry agents/other.txt")]
    write_journal(target, st1, st2)
    m = meta.load_manifest(target)
    m["version"] = "1.5.0"
    (target / assets.MANIFEST).write_bytes(assets.dump(m))
    before = snap(target)
    assert refusal(target, V2, "2.0.0") == [(P, nomatch)]
    assert snap(target) == before


def test_install_tree_journal_parent_symlink(target, tmp_path):
    out = outside(tmp_path)
    (out / "SKILL.md").write_bytes(b"x\n")
    old_files = {"skills/tld-x/SKILL.md": b"x\n"}
    tree.apply(target, old_files, "1.0.0")
    shutil.rmtree(target / "skills/tld-x")
    os.symlink(out, target / "skills/tld-x")
    write_journal(target, journal_state(old_files, "1.0.0"), journal_state(V2, "2.0.0"))
    before = snap(out)
    problems = refusal(target, V2, "2.0.0")
    assert ("skills/tld-x", "symbolic link") in problems
    assert snap(out) == before


def test_install_tree_removal_parent_symlink(target, tmp_path):
    out = outside(tmp_path)
    (out / "SKILL.md").write_bytes(UP1[OLD_SKILL_B])
    tree.apply(target, UP1, "1.0.0")
    shutil.rmtree(target / "skills/tld-b")
    os.symlink(out, target / "skills/tld-b")
    before, out_before = snap(target), snap(out)
    assert ("skills/tld-b", "symbolic link") in refusal(target, UP2, "2.0.0")
    assert snap(target) == before and snap(out) == out_before


def test_install_tree_concurrent_writers(target, tmp_path, monkeypatch):
    real = tree._replace
    released, started = threading.Event(), threading.Event()
    guard = threading.Lock()
    first = []

    def slow(a, b):
        with guard:
            mine = not first
            first.append(1)
        if mine:
            started.set()
            assert released.wait(timeout=10)
        return real(a, b)

    monkeypatch.setattr(tree, "_replace", slow)
    results = {}

    def run(name):
        try:
            tree.apply(target, V1, "1.0.0")
            results[name] = "ok"
        except lock.Locked:
            results[name] = "locked"
            released.set()

    a = threading.Thread(target=run, args=("a",))
    a.start()
    assert started.wait(timeout=10)
    b = threading.Thread(target=run, args=("b",))
    b.start()
    a.join(timeout=10)
    b.join(timeout=10)
    assert not a.is_alive() and not b.is_alive()
    assert sorted(results.values()) == ["locked", "ok"]
    monkeypatch.undo()
    assert snap(target) == snap(clean(tmp_path, V1, "1.0.0"))


def test_install_tree_concurrent_writers_live_process(target):
    code = "import sys,time\nfrom tld.install import lock\nwith lock.held(sys.argv[1]):\n print('ready',flush=True)\n time.sleep(30)\n"
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    p = subprocess.Popen([sys.executable, "-c", code, str(target)], env=env, stdout=subprocess.PIPE, text=True)
    try:
        assert p.stdout.readline().strip() == "ready"
        with pytest.raises(lock.Locked, match=f"locked by pid {p.pid}"):
            tree.apply(target, V1, "1.0.0")
        assert not (target / AGENT).exists()
    finally:
        p.kill()
        p.wait()


def test_install_tree_parent_swapped_during_apply(target, tmp_path, monkeypatch):
    out = outside(tmp_path)
    before = snap(out)
    files = {"skills/tld-a/SKILL.md": b"s\n", "skills/tld-a/n.md": b"n\n", AGENT: b"a\n"}
    real = tree._replace
    count = [0]

    def swap(a, b):
        real(a, b)
        count[0] += 1
        if count[0] == 2:
            shutil.rmtree(target / "skills/tld-a")
            os.symlink(out, target / "skills/tld-a")

    monkeypatch.setattr(tree, "_replace", swap)
    with pytest.raises(tree.Refused):
        tree.apply(target, files, "1.0.0")
    assert snap(out) == before


def test_install_tree_write_atomic_exclusive(target, tmp_path):
    out = outside(tmp_path)
    (target / "agents").mkdir(exist_ok=True)
    tmp = target / (AGENT + TMP)
    tmp.write_bytes(b"pre")
    with pytest.raises(FileExistsError):
        tree.write_atomic(target, AGENT, b"x")
    assert tmp.read_bytes() == b"pre" and not (target / AGENT).exists()
    tmp.unlink()
    os.symlink(out / "keep.md", tmp)
    with pytest.raises(FileExistsError):
        tree.write_atomic(target, AGENT, b"x")
    assert (out / "keep.md").read_text() == "keep\n"


def test_install_tree_modes_under_umask(target):
    (target / "commands").mkdir(mode=0o750)
    (target / "commands").chmod(0o750)
    old = os.umask(0o077)
    try:
        tree.apply(target, UP1 | {COMMAND: b"c\n"}, "1.0.0")
    finally:
        os.umask(old)
    mode = lambda rel: stat.S_IMODE(os.stat(target / rel).st_mode)  # noqa: E731
    for rel in (*UP1, COMMAND, assets.MANIFEST):
        assert mode(rel) == 0o644
    for d in ("skills", "skills/tld-a", "skills/tld-b", "agents"):
        assert mode(d) == 0o755
    assert mode("commands") == 0o750


def test_install_tree_target_rules(tmp_path, monkeypatch):
    t = tmp_path / "d"
    t.mkdir()
    link = tmp_path / "l"
    os.symlink(t, link)
    f = tmp_path / "f"
    f.write_text("x")
    with pytest.raises(tree.TargetError) as e:
        tree.check_target(Path("rel"), write=False)
    assert str(e.value) == "target must be an absolute path: rel"
    for path, msg in ((link, "target is a symbolic link: "), (f, "target is not a directory: "), (tmp_path / "no", "target is not a directory: ")):
        with pytest.raises(tree.TargetError) as e:
            tree.check_target(path, write=False)
        assert str(e.value) == msg + str(path)
    monkeypatch.setattr(tree, "_writable", lambda p: False)
    tree.check_target(t, write=False)
    with pytest.raises(tree.TargetError) as e:
        tree.check_target(t, write=True)
    assert str(e.value) == f"target is not writable: {t} (check works on a read-only mount; apply and remove do not)"
    monkeypatch.setattr(tree, "_writable", lambda p: True)
    monkeypatch.setattr(tree, "_owned", lambda p: False)
    tree.check_target(t, write=False)
    with pytest.raises(tree.TargetError) as e:
        tree.check_target(t, write=True)
    assert str(e.value) == f"target is not owned by the running user: {t}"
    monkeypatch.setattr(tree, "_owned", lambda p: True)
    tree.check_target(t, write=True)


def test_install_tree_file_and_folder_same_name(target):
    files = {"skills/tld-a/b.md": b"1\n", "skills/tld-a/b.md/c.md": b"2\n", "skills/tld-a/SKILL.md": b"s\n"}
    assert refusal(target, files) == [("skills/tld-a/b.md/c.md", "a file and a folder under one name")]
    assert not (target / "skills/tld-a").exists()


def test_install_tree_root_temp_not_file_refused_first(target):
    (target / (assets.MANIFEST + TMP)).mkdir()
    before = snap(target)
    assert refusal(target) == [(assets.MANIFEST + TMP, "unexpected temporary file")]
    assert snap(target) == before


def test_install_tree_group_writable_parent_refused(target):
    tree.apply(target, V1, "1.0.0")
    (target / "agents").chmod(0o775)
    assert ("agents", "not owned by the running user or writable by others") in refusal(target)


@pytest.mark.parametrize("mode", [0o775, 0o757, 0o777])
def test_install_tree_target_root_writable_by_others_refused(tmp_path, mode):
    t = tmp_path / "d"
    t.mkdir()
    t.chmod(0o755)
    tree.check_target(t, write=True)
    t.chmod(mode)
    tree.check_target(t, write=False)
    with pytest.raises(tree.TargetError) as e:
        tree.check_target(t, write=True)
    assert str(e.value) == f"target is writable by group or others: {t}"
    with pytest.raises(tree.TargetError):
        tree.apply(t, V1, "1.0.0")
    assert list(t.iterdir()) == []


def test_install_tree_non_ascii_digit_versions_are_not_plain(target):
    assert tree._PLAIN.fullmatch("1.2.3") and not tree._PLAIN.fullmatch("\u0661.\u0662.\u0663")
    assert not tree._PLAIN.fullmatch("1.2.3\n")
    assert tree._newer("2.0.0", "\u0661.0.0") is True  # cannot be compared: needs --allow-downgrade


def _stale_lstat(monkeypatch, path, shown):
    """Make os.lstat describe `path` as `shown` (what it was before a swap) and everything else as it is."""
    real = os.lstat
    monkeypatch.setattr(os, "lstat", lambda p, *a, **k: shown if str(p) == str(path) else real(p, *a, **k))


def test_install_tree_current_rejects_a_file_swapped_after_lstat(tmp_path, monkeypatch):
    (tmp_path / "other").write_bytes(b"other\n")
    seen = os.lstat(tmp_path / "other")
    (tmp_path / "a").write_bytes(b"swapped in\n")
    assert tree.current(tmp_path, "a")[0] == "file"
    _stale_lstat(monkeypatch, tmp_path / "a", seen)  # same type, other inode
    assert tree.current(tmp_path, "a") == ("special", None)
    monkeypatch.undo()
    (tmp_path / "a").unlink()
    os.mkfifo(tmp_path / "a")  # a FIFO swapped in: never blocks, never read
    _stale_lstat(monkeypatch, tmp_path / "a", seen)
    assert tree.current(tmp_path, "a") == ("special", None)


def test_install_tree_front_matter_name_rejects_a_file_swapped_after_lstat(tmp_path, monkeypatch):
    skill = tmp_path / "SKILL.md"
    skill.write_text("---\nname: tld-x\n---\n")
    assert tree._front_matter_name(skill) is True
    (tmp_path / "other").write_text("x")
    _stale_lstat(monkeypatch, skill, os.lstat(tmp_path / "other"))
    assert tree._front_matter_name(skill) is False
    monkeypatch.undo()
    skill.unlink()
    os.mkfifo(skill)
    _stale_lstat(monkeypatch, skill, os.lstat(tmp_path / "other"))
    assert tree._front_matter_name(skill) is False


def test_install_tree_new_folder_is_never_group_or_world_writable_under_umask_zero(target, monkeypatch):
    real_mkdir, seen = os.mkdir, []

    def spy(path, mode=0o777, *a, **k):
        real_mkdir(path, mode, *a, **k)
        seen.append((Path(path).name, stat.S_IMODE(os.stat(path).st_mode)))

    monkeypatch.setattr(os, "mkdir", spy)
    old = os.umask(0)
    try:
        tree.apply(target, UP1, "1.0.0")
    finally:
        os.umask(old)
    assert ("tld-a", 0o700) in seen and all(mode == 0o700 for _, mode in seen)
    assert stat.S_IMODE(os.stat(target / "skills/tld-a").st_mode) == 0o755


def test_install_tree_read_regular_refuses_links_fifos_and_caps_the_read(tmp_path):
    (tmp_path / "f").write_bytes(b"abcdef")
    os.symlink(tmp_path / "f", tmp_path / "l")
    os.mkfifo(tmp_path / "p")
    assert tree.read_regular(tmp_path / "f") == b"abcdef"
    assert tree.read_regular(tmp_path / "f", limit=3) == b"abc"
    assert [tree.read_regular(tmp_path / n) for n in ("l", "p", "d", "missing")] == [None] * 4


def test_install_tree_parent_owned_by_someone_else_refused_and_tree_unchanged(target, monkeypatch):
    tree.apply(target, V1, "1.0.0")
    before = snap(target, times=True)
    monkeypatch.setattr(tree, "_owned", lambda p: True)  # the root passes; the folders below belong to "someone else"
    monkeypatch.setattr(os, "geteuid", lambda: os.stat(target).st_uid + 1)
    problems = refusal(target, V2, "2.0.0")
    assert ("agents", "not owned by the running user or writable by others") in problems
    assert snap(target, times=True) == before


def test_install_tree_group_writable_parent_refusal_changes_nothing(target):
    tree.apply(target, V1, "1.0.0")
    (target / "agents").chmod(0o775)
    before = snap(target, times=True)
    assert ("agents", "not owned by the running user or writable by others") in refusal(target, V2, "2.0.0")
    assert snap(target, times=True) == before


def make_leftover(path: Path, data: bytes = b"half", umask: int = 0o077) -> None:
    """Create `path` exactly as write_atomic does before its fchmod: the bare mode a crash can leave."""
    old = os.umask(umask)
    try:
        fd = os.open(path, assets.CREATE_FLAGS, 0o644)
    finally:
        os.umask(old)
    with os.fdopen(fd, "wb") as f:
        f.write(data)


FOREIGN_KINDS = ("hard link", "mode 0666", "mode 0755", "other owner", "oversize")


def make_foreign(path: Path, kind: str, monkeypatch) -> None:
    path.write_bytes(b"admin notes\n" if kind != "oversize" else b"x" * (meta.MAX_BYTES + 1))
    path.chmod(0o644)
    if kind == "hard link":
        os.link(path, path.parent / "kept-elsewhere")
    elif kind == "mode 0666":
        path.chmod(0o666)
    elif kind == "mode 0755":
        path.chmod(0o755)
    elif kind == "other owner":
        monkeypatch.setattr(tree, "_mine", lambda st: False)


def test_install_tree_temp_problem_accepts_only_write_atomic_marks(tmp_path, monkeypatch):
    p = tmp_path / "x.tld-tmp"
    assert tree.temp_problem(tmp_path, "x.tld-tmp") is None  # absent
    for umask in (0o022, 0o027, 0o077, 0o033):
        make_leftover(p, umask=umask)
        assert tree.temp_problem(tmp_path, "x.tld-tmp") is None, oct(umask)
        p.unlink()
    p.write_bytes(b"x")
    for mode in (0o666, 0o755, 0o400, 0o200, 0o4644, 0o700):
        p.chmod(mode)
        assert tree.temp_problem(tmp_path, "x.tld-tmp") == tree.FOREIGN_TEMP, oct(mode)
    p.unlink()
    for kind in FOREIGN_KINDS:
        with monkeypatch.context() as m:
            make_foreign(p, kind, m)
            assert tree.temp_problem(tmp_path, "x.tld-tmp") == tree.FOREIGN_TEMP, kind
        for q in (p, tmp_path / "kept-elsewhere"):
            q.unlink(missing_ok=True)
    p.mkdir()
    assert tree.temp_problem(tmp_path, "x.tld-tmp") == "unexpected temporary file"


@pytest.mark.parametrize("kind", FOREIGN_KINDS)
@pytest.mark.parametrize("which", ["asset", "manifest", "journal"])
def test_install_tree_foreign_temp_preserved_and_refused(target, monkeypatch, kind, which):
    if which == "asset":
        pending_install(target)
        tmp = AGENT + TMP
    else:
        tree.apply(target, V1, "1.0.0")
        tmp = (assets.MANIFEST if which == "manifest" else assets.PENDING) + TMP
    make_foreign(target / tmp, kind, monkeypatch)
    content = (target / tmp).read_bytes()
    before = snap(target, times=True)
    assert (tmp, tree.FOREIGN_TEMP) in refusal(target, V2, "2.0.0")
    assert snap(target, times=True) == before and (target / tmp).read_bytes() == content


def test_install_tree_drop_temp_refuses_a_foreign_file_late(target, monkeypatch):
    """The late check in drop_temp itself: a file that appears after the preflight is still never deleted."""
    tmp = assets.MANIFEST + TMP
    make_foreign(target / tmp, "mode 0666", monkeypatch)
    with pytest.raises(tree.Refused) as e:
        tree.drop_temp(target, tmp)
    assert e.value.problems == [(tmp, tree.FOREIGN_TEMP)] and (target / tmp).exists()


@pytest.mark.parametrize("which", ["manifest", "journal"])
def test_install_tree_own_leftover_root_temp_is_cleaned(target, tmp_path, which):
    tree.apply(target, V1, "1.0.0")
    tmp = (assets.MANIFEST if which == "manifest" else assets.PENDING) + TMP
    make_leftover(target / tmp)
    tree.apply(target, V2, "2.0.0")
    assert not (target / tmp).exists()
    assert snap(target) == snap(clean(tmp_path, V2, "2.0.0"))


def test_install_tree_interrupted_write_leftover_is_recovered(target, tmp_path, monkeypatch):
    """A write interrupted after its temporary file was created is cleaned and finished by a rerun."""
    real = tree.write_atomic

    def crash(target_, rel, data):
        if rel != AGENT:
            return real(target_, rel, data)
        make_leftover(Path(target_) / assets.temp_name(rel), data[:3])  # the process dies part way into the write
        raise KeyboardInterrupt("crash after the temporary file was created")

    monkeypatch.setattr(tree, "write_atomic", crash)
    with pytest.raises(KeyboardInterrupt):
        tree.apply(target, V1, "1.0.0")
    monkeypatch.undo()
    assert (target / (AGENT + TMP)).exists() and (target / assets.PENDING).exists()
    if (target / assets.LOCK).exists():
        (target / assets.LOCK).unlink()
    tree.apply(target, V1, "1.0.0")
    assert not list(target.rglob("*" + TMP)) and not (target / assets.PENDING).exists()
    assert snap(target) == snap(clean(tmp_path, V1, "1.0.0"))
