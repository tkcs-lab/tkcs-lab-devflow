"""`tld install opencode` through tld.cli.main (and once through cli/tld as a subprocess)."""
import json
import os
import subprocess
import sys

import pytest

import tld
from conftest import BIN, ROOT
from test_install_tree import V1, V2, journal_state, snap, target, write_journal  # noqa: F401  (target is a fixture)
from tld.cli import main as cli_main
from tld.install import assets, lock, tree

P = "tld install opencode: "
FILES = assets.build()
N = len(FILES)
DIGEST = assets.manifest(tld.__version__, FILES)["digest"][:12]
APPLIED = f"{P}applied {tld.__version__} ({DIGEST}): {N} written, 0 unchanged, 0 removed\n"
OK = f"{P}ok: tld-assets {tld.__version__} ({DIGEST}), {N} files\n"
AGENT = "agents/tld-architect.md"


def run(capsys, *args):
    rc = cli_main(["install", "opencode", *map(str, args)])
    cap = capsys.readouterr()
    return rc, cap.out, cap.err


def apply(capsys, t, *extra):
    return run(capsys, "apply", "--target", t, *extra)


def test_install_cli_apply_then_check(target, capsys):
    assert apply(capsys, target) == (0, APPLIED, "")
    assert run(capsys, "check", "--target", target) == (0, OK, "")
    assert FILES[AGENT] == (target / AGENT).read_bytes()


def test_install_cli_subprocess(target, capsys):
    assert apply(capsys, target)[0] == 0
    p = subprocess.run(
        [sys.executable, str(BIN), "install", "opencode", "check", "--target", str(target)],
        capture_output=True, text=True, timeout=60,
    )
    assert (p.returncode, p.stdout, p.stderr) == (0, OK, "")


def test_install_cli_repeat_unchanged(target, capsys):
    apply(capsys, target)
    before = snap(target, times=True)
    assert apply(capsys, target) == (0, f"{P}unchanged {tld.__version__} ({DIGEST}): {N} files\n", "")
    assert snap(target, times=True) == before


def test_install_cli_dry_run_writes_nothing(target, capsys):
    before = snap(target)
    rc, out, err = apply(capsys, target, "--dry-run")
    lines = out.splitlines()
    assert rc == 0 and err == "" and f"write {AGENT}" in lines
    assert lines[-1] == f"{P}dry run: {N} to write, 0 unchanged, 0 to remove; nothing was written"
    assert snap(target) == before and not (target / assets.LOCK).exists()
    apply(capsys, target)
    old = b"old agent line\n"
    (target / AGENT).write_bytes(old)
    (target / assets.MANIFEST).write_bytes(assets.dump(assets.manifest("0.0.1", {**FILES, AGENT: old})))
    before = snap(target)
    rc, out, err = apply(capsys, target, "--dry-run")
    lines = out.splitlines()
    assert rc == 0 and lines[0] == f"write {AGENT}" and f"--- a/{AGENT}" in lines and f"+++ b/{AGENT}" in lines
    assert "-old agent line" in lines
    assert lines[-1] == f"{P}dry run: 1 to write, {N - 1} unchanged, 0 to remove; nothing was written"
    assert snap(target) == before and not (target / assets.LOCK).exists()


def test_install_cli_refusal_output(target, capsys):
    (target / "agents").mkdir(exist_ok=True)
    (target / AGENT).write_bytes(b"mine\n")
    rc, out, err = apply(capsys, target)
    assert (rc, out) == (1, "")
    assert err == f"{P}refused: {AGENT}: foreign file\n{P}nothing was written\n"
    assert (target / AGENT).read_bytes() == b"mine\n"


def test_install_cli_version_note(target, capsys, monkeypatch):
    apply(capsys, target)
    real = tld.__version__
    monkeypatch.setattr(tld, "__version__", "9.9.9")
    rc, out, err = run(capsys, "check", "--target", target)
    assert (rc, err) == (0, "")
    assert out == f"{P}note: running tld is 9.9.9, installed assets are {real}\n" + OK


