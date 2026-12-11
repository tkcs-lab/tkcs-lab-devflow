"""Attended planning with fake inference, temporary Git trees and no remote writes."""

import errno
import json
import os
import pty
import re
import select
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest
import yaml

from conftest import ROOT
from test_foundation import pinned_binary  # noqa: F401
from test_quick import git

sys.path.insert(0, str(ROOT / "adapters/opencode"))
import plan as controller  # noqa: E402
from tld.plan import local  # noqa: E402

BRANCH = "feature/local-plan"
PLAN = """# Local plan
> Historical record once merged: read it only to understand why a change was made.

## Summary
**Use it:** Open the fixture and read the updated example. Run the fixture check.
**Scope:** Update the example and its reference documentation.
**Review focus:** Review the example text in section 3.

## 1. Goal
Document the example behavior.

## 2. Current state
The example lives at hello.txt:1.

## 3. Design
Display the example first, with its description on the next line.

## 5. Manual steps
For mb1-check-access, sign in and confirm the example is visible.

## 6. Risks and open questions
Stop if the example cannot be opened.

## Implementation manifest

```yaml
plan_slug: local-plan
feature_branch: feature/local-plan
manual_before:
  - id: mb1-check-access
    title: Check example access
    why: The example update needs access
    done_when: The example opens
phases:
  - id: example
    title: Update the example
    complexity: S
    touches: [hello.txt]
    brief: "1. Change hello.txt to start with the example."
    acceptance: ["grep -q Example hello.txt exits 0"]
  - id: retire
    title: Update reference documentation
    complexity: S
    depends_on: [example]
    touches: [guide.md]
    brief: "1. Add the example to guide.md."
    acceptance: ["grep -q Example guide.md exits 0"]
```
"""


def candidate(plan=PLAN):
    return {"plan": plan, "files": {}, "sysml_remove": []}


