"""Disposable Git repositories and fake runtime services for the attended quick route."""
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import ROOT

sys.path.insert(0, str(ROOT / "adapters/opencode"))
from quick import Journal, bounded, checked_changes, do_quick, snapshot  # noqa: E402
from quick_bridge import Bridge, action_for, serve  # noqa: E402
from quick_git import Blocked, Remote  # noqa: E402
from tld.guard.action import Action  # noqa: E402
from tld.guard.quick import Grant, Scope, canonical_path  # noqa: E402


def git(path, *args):
    return subprocess.check_output(["git", "-C", str(path), *args], text=True).strip()


@pytest.fixture
def quick_repo(tmp_path):
    project = tmp_path / "trusted"
    project.mkdir()
    git(project, "init", "-q", "-b", "trunk")
    git(project, "config", "user.name", "Fixture")
    git(project, "config", "user.email", "fixture@example.invalid")
    (project / "hello.txt").write_text("before\n")
    (project / "private.txt").write_text("original\n")
    git(project, "add", ".")
    git(project, "commit", "-qm", "base")
    base = git(project, "rev-parse", "HEAD")
    profile = {
        "git": {"main_branch": "trunk", "bot_login": "fixture-agent", "branch_pattern": "<type>/<kebab-case>",
                "branch_types": ["feature"], "codeowners": ["fixture-owner"]},
        "verify": {"fast": ["true"], "dod": ["true"]},
        "hooks": {"protect_paths": ["private.txt"], "disable": ["no-merge"]},
        "release": {"workflow": "custom.yml"},
    }
    return project, ("trunk", base), profile


def event(tool, args=None, *, phase="before", sid="ses_primary", call="call_a", answers=None):
    value = {"phase": phase, "tool": tool, "session": sid, "call": call}
    if phase == "before":
        value["args"] = args
    else:
        value["answers"] = answers
    return value


def choice(bridge, answer):
    assert bridge.handle(event("question", bridge.question())).verdict == "allow"
    assert bridge.handle(event("question", phase="after", answers=[[answer]])).verdict == "allow"


@pytest.mark.parametrize("command,reason", [
    ("git push origin HEAD:trunk", "no-merge"),
    ("git push --force origin HEAD:feature/quick", "no-force-push"),
    ("git tag v5.0.0", "no-git-tag"),
    ("gh pr merge 3", "no-merge"),
    ("gh pr review 3 --approve", "no-merge"),
    ("echo harmless > private.txt", "protect-paths"),
    ("cp hello.txt .env", "protect-paths"),
    ("printf '%s' test > hello.txt", "only direct writes"),
    ("sh ./verify.sh", "only direct writes"),
    ("git push '", "cannot parse"),
])
def test_shell_denials(quick_repo, command, reason):
    project, (main, base), profile = quick_repo
    scope = Scope(str(project), main, base, "feature/quick", frozenset({"hello.txt"}), profile)
    bridge = Bridge(scope, 14, "Update a fixture", lambda: 14)
    choice(bridge, "Authorize")
    verdict = bridge.handle(event("bash", {"command": command}))
    assert verdict.verdict == "deny"
    assert reason in verdict.reason


@pytest.mark.parametrize("path", [".env", "private.txt", ".github/workflows/custom.yml", "a.lock",
                                  ".git/config", ".opencode/config.json", "../outside", "other.txt"])
def test_direct_writes_respect_trusted_policy(quick_repo, path):
    project, (main, base), profile = quick_repo
    scope = Scope(str(project), main, base, "feature/quick", frozenset({"hello.txt"}), profile)
    verdict = scope.pre_action(Action("write", str(project), str(project), path=path))
    assert verdict.verdict == "deny"


