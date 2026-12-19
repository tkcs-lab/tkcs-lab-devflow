import pytest

from tld.ops import reading_guide as rg
from tld.ops import sysml


def test_render_for_this_shape():
    """This repository's profile (spec, sysml, changelog, no ADRs) renders the exact 3.2 block."""
    inputs = rg.guide_inputs(
        {
            "spec": {},
            "sysml": {},
            "docs": {"index": "docs/README.md", "changelog": {"file": "CHANGELOG.md"}},
        },
        "docs/README.md",
    )
    expected = """<!-- tld:reading-guide v1 -->
Take each answer from the first source below that has it, read only the part you need, then stop.

1. A `Read first:` line in your prompt or brief: open those docs first.
2. How it works or how to do something: [docs/README.md](docs/README.md), then only the rows that match.
3. Required behaviour, rules and exact messages: list `openspec/specs/`, then read only the matching `### Requirement` block of `openspec/specs/<capability>/spec.md`.
4. Which parts exist and how they connect: [docs/architecture.md](docs/architecture.md); open `sysml/model/` only to change the model.
5. What changed in a release: [CHANGELOG.md](CHANGELOG.md), only the section you need.
6. The code: search for the symbol, path or exact message text, then read only the lines around each hit.

Do not read every doc. Skip `archive/` directories, the plans under `docs/plans/`, `openspec/changes/` and `sysml/changes/` unless your task names them.
<!-- /tld:reading-guide -->
"""
    assert rg.render(inputs) == expected


def test_guide_inputs_reads_the_profile():
    inputs = rg.guide_inputs(
        {
            "spec": {},
            "docs": {
                "index": "docs/README.md",
                "adr_dir": "docs/adr/",
                "changelog": {"file": "CHANGELOG.md"},
                "plan_dir": "plans/",
            },
        },
        "docs/README.md",
    )
    assert inputs == {
        "index": "docs/README.md",
        "spec": True,
        "sysml": False,
        "adr": "docs/adr/README.md",
        "changelog": "CHANGELOG.md",
        "plan_dir": "plans",
    }


def test_guide_inputs_treats_a_non_dict_profile_as_empty():
    assert rg.guide_inputs(None, "docs/README.md")["spec"] is False
    assert rg.guide_inputs(["not", "a", "dict"], "docs/README.md")["sysml"] is False


@pytest.mark.parametrize("key", ["spec", "sysml", "adr", "changelog"])
def test_guide_renders_only_declared_sources(key):
    base = {
        "index": "docs/README.md",
        "spec": False,
        "sysml": False,
        "adr": None,
        "changelog": None,
        "plan_dir": "docs/plans",
    }
    marker = {
        "spec": "openspec/specs/",
        "sysml": rg.ARCHITECTURE_DOC,
        "adr": "docs/adr/README.md",
        "changelog": "CHANGELOG.md",
    }[key]
    off = rg.render(dict(base, **{key: False if key != "adr" else None}))
    on = rg.render(dict(base, **{key: True if key in ("spec", "sysml") else marker}))
    assert marker in on
    assert marker not in off
    assert len(on.splitlines()) == len(off.splitlines()) + 1


def test_guide_uses_the_profile_index_path():
    inputs = rg.guide_inputs(
        {"docs": {"index": "handbook/INDEX.md"}}, "handbook/INDEX.md"
    )
    assert "handbook/INDEX.md" in rg.render(inputs)


def test_adr_index_defaults_to_readme_in_adr_dir():
    inputs = rg.guide_inputs({"docs": {"adr_dir": "docs/adr/"}}, "docs/README.md")
    assert inputs["adr"] == "docs/adr/README.md"
    assert "docs/adr/README.md" in rg.render(inputs)


def test_block_has_both_markers():
    block = rg.render(
        rg.guide_inputs({"docs": {"index": "docs/README.md"}}, "docs/README.md")
    )
    lines = block.splitlines()
    assert lines[0] == rg.BEGIN
    assert lines[-1] == rg.END
    assert block.endswith("\n")


def test_render_is_deterministic():
    inputs = rg.guide_inputs(
        {
            "spec": {},
            "sysml": {},
            "docs": {"index": "docs/README.md", "changelog": {"file": "CHANGELOG.md"}},
        },
        "docs/README.md",
    )
    assert rg.render(inputs) == rg.render(inputs)


@pytest.mark.parametrize(
    "value",
    ["/abs.md", "../x.md", "a\\b.md", "a)b.md", "a]b.md", "a\nb.md", "a<b.md", ""],
)
def test_check_path_refuses(value):
    with pytest.raises(rg.GuideError, match="cannot go into the entry file"):
        rg.check_path(value, "index")


def test_architecture_doc_matches_sysml_outputs():
    assert rg.ARCHITECTURE_DOC == sysml.OUTPUTS[1]


