"""The native deployment and trust boundary (plan 150, fix round 7).

The controller and the OpenCode server run in separate containers that share only the workspace directory and the
network namespace. These tests drive `NativeController` with a fake `opencode` that plays the server side: it sees only
the shared worktree root, needs the server password, and records what it was handed.

What the runner tests prove and do not prove:

- `test_verification_code_never_runs_outside_the_runner` uses a recording stand-in runner that never executes the
  command. It proves that the controller runs no verification, baseline, seed check or preparation command itself and
  hands each one to the runner in `worker-verify` mode with only a disposable tree and a private home. It proves no
  isolation: that is the runner's job.
- `test_a_kernel_isolating_runner_keeps_controller_state_out_of_reach` uses a minimal runner built on Linux user,
  mount, PID and network namespaces (`unshare`). It proves that verification code run through such a runner cannot
  write the journal, the supervision snapshots or the seed source, cannot read the controller's `/proc` entry and
  has no network. It runs only where unprivileged namespaces are available and is skipped elsewhere (the skip names
  why). It does not prove that a production runner is configured correctly; the deployment acceptance in
  docs/guides/opencode-native-run.md does.
"""
import base64
import json
import os
import shutil
import stat
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from conftest import ROOT
from tld.workers import native_config, opencode_run, progress
from tld.workers.local import Job, Kind, Role
from tld.workers.native import NativeController
from tld.workers.process import State
from tld.workers.repository import Blocked, Repository
from test_native_controller import FIXTURE, EXPORT, SESSION, build_config, env, git, wait_for  # noqa: F401

RUNNER = ROOT / "tests" / "fixtures" / "opencode-native" / "runner"
EVIDENCE = ROOT / "docs" / "plans" / "150" / "evidence"
PASSWORD = "fixture-server-password"
ALLOWED_VERIFY_ENV = {"HOME", "PATH", "LANG", "TMPDIR", "GIT_ALLOW_PROTOCOL", "OPENSPEC_TELEMETRY", "CI",
                      "TLD_WORKER_LIMITS", "TLD_VERIFY_SEED", "TLD_CACHE_DIR", "PIP_NO_INDEX", "PIP_FIND_LINKS"}

# A fake `opencode` driven by `plan.json` in its directory. It plays the server: with `root` it refuses a directory
# outside the shared worktree root, with `url` it reaches the run stream and the export over HTTP with the password.
CLIENT = r'''#!PYTHON
import base64, json, os, sys, urllib.request, urllib.error
HERE = HERE_DIR
plan = json.load(open(os.path.join(HERE, "plan.json")))
cwd = os.path.realpath(os.getcwd())
with open(os.path.join(HERE, "client.jsonl"), "a") as handle:
    handle.write(json.dumps({"argv": sys.argv[1:], "cwd": cwd, "env": dict(os.environ)}) + "\n")


def fetch(path):
    if not plan.get("url"):
        return None
    request = urllib.request.Request(plan["url"] + path)
    secret = os.environ.get("OPENCODE_PASSWORD")
    if secret is not None:
        request.add_header("Authorization", "Basic " + base64.b64encode(("opencode:" + secret).encode()).decode())
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=10) as answer:
            return answer.read()
    except urllib.error.HTTPError as error:
        sys.stderr.write("Error: %s %s\n" % (error.code, error.reason))
        sys.exit(1)


if plan.get("root") and not (cwd + os.sep).startswith(os.path.realpath(plan["root"]) + os.sep):
    sys.stderr.write("Error: directory not visible to the server\n")
    sys.exit(1)
if sys.argv[1] == "session":
    body = fetch("/export")
    export = json.loads(body) if body is not None else json.load(open(EXPORT_FILE))
    export["info"]["location"]["directory"] = cwd
    for name, value in plan.get("info", {}).items():
        export["info"][name] = value
    if plan.get("time"):
        export["info"]["time"].update(plan["time"])
    if plan.get("parts"):
        for message in export["messages"]:
            if message.get("type") == "assistant":
                message["content"].extend(plan["parts"])
                break
    if plan.get("foreign"):
        export["messages"][1]["model"] = {"id": "big", "providerID": "cloud"}
    if plan.get("drop_last"):
        export["messages"] = export["messages"][:-1]
    json.dump(export, sys.stdout)
    sys.exit(0)
if plan.get("edit"):
    open("a.txt", "w").write(plan["edit"])
seen = open("a.txt").read() if os.path.exists("a.txt") else "missing"
if plan.get("tamper"):
    open("a.txt", "w").write("tampered\n")
if plan.get("restore"):  # rewrite the file under review, then put the same bytes back
    original = open("a.txt").read()
    open("a.txt", "w").write("tampered\n")
    open("a.txt", "w").write(original)
body = fetch("/run")
lines = (body.decode() if body is not None else open(FIXTURE_FILE).read()).splitlines(True)
sid = SESSION_ID
if plan.get("stream") == "report":
    role = sys.argv[sys.argv.index("--agent") + 1][len("tld-"):]
    text = "Read a.txt: %s\nAGENT-REPORT %s at=implement_phase verdict=pass blocking=0 non_blocking=0" % (
        seen.strip(), role)
    lines = [lines[0], json.dumps({"type": "text", "sessionID": sid, "part": {"type": "text", "text": text}}) + "\n",
             lines[-1]]
elif plan.get("stream") == "late_session":  # only the last line names the session, and it has no newline
    lines = [json.dumps({"type": "step_start", "part": {"type": "step-start"}}) + "\n",
             json.dumps({"type": "text", "part": {"type": "text", "text": "done"}}) + "\n",
             json.dumps({"type": "step_finish", "sessionID": sid, "part": {"type": "step-finish", "reason": "stop"}})]
elif plan.get("stream") == "nameless_tool":
    tool = json.dumps({"type": "tool_use", "sessionID": sid, "part": {"type": "tool", "sessionID": sid,
                       "state": {"status": "completed", "input": {}, "output": ""}}}) + "\n"
    lines = [lines[0], tool] + lines[1:]
sys.stdout.write("".join(lines))
sys.stdout.flush()
'''


