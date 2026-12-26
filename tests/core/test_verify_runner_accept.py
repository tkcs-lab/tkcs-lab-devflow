"""The target-host acceptance script (plan 153, phase p8): run against the pass-through stand-in runner."""
from __future__ import annotations

import builtins
import os
import secrets
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from conftest import ROOT

ACCEPT = ROOT / "deploy" / "verify-runner" / "acceptance" / "accept.py"
RUNNER = ROOT / "tests" / "fixtures" / "opencode-native" / "runner"
CANARY_TEXT = "invented-canary-content-for-the-acceptance-test"

CHECKS = ["status", "home_write_read", "persistence", "expect_marker", "seccomp", "no_new_privs", "cap_eff_empty",
          "canaries_unreadable", "seed_source_unreadable", "no_caller_process_visible", "outbound_refused", "loopback",
          "read_only_root", "scratch_limit", "memory_limit", "process_limit", "detached_child", "timeout", "cancel"]
LIMIT_CHECKS = {"scratch_limit", "memory_limit", "process_limit"}


def _own_status() -> dict[str, str]:
    with open("/proc/self/status") as stream:
        return dict(line.split(":\t", 1) for line in stream.read().splitlines() if ":\t" in line)


def _expected_pass_through() -> dict[str, bool]:
    """The pass-through runner isolates nothing, so the process-state checks pass only when the test process itself
    already has that state; everything else a sandbox must add fails by name."""
    status = _own_status()
    return {
        "status": True, "home_write_read": True, "persistence": True, "expect_marker": True, "loopback": True,
        "seccomp": status["Seccomp"].strip() == "2",
        "no_new_privs": status["NoNewPrivs"].strip() == "1",
        "cap_eff_empty": int(status["CapEff"].strip(), 16) == 0,
        "read_only_root": bool(os.statvfs("/").f_flag & os.ST_RDONLY),
        "canaries_unreadable": False, "seed_source_unreadable": False, "no_caller_process_visible": False,
        "outbound_refused": False, "detached_child": False, "timeout": False, "cancel": False,
    }


def _run_skipping_limits(canary):
    return subprocess.run(
        [sys.executable, str(ACCEPT), "--runner", str(RUNNER), "--canary", canary, "--skip", "limits",
         "--timeout-seconds", "1", "--start-wait", "5", "--settle", "3"],
        capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL)


def _run_with_limits():
    return subprocess.run([sys.executable, str(ACCEPT), "--runner", str(RUNNER), "--timeout-seconds", "1",
                           "--start-wait", "5", "--settle", "1"], capture_output=True, text=True, timeout=300)


@pytest.fixture(scope="module")
def runs():
    """The two complete acceptance runs mostly wait; they run side by side."""
    with tempfile.TemporaryDirectory() as scratch:
        canary = os.path.join(scratch, "given-canary")
        with open(canary, "w") as out:
            out.write(CANARY_TEXT)
        os.chmod(canary, 0o644)
        os.chmod(scratch, 0o755)
        with ThreadPoolExecutor(2) as pool:
            skipped = pool.submit(_run_skipping_limits, canary)
            limits = pool.submit(_run_with_limits)
            return SimpleNamespace(skipped=skipped.result(), limits=limits.result())


@pytest.fixture(scope="module")
def run(runs):
    return runs.skipped


def _verdicts(done):
    result = {}
    for line in done.stdout.splitlines():
        verdict, name = line.split(" ", 1)
        assert verdict in ("PASS", "FAIL"), line
        result[name] = verdict == "PASS"
    return result


@pytest.mark.slow
def test_verify_runner_accept_reports_the_exact_set_against_the_pass_through_runner(run):
    expected = _expected_pass_through()
    assert set(expected) == set(CHECKS) - LIMIT_CHECKS
    assert _verdicts(run) == expected
    assert list(_verdicts(run)) == [name for name in CHECKS if name not in LIMIT_CHECKS]


@pytest.mark.slow
def test_verify_runner_accept_exits_1_and_reports_the_canary_check_as_failed(run):
    assert run.returncode == 1
    assert _verdicts(run)["canaries_unreadable"] is False


@pytest.mark.slow
def test_verify_runner_accept_skip_limits_leaves_the_resource_checks_out(run):
    assert not LIMIT_CHECKS & set(_verdicts(run))


@pytest.mark.slow
def test_verify_runner_accept_prints_no_canary_content(run):
    assert CANARY_TEXT not in run.stdout + run.stderr


def test_verify_runner_accept_requires_a_runner():
    done = subprocess.run([sys.executable, str(ACCEPT)], capture_output=True, text=True, timeout=30)
    assert done.returncode == 2
    assert "--runner" in done.stderr



@pytest.mark.parametrize("canary", ["relative-canary", "/nonexistent/tld-canary"])
def test_verify_runner_accept_refuses_a_canary_it_cannot_test(canary):
    done = subprocess.run([sys.executable, str(ACCEPT), "--runner", str(RUNNER), "--canary", canary],
                          capture_output=True, text=True, timeout=30, cwd="/")
    assert done.returncode == 2
    assert done.stdout == ""


@pytest.mark.slow
def test_verify_runner_accept_refuses_the_limit_probes_without_isolation(runs):
    done = runs.limits
    verdicts = _verdicts(done)
    assert all(verdicts[name] is False for name in LIMIT_CHECKS)
    assert done.stderr.count("not run:") == 3


def test_verify_runner_accept_probes_the_absolute_and_the_real_path_of_a_canary(tmp_path, monkeypatch):
    sys.path.insert(0, str(ACCEPT.parent))
    try:
        import accept
    finally:
        sys.path.remove(str(ACCEPT.parent))
    real = tmp_path / "real"
    real.mkdir()
    (real / "secret").write_text(CANARY_TEXT)
    (tmp_path / "link").symlink_to(real)
    monkeypatch.chdir(tmp_path)
    options = accept.parse(["--runner", "r", "--canary", "link/secret"])
    assert options.canary == [str(tmp_path / "link" / "secret"), str(real / "secret")]