def test_find_markers_none():
    assert rg.find_markers("# Docs\n\nNo guide here.\n") is None


def test_find_markers_one_pair():
    text = "head\n" + rg.BEGIN + "\nmiddle\n" + rg.END + "\ntail\n"
    assert rg.find_markers(text) == (1, 3)


def test_find_markers_duplicated_begin():
    text = rg.BEGIN + "\na\n" + rg.BEGIN + "\nb\n" + rg.END + "\n"
    with pytest.raises(rg.GuideError, match="duplicated or unbalanced"):
        rg.find_markers(text)


def test_find_markers_end_before_begin():
    text = rg.END + "\na\n" + rg.BEGIN + "\nb\n" + rg.END + "\n"
    with pytest.raises(rg.GuideError, match="duplicated or unbalanced"):
        rg.find_markers(text)


def test_find_markers_unterminated_begin():
    with pytest.raises(rg.GuideError, match="duplicated or unbalanced"):
        rg.find_markers("a\n" + rg.BEGIN + "\nb\n")


def test_find_markers_other_version():
    with pytest.raises(rg.GuideError, match="another version"):
        rg.find_markers(rg.BEGIN_PREFIX + "v2 -->\n")


def test_find_markers_ignores_a_fenced_block():
    text = "```\n" + rg.BEGIN + "\n" + rg.END + "\n```\nreal text\n"
    assert rg.find_markers(text) is None


def test_find_markers_ignores_a_fenced_marker_of_another_version():
    text = "~~~\n" + rg.BEGIN_PREFIX + "v9 -->\n~~~\n"
    assert rg.find_markers(text) is None


def test_apply_replaces_between_markers():
    block = rg.render(
        rg.guide_inputs({"docs": {"index": "docs/README.md"}}, "docs/README.md")
    )
    text = "keep head\n" + rg.BEGIN + "\nstale guide\n" + rg.END + "\nkeep tail\n"
    out = rg.apply(text, block)
    assert out.startswith("keep head\n")
    assert out.endswith("keep tail\n")
    assert rg.BEGIN in out and rg.END in out
    assert "stale guide" not in out


def test_apply_inserts_under_docs_heading():
    block = rg.render(
        rg.guide_inputs({"docs": {"index": "docs/README.md"}}, "docs/README.md")
    )
    text = "# Repo\n\n## Docs\n\n## Commands\n\n- test\n"
    out = rg.apply(text, block)
    assert out.startswith("# Repo\n\n## Docs\n\n")
    assert rg.BEGIN in out
    assert "\n## Commands\n\n- test\n" in out
    assert out.count("## Docs") == 1


def test_apply_appends_docs_section():
    block = rg.render(
        rg.guide_inputs({"docs": {"index": "docs/README.md"}}, "docs/README.md")
    )
    out = rg.apply("# Repo\n\nNothing here.\n", block)
    assert out.endswith("\n## Docs\n\n" + block)
    assert out.count("## Docs") == 1


def test_find_entry_agents_when_claude_links_it(tmp_path):
    write(tmp_path, "CLAUDE.md", "# Repo\n\nRead [AGENTS.md](AGENTS.md) first.\n")
    write(tmp_path, "AGENTS.md", "# Agents\n")
    assert rg.find_entry(tmp_path) == tmp_path / "AGENTS.md"


def test_find_entry_agents_when_claude_links_it_with_dot_slash(tmp_path):
    write(tmp_path, "CLAUDE.md", "# Repo\n\nRead [AGENTS.md](./AGENTS.md) first.\n")
    write(tmp_path, "AGENTS.md", "# Agents\n")
    assert rg.find_entry(tmp_path) == tmp_path / "AGENTS.md"


def test_find_entry_claude_when_agents_exists_but_is_not_linked(tmp_path):
    write(tmp_path, "CLAUDE.md", "# Repo\n\nNo link.\n")
    write(tmp_path, "AGENTS.md", "# Agents\n")
    assert rg.find_entry(tmp_path) == tmp_path / "CLAUDE.md"


def test_find_entry_claude_when_agents_missing(tmp_path):
    write(tmp_path, "CLAUDE.md", "# Repo\n\nRead [AGENTS.md](AGENTS.md) first.\n")
    assert rg.find_entry(tmp_path) == tmp_path / "CLAUDE.md"


def write(root, rel, text):
    from pathlib import Path

    path = Path(root) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


