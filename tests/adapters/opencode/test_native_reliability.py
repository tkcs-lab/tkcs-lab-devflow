"""Joined level of the native reliability work (plan 150, section 3.1).

A scriptable fake `opencode` is driven through `implement.run` with the real `NativeController`, real Git and the
reference seed scripts. One script per worktree label, one session id per turn; the fake waits on files, never sleeps.
"""
import base64
import hashlib
import json
import shutil
import socket
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from conftest import ROOT
from test_native_entry import FIXTURES, SESSION, VERSION, Native
from test_implement import execution  # noqa: F401
from test_plan import BRANCH, git, repo  # noqa: F401
from test_worker import runner_fixture  # noqa: F401

from tld.workers import verify_seed
from tld.workers.repository import Blocked

TOOLS = ROOT / "tools" / "verify-seed"
TOKEN = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
INSTALL = ("python3 -m venv --upgrade-deps .venv && .venv/bin/python -m pip install -q -r tests/requirements.txt "
           "&& .venv/bin/python -c 'import tinypkg; assert tinypkg.VALUE == 7'")

FAKE = r'''#!PYTHON
import json, os, re, subprocess, sys
HERE = HERE_DIR
OLD = OLD_SESSION
lines = open(FIXTURE_FILE).read().splitlines(True)
export = json.load(open(EXPORT_FILE))
if sys.argv[1:] == ["--version"]:
    print(VERSION_TEXT)
    sys.exit(0)
if sys.argv[1] == "session":
    export["info"]["id"] = sys.argv[3]
    export["info"]["location"]["directory"] = os.getcwd()
    if os.path.exists(os.path.join(HERE, "foreign")):  # a middle assistant message answered by another model
        export["messages"][1]["model"] = {"id": "big", "providerID": "cloud", "variant": "default"}
    json.dump(export, sys.stdout)
    sys.exit(0)
label = os.path.basename(os.getcwd())
calls = os.path.join(HERE, "calls.jsonl")
turn = len(open(calls).readlines()) + 1 if os.path.exists(calls) else 1
with open(calls, "a") as handle:
    handle.write(json.dumps({"label": label, "argv": sys.argv[1:], "cwd": os.getcwd()}) + "\n")
sid = "ses_" + re.sub("[^A-Za-z0-9]", "", label) + "t" + str(turn)
data = json.loads(sys.argv[-1].splitlines()[-1])
probe = os.path.join(HERE, "probe")
if os.path.exists(probe) and os.path.isdir(os.path.join(os.getcwd(), "tests")) and not data["task"].startswith(("Role", "Review")):
    # the trusted install command, with an empty environment and proxies that point at a closed port
    env = {"PATH": open(probe).read().strip(), "HOME": os.path.join(HERE, "home"),
           "HTTP_PROXY": CLOSED, "HTTPS_PROXY": CLOSED, "http_proxy": CLOSED, "https_proxy": CLOSED,
           "PIP_RETRIES": "0", "PIP_TIMEOUT": "2"}
    done = subprocess.run(["/bin/sh", "-ec", INSTALL_COMMAND], env=env, capture_output=True, text=True)
    with open(os.path.join(HERE, "probes.jsonl"), "a") as handle:
        handle.write(json.dumps({"label": label, "code": done.returncode, "err": done.stderr[-400:]}) + "\n")
task = data["task"]
role = re.match(r"Role ([a-z-]+) at ([a-z_]+); mode", task)
if role:
    text = "Reviewed.\nAGENT-REPORT %s at=%s verdict=pass blocking=0 non_blocking=0" % role.groups()
elif task.startswith("Review the complete"):
    text = json.dumps({"verdict": "approve", "findings": []})
else:
    for path in data["edit_paths"]:
        open(path, "w").write("after\n")
    text = "The change is ready."
out = sys.stdout
out.write(lines[0].replace(OLD, sid))
out.write(json.dumps({"type": "text", "sessionID": sid, "part": {"type": "text", "sessionID": sid,
                                                                 "text": text}}) + "\n")
out.write(lines[-1].replace(OLD, sid))
out.flush()
'''


