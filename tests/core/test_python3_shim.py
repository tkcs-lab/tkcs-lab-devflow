"""The opt-in python3 shim of the tests of the shipped hook commands (tests/conftest.py, plan 133 section 3.9)."""
import json
import os
import shlex
import shutil
import subprocess
import sys

import pytest

from conftest import CLAUDE, ROOT, SHIM_TESTS, shim_applies


def _bin_without_python(target):
    """A directory of symlinks to every executable of the current PATH (first of each name wins), without python."""
    target.mkdir()
    seen = set()
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if not d or not os.path.isdir(d):
            continue
        for name in sorted(os.listdir(d)):
            if name in seen or name in ("python", "python3") or name.startswith("python3."):
                continue
            full = os.path.join(d, name)
            if os.path.isfile(full) and os.access(full, os.X_OK):
                seen.add(name)
                os.symlink(full, target / name)
    return target


@pytest.mark.slow
def test_python3_shim_hook_tests_without_python3(tmp_path):
    bin_dir = _bin_without_python(tmp_path / "bin")
    assert shutil.which("python3", path=str(bin_dir)) is None
    env = dict(os.environ, PATH=str(bin_dir), SHIM_PROBE_EXPECT_NONE="1")
    r = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
         "tests/adapters/claude/test_evals_hooks.py", "tests/adapters/claude/test_hooks_config.py",
         "tests/adapters/claude/test_mcp_json.py", "tests/core/test_python3_shim.py::test_python3_shim_unlisted_probe"],
        cwd=ROOT, env=env, capture_output=True, text=True)
    assert r.returncode == 0, (r.stdout + r.stderr)[-3000:]


def test_python3_shim_unlisted_probe():
    which = shutil.which("python3")
    assert which is None or "python3-shim" not in {p for part in which.split(os.sep) for p in [part[:12]]}
    if os.environ.get("SHIM_PROBE_EXPECT_NONE") == "1":
        assert which is None


@pytest.mark.slow
def test_python3_shim_matching_rule():
    for relpath, name in SHIM_TESTS:
        assert shim_applies(relpath, name)
    assert not shim_applies("tests/adapters/claude/test_evals_hooks.py", "test_something_else")
    assert not shim_applies("tests/adapters/claude/test_hooks_config.py", "test_something_else")
    assert not shim_applies("tests/adapters/claude/test_mcp_json.py", "test_mcp_json_declares_the_bridge")
    r = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider",
                        "tests/adapters", "tests/core/test_hooks_shell.py"],
                       cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    ids = [line.split("[")[0] for line in r.stdout.splitlines() if "::" in line]
    hits = [i for i in ids if shim_applies(i.split("::")[0], i.split("::")[-1])]
    assert len(hits) == 33, hits  # 1 + 31 test_real_hooks cases + 1 in this checkout (plan 3.9 said 23)


def test_python3_shim_hook_commands_unchanged():
    hooks = json.loads((CLAUDE / "hooks" / "hooks.json").read_text())["hooks"]
    commands = [h["command"] for groups in hooks.values() for g in groups for h in g["hooks"]]
    assert commands
    for c in commands:
        assert shlex.split(c)[0] == "python3", c
    server = json.loads((CLAUDE / "mcp.json").read_text())["mcpServers"]["tld-board"]
    assert server["command"] == "python3"


def test_python3_shim_script_runs_this_interpreter(python3_shim):
    script = (python3_shim / "python3").read_text()
    assert shlex.quote(sys.executable) in script
    r = subprocess.run([str(python3_shim / "python3"), "-c", "import sys; print(sys.prefix)"],
                       capture_output=True, text=True)
    assert r.stdout.strip() == sys.prefix
