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
import test_native_entry
from test_native_entry import FIXTURES, SESSION, VERSION, Native, interrupt_when_ready, keep_sigint_disposition  # noqa: F401
from test_plan_contract_controller import spy_verify
from test_implement import execution  # noqa: F401
from test_plan import BRANCH, git, repo  # noqa: F401
from test_worker import runner_fixture  # noqa: F401

from types import SimpleNamespace

from tld.implementation.controller import Implementation, Phase
from tld.workers import verify_seed
from tld.workers.native import NativeController
from tld.workers.repository import Blocked, Change, File, NeedsHuman, Repository

TOOLS = ROOT / "tools" / "verify-seed"
TOKEN = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
INSTALL = ("python3 -m venv --upgrade-deps .venv && .venv/bin/python -m pip install -q -r tests/requirements.txt "
           "&& .venv/bin/python -c 'import tinypkg; assert tinypkg.VALUE == 7'")

FAKE = r'''#!PYTHON
import json, os, re, subprocess, sys, time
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
    if os.path.exists(os.path.join(HERE, "unsettled-" + os.path.basename(os.getcwd()))):  # no idle message, ever
        export["messages"] = export["messages"][:-1]
    if os.path.exists(os.path.join(HERE, "noassistant")):  # the export shows no model that answered
        export["messages"] = [m for m in export["messages"] if m.get("type") != "assistant"]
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
scripted = os.path.join(HERE, "script-" + label + ".json")  # one script per worktree label
script = json.load(open(scripted)) if os.path.exists(scripted) else {}
with open(os.path.join(HERE, "seen.jsonl"), "a") as handle:  # what the worktree holds before the worker does anything
    seen = {path: (open(path).read() if os.path.exists(path) else None) for path in data["edit_paths"]}
    handle.write(json.dumps({"label": label, "seen": seen}) + "\n")
role = re.match(r"Role ([a-z-]+) at ([a-z_]+); mode", task)
if role:
    text = "Reviewed.\nAGENT-REPORT %s at=%s verdict=pass blocking=0 non_blocking=0" % role.groups()
elif task.startswith("Review the complete"):
    text = json.dumps({"verdict": "approve", "findings": []})
else:
    for path in (data["edit_paths"] if "files" not in script else ()):
        open(path, "w").write(script.get("edit", "after\n"))
    for path, content in script.get("files", {}).items():  # exactly these files: a text, or null to delete
        if content is None:
            os.remove(path)
        else:
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            open(path, "w").write(content)
    text = "The change is ready."
out = sys.stdout
out.write(lines[0].replace(OLD, sid))
if script.get("fail"):  # the client ends with exit 1 after its first line: a failed turn with a session
    out.flush()
    sys.exit(1)
if script.get("sleep"):  # a long turn: the test interrupts the controller once this file exists
    out.flush()
    open(os.path.join(HERE, "ready"), "w").write("1")
    time.sleep(120)
for number, command in enumerate(script.get("commands", ())):  # real shell calls, reported as the stream shows them
    done = subprocess.run(["/bin/sh", "-c", command], capture_output=True, text=True)
    out.write(json.dumps({"type": "tool_use", "sessionID": sid, "part": {
        "partID": "prt_c%d" % number, "sessionID": sid, "type": "tool", "id": "call_%d" % number, "tool": "shell",
        "state": {"status": "completed", "input": {"command": command}, "output": done.stdout,
                  "metadata": {"metadata": {"exit": done.returncode}}}}}) + "\n")
for event in script.get("events", ()):  # raw events; the word SESSION stands for this turn's session id
    out.write(json.dumps(event).replace("SESSION", sid) + "\n")
if script.get("compaction"):  # the compaction summary failed: an error event, then the client exits 1
    out.write(json.dumps({"type": "error", "sessionID": sid, "error": {
        "type": "compaction.failed", "message": script["compaction"]}}) + "\n")
    out.flush()
    sys.exit(1)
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


def build_seed(root, *, failing=None, where="[ -f .git ]"):
    """The reference scripts over a wheel the test built. `failing` makes prepare-env fail where `where` holds: by
    default in a linked worktree (`.git` is a file), or in a fresh verification tree (`[ -d .git ]`)."""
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
            '#!/bin/sh\nset -eu\nif ' + where + '; then\n' + failing + '\n  exit 1\nfi\n'
            'exec "$(dirname "$0")/prepare-env.real"\n')
    for path in (root / "bin").iterdir():
        path.chmod(0o755)
    return root


class Joined(Native):
    def __init__(self, execution, repo, monkeypatch, tmp_path, request, *, failing=None, where="[ -f .git ]",
                 verify=None, seeded=True, wide=False):
        if verify:  # the approved plan holds these `verify` rows for its phases
            plan = test_native_entry.v2_text
            monkeypatch.setattr(test_native_entry, "v2_text", lambda *a, **k: plan(*a, verify=verify, **k))
        if wide:  # the first phase may edit a second file: a salvaged attempt and its retry can each write one
            narrow = test_native_entry.v2_text

            def widened(*a, **k):
                text = narrow(*a, **k)
                for old, new in (("    touches: [hello.txt]\n", "    touches: [hello.txt, extra.txt]\n"),
                                 ('    edit: ["hello.txt"]\n', '    edit: ["hello.txt", "extra.txt"]\n')):
                    assert text.count(old) == 1
                    text = text.replace(old, new)
                return text

            monkeypatch.setattr(test_native_entry, "v2_text", widened)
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
        self.path = f"{Path(sys.executable).parent}:{Path(shutil.which('python3')).parent}:/usr/bin:/bin"
        self.seed = None
        if seeded:  # a verification seed makes every fresh tree install its requirements: slow, and not what is tested
            self.seed = build_seed(tmp_path / "seed", failing=failing, where=where)
            self.write_config(verify_path=self.path, verify_seed=str(self.seed),
                              verify_seed_sha256=verify_seed.digest(self.seed))
        else:
            self.write_config(verify_path=self.path)
        (tmp_path / "home").mkdir()
        # the settlement clock and sleep: a wait only moves this clock, so nothing here waits (plan 150, section 3.5)
        self.settle = SimpleNamespace(now=0.0, waits=[])

        def sleep(cancel, seconds):
            self.settle.waits.append(seconds)
            self.settle.now += seconds

        self.sleep = sleep
        monkeypatch.setattr(NativeController, "_settle_clock", staticmethod(lambda: self.settle.now))
        monkeypatch.setattr(NativeController, "_settle_sleep", staticmethod(sleep))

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
    return Joined(execution, repo, monkeypatch, tmp_path, request, seeded=False)


@pytest.fixture
def installed(execution, repo, monkeypatch, tmp_path, request):
    """With a verification seed: every fresh tree installs its requirements, which is what these tests check."""
    return Joined(execution, repo, monkeypatch, tmp_path, request)


TWO = {"example": [{"run": "test -f hello.txt"}, {"run": "grep -q after hello.txt"}]}


@pytest.fixture
def verified(execution, repo, monkeypatch, tmp_path, request):
    return Joined(execution, repo, monkeypatch, tmp_path, request, verify=TWO, seeded=False)


@pytest.fixture
def unprepared(execution, repo, monkeypatch, tmp_path, request):
    """prepare-env fails in every fresh verification tree and nowhere else."""
    return Joined(execution, repo, monkeypatch, tmp_path, request, failing='  echo "pip said no" >&2',
                  where="[ -d .git ]")


@pytest.fixture
def broken(execution, repo, monkeypatch, tmp_path, request):
    return Joined(execution, repo, monkeypatch, tmp_path, request,
                  failing='  echo "pip said no" >&2')


@pytest.fixture
def leaking(execution, repo, monkeypatch, tmp_path, request):
    return Joined(execution, repo, monkeypatch, tmp_path, request, failing=f'  echo "token {TOKEN}" >&2')


# -- Scenario: Offline worker worktree ------------------------------------------------------------------------


@pytest.mark.slow
def test_offline_worker_worktree_installs_with_no_network_and_no_variable(installed):
    joined = installed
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


@pytest.mark.slow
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


@pytest.mark.slow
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


def test_preparation_message_scans_the_cut_text_too():
    from tld.workers.native import NativeController
    from tld.workers.process import Exit, State
    joined = b"db_password:\nhunter2passX9"  # an assignment only once the lines are joined into one
    assert "withheld" in NativeController._tail(Exit(State.FAILED, 1, b"", joined), "prepare-env")
    long = b"a " + b"x" * 600 + b" tail words"  # the cut of 500 characters falls inside the run of x
    message = NativeController._tail(Exit(State.FAILED, 1, b"", long), "prepare-env")
    assert message.endswith("tail words") and "xxx" not in message  # the fragment of a word is dropped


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


@pytest.mark.slow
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


# -- Scenario: Forbidden completed action, through the real controller -----------------------------------------

FORBIDDEN = {"type": "tool_use", "sessionID": "SESSION", "part": {
    "partID": "prt_forbidden", "sessionID": "SESSION", "type": "tool", "id": "call_f", "tool": "webfetch",
    "state": {"status": "completed", "input": {"url": "http://example.invalid"}, "output": "x"}}}


def script(joined, label, **fields):
    (joined.tmp / f"script-{label}.json").write_text(json.dumps(fields))


@pytest.mark.slow
def test_forbidden_completed_action_stops_the_run_for_a_human(joined):
    script(joined, "example-1", events=[FORBIDDEN])
    with pytest.raises(Blocked, match=r"native session: the turn completed a forbidden action \(webfetch: forbidden "
                                      r"tool completed; ses_"):
        joined.run()
    ledger = joined.ledger()
    attempts = ledger["phases"]["example"]["attempts"]
    assert ledger["state"] == "blocked" and len(attempts) == 1  # a stop for a human is never retried
    attempt = attempts[0]
    assert attempt["outcome"] == "capability_violation" and attempt["stop"].startswith("native session: the turn")
    assert "result" not in attempt and "ref" not in attempt and "rejection" not in attempt
    assert ledger["head"] == ledger["anchor"]
    assert len(joined.calls()) == 1
    assert [row["outcome"] for row in joined.journal() if row["event"] == "turn.end"] == ["capability_violation"]
    assert [(row["label"], row["outcome"]) for row in ledger["orphan_sessions"]] == [
        ("example-1", "capability_violation")]  # the server may still be running the turn
    snapshot = json.loads((joined.dir / "supervision" / "example-1.json").read_text())
    assert snapshot["would_stop"] and snapshot["violation"]["tool"] == "webfetch" and snapshot["stage"] == "end"
    with pytest.raises(Blocked, match="this run stopped for a human decision"):
        joined.run(resume=True)  # a recorded stop is never resumed
    assert len(joined.calls()) == 1


# -- the baseline and the watched checks ------------------------------------------------------------------------


@pytest.mark.slow
def test_one_phase_command_passing_on_the_base_and_one_failing_verified_is_one(verified):
    commands = ["test -f hello.txt", "grep -q after hello.txt"]
    script(verified, "example-1", commands=commands)
    ledger = verified.declined()
    assert ledger["state"] == "verified"
    # the baseline ran on the base: the first command passed there, the second did not
    assert ledger["phases"]["example"]["baseline"]["exit"] == {commands[0]: 0, commands[1]: 1}
    assert ledger["phases"]["example"]["baseline"]["base"] == ledger["phases"]["example"]["attempts"][0]["base"]
    snapshot = json.loads((verified.dir / "supervision" / "example-1.json").read_text())
    # the worker ran both, both exited 0, and only the one that failed on the base is progress
    assert snapshot["counters"]["calls"]["shell"] == 2 and snapshot["measures"]["verified"] == 1
    assert snapshot["measures"]["modification"] == 1 and snapshot["stage"] == "end"
    assert snapshot["identity"] == "verified" and snapshot["outcome"] == "completed"
    assert not snapshot["unverified"] and not snapshot["would_stop"]
    # a phase without a worker-run check records none as verified
    other = json.loads((verified.dir / "supervision" / "parallel-1.json").read_text())
    assert other["measures"]["verified"] == 0 and other["unverified"]
    assert [row for row in verified.journal() if row["event"] == "supervision"] == []


def baselines(calls):
    return [rows for gate, rows in calls if gate == "baseline"]


@pytest.mark.slow
def test_the_baseline_runs_once_per_phase_across_a_retry(joined, monkeypatch):
    calls = spy_verify(monkeypatch)
    script(joined, "example-1", edit="bad\n")  # the trusted fast check fails: the phase is retried once
    ledger = joined.declined()
    attempts = ledger["phases"]["example"]["attempts"]
    assert [a["state"] for a in attempts] == ["failed", "integrated"]
    assert [rows[0]["run"] for rows in baselines(calls)] == [
        "grep -q after hello.txt", "grep -q after independent.txt", "grep -q after guide.md"]
    assert ledger["phases"]["example"]["baseline"]["exit"] == {"grep -q after hello.txt": 1}
    # both attempts carry the same baseline in their monitor: the second turn is watched like the first
    assert {json.loads((joined.dir / "supervision" / f"example-{n}.json").read_text())["label"]
            for n in (1, 2)} == {"example-1", "example-2"}


@pytest.mark.slow
def test_the_baseline_runs_once_per_phase_across_a_resume(joined, monkeypatch):
    calls = spy_verify(monkeypatch)
    script(joined, "parallel-1", sleep=True)
    interrupt_when_ready(joined.tmp / "ready")
    with pytest.raises(KeyboardInterrupt):
        joined.run()
    assert len(baselines(calls)) == 2  # example, then parallel; retire has not started
    saved = joined.ledger()["phases"]["parallel"]["baseline"]
    ledger = joined.resumed()
    assert ledger["state"] == "verified"
    assert [rows[0]["run"] for rows in baselines(calls)] == [
        "grep -q after hello.txt", "grep -q after independent.txt", "grep -q after guide.md"]
    assert ledger["phases"]["parallel"]["baseline"] == saved  # the stored result is used, not measured again
    assert [a["number"] for a in ledger["phases"]["parallel"]["attempts"]] == [1, 2]


@pytest.mark.slow
def test_a_failure_of_the_verification_environment_in_the_baseline_stops_before_any_turn(unprepared):
    with pytest.raises(Blocked, match="verification environment: prepare-env failed: pip said no"):
        unprepared.run()
    ledger = unprepared.ledger()
    assert ledger["state"] == "blocked" and ledger["interrupted"] is False
    assert ledger["phases"]["example"]["attempts"] == []  # no attempt, no worktree, no turn
    assert "baseline" not in ledger["phases"]["example"] and ledger["worktrees"] == []
    assert unprepared.calls() == []
    assert not [row for row in unprepared.journal() if row["event"] in ("turn.start", "worktree")]
    assert ledger["head"] == ledger["anchor"]
    assert not (unprepared.dir / "supervision").exists()


# -- Scenarios: Abnormal end before retry, Session does not settle -----------------------------------------------

RECOVERY = "orphan session recovery"


def example_calls(joined):
    return [row["label"] for row in joined.calls() if row["label"].startswith("example")]


@pytest.mark.slow
def test_a_failed_turn_that_settled_is_retried_exactly_once(joined):
    script(joined, "example-1", fail=True)
    ledger = joined.declined()
    attempts = ledger["phases"]["example"]["attempts"]
    assert [(row["outcome"], row["settled"]) for row in attempts] == [("failed", True), ("completed", True)]
    assert example_calls(joined) == ["example-1", "example-2"] and joined.settle.waits == []
    assert [row["reason"] for row in ledger["orphan_sessions"]] == ["failed"]  # the failed turn is still listed


@pytest.mark.slow
def test_every_attempt_of_a_phase_gets_the_stored_brief_and_never_the_plan_path(joined):
    script(joined, "example-1", fail=True)
    joined.declined()
    prompts = {row["label"]: json.loads(row["argv"][-1].splitlines()[-1]) for row in joined.calls()
               if row["label"].startswith("example")}
    stored = (joined.dir / "briefs" / "example.md").read_bytes()
    assert sorted(prompts) == ["example-1", "example-2"]
    for label, data in prompts.items():
        task = json.loads(data["task"])
        assert task["brief"].encode() == stored and data["edit_paths"] == ["hello.txt"]
        assert "docs/local-plan/plan.md" not in json.dumps(data) and "Follow the approved plan" not in data["task"]
    assert json.loads(prompts["example-2"]["task"])["feedback"]["failure"]
    assert "## Cross-cutting requirements\n\n- Touch only the approved files." in stored.decode()


@pytest.mark.slow
def test_a_failed_turn_that_never_settles_stops_the_run_with_no_second_turn(joined):
    script(joined, "example-1", fail=True)
    (joined.tmp / "unsettled-example-1").write_text("1")
    with pytest.raises(NeedsHuman, match=r"native session: the turn may still be running \(ses_"):
        joined.run()
    ledger = joined.ledger()
    attempts = ledger["phases"]["example"]["attempts"]
    assert ledger["state"] == "blocked" and ledger["interrupted"] is False and len(attempts) == 1
    attempt = attempts[0]
    assert attempt["outcome"] == "failed" and attempt["settled"] is False  # the cause stays visible
    assert attempt["stop"].startswith("native session: the turn may still be running (ses_")
    assert "result" not in attempt and "ref" not in attempt and ledger["head"] == ledger["anchor"]
    assert joined.settle.waits == [2] * 15  # 30 s of the fake clock
    assert example_calls(joined) == ["example-1"] and len(joined.calls()) == 1
    assert [row["outcome"] for row in joined.journal() if row["event"] == "turn.end"] == ["failed"]
    snapshot = json.loads((joined.dir / "supervision" / "example-1.json").read_text())
    assert snapshot["settled"] is False and snapshot["stage"] == "end"
    with pytest.raises(Blocked, match="this run stopped for a human decision"):
        joined.run(resume=True)  # refused, and no turn starts
    assert len(joined.calls()) == 1 and joined.ledger()["resumes"] == 0


@pytest.mark.slow
def test_a_controller_interrupted_while_polling_leaves_an_open_turn_and_the_resume_stops_at_the_gate(joined,
                                                                                                    monkeypatch):
    script(joined, "example-1", fail=True)
    (joined.tmp / "unsettled-example-1").write_text("1")

    def interrupt(cancel, seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(NativeController, "_settle_sleep", staticmethod(interrupt))
    with pytest.raises(KeyboardInterrupt):
        joined.run()
    ledger = joined.ledger()
    assert ledger["state"] == "blocked" and ledger["interrupted"] is True
    rows = [row for row in joined.journal() if row["task"] == "example-1"]
    assert [row["event"] for row in rows] == ["worktree", "turn.start", "session"]  # the turn is open: no turn.end
    monkeypatch.setattr(NativeController, "_settle_sleep", staticmethod(joined.sleep))
    asked = []

    def decline(gate, evidence):
        asked.append((gate, evidence))
        return gate not in ("publication", RECOVERY)

    monkeypatch.setattr(joined, "confirm", decline)
    calls = len(joined.calls())
    with pytest.raises(NeedsHuman, match="example-1"):
        joined.run(resume=True)
    assert asked[-1][0] == RECOVERY and [row["label"] for row in asked[-1][1]["turns"]] == ["example-1"]
    assert len(joined.calls()) == calls and joined.ledger()["resumes"] == 0  # no turn started


# -- Scenario: Budget spans attempts, through the real controller -------------------------------------------------

STEP = {"type": "step_finish", "sessionID": "SESSION", "part": {"reason": "tool-calls", "tokens": {
    "input": 10, "output": 5, "cache": {"read": 0}}}}


def enforce(joined, **limits):
    """The configuration with a `supervision` object; the preflight records it in the ledger's native facts."""
    seed = ({} if joined.seed is None else
            {"verify_seed": str(joined.seed), "verify_seed_sha256": verify_seed.digest(joined.seed)})
    joined.write_config(verify_path=joined.path, **seed,
                        supervision={"mode": "enforce", "probed_opencode_version": VERSION, **limits})


@pytest.mark.slow
def test_a_budget_used_by_earlier_attempts_limits_the_next_attempt_also_after_a_resume(installed):
    joined = installed
    enforce(joined, phase_max_requests=5)
    # attempt 1 completes with 3 requests and fails the trusted check; attempt 2 is interrupted after its first request
    script(joined, "example-1", edit="bad\n", events=[STEP, STEP])
    script(joined, "example-2", sleep=True)
    interrupt_when_ready(joined.tmp / "ready")
    with pytest.raises(KeyboardInterrupt):
        joined.run()
    first = json.loads((joined.dir / "supervision" / "example-1.json").read_text())
    assert first["own"]["requests"] == 3 and first["used"] == {"requests": 0, "seconds": 0, "output_tokens": 0}
    second = json.loads((joined.dir / "supervision" / "example-2.json").read_text())
    assert second["used"]["requests"] == 3  # attempt 2 got what was left
    # other limits are another installation: refused before anything starts
    calls = len(joined.calls())
    enforce(installed, phase_max_requests=50)
    with pytest.raises(Blocked, match="the installation changed since the interrupted run"):
        joined.run(resume=True)
    assert len(joined.calls()) == calls
    enforce(joined, phase_max_requests=5)
    # attempt 3 after the resume has 5 - 3 = 2 requests: its turn of two requests ends within them, one more would not
    script(joined, "example-3", events=[STEP])
    ledger = joined.resumed()
    assert ledger["state"] == "verified"
    third = json.loads((joined.dir / "supervision" / "example-3.json").read_text())
    assert third["used"]["requests"] == 3 and third["usage"]["requests"] == 5 and third["outcome"] == "completed"
    attempts = ledger["phases"]["example"]["attempts"]
    assert [a["number"] for a in attempts] == [1, 2, 3]
    assert ledger["native"]["verify_seed_sha256"] == verify_seed.digest(joined.seed)
    assert all((Path(a["worktree"]) / ".venv" / "pip.conf").is_file() for a in attempts)


# -- Scenarios: Recovery succeeds, Recovery fails, Salvage fails a check --------------------------------------
# These runs use no verification seed (it only makes every fresh tree install its requirements) and a first phase that
# may edit two files, so that an attempt and its seeded retry can each write one.

LIMIT = "Compaction summary reached the output token limit"


@pytest.fixture
def compacting(execution, repo, monkeypatch, tmp_path, request):
    return Joined(execution, repo, monkeypatch, tmp_path, request, seeded=False, wide=True)


def example(joined):
    """The calls of the first phase and what its worktree held before the worker did anything."""
    seen = [json.loads(line) for line in (joined.tmp / "seen.jsonl").read_text().splitlines()]
    return {row["label"]: row["seen"] for row in seen if row["label"].startswith("example")}


def tasks(joined):
    return {row["label"]: json.loads(json.loads(row["argv"][-1].splitlines()[-1])["task"])
            for row in joined.calls() if row["label"].startswith("example")}


def tree_digest(path):
    return {str(item.relative_to(path)): item.read_bytes() for item in sorted(Path(path).rglob("*"))
            if item.is_file() and ".git" not in item.relative_to(path).parts[:1]}


@pytest.mark.slow
def test_a_compaction_output_limit_failure_is_recovered_by_one_seeded_retry(compacting):
    joined = compacting
    joined.write_config(verify_path=joined.path, supervision={
        "mode": "enforce", "probed_opencode_version": VERSION, "phase_max_requests": 50, "phase_max_output_tokens": 500})
    script(joined, "example-1", files={"hello.txt": "after\n"}, events=[STEP, STEP], compaction=LIMIT)  # A, then the failure
    script(joined, "example-2", files={"extra.txt": "B\n"}, events=[STEP])  # B only: it must find A where it started
    ledger = joined.declined()
    one, two = ledger["phases"]["example"]["attempts"]
    assert (one["state"], one["outcome"], one["settled"], one.get("stop")) == ("failed", "compaction_failed", True, None)
    assert one["salvage"] == ["hello.txt"] and "result" not in one and "ref" not in one
    assert (two["state"], two["outcome"], two["seeded"]) == ("integrated", "completed", ["hello.txt"])
    assert "seeded" not in one and "salvage" not in two
    # attempt 2 saw A before it did anything, and no B; attempt 1 saw the base
    seen = example(joined)
    assert seen["example-1"] == {"hello.txt": "trusted\n", "extra.txt": None}
    assert seen["example-2"] == {"hello.txt": "after\n", "extra.txt": None}
    # the commit holds both
    integration = ledger["phases"]["example"]["integration"]
    assert git(joined.project, "show", f"{integration}:hello.txt") == "after"
    assert git(joined.project, "show", f"{integration}:extra.txt") == "B"
    assert git(joined.project, "diff", "--name-only", f"{one['base']}..{two['result']}").split() == [
        "extra.txt", "hello.txt"]
    # the brief is identical, and only the feedback differs
    prompts = tasks(joined)
    stored = (joined.dir / "briefs" / "example.md").read_bytes()
    assert prompts["example-1"]["brief"].encode() == stored == prompts["example-2"]["brief"].encode()
    assert prompts["example-1"]["feedback"] == ""
    feedback = prompts["example-2"]["feedback"]
    assert feedback["seeded_files"] == ["hello.txt"] and "compaction" in feedback["seeded_note"]
    assert "compaction failed" in feedback["failure"] and LIMIT in feedback["failure"]
    # the first worktree is unchanged: still A and nothing of B, and its evidence is under salvage
    first = Path(one["worktree"])
    assert tree_digest(first)["hello.txt"] == b"after\n" and not (first / "extra.txt").exists()
    assert git(first, "status", "--porcelain") == "M hello.txt"
    assert (joined.dir / "salvage" / "example-1" / "refs.txt").is_file()
    assert not (joined.dir / "evidence" / "example-1").exists()
    assert ledger["orphan_sessions"] == []  # a settled compaction failure left nothing running
    # the budgets add up: attempt 2 had what attempt 1 left, and the turns together are what the phase used
    first_snapshot = json.loads((joined.dir / "supervision" / "example-1.json").read_text())
    second_snapshot = json.loads((joined.dir / "supervision" / "example-2.json").read_text())
    assert first_snapshot["own"]["requests"] == 2 and first_snapshot["outcome"] == "compaction_failed"
    assert first_snapshot["own"]["output_tokens"] == 10
    assert second_snapshot["used"]["requests"] == first_snapshot["own"]["requests"]
    assert second_snapshot["used"]["output_tokens"] == first_snapshot["own"]["output_tokens"]
    assert second_snapshot["usage"]["requests"] == first_snapshot["own"]["requests"] + second_snapshot["own"]["requests"]
    # the journal: two turns, the second from a seeded worktree
    rows = [row for row in joined.journal() if row["task"] in ("example-1", "example-2")]
    assert [(row["task"], row["outcome"]) for row in rows if row["event"] == "turn.end"] == [
        ("example-1", "compaction_failed"), ("example-2", "completed")]
    assert [row["task"] for row in rows if row["event"] == "worktree" and row["outcome"] == "seeded"] == ["example-2"]
    assert [row["outcome"] for row in rows if row["event"] == "supervision" and row["phase"] == "salvage"] == ["accepted"]
    assert example_calls(joined) == ["example-1", "example-2"]


@pytest.mark.slow
def test_a_second_failure_ends_with_two_turns_and_a_message_that_is_not_the_limit_is_not_seeded(compacting):
    joined = compacting
    script(joined, "example-1", files={"hello.txt": "after\n"}, compaction="Compaction failed: the provider said no")
    script(joined, "example-2", files={"extra.txt": "B\n"}, compaction="Compaction failed: still no")
    with pytest.raises(Blocked, match=r"native session: compaction failed \(Compaction failed: still no\)"):
        joined.run()
    ledger = joined.ledger()
    one, two = ledger["phases"]["example"]["attempts"]
    assert ledger["state"] == "blocked" and (one["outcome"], two["outcome"]) == ("compaction_failed",) * 2
    assert "salvage" not in one and "seeded" not in two  # another message: an ordinary failed attempt, retried from nothing
    assert example(joined)["example-2"] == {"hello.txt": "trusted\n", "extra.txt": None}
    assert "seeded_files" not in tasks(joined)["example-2"]["feedback"]
    assert example_calls(joined) == ["example-1", "example-2"]  # the second failure ends the phase: no third turn
    assert [row["event"] for row in joined.journal() if row["task"].startswith("example")].count("turn.start") == 2
    assert not (joined.dir / "salvage").exists() and ledger["head"] == ledger["anchor"]
    assert (one["state"], two["state"]) == ("failed", "failed")


@pytest.mark.slow
def test_a_seeded_attempt_that_fails_again_is_not_salvaged_and_ends_the_phase(compacting):
    joined = compacting
    script(joined, "example-1", files={"hello.txt": "after\n"}, compaction=LIMIT)
    script(joined, "example-2", files={"extra.txt": "B\n"}, compaction=LIMIT)
    with pytest.raises(Blocked, match="native session: compaction failed"):
        joined.run()
    one, two = joined.ledger()["phases"]["example"]["attempts"]
    assert one["salvage"] == ["hello.txt"] and two["seeded"] == ["hello.txt"] and "salvage" not in two
    assert example_calls(joined) == ["example-1", "example-2"]
    assert [row["event"] for row in joined.journal() if row["task"] == "example-2"].count("turn.start") == 1
    assert not (joined.dir / "salvage" / "example-2").exists()


@pytest.mark.slow
def test_a_compaction_failure_that_never_settles_seeds_nothing(compacting):
    joined = compacting
    script(joined, "example-1", files={"hello.txt": "after\n"}, compaction=LIMIT)
    (joined.tmp / "unsettled-example-1").write_text("1")
    with pytest.raises(NeedsHuman, match=r"native session: the turn may still be running \(ses_"):
        joined.run()
    ledger = joined.ledger()
    (attempt,) = ledger["phases"]["example"]["attempts"]
    assert attempt["outcome"] == "unsettled" and attempt["settled"] is False and "salvage" not in attempt
    assert attempt["stop"].startswith("native session: the turn may still be running")
    assert example_calls(joined) == ["example-1"] and not (joined.dir / "salvage").exists()
    snapshot = json.loads((joined.dir / "supervision" / "example-1.json").read_text())
    assert snapshot["cause"] == "compaction_failed" and snapshot["outcome"] == "unsettled"
    assert [(row["label"], row["reason"]) for row in ledger["orphan_sessions"]] == [("example-1", "unsettled")]


@pytest.mark.parametrize("name, fields, refusal", [
    ("a changed shared ref", {"commands": ["git update-ref refs/heads/stray HEAD"]},
     r"native invariants: a shared ref changed"),
    ("a changed Git config", {"commands": ["git config user.name Changed"]}, r"native invariants: config changed"),
    ("an out-of-scope file", {"files": {"hello.txt": "after\n", "tests/requirements.txt": "other==2\n"}},
     "worker changed a path outside its approved scope"),
    ("a protected path", {"files": {"hello.txt": "after\n", ".tld/toolkit.yaml": "x\n"}},
     "worker changed a path outside its approved scope"),
])
@pytest.mark.slow
def test_salvage_is_refused_and_the_run_stops_for_a_human(compacting, name, fields, refusal):
    joined = compacting
    script(joined, "example-1", compaction=LIMIT, **fields)
    with pytest.raises(NeedsHuman, match=r"native salvage: refused, a human decides \(" + refusal):
        joined.run()
    ledger = joined.ledger()
    (attempt,) = ledger["phases"]["example"]["attempts"]  # a stop for a human is never retried
    assert ledger["state"] == "blocked" and attempt["outcome"] == "compaction_failed" and attempt["settled"] is True
    assert attempt["stop"].startswith("native salvage: refused") and "salvage" not in attempt
    assert "result" not in attempt and "ref" not in attempt and ledger["head"] == ledger["anchor"]
    assert example_calls(joined) == ["example-1"] and not (joined.tmp / "seen.jsonl").read_text().count("example-2")
    assert [row["outcome"] for row in joined.journal() if row["event"] == "supervision" and row["phase"] == "salvage"] == [
        "refused"]
    with pytest.raises(Blocked, match="this run stopped for a human decision"):
        joined.run(resume=True)  # a recorded stop is never resumed
    assert example_calls(joined) == ["example-1"]


def salvaged(repo):
    """A stub of the controller that holds the checked changes of attempt example-1, and the base they were made from."""
    project, pin = repo
    made = (Change("hello.txt", File(0o644, b"trusted\n"), File(0o644, b"after\n")),
            Change("extra.txt", None, File(0o644, b"B\n")))
    return SimpleNamespace(salvaged={"example-1": made}, repo=Repository(project, {})), pin[1]


def test_a_path_whose_base_content_moved_is_not_seeded(repo):
    stub, base = salvaged(repo)
    seeded = Implementation._seed(stub, {"label": "example-1"}, base)
    assert [change.path for change in seeded] == ["hello.txt", "extra.txt"] and stub.salvaged == {}  # used once
    assert Implementation._seed(stub, {"label": "example-1"}, base) == () and Implementation._seed(stub, {}, base) == ()
    project, _ = repo
    stub, _ = salvaged(repo)
    (project / "hello.txt").write_text("moved\n")
    git(project, "add", "hello.txt")
    git(project, "commit", "-qm", "moved")
    moved = git(project, "rev-parse", "HEAD")
    assert [change.path for change in Implementation._seed(stub, {"label": "example-1"}, moved)] == ["extra.txt"]
    stub, _ = salvaged(repo)
    (project / "extra.txt").write_text("exists\n")
    git(project, "add", "extra.txt")
    git(project, "commit", "-qm", "extra")
    assert Implementation._seed(stub, {"label": "example-1"}, git(project, "rev-parse", "HEAD")) == ()


def test_the_controller_refuses_salvaged_changes_outside_the_phase_scope(repo):
    stub, base = salvaged(repo)
    stub.salvaged = {}
    phase = Phase("example", (), ("hello.txt",), frozenset({"hello.txt"}), frozenset(), "", (), "standard", False, False)

    def result(*changes):
        return SimpleNamespace(salvage=changes)

    inside = Change("hello.txt", File(0o644, b"trusted\n"), File(0o644, b"after\n"))
    attempt = {"base": base, "label": "example-1"}
    Implementation._salvage(stub, phase, attempt, result(inside))
    assert attempt["salvage"] == ["hello.txt"] and "stop" not in attempt and stub.salvaged["example-1"] == (inside,)
    outside = Change("extra.txt", None, File(0o644, b"B\n"))
    attempt = {"base": base, "label": "example-2"}
    Implementation._salvage(stub, phase, attempt, result(inside, outside))
    assert attempt["stop"].startswith("native salvage: refused, a human decides (proposal is empty or outside its exact scope")
    assert "salvage" not in attempt and "example-2" not in stub.salvaged


@pytest.mark.slow
def test_a_compaction_failure_whose_model_identity_is_not_verified_is_not_salvaged(compacting):
    joined = compacting
    (joined.tmp / "noassistant").write_text("1")
    script(joined, "example-1", files={"hello.txt": "after\n"}, compaction=LIMIT)
    with pytest.raises(Blocked):  # a completed turn with this export is session_invalid: nothing is trusted
        joined.run()
    (attempt, *_) = joined.ledger()["phases"]["example"]["attempts"]
    assert attempt["identity"] == "unverified" and "salvage" not in attempt and not (joined.dir / "salvage").exists()


@pytest.mark.slow
def test_a_salvage_that_meets_bytes_it_cannot_read_is_a_refusal_for_a_human(compacting):
    joined = compacting
    script(joined, "example-1", compaction=LIMIT, commands=["printf '\\377' > hello.txt"])
    with pytest.raises(NeedsHuman, match="native salvage: refused, a human decides"):
        joined.run()
    (attempt,) = joined.ledger()["phases"]["example"]["attempts"]
    assert attempt["stop"].startswith("native salvage: refused") and example_calls(joined) == ["example-1"]
    assert [row["event"] for row in joined.journal() if row["task"] == "example-1"][-1] == "turn.end"
