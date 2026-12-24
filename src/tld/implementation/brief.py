"""The self-contained phase brief of a native run (plan 150, section 3.4). Pure: text in, text out, no I/O."""
from __future__ import annotations

import re

from tld.workers.repository import Blocked

CROSS = "Cross-cutting requirements"
FINAL = ("Do not read the plan file. Read large files in line ranges and only what a step needs. "
         "The edit_paths of the task override the list above.")
HEADING = re.compile(r"^(#{1,6})[ \t]+(.*?)[ \t]*$")
NUMBERED = re.compile(r"(\d+(?:\.\d+)*)\.?(?:\s|$)")
NUMBER = r"\d+(?:\.\d+)*"
DOTTED = r"\d+(?:\.\d+)+"  # a number after the first must be dotted: "section 3.4 and 2 tests" names one section
MENTION = re.compile(rf"\bsections?\s+({NUMBER})((?:\s*(?:,\s*and|,|and|to)\s*{DOTTED})*)", re.IGNORECASE)
JOINT = re.compile(rf"(,\s*and|,|and|to)\s*({DOTTED})")
NAMES = re.compile(r"\bScenarios?\s+((?:`[^`\n]+`(?:\s*(?:,\s*and|,|and)\s*)?)+)")
SCENARIO = re.compile(r"^#{3,4}[ \t]+Scenario:[ \t]*(.+?)[ \t]*$")


def _headings(text):
    """(line index, level, title) of every heading outside a fenced code block."""
    fence, found = None, []
    for index, line in enumerate(text.split("\n")):
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if marker:
            if fence is None:
                fence = marker[1]
            elif marker[1][0] == fence[0] and len(marker[1]) >= len(fence):
                fence = None
            continue
        if fence is None and (row := HEADING.match(line)):
            found.append((index, len(row[1]), row[2]))
    return found


def _body(lines, headings, position, *, own=True):
    """The lines of one heading's section: from the heading (`own`) or the line after it to the next heading of the
    same or a higher level."""
    start, level = headings[position][0], headings[position][1]
    end = len(lines)
    for index, other, _ in headings[position + 1:]:
        if other <= level:
            end = index
            break
    return "\n".join(lines[start if own else start + 1:end]).strip("\n")


def _numbered(headings):
    """number -> position, for the headings `## 3. Design` and `### 3.4 Phase brief`."""
    found = {}
    for position, (_, level, title) in enumerate(headings):
        row = NUMBERED.match(title)
        if row and level in (2, 3):
            found.setdefault(row[1], position)
    return found


def _expand(first, tail, numbers):
    """The section numbers a mention names: the first, then each `, 3.4`, `and 3.6` or `to 3.5` (a range)."""
    named, last = [first], first
    for joint, number in JOINT.findall(tail):
        if joint == "to":
            head, _, low = last.rpartition(".")
            top, _, high = number.rpartition(".")
            if head != top or not low.isdigit() or not high.isdigit() or int(low) > int(high):
                raise Blocked(f"brief: section range {last} to {number} is not a range of sibling sections")
            if number not in numbers:  # before any range is built: a typo must not allocate a huge list
                raise Blocked(f"brief: the plan has no section {number} (named in the range {last} to {number})")
            run = [f"{head}.{n}" if head else str(n) for n in range(int(low), int(high) + 1)]
            missing = [n for n in run if n not in numbers]
            if missing:
                raise Blocked(f"brief: the plan has no section {missing[0]} (named in the range {last} to {number})")
            named.extend(run[1:])
        else:
            named.append(number)
        last = number
    return named


def sections(steps, plan_text):
    """The plan sections the steps name (`section 3.4`, `sections 3.2, 3.4 and 3.6`, `sections 3.2 to 3.5`), each
    copied whole, in order of first mention."""
    lines = plan_text.split("\n")
    headings = _headings(plan_text)
    numbers = _numbered(headings)
    wanted = []
    for row in MENTION.finditer(steps):
        for number in _expand(row[1], row[2], numbers):
            if number not in wanted:
                wanted.append(number)
    for number in wanted:
        if number not in numbers:
            raise Blocked(f"brief: the plan has no section {number}")
    return [_body(lines, headings, numbers[number]) for number in wanted]