def client(env, **plan):
    exe = env.tmp / "client"
    if not exe.exists():
        exe.write_text(CLIENT.replace("PYTHON", sys.executable).replace("HERE_DIR", repr(str(env.tmp)))
                       .replace("FIXTURE_FILE", repr(str(FIXTURE))).replace("EXPORT_FILE", repr(str(EXPORT)))
                       .replace("SESSION_ID", repr(SESSION)))
        exe.chmod(0o755)
    (env.tmp / "plan.json").write_text(json.dumps(plan))
    return str(exe)


def client_calls(env):
    path = env.tmp / "client.jsonl"
    return [json.loads(row) for row in path.read_text().splitlines()] if path.exists() else []


def recording_runner(tmp_path):
    """A runner that records each invocation and runs nothing: what the controller hands over, never isolation."""
    log = tmp_path / "runner-calls.jsonl"
    path = tmp_path / "recording-runner"
    path.write_text(f"""#!{sys.executable}
import json, os, sys
with open({str(log)!r}, "a") as handle:
    handle.write(json.dumps({{"argv": sys.argv[1:], "cwd": os.getcwd(), "env": dict(os.environ)}}) + "\\n")
""")
    path.chmod(0o755)
    return path, log


def seeded(env):
    """A verification seed whose scripts would write controller state if they ran outside the runner."""
    from test_verify_seed import make_seed
    from tld.workers import verify_seed
    marker = env.state / "seed-ran"
    script = f"#!/bin/sh\nprintf x >> {marker}\nprintf x >> {env.state / 'native-journal.jsonl'}\n"
    seed = make_seed(env.tmp / "seed", **{"prepare-repo": script, "prepare-env": script})
    return {"verify_seed": seed, "verify_seed_sha256": verify_seed.digest(seed)}, marker


# -- 1. every repository command runs through the administrator-provisioned runner --------------------------


def test_native_controller_without_a_runner_fails_closed(env):
    with pytest.raises(Blocked, match="administrator-provisioned runner"):
        env.make(runner=None)
    data = {**env.data, "executable": env.data["executable"]}
    for value in ("relative/runner", str(env.tmp / "missing-runner")):
        with pytest.raises(Blocked, match="runner"):
            NativeController(env.repo, build_config({**data, "runner": value}), state=env.state, run_id="run1",
                             parallelism=1, feature="feature")


