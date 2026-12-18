"""Render and write the entry file's reading guide.

The guide is a small generated block that lists, in order, the sources a repository has (a brief's
`Read first:` docs, the docs index, specs, the architecture doc, the ADR index, the changelog, then a
code search) and what to skip, so a session reads only what its task needs. Its inputs come from the
profile only: no filesystem, no git, no clock, no version, which keeps the block deterministic, so
`check` can compare by rendering again and `guide --write` can refresh it in place.
"""

from __future__ import annotations

import os
import re
import stat
import tempfile
from pathlib import Path

BEGIN = "<!-- tld:reading-guide v1 -->"
END = "<!-- /tld:reading-guide -->"
BEGIN_PREFIX = "<!-- tld:reading-guide "
ARCHITECTURE_DOC = "docs/architecture.md"
MAX_ENTRY_LINES = 60

_BAD_CHARS = set("\n\r[]()<>`")


class GuideError(ValueError):
    """A guide input or entry file that refuses the render or the write."""


def guide_inputs(profile_data: dict, index: str) -> dict:
    """The inputs of `render`, from the profile only: index, spec, sysml, adr, changelog, plan_dir."""
    data = profile_data if isinstance(profile_data, dict) else {}
    docs = data.get("docs") or {}
    if not isinstance(docs, dict):
        docs = {}
    adr = None
    if docs.get("adr_dir"):
        adr = docs.get("adr_index") or str(docs["adr_dir"]).rstrip("/") + "/README.md"
    changelog = None
    if isinstance(docs.get("changelog"), dict):
        changelog = docs["changelog"].get("file")
    return {
        "index": index,
        "spec": isinstance(data.get("spec"), dict),
        "sysml": isinstance(data.get("sysml"), dict),
        "adr": adr,
        "changelog": changelog,
        "plan_dir": str(docs.get("plan_dir") or "docs/plans").rstrip("/"),
    }


def check_path(value: str, key: str) -> str:
    """Return value when it can go into the entry file; otherwise raise GuideError naming key."""
    if (
        not value
        or value.startswith("/")
        or "\\" in value
        or any(seg == ".." for seg in value.split("/"))
        or _BAD_CHARS & set(value)
    ):
        raise GuideError(f"{key}: '{value}' cannot go into the entry file")
    return value


def render(inputs: dict) -> str:
    """The reading-guide block: BEGIN, the numbered sources, the Skip line, END; ends with a newline."""
    index = check_path(inputs["index"], "index")
    plan_dir = check_path(inputs["plan_dir"], "plan_dir")
    items = [
        "A `Read first:` line in your prompt or brief: open those docs first.",
        f"How it works or how to do something: [{index}]({index}), then only the rows that match.",
    ]
    if inputs.get("spec"):
        items.append(
            "Required behaviour, rules and exact messages: list `openspec/specs/`, then read only "
            "the matching `### Requirement` block of `openspec/specs/<capability>/spec.md`."
        )
    if inputs.get("sysml"):
        items.append(
            f"Which parts exist and how they connect: [{ARCHITECTURE_DOC}]({ARCHITECTURE_DOC}); "
            "open `sysml/model/` only to change the model."
        )
    if inputs.get("adr"):
        adr = check_path(inputs["adr"], "adr")
        items.append(
            f"Why something was decided: [{adr}]({adr}), then only the ADRs whose one-line "
            "decision touches the area."
        )
    if inputs.get("changelog"):
        changelog = check_path(inputs["changelog"], "changelog")
        items.append(
            f"What changed in a release: [{changelog}]({changelog}), only the section you need."
        )
    items.append(
        "The code: search for the symbol, path or exact message text, then read only the lines "
        "around each hit."
    )

    skips = ["`archive/` directories", f"the plans under `{plan_dir}/`"]
    tail = []
    if inputs.get("spec"):
        tail.append("`openspec/changes/`")
    if inputs.get("sysml"):
        tail.append("`sysml/changes/`")
    skips += tail
    joined = ", ".join(skips[:-1]) + f" and {skips[-1]}"

    numbered = "\n".join(f"{n}. {item}" for n, item in enumerate(items, 1))
    lines = [
        BEGIN,
        "Take each answer from the first source below that has it, read only the part you need, "
        "then stop.",
        "",
        numbered,
        "",
        f"Do not read every doc. Skip {joined} unless your task names them.",
        END,
    ]
    return "\n".join(lines) + "\n"


def _read(entry: Path) -> str:
    """The entry file's text, read as bytes so no newline is normalised.

    Undecodable text is a GuideError, not a silent replacement: the entry file is never rewritten
    from text the reader could not read.
    """
    raw = entry.read_bytes()
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as e:
        raise GuideError(
            f"{entry.name}: is not valid UTF-8 ({e.reason} at byte {e.start})"
        ) from e


_LINK_AGENTS = re.compile(r"\]\((?:\./)?AGENTS\.md\)")
_FENCE = re.compile(r"^\s*(```|~~~)")


