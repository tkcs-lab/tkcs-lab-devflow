"""Compatibility: every git / gh operation the playbooks document must pass the Claude hooks.

Three layers:
  1. COMPAT lists, per command, the concrete operations and the phrase in its playbook that documents each
     one (the test fails when the playbook stops saying it, so the table cannot rot).
  2. A sweep takes every `git ...` / `gh ...` code span in the playbooks, fills in the <placeholders>, and runs
     it through the hooks.
  3. The GitHub MCP tools the runtime map gives for the playbooks' github.* actions, and the files they write.
"""
import re

import pytest

from conftest import ROOT, CLAUDE
from hooks_helpers import BASH_GUARDS, bash, event, run

PLAYBOOKS = ROOT / "playbooks"  # the neutral procedures the Claude commands follow

# (concrete command run in a checkout on a feature branch, phrase the command file contains)
COMPAT = {
    "implement": [
        ("git fetch origin feature/demo", "git fetch origin <ref>"),
        ("git fetch origin feature/demo", "`git fetch origin <feature>`"),
        ("git show FETCH_HEAD:docs/14/plan.md", "git show FETCH_HEAD:<path>"),
        ("git rev-parse origin/feature/demo:docs/14/plan.md", "git rev-parse origin/<feature>:<plan path>"),
        ("git checkout feature/demo", "check out `<feature>`"),
        ("git checkout -b feature/demo origin/plan/foo", "create it from `<ref>`"),
        ("git merge origin/main", "merge `origin/<main>` into it"),
        ("git rev-parse HEAD:docs/14/plan.md", "git rev-parse HEAD:<plan path>"),
        ("git add docs/14/deviations.md && git commit -m 'Start foo' -m 'Plan-Started: foo abc1234'",
         "the message `Start <plan slug>`"),
        ("git push -u origin feature/demo", "git push -u origin <feature>"),
        ("git push origin feature/demo", "push merge commits to it"),
        ("git log --format=%B origin/feature/demo", "`Plan-Phase` trailers"),
        ("git fetch origin feature/demo--p1 feature/demo", "git fetch origin <phase branch> <feature>"),
        ("git diff abc1234...origin/feature/demo--p1", "git diff <base>...origin/<phase branch>"),
        ("git checkout feature/demo && git merge --no-ff origin/feature/demo--p1 -m 'Merge foo p1: title'",
         "git merge --no-ff origin/<phase branch>"),
        ("git merge --abort", "abort the merge"),
        ("git revert -m 1 abc1234", "git revert -m 1"),
        ("git revert -m 1 abc1234 && git push origin feature/demo", "revert the merge commit"),
        ("git checkout -b feature/demo--p1-rev1 feature/demo", "--phase <phase id> --rev <n>"),
        ("git push -u origin feature/demo--fix-1", "--fix <n>"),
        ("git merge origin/main && git push origin feature/demo", "merge `origin/<main>` into the feature branch once more, push"),
        ("git diff origin/main...HEAD", "git diff origin/<main>...HEAD"),
        ("git status --porcelain", "feature branch"),
    ],
    "setup": [
        ("git checkout -b chore/toolkit-profile origin/main", "chore/toolkit-profile"),
        ("git push -u origin chore/toolkit-profile", "git push -u origin chore/toolkit-profile"),
        ("git add .tld/toolkit.yaml", "commit only that file"),
    ],
    "land": [
        ("git fetch origin main", "git fetch origin <main>"),
        ("git checkout -b chore/land-20260101-0101 origin/main", "chore/land-<yyyymmdd-hhmm>"),
        ("git merge --no-ff origin/feature/a", "git merge --no-ff"),
        ("git merge --no-ff origin/feature/b -m 'land #2'", "merge the pull request heads in order"),
        ("git merge --abort", "abort that merge"),
        ("git push -u origin chore/land-20260101-0101", "git push -u origin chore/land-<yyyymmdd-hhmm>"),
        ("git push origin feature/b", "push normally"),
        ("git checkout -b chore/tld-land-workflow origin/main", "chore/tld-land-workflow"),
        ("git push -u origin chore/tld-land-workflow", "commit it on `chore/tld-land-workflow`"),
        ("git add .github/workflows/tld-land.yml && git commit -m 'ci: add the land workflow'", "tld-land.yml"),
    ],
    "deps": [
        ("git fetch origin 'dependabot/npm_and_yarn/lodash-4.17.21'", "git fetch origin '<head branch>'"),
        ('"${CLAUDE_PLUGIN_ROOT}/cli/tld" ops deps-prepare --base origin/main --branch tld-deps/1 '
         "--group 'origin/dependabot/npm_and_yarn/lodash-4.17.21'", "tld ops deps-prepare --base origin/<main>"),
        ("git checkout -b tld-deps/2 origin/main", "git checkout -b tld-deps/<k> origin/<main>"),
        ("git add -A && git commit -m 'chore(deps): regenerate lockfiles'", "git add -A && git commit -m 'chore(deps): regenerate lockfiles'"),
        ("git status --porcelain --untracked-files=all", "git status --porcelain --untracked-files=all"),
        ("git stash push --include-untracked --quiet && git stash drop --quiet", "git stash push --include-untracked --quiet"),
        ("git ls-remote --heads origin chore/deps-20260101", "git ls-remote --heads origin <name>"),
        ("git push origin 'tld-deps/combined-1:refs/heads/chore/deps-20260101'", "git push origin 'tld-deps/combined-<m>:refs/heads/<name>'"),
        ('"${CLAUDE_PLUGIN_ROOT}/cli/tld" ops deps-prepare --base origin/main --branch tld-deps/combined-1 '
         "--group tld-deps/1 --bot-ref 'origin/dependabot/npm_and_yarn/lodash-4.17.21'", "--bot-ref 'origin/<head branch>'"),
        ('"${CLAUDE_PLUGIN_ROOT}/cli/tld" ops deps-body /tmp/entries.json', "tld ops deps-body <entries file>"),
    ],
    "ci": [
        ("git checkout -b chore/ci-pages-20260101 origin/main", "git checkout -b chore/ci-<workflow>-<yyyymmdd> origin/<main>"),
        ("git push -u origin chore/ci-pages-20260101", "git push -u origin chore/ci-<workflow>-<yyyymmdd>"),
    ],
    "quick": [
        ("git ls-remote --heads origin feature/demo", "git ls-remote --heads origin <branch>"),
        ("git merge origin/main && git push origin feature/demo", "Merge `origin/<main>` into `<feature>` once"),
        ("git diff --name-only --no-renames origin/main...origin/feature/demo",
         "git diff --name-only --no-renames origin/<main>...origin/<feature>"),
    ],
    "sysml": [
        ("git checkout -b chore/sysml-init-20260101 origin/main", "git checkout -b chore/sysml-init-<yyyymmdd> origin/<main>"),
        ("git push -u origin chore/sysml-init-20260101", "git push -u origin chore/sysml-init-<yyyymmdd>"),
    ],
    "spec": [
        ("git checkout -b chore/spec-init-20260101 origin/main", "git checkout -b chore/spec-init-<yyyymmdd> origin/<main>"),
        ("git push -u origin chore/spec-init-20260101", "git push -u origin chore/spec-init-<yyyymmdd>"),
    ],
    "docs": [
        ("git checkout -b chore/docs-init-20260101 origin/main", "git checkout -b chore/docs-init-<yyyymmdd> origin/<main>"),
        ("git push -u origin chore/docs-init-20260101", "git push -u origin chore/docs-init-<yyyymmdd>"),
        ("git checkout -b chore/docs-tidy-20260101 origin/main", "git checkout -b chore/docs-tidy-<yyyymmdd> origin/<main>"),
        ("git push -u origin chore/docs-tidy-20260101", "git push -u origin chore/docs-tidy-<yyyymmdd>"),
        ("git mv docs/design.md docs/architecture/design.md", "ops docs-index move"),
    ],
    "questions": [
        ("git fetch origin review/questions-2026-01-05", "git fetch origin <branch>"),
        ("git show FETCH_HEAD:docs/plans/questions-2026-01-05-review.md", "git show FETCH_HEAD:<path>"),
        ("git checkout -b review/questions-2026-01-05 origin/main", "git checkout -b <branch> origin/<main>"),
        ("git push -u origin review/questions-2026-01-05", "git push -u origin <branch>"),
    ],
    "upstream": [
        ("git ls-remote --tags https://github.com/o/r.git", "git ls-remote --tags"),
        ("git fetch origin main", "git fetch origin <main>"),
        ('"${CLAUDE_PLUGIN_ROOT}/cli/tld" ops upstream-sync plan --upstream-url https://github.com/o/r.git '
         "--version-file UPSTREAM --pattern '^v[0-9.]+$'", "ops upstream-sync plan"),
        ('"${CLAUDE_PLUGIN_ROOT}/cli/tld" ops upstream-sync prepare --upstream-url https://github.com/o/r.git '
         "--version-file UPSTREAM --tag v1.2.3 --branch chore/upstream-v1-2-3 --base origin/main", "ops upstream-sync prepare"),
        ("git commit -m 'Sync o/r v1.2.2 to v1.2.3'", "Sync <upstream.repo> <old> to <new>"),
        ("git push -u origin chore/upstream-v1-2-3", "git push -u origin <branch>"),
        ("git fetch --tags", "Release tags only"),
        ("git describe --tags --abbrev=0", "Release tags only"),
    ],
    "review": [
        ("git fetch origin main", "git fetch origin <main>"),
        ("git log -p --all", "git log -p --all"),
        ("git log -p --all -S 'AKIA'", "for the patterns of"),
        ("git push -u origin review/foo", "git push -u origin review/<slug>"),
        ("git fetch origin review/foo", "git fetch origin <ref>"),
        ("git show FETCH_HEAD:docs/foo-review.md", "git show FETCH_HEAD:<path>"),
        ("git add docs/foo-review.md && git commit -m 'review: foo' && git push origin review/foo", "commit and push"),
    ],
    "make-plan": [
        ("git fetch origin review/foo", "git fetch origin <ref>"),
        ("git show FETCH_HEAD:docs/foo-review.md", "git show FETCH_HEAD:<path>"),
        ("git fetch origin main && git checkout -b feature/foo origin/main", "git checkout -b <feature>"),
        ("git push -u origin feature/foo", "git push -u origin <feature>"),
        ("git add docs/14/plan.md && git commit -m 'plan: foo' && git push origin feature/foo",
         "Commit, push and hand over"),
    ],
    "migrate": [
        ("git fetch origin main", "git fetch origin <main>"),
        ("git checkout -b chore/tld-migrate origin/main", "git checkout -b chore/tld-migrate origin/<main>"),
        ('"${CLAUDE_PLUGIN_ROOT}/cli/tld" migrate .', "tld migrate ."),
        ('"${CLAUDE_PLUGIN_ROOT}/cli/tld" migrate . --write', "tld migrate . --write"),
        ("git commit -m 'chore: migrate from claude-toolkit to tld'", "chore: migrate from claude-toolkit to tld"),
        ("git push -u origin chore/tld-migrate", "git push -u origin chore/tld-migrate"),
    ],
    "dod": [
        ("git diff --stat origin/main...HEAD", "git diff --stat origin/<main>...HEAD"),
        ("git diff --name-only origin/main...HEAD", "git diff --name-only origin/<main>...HEAD"),
    ],
}


