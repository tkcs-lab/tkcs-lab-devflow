"""The self-contained phase brief of a native run (plan 150, section 3.4): the exact text and every refusal."""
import pytest

from tld.implementation import brief
from tld.workers.repository import Blocked

PLAN = """# Plan

## 3. Design

Intro.

### 3.1 Cross-cutting requirements

- Touch only approved files.
- Never weaken a test.

### 3.2 First

First body.

```text
### 3.9 Not a heading
```

Tail of first.

### 3.3 Second

Second body.

#### 3.3.1 Deeper

Deeper body.

### 3.4 Third

Third body.

### 3.6 Sixth

Sixth body.

## 4. Other

Other.
"""
ROWS = [
    {"id": "one", "title": "First phase", "touches": ["a.py"], "edit": ["a.py", "b.py"],
     "brief": "1. Do a.", "acceptance": ["a works"]},
    {"id": "two", "title": "Second phase", "touches": ["c.py"], "brief": "1. Do c.", "acceptance": ["c works", "c is fast"]},
    {"id": "three", "title": "Third phase", "depends_on": ["one", "two"], "touches": ["d.py"],
     "brief": "Read first: docs/x.md\nImplement section 3.4 and sections 3.2, 3.6; see sections 3.2 to 3.3.",
     "acceptance": ["Scenarios `Alpha` and `Beta` pass as tests", "d works"]},
]
DATA = {"phases": ROWS}
SPECS = {"openspec/changes/x/specs/y/spec.md":
         "### Requirement: R\n\n#### Scenario: Alpha\n\n- **WHEN** a\n- **THEN** b\n\n#### Scenario: Beta\n\n- **WHEN** c\n"}
CHECKS = ["true", {"run": "pytest -q", "cwd": "sub", "expect_exit": 1}]


def build(row=None, plan=PLAN, data=DATA, scenarios=None):
    return brief.build(plan, data, row or ROWS[2], {"d.py"}, {"docs/x.md", "a.py"}, CHECKS,
                       brief.scenarios(SPECS) if scenarios is None else scenarios)


def test_brief_exact_text():
    assert build() == """# Phase three: Third phase

## Steps

Read first: docs/x.md
Implement section 3.4 and sections 3.2, 3.6; see sections 3.2 to 3.3.

## Acceptance

- Scenarios `Alpha` and `Beta` pass as tests
- d works

## Scenarios

Scenario `Alpha`:
- **WHEN** a
- **THEN** b

Scenario `Beta`:
- **WHEN** c

## Verification commands

- true
- pytest -q  (cwd: sub)  (expected exit: 1)

## Edit paths

- d.py

## Read paths

- a.py
- docs/x.md

## Referenced plan sections

### 3.4 Third

Third body.

### 3.2 First

First body.

```text
### 3.9 Not a heading
```

Tail of first.

### 3.6 Sixth

Sixth body.

### 3.3 Second

Second body.

#### 3.3.1 Deeper

Deeper body.

## Cross-cutting requirements

- Touch only approved files.
- Never weaken a test.

## Dependency contracts

- one: First phase
  Edit files: a.py, b.py
  Acceptance:
  - a works
- two: Second phase
  Edit files: c.py
  Acceptance:
  - c works
  - c is fast

Do not read the plan file. Read large files in line ranges and only what a step needs. The edit_paths of the task override the list above.
"""


def test_brief_without_scenarios_sections_or_dependencies():
    text = brief.build(PLAN, DATA, ROWS[0], {"a.py"}, set(), [], {})
    assert "## Scenarios\n\nNone.\n" in text and "## Referenced plan sections\n\nNone.\n" in text
    assert "## Dependency contracts\n\nNone.\n" in text and "## Verification commands\n\nNone.\n" in text
    assert text.endswith(brief.FINAL + "\n")


def test_brief_is_deterministic():
    assert build() == build() and build().encode() == build().encode()


@pytest.mark.parametrize("steps, match", [
    ("see section 9.9", "no section 9.9"),
    ("see sections 3.2 to 3.9", "no section 3.9"),
    ("see sections 3.2 to 3.99999999999", "no section 3.99999999999"),
    ("see sections 3.1 to 3.6", "no section 3.5"),
    ("see sections 3.4 to 3.2", "not a range"),
    ("see sections 3.2 and 3.7", "no section 3.7"),
])
def test_brief_refuses_an_unresolved_section(steps, match):
    with pytest.raises(Blocked, match=match):
        build({**ROWS[2], "brief": steps})


def test_brief_does_not_resolve_a_heading_inside_a_code_fence():
    with pytest.raises(Blocked, match="no section 3.9"):
        build({**ROWS[2], "brief": "see section 3.9"})


@pytest.mark.parametrize("change, match", [
    (lambda text: text.replace("### 3.1 Cross-cutting requirements", "### 3.1 Notes"), r"exactly one.*\(it has 0\)"),
    (lambda text: text + "\n### 3.7 More Cross-cutting requirements\n\nx\n", r"exactly one.*\(it has 2\)"),
    (lambda text: text.replace("- Touch only approved files.\n- Never weaken a test.\n", ""), "is empty"),
])
def test_brief_refuses_an_incomplete_cross_cutting_subsection(change, match):
    with pytest.raises(Blocked, match=match):
        build(plan=change(PLAN))


def test_brief_accepts_none_as_a_declared_subsection():
    text = build(plan=PLAN.replace("- Touch only approved files.\n- Never weaken a test.\n", "None.\n"))
    assert "## Cross-cutting requirements\n\nNone.\n" in text


def test_brief_refuses_a_dependency_without_a_contract():
    with pytest.raises(Blocked, match="unknown phase: ghost"):
        build({**ROWS[2], "depends_on": ["ghost"]})
    for broken in ({**ROWS[1], "acceptance": []}, {**ROWS[1], "touches": []}):
        with pytest.raises(Blocked, match="dependency two has no acceptance or edit path"):
            build(data={"phases": [ROWS[0], broken, ROWS[2]]})


def test_brief_refuses_a_scenario_the_spec_files_do_not_hold():
    with pytest.raises(Blocked, match="no Scenario `Beta`"):
        build(scenarios={"Alpha": "x"})


def test_scenarios_come_from_spec_headings_only():
    found = brief.scenarios({"s/spec.md": "#### Scenario: A\n\n- **WHEN** a\n\n```\n#### Scenario: B\n```\n\n### Next\n\nz"})
    assert found == {"A": "- **WHEN** a\n\n```\n#### Scenario: B\n```"}
    assert brief.named(["Scenario `X`", "Scenarios `Y`, `Z` and `X` pass", "uses `W` and `V`"]) == ["X", "Y", "Z"]