@pytest.fixture
def repo(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    git(project, "init", "-q", "-b", "trunk")
    git(project, "config", "user.name", "Fixture")
    git(project, "config", "user.email", "fixture@example.invalid")
    git(project, "remote", "add", "origin", "https://github.com/example/fixture.git")
    (project / ".tld").mkdir()
    (project / ".tld/toolkit.yaml").write_text(yaml.safe_dump({
        "tld": {"version": ">=2.0,<3"},
        "project": {"name": "Fixture"},
        "verify": {"fast": ["true"], "dod": ["true"]},
        "roles": {"required": [{"role": "test-architect", "at": ["make_plan"]}]},
        "hooks": {"protect_paths": ["private.txt"]},
    }))
    (project / "hello.txt").write_text("trusted\n")
    git(project, "add", ".")
    git(project, "commit", "-qm", "base")
    git(project, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/wrong")
    base = git(project, "rev-parse", "HEAD")
    pin = ["trunk", base]
    monkeypatch.setattr(controller.trust, "remote_default", lambda *_: tuple(pin))
    (project / "hello.txt").write_text("uncommitted\n")
    return project, pin


class Inference:
    def __init__(self, *proposals, failing_role=None):
        self.proposals = iter(proposals)
        self.reviews = []
        self.failing_role = failing_role

    def propose(self, tree, prompt):
        assert (tree / "hello.txt").read_text() == "trusted\n"
        assert not (tree / ".git").exists()
        return local.encode(next(self.proposals))

    def review(self, tree, prompt):
        role = re.search(r"at make_plan as ([a-z-]+)", prompt)[1]
        assert list(tree.glob("docs/*/plan.md"))
        self.reviews.append(role)
        count = int(role == self.failing_role)
        return f"AGENT-REPORT {role} at=make_plan verdict={'findings' if count else 'pass'} blocking={count} non_blocking=0"


def run(repo, tmp_path, inference, decisions):
    project, _ = repo
    root = controller.state_root(tmp_path / "state", project)
    binding, profile = controller.context(project, BRANCH, False, False)
    answers = iter(decisions)

    def ask(prompt):
        answer = next(answers)
        if answer == "approve":
            return re.search(r"Type (approve [a-f0-9]+)", prompt)[1]
        return answer

    args = SimpleNamespace(request="Update the example", openspec_package=None)
    return controller.attended(args, project, root, binding, profile, inference, tmp_path, ask=ask)


def test_invalid_then_revised_approved_and_loaded(repo, tmp_path):
    project, pin = repo
    inference = Inference(candidate(PLAN.replace("[example]", "[missing]")), candidate())
    ident = run(repo, tmp_path, inference, ["revise", "approve"])
    assert inference.reviews == ["test-architect", "architect"]
    assert git(project, "branch", "--list") == "* trunk"
    root = tmp_path / "state"
    first = controller.load_approved(project, root, ident, BRANCH)
    assert first == controller.load_approved(project, root, ident, BRANCH)
    assert first["candidate"] == candidate()
    assert first["binding"]["base"] == pin[1]
    assert set(first["role_reports"]) == {"architect", "test-architect"}
    with pytest.raises(local.Invalid, match="stale"):
        controller.load_approved(project, root, ident, "feature/different")
    with pytest.raises(local.Invalid, match="expired"):
        controller.load_approved(project, root, ident, BRANCH, now=time.time() + local.APPROVAL_SECONDS)
    (project / "upstream").write_text("advanced")
    git(project, "add", "upstream")
    git(project, "commit", "-qm", "upstream advancement")
    original_base = pin[1]
    pin[1] = git(project, "rev-parse", "HEAD")
    with pytest.raises(local.Invalid, match="stale"):
        controller.load_approved(project, root, ident, BRANCH)
    pin[1] = original_base
    path = root / f"{ident}.json"
    envelope = json.loads(path.read_text())
    envelope["record"]["candidate"]["plan"] += "changed after approval"
    envelope["record"]["digest"] = local.digest(envelope["record"]["candidate"])
    path.write_text(json.dumps(envelope))
    with pytest.raises(local.Invalid, match="unauthenticated"):
        controller.load_approved(project, root, ident, BRANCH)
    path.write_text(json.dumps({**envelope, "mac": "0" * 64}))
    with pytest.raises(local.Invalid, match="unauthenticated"):
        controller.load_approved(project, root, ident, BRANCH)


@pytest.mark.parametrize("old,new", [
    ("[hello.txt]", "[nested/package-lock.json]"),
    ("[hello.txt]", "[private.txt]"),
    ("[hello.txt]", "[../outside]"),
    ("[hello.txt]", "[]"),
    ("complexity: S", "complexity: L"),
    ('["grep -q Example hello.txt exits 0"]', "[false]"),
    ("done_when: The example opens", "done_when: false"),
    ("feature_branch: feature/local-plan", "feature_branch: feature/other"),
    ("[guide.md]", "[.github/workflows/tld-release.yml]"),
])
def test_invalid_candidates_never_reach_approval(repo, tmp_path, old, new):
    assert run(repo, tmp_path, Inference(candidate(PLAN.replace(old, new))), [""]) is None
    assert not list((tmp_path / "state").glob("*.json"))


def test_rejection_and_failed_role_leave_no_approval(repo, tmp_path):
    assert run(repo, tmp_path, Inference(candidate()), ["Stop"]) is None
    failing = Inference(candidate(), failing_role="test-architect")
    assert run(repo, tmp_path, failing, [""]) is None
    assert failing.reviews == ["test-architect"]
    assert not list((tmp_path / "state").glob("*.json"))


def test_rejected_plan_can_be_revised_and_reviewed_again(repo, tmp_path):
    revised = PLAN.replace("Document the example behavior.", "Explain the example behavior in detail.")
    inference = Inference(candidate(), candidate(revised))
    ident = run(repo, tmp_path, inference, ["revise", "Explain the goal", "approve"])
    record = controller.load_approved(repo[0], tmp_path / "state", ident, BRANCH)
    assert record["candidate"]["plan"] == revised
    assert inference.reviews == ["test-architect", "architect"] * 2


def test_spec_and_sysml_artifacts_are_validated(repo, tmp_path):
    project, _ = repo
    binding, profile = controller.context(project, BRANCH, False, False)
    profile.update(spec={"version": "2.1.0"}, sysml={"subset": 1})
    binding.update(spec=True, sysml=True)
    tree = tmp_path / "snapshot"
    model = tree / "sysml/model"
    model.mkdir(parents=True)
    (model / "example.sysml").write_text('package Example { part def Current { doc /* Current behavior. */ } }\n')
    plan = PLAN.replace("plan_slug: local-plan", "plan_slug: local-plan\nspec_change: local-plan\nsysml_change: local-plan")
    plan = plan.replace("[guide.md]", "[guide.md, openspec/**, sysml/**, docs/architecture.md, docs/architecture.svg]")
    plan = plan.replace('brief: "1. Add the example to guide.md."',
                        'brief: "1. Add the example to guide.md. 2. Run tld ops spec archive local-plan. '
                        '3. Run tld ops sysml archive local-plan."')
    plan = plan.replace('["grep -q Example guide.md exits 0"]',
                        '["tld ops spec validate exits 0 and openspec/changes/local-plan is absent", '
                        '"tld ops sysml check and tld ops sysml render --check exit 0 and '
                        'sysml/changes/local-plan is absent"]')
    plan = plan.replace('"grep -q Example hello.txt exits 0"',
                        '"Test Show example and Example::New with the fixture runner"')
    proposal = candidate(plan)
    proposal["files"] = {
        "openspec/changes/local-plan/proposal.md": "## Why\nExpose an example.\n",
        "openspec/changes/local-plan/specs/fixture/spec.md": (
            "## Purpose\n\nExplain how to display and verify the example capability.\n\n"
            "## ADDED Requirements\n### Requirement: Example\nIt SHALL appear.\n"
            "#### Scenario: Show example\n- **WHEN** opened\n- **THEN** it appears\n"
        ),
        "sysml/changes/local-plan/proposal.md": (
            "## Why\nRepresent the example.\n\n## What Changes\nAdd the example part.\n\n"
            "## Impact\nOne part in the model.\n"
        ),
        "sysml/changes/local-plan/model/example.sysml": (
            'package Example { part def Current { doc /* Current behavior. */ } '
            'part def New { doc /* Documented behavior. */ } }\n'
        ),
    }

    package = tmp_path / "openspec-package"
    package.mkdir()
    (package / "package.json").write_text(json.dumps({"name": "@fission-ai/openspec", "version": "2.1.0"}))

    class Runtime(controller.PlanningRuntime):
        def verify(self, path, argv):
            assert argv[-7:] == [package / "bin/openspec.js", "validate", "local-plan",
                                "--type", "change", "--strict", "--no-interactive"]
            assert (path / "openspec/changes/local-plan/specs/fixture/spec.md").is_file()
            return 0

    runtime = Runtime(SimpleNamespace(sandbox=None), tmp_path, None, None)
    delta_path = "openspec/changes/local-plan/specs/fixture/spec.md"
    incomplete = {**proposal, "files": {**proposal["files"], delta_path: "## ADDED Requirements\n...\n"}}
    with pytest.raises(controller.Invalid, match="new OpenSpec capability needs a Purpose"):
        controller.prepare(incomplete, project, binding, profile, tree, runtime, package)

    path, data = controller.prepare(proposal, project, binding, profile, tree, runtime, package)
    assert path == "docs/local-plan/plan.md"
    assert data["sysml_change"] == "local-plan"
    assert json.loads(proposal["files"]["sysml/changes/local-plan/base.json"])["files"].keys() == {"example.sysml"}


@pytest.mark.slow
def test_native_plan_handoff_and_terminal_approval(pinned_binary, repo, tmp_path, monkeypatch):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    project, pin = repo
    monkeypatch.setenv("GH_TOKEN", "test-only-controller-credential")
    calls = []
    roles = []
    tool_results = []

    class Gateway(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            messages = payload["messages"]
            tools = {tool["function"]["name"] for tool in payload.get("tools", [])}
            text = json.dumps(messages)
            if not tools:
                deltas = [({"role": "assistant", "content": "Fixture plan"}, None), ({}, "stop")]
            elif match := re.search(r"at make_plan as ([a-z-]+)", text):
                role = match[1]
                roles.append(role)
                report = f"AGENT-REPORT {role} at=make_plan verdict=pass blocking=0 non_blocking=0"
                deltas = [({"role": "assistant", "content": report}, None), ({}, "stop")]
            else:
                tool_results.extend(json.dumps(message["content"]) for message in messages
                                    if message["role"] == "tool")
                submission = re.search(r"Write the candidate to ([^ ]+/handoff/submission.json)", text)[1]
                if len(calls) < 2:
                    if not calls:
                        # The runner forwards the snapshot path in the initial prompt for this fixture.
                        target = re.search(r"Fixture snapshot: ([^ ]+)/hello.txt", text)[1] + "/hello.txt"
                    else:
                        target = submission
                    content = "forbidden" if not calls else local.encode(candidate()).decode()
                    assert "write" in tools
                    tool = {"index": 0, "id": f"call_{len(calls)}", "type": "function",
                            "function": {"name": "write", "arguments": json.dumps({"filePath": target, "content": content})}}
                    deltas = [({"role": "assistant", "tool_calls": [tool]}, None), ({}, "tool_calls")]
                    calls.append(target)
                else:
                    deltas = [({"role": "assistant", "content": "Candidate submitted"}, None), ({}, "stop")]
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for delta, reason in deltas:
                event = {"id": "test", "object": "chat.completion.chunk", "created": 1, "model": payload["model"],
                         "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}
                self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")

    # Adapt only the OpenCode TUI invocation. The controller still reads its operator decision on a PTY,
    # and the pinned binary executes native Plan tools and the fresh role reviews.
    runner = tmp_path / "runner"
    runner.write_text(f"""#!{sys.executable}
import os
import sys
from pathlib import Path
mode, project, home, guard, relay, sep, binary, *args = sys.argv[1:]
assert guard == "-" and sep == "--" and "GH_TOKEN" not in os.environ
if mode == "plan":
    pure, agent, plan, prompt, task, tree = args
    assert (pure, agent, plan, prompt, tree) == ("--pure", "--agent", "plan", "--prompt", project)
    args = [pure, "run", agent, plan, "--format", "json", "--dir", project,
            task + f" Fixture snapshot: {{project}}/hello.txt ."]
else:
    assert mode == "review" and not sys.stdin.isatty()
    assert (Path(project) / "hello.txt").read_bytes() == b"trusted\\n"
os.execvp("timeout", ["timeout", "45", binary, *args])
""")
    runner.chmod(0o700)
    # Stub only the remote GitHub advertisement. All remaining Git operations use the temporary repo.
    command = [sys.executable, "-c", (
        f"import sys; sys.path.insert(0, {str(controller.ADAPTER)!r}); import plan; "
        f"plan.trust.remote_default = lambda *_: {tuple(pin)!r}; sys.exit(plan.main())"
    )]
    command += ["--project", project, "--state-dir", tmp_path / "state", "--branch", BRANCH]
    with ThreadingHTTPServer(("127.0.0.1", 0), Gateway) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        config = tmp_path / "model.json"
        config.write_text((controller.ADAPTER / "bifrost.example.json").read_text().replace(
            "REPLACE_WITH_LOCAL_MODEL", "fixture-model").replace(":8080/", f":{server.server_port}/"))
        start = command + ["--sandbox", runner, "--opencode", pinned_binary,
                           "--model-config", config, "--request", "Prepare a fixture plan"]
        try:
            unattended = subprocess.run(start, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15)
            assert unattended.returncode == 1
            assert "approval requires an attended terminal" in unattended.stderr
            assert not calls and not roles
            output = approve_at_terminal(start, tmp_path / "state")
        finally:
            server.shutdown()
            thread.join()

    ident = re.search(r"Approved plan ID ([a-f0-9]{32})", output)[1]
    result = subprocess.run(command + ["--load", ident], capture_output=True, text=True, timeout=15, check=True)
    record = json.loads(result.stdout)
    assert record["candidate"] == candidate()
    assert record["binding"]["base"] == pin[1]
    assert set(record["role_reports"]) == {"architect", "test-architect"}
    assert roles == ["test-architect", "architect"]
    assert len(calls) == 2
    assert any("permission" in result.lower() for result in tool_results), tool_results
    assert (project / "hello.txt").read_text() == "uncommitted\n"
    assert git(project, "branch", "--list") == "* trunk"


def approve_at_terminal(command, state):
    master, terminal = pty.openpty()
    try:
        process = subprocess.Popen(command, stdin=terminal, stdout=terminal, stderr=terminal)
    finally:
        os.close(terminal)
    transcript = bytearray()
    sent = False
    deadline = time.monotonic() + 60
    try:
        while time.monotonic() < deadline:
            if not select.select([master], [], [], max(0, deadline - time.monotonic()))[0]:
                break
            try:
                data = os.read(master, 8192)
            except OSError as error:
                if error.errno != errno.EIO:
                    raise
                break
            if not data:
                break
            transcript.extend(data)
            challenge = re.search(rb"Type (approve [a-f0-9]{16}) to approve", transcript)
            if challenge and not sent:
                assert not list(state.glob("*.json"))
                os.write(master, challenge[1] + b"\n")
                sent = True
        output = transcript.decode(errors="replace")
        assert sent and process.wait(timeout=5) == 0, output
        return output
    finally:
        os.close(master)
        if process.poll() is None:
            process.kill()
            process.wait()


def test_snapshot_disregards_local_replace_refs(repo, tmp_path):
    project, pin = repo
    (project / "hello.txt").write_text("replacement content")
    git(project, "add", "hello.txt")
    git(project, "commit", "-qm", "replacement")
    git(project, "replace", pin[1], git(project, "rev-parse", "HEAD"))
    ident = run(repo, tmp_path, Inference(candidate()), ["approve"])
    assert controller.load_approved(project, tmp_path / "state", ident, BRANCH)["binding"]["base"] == pin[1]


def test_approval_challenge_cannot_outlive_a_base_change(repo, tmp_path):
    project, pin = repo
    root = controller.state_root(tmp_path / "state", project)
    binding, profile = controller.context(project, BRANCH, False, False)

    def ask(prompt):
        pin[0] = "new-default"
        return re.search(r"Type (approve [a-f0-9]+)", prompt)[1]

    args = SimpleNamespace(request="Update the example", openspec_package=None)
    with pytest.raises(local.Invalid, match="base moved"):
        controller.attended(args, project, root, binding, profile, Inference(candidate()), tmp_path, ask=ask)
    assert not list(root.glob("*.json"))


def test_planner_cannot_submit_approval_evidence(repo, tmp_path):
    fabricated = {**candidate(), "approval": {"decision": "approved", "operator_uid": 1000}}
    assert run(repo, tmp_path, Inference(fabricated), [""]) is None
    assert not list((tmp_path / "state").glob("*.json"))
