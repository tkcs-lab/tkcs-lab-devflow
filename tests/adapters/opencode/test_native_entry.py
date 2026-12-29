"""The native entry of `implement.py`: runtime selection, preflight before any ledger, resume and end-to-end runs.

The end-to-end tests use the real `run`, the real `NativeController`, real Git and a fake `opencode` executable that
prints the recorded run events (one fixed session id) and a grammar-conformant report text.
"""
import copy
import hashlib
import json
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import ROOT
from plan_contract_support import reseal
from test_implement import FakeGitHub as LegacyGitHub, execution  # noqa: F401
from test_plan import BRANCH, git, repo  # noqa: F401
from test_plan_contract_controller import FakeGitHub, execution_text, plan_file_args
from test_plan_contract_controller import v2_text as plan_v2_text
from test_worker import runner_fixture  # noqa: F401

import implement
import tld
from tld.implementation.controller import Implementation
from tld.implementation.ledger import Ledger
from tld.install import assets as assets_tree, state as assets_state, tree
from tld.plan import local
from tld.workers import native_config, native_preflight
from tld.workers.native import NativeController
from tld.workers.repository import Blocked

FIXTURES = ROOT / "tests" / "fixtures" / "opencode-native"
SESSION = "ses_d681ff110ffeSYpk0RVZ3q0wdv"  # the id inside the recorded run events
VERSION = "2.6.4"
MODEL = "bifrost/local-coder"

FAKE = r'''#!PYTHON
import json, os, re, sys, time
HERE = HERE_DIR
VERSION = VERSION_TEXT
lines = open(FIXTURE_FILE).read().splitlines(True)
export = json.load(open(EXPORT_FILE))
SID = export["info"]["id"]
if sys.argv[1:] == ["--version"]:
    print(VERSION)
    sys.exit(0)
if sys.argv[1] == "session":
    export["info"]["location"]["directory"] = os.getcwd()
    json.dump(export, sys.stdout)
    sys.exit(0)
mode = open(os.path.join(HERE, "mode")).read().strip()
with open(os.path.join(HERE, "calls.jsonl"), "a") as handle:
    handle.write(json.dumps({"argv": sys.argv[1:], "mode": mode}) + "\n")


def ready():
    open(os.path.join(HERE, "ready"), "w").write("1")


def out(text):
    sys.stdout.write(text)
    sys.stdout.flush()


if mode == "sleep":
    ready()
    time.sleep(120)
if mode == "first_sleep":
    out(lines[0])
    ready()
    time.sleep(120)
if mode == "first_fail":
    out(lines[0])
    sys.exit(1)
data = json.loads(sys.argv[-1].splitlines()[-1])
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
out(lines[0])
out(json.dumps({"type": "text", "sessionID": SID, "part": {"type": "text", "sessionID": SID, "text": text}}) + "\n")
out(lines[-1])
'''


