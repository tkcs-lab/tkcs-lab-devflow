"""Manifest version 2 validation (plan 132, phase p1): edit, read and verify entries of a phase."""
import copy
import subprocess
import sys

import pytest
import yaml

from conftest import FIXTURES, tld_cmd

GOOD = yaml.safe_load("""
plan_slug: demo
feature_branch: feature/demo
max_parallel: 2
verify_after_merge: [make test]
phases:
  - id: p1-core
    title: Core
    depends_on: []
    complexity: S
    touches: [src/core.py, tests/test_core.py]
    brief: do it
    acceptance: [make test passes]
  - id: p2-api
    title: API
    depends_on: [p1-core]
    complexity: M
    touches: [src/core.py, src/api.py]
    brief: do it
    acceptance: [make test passes]
  - id: p3-docs
    title: Docs
    depends_on: [p1-core]
    touches: [docs/*.md]
    brief: do it
    acceptance: [a grep matches]
""")
FIXTURE = FIXTURES / "plan-contract-v2-manifest.yaml"
V2_READS = {"src/demo/settings.py", "README.md", "src/demo/core.py", "src/demo/cli.py", "CHANGELOG.md"}


def errors(manifest, vm, **kw):
    return vm.validate(manifest, **kw)[0]


def mutated(fn, base=GOOD):
    m = copy.deepcopy(base)
    fn(m)
    return m


def v2():
    """GOOD as a version 2 manifest: every phase has edit, read and verify."""
    m = copy.deepcopy(GOOD)
    m["manifest_version"] = 2
    for ph in m["phases"]:
        ph["edit"] = [t for t in ph["touches"] if "*" not in t]
        ph["read"] = []
        ph["verify"] = [{"run": "make test"}]
    m["phases"][2]["edit"] = ["docs/usage.md"]
    return m


def fixture_manifest():
    return yaml.safe_load(FIXTURE.read_text())


def test_plan_contract_manifest_version_one_plan_unchanged(vm):
    assert vm.validate(GOOD) == ([], [])
    assert vm.validate(mutated(lambda m: m.update(manifest_version=1))) == ([], [])
    assert vm.manifest_version(GOOD) == (1, [])
    for path in FIXTURES.glob("privacyfence-*-manifest.yaml"):
        assert vm.validate(yaml.safe_load(path.read_text()))[0] == [], path.name


@pytest.mark.parametrize("value, message", [
    (3, "manifest_version 3 is newer than this tld supports (2)"),
    (0, "manifest_version must be 1 or 2"),
    (True, "manifest_version must be 1 or 2"),
    ("2", "manifest_version must be 1 or 2"),
])
def test_plan_contract_manifest_newer_version_refused(vm, value, message):
    assert message in errors(mutated(lambda m: m.update(manifest_version=value)), vm)


@pytest.mark.parametrize("key, value", [("edit", ["src/core.py"]), ("read", []), ("verify", [{"run": "make test"}])])
def test_plan_contract_manifest_v2_key_in_v1_plan(vm, key, value):
    m = mutated(lambda m: m["phases"][0].update({key: value}))
    assert f"phase 'p1-core': '{key}' needs manifest_version: 2" in errors(m, vm)
    m["manifest_version"] = 1
    assert f"phase 'p1-core': '{key}' needs manifest_version: 2" in errors(m, vm)


def test_plan_contract_manifest_edit_outside_touches(vm):
    assert vm.validate(v2()) == ([], [])
    m = mutated(lambda m: m["phases"][0]["edit"].append("src/other.py"), v2())
    assert errors(m, vm) == ["phase 'p1-core': edit 'src/other.py' is outside touches"]


@pytest.mark.parametrize("entry", ["src/*.py", "src/", "/abs.py", "a/../b.py", "a//b.py", "./a.py", "a\\b.py", " a.py", "a?.py", "a[1].py", ""])
@pytest.mark.parametrize("key", ["edit", "read"])
def test_plan_contract_manifest_non_literal_path(vm, key, entry):
    m = mutated(lambda m: m["phases"][0].update({key: [entry]}), v2())
    assert f"phase 'p1-core': {key} '{entry}' is not a literal path" in errors(m, vm)