@pytest.mark.parametrize(
    "spec_value,sysml_value,want_spec,want_sysml",
    [
        (None, None, False, False),
        ({}, {}, True, True),
        ({"version": "2.1.0"}, {"subset": 1}, True, True),
        ("2.1.0", "1", False, False),
        ([], [], False, False),
    ],
)
def test_guide_inputs_enable_spec_and_sysml_only_for_mappings(
    spec_value, sysml_value, want_spec, want_sysml
):
    profile = {"docs": {"index": "docs/README.md"}}
    if spec_value is not None:
        profile["spec"] = spec_value
    if sysml_value is not None:
        profile["sysml"] = sysml_value
    inputs = rg.guide_inputs(profile, "docs/README.md")
    assert inputs["spec"] is want_spec
    assert inputs["sysml"] is want_sysml


@pytest.mark.parametrize("spec_value", [None, "", 0, [], "text", True])
def test_guide_inputs_spec_must_be_a_mapping(spec_value):
    profile = {"docs": {"index": "docs/README.md"}}
    if spec_value is not None:
        profile["spec"] = spec_value
    assert rg.guide_inputs(profile, "docs/README.md")["spec"] is False


@pytest.mark.parametrize("sysml_value", [None, "", 0, [], "text", True])
def test_guide_inputs_sysml_must_be_a_mapping(sysml_value):
    profile = {"docs": {"index": "docs/README.md"}}
    if sysml_value is not None:
        profile["sysml"] = sysml_value
    assert rg.guide_inputs(profile, "docs/README.md")["sysml"] is False


@pytest.mark.parametrize(
    "spec,sysml,tail",
    [
        (False, False, "`archive/` directories and the plans under `docs/plans/`"),
        (
            True,
            False,
            "`archive/` directories, the plans under `docs/plans/` and `openspec/changes/`",
        ),
        (
            False,
            True,
            "`archive/` directories, the plans under `docs/plans/` and `sysml/changes/`",
        ),
        (
            True,
            True,
            "`archive/` directories, the plans under `docs/plans/`, `openspec/changes/` "
            "and `sysml/changes/`",
        ),
    ],
)
def test_skip_list_joins_the_last_two_with_and(spec, sysml, tail):
    profile = {"docs": {"index": "docs/README.md"}}
    if spec:
        profile["spec"] = {}
    if sysml:
        profile["sysml"] = {}
    block = rg.render(rg.guide_inputs(profile, "docs/README.md"))
    skip_line = next(
        line for line in block.splitlines() if line.startswith("Do not read every doc.")
    )
    assert (
        skip_line == f"Do not read every doc. Skip {tail} unless your task names them."
    )


def test_adr_index_needs_adr_dir_to_be_included():
    """An explicit adr_index counts only when adr_dir is set; adr_dir defaults the README path."""
    base = {"docs": {"index": "docs/README.md"}}
    assert (
        rg.guide_inputs(
            {**base, "docs": {"adr_index": "docs/adr/INDEX.md"}}, "docs/README.md"
        )["adr"]
        is None
    )
    inputs = rg.guide_inputs(
        {"docs": {"adr_dir": "docs/adr", "adr_index": "docs/adr/INDEX.md"}},
        "docs/README.md",
    )
    assert inputs["adr"] == "docs/adr/INDEX.md"
    inputs = rg.guide_inputs({"docs": {"adr_dir": "docs/adr/"}}, "docs/README.md")
    assert inputs["adr"] == "docs/adr/README.md"


def test_write_keeps_the_entry_mode(tmp_path):
    write(tmp_path, "CLAUDE.md", "# Repo\n\nText.\n")
    import os

    os.chmod(tmp_path / "CLAUDE.md", 0o644)
    inputs = rg.guide_inputs({"docs": {"index": "docs/README.md"}}, "docs/README.md")
    assert rg.write(tmp_path, inputs) == "wrote CLAUDE.md"
    assert oct(os.stat(tmp_path / "CLAUDE.md").st_mode & 0o777) == "0o644"


def test_write_keeps_crlf_line_endings(tmp_path):
    write(tmp_path, "CLAUDE.md", "# Repo\r\n\r\nText.\r\n")
    inputs = rg.guide_inputs({"docs": {"index": "docs/README.md"}}, "docs/README.md")
    assert rg.write(tmp_path, inputs) == "wrote CLAUDE.md"
    raw = (tmp_path / "CLAUDE.md").read_bytes()
    assert b"\r\n" in raw
    assert raw.split(b"\n")[0] == b"# Repo\r"


def test_apply_marker_replacement_keeps_mixed_endings_outside_markers():
    block = rg.render(
        rg.guide_inputs({"docs": {"index": "docs/README.md"}}, "docs/README.md")
    )
    head = "head one\r\nhead two\n"
    tail = "tail one\r\ntail two"
    text = head + rg.BEGIN + "\nstale\n" + rg.END + "\n" + tail
    out = rg.apply(text, block)
    assert out.startswith(head)
    assert out.endswith(tail)
    assert rg.BEGIN in out and rg.END in out and "stale" not in out