def test_install_cli_strict_version_mismatch(target, capsys, monkeypatch):
    apply(capsys, target)
    assert run(capsys, "check", "--strict", "--target", target) == (0, OK, "")
    real = tld.__version__
    monkeypatch.setattr(tld, "__version__", "9.9.9")
    rc, out, err = run(capsys, "check", "--strict", "--target", target)
    assert (rc, err) == (1, "")
    assert out == (
        f"{P}problem: version: running tld is 9.9.9, installed assets are {real}\n{P}check failed: 1 problems\n"
    )


def test_install_cli_not_installed(target, capsys):
    assert run(capsys, "check", "--target", target) == (3, f"{P}not installed: no tld-assets.json in {target}\n", "")


def test_install_cli_pending_and_lock_problems(target, capsys):
    write_journal(target, None, journal_state(V1, "1.0.0"))
    rc, out, err = run(capsys, "check", "--target", target)
    assert rc == 1 and err == ""
    assert (
        f"{P}problem: apply is pending (none -> 1.0.0): rerun the same apply (after a killed run: with --break-lock)\n"
        in out
    )
    assert out.endswith(f"{P}check failed: 1 problems\n")
    (target / assets.PENDING).unlink()
    (target / assets.LOCK).write_text(json.dumps({"pid": 1, "host": "h", "since": "2026-01-01T00:00:00Z"}))
    rc, out, err = run(capsys, "check", "--target", target)
    assert rc == 1 and f"{P}problem: tld-assets.lock: locked\n" in out


HOLD = """
import sys, time
from pathlib import Path
from tld.install import lock
with lock.held(Path(sys.argv[1])):
    print("ready", flush=True)
    time.sleep(60)
"""
STALE = """
import os, sys
from pathlib import Path
from tld.install import lock
lock._acquire(Path(sys.argv[1]) / "tld-assets.lock", False)
os._exit(0)
"""


def _sub(code, t):
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    return subprocess.Popen([sys.executable, "-c", code, str(t)], env=env, stdout=subprocess.PIPE, text=True)


def test_install_cli_lock_messages(target, capsys):
    holder = _sub(HOLD, target)
    try:
        assert holder.stdout.readline().strip() == "ready"
        info = lock.read(target)
        live = f"{P}refused: tld-assets.lock: locked by pid {info['pid']} on {info['host']} since {info['since']}\n"
        for extra in ([], ["--break-lock"]):
            assert apply(capsys, target, *extra) == (1, "", live + f"{P}nothing was written\n")
        assert run(capsys, "remove", "--target", target, "--break-lock")[0] == 1
    finally:
        holder.kill()
        holder.wait()
    (target / assets.LOCK).unlink()
    stale = _sub(STALE, target)
    assert stale.wait(timeout=30) == 0
    info = lock.read(target)
    msg = (
        f"stale lock from pid {info['pid']} on {info['host']} since {info['since']} (not running): "
        "confirm no install is running, then rerun with --break-lock"
    )
    assert apply(capsys, target) == (1, "", f"{P}refused: tld-assets.lock: {msg}\n{P}nothing was written\n")
    assert apply(capsys, target, "--break-lock") == (0, APPLIED, "")
    assert not (target / assets.LOCK).exists()


def test_install_cli_read_only_target(target, capsys, monkeypatch):
    monkeypatch.setattr(tree, "_writable", lambda t: False)
    before = snap(target)
    msg = f"{P}target is not writable: {target} (check works on a read-only mount; apply and remove do not)\n"
    assert apply(capsys, target) == (1, "", msg)
    assert run(capsys, "remove", "--target", target) == (1, "", msg)
    assert snap(target) == before


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores read-only modes")
def test_install_cli_apply_real_read_only(target, capsys):
    before = snap(target)
    target.chmod(0o555)
    try:
        rc, out, err = apply(capsys, target)
    finally:
        target.chmod(0o755)
    assert (rc, out) == (1, "")
    assert err.startswith(f"{P}target is not writable: {target}")
    assert snap(target) == before