def normalise(text):
    return " ".join(text.split())


@pytest.mark.slow
@pytest.mark.parametrize("command_name", sorted(COMPAT))
def test_documented_operations_pass_every_hook(feature_repo, command_name):
    doc = normalise((PLAYBOOKS / f"{command_name}.md").read_text())
    for operation, phrase in COMPAT[command_name]:
        assert normalise(phrase) in doc, f"{command_name}.md no longer says {phrase!r}: update COMPAT"
        for hook in BASH_GUARDS:
            r = run(hook, bash(operation, feature_repo))
            assert r.code == 0, f"/{command_name}: {operation!r} is blocked by {hook}: {r.stderr}"


def test_every_command_file_is_covered():
    assert set(COMPAT) | {"board", "usage", "open"} == {p.stem for p in (CLAUDE / "commands").glob("*.md")}, "a new command needs COMPAT rows"


def test_the_known_allowed_set(feature_repo):
    """The set the task names explicitly."""
    for op in ("git checkout -b feature/new-thing", "git push -u origin feature/new-thing", "git push origin feature/new-thing",
               "git push -u origin plan/x", "git push -u origin review/x", "git push -u origin chore/x",
               "git rm -r openspec/changes/foo/", "git merge origin/main", "git merge --no-ff origin/feature/demo--p1", "git revert -m 1 HEAD", "git merge --abort"):
        for hook in BASH_GUARDS:
            assert run(hook, bash(op, feature_repo)).code == 0, (op, hook)