@pytest.mark.parametrize("flag", [["--timeout-seconds", "0"], ["--timeout-seconds", "100000"], ["--canary", "a/../b"], ["--start-wait", "0"], ["--settle", "nan"]])
def test_verify_runner_accept_refuses_unbounded_timing_options(flag):
    done = subprocess.run([sys.executable, str(ACCEPT), "--runner", str(RUNNER), *flag], capture_output=True,
                          text=True, timeout=30)
    assert done.returncode == 2


# -- the UNKNOWN network result and the cancel wait ------------------------------------------------------------

def _accept_module():
    sys.path.insert(0, str(ACCEPT.parent))
    try:
        import accept
    finally:
        sys.path.remove(str(ACCEPT.parent))
    return accept


def test_verify_runner_accept_reports_an_unreadable_network_state_as_unknown(monkeypatch, capsys):
    accept = _accept_module()

    def unreadable(path, *args, **kwargs):
        if str(path).startswith("/proc/net/"):
            raise OSError("no such file")
        return open(path, *args, **kwargs)
    monkeypatch.setattr(sys, "argv", ["probe"])
    exec(accept.CONNECT_PROBE, {"__builtins__": {**vars(builtins), "open": unreadable}})  # noqa: S102
    assert capsys.readouterr().out.split() == ["UNKNOWN", "DONE"]


class _FakeContext:
    """What check_outbound_refused and check_cancel use of a Context, with a scripted runner."""

    def __init__(self, accept, output="", runner=None, **options):
        self.accept = accept
        self.output = output
        self.runner = runner
        self.options = type("Options", (), {"start_wait": 5.0, "settle": 1.0, **options})()

    def call(self, box, argv, **limits):
        return self.accept.Result(0, self.output, "", 0.0)

    def command(self, box, argv, limits):
        return [str(self.runner)], {}


@pytest.mark.parametrize("output, passes", [("DONE\n", True), ("UNKNOWN\nDONE\n", False), ("INTERFACE\nDONE\n", False),
                                            ("DONE\nCONNECTED\n", False), ("", False)])
def test_verify_runner_accept_fails_the_network_check_on_anything_but_done(output, passes):
    accept = _accept_module()
    assert (accept.check_outbound_refused(_FakeContext(accept, output)) is True) is passes


@pytest.mark.parametrize("script, options, expected", [
    ("sleep 30\n", {"start_wait": 0.5}, "the command did not start"),
    ("trap '' TERM\necho STARTED\nwhile :; do sleep 1; done\n", {"settle": 1.0}, "the runner did not end on SIGTERM"),
    ("trap 'exit 3' TERM\necho STARTED\nwhile :; do sleep 0.1; done\n", {}, "ended with 3, not by the signal"),
    ("echo STARTED\nwhile :; do sleep 0.1; done\n", {}, True),
])
def test_verify_runner_accept_cancel_waits_for_the_start_and_the_end(tmp_path, script, options, expected):
    accept = _accept_module()
    runner = tmp_path / "runner"
    runner.write_text("#!/bin/sh\n" + script)
    runner.chmod(0o755)
    assert accept.check_cancel(_FakeContext(accept, runner=runner, **options)) == expected


@pytest.mark.parametrize("probe", ["HOLD_PROBE", "DETACH_PROBE"])
def test_verify_runner_accept_probe_shows_its_child_before_it_reports(tmp_path, probe):
    """The check looks for the child by a token on its command line: the probe must not report before it shows."""
    accept = _accept_module()
    script = getattr(accept, probe)
    for attempt in range(20):
        token = "tvr" + secrets.token_hex(12)
        token_file = tmp_path / f"token-{attempt}"
        token_file.write_text(token)
        process = subprocess.Popen(accept.py(script, token_file), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, start_new_session=True)
        try:
            if probe == "HOLD_PROBE":
                assert accept.wait_for_line(process, b"STARTED", 30), "the probe did not report STARTED within 30 s"
            else:
                assert process.wait(timeout=30) == 0, process.stderr.read()
            assert [pid for pid in accept.find_pids(token) if pid != process.pid], f"attempt {attempt}: no child yet"
        finally:
            accept.kill_group(process)
            accept.kill_token(token)  # the detached child has a session of its own
            process.wait()
            process.stdout.close()
            process.stderr.close()


@pytest.mark.parametrize("probe", ["HOLD_PROBE", "DETACH_PROBE"])
def test_verify_runner_accept_probe_fails_when_its_child_never_shows_its_command_line(tmp_path, probe):
    """The timeout branch: a probe whose child cannot be found by its token must exit with a message, not report."""
    accept = _accept_module()
    token = "tvr" + secrets.token_hex(12)
    token_file = tmp_path / "token"
    token_file.write_text(token)
    script = getattr(accept, probe)
    assert "token.encode() not in" in script and "monotonic() + 10" in script
    script = script.replace("token.encode() not in", "b'absent-' + token.encode() not in").replace("monotonic() + 10", "monotonic() + 0.3")
    process = subprocess.Popen(accept.py(script, token_file), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, start_new_session=True)
    try:
        assert process.wait(timeout=30) != 0   # not communicate(): the held child keeps the pipes open
        accept.kill_group(process)
        accept.kill_token(token)
        assert b"does not show its command line" in process.stderr.read()
    finally:
        accept.kill_group(process)
        accept.kill_token(token)
        process.wait()
        process.stdout.close()
        process.stderr.close()