def tiny_wheel(directory, name="tinypkg", version="1.0"):
    """A pure Python wheel written by hand: no build backend and no network."""
    directory.mkdir(parents=True, exist_ok=True)
    dist = f"{name}-{version}.dist-info"
    files = {
        f"{name}.py": "VALUE = 7\n",
        f"{dist}/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
        f"{dist}/WHEEL": "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    record = "".join(
        f"{path},sha256={base64.urlsafe_b64encode(hashlib.sha256(text.encode()).digest()).rstrip(b'=').decode()},"
        f"{len(text.encode())}\n" for path, text in files.items()) + f"{dist}/RECORD,,\n"
    files[f"{dist}/RECORD"] = record
    with zipfile.ZipFile(directory / f"{name}-{version}-py3-none-any.whl", "w") as archive:
        for path, text in files.items():
            archive.writestr(path, text)


def closed_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def pip_wheel(directory):
    """The upgrade target of `--upgrade-deps`: the pip wheel that ships with this Python."""
    import ensurepip
    bundled = Path(ensurepip.__file__).parent / "_bundled"
    for wheel in bundled.glob("pip-*.whl"):
        shutil.copy(wheel, directory / wheel.name)


def build_seed(root, *, failing=None):
    """The reference scripts over a wheel the test built. `failing` makes prepare-env fail in a linked worktree."""
    (root / "bin").mkdir(parents=True)
    shutil.copy(TOOLS / "prepare-env", root / "bin" / "prepare-env")
    shutil.copy(TOOLS / "prepare-repo", root / "bin" / "prepare-repo")
    tiny_wheel(root / "wheels")
    pip_wheel(root / "wheels")
    (root / "cache").mkdir()
    (root / "cache" / "marker").write_text("cache\n")
    # prepare-repo leaves a mark in the tree: it must never run in a worktree
    real = root / "bin" / "prepare-repo.real"
    (root / "bin" / "prepare-repo").rename(real)
    (root / "bin" / "prepare-repo").write_text(
        '#!/bin/sh\nset -eu\n: > .prepare-repo-ran\nexec "$(dirname "$0")/prepare-repo.real"\n')
    if failing:
        reference = root / "bin" / "prepare-env.real"
        (root / "bin" / "prepare-env").rename(reference)
        (root / "bin" / "prepare-env").write_text(
            '#!/bin/sh\nset -eu\nif [ -f .git ]; then\n' + failing + '\n  exit 1\nfi\n'
            'exec "$(dirname "$0")/prepare-env.real"\n')
    for path in (root / "bin").iterdir():
        path.chmod(0o755)
    return root


class Joined(Native):
    def __init__(self, execution, repo, monkeypatch, tmp_path, request, *, failing=None):
        project, pin = repo
        (project / ".gitignore").write_text(".venv/\n")
        (project / "tests").mkdir(exist_ok=True)
        (project / "tests" / "requirements.txt").write_text("tinypkg==1.0\n")
        git(project, "add", ".gitignore", "tests/requirements.txt")
        git(project, "commit", "-qm", "test requirements")
        pin[1] = git(project, "rev-parse", "HEAD")
        super().__init__(execution, repo, monkeypatch, tmp_path, request)
        self.exe.write_text(
            FAKE.replace("PYTHON", sys.executable).replace("HERE_DIR", repr(str(tmp_path)))
            .replace("OLD_SESSION", repr(SESSION)).replace("VERSION_TEXT", repr(VERSION))
            .replace("FIXTURE_FILE", repr(str(FIXTURES / "run-events.jsonl")))
            .replace("EXPORT_FILE", repr(str(FIXTURES / "session-export.json")))
            .replace("CLOSED", repr(f"http://127.0.0.1:{closed_port()}"))
            .replace("INSTALL_COMMAND", repr(INSTALL)))
        self.exe.chmod(self.exe.stat().st_mode | stat.S_IXUSR)
        self.seed = build_seed(tmp_path / "seed", failing=failing)
        self.path = f"{Path(sys.executable).parent}:{Path(shutil.which('python3')).parent}:/usr/bin:/bin"
        self.write_config(verify_path=self.path, verify_seed=str(self.seed),
                          verify_seed_sha256=verify_seed.digest(self.seed))
        (tmp_path / "home").mkdir()

    def probe(self):
        (self.tmp / "probe").write_text(self.path)

    def calls(self):
        path = self.tmp / "calls.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def probes(self):
        path = self.tmp / "probes.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