def test_scope_and_question_lifecycle(quick_repo):
    project, (main, base), profile = quick_repo
    scope = Scope(str(project), main, base, "feature/quick", frozenset({"hello.txt", "symlink"}), profile)
    (project / "symlink").symlink_to(project / "private.txt")
    bridge = Bridge(scope, None, "Update a fixture", lambda: 14)
    write = {"filePath": str(project / "hello.txt"), "newString": "after", "oldString": "before"}
    assert bridge.handle(event("edit", write)).verdict == "deny"
    assert bridge.handle(event("question", phase="after", answers=[["Authorize"]])).verdict == "deny"
    assert bridge.handle(event("question", bridge.question())).verdict == "allow"
    assert bridge.handle(event("question", phase="after", sid="ses_child", answers=[["Authorize"]])).verdict == "deny"
    assert bridge.handle(event("question", phase="after", answers=[["Authorize"]])).verdict == "allow"
    assert bridge.handle(event("edit", write, sid="ses_child")).verdict == "deny"
    assert bridge.handle(event("edit", write)).verdict == "allow"
    token = "gh" + "p_" + "b7NZg8mH3qWrT2KaPx6cUMyAeVj6Y4rD9Xn0"
    assert bridge.handle(event("edit", {**write, "newString": token})).verdict == "deny"
    assert bridge.handle(event("edit", {**write, "filePath": str(project / "symlink")})).verdict == "deny"
    expired = Grant(scope, "ses_primary", 14, time.monotonic() - 1)
    assert expired.check(action_for(scope, "edit", "ses_primary", write)).verdict == "deny"
    choice(bridge, "Finish")
    assert bridge.handle(event("edit", write)).verdict == "deny"


def transport(path, data):
    with socket.socket(socket.AF_UNIX) as client:
        client.connect(str(path))
        client.sendall(data)
        client.shutdown(socket.SHUT_WR)
        with client.makefile("rb") as stream:
            return json.load(stream)


@pytest.mark.parametrize("data", [
    b"{}\n", b"[]\n", b"{\n", b"{}", b'{"a":1,"a":2}\n',
    json.dumps(event("write", {"filePath": 7, "content": "x"})).encode() + b"\n",
    json.dumps(event("apply_patch", {"patchText": "ignored"})).encode() + b"\n",
    json.dumps(event("task", {})).encode() + b"\n",
    json.dumps(event("github_merge_pull_request", {})).encode() + b"\n",
])
def test_malformed_or_unsupported_tool_events_fail_closed(quick_repo, data, tmp_path):
    project, (main, base), profile = quick_repo
    scope = Scope(str(project), main, base, "feature/quick", frozenset({"hello.txt"}), profile)
    bridge = Bridge(scope, 3, "Update a fixture", lambda: 3)
    path = tmp_path / "guard.sock"
    with serve(path, bridge):
        assert transport(path, data)["verdict"] == "deny"
    assert not path.exists()
    assert (project / "hello.txt").read_text() == "before\n"


class FakeRemote:
    number = staticmethod(Remote.number)

    def __init__(self, project, scope):
        self.scope = scope
        self.calls = []
        self.pr = None

    def identity(self):
        return "fixture-agent"

    def branch_available(self):
        pass

    def tracking(self, issue, title, request, login, run):
        self.calls.append("tracking")
        return 17

    def publish(self, stage, head, title, body):
        self.calls.append("publish")
        assert git(stage, "show", f"{head}:hello.txt") == "after"
        assert git(stage, "rev-parse", f"{head}^") == self.scope.base
        assert git(stage, "rev-parse", f"refs/heads/{self.scope.branch}") == head
        assert "Closes #17" in body
        self.pr = {"number": 22, "html_url": "https://example.invalid/pr/22"}
        return self.pr

    def request_review(self, number, owners):
        self.calls.append(("review_request", number, owners))

    def checks(self, number, head):
        self.calls.append("checks")
        return {"checks": [{"name": "verify", "status": "completed", "conclusion": "success"}],
                "statuses": []}