def test_plan_contract_manifest_overlapping_edits_without_dependency(vm):
    m = mutated(lambda m: m["phases"][1].update(depends_on=[]), v2())
    errs = errors(m, vm)
    assert any("phases 'p1-core' and 'p2-api' can run at the same time but both touch" in e for e in errs)
    assert errors(v2(), vm) == []


def test_plan_contract_manifest_missing_read_file(vm):
    m = mutated(lambda m: m["phases"][0].update(read=["docs/missing.md"]), v2())
    tracked = frozenset({"docs/other.md"})
    assert "phase 'p1-core': read 'docs/missing.md' does not exist at the base commit" in errors(m, vm, tracked=tracked)
    assert errors(m, vm) == []  # no base: the check is skipped
    assert errors(m, vm, tracked=frozenset({"docs/missing.md"})) == []
    # edited by a phase the reader depends on
    m = mutated(lambda m: m["phases"][1].update(read=["src/core.py"]), v2())
    assert errors(m, vm, tracked=frozenset()) == []
    # a phase that edits it without being a dependency does not count
    m = mutated(lambda m: m["phases"][2].update(read=["src/api.py"]), v2())
    assert any("read 'src/api.py' does not exist" in e for e in errors(m, vm, tracked=frozenset()))


def test_plan_contract_manifest_read_write_hazard(vm):
    m = mutated(lambda m: (m["phases"][1].update(depends_on=[], read=["tests/test_core.py"]),
                           m["phases"][1].update(touches=["src/api.py"], edit=["src/api.py"])), v2())
    errs, warns = vm.validate(m, tracked=frozenset({"tests/test_core.py"}))
    assert errs == []
    assert ("phases 'p1-core' and 'p2-api' can run at the same time but 'p2-api' reads 'tests/test_core.py' "
            "that 'p1-core' edits; the controller runs them one after the other") in warns
    # a dependency removes the hazard
    assert vm.validate(v2(), tracked=frozenset({"tests/test_core.py"}))[1] == []


def test_plan_contract_manifest_missing_verify(vm):
    for fn in (lambda m: m["phases"][0].pop("verify"), lambda m: m["phases"][0].update(verify=[])):
        assert errors(mutated(fn, v2()), vm) == ["phase 'p1-core': manifest_version 2 needs at least one verify entry"]


@pytest.mark.parametrize("run", ["", "   ", None, "make a\nmake b", 3])
def test_plan_contract_manifest_empty_verify_command(vm, run):
    m = mutated(lambda m: m["phases"][0].update(verify=[{"run": run}]), v2())
    assert errors(m, vm) == ["phase 'p1-core': verify[0] needs a non-empty run command"]
    m = mutated(lambda m: m["phases"][0].update(verify=[{"cwd": "."}]), v2())
    assert errors(m, vm) == ["phase 'p1-core': verify[0] needs a non-empty run command"]


@pytest.mark.parametrize("cwd", ["/abs", "../up", "a/../b", "a\\b", "", " ", 3, "src\n$(touch x)", "~/.ssh", "a$HOME", "a`b`"])
def test_plan_contract_manifest_unsafe_cwd(vm, cwd):
    m = mutated(lambda m: m["phases"][0].update(verify=[{"run": "make test"}, {"run": "make", "cwd": cwd}]), v2())
    assert errors(m, vm) == ["phase 'p1-core': verify[1] cwd must be a relative path inside the repository"]
    ok = mutated(lambda m: m["phases"][0].update(verify=[{"run": "make", "cwd": "sub/dir"}, {"run": "x", "cwd": "."}]), v2())
    assert errors(ok, vm) == []