def test_apply_marker_replacement_without_final_newline_keeps_bytes():
    block = rg.render(
        rg.guide_inputs({"docs": {"index": "docs/README.md"}}, "docs/README.md")
    )
    text = "head\n" + rg.BEGIN + "\nstale\n" + rg.END + "\ntail no newline"
    out = rg.apply(text, block)
    assert out == "head\n" + block.rstrip("\n") + "\ntail no newline"


def test_apply_docs_insertion_without_final_newline_keeps_bytes():
    block = rg.render(
        rg.guide_inputs({"docs": {"index": "docs/README.md"}}, "docs/README.md")
    )
    text = "# Repo\n\n## Docs\n\n## Commands\n\n- test"
    out = rg.apply(text, block)
    assert out == (
        "# Repo\n\n## Docs\n\n" + block.rstrip("\n") + "\n\n## Commands\n\n- test"
    )


def test_apply_terminates_a_docs_heading_without_final_newline():
    block = rg.render(
        rg.guide_inputs({"docs": {"index": "docs/README.md"}}, "docs/README.md")
    )
    text = "# Repo\n\n## Docs"
    out = rg.apply(text, block)
    assert out == "# Repo\n\n## Docs\n" + "\n" + block


def test_apply_does_not_treat_an_indented_docs_line_as_a_heading():
    block = rg.render(
        rg.guide_inputs({"docs": {"index": "docs/README.md"}}, "docs/README.md")
    )
    text = "# Repo\n\n    ## Docs\n\nText.\n"
    out = rg.apply(text, block)
    assert out == "# Repo\n\n    ## Docs\n\nText.\n" + "\n## Docs\n\n" + block
    assert out.count("## Docs") == 2


def test_apply_appends_crlf_block_with_crlf_endings(tmp_path):
    block = rg.render(
        rg.guide_inputs({"docs": {"index": "docs/README.md"}}, "docs/README.md")
    )
    path = tmp_path / "CLAUDE.md"
    path.write_bytes(b"# Repo\r\n\r\nText.\r\n")
    inputs = rg.guide_inputs({"docs": {"index": "docs/README.md"}}, "docs/README.md")
    assert rg.write(tmp_path, inputs) == "wrote CLAUDE.md"
    raw = path.read_bytes()
    assert raw == (
        b"# Repo\r\n\r\nText.\r\n"
        b"\r\n## Docs\r\n\r\n" + block.encode("utf-8").replace(b"\n", b"\r\n")
    )


def test_repeated_writes_are_byte_identical(tmp_path):
    inputs = rg.guide_inputs({"docs": {"index": "docs/README.md"}}, "docs/README.md")
    write(tmp_path, "CLAUDE.md", "# Repo\r\n\r\nText.\r\n")
    assert rg.write(tmp_path, inputs) == "wrote CLAUDE.md"
    first = (tmp_path / "CLAUDE.md").read_bytes()
    assert rg.write(tmp_path, inputs) == "unchanged CLAUDE.md"
    assert (tmp_path / "CLAUDE.md").read_bytes() == first


def test_write_refuses_undecodable_entry(tmp_path):
    import os

    path = tmp_path / "CLAUDE.md"
    path.write_bytes(b"# Repo\n\n" + b"\xff\xfe\x80abc\n")
    inputs = rg.guide_inputs({"docs": {"index": "docs/README.md"}}, "docs/README.md")
    with pytest.raises(rg.GuideError, match="not valid UTF-8"):
        rg.write(tmp_path, inputs)
    assert path.read_bytes().startswith(b"# Repo\n")


def test_check_entry_malformed_markers_with_other_marked(tmp_path):
    """R1 regression: the other file holds markers and the entry has malformed ones."""
    write(tmp_path, "CLAUDE.md", "# Repo\n\n<!-- tld:reading-guide v1 -->\nbroken\n")
    write(
        tmp_path,
        "AGENTS.md",
        "# Agents\n\n<!-- tld:reading-guide v1 -->\nguide\n<!-- /tld:reading-guide -->\n",
    )
    inputs = rg.guide_inputs({"docs": {"index": "docs/README.md"}}, "docs/README.md")
    errors, warnings = rg.check_entry(tmp_path, inputs)
    assert errors == ["CLAUDE.md: reading guide markers are duplicated or unbalanced"]
    assert warnings == []


def test_reading_protocol_names_every_guide_source():
    """The policy's Reading protocol names every source the renderer can emit."""
    from conftest import ROOT

    text = (ROOT / "playbooks" / "policies" / "docs.md").read_text()
    for term in [
        "`Read first:`",
        "openspec/specs/",
        "### Requirement",
        "docs/architecture.md",
        "sysml/model/",
        "ADR index",
        "changelog",
        "archive/",
        "openspec/changes/",
        "sysml/changes/",
    ]:
        assert term in text, f"policy does not mention {term!r}"