@pytest.fixture
def joined(execution, repo, monkeypatch, tmp_path, request):
    return Joined(execution, repo, monkeypatch, tmp_path, request)


@pytest.fixture
def broken(execution, repo, monkeypatch, tmp_path, request):
    return Joined(execution, repo, monkeypatch, tmp_path, request,
                  failing='  echo "pip said no" >&2')


@pytest.fixture
def leaking(execution, repo, monkeypatch, tmp_path, request):
    return Joined(execution, repo, monkeypatch, tmp_path, request, failing=f'  echo "token {TOKEN}" >&2')


# -- Scenario: Offline worker worktree ------------------------------------------------------------------------


def test_offline_worker_worktree_installs_with_no_network_and_no_variable(joined):
    joined.probe()
    ledger = joined.declined()
    assert ledger["state"] == "verified"
    attempts = [attempt for row in ledger["phases"].values() for attempt in row["attempts"]]
    assert {attempt["label"] for attempt in attempts} == {"example-1", "parallel-1", "retire-1"}
    # the trusted install command succeeded in every worktree, with an empty environment and a closed proxy port
    assert sorted(row["label"] for row in joined.probes()) == sorted(attempt["label"] for attempt in attempts)
    assert [row for row in joined.probes() if row["code"] != 0] == []
    sessions = [attempt["session"] for attempt in attempts]
    assert len(set(sessions)) == len(sessions) == 3  # one session id per turn
    for attempt in attempts:
        tree = Path(attempt["worktree"])
        assert (tree / ".venv" / "pip.conf").is_file()
        assert "no-index = true" in (tree / ".venv" / "pip.conf").read_text()
        assert not (tree / ".prepare-repo-ran").exists()  # prepare-repo never runs in a worktree
        assert git(tree, "rev-parse", "HEAD") == attempt["base"]  # HEAD is still the base
        # the venv is generated: unexpected holds the one entry, the proposal does not hold the file
        assert [row["path"] for row in attempt["unexpected"]] == [".venv/"]
        names = git(joined.project, "ls-tree", "-r", "--name-only", attempt["result"]).splitlines()
        assert not [name for name in names if name.startswith(".venv")]
        assert not [name for name in names if "pip.conf" in name]
        changed = git(joined.project, "diff", "--name-only", attempt["base"], attempt["result"]).splitlines()
        assert len(changed) == 1 and "pip.conf" not in changed[0]
        assert not (tree / ".prepare-repo-ran").exists()


# -- preparation failure only in a linked worktree -------------------------------------------------------------


def test_preparation_failure_in_a_linked_worktree_stops_for_a_human(broken):
    with pytest.raises(Blocked, match="verification environment: prepare-env failed: exit 1"):
        broken.run()
    ledger = broken.ledger()
    assert ledger["state"] == "blocked" and ledger["interrupted"] is False
    attempts = ledger["phases"]["example"]["attempts"]
    assert len(attempts) == 1  # a stop for a human is never retried
    attempt = attempts[0]
    assert attempt["stop"] == "verification environment: prepare-env failed: exit 1"
    assert "result" not in attempt and "rejection" not in attempt
    assert ledger["head"] == ledger["anchor"]
    assert git(broken.project, "for-each-ref", "refs/heads/feature").count("\n") == 0
    assert git(broken.project, "rev-parse", f"refs/heads/{BRANCH}") == ledger["anchor"]
    # no turn started: the fake never ran and the journal holds no turn.start
    assert broken.calls() == []
    assert [row for row in broken.journal() if row["event"] == "turn.start"] == []
    # the worktree is kept, untouched: HEAD is the base and no prepare-repo marker exists
    tree = Path(attempt["worktree"])
    assert git(tree, "rev-parse", "HEAD") == attempt["base"]
    assert not (tree / ".prepare-repo-ran").exists() and not (tree / ".venv").exists()
    assert not [row for row in broken.journal() if row["task"] != "example-1" and row["event"] == "worktree"]


def test_preparation_failure_never_leaks_a_credential_into_the_stop(leaking):
    with pytest.raises(Blocked) as error:
        leaking.run()
    assert TOKEN not in str(error.value)
    assert str(error.value) == "verification environment: prepare-env failed: exit 1"
    ledger_text = leaking.ledger_file.read_text()
    assert TOKEN not in ledger_text
    assert all(TOKEN not in line for line in (leaking.dir / "native-journal.jsonl").read_text().splitlines())
    assert leaking.calls() == []


