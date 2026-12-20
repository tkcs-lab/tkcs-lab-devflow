"""The Claude route's playbooks document manifest version 2 (plan 132, phase p6)."""
import re
from pathlib import Path

import yaml

from conftest import FIXTURES, ROOT, _load

MAKE_PLAN = (ROOT / "playbooks" / "make-plan.md").read_text()
IMPLEMENT = (ROOT / "playbooks" / "implement.md").read_text()
# lines holding `sysml` in the two playbooks at origin/main: the sysml route is not edited by this plan
SYSML_LINES = {"implement.md": 7, "make-plan.md": 27}


def between(text: str, start: str, end: str) -> str:
    i = text.index(start)
    return text[i:text.index(end, i + len(start))]


def manifest_block() -> str:
    return between(MAKE_PLAN, "plan_slug: <slug>", "\n```\n")


def step(number: int) -> str:
    start = {3: "\n3. Validate it", 6: "\n6. **Verify after the merge"}[number]
    return re.search(rf"{re.escape(start)}.*?(?=\n{number + 1}\. |\Z)", IMPLEMENT, re.S).group(0)


def test_plan_contract_playbooks_make_plan_documents_v2():
    block = manifest_block()
    for word in ("manifest_version: 2", "edit:", "read:", "verify:", "expect_exit"):
        assert word in block
    assert "tld plan scopes" in MAKE_PLAN
    run_line = next(l for l in block.splitlines() if "- run:" in l)
    assert "dispatch" in run_line and "never dispatch" in run_line
    assert "dispatch" not in run_line.replace("never dispatch", "")


def test_plan_contract_playbooks_small_scope_has_no_manifest_version():
    small = between(MAKE_PLAN, "## Small scope: a single-session prompt", "## 1. The feature branch")
    assert "manifest_version" not in small and "verify:" not in small


def test_plan_contract_playbooks_implement_runs_phase_verify():
    six = step(6)
    assert "`verify` entries" in six and "expect_exit" in six
    assert "--base" in step(3)


def test_plan_contract_playbooks_verify_semantics():
    six = step(6)
    for clause in ("timeout", "signal", "resolve", "inside the checkout", "symlink", "trusted or the owner confirmed"):
        assert clause in six


def test_plan_contract_playbooks_sysml_route_unchanged():
    assert sum("sysml" in l for l in IMPLEMENT.splitlines()) == SYSML_LINES["implement.md"]
    assert sum("sysml" in l for l in MAKE_PLAN.splitlines()) == SYSML_LINES["make-plan.md"]
    assert "Architecture parts: with `sysml_change` the retirement phase lists `sysml/**`" in MAKE_PLAN


def test_plan_contract_playbooks_tools_accept_v2_fixture():
    vm, phases = _load("tld.plan.manifest"), _load("tld.plan.phases")
    m = yaml.safe_load((FIXTURES / "plan-contract-v2-manifest.yaml").read_text())
    tracked = frozenset({"src/demo/settings.py", "README.md", "src/demo/core.py", "src/demo/cli.py", "CHANGELOG.md"})
    errs, _ = vm.validate(m, tracked=tracked)
    assert errs == []
    m = {**m, "verify_after_merge": []}
    profile = {"verify": {"fast": ["grep -q Unreleased CHANGELOG.md"], "dod": []}, "stacks": []}
    got = phases.check_commands(m, profile)
    commands = {e["run"] for ph in m["phases"] for e in ph["verify"]}
    assert got["trusted"] == ["grep -q Unreleased CHANGELOG.md"]
    assert sorted(got["trusted"] + got["unknown"]) == sorted(commands)
    assert got["unknown"] and all(c in commands for c in got["unknown"])


def test_plan_contract_verify_semantics_consistent():
    def flat(text):
        return " ".join(text.split()).lower()

    clauses = (
        "run exactly the listed command",
        "only when it is trusted or the owner confirmed it",
        "the command itself exits with its `expect_exit` (default 0)",
        "a timeout, an interruption, a kill by signal or a tool failure is a failure whatever `expect_exit` says",
        "must resolve, symlinks followed, to a directory inside the checkout with no part of its path a symlink",
    )
    six = flat(step(6))
    reference = flat((ROOT / "docs" / "reference" / "plan-contract.md").read_text())
    for clause in clauses:
        assert clause.lower() in six, clause
        assert clause.lower() in reference, clause
    local = (ROOT / "src" / "tld" / "workers" / "local.py").read_text()
    controller = (ROOT / "src" / "tld" / "implementation" / "controller.py").read_text()
    assert "verification cwd is missing or unsafe" in local
    assert "verification command was not trusted or confirmed" in controller