@pytest.mark.skipif(os.geteuid() != 0, reason="only root can drop to an unprivileged uid; other runs use the plain test")
def test_install_cli_apply_real_read_only_as_unprivileged_uid(target):
    from test_install_check import NOBODY, run_unprivileged, unprivileged_tree

    import shutil

    base = unprivileged_tree(None)
    try:
        t = base / "cfg"
        shutil.copytree(target, t, symlinks=True)
        for p in [base, t, *t.rglob("*")]:
            os.chown(p, NOBODY, NOBODY, follow_symlinks=False)
        t.chmod(0o555)
        before = snap(t)
        code = "import sys; from tld.cli import main; sys.exit(main(['install','opencode','apply','--target',sys.argv[1]]))"
        done = run_unprivileged(code, str(t))
        assert done.returncode == 1 and done.stdout == ""
        assert done.stderr.startswith(f"{P}target is not writable: {t}")
        assert snap(t) == before
    finally:
        shutil.rmtree(base, ignore_errors=True)


def test_install_cli_symlink_target(target, tmp_path, capsys):
    link = tmp_path / "link"
    os.symlink(target, link)
    for cmd in ("apply", "remove"):
        assert run(capsys, cmd, "--target", link) == (1, "", f"{P}target is a symbolic link: {link}\n")


def test_install_cli_relative_target(capsys):
    assert run(capsys, "apply", "--target", "rel/dir") == (1, "", f"{P}target must be an absolute path: rel/dir\n")


def test_install_cli_missing_target_flag(capsys):
    for cmd in ("apply", "check", "remove"):
        rc, out, err = run(capsys, cmd)
        assert rc == 2 and out == "" and "--target" in err