class Quiet(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_error(404)

    def log_message(self, *args):
        pass


def serve(request):
    server = ThreadingHTTPServer(("127.0.0.1", 0), Quiet)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()

    def stop():
        server.shutdown()
        server.server_close()

    request.addfinalizer(stop)
    return server.server_address[1]


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def digest(path):
    path = Path(path)
    result = hashlib.sha256()
    for item in sorted(path.rglob("*")):
        result.update(str(item.relative_to(path)).encode())
        if item.is_file() and not item.is_symlink():
            result.update(item.read_bytes())
    return result.hexdigest()


@pytest.fixture(autouse=True)
def keep_sigint_disposition():
    """`interrupt_when_ready` may replace the SIGINT handler; give the next test the one it started with."""
    before = signal.getsignal(signal.SIGINT)
    yield
    signal.signal(signal.SIGINT, before)


def interrupt_when_ready(ready, seconds=60):
    """What Ctrl-C does: a SIGINT for the main thread, once the fake has started its long turn.

    A process started from a non-interactive background shell (`cmd &`, a CI step) inherits SIGINT as ignored and
    Python then installs no handler, so the signal would do nothing and the fake's turn would run into its deadline.
    """
    signal.signal(signal.SIGINT, signal.default_int_handler)
    main = threading.main_thread().ident

    def go():
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if ready.exists():
                signal.pthread_kill(main, signal.SIGINT)
                return
            time.sleep(0.02)

    threading.Thread(target=go, daemon=True).start()


CROSS_CUTTING = "\n### 3.1 Cross-cutting requirements\n\n- Touch only the approved files.\n"


def native_base():
    """The execution plan with the cross-cutting requirements subsection that a native brief needs."""
    base = execution_text()
    old = "Display the example first, with its description on the next line.\n"
    assert base.count(old) == 1
    return base.replace(old, old + CROSS_CUTTING)


def v2_text(*args, **kwargs):
    """The native fixtures' plan: the shared version 2 plan plus the cross-cutting subsection."""
    return plan_v2_text(*args, **{"base": native_base(), **kwargs})


class Native:
    def __init__(self, execution, repo, monkeypatch, tmp_path, request):
        args, self.ledger_file, self.sha = plan_file_args(execution, repo, monkeypatch, v2_text())
        self.tmp, self.project, self.pin = tmp_path, args.project, repo[1]
        self.root, self.ident = args.state_dir, args.approval
        self.dir = self.ledger_file.parent
        self.port = serve(request)
        self.exe = tmp_path / "bin" / "opencode"
        self.exe.parent.mkdir()
        self.exe.write_text(FAKE.replace("PYTHON", sys.executable).replace("HERE_DIR", repr(str(tmp_path)))
                            .replace("VERSION_TEXT", repr(VERSION))
                            .replace("FIXTURE_FILE", repr(str(FIXTURES / "run-events.jsonl")))
                            .replace("EXPORT_FILE", repr(str(FIXTURES / "session-export.json"))))
        self.exe.chmod(self.exe.stat().st_mode | stat.S_IXUSR)
        self.mode("ok")
        self.wt = tmp_path / "trees"
        self.assets = tmp_path / "assets"
        self.install()
        self.data = dict(version=1, server=f"http://127.0.0.1:{self.port}", executable=str(self.exe),
                         opencode_version=VERSION, models={level: MODEL for level in ("fast", "standard", "strong")},
                         local_models=[MODEL], agents={"implement": "tld-implementer", "review": "tld-code-reviewer"},
                         worktree_root=str(self.wt), assets_dir=str(self.assets), verify_path="/usr/bin:/bin",
                         deadline_seconds=120, stall_seconds=120, verify_seconds=120, max_parallel=1,
                         runner=str(FIXTURES / "runner"))
        self.config_file = tmp_path / "native.json"
        self.write_config()
        self.args = SimpleNamespace(**{**vars(args), "runtime": "native", "native_config": self.config_file,
                                       "resume": False, "sandbox": None, "model_config": None, "parallelism": 1})
        self.gates, self.factory_calls = [], []
        self.github = FakeGitHub()

    def mode(self, text):
        (self.tmp / "mode").write_text(text)
        (self.tmp / "ready").unlink(missing_ok=True)

    def install(self, version=None):
        shutil.rmtree(self.assets, ignore_errors=True)
        self.assets.mkdir(mode=0o755)
        tree.apply(self.assets, assets_tree.build(), version or tld.__version__)

    def write_config(self, **over):
        self.config_file.write_text(json.dumps({**self.data, **over}))

    def config(self):
        return native_config.load(self.config_file, project=self.project, state=self.root)

    def confirm(self, gate, evidence):
        self.gates.append(gate)
        return gate != "publication"

    def factory(self, *args, **kwargs):
        self.factory_calls.append(kwargs)
        return NativeController(*args, **kwargs)

    def run(self, **over):
        args = SimpleNamespace(**{**vars(self.args), **over})
        return implement.run(args, remote_factory=lambda *a: self.github, confirm=self.confirm,
                             native_factory=self.factory)

    def declined(self, **over):
        """A complete execution ends at the declined publication gate, with the ledger `verified`."""
        with pytest.raises(Blocked, match="did not authorize publication"):
            self.run(**over)
        return self.ledger()

    def resumed(self, **over):
        """A resume ends at `verified`: no publication gate, no remote write; publication is --resume-publication."""
        before = len(self.gates)
        assert self.run(resume=True, **over) is None
        assert "publication" not in self.gates[before:]
        assert self.github.branch == self.github.start
        return self.ledger()

    def ledger(self):
        return json.loads(self.ledger_file.read_bytes())

    def journal(self):
        return native_config.read(self.dir / "native-journal.jsonl")

    def no_ledger(self):
        assert not self.dir.exists()


@pytest.fixture
def cross_execution(monkeypatch, request):
    """The manual-route `execution` fixture, its plan with the cross-cutting subsection a native brief needs. Ask for
    it before `nat`: the fixture value is built once, here, with the patched plan."""
    import test_implement
    old = "Display the example first, with its description on the next line.\n"
    monkeypatch.setattr(test_implement, "PLAN", test_implement.PLAN.replace(old, old + CROSS_CUTTING))
    return request.getfixturevalue("execution")


@pytest.fixture
def nat(execution, repo, monkeypatch, tmp_path, request):
    return Native(execution, repo, monkeypatch, tmp_path, request)


# -- runtime selection ----------------------------------------------------------------------------


def test_default_runtime_is_legacy(execution, monkeypatch):
    seen = []
    with monkeypatch.context() as patch:
        patch.setattr(implement, "run", lambda args, **kw: seen.append(args) or (
            SimpleNamespace(url="u", head="h"), "observed_complete"))
        patch.setattr(sys.stdin, "isatty", lambda: True)
        patch.setattr(sys.stdout, "isatty", lambda: True)
        base = ["--project", "p", "--state-dir", "s", "--approval", "a" * 32, "--branch", BRANCH]
        assert implement.main(base) == 0
    assert (seen[0].runtime, seen[0].native_config, seen[0].resume) == ("legacy", None, False)

    args, ledger_file, _ = execution
    legacy = SimpleNamespace(**{**vars(args), "runtime": "legacy", "native_config": None, "resume": False})

    class Marker(Exception):
        pass

    def runtime(*a, **k):
        raise Marker

    def boom(*a, **k):
        raise AssertionError("the native controller belongs to the native runtime")

    with pytest.raises(Marker):  # the legacy path reaches its runtime factory
        implement.run(legacy, runtime_factory=runtime, remote_factory=lambda *a: LegacyGitHub(), native_factory=boom)
    legacy.native_config = Path("native.json")
    with pytest.raises(Blocked, match="--native-config and --resume need --runtime native"):
        implement.run(legacy, runtime_factory=runtime, native_factory=boom)


def test_main_native_resume_without_pull_request_reports_verified_run(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(implement, "run", lambda args, **kw: seen.append(args) or None)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    base = ["--project", "p", "--state-dir", "s", "--approval", "a" * 32, "--branch", BRANCH]
    assert implement.main([*base, "--runtime", "native", "--resume"]) == 0
    out = capsys.readouterr()
    assert out.out == "Run verified. Publish with --resume-publication.\n"
    assert out.err == ""
    assert (seen[0].runtime, seen[0].resume) == ("native", True)


def test_native_without_a_runner_fails_closed_before_the_approval_and_the_ledger(nat, monkeypatch):
    """Every verification and preparation command runs through the administrator-provisioned runner: a native run
    without one is refused before the approval is read and before any ledger exists. No variable replaces it."""
    used = []
    real = implement.load_approved
    monkeypatch.setattr(implement, "load_approved", lambda *a, **k: used.append(a) or real(*a, **k))
    monkeypatch.setenv("TLD_NATIVE_RUNNER", str(FIXTURES / "runner"))
    data = {key: value for key, value in nat.data.items() if key != "runner"}
    nat.config_file.write_text(json.dumps(data))
    with pytest.raises(Blocked, match="native config: runner is missing or invalid"):
        nat.run()
    nat.write_config(runner="relative/runner")
    with pytest.raises(Blocked, match="native config: runner"):
        nat.run()
    assert used == []
    nat.no_ledger()


def test_native_refuses_legacy_options(nat):
    for option in ("sandbox", "model_config"):
        with pytest.raises(Blocked, match="--sandbox and --model-config belong to the legacy runtime"):
            nat.run(**{option: nat.tmp / "x"})
    nat.no_ledger()


def test_native_requires_config_and_title(nat):
    with pytest.raises(Blocked, match="--native-config"):
        nat.run(native_config=None)
    with pytest.raises(Blocked, match="--title"):
        nat.run(title=None)
    nat.no_ledger()


def test_legacy_refuses_resume(execution):
    args, ledger_file, _ = execution
    legacy = SimpleNamespace(**{**vars(args), "runtime": "legacy", "native_config": None, "resume": True})
    with pytest.raises(Blocked, match="--native-config and --resume need --runtime native"):
        implement.run(legacy)
    assert not ledger_file.parent.exists()


def test_resume_is_exclusive_with_the_other_recovery_flags(monkeypatch, capsys):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    base = ["--project", "p", "--state-dir", "s", "--approval", "a" * 32, "--branch", BRANCH]
    for other in ("--resume-ci", "--resume-publication"):
        with pytest.raises(SystemExit):
            implement.main([*base, "--runtime", "native", "--resume", other])
    capsys.readouterr()


# -- preflight --------------------------------------------------------------------------------------


@pytest.mark.slow
def test_preflight_version_mismatch(nat):
    # the assets are inconsistent: a modified file, then an empty directory
    listed = sorted(assets_state.check(nat.assets).manifest["files"])[0]
    (nat.assets / listed).write_bytes(b"changed\n")
    with pytest.raises(Blocked, match=re.escape(
            "native preflight: the OpenCode assets are not installed or are not consistent "
            f"({listed}: modified)")):
        nat.run()
    nat.no_ledger()
    shutil.rmtree(nat.assets)
    nat.assets.mkdir(mode=0o755)
    with pytest.raises(Blocked, match=re.escape(
            "native preflight: the OpenCode assets are not installed or are not consistent "
            f"({assets_tree.MANIFEST}: missing)")):
        nat.run()
    nat.no_ledger()
    # tld and the assets differ
    nat.install("9.9.9")
    with pytest.raises(Blocked, match=re.escape(
            f"native preflight: tld {tld.__version__} differs from the installed assets 9.9.9")):
        nat.run()
    nat.no_ledger()
    # OpenCode and the configuration differ
    nat.install()
    nat.write_config(opencode_version="9.9.9")
    with pytest.raises(Blocked, match=re.escape(
            f"native preflight: OpenCode {VERSION} differs from the configured 9.9.9")):
        nat.run()
    nat.no_ledger()
    assert not nat.wt.exists()


def test_preflight_passes_and_reports_facts(nat):
    assert native_preflight.check(nat.config(), nat.project) == {
        "server": nat.data["server"], "opencode_version": VERSION, "tld_version": tld.__version__,
        "assets_version": tld.__version__, "worktree_root": str(nat.wt)}


def test_preflight_server_down(nat, monkeypatch):
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    assert native_preflight.check(nat.config(), nat.project)["server"] == nat.data["server"]  # a 404 answers
    down = f"http://127.0.0.1:{free_port()}"
    nat.write_config(server=down)
    with pytest.raises(Blocked, match=re.escape(f"native preflight: the OpenCode server does not answer at {down}")):
        nat.run()
    nat.no_ledger()


def test_preflight_does_not_follow_redirects(nat):
    other = ThreadingHTTPServer(("127.0.0.1", 0), Quiet)
    seen = []

    class Redirect(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{other.server_address[1]}/")
            self.end_headers()

        def log_message(self, *args):
            pass

    Quiet.do_GET, original = lambda self: seen.append(self.path) or self.send_error(200), Quiet.do_GET
    try:
        threading.Thread(target=other.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        front = ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
        threading.Thread(target=front.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        nat.write_config(server=f"http://127.0.0.1:{front.server_address[1]}")
        native_preflight.check(nat.config(), nat.project)
        assert seen == []
    finally:
        Quiet.do_GET = original
        for server in (other, front):
            server.shutdown()
            server.server_close()


def test_refused_approval_runs_nothing(nat):
    reseal(nat.root, nat.ident, lambda record: record["candidate"].update(
        plan=record["candidate"]["plan"].replace("Update the example", "Update a sample")))
    with pytest.raises((local.Invalid, Blocked)):
        nat.run()
    assert not (nat.tmp / "calls.jsonl").exists()  # the fake executable never ran a turn
    nat.no_ledger()


def test_resume_refuses_a_ledger_of_another_approval(nat):
    with Ledger.open(nat.root, nat.ident) as ledger:
        ledger.save(state="blocked", approval={"digest": "x"}, binding={})
    with pytest.raises(Blocked, match="the execution ledger does not match the approval"):
        nat.run(resume=True)


def test_opencode_version_output_is_bounded_and_printable(nat):
    nat.exe.write_text(nat.exe.read_text().replace("print(VERSION)", "print('\\x1b[31m' + 'x' * 5000)"))
    with pytest.raises(Blocked) as error:
        native_preflight.check(nat.config(), nat.project)
    assert "\x1b" not in str(error.value) and len(str(error.value)) < 400


def test_interrupt_helper_works_when_sigint_is_inherited_as_ignored(tmp_path):
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # how a process started with `cmd &` in a script begins
    ready = tmp_path / "ready"
    ready.write_text("1")
    with pytest.raises(KeyboardInterrupt):
        interrupt_when_ready(ready)  # the file exists, so the signal can arrive before the call returns
        # short sleeps: a signal that arrives just before one long sleep starts is handled only after it ends
        for _ in range(3000):
            time.sleep(0.01)


@pytest.mark.slow
def test_resume_refuses_a_different_scope_file(nat, tmp_path):
    nat.mode("sleep")
    interrupt_when_ready(nat.tmp / "ready")
    with pytest.raises(KeyboardInterrupt):
        nat.run()
    scopes = tmp_path.parent / f"{tmp_path.name}-scopes.json"
    scopes.write_text(json.dumps({"example": {"edit": ["hello.txt"], "read": ["guide.md"]},
                                  "parallel": {"edit": ["independent.txt"], "read": []},
                                  "retire": {"edit": ["guide.md"], "read": ["hello.txt", "independent.txt"]}}))
    nat.mode("ok")
    with pytest.raises(Blocked, match="the scope file differs from the derived scopes"):
        nat.run(resume=True, scopes=scopes)


@pytest.mark.slow
def test_resume_refuses_scopes_that_differ_from_the_interrupted_run(cross_execution, nat):
    """A scope-file (manual route) approval: the scopes differ from the ones the run was interrupted with."""
    execution = cross_execution
    args = execution[0]
    nat.args = SimpleNamespace(**{**vars(nat.args), "approval": args.approval, "scopes": args.scopes})
    nat.ident, nat.dir = args.approval, execution[1].parent
    nat.ledger_file = execution[1]
    nat.github.branch = None  # the manual route starts from no remote branch
    nat.mode("sleep")
    interrupt_when_ready(nat.tmp / "ready")
    with pytest.raises(KeyboardInterrupt):
        nat.run()
    before = len((nat.tmp / "calls.jsonl").read_text().splitlines()) if (nat.tmp / "calls.jsonl").exists() else 0
    different = args.scopes.with_name("other-scopes.json")
    different.write_text(json.dumps({"example": {"edit": ["hello.txt"], "read": ["guide.md"]},
                                     "parallel": {"edit": ["independent.txt"], "read": []},
                                     "retire": {"edit": ["guide.md"], "read": ["hello.txt", "independent.txt"]}}))
    nat.mode("ok")
    with pytest.raises(Blocked, match="the scopes differ from the interrupted run"):
        nat.run(resume=True, scopes=different)
    after = len((nat.tmp / "calls.jsonl").read_text().splitlines()) if (nat.tmp / "calls.jsonl").exists() else 0
    assert after == before  # no worker started
    assert nat.ledger()["state"] == "blocked"


def phase(*edits):
    return SimpleNamespace(edits=frozenset(edits))


def required(*rows):
    return {"roles": {"required": [{"role": role, "at": at, **extra} for role, at, extra in rows]}}


def test_preflight_roles_unsupported(nat, monkeypatch):
    plan, deviations = "docs/x/plan.md", "docs/x/deviations.md"
    phases = [phase("a.py"), phase("b.py")]

    def refused(profile, message, phases=phases):
        before = copy.deepcopy(profile)
        with pytest.raises(Blocked) as error:
            native_preflight.roles(profile, phases, plan, deviations)
        assert str(error.value) == message
        assert profile == before

    refused(required(("reflektor", ["dod"], {})), "native roles: unsupported at dod: reflektor (review)")
    refused(required(("tech-writer", ["implement_phase"], {})),
            "native roles: unsupported at implement_phase: tech-writer (edit)")
    refused(required(("refactorer", ["implement_final"], {})),
            "native roles: unsupported at implement_final: refactorer (review)")
    refused({"roles": {"required": [{"role": "code-reviewer", "at": ["dod"]}], "disable": ["code-reviewer"]}},
            "native roles: unsupported at dod: code-reviewer (review)")
    several = required(("reflektor", ["dod"], {}), ("refactorer", ["implement_final"], {}))
    refused(several, "native roles: unsupported at implement_final: refactorer (review); "
                     "native roles: unsupported at dod: reflektor (review)")
    # supported: review-mode roles everywhere, and a review-mode tech-writer at dod
    supported = required(("security-reviewer", ["implement_phase", "implement_final", "dod"], {}),
                         ("code-reviewer", ["implement_final", "dod"], {}), ("tech-writer", ["dod"], {}))
    assert native_preflight.roles(supported, phases, plan, deviations) is None
    # a conditional edit role is judged by the paths of each phase
    docs = required(("tech-writer", ["implement_phase"], {"when": ["docs/**"]}))
    assert native_preflight.roles(docs, phases, plan, deviations) is None
    refused(docs, "native roles: unsupported at implement_phase: tech-writer (edit)",
            [phase("a.py"), phase("docs/guide.md")])
    # through the entry point: nothing is created and the profile file is untouched
    profile_file = nat.project / ".tld" / "toolkit.yaml"
    before = profile_file.read_bytes()
    monkeypatch.setattr(native_preflight, "UNAVAILABLE_ROLES", {"tech-writer"})
    with pytest.raises(Blocked, match=re.escape("native roles: unsupported at dod: tech-writer (review)")):
        nat.run()
    nat.no_ledger()
    assert profile_file.read_bytes() == before


# -- the approval, fresh runs and resume ---------------------------------------------------------------


def test_native_run_binds_approved_plan(nat, monkeypatch):
    class Halt(Exception):
        pass

    seen = []

    class Spy(Implementation):
        def __init__(self, workers, ledger, record, *args, **kwargs):
            super().__init__(workers, ledger, record, *args, **kwargs)
            seen.append(record)

        def execute(self, parallelism, *, resume=False):
            raise Halt((parallelism, resume))

    class Fake:
        def __init__(self, repo, config, **kwargs):
            nat.factory_calls.append(kwargs)
            self.repo = repo

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(implement, "Implementation", Spy)
    args = SimpleNamespace(**{**vars(nat.args), "parallelism": 2})
    with pytest.raises(Halt) as halt:
        implement.run(args, remote_factory=lambda *a: nat.github, confirm=nat.confirm, native_factory=Fake)
    assert halt.value.args == ((1, False),)  # min(2, max_parallel 1), a fresh run
    binding = seen[-1]["binding"]
    assert binding["plan_commit"] == nat.sha and binding["base"] == nat.pin[1] and binding["branch"] == BRANCH
    call = nat.factory_calls[-1]
    assert call == {"state": nat.dir, "run_id": nat.ident, "parallelism": 1, "feature": BRANCH}
    assert seen[-1]["source"] == "plan-file"
    # a plan that differs from the commit it was approved at is refused by the existing approval check
    reseal(nat.root, nat.ident, lambda record: record["candidate"].update(
        plan=record["candidate"]["plan"].replace("Update the example", "Update a sample")))
    with pytest.raises((local.Invalid, Blocked)):
        implement.run(args, remote_factory=lambda *a: nat.github, confirm=nat.confirm, native_factory=Fake)
    assert len(nat.factory_calls) == 1


def test_native_resume_requires_ledger(nat):
    with pytest.raises(Blocked, match="nothing to resume: no ledger for this approval"):
        nat.run(resume=True)
    nat.no_ledger()


def test_native_resume_never_reads_a_ledger_through_a_link(nat):
    ledger = nat.dir / "ledger.json"
    nat.dir.mkdir(mode=0o700, exist_ok=True)
    real = nat.dir / "real.json"
    real.write_text("{}")
    ledger.symlink_to(real)
    with pytest.raises(Blocked, match="the execution ledger of this approval cannot be read"):
        nat.run(resume=True)
    assert nat.factory_calls == []


def test_native_fresh_run_refuses_existing_ledger_and_branch(nat):
    with Ledger.open(nat.root, nat.ident) as ledger:
        ledger.save(state="blocked")
    with pytest.raises(Blocked, match="this approval already has an execution ledger"):
        nat.run()
    shutil.rmtree(nat.dir)
    git(nat.project, "branch", BRANCH, nat.pin[1])
    with pytest.raises(Blocked, match="the feature branch exists in this checkout"):
        nat.run()
    assert nat.factory_calls == []


# -- real controller, fake opencode ---------------------------------------------------------------------


@pytest.mark.slow
def test_native_run_end_to_end_with_fake_opencode(nat):
    ledger = nat.declined()
    assert ledger["runtime"] == "native" and ledger["state"] == "verified" and ledger["interrupted"] is False
    assert ledger["native"] == {"server": nat.data["server"], "opencode_version": VERSION,
                                "tld_version": tld.__version__, "assets_version": tld.__version__,
                                "worktree_root": str(nat.wt)}
    assert ledger["head"] == git(nat.project, "rev-parse", f"refs/heads/{BRANCH}")
    journal = nat.journal()
    attempts = [attempt for row in ledger["phases"].values() for attempt in row["attempts"]]
    assert {attempt["label"] for attempt in attempts} == {"example-1", "parallel-1", "retire-1"}
    for attempt in attempts:
        label = attempt["label"]
        assert attempt["session"] == SESSION and attempt["outcome"] == "completed"
        assert Path(attempt["worktree"]).is_dir() and Path(attempt["worktree"]).parent == nat.wt / nat.ident
        mine = [row for row in journal if row["task"] == label]
        assert [row["worktree"] for row in mine if row["event"] == "worktree"] == [attempt["worktree"]]
        assert [row["event"] for row in mine].count("turn.start") == 1
        assert [row["outcome"] for row in mine if row["event"] == "turn.end"] == ["completed"]
    assert {row["state"] for row in ledger["worktrees"]} == {"used"}
    assert nat.gates.count("publication") == 1 and "phase approval" in nat.gates
    assert {call["mode"] for call in map(json.loads, (nat.tmp / "calls.jsonl").read_text().splitlines())} == {"ok"}


def test_native_run_failed_attempt_keeps_evidence(nat):
    nat.mode("first_fail")
    with pytest.raises(Blocked):
        nat.run()
    ledger = nat.ledger()
    assert ledger["state"] == "blocked" and ledger["interrupted"] is False
    attempts = ledger["phases"]["example"]["attempts"]
    assert len(attempts) == 2
    journal = nat.journal()
    for attempt in attempts:
        assert attempt["session"] == SESSION and attempt["outcome"] == "failed"
        assert attempt["base"] == ledger["anchor"]
        assert Path(attempt["worktree"]).is_dir()  # a failed attempt's worktree stays for the owner
        mine = [row for row in journal if row["task"] == attempt["label"]]
        assert [row["event"] for row in mine] == ["worktree", "turn.start", "session", "turn.end"]
        assert mine[0]["worktree"] == attempt["worktree"] and mine[0]["revision"] == attempt["base"]
        assert mine[-1]["outcome"] == "failed" and mine[2]["session"] == SESSION


@pytest.mark.slow
def test_native_parallelism_capped_by_config(nat):
    nat.declined(parallelism=2)  # two independent phases, `max_parallel` 1: one after the other, no capacity error
    assert [call["parallelism"] for call in nat.factory_calls] == [1]
    live = set()
    for row in nat.journal():
        if row["role"] != "implement":
            continue
        if row["event"] == "turn.start":
            assert not live, "two implementation turns overlapped"
            live.add(row["task"])
        elif row["event"] == "turn.end":
            live.discard(row["task"])


@pytest.mark.slow
def test_ctrl_c_with_native_controller_journals_cancelled(nat):
    nat.mode("sleep")
    interrupt_when_ready(nat.tmp / "ready")
    with pytest.raises(KeyboardInterrupt):
        nat.run()
    ledger = nat.ledger()
    assert ledger["state"] == "blocked" and ledger["interrupted"] is True
    attempt = ledger["phases"]["example"]["attempts"][0]
    assert attempt["state"] == "running" and attempt["label"] == "example-1"
    mine = [row for row in nat.journal() if row["task"] == "example-1"]
    assert [row["event"] for row in mine] == ["worktree", "turn.start", "turn.end"]
    assert mine[-1]["outcome"] == "cancelled"
    nat.mode("ok")
    ledger = nat.resumed()
    assert ledger["state"] == "verified" and ledger["resumes"] == 1
    assert ledger["publication"]["title"] == nat.args.title and ledger["publication"]["body"]
    with pytest.raises(Blocked, match="did not authorize publication"):  # publication stays --resume-publication
        nat.run(resume=False, resume_publication=True)
    old = next(row for row in ledger["worktrees"] if row["label"] == "example-1")
    assert old["inventory"] == "ended"
    assert ledger["phases"]["example"]["attempts"][0]["state"] == "abandoned"
    assert ledger["phases"]["example"]["attempts"][1]["label"] == "example-2"


@pytest.mark.slow
def test_resume_records_orphan_from_journal(nat):
    nat.mode("first_sleep")
    interrupt_when_ready(nat.tmp / "ready")
    with pytest.raises(KeyboardInterrupt):
        nat.run()
    old_path = nat.wt / nat.ident / "example-1"
    before = digest(old_path)
    nat.mode("ok")
    ledger = nat.resumed()
    assert [row["session"] for row in ledger["orphan_sessions"]] == [SESSION]
    orphan = ledger["orphan_sessions"][0]
    assert (orphan["phase"], orphan["label"], orphan["title"]) == ("example", "example-1", f"tld-{nat.ident}-example-1")
    assert digest(old_path) == before and old_path.is_dir()
    first, second = ledger["phases"]["example"]["attempts"][:2]
    assert first["state"] == "abandoned" and second["state"] == "integrated"
    assert second["label"] != first["label"] and second["worktree"] != first["worktree"]
    assert second["session"] == SESSION and Path(second["worktree"]).is_dir()


# -- the Claude route is separate -------------------------------------------------------------------------


def test_claude_route_isolated():
    names = ("native_config", "native_preflight", "tld.workers.native", "tld.workers.worktree", "opencode_run")
    for folder in ("adapters/claude", "src/tld/plan", "src/tld/guard", "src/tld/roles"):
        for path in sorted((ROOT / folder).rglob("*")):
            if path.is_file() and path.suffix not in (".pyc",):
                text = path.read_text(errors="replace")
                assert not [name for name in names if name in text], f"{path} mentions the native route"
    assert "--runtime" not in (ROOT / "playbooks" / "implement.md").read_text()


# -- Scenarios: Incomplete contract, Unresolved or oversized brief ----------------------------------------------

STEPS = '"1. Change hello.txt to start with the example."'
REFUSALS = {
    "missing-section": (lambda text: text.replace(STEPS, '"1. Change hello.txt as section 9.9 says."'),
                        "the plan has no section 9.9"),
    "no-cross-cutting": (lambda text: text.replace(CROSS_CUTTING, ""), r"exactly one subsection.*\(it has 0\)"),
    "two-cross-cutting": (lambda text: text.replace(CROSS_CUTTING, CROSS_CUTTING +
                                                    "\n### 3.2 More Cross-cutting requirements\n\nMore.\n"),
                          r"exactly one subsection.*\(it has 2\)"),
    "empty-cross-cutting": (lambda text: text.replace("- Touch only the approved files.\n", ""), "is empty"),
    "missing-scenario": (lambda text: text.replace('acceptance: ["grep -q Example hello.txt exits 0"]',
                                                   'acceptance: ["Scenario `Nope` passes as a test"]'),
                         "no Scenario `Nope`"),
    "oversized": (lambda text: text.replace(STEPS, '"1. Change hello.txt. ' + "x" * 43000 + '"'),
                  "over the limit of 48000"),
}


@pytest.mark.parametrize("case", REFUSALS)
def test_an_incomplete_or_oversized_brief_is_refused_before_any_ledger_ref_or_gate(case, execution, repo, monkeypatch,
                                                                                    tmp_path, request):
    change, match = REFUSALS[case]
    original = v2_text
    monkeypatch.setattr(sys.modules[__name__], "v2_text", lambda *a, **k: change(original(*a, **k)))
    nat = Native(execution, repo, monkeypatch, tmp_path, request)
    with pytest.raises(Blocked, match=match):
        nat.run()
    nat.no_ledger()  # no ledger: the approval is unused
    assert nat.gates == [] and nat.github.branch == nat.github.start
    assert not (tmp_path / "calls.jsonl").exists()
    local = subprocess.run(["git", "-C", str(nat.project), "rev-parse", "--verify", "-q", f"refs/heads/{BRANCH}"])
    assert local.returncode == 1
    assert subprocess.run(["git", "-C", str(nat.project), "for-each-ref", "refs/heads/feature"],
                          capture_output=True, text=True).stdout == ""