def test_verification_code_never_runs_outside_the_runner(env, monkeypatch):
    monkeypatch.setenv("OPENCODE_PASSWORD", PASSWORD)
    runner, log = recording_runner(env.tmp)
    seed, marker = seeded(env)
    journal = env.state / "native-journal.jsonl"
    native_config.append(journal, {"v": 1, "event": "resume", "run": "run1"})
    before = journal.read_bytes()
    payload = (f"printf x >> {journal}; printf x > {env.state / 'payload-ran'}; "
               f"cat /proc/{os.getpid()}/environ > {env.state / 'environ'}")
    with env.make(runner=str(runner), **seed) as controller:
        evidence = controller.verify_commands(env.base, "fast", [payload])
    assert journal.read_bytes() == before and not marker.exists()
    assert not (env.state / "payload-ran").exists() and not (env.state / "environ").exists()
    assert evidence[0].exit.state == State.COMPLETED  # the stand-in runs nothing and exits 0
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    commands = [" ".join(call["argv"][6:]) for call in calls]
    assert len(calls) == 3 and "prepare-repo" in commands[0] and "prepare-env" in commands[1]
    assert payload in commands[2]
    state, seed_source = env.state.resolve(), Path(seed["verify_seed"]).resolve()
    for call in calls:
        mode, project, home, guard, port, dashes = call["argv"][:6]
        assert (mode, guard, port, dashes) == ("worker-verify", "-", "-", "--")
        for path in (Path(project).resolve(), Path(home).resolve()):
            assert not path.is_relative_to(state) and not path.is_relative_to(seed_source)
            assert not path.is_relative_to(env.project.resolve())
        assert set(call["env"]) <= ALLOWED_VERIFY_ENV, set(call["env"]) - ALLOWED_VERIFY_ENV
        assert PASSWORD not in json.dumps(call)


def test_the_worktree_preparation_runs_through_the_runner(env):
    runner, log = recording_runner(env.tmp)
    seed, marker = seeded(env)
    with env.make(runner=str(runner), executable=client(env, edit="after\n"), **seed) as controller:
        result = controller.execute(env.job("p1-1"))
    assert not marker.exists()
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert len(calls) == 1 and calls[0]["argv"][0] == "worker-verify"
    assert "prepare-env" in " ".join(calls[0]["argv"][6:]) and calls[0]["argv"][1] == result.workspace


def kernel_runner(tmp_path, protected):
    """A minimal isolating runner for the test: new user, mount, PID and network namespaces; `protected` read-only."""
    path = tmp_path / "unshare-runner"
    binds = " ".join(f'mount --bind "{p}" "{p}" && mount -o remount,bind,ro "{p}" &&' for p in protected)
    path.write_text(f"""#!/bin/sh
set -eu
[ "$1" = worker-verify ] && [ "$6" = -- ] || exit 125
home=$3
shift 6
exec /usr/bin/unshare --user --map-root-user --mount --pid --fork --mount-proc --net /bin/sh -c \\
  '{binds} cd "$0" && exec "$@"' "$home" "$@"
""")
    path.chmod(0o755)
    return path


def _namespaces_available():
    if not Path("/usr/bin/unshare").exists():
        return False
    done = subprocess.run(["/usr/bin/unshare", "--user", "--map-root-user", "--mount", "--pid", "--fork",
                           "--mount-proc", "--net", "/bin/true"], capture_output=True, timeout=30)
    return done.returncode == 0


@pytest.mark.skipif(not _namespaces_available(), reason="unprivileged user namespaces are not available here")
def test_a_kernel_isolating_runner_keeps_controller_state_out_of_reach(env, tmp_path):
    seed, marker = seeded(env)
    journal = env.state / "native-journal.jsonl"
    native_config.append(journal, {"v": 1, "event": "resume", "run": "run1"})
    (env.state / "supervision").mkdir()
    snapshot = env.state / "supervision" / "p1-1.json"
    snapshot.write_text("{}")
    before = (journal.read_bytes(), snapshot.read_bytes(), (Path(seed["verify_seed"]) / "wheels" / "a.whl").read_bytes())
    runner = kernel_runner(tmp_path, [env.state, seed["verify_seed"]])
    attempts = [f"printf x >> {journal}", f"printf x > {snapshot}", f"printf x >> {seed['verify_seed']}/wheels/a.whl",
                f"cat /proc/{os.getpid()}/environ", "exec 3<>/dev/tcp/127.0.0.1/22 || python3 -c "
                "'import socket; socket.create_connection((\"127.0.0.1\", 9), 1)'"]
    no_seed = {"verify_seed": None, "verify_seed_sha256": None}
    with env.make(runner=str(runner), **no_seed) as controller:
        evidence = controller.verify_commands(env.base, "fast", attempts)
    assert [row.exit.state for row in evidence] == [State.FAILED] * len(attempts), [r.exit for r in evidence]
    assert (journal.read_bytes(), snapshot.read_bytes(),
            (Path(seed["verify_seed"]) / "wheels" / "a.whl").read_bytes()) == before
    with env.make(runner=str(runner), **no_seed) as controller:  # the same runner does run an ordinary check
        assert controller.verify_commands(env.base, "fast", ["grep -qx before a.txt"])[0].exit.state == State.COMPLETED


