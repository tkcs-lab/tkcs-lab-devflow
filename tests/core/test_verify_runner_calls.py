"""The calls the controller really makes (plan 153, section 3.5, phase p5-client), against the client's shape selection.

A stub runner records every call of the real `NativeController` (a seeded verification, a worktree preparation, the
retirement and the final checks). Each recorded call must pass `client.parse_call` and, as the launcher would do,
`request.validate`. No Docker and no launcher are involved.
"""
import json
import subprocess
import sys
import tempfile
from argparse import Namespace
from types import SimpleNamespace

import pytest

import verify_runner_support as support
from tld.implementation import finish
from tld.ops import spec
from tld.workers import verify_seed
from tld.workers.native import NativeController
from tld.workers.native_config import NativeConfig
from tld.workers.repository import Blocked, Repository
from tld_verify_runner import client, request
from tld_verify_runner import config as config_module
from tld_verify_runner.config import ClientConfig

LOG_NAME = "calls.jsonl"
TOOL = ("node", "/opt/pkg/bin/openspec.js")


def git(where, *args):
    return subprocess.check_output(["git", "-C", str(where), *args], text=True).strip()


def make_seed(root):
    for name in ("prepare-repo", "prepare-env"):
        path = root / "bin" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\nexit 0\n")
        path.chmod(0o755)
    (root / "wheels").mkdir()
    (root / "wheels" / "a.whl").write_text("wheel")
    return root


class Setup:
    def __init__(self, tmp_path, monkeypatch):
        self.tmp = tmp_path
        self.scratch = tmp_path / "scratch"
        self.scratch.mkdir()
        monkeypatch.setattr(tempfile, "tempdir", str(self.scratch))
        self.trees = tmp_path / "trees"
        self.log = tmp_path / "log" / LOG_NAME
        self.log.parent.mkdir()
        self.runner = tmp_path / "bin" / "runner"
        self.runner.parent.mkdir()
        self.runner.write_text(f"#!{sys.executable}\nimport json, os, sys\n"
                               f"open({str(self.log)!r}, 'a').write(json.dumps({{'argv': sys.argv[1:], 'env': dict(os.environ)}}) + '\\n')\n")
        self.runner.chmod(0o755)
        self.project = tmp_path / "source"
        self.project.mkdir()
        git(self.project, "init", "-q")
        git(self.project, "config", "user.name", "Fixture")
        git(self.project, "config", "user.email", "fixture@example.invalid")
        (self.project / "a.txt").write_text("before\n")
        git(self.project, "add", ".")
        git(self.project, "commit", "-qm", "base")
        self.base = git(self.project, "rev-parse", "HEAD")
        archive = self.project / "openspec/changes/archive/2026-12-11-local-plan"
        archive.mkdir(parents=True)
        (archive / "proposal.md").write_text("Fixture proposal\n")
        git(self.project, "add", ".")
        git(self.project, "commit", "-qm", "archived")
        self.head = git(self.project, "rev-parse", "HEAD")
        self.state = tmp_path / "state"
        self.state.mkdir()
        self.seed = make_seed(tmp_path / "seed")
        self.repo = Repository(self.project, {"docs": {}, "spec": {"version": "2.1.0"}})
        launcher = support.launcher_config(scratch_root=str(self.scratch), worktree_root=str(self.trees))
        self.launcher = config_module.load(support.write_config(tmp_path / "launcher.json", launcher), require_root=False)
        self.client = ClientConfig(socket=str(tmp_path / "s"), worktree_root=str(self.trees),
                                   scratch_root=str(self.scratch), interpreters=("/usr/bin/python3.11",))

    def controller(self):
        data = dict(version=1, server="http://127.0.0.1:1", executable="/bin/true", opencode_version="2.6.4",
                    models=dict.fromkeys(("fast", "standard", "strong"), "m/x"), local_models=("m/x",),
                    agents={"implement": "i", "review": "r"}, worktree_root=self.trees, assets_dir=self.tmp / "assets",
                    verify_path="/usr/local/bin:/usr/bin:/bin", deadline_seconds=30, stall_seconds=30,
                    verify_seconds=30, output_bytes=1048576, max_parallel=1, dir_flag=False, verify_seed=self.seed,
                    verify_seed_sha256=verify_seed.digest(self.seed), runner=self.runner)
        return NativeController(self.repo, NativeConfig(**data), state=self.state, run_id="run1", parallelism=1,
                                feature="feature")

    def calls(self):
        if not self.log.exists():
            return []
        rows = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.log.unlink()
        return rows