def find_entry(root: Path) -> Path:
    """AGENTS.md when CLAUDE.md links it and it exists; CLAUDE.md otherwise."""
    claude = root / "CLAUDE.md"
    agents = root / "AGENTS.md"
    if (
        claude.is_file()
        and agents.is_file()
        and _LINK_AGENTS.search(claude.read_text(errors="replace"))
    ):
        return agents
    return claude


def find_markers(text: str) -> tuple[int, int] | None:
    """0-based line numbers of the BEGIN and END lines outside fenced code; None when absent."""
    fenced = False
    begins, ends = [], []
    for n, line in enumerate(text.splitlines()):
        if _FENCE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
        stripped = line.strip()
        if stripped == BEGIN:
            begins.append(n)
        elif stripped.startswith(BEGIN_PREFIX):
            raise GuideError("reading guide marker of another version")
        elif stripped == END:
            ends.append(n)
    if not begins and not ends:
        return None
    if len(begins) != 1 or len(ends) != 1 or begins[0] >= ends[0]:
        raise GuideError("reading guide markers are duplicated or unbalanced")
    return begins[0], ends[0]


def apply(text: str, block: str) -> str:
    """The entry text with the block between the markers, under `## Docs`, or appended as a new section.

    The text outside the markers (and outside the separators the insertion rules add) is kept byte
    for byte: only the generated lines and separators are rebuilt.
    """
    lines = text.splitlines(keepends=True)
    newline = "\r\n" if "\r\n" in text else "\n"
    block_lines = [line + newline for line in block.splitlines()]
    markers = find_markers(text)
    if markers:
        return "".join(lines[: markers[0]] + block_lines + lines[markers[1] + 1 :])
    head: list[str] = []
    i, fenced = 0, False
    while i < len(lines):
        head.append(lines[i])
        if _FENCE.match(lines[i]):
            fenced = not fenced
        elif not fenced and lines[i].rstrip() == "## Docs":
            break
        i += 1
    if i < len(lines):
        tail = lines[i + 1 :]
        if not head[-1].endswith("\n"):
            head[-1] += newline
        head.append(newline)
        head += block_lines
        if tail and tail[0].strip():
            head.append(newline)
        return "".join(head + tail)
    if text and not text.endswith("\n"):
        text += newline
    return text + newline + "## Docs" + newline + newline + "".join(block_lines)


def write(root: Path, inputs: dict, max_lines: int = MAX_ENTRY_LINES) -> str:
    """Render the guide and write it into the entry file; returns `wrote <rel>` or `unchanged <rel>`."""
    root = Path(root)
    entry = find_entry(root)
    rel = str(entry.relative_to(root))
    if not entry.is_file():
        raise GuideError("no CLAUDE.md in the repository root")
    if entry.is_symlink() or not entry.resolve().is_relative_to(root.resolve()):
        raise GuideError(f"{rel}: is a symbolic link or outside the repository")
    block = render(inputs)
    old_text = _read(entry)
    new_text = apply(old_text, block)
    n = len(new_text.splitlines())
    if n > max_lines:
        raise GuideError(
            f"{rel}: {n} lines after the write, over {max_lines}: move detail into docs/ first"
        )
    if new_text == old_text:
        return f"unchanged {rel}"
    fd, tmp = tempfile.mkstemp(dir=entry.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(new_text.encode("utf-8"))
        os.chmod(tmp, stat.S_IMODE(entry.stat().st_mode))
        os.replace(tmp, entry)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return f"wrote {rel}"


def check_entry(root: Path, inputs: dict) -> tuple[list[str], list[str]]:
    """(errors, warnings) about the entry file's reading guide for `docs-index check`."""
    root = Path(root)
    errors: list[str] = []
    warnings: list[str] = []
    entry = find_entry(root)
    rel = str(entry.relative_to(root))
    other_name = "AGENTS.md" if entry.name == "CLAUDE.md" else "CLAUDE.md"
    other = root / other_name
    if not entry.is_file():
        return errors, warnings
    if other.is_file():
        try:
            other_marked = find_markers(_read(other)) is not None
        except GuideError:
            other_marked = True
        try:
            entry_markers = find_markers(_read(entry))
        except GuideError as e:
            errors.append(f"{rel}: {e}")
            return errors, warnings
        if other_marked and entry_markers is not None:
            errors.append(
                f"CLAUDE.md and AGENTS.md both hold a reading guide: keep it only in {rel}"
            )
    try:
        markers = find_markers(_read(entry))
    except GuideError as e:
        errors.append(f"{rel}: {e}")
        return errors, warnings
    if markers is None:
        return errors, warnings
    try:
        expected = render(inputs).rstrip("\n")
    except GuideError as e:
        errors.append(f"{rel}: {e}")
        return errors, warnings
    lines = _read(entry).splitlines()
    between = "\n".join(lines[markers[0] : markers[1] + 1])
    if between != expected:
        warnings.append(
            f"{rel}: the reading guide is out of date "
            "(run tld ops docs-index guide --write)"
        )
    return errors, warnings
