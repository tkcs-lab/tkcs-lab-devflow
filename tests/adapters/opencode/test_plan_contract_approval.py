"""Plan-file approval: the version 2 record, its binding and `plan.py --approve-plan`."""
import hashlib
import json
import subprocess
import sys
from types import SimpleNamespace

import pytest

from plan_contract_support import (SLUG, Terminal, approve, commit_on, plan_only_commit, remote_head, reseal,
                                   spec_plan_commit)
from test_plan import BRANCH, PLAN, Inference, candidate, controller, git, repo, run as plan_session  # noqa: F401
from tld.plan import local


@pytest.fixture
def state(repo, tmp_path):
    return controller.state_root(tmp_path / "state", repo[0])


def approved(repo, monkeypatch, state, text=PLAN, **extra):
    project, pin = repo
    sha, path = plan_only_commit(project, pin, text, **extra)
    remote_head(monkeypatch, sha)
    return approve(project, state, path), sha, path


def orphan(project, sha):
    """A commit with the tree of `sha` and a parent that is unrelated to the base."""
    tree = git(project, "rev-parse", f"{sha}^{{tree}}")
    root = git(project, "commit-tree", git(project, "rev-parse", "HEAD^{tree}"), "-m", "unrelated")
    return git(project, "commit-tree", tree, "-p", root, "-m", "plan")


def test_plan_contract_approval_roundtrip(repo, monkeypatch, state):
    ident, sha, path = approved(repo, monkeypatch, state)
    stored = json.loads((state / f"{ident}.json").read_text())["record"]
    assert stored["version"] == local.PLAN_FILE_VERSION == 2 and stored["source"] == "plan-file"
    assert stored["plan_path"] == path and stored["confirmed_commands"] == []
    assert stored["candidate"] == candidate()
    binding = stored["binding"]
    assert binding["plan_commit"] == sha
    assert binding["plan_sha256"] == hashlib.sha256(PLAN.encode()).hexdigest()
    assert binding["manifest_digest"] == local.digest(controller.plan_manifest(PLAN))
    assert controller.load_approved(repo[0], state, ident, BRANCH) == stored
    assert git(repo[0], "branch", "--list") == "* trunk"


@pytest.mark.parametrize("message,change", [
    ("the approved plan file changed", lambda r: r["binding"].update(plan_sha256="0" * 64)),
    ("the approved plan no longer matches its candidate",
     lambda r: (r["candidate"].update(plan=r["candidate"]["plan"].replace("Document", "Describe")),
                r.update(digest=local.digest(r["candidate"])))),
    ("the approved manifest changed", lambda r: r["binding"].update(manifest_digest="0" * 64)),
    ("the approved plan commit is not on the approved base", "orphan"),
    ("the approved plan commit is not in this checkout; fetch the feature branch",
     lambda r: r["binding"].update(plan_commit="1" * 40)),
])
def test_plan_contract_approval_plan_edited_after_approval(repo, monkeypatch, state, message, change):
    ident, sha, _ = approved(repo, monkeypatch, state)
    if change == "orphan":
        other = orphan(repo[0], sha)
        change = lambda r: r["binding"].update(plan_commit=other)  # noqa: E731
    reseal(state, ident, change)
    with pytest.raises(local.Invalid) as caught:
        controller.load_approved(repo[0], state, ident, BRANCH)
    assert str(caught.value) == message


def test_plan_contract_approval_version_one_record_still_valid(repo, tmp_path):
    ident = plan_session(repo, tmp_path, Inference(candidate()), ["approve"])
    record = controller.load_approved(repo[0], tmp_path / "state", ident, BRANCH)
    assert record["version"] == 1 and "source" not in record and record["candidate"] == candidate()


@pytest.mark.parametrize("change", [
    lambda r: r.update(version=3),
    lambda r: r.update(version=1),
    lambda r: r.pop("source"),
    lambda r: r.update(source="other"),
], ids=["version-3", "version-1-with-source", "version-2-without-source", "version-2-other-source"])
def test_plan_contract_approval_unknown_record_version(repo, monkeypatch, state, change):
    ident, _, _ = approved(repo, monkeypatch, state)
    reseal(state, ident, change)
    with pytest.raises(local.Invalid, match="is not supported .*unauthenticated"):
        controller.load_approved(repo[0], state, ident, BRANCH)