def test_plan_contract_manifest_representative_plan_validates(vm):
    m = fixture_manifest()
    assert m["manifest_version"] == 2 and m["plan_slug"] == "contract-demo"
    assert m["feature_branch"] == "feature/contract-demo"
    assert [p["id"] for p in m["phases"]] == ["p1-core", "p2-cli", "p3-wire", "p4-retire"]
    assert m["phases"][1]["read"] == []
    errs, warns = vm.validate(m, tracked=frozenset(V2_READS))
    assert (errs, warns) == ([], [])
    # without the files a read of an earlier phase's edit still passes, an unknown one does not
    errs = errors(m, vm, tracked=frozenset())
    assert sorted(errs) == ["phase 'p1-core': read 'src/demo/settings.py' does not exist at the base commit"]
    # the CLI accepts it with the profile-free default
    done = subprocess.run(tld_cmd("plan", "validate-manifest", str(FIXTURE)), capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_plan_contract_manifest_open_decision_warning(vm):
    m = mutated(lambda m: m["phases"][0].update(brief="Read first: a.py\nChoose a name for the helper."), v2())
    errs, warns = vm.validate(m)
    assert errs == []
    assert warns == ["phase 'p1-core': the brief leaves a decision open ('Choose'); spell it out"]
    for text in ("decide later", "consider it", "if appropriate, add it", "use e.g. a list"):
        warns = vm.validate(mutated(lambda m: m["phases"][0].update(brief=text), v2()))[1]
        assert any("leaves a decision open" in w for w in warns), text
    # a version 1 brief is not checked
    assert vm.validate(mutated(lambda m: m["phases"][0].update(brief="Choose a name")))[1] == []


def test_plan_contract_manifest_dispatch_in_verify(vm):
    m = mutated(lambda m: m["phases"][0].update(verify=[{"run": "make test"}, {"run": "dispatch ci.yml"}]), v2())
    assert errors(m, vm) == ["phase 'p1-core': verify[1] must not use dispatch"]
    m = mutated(lambda m: m["phases"][0].update(verify=[{"run": "dispatching-tool --x"}]), v2())
    assert errors(m, vm) == []


def test_plan_contract_manifest_v2_requires_edit_and_read(vm):
    m = mutated(lambda m: m["phases"][0].pop("edit"), v2())
    assert errors(m, vm) == ["phase 'p1-core': manifest_version 2 needs an edit list"]
    m = mutated(lambda m: m["phases"][0].pop("read"), v2())
    assert errors(m, vm) == ["phase 'p1-core': manifest_version 2 needs a read list (it may be empty)"]
    m = mutated(lambda m: m["phases"][0].update(edit=[]), v2())
    assert errors(m, vm) == ["phase 'p1-core': edit must not be empty"]
    assert errors(v2(), vm) == []  # read: [] validates

    def retire(m):
        m["spec_change"] = "demo"
        m["phases"][2]["touches"] = ["openspec/**"]
        m["phases"][2]["edit"] = []
        m["phases"][2]["depends_on"] = ["p1-core", "p2-api"]
    spec = mutated(retire, v2())
    assert vm.retirement_phase(spec) == "p3-docs"
    assert vm.retirement_phase(v2()) is None
    assert errors(spec, vm, profile={"spec": {}}) == []
    # the same empty edit in a middle phase is refused
    spec["phases"][0]["edit"] = []
    assert errors(spec, vm, profile={"spec": {}}) == ["phase 'p1-core': edit must not be empty"]


def test_plan_contract_manifest_v2_sysml_change_validates(vm):
    def sysml(m):
        m["sysml_change"] = "demo"
        m["phases"][2]["touches"] = ["sysml/**"]
        m["phases"][2]["edit"] = []
        m["phases"][2]["depends_on"] = ["p1-core", "p2-api"]
    profile = {"sysml": {}}
    m = mutated(sysml, v2())
    assert vm.validate(m, profile) == ([], [])
    assert vm.retirement_phase(m) == "p3-docs"
    v1 = mutated(lambda m: (m.update(sysml_change="demo"), m["phases"][2].update(touches=["sysml/**"], depends_on=["p1-core", "p2-api"])))
    assert vm.validate(v1, profile) == ([], [])


def test_plan_contract_manifest_read_in_bundle(vm):
    base = mutated(lambda m: m.update(spec_change="demo", sysml_change="demo", tracking_issue=9), v2())
    for path in ("openspec/changes/demo/proposal.md", "sysml/changes/demo/x.md", "docs/plans/9/plan.md"):
        m = mutated(lambda m: m["phases"][0].update(read=[path]), base)
        assert not any("does not exist" in e for e in errors(m, vm, tracked=frozenset())), path
    m = mutated(lambda m: m["phases"][0].update(read=["openspec/changes/other/proposal.md"]), base)
    assert any("does not exist" in e for e in errors(m, vm, tracked=frozenset()))
    assert vm.path_exists("docs/plans/demo/plan.md", frozenset(), v2(), "docs/plans")
    assert not vm.path_exists("docs/plans/demo/plan.md", frozenset(), base, "docs/plans")


def test_plan_contract_manifest_malformed_entries(vm):
    cases = [
        (lambda m: m["phases"][0].update(edit="src/core.py"), "phase 'p1-core': edit must be a list of paths"),
        (lambda m: m["phases"][0].update(read={"a": 1}), "phase 'p1-core': read must be a list of paths"),
        (lambda m: m["phases"][0].update(verify=["make test"]), "phase 'p1-core': verify[0] must be a mapping"),
        (lambda m: m["phases"][0].update(verify=[{"run": "x", "expect_exit": True}]),
         "phase 'p1-core': verify[0] expect_exit must be an integer from 0 to 125"),
        (lambda m: m["phases"][0].update(verify=[{"run": "x", "expect_exit": 126}]),
         "phase 'p1-core': verify[0] expect_exit must be an integer from 0 to 125"),
        (lambda m: m["phases"][0].update(verify=[{"run": "x", "expect_exit": -1}]),
         "phase 'p1-core': verify[0] expect_exit must be an integer from 0 to 125"),
        (lambda m: m["phases"][0].update(read=["a.py", "a.py"]), "phase 'p1-core': read 'a.py' is listed twice"),
        (lambda m: m["phases"][0].update(edit=["src/core.py", "src/core.py"]), "phase 'p1-core': edit 'src/core.py' is listed twice"),
        (lambda m: m["phases"][0].update(verify=[{"run": "x", "shell": True}]), "phase 'p1-core': verify[0] unknown key 'shell'"),
    ]
    for fn, message in cases:
        assert errors(mutated(fn, v2()), vm) == [message]
    ok = mutated(lambda m: m["phases"][0].update(verify=[{"run": "x", "expect_exit": 125}, {"run": "y", "expect_exit": 0}]), v2())
    assert errors(ok, vm) == []


def _git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True, check=True)


def test_plan_contract_manifest_base_cli(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    (repo / "present.md").write_text("x\n")
    _git(repo, "add", "present.md")
    _git(repo, "commit", "-q", "-m", "base")

    def plan(read):
        m = v2()
        m["phases"][0]["read"] = [read]
        path = tmp_path / f"{read.replace('/', '_')}.yaml"
        path.write_text(yaml.safe_dump(m))
        return str(path)

    def run(*argv):
        return subprocess.run(tld_cmd("plan", "validate-manifest", *argv), capture_output=True, text=True, cwd=repo)

    missing = run(plan("absent.md"), "--base", "main")
    assert missing.returncode == 1
    assert "manifest: phase 'p1-core': read 'absent.md' does not exist at the base commit" in missing.stderr
    assert run(plan("present.md"), "--base", "main").returncode == 0
    unknown = run(plan("present.md"), "--base", "no-such-ref")
    assert unknown.returncode == 1
    assert "manifest: cannot list paths at 'no-such-ref'" in unknown.stderr
    skipped = run(plan("absent.md"))
    assert skipped.returncode == 0, skipped.stderr