# ---- the sweep ----------------------------------------------------------------------------------
PLACEHOLDERS = {
    "<path>": "docs/foo-plan.md", "<ref>": "plan/foo", "<main>": "main", "<slug>": "foo", "<feature_branch>": "feature/demo",
    "<branch>": "feature/demo", "<phase branch>": "feature/demo--p1", "<base>": "abc1234", "<feature>": "feature/demo",
    "<new-with-hyphens>": "v1-2-3", "<new>": "v1.2.3", "<ecosystem>": "npm", "<plan file>": "/tmp/plan.md", "<version_file>": "UPSTREAM", "<upstream.tag_pattern>": "^v[0-9.]+$",
    "<plan path>": "docs/14/plan.md", "<yyyymmdd-hhmm>": "20260101-0101", "<yyyymmdd>": "20260101", "<workflow>": "pages", "<owner>/<repo>": "o/r",
    "<head branch>": "dependabot/npm_and_yarn/lodash-4.17.21", "<k>": "1", "<m>": "1", "<name>": "chore/deps-20260101",
    "<plan slug>": "foo", "<id>": "foo", "<spec_change>": "foo", "<sysml_change>": "foo",
}
SPAN = re.compile(r"`((?:git|gh) [^`]+)`")


def spans():
    out = []
    for path in sorted(PLAYBOOKS.rglob("*.md")):
        for m in SPAN.finditer(path.read_text()):
            text = m.group(1)
            for key, value in PLACEHOLDERS.items():
                text = text.replace(key, value)
            assert "<" not in text, f"{path.name}: unfilled placeholder in {text!r}: extend PLACEHOLDERS"
            out.append((path.name, text))
    return out