def test_plan_contract_approval_confirmed_command_recorded(repo, monkeypatch, state, capsys):
    text = PLAN.replace("phases:\n", 'verify_after_merge: ["frobnicate --all"]\nphases:\n', 1)
    project, pin = repo
    sha, path = plan_only_commit(project, pin, text)
    remote_head(monkeypatch, sha)
    wrong = approve(project, state, path, ask=Terminal(answer="start local-plan 0000000000000000"))
    assert wrong is None and not list(state.glob("*.json"))
    capsys.readouterr()
    terminal = Terminal()
    ident = approve(project, state, path, ask=terminal)
    shown = capsys.readouterr().out
    assert f"{path} {hashlib.sha256(text.encode()).hexdigest()}" in shown
    assert "1. frobnicate --all" in shown and "Plan commit " + sha in shown and "scopes: " in shown
    assert terminal.prompts[0].startswith(f"Type start {SLUG} ")
    # the list, plan commit and candidate digest are repeated after the untrusted plan text
    tail = shown[shown.rindex(text.strip().splitlines()[-1]):]
    assert "1. frobnicate --all" in tail and "Plan commit " + sha in tail and "Candidate SHA-256 " in tail
    record = controller.load_approved(project, state, ident, BRANCH)
    assert record["confirmed_commands"] == ["frobnicate --all"]


def test_plan_contract_approval_sysml_change_refused(repo, monkeypatch, state, capsys):
    text = PLAN.replace("plan_slug: local-plan", "plan_slug: local-plan\nsysml_change: local-plan")
    project, pin = repo
    sha, path = plan_only_commit(project, pin, text)
    remote_head(monkeypatch, sha)
    with pytest.raises(local.Invalid, match="does not support sysml_change plans yet; use the Claude implement"):
        approve(project, state, path)
    assert not list(state.glob("*.json")) and capsys.readouterr().out == ""


def test_plan_contract_approval_version_one_manifest_accepted(repo, monkeypatch, state, capsys):
    ident, _, _ = approved(repo, monkeypatch, state)
    assert "scopes: {" in capsys.readouterr().out
    assert controller.load_approved(repo[0], state, ident, BRANCH)["version"] == 2
    project, pin = repo
    glob = PLAN.replace("touches: [hello.txt]", "touches: [hello.*]")
    sha, path = plan_only_commit(project, pin, glob)
    remote_head(monkeypatch, sha)
    ident = approve(project, state, path)
    assert "scopes: not derivable" in capsys.readouterr().out
    assert controller.load_approved(project, state, ident, BRANCH)["candidate"]["plan"] == glob


@pytest.mark.parametrize("case,message", [
    ("not-descending", "does not descend from the trusted base"),
    ("modifies", "may only add regular files"),
    ("disallowed-file", "unexpected candidate artifact: stray.txt"),
    ("wrong-plan-path", "the plan commit has no file at docs/missing/plan.md"),
    ("other-plan-path", "must be docs/local-plan/plan.md"),
])
def test_plan_contract_approval_tampered_commit_refused(repo, monkeypatch, state, case, message):
    project, pin = repo
    sha, path = plan_only_commit(
        project, pin, path="docs/other/plan.md" if case == "other-plan-path" else None,
        extra={"hello.txt": "changed\n"} if case == "modifies" else {"stray.txt": "x\n"} if case == "disallowed-file" else None)
    if case == "other-plan-path":
        path = "docs/other/plan.md"
    if case == "not-descending":
        sha = orphan(project, sha)
    if case == "wrong-plan-path":
        path = "docs/missing/plan.md"
    remote_head(monkeypatch, sha)
    with pytest.raises(local.Invalid, match=message):
        approve(project, state, path)
    assert not list(state.glob("*.json"))


def test_plan_contract_approval_local_branch_exists(repo, monkeypatch, state):
    project, pin = repo
    sha, path = plan_only_commit(project, pin)
    remote_head(monkeypatch, sha)
    git(project, "branch", BRANCH, pin[1])
    with pytest.raises(local.Invalid, match="the feature branch exists in this checkout; delete the local branch"):
        approve(project, state, path)
    assert not list(state.glob("*.json"))


def test_plan_contract_approval_branch_moved_before_record(repo, monkeypatch, state):
    project, pin = repo
    sha, path = plan_only_commit(project, pin)
    other = commit_on(project, pin[1], {path: PLAN + "\nMore.\n"})
    head = {"sha": sha}
    remote_head(monkeypatch, lambda: head["sha"])
    with pytest.raises(local.Invalid, match="the feature branch or the trusted base moved"):
        approve(project, state, path, ask=Terminal(on_prompt=lambda: head.update(sha=other)))
    assert not list(state.glob("*.json"))


