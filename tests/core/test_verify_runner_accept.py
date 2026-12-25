"""The target-host acceptance script (plan 153, phase p8): run against the pass-through stand-in runner."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile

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


@pytest.fixture(scope="module")
def run():
    with tempfile.TemporaryDirectory() as scratch:
        canary = os.path.join(scratch, "given-canary")
        with open(canary, "w") as out:
            out.write(CANARY_TEXT)
        os.chmod(canary, 0o644)
        os.chmod(scratch, 0o755)
        done = subprocess.run(
            [sys.executable, str(ACCEPT), "--runner", str(RUNNER), "--canary", canary, "--skip", "limits",
             "--timeout-seconds", "1", "--start-wait", "5", "--settle", "3"],
            capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL)
    return done


def _verdicts(done):
    result = {}
    for line in done.stdout.splitlines():
        verdict, name = line.split(" ", 1)
        assert verdict in ("PASS", "FAIL"), line
        result[name] = verdict == "PASS"
    return result


def test_verify_runner_accept_reports_the_exact_set_against_the_pass_through_runner(run):
    expected = _expected_pass_through()
    assert set(expected) == set(CHECKS) - LIMIT_CHECKS
    assert _verdicts(run) == expected
    assert list(_verdicts(run)) == [name for name in CHECKS if name not in LIMIT_CHECKS]


def test_verify_runner_accept_exits_1_and_reports_the_canary_check_as_failed(run):
    assert run.returncode == 1
    assert _verdicts(run)["canaries_unreadable"] is False


def test_verify_runner_accept_skip_limits_leaves_the_resource_checks_out(run):
    assert not LIMIT_CHECKS & set(_verdicts(run))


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


def test_verify_runner_accept_refuses_the_limit_probes_without_isolation():
    done = subprocess.run([sys.executable, str(ACCEPT), "--runner", str(RUNNER), "--timeout-seconds", "1",
                           "--start-wait", "5", "--settle", "1"], capture_output=True, text=True, timeout=300)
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