@pytest.fixture
def setup(tmp_path, monkeypatch):
    return Setup(tmp_path, monkeypatch)


def check(setup, rows, kinds):
    """Every recorded call selects the expected shape and passes the launcher's validation."""
    assert [row["argv"][0] for row in rows] == ["worker-verify"] * len(kinds)
    for row, kind in zip(rows, kinds):
        call = client.parse_call(row["argv"], row["env"], setup.client)
        assert call.kind == kind and call.shape == ("worktree" if kind == "worktree" else "tree")
        validated = request.validate(call.header(), setup.launcher)
        assert validated.shape == call.shape and validated.project == row["argv"][1] and validated.home == row["argv"][2]
        assert list(validated.argv) == row["argv"][6:]


def test_a_seeded_verification_makes_three_tree_calls(setup):
    with setup.controller() as controller:
        rows = controller.verify_commands(setup.base, "fast", ["true"])
    assert rows[0].exit.state.value == "completed"
    calls = setup.calls()
    assert len(calls) == 3
    check(setup, calls, ["verify"] * 3)
    scripts = [call["argv"][6:][-1].rsplit("/", 1)[-1] for call in calls[:2]]
    assert scripts == ["prepare-repo", "prepare-env"] and calls[2]["argv"][-1] == "true"
    assert all(call["env"]["TLD_VERIFY_SEED"].endswith("/seed") for call in calls)


def test_a_worktree_preparation_makes_one_worktree_call(setup):
    with setup.controller() as controller:
        run = controller._register()
        try:
            assert controller._prepare_worktree(run, setup.trees / "run1" / "main") is None
        finally:
            controller._release(run)
    calls = setup.calls()
    assert len(calls) == 1
    check(setup, calls, ["worktree"])
    assert calls[0]["argv"][1] == str(setup.trees / "run1" / "main")


def test_the_retirement_makes_one_retire_tree_call(setup):
    data = {"spec_change": "local-plan"}
    with setup.controller() as controller:
        with pytest.raises(Blocked, match="outside the approved retirement scope"):
            finish.retire(controller, setup.base, SimpleNamespace(touches=["openspec/**"]), data,
                          {"approved_at": 1_786_000_000}, TOOL)
    calls = setup.calls()
    assert len(calls) == 1
    check(setup, calls, ["retire"])
    assert calls[0]["argv"][6:8] == list(TOOL) and calls[0]["argv"][8] == "archive"


def test_the_final_check_makes_one_final_tree_call(setup):
    data = {"spec_change": "local-plan"}
    candidate = {"files": {"openspec/changes/local-plan/proposal.md": "Fixture proposal\n"}}
    with setup.controller() as controller:
        checks = finish.structural_checks(controller, setup.base, setup.head, data, candidate, TOOL)
    assert [row["check"] for row in checks] == ["OpenSpec archive and validation"]
    calls = setup.calls()
    assert len(calls) == 1
    check(setup, calls, ["final"])
    assert calls[0]["argv"][8] == "validate"


def test_the_client_refuses_what_the_calls_never_make(setup):
    """The shape selection is as narrow as the launcher's validation: the same paths, nothing wider."""
    env = {"TLD_WORKER_LIMITS": json.dumps(support.LIMITS)}
    scratch, trees = str(setup.scratch), str(setup.trees)
    wrong = [
        ["worker-verify", f"{scratch}/tld-other-ab/tree", f"{scratch}/tld-offline-q", "-", "-", "--", "true"],
        ["worker-verify", f"{scratch}/tld-retire-ab/tree", f"{scratch}/tld-retire-ab/runtime", "-", "-", "--", "true"],
        ["worker-verify", f"{trees}/run1", f"{scratch}/tld-worktree-seed-k", "-", "-", "--", "true"],
        ["worker-verify", f"{trees}/run1/main/deep", f"{scratch}/tld-worktree-seed-k", "-", "-", "--", "true"],
        ["worker-verify", f"{trees}/run1/main", f"{scratch}/tld-offline-q", "-", "-", "--", "true"],
        ["worker-verify", f"{trees}/run1/main", f"{scratch}/tld-worktree-seed-k", "-", "-", "--", "true"],
    ]
    for argv in wrong:
        with pytest.raises(client.RunnerFailure):
            client.parse_call(argv, env, setup.client)
        data = {"v": 1, "shape": "tree", "project": argv[1], "home": argv[2], "argv": argv[6:],
                "env": support.env_for(argv[2]), "limits": support.LIMITS}
        for shape in ("tree", "worktree"):
            with pytest.raises(request.Refused):
                request.validate({**data, "shape": shape}, setup.launcher)