def test_install_cli_allow_downgrade(target, capsys, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(tld, "__version__", "99.0.0")
        assert apply(capsys, target)[0] == 0
    refused = f"{P}refused: tld-assets.json: installed 99.0.0 is newer than {tld.__version__}: use --allow-downgrade\n"
    assert apply(capsys, target) == (1, "", refused + f"{P}nothing was written\n")
    rc, out, err = apply(capsys, target, "--allow-downgrade")
    assert rc == 0 and out.startswith(f"{P}applied {tld.__version__}") and err == ""


def test_install_cli_remove_done_and_kept(target, capsys):
    apply(capsys, target)
    assert run(capsys, "remove", "--target", target) == (0, f"{P}removed {N} files\n", "")
    assert not (target / assets.MANIFEST).exists()
    apply(capsys, target)
    (target / AGENT).write_bytes(b"mine\n")
    (target / "agents/tld-extra.md").write_bytes(b"x")
    rc, out, err = run(capsys, "remove", "--target", target)
    assert (rc, err) == (1, "")
    assert out == (
        f"{P}left in place (not owned): agents/tld-extra.md\n"
        f"{P}kept modified file: {AGENT}\n{P}removed {N - 1} files, kept 1\n"
    )


def test_install_cli_remove_not_installed(target, capsys):
    assert run(capsys, "remove", "--target", target) == (1, "", f"{P}not installed: no tld-assets.json in {target}\n")


def test_install_cli_remove_pending(target, capsys):
    state = journal_state(V1, "1.0.0")
    write_journal(target, None, state)
    err = (
        f"{P}refused: tld-assets.pending.json: pending apply of 1.0.0 ({state['digest'][:12]}): "
        f"finish it with that same version of apply; remove cannot run\n{P}nothing was written\n"
    )
    assert run(capsys, "remove", "--target", target) == (1, "", err)


def test_install_cli_refusal_after_first_change_says_stopped_part_way(target, capsys, monkeypatch, tmp_path):
    out = tmp_path / "outside"
    out.mkdir()
    real, count = tree._replace, [0]

    def swap(a, b):
        real(a, b)
        count[0] += 1
        if count[0] == 2:
            import shutil

            shutil.rmtree(target / "skills/tld-a")
            os.symlink(out, target / "skills/tld-a")

    monkeypatch.setattr(tree, "_replace", swap)
    monkeypatch.setattr(assets, "build", lambda: {"skills/tld-a/SKILL.md": b"s\n", "skills/tld-a/n.md": b"n\n", AGENT: b"a\n"})
    rc, out_text, err = apply(capsys, target)
    assert (rc, out_text) == (1, "")
    assert err.endswith(f"{P}stopped part way: run check, then rerun the same command\n")
    assert "nothing was written" not in err
    assert list(out.iterdir()) == []


def test_install_cli_refusal_before_any_change_still_says_nothing_written(target, capsys):
    (target / "agents").mkdir(exist_ok=True)
    (target / AGENT).write_bytes(b"mine\n")
    assert apply(capsys, target)[2].endswith(f"{P}nothing was written\n")


def _installed_with_old_agent(target, capsys, old):
    apply(capsys, target)
    (target / AGENT).write_bytes(old)
    (target / assets.MANIFEST).write_bytes(assets.dump(assets.manifest("0.0.1", {**FILES, AGENT: old})))


def test_install_cli_dry_run_diff_escapes_control_characters(target, capsys):
    _installed_with_old_agent(target, capsys, b"old \x1b[31mred\x1b[0m line\rcarriage\n")
    rc, out, err = apply(capsys, target, "--dry-run")
    assert rc == 0 and "\x1b" not in out and "\r" not in out
    assert "-old \\x1b[31mred\\x1b[0m line" in out


def test_install_cli_dry_run_does_not_read_through_a_link_or_a_fifo(target, capsys, tmp_path):
    _installed_with_old_agent(target, capsys, b"old\n")
    secret = tmp_path / "secret.md"
    secret.write_bytes(b"TOP-SECRET-LINE\n")
    (target / AGENT).unlink()
    (target / AGENT).symlink_to(secret)
    rc, out, err = apply(capsys, target, "--dry-run")
    assert "TOP-SECRET-LINE" not in out + err
    (target / AGENT).unlink()
    os.mkfifo(target / AGENT)
    rc, out, err = apply(capsys, target, "--dry-run")
    assert "TOP-SECRET-LINE" not in out + err


def test_install_cli_group_writable_parent_exits_1_and_changes_nothing(target, capsys):
    assert apply(capsys, target)[0] == 0
    (target / "agents").chmod(0o775)
    (target / assets.MANIFEST).write_bytes(assets.dump(assets.manifest("0.0.1", FILES)))  # force a real apply
    before = snap(target, times=True)
    rc, out, err = apply(capsys, target)
    assert (rc, out) == (1, "")
    assert f"{P}refused: agents: not owned by the running user or writable by others\n" in err
    assert err.endswith(f"{P}nothing was written\n")
    assert snap(target, times=True) == before


@pytest.mark.parametrize("command", ["apply", "remove"])
def test_install_cli_foreign_temp_exits_1_and_is_kept(target, capsys, command):
    assert apply(capsys, target)[0] == 0
    (target / assets.MANIFEST).write_bytes(assets.dump(assets.manifest("0.0.1", FILES)))  # force a real apply
    tmp = assets.MANIFEST + assets.TEMP_SUFFIX
    (target / tmp).write_bytes(b"admin notes\n")
    (target / tmp).chmod(0o666)
    before = snap(target, times=True)
    rc, out, err = run(capsys, command, "--target", target)
    assert (rc, out) == (1, "")
    assert f"{P}refused: {tmp}: {tree.FOREIGN_TEMP}\n" in err and "remove it by hand" in err
    assert err.endswith(f"{P}nothing was written\n")
    assert snap(target, times=True) == before


@pytest.mark.parametrize("command", ["apply", "remove"])
def test_install_cli_own_leftover_temp_is_cleaned(target, capsys, command):
    from test_install_tree import make_leftover

    assert apply(capsys, target)[0] == 0
    (target / assets.MANIFEST).write_bytes(assets.dump(assets.manifest("0.0.1", FILES)))
    make_leftover(target / (assets.MANIFEST + assets.TEMP_SUFFIX))
    rc, out, err = run(capsys, command, "--target", target)
    assert (rc, err) == (0, ""), out
    assert not (target / (assets.MANIFEST + assets.TEMP_SUFFIX)).exists()