# -- 2. the server password reaches the OpenCode clients and nothing else -----------------------------------


class _Server(ThreadingHTTPServer):
    daemon_threads = True


def auth_server(export):
    seen = []
    stream = FIXTURE.read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            expected = "Basic " + base64.b64encode(f"opencode:{PASSWORD}".encode()).decode()
            ok = self.headers.get("Authorization") == expected
            seen.append((self.path, ok))
            body = stream if self.path == "/run" else json.dumps(export).encode()
            self.send_response(200 if ok else 401)
            self.end_headers()
            if ok:
                self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = _Server(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, seen


@pytest.mark.parametrize("password", [PASSWORD, None, "wrong"])
def test_the_clients_authenticate_with_the_server_password(env, monkeypatch, password):
    server, seen = auth_server(json.loads(EXPORT.read_text()))
    try:
        if password is None:
            monkeypatch.delenv("OPENCODE_PASSWORD", raising=False)
        else:
            monkeypatch.setenv("OPENCODE_PASSWORD", password)
        url = f"http://127.0.0.1:{server.server_address[1]}"
        with env.make(executable=client(env, edit="after\n", url=url)) as controller:
            result = controller.execute(env.job("p1-1"))
            checks = controller.verify_commands(env.base, "fast", ['test -z "${OPENCODE_PASSWORD+set}"'])
    finally:
        server.shutdown()
        server.server_close()
    if password == PASSWORD:
        assert result.outcome == "completed" and result.identity == "verified" and result.commit
        assert seen and all(ok for _, ok in seen) and {path for path, _ in seen} == {"/run", "/export"}
    else:
        assert result.outcome != "completed" and result.commit is None
        assert seen and not any(ok for _, ok in seen)
    assert checks[0].exit.state == State.COMPLETED  # a verification command never sees the password
    for call in client_calls(env):
        assert call["env"].get("OPENCODE_PASSWORD") == password
        assert set(call["env"]) - {"OPENCODE_PASSWORD"} <= set(opencode_run.ENVIRONMENT) | {"TERM", "NO_COLOR", "CI", "LC_CTYPE"}  # LC_CTYPE: Python coercion
    if password:
        text = (env.state / "native-journal.jsonl").read_text() + json.dumps([result.stop, result.exit.reason])
        assert password not in text


def test_only_the_server_authentication_variable_is_forwarded(monkeypatch):
    monkeypatch.setenv("OPENCODE_PASSWORD", PASSWORD)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-should-not-pass")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "should-not-pass")
    monkeypatch.setenv("OPENCODE_CONFIG", "/elsewhere")
    config = None  # neither function reads the configuration
    assert "OPENCODE_PASSWORD" not in opencode_run.environment(config)
    client_env = opencode_run.client_environment(config)
    assert client_env["OPENCODE_PASSWORD"] == PASSWORD
    assert set(client_env) - {"OPENCODE_PASSWORD"} == set(opencode_run.environment(config))


# -- 3. role and review snapshots live in the shared workspace ----------------------------------------------


def proposed(env, text="proposed\n"):
    (env.project / "a.txt").write_text(text)
    git(env.project, "commit", "-qam", "proposal")
    commit = git(env.project, "rev-parse", "HEAD")
    git(env.project, "reset", "-q", "--hard", env.base)
    return commit


def test_a_required_review_role_reads_the_proposed_revision_in_the_shared_workspace(env):
    commit = proposed(env)
    repo = Repository(env.project, {"roles": {"required": [{"role": "code-reviewer", "at": ["implement_phase"]}]}})
    exe = client(env, root=env.data["worktree_root"], stream="report")
    controller = NativeController(repo, build_config({**env.data, "executable": exe}), state=env.state,
                                  run_id="run1", parallelism=1, feature="feature")
    with controller:
        gate = controller.required_roles(ROOT / "roles", "implement_phase", commit, against=env.base)
    assert gate.passed, gate.messages
    assert gate.results[0].report.startswith("Read a.txt: proposed\n")
    call = client_calls(env)[0]
    root = Path(env.data["worktree_root"]).resolve()
    assert Path(call["cwd"]).is_relative_to(root) and not Path(call["cwd"]).exists()
    assert not Path(call["cwd"]).is_relative_to(root / "run1" / "p1-1")
    leftovers = [p for p in root.rglob("*") if p.is_file()]
    assert leftovers == []  # the snapshot is removed after the turn


def test_a_review_snapshot_changed_during_the_turn_fails_closed(env):
    commit = proposed(env)
    with env.make(executable=client(env, root=env.data["worktree_root"], tamper=True)) as controller:
        result = controller.execute(Job(Kind.REVIEW, commit, "Review it", "standard"))
    assert result.outcome == "failed" and result.report == ""
    assert result.exit.reason == "native review: the snapshot changed during the turn"
    assert not Path(client_calls(env)[0]["cwd"]).exists()


def test_a_review_snapshot_rewritten_and_restored_during_the_turn_fails_closed(env):
    commit = proposed(env)
    with env.make(executable=client(env, root=env.data["worktree_root"], restore=True)) as controller:
        result = controller.execute(Job(Kind.REVIEW, commit, "Review it", "standard"))
    assert result.outcome == "failed" and result.exit.reason == "native review: the snapshot changed during the turn"


def test_a_snapshot_directory_swapped_for_a_link_is_never_followed(tmp_path):
    from tld.workers.repository import File
    top = tmp_path / "top"
    outside = tmp_path / "outside"
    top.mkdir()
    outside.mkdir()
    (top / "pkg").symlink_to(outside)
    fd = os.open(top, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(Blocked, match="unsafe snapshot directory"):
            NativeController._put_file(fd, "pkg/x.txt", File(0o644, b"data"))
    finally:
        os.close(fd)
    assert list(outside.iterdir()) == []


def test_a_review_turn_whose_export_shows_a_violation_is_contained(env):
    commit = proposed(env)
    with env.make(executable=client(env, root=env.data["worktree_root"], parts=[WEBFETCH])) as controller:
        result = controller.execute(Job(Kind.REVIEW, commit, "Review it", "standard"))
    assert result.outcome == "capability_violation" and result.report == ""
    assert "forbidden action (webfetch" in result.stop


# -- 4. one terminal evidence for success and for settlement -------------------------------------------------


@pytest.mark.parametrize("name", ["p1env-export.json", "p2ok-export.json", "p3ok-export.json", "p4read-export.json"])
def test_the_captured_successful_exports_confirm(name):
    data = json.loads((EVIDENCE / name).read_text())
    session, cwd = data["info"]["id"], data["info"]["location"]["directory"]
    assert opencode_run.settled(data, session, cwd)
    opencode_run.confirm(None, session, cwd=cwd, env={}, data=data)


@pytest.mark.parametrize("name", ["p2cancelgen-export-1.json", "p2cancelshell-export-3.json", "p2failed-export.json",
                                  "p3fail-export.json", "p2killed-export-1.json"])
def test_the_captured_unsuccessful_exports_never_confirm(name):
    data = json.loads((EVIDENCE / name).read_text())
    session, cwd = data["info"]["id"], data["info"]["location"]["directory"]
    with pytest.raises(opencode_run.SessionInvalid):
        opencode_run.confirm(None, session, cwd=cwd, env={}, data=data)
    assert opencode_run.settled(data, session, cwd) is (name != "p2killed-export-1.json")


@pytest.mark.slow
@pytest.mark.parametrize("plan", [{"drop_last": True}, {"time": {"idle": 1}}, {"info": {"outcome": "failed"}}])
def test_a_completed_turn_without_terminal_success_evidence_is_no_proposal(env, plan):
    with env.make(executable=client(env, edit="after\n", **plan)) as controller:
        result = controller.execute(env.job("p1-1"))
    assert result.outcome == "session_invalid" and result.commit is None


# -- 5. the checkpoint line never blocks the controller -----------------------------------------------------


class BlockedStderr:
    def __init__(self):
        self.release = threading.Event()
        self.entered = threading.Event()

    def write(self, text):
        self.entered.set()
        self.release.wait()
        return len(text)

    def flush(self):
        self.release.wait()


@pytest.mark.slow
def test_a_blocked_notification_consumer_never_holds_up_cancel_or_shutdown(env, monkeypatch):
    stderr = BlockedStderr()
    monkeypatch.setattr(sys, "stderr", stderr)
    env.mode("first_sleep")
    finished = threading.Event()
    box = {}

    def drive():
        with env.make(supervision=progress.Limits(assess_seconds=1)) as controller:
            handle = controller.start(env.job("p1-1"))
            assert wait_for(lambda: (env.tmp / "ready").exists())
            assert stderr.entered.wait(15)
            handle.cancel()
            box["result"] = handle.result()
        finished.set()

    worker = threading.Thread(target=drive, daemon=True)
    worker.start()
    try:
        assert finished.wait(30), "cancel or shutdown waited for a blocked notification consumer"
    finally:
        stderr.release.set()
        worker.join(30)
    assert box["result"].outcome == "cancelled"
    assert [row["outcome"] for row in env.journal() if row["event"] == "supervision"][:1] == ["assess"]


# -- 7. a violation found late, or evidence that cannot be read, ends contained -----------------------------


WEBFETCH = {"type": "tool", "name": "webfetch", "state": {"status": "completed", "input": {"url": "x"}}}


def test_a_violation_in_the_export_of_a_late_named_session_is_contained(env):
    with env.make(executable=client(env, edit="after\n", stream="late_session", parts=[WEBFETCH])) as controller:
        result = controller.execute(env.job("p1-1"))
    assert result.session == SESSION
    assert result.outcome == "capability_violation" and result.commit is None and "forbidden action" in result.stop


def test_a_foreign_model_keeps_the_violation_text(env):
    with env.make(executable=client(env, edit="after\n", parts=[WEBFETCH], foreign=True)) as controller:
        result = controller.execute(env.job("p1-1"))
    assert result.outcome in ("capability_violation", "rejected_capability") and result.commit is None
    assert "forbidden action (webfetch" in result.stop and "outside local_models (cloud/big" in result.stop


def test_a_completed_tool_without_a_name_is_a_violation(env, tmp_path):
    nameless = {"type": "tool", "state": {"status": "completed", "input": {}}}
    assert progress.export_violation({"messages": [{"type": "assistant", "content": [nameless]}]}, tmp_path)
    with env.make(executable=client(env, edit="after\n", stream="nameless_tool")) as controller:
        result = controller.execute(env.job("p1-1"))
    assert result.outcome == "capability_violation" and result.commit is None


def test_an_export_check_that_fails_is_contained(env, monkeypatch):
    def broken(data, cwd):
        raise RuntimeError("unreadable export")

    monkeypatch.setattr(progress, "export_violation", broken)
    with env.make(executable=client(env, edit="after\n")) as controller:
        result = controller.execute(env.job("p1-1"))
    assert result.outcome == "capability_violation" and result.commit is None
    assert "capability check could not read the export" in result.stop


@pytest.mark.parametrize("tool", ["mcp_fetch", "invalid", ""])
def test_an_unreadable_completed_event_of_a_tool_outside_the_allowlist_is_a_violation(tmp_path, tool):
    monitor = progress.Monitor(progress.Limits(), cwd=tmp_path, clock=lambda: 0.0)
    line = ('{"type":"tool_use","part":{"type":"tool","tool":"%s","state":{"status":"completed",'
            '"input":{"url":"x"}} BROKEN\n' % tool)
    assert monitor.feed(line.encode()) == progress.CAPABILITY_VIOLATION
    allowed = progress.Monitor(progress.Limits(), cwd=tmp_path, clock=lambda: 0.0)
    assert allowed.feed(line.replace('"tool":"%s"' % tool, '"tool":"read"').encode()) == ""


def test_a_cancel_never_retypes_a_violation_found_in_the_export(env):
    exe = client(env, parts=[WEBFETCH])
    # the client streams its first line and waits: the run is cancelled, the export then shows the violation
    sleeper = env.tmp / "sleeper"
    sleeper.write_text(f"#!/bin/sh\nif [ \"$1\" = session ]; then exec {exe} \"$@\"; fi\n"
                       f"head -n 1 {FIXTURE}\n: > {env.tmp / 'ready'}\nexec sleep 120\n")
    sleeper.chmod(0o755)
    with env.make(executable=str(sleeper)) as controller:
        handle = controller.start(env.job("p1-1"))
        assert wait_for(lambda: (env.tmp / "ready").exists())
        handle.cancel()
        result = handle.result()
    assert result.exit.state == State.CANCELLED
    assert result.outcome == "capability_violation" and "forbidden action" in result.stop