def test_the_sweep_finds_the_spans():
    found = {t for _, t in spans()}
    assert "git push -u origin feature/demo" in found and "git revert -m 1" in found and len(found) >= 15


@pytest.mark.parametrize("source, operation", spans())
def test_every_code_span_in_the_commands_and_skills_is_allowed(feature_repo, source, operation):
    for hook in BASH_GUARDS:
        r = run(hook, bash(operation, feature_repo))
        assert r.code == 0, f"{source}: `{operation}` is blocked by {hook}: {r.stderr}"


# ---- MCP tools and files the commands use ---------------------------------------------------------
MCP = [
    ("mcp__github__create_branch", "github.branch_create", {"branch": "feature/demo", "from_branch": "plan/foo"}),
    ("mcp__github__create_pull_request", "github.pr_create", {"head": "feature/demo", "base": "main"}),
    ("mcp__github__update_pull_request", "github.pr_update", {"pullNumber": 4, "reviewers": ["owner"]}),
    ("mcp__github__actions_run_trigger", "github.workflow_dispatch", {"method": "run_workflow", "ref": "feature/demo"}),
    ("mcp__github__add_issue_comment", "github.issue_comment", {"issue_number": 3, "body": "Phase p1 merged."}),
]


@pytest.mark.parametrize("tool, phrase, args", MCP)
def test_github_mcp_calls_the_commands_make_are_allowed(feature_repo, tool, phrase, args):
    docs = normalise(" ".join(p.read_text() for p in PLAYBOOKS.glob("*.md")))
    mapping = (CLAUDE / "skills" / "runtime" / "SKILL.md").read_text()
    assert phrase in docs, phrase
    assert re.search(rf"`{re.escape(phrase)}`[^\n]*`{re.escape(tool.rsplit('__', 1)[1])}`", mapping), (phrase, tool)
    assert run("no-merge", event(tool, feature_repo, **args)).code == 0