class FakeRuntime:
    def __init__(self):
        self.fail = self.omit_role = self.interrupt = self.indirect = self.refuse = False
        self.findings = 0
        self.builds = self.reviews = 0
        self.checks = []

    def build(self, tree, bridge, prompt):
        self.builds += 1
        if self.interrupt:
            raise KeyboardInterrupt
        if self.refuse:
            choice(bridge, "Stop")
            raise Blocked("no native approval")
        choice(bridge, "Authorize")
        file = tree / "hello.txt"
        assert bridge.handle(event("write", {"filePath": str(file), "content": "after\n"})).verdict == "allow"
        file.write_text("after\n")
        if self.indirect:
            (tree / "private.txt").write_text("unexpected\n")
        choice(bridge, "Finish")

    def verify(self, tree, argv):
        self.checks.append(argv[-1])
        return int(self.fail)

    def review(self, tree, prompt):
        self.reviews += 1
        point = prompt.split(" at ", 1)[1].split(".")[0]
        if self.omit_role:
            return "Missing structured result."
        if self.findings:
            self.findings -= 1
            return f"AGENT-REPORT code-reviewer at={point} verdict=findings blocking=1 non_blocking=0"
        return f"AGENT-REPORT code-reviewer at={point} verdict=pass blocking=0 non_blocking=0"


@pytest.fixture
def route(quick_repo, tmp_path):
    project, pin, profile = quick_repo
    directory = tmp_path / "test-run"
    directory.mkdir()
    journal = Journal(directory / "status.json")
    runtime = FakeRuntime()
    profile["roles"] = {"required": [{"role": "code-reviewer", "at": ["implement_final"], "blocking": True}]}
    args = SimpleNamespace(size="S", path=["hello.txt"], request="Update fixture output", title="Update fixture",
                           issue=None, binary=None, models=None, ci_wait=0)
    remotes = []

    def remote_factory(*values):
        remote = FakeRemote(*values)
        remotes.append(remote)
        return remote

    def run():
        return do_quick(args, journal, project, pin, profile, directory, lambda *a: runtime, remote_factory)

    return run, args, journal, runtime, remotes, profile


def test_permitted_quick_happy_path(route):
    run, _, journal, runtime, remotes, _ = route
    assert run() == 0
    assert runtime.checks == ["true", "true"]
    assert runtime.builds == runtime.reviews == 1
    assert remotes[0].calls == ["tracking", "publish", ("review_request", 22, ["fixture-owner"]), "checks"]
    assert journal.data["issue"] == 17 and journal.data["pr"] == 22
    assert journal.data["ci"]["checks"][0]["conclusion"] == "success"


def test_large_request_refuses_before_mutation(route):
    run, args, _, runtime, remotes, _ = route
    args.size = "L"
    with pytest.raises(Blocked, match="use Plan"):
        run()
    assert not remotes and runtime.builds == 0


@pytest.mark.parametrize("fault,reason", [
    ("fail", "fast failed"), ("omit_role", "did not return"), ("indirect", "outside the approved scope"),
    ("refuse", "no native approval"),
])
def test_quick_stops_before_publish(route, fault, reason):
    run, _, _, runtime, remotes, _ = route
    setattr(runtime, fault, True)
    with pytest.raises(Blocked, match=reason):
        run()
    assert "publish" not in remotes[0].calls


def test_interrupted_approval_never_creates_issue(route):
    run, _, journal, runtime, remotes, _ = route
    runtime.interrupt = True
    with pytest.raises(KeyboardInterrupt):
        run()
    assert json.loads(journal.path.read_text())["status"] == "awaiting_authorization"
    assert not remotes[0].calls


def test_fix_round_is_bounded(route):
    run, _, _, runtime, remotes, _ = route
    runtime.findings = 2
    with pytest.raises(Blocked, match="bounded fix round"):
        run()
    assert runtime.builds == runtime.reviews == 2
    assert "publish" not in remotes[0].calls


def test_unsupported_required_role_blocks_at_preflight(route):
    run, _, _, runtime, remotes, profile = route
    profile["roles"]["required"].append({"role": "reflektor", "at": ["dod"]})
    with pytest.raises(Blocked, match="required role reflektor"):
        run()
    assert runtime.builds == 0 and not remotes


@pytest.mark.parametrize("path", [".", "", "a/../b", "/a", "a\\b", "a\0b", "a//b"])
def test_invalid_scope_paths(path):
    assert not canonical_path(path)