@pytest.mark.parametrize("stderr", [
    b"token " + TOKEN.encode() + b" " + b"x" * 462,                    # the cut lands inside the prefix
    b"\x1b[31m" + TOKEN.encode() + b"\x1b[0m",                         # coloured output
    b"a\x00" + TOKEN.encode(),                                         # a control byte before the token
    b"u " + b"y" * 470 + b" https://user:hunter2pass@example.com/x",  # a URL credential
])
def test_preparation_message_scans_the_whole_output_before_it_cuts(stderr):
    from tld.workers.native import NativeController
    from tld.workers.process import Exit, State
    message = NativeController._tail(Exit(State.FAILED, 1, b"", stderr), "prepare-env")
    assert message == "verification environment: prepare-env failed: output withheld: it may hold a credential"


def test_preparation_message_keeps_a_plain_tail():
    from tld.workers.native import NativeController
    from tld.workers.process import Exit, State
    message = NativeController._tail(Exit(State.FAILED, 1, b"", b"\x1b[31mpip\x1b[0m said\nno"), "prepare-env")
    assert message == "verification environment: prepare-env failed: pip said no"


@pytest.mark.parametrize("stderr", [
    TOKEN.encode()[:12] + b"\x1b[0m" + TOKEN.encode()[12:],
    TOKEN.encode()[:12] + b"\x00" + TOKEN.encode()[12:],
    TOKEN.encode()[:12] + "\u200b".encode() + TOKEN.encode()[12:],
    TOKEN.encode()[:12] + b"\n" + TOKEN.encode()[12:],
])
def test_preparation_message_withholds_a_credential_split_by_a_control_character(stderr):
    from tld.workers.native import NativeController
    from tld.workers.process import Exit, State
    message = NativeController._tail(Exit(State.FAILED, 1, b"", stderr), "prepare-env")
    assert "withheld" in message and "a1B2" not in message


def test_preparation_message_never_prints_output_cut_by_the_supervisor():
    from tld.workers import process
    from tld.workers.native import NativeController
    from tld.workers.process import Exit, State
    cut = Exit(State.FAILED, None, b"", b"see https://user:hunter2pass", reason=process.OUTPUT_LIMIT)
    assert "hunter2" not in NativeController._tail(cut, "prepare-env")
    late = Exit(State.TIMED_OUT, None, b"", TOKEN.encode()[:-1], reason="timed out")
    assert "a1B2" not in NativeController._tail(late, "prepare-env")
    assert "x" * 100 not in NativeController._tail(Exit(State.FAILED, 1, b"", b"x" * 20000), "prepare-env")


def test_worktree_preparation_message_never_shows_script_output():
    from tld.workers.native import NativeController
    from tld.workers.process import Exit, State
    err = b"clone failed\n" + TOKEN.encode()[:12] + b"\n  " + TOKEN.encode()[12:] + b"\nfailed"
    message = NativeController._tail(Exit(State.FAILED, 3, b"", err), "prepare-env", output=False)
    assert message == "verification environment: prepare-env failed: exit 3"


# -- Scenario: Foreign model ---------------------------------------------------------------------------------


def test_foreign_model_stops_the_run_after_one_turn(joined):
    (joined.tmp / "foreign").write_text("1")
    with pytest.raises(Blocked, match=r"native session: the turn used a model outside local_models \(cloud/big; ses_"):
        joined.run()
    ledger = joined.ledger()
    assert ledger["state"] == "blocked"
    attempts = ledger["phases"]["example"]["attempts"]
    assert len(attempts) == 1  # a stop for a human is never retried
    attempt = attempts[0]
    assert attempt["outcome"] == "rejected_capability" and attempt["identity"] == "unverified"
    assert attempt["stop"].startswith("native session: the turn used a model outside local_models (cloud/big; ")
    assert "result" not in attempt and "ref" not in attempt and "rejection" not in attempt
    assert ledger["head"] == ledger["anchor"]
    assert [row["event"] for row in joined.journal()].count("turn.start") == 1
    assert [row["outcome"] for row in joined.journal() if row["event"] == "turn.end"] == ["rejected_capability"]
    assert len(joined.calls()) == 1
    assert git(joined.project, "for-each-ref", "refs/heads/feature").count("\n") == 0