def test_files_the_commands_write_are_allowed(feature_repo):
    for path in ("docs/foo-plan.md", "docs/foo-plan-manual-steps.html", "docs/foo-review.md", "docs/foo-review-decisions.html",
                 "CHANGELOG.md", "openspec/changes/baseline-20260101/specs/x/spec.md", "openspec/specs/x/spec.md",
                 "sysml/model/core.sysml", "docs/architecture.md", "docs/architecture.svg"):
        for hook in ("protect-paths", "secret-scan"):
            r = run(hook, event("Write", feature_repo, file_path=path, content="plain text\n"))
            assert r.code == 0, (path, hook, r.stderr)


def test_the_land_install_step_writes_its_workflow_only_with_the_marker(fresh_repo):
    """S13: /land step 4 runs `tld guard allow-workflow-install tld-land.yml` before it writes the file."""
    import subprocess
    import sys
    from conftest import BIN
    text = " ".join((PLAYBOOKS / "land.md").read_text().split())
    assert "`tld guard allow-workflow-install tld-land.yml`" in text
    assert "`tld guard end-allow`" in text
    path = ".github/workflows/tld-land.yml"
    assert run("protect-paths", event("Write", fresh_repo, file_path=path, content="x\n")).code == 2
    subprocess.run([sys.executable, str(BIN), "guard", "allow-workflow-install", "tld-land.yml"], cwd=fresh_repo, check=True,
                   capture_output=True)
    assert run("protect-paths", event("Write", fresh_repo, file_path=path, content="x\n")).code == 0
    assert run("protect-paths", event("Write", fresh_repo, file_path=".github/workflows/tld-release.yml", content="x\n")).code == 2
    subprocess.run([sys.executable, str(BIN), "guard", "end-allow"], cwd=fresh_repo, check=True, capture_output=True)
    assert run("protect-paths", event("Write", fresh_repo, file_path=path, content="x\n")).code == 2


# ---- the reflektor card -----------------------------------------------------------------------------
def test_reflektor_card_commands_pass_the_guards(feature_repo, tmp_path):
    """Every shell command of roles/reflektor.md (with its placeholders filled) passes the Bash guards."""
    text = (ROOT / "roles" / "reflektor.md").read_text()
    spans = [" ".join(s.split()) for s in re.findall(r"`([^`]+)`", text)]
    starts = ("git ", "GIT_LFS_SKIP_SMUDGE=1 git ", "env -i ", "cat > ")
    commands = []
    for span in spans:
        if not span.startswith(starts):
            continue
        for nodedir in ("/usr/bin",):
            filled = (span.replace("$S", str(tmp_path)).replace("$BASE", "0" * 40).replace("$NODEDIR", nodedir)
                      .replace("$NODE", "/usr/bin/node").replace("<suffix>", "abc").replace("<main>", "main"))
            assert "<" not in filled.replace("<<'", "").replace("$BASE...", ""), f"unfilled placeholder: {filled!r}"
            commands.append(filled)
    for needle in ("clone --local", "rev-parse", "collect.mjs", "build.mjs", "cat >"):
        assert any(needle in c for c in commands), f"no command with {needle!r} found in roles/reflektor.md"
    for command in commands:
        for hook in BASH_GUARDS:
            r = run(hook, bash(command, feature_repo))
            assert r.code == 0, f"`{command}` is blocked by {hook}: {r.stderr}"
