import importlib
import os
import re
import shlex
import stat
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
TLD = SRC / "tld"                      # the core package
CLAUDE = ROOT / "adapters" / "claude"  # the Claude Code adapter (commands, skills, agents, hooks, mcp.json)
BIN = ROOT / "cli" / "tld"             # the CLI script; runs without installing the package
FIXTURES = Path(__file__).resolve().parent / "fixtures"

for _p in (str(SRC), str(ROOT)):  # the tld package, and the evals/ package (the eval harness)
    if _p not in sys.path:
        sys.path.insert(0, _p)

from budget import pytest_runtest_logreport, pytest_sessionfinish, pytest_terminal_summary  # noqa: E402,F401


@pytest.hookimpl(optionalhook=True)
def pytest_xdist_auto_num_workers(config):
    """`-n auto`: the CPUs of the cgroup quota, not of the machine; 0 (no workers) on one CPU."""
    import workers
    return workers.detect()


# One project's words that must not appear in the generic product (tests/core/test_no_project_words.py):
# the first consumer's name, its tools, its domain terms and its example branches and logins (C14).
FORBIDDEN = re.compile(
    r"privacy\s*fence|ruff|pytest|connector|approval gate|gated_call|gemini|ai studio|org-mode|mcpb|atlassian|"
    r"qa_fixture|andras|bandit|mypy", re.I)


# Read before the autouse fixture below removes every TLD_* variable from the tests' environment. CI sets it, so a
# test whose tool (node, Playwright, jq) is missing fails there instead of being skipped silently.
REQUIRE_BROWSER = os.environ.get("TLD_REQUIRE_BROWSER") == "1"


def missing_tool(reason: str) -> None:
    """Skip the test for a missing tool; fail it instead when TLD_REQUIRE_BROWSER=1 (CI)."""
    if REQUIRE_BROWSER:
        pytest.fail(f"TLD_REQUIRE_BROWSER=1 but {reason}")
    pytest.skip(reason)


def need_tool(name: str) -> None:
    import shutil
    if shutil.which(name) is None:
        missing_tool(f"{name} is not installed")


def need_browser() -> None:
    """node and its Playwright package (the board page tests drive Chromium from node)."""
    import subprocess
    need_tool("node")
    if subprocess.run(["node", "-e", "require('playwright')"], capture_output=True, text=True).returncode != 0:
        missing_tool("playwright cannot be required")


@pytest.fixture()
def jq_installed():
    need_tool("jq")


def frontmatter(path):
    """The YAML front matter of a command, skill or agent file."""
    text = path.read_text()
    m = re.match(r"---\n(.*?)\n---\n", text, re.S)
    assert m, f"{path} has no front matter"
    return yaml.safe_load(m.group(1))


def tld_cmd(*words: str) -> list[str]:
    """The argv that runs `tld <words>` through the CLI script, as a session would."""
    return [sys.executable, str(BIN), *words]


def _load(name: str):
    """Import a core module by its dotted name (e.g. `tld.plan.manifest`)."""
    return importlib.import_module(name)


@pytest.fixture(scope="session")
def vm():
    return _load("tld.plan.manifest")


@pytest.fixture(scope="session")
def vp():
    return _load("tld.profile.validate")


@pytest.fixture(scope="session")
def ra():
    return _load("tld.ops.repo_admin")


# ---- guardrail hooks -------------------------------------------------------------------------
def _repo_state(path) -> tuple:
    """What a read-only test must leave as it was, read from the files without a git process: every path with its
    mode, and for non-directories its size and mtime, plus HEAD and the config file. Left out: .git/index (compared
    by `_assert_unchanged`), .git/tld/trusted.json (the guards' cache of the remote profile, refreshed on a timer)
    and the directory .git/tld itself (the guards create it for that cache); every other file there counts."""
    root = Path(path)
    skip = {root / ".git" / "index", root / ".git" / "tld" / "trusted.json", root / ".git" / "tld"}
    entries = []
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            p = Path(dirpath, name)
            if p in skip:
                continue
            st = os.lstat(p)
            if stat.S_ISDIR(st.st_mode):
                entries.append((str(p.relative_to(root)), st.st_mode, 0, 0, b""))
            else:
                # the guards' state files are compared by content too: a rewrite can keep size and mtime
                data = p.read_bytes() if p.parent == root / ".git" / "tld" and stat.S_ISREG(st.st_mode) else b""
                entries.append((str(p.relative_to(root)), st.st_mode, st.st_size, st.st_mtime_ns, data))
    entries.sort()
    return tuple(entries), (root / ".git" / "HEAD").read_bytes(), (root / ".git" / "config").read_bytes()


def _index_bytes(path) -> bytes:
    try:
        return (Path(path) / ".git" / "index").read_bytes()
    except OSError:
        return b""