def test_integrated_split_write_scan(quick_repo):
    project, (main, base), profile = quick_repo
    scope = Scope(str(project), main, base, "feature/quick", frozenset({"hello.txt"}), profile)
    before = snapshot(project)
    after = {**before, "hello.txt": (before["hello.txt"][0], ("gh" + "p_" + "b7NZg8mH3qWrT2KaPx6cUMyAeVj6Y4rD9Xn0").encode())}
    with pytest.raises(Blocked, match="secret-scan"):
        checked_changes(scope, before, after)


def test_bounded_checks_do_not_drop_manual_rows(route):
    _, args, _, _, _, profile = route
    profile["verify"]["dod_manual"] = ["Inspect output"]
    with pytest.raises(Blocked, match="manual or conditional"):
        bounded(args, profile)


def test_stolen_grant_denies_a_child_directly(quick_repo):
    project, (main, base), profile = quick_repo
    scope = Scope(str(project), main, base, "feature/quick", frozenset({"hello.txt"}), profile)
    grant = Grant(scope, "ses_primary", 14, time.monotonic() + 10)
    event = Action("write", str(project), str(project), path="hello.txt", session_id="ses_child")
    assert grant.check(event).verdict == "deny"


def test_ambiguous_tracking_creation_never_retries(quick_repo):
    project, (main, base), profile = quick_repo
    scope = Scope(str(project), main, base, "feature/quick", frozenset({"hello.txt"}), profile)
    calls = []

    def lost_reply():
        calls.append("create")
        raise Blocked("result unavailable")

    bridge = Bridge(scope, None, "Update a fixture", lost_reply)
    assert bridge.handle(event("question", bridge.question())).verdict == "allow"
    with pytest.raises(Blocked, match="result unavailable"):
        bridge.handle(event("question", phase="after", answers=[["Authorize"]]))
    assert bridge.handle(event("question", bridge.question())).verdict == "deny"
    assert calls == ["create"]


def test_remote_publication_only_uses_the_bound_feature_ref(quick_repo, monkeypatch):
    from quick_git import trust

    project, (main, base), profile = quick_repo
    url = "https://github.com/example/disposable.git"
    git(project, "remote", "add", "origin", url)
    scope = Scope(str(project), main, base, "feature/quick", frozenset({"hello.txt"}), profile)
    remote = Remote(project, scope)
    actions = []
    head = "2" * 40

    def fake_output(argv, **kwargs):
        actions.append(tuple(argv))
        return b""

    def fake_api(suffix, *args):
        actions.append((suffix, *args))
        return {"number": 7}

    monkeypatch.setattr("quick_git.output", fake_output)
    monkeypatch.setattr(remote, "api", fake_api)
    monkeypatch.setattr(trust, "remote_default", lambda *_: (main, base))
    assert remote.publish(project, head, "Change", "Body") == {"number": 7}
    assert [action[-3:] for action in actions[:2]] == [
        ("--heads", url, "refs/heads/feature/quick"),
        ("push", url, f"{head}:refs/heads/feature/quick"),
    ]
    assert actions[2] == ("/pulls", "-f", "title=Change", "-f", "body=Body",
                          "-f", "base=trunk", "-f", "head=feature/quick")

    monkeypatch.setattr(trust, "remote_default", lambda *_: (main, "3" * 40))
    actions.clear()
    with pytest.raises(Blocked, match="default branch moved"):
        remote.publish(project, head, "Change", "Body")
    assert len(actions) == 1 and "--heads" in actions[0]


def test_private_umask_allows_a_new_regular_file(quick_repo):
    project, (main, base), profile = quick_repo
    scope = Scope(str(project), main, base, "feature/quick", frozenset({"new.txt"}), profile)
    before = snapshot(project)
    after = {**before, "new.txt": (0o600, b"new file\n")}
    assert checked_changes(scope, before, after)[0] == ["new.txt"]
    with pytest.raises(Blocked, match="new executables"):
        checked_changes(scope, before, {**after, "new.txt": (0o700, b"new file\n")})