def cross_cutting(plan_text):
    """The body of the one non-empty subsection whose heading ends in `Cross-cutting requirements`."""
    lines = plan_text.split("\n")
    headings = _headings(plan_text)
    found = [position for position, (_, _, title) in enumerate(headings) if title.endswith(CROSS)]
    if len(found) != 1:
        raise Blocked(f"brief: the plan needs exactly one subsection ending in `{CROSS}` (it has {len(found)}); "
                      "write `None.` to declare none")
    body = _body(lines, headings, found[0], own=False).strip()
    if not body:
        raise Blocked(f"brief: the `{CROSS}` subsection is empty; write `None.` to declare none")
    return body


def scenarios(files):
    """name -> text of every `#### Scenario: <name>` of the approved spec files (`path -> text`)."""
    found = {}
    for path in sorted(files):
        lines = files[path].split("\n")
        headings = _headings(files[path])
        for position, (index, _, _) in enumerate(headings):
            row = SCENARIO.match(lines[index])
            if row and row[1] not in found:
                found[row[1]] = _body(lines, headings, position, own=False).strip()
    return found


def named(acceptance):
    """The scenario names the acceptance items name, as in ``Scenarios `A` and `B` pass``, in order, unique."""
    found = []
    for item in acceptance:
        for run in NAMES.findall(item):
            found.extend(name for name in re.findall(r"`([^`\n]+)`", run) if name not in found)
    return found


def _command(row):
    if isinstance(row, str):
        return row
    text = row["run"]
    if row.get("cwd") not in (None, "", "."):
        text += f"  (cwd: {row['cwd']})"
    if row.get("expect_exit", 0):
        text += f"  (expected exit: {row['expect_exit']})"
    return text


def _list(rows):
    return "\n".join(f"- {row}" for row in rows) if rows else "None."


def _contract(data, dependency):
    row = next((item for item in data["phases"] if item["id"] == dependency), None)
    if row is None:
        raise Blocked(f"brief: depends_on names an unknown phase: {dependency}")
    edit = list(row.get("edit") or row.get("touches") or ())
    if not row.get("acceptance") or not edit:
        raise Blocked(f"brief: the dependency {dependency} has no acceptance or edit path to hand over")
    lines = [f"- {row['id']}: {row['title']}", f"  Edit files: {', '.join(edit)}", "  Acceptance:"]
    return "\n".join(lines + [f"  - {item}" for item in row["acceptance"]])


def build(plan_text, data, phase_row, edits, reads, checks, scenario_texts) -> str:
    """The brief of one phase. `edits` and `reads` are its path sets (the plan file is dropped from `reads`), `checks`
    its verification commands in order (profile `verify.fast`, then the phase `verify`) and `scenario_texts` the
    scenarios of the approved spec files. Raises `Blocked` before anything exists when the contract is incomplete."""
    steps = phase_row["brief"].strip()
    acceptance = list(phase_row["acceptance"])
    chosen = []
    for name in named(acceptance):
        if name not in scenario_texts:
            raise Blocked(f"brief: the approved spec files hold no Scenario `{name}` (named by an acceptance item of "
                          f"{phase_row['id']})")
        chosen.append(f"Scenario `{name}`:\n{scenario_texts[name]}")
    referenced = sections(steps, plan_text)
    cross = cross_cutting(plan_text)
    contracts = [_contract(data, dependency) for dependency in phase_row.get("depends_on", ())]
    parts = [
        f"# Phase {phase_row['id']}: {phase_row['title']}",
        "## Steps", steps,
        "## Acceptance", _list(acceptance),
        "## Scenarios", "\n\n".join(chosen) if chosen else "None.",
        "## Verification commands", _list([_command(row) for row in checks]),
        "## Edit paths", _list(sorted(edits)),
        "## Read paths", _list(sorted(reads)),
        "## Referenced plan sections", "\n\n".join(referenced) if referenced else "None.",
        f"## {CROSS}", cross,
        "## Dependency contracts", "\n".join(contracts) if contracts else "None.",
        FINAL,
    ]
    return "\n\n".join(parts) + "\n"