def test_plan_contract_approval_unsafe_plan_text(repo, monkeypatch, state, capsys):
    project, pin = repo
    sha, path = plan_only_commit(project, pin, PLAN + "\x07bell\n")
    remote_head(monkeypatch, sha)
    with pytest.raises(local.Invalid, match="not safe text"):
        approve(project, state, path)
    assert capsys.readouterr().out == "" and not list(state.glob("*.json"))


def test_plan_contract_approval_fetch_without_ref(repo, monkeypatch, state):
    project, pin = repo
    sha, path = plan_only_commit(project, pin)
    remote_head(monkeypatch, sha)
    calls, missing = [], [True]
    real_has, real_git = controller.trust._has_commit, controller.trust._git

    def has_commit(where, commit):
        if commit == sha and missing:
            missing.clear()
            return False
        return real_has(where, commit)

    def recording_git(where, *args, **kwargs):
        calls.append(args)
        if args[0] == "fetch":
            return SimpleNamespace(returncode=0, stdout="")
        return real_git(where, *args, **kwargs)

    monkeypatch.setattr(controller.trust, "_has_commit", has_commit)
    monkeypatch.setattr(controller.trust, "_git", recording_git)
    assert approve(project, state, path)
    fetches = [args for args in calls if args[0] == "fetch" and args[-1] == sha]
    assert len(fetches) == 1 and "--no-write-fetch-head" in fetches[0]
    assert all(":" not in arg or arg.startswith("https://") for arg in fetches[0])
    assert git(project, "branch", "--list") == "* trunk"


@pytest.mark.parametrize("extra,message", [
    (["--approve-plan"], "--approve-plan requires --plan-path"),
    (["--approve-plan", "--plan-path", "docs/x/plan.md", "--sandbox", "/bin/true"], "takes no --sandbox"),
    (["--approve-plan", "--plan-path", "docs/x/plan.md", "--model-config", "m.json"], "takes no --sandbox"),
    (["--approve-plan", "--plan-path", "docs/x/plan.md", "BOARD"], "central board"),
])
def test_plan_contract_approval_cli_arguments(repo, tmp_path, monkeypatch, capsys, extra, message):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
    if "BOARD" in extra:
        extra.remove("BOARD")
        monkeypatch.setenv("TLD_BOARD_URL", "https://board.invalid")
    argv = ["--project", str(repo[0]), "--state-dir", str(tmp_path / "cli-state"), "--branch", BRANCH, *extra]
    assert controller.main(argv) == 1
    assert message in capsys.readouterr().err


def test_plan_contract_approval_remote_head_parsing(repo, monkeypatch):
    sha = "a" * 40
    rows = {"none": "", "one": f"{sha}\trefs/heads/{BRANCH}\n",
            "two": f"{sha}\trefs/heads/{BRANCH}\n{'b' * 40}\trefs/heads/x/{BRANCH}\n",
            "malformed": f"zzz\trefs/heads/{BRANCH}\n", "other-ref": f"{sha}\trefs/heads/other\n"}
    current = {}
    monkeypatch.setattr(controller.trust, "_git",
                        lambda *a, **k: SimpleNamespace(returncode=0, stdout=current["out"]))
    current["out"] = rows["one"]
    assert controller.remote_branch_head(repo[0], "https://github.com/example/fixture.git", BRANCH) == sha
    for name in ("none", "two", "malformed", "other-ref"):
        current["out"] = rows[name]
        with pytest.raises(local.Invalid):
            controller.remote_branch_head(repo[0], "https://github.com/example/fixture.git", BRANCH)
    monkeypatch.setattr(controller.trust, "_git", lambda *a, **k: None)
    with pytest.raises(local.Invalid):
        controller.remote_branch_head(repo[0], "https://github.com/example/fixture.git", BRANCH)


def test_plan_contract_approval_spec_variant_roundtrip(repo, monkeypatch, state):
    project, pin = repo
    sha, path = spec_plan_commit(project, pin)
    remote_head(monkeypatch, sha)
    ident = approve(project, state, path)
    record = controller.load_approved(project, state, ident, BRANCH)
    assert record["binding"]["spec"] is True
    base = f"openspec/changes/{SLUG}/"
    assert set(record["candidate"]["files"]) == {base + ".openspec.yaml", base + "proposal.md",
                                                  base + "specs/fixture/spec.md"}


def test_plan_contract_approval_escape_in_scope_error_is_scrubbed(repo, monkeypatch, state, capsys):
    glob = PLAN.replace("touches: [hello.txt]", 'touches: ["hello.*\\e[8m"]')
    project, pin = repo
    sha, path = plan_only_commit(project, pin, glob)
    remote_head(monkeypatch, sha)
    approve(project, state, path)
    out = capsys.readouterr().out
    assert "scopes: not derivable" in out and "\x1b" not in out
