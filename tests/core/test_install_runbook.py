"""The native install runbook: its tld commands parse, its sections are in order and its safety rules hold."""
import re
import shlex

import pytest

from conftest import ROOT
from tld.install import opencode

GUIDE = ROOT / "docs" / "guides" / "opencode-native-install.md"
TEXT = GUIDE.read_text()
LINES = TEXT.splitlines()
SECTIONS = [
    "Prerequisites and version checks",
    "Quiet period",
    "Ownership and permissions",
    "Install tld (host and container)",
    "Apply the assets",
    "Verify",
    "Upgrade",
    "Rollback",
    "Uninstall",
    "Interrupted apply and stale lock",
    "Troubleshooting",
    "Live acceptance",
    "Acceptance record",
]


def section(name: str) -> str:
    m = re.search(rf"^## {re.escape(name)}\n(.*?)(?=^## |\Z)", TEXT, re.S | re.M)
    assert m, name
    return m.group(1)


def install_lines() -> list[str]:
    found = []
    for line in LINES:
        s = line.strip()
        s = re.sub(r'^(?:"\$TLD"|\S*/tld) ', "", s)
        if s.startswith("tld install opencode"):
            found.append(s)
    return found


def test_install_runbook_commands_parse():
    lines = install_lines()
    assert len(lines) >= 15
    for line in lines:
        argv = shlex.split(line)[3:]
        try:
            opencode._parser().parse_args(argv)
        except SystemExit as e:
            pytest.fail(f"usage error ({e.code}): {line}")


def test_install_runbook_sections():
    headings = re.findall(r"^## (.+)$", TEXT, re.M)
    assert headings == SECTIONS
    assert TEXT.startswith("# ") and len(LINES) < 250
    summary = LINES[2:]
    summary = summary[: summary.index("")]
    assert 1 <= len(summary) <= 3


def test_install_runbook_safety():
    for line in LINES:
        if "opencode run" in line:
            assert "--model bifrost/local-coder" in line and "--server" in line, line
    assert "cloud-reviewer" not in TEXT
    for part in ("--strict",):
        strict = [ln for ln in LINES if "check" in ln and part in ln and ln.lstrip().startswith(("tld", "docker", "\"$TLD\""))]
        assert any("docker compose" not in ln for ln in strict), "host check --strict"
        assert any("docker compose exec" in ln for ln in strict), "container check --strict"
    holder = "Interrupted apply and stale lock"
    for name in SECTIONS:
        body = section(name)
        assert ("--break-lock" in body) == (name == holder), name
    acceptance = [int(m) for m in re.findall(r"^(\d+)\. ", section("Live acceptance"), re.M)]
    assert acceptance == list(range(1, 12))
    assert "separate approval" in TEXT and "released tld" in TEXT


def test_install_runbook_exec_scripts_take_variables_through_the_environment():
    for line in LINES:
        if "docker compose exec" in line and "sh -c" in line:
            assert "'\"$" not in line, f"a variable is spliced into the script text: {line}"


def test_install_runbook_names_the_shim_tests_without_a_count():
    assert "hook tests of `SHIM_TESTS`" in TEXT and "23 hook tests" not in TEXT


def test_install_runbook_resumed_downgrade_rule_is_stated_once_and_linked_from_rollback():
    rule = "A resumed downgrade repeats `--allow-downgrade`"
    assert TEXT.count(rule) == 1 and rule in section("Interrupted apply and stale lock")
    assert "(#interrupted-apply-and-stale-lock)" in section("Rollback")


def test_install_runbook_recoveries_are_two_subsections_with_preconditions():
    body = section("Interrupted apply and stale lock")
    parts = re.split(r"^### (.+)$", body, flags=re.M)
    assert parts[1::2] == ["Move the journal aside", "Restore from backup"]
    for text in parts[2::2]:
        assert "Precondition" in text
    assert "mv " in parts[2] and "test -f" in parts[4]


def test_architecture_doc_marks_the_old_install_design_as_superseded():
    text = (ROOT / "docs" / "architecture" / "opencode-native-delivery.md").read_text()
    assert text.count('superseded by "Built (#133)"') >= 3 and "Built (#133):" in text