def _ls_files(path) -> str:
    import subprocess
    return subprocess.run(["git", "-C", str(path), "ls-files", "-s"], capture_output=True, text=True).stdout


def _shared_repo(path, branch):
    from hooks_helpers import make_repo
    repo = make_repo(path, branch)
    return {"path": repo, "state": _repo_state(repo), "index": _index_bytes(repo), "entries": _ls_files(repo)}


def _assert_unchanged(shared, name):
    """Compare the shared repository with the stored values, store the current ones (so only the test that changed
    something fails), then raise if it changed. The index counts only when its bytes differ and `git ls-files -s`
    differs too: `git status` may rewrite the index with the same content."""
    path = shared["path"]
    state = _repo_state(path)
    changed = state != shared["state"]
    index = _index_bytes(path)
    if index != shared["index"]:
        entries = _ls_files(path)
        changed = changed or entries != shared["entries"]
        shared["entries"] = entries
    shared["state"], shared["index"] = state, index
    if changed:
        hint = "fresh_repo" if name == "feature_repo" else "a function-scoped repo"
        raise AssertionError(f"a test changed the shared {name}: use {hint}")


@pytest.fixture(scope="session")
def _feature_repo(tmp_path_factory):
    return _shared_repo(tmp_path_factory.mktemp("feature"), "feature/demo")


@pytest.fixture(scope="session")
def _main_repo(tmp_path_factory):
    return _shared_repo(tmp_path_factory.mktemp("onmain"), "main")


@pytest.fixture()
def feature_repo(_feature_repo):
    """A git repo with a profile (main branch `main`), a local tag v1.0, checked out on feature/demo.
    Built once per session and shared, so it is read-only: a test that changes it fails (use `fresh_repo`)."""
    yield _feature_repo["path"]
    _assert_unchanged(_feature_repo, "feature_repo")


@pytest.fixture()
def main_repo(_main_repo):
    """The same repo state, checked out on `main`; read-only like feature_repo."""
    yield _main_repo["path"]
    _assert_unchanged(_main_repo, "main_repo")


@pytest.fixture()
def fresh_repo(tmp_path):
    from hooks_helpers import make_repo
    return make_repo(tmp_path / "repo", "feature/demo")


@pytest.fixture(scope="session", autouse=True)
def _isolated_git_config():
    """No global or system git config (signing, hooks, aliases) leaks into the repositories tests build."""
    mp = pytest.MonkeyPatch()
    mp.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    mp.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    mp.setenv("GIT_CONFIG_NOSYSTEM", "1")
    yield
    mp.undo()


# The plugin's hook commands and MCP entry say `python3`; these tests run them as written, so they need one on PATH
# (plan 133, section 3.9). Opt-in and narrow: every other test sees the real PATH.
SHIM_TESTS = (
    ("tests/adapters/claude/test_evals_hooks.py", "test_payload_follows_the_documented_shape"),
    ("tests/adapters/claude/test_evals_hooks.py", "test_real_hooks"),
    ("tests/adapters/claude/test_hooks_config.py", "test_every_hook_command_runs_as_written"),
)


def shim_applies(relpath: str, name: str) -> bool:
    """True for the tests of SHIM_TESTS (`name` is the item's originalname, so every parameter case matches)."""
    return (relpath, name) in SHIM_TESTS


@pytest.fixture(scope="session")
def python3_shim(tmp_path_factory) -> Path:
    """The plugin's hook commands say python3; this directory holds a python3 that runs this interpreter (tests only, opt-in)."""
    d = tmp_path_factory.mktemp("python3-shim")
    script = d / "python3"
    script.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n')
    script.chmod(0o755)
    return d


@pytest.fixture(autouse=True)
def _python3_on_path(request, monkeypatch):
    """Put the python3 shim first on PATH for the tests of SHIM_TESTS only."""
    relpath = Path(str(request.node.path)).resolve().relative_to(ROOT).as_posix()
    if not shim_applies(relpath, request.node.originalname):
        return
    shim = request.getfixturevalue("python3_shim")
    monkeypatch.setenv("PATH", f"{shim}{os.pathsep}{os.environ.get('PATH', '')}")


@pytest.fixture(autouse=True)
def _isolated_hook_env(monkeypatch):
    """Keep ambient git / gh / Claude / tld environment out of every test: the guards read GIT_CONFIG_*
    (including the COUNT/KEY_n/VALUE_n injection vars), GH_*, CLAUDE_* and TLD_*, and a value leaking in
    from the developer's shell or an earlier test would make a case pass or fail for the wrong reason."""
    for key in list(os.environ):
        if (key.startswith(("GH_", "CLAUDE_", "TLD_"))
                or key in ("GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS", "GIT_DIR", "GITHUB_TOKEN")
                or re.fullmatch(r"GIT_CONFIG_(KEY|VALUE)_\d+", key)):
            monkeypatch.delenv(key, raising=False)
