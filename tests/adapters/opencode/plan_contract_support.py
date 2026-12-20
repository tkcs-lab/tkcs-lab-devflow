"""Shared fixtures for the plan-file contract tests: plan commits without a local ref, and the approval driver."""
import json
import os
import re
import subprocess
from types import SimpleNamespace

import yaml

from test_plan import BRANCH, PLAN, controller, git
from tld.plan import local

SLUG = "local-plan"


def plan_path(project):
    profile = controller.context(project, BRANCH, False, False)[1]
    return f"{profile['docs']['plan_dir'].rstrip('/')}/{SLUG}/plan.md"


def commit_on(project, parent, files, message="plan", parents=None):
    """A commit whose tree is parent's tree plus files ({path: text}), made with commit-tree. No ref is written."""
    index = project / ".git" / "support-index"
    env = {**os.environ, "GIT_INDEX_FILE": str(index)}

    def run(*args, stdin=None):
        return subprocess.run(["git", "-C", str(project), *args], env=env, input=stdin, text=True, check=True,
                              capture_output=True).stdout.strip()

    try:
        run("read-tree", parent)
        for path, text in files.items():
            blob = run("hash-object", "-w", "--stdin", stdin=text)
            run("update-index", "--add", "--cacheinfo", f"100644,{blob},{path}")
        tree = run("write-tree")
        args = [item for sha in (parents or [parent]) for item in ("-p", sha)]
        return run("commit-tree", tree, *args, "-m", message)
    finally:
        index.unlink(missing_ok=True)


def assert_no_local_branch(project):
    result = subprocess.run(["git", "-C", str(project), "rev-parse", "--verify", "-q", f"refs/heads/{BRANCH}"],
                            capture_output=True)
    assert result.returncode != 0, "the fixture must leave no local feature ref"


def plan_only_commit(project, pin, text=PLAN, path=None, extra=None):
    """Builder (a): the plan, and optionally more added files, committed on the pinned base. Returns (sha, path)."""
    path = path or plan_path(project)
    sha = commit_on(project, pin[1], {path: text, **(extra or {})})
    assert_no_local_branch(project)
    return sha, path


SPEC_BODY = (
    "## Purpose\n\nExplain how to display and verify the example capability.\n\n"
    "## ADDED Requirements\n### Requirement: Example\nIt SHALL appear.\n"
    "#### Scenario: Show example\n- **WHEN** opened\n- **THEN** it appears\n"
)


def spec_plan_text():
    plan = PLAN.replace("plan_slug: local-plan", "plan_slug: local-plan\nspec_change: local-plan")
    plan = plan.replace("[guide.md]", "[guide.md, openspec/**]")
    plan = plan.replace('brief: "1. Add the example to guide.md."',
                        'brief: "1. Add the example to guide.md. 2. Run tld ops spec archive local-plan."')
    plan = plan.replace('["grep -q Example guide.md exits 0"]',
                        '["tld ops spec validate exits 0 and openspec/changes/local-plan is absent"]')
    return plan.replace('"grep -q Example hello.txt exits 0"', '"Test Show example with the fixture runner"')


def spec_plan_commit(project, pin, extra=None):
    """Builder (b), for the approval tests: a spec change. The profile gains a spec block on a new base."""
    profile_path = project / ".tld/toolkit.yaml"
    profile = yaml.safe_load(profile_path.read_text())
    profile["spec"] = {"version": "2.1.0"}
    profile_path.write_text(yaml.safe_dump(profile))
    git(project, "add", ".tld/toolkit.yaml")
    git(project, "commit", "-qm", "enable spec")
    pin[1] = git(project, "rev-parse", "HEAD")
    path = plan_path(project)
    base = f"openspec/changes/{SLUG}"
    files = {path: spec_plan_text(), f"{base}/.openspec.yaml": "schema: spec-driven\ncreated: 2026-01-01\n",
             f"{base}/proposal.md": "## Why\nExpose an example.\n", f"{base}/specs/fixture/spec.md": SPEC_BODY,
             **(extra or {})}
    sha = commit_on(project, pin[1], files)
    assert_no_local_branch(project)
    return sha, path


def remote_head(monkeypatch, head):
    """The fixture has no remote: answer the head of the feature branch. `head` is a sha or a callable."""
    monkeypatch.setattr(controller, "remote_branch_head",
                        lambda *_: head() if callable(head) else head)


def reseal(root, ident, change):
    """Apply change(record) to a stored record and seal it again, so that only the HMAC passes."""
    path = root / f"{ident}.json"
    record = json.loads(path.read_text())["record"]
    change(record)
    path.write_text(local.encode(local.seal(record, controller.approval_key(root))).decode())


class Terminal:
    """A fake `ask` that returns the challenge it is shown, unless told otherwise."""

    def __init__(self, answer=None, on_prompt=None):
        self.prompts, self.answer, self.on_prompt = [], answer, on_prompt

    def __call__(self, prompt):
        self.prompts.append(prompt)
        if self.on_prompt:
            self.on_prompt()
        if self.answer is not None:
            return self.answer
        return re.search(r"Type (start [a-z0-9-]+ [a-f0-9]{16}) to approve", prompt)[1]


def approve(project, root, path, *, ask=None, branch=BRANCH):
    args = SimpleNamespace(branch=branch, plan_path=path)
    return controller.approve_plan(args, project, root, ask=ask or Terminal())

