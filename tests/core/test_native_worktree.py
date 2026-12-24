"""Linked worktrees, shared-state comparison and proposal extraction, against real Git."""
import hashlib
import os
import re
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from tld.workers import repository as repository_module
from tld.workers import worktree
from tld.workers.repository import Blocked, Change, File, NeedsHuman, Repository
from tld.workers.worktree import Proposal, Workspace

OUTSIDE = "worker changed a path outside its approved scope"
SCOPE = frozenset({"a.txt", "b.txt", "new.txt", "pkg/x.txt", "pkg/y.txt", "pkg/new.txt", "notes.log",
                   "newdir/n1.txt", "newdir/n2.txt", "run.sh"})


def git(where, *args):
    return subprocess.check_output(["git", "-C", str(where), *args], text=True).strip()


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def paths(proposal):
    return [change.path for change in proposal.changes]


@pytest.fixture
def env(tmp_path):
    project = tmp_path / "source"
    project.mkdir()
    git(project, "init", "-q")
    git(project, "config", "user.name", "Fixture")
    git(project, "config", "user.email", "fixture@example.invalid")
    (project / ".gitignore").write_text("__pycache__/\n*.log\n")
    for name in ("a.txt", "b.txt", "outside.txt"):
        (project / name).write_text("before\n")
    (project / "run.sh").write_text("#!/bin/sh\n")
    (project / "run.sh").chmod(0o755)
    (project / "pkg").mkdir()
    for name in ("x.txt", "y.txt"):
        (project / "pkg" / name).write_text("before\n")
    git(project, "add", ".")
    git(project, "commit", "-qm", "base")
    base = git(project, "rev-parse", "HEAD")
    repo = Repository(project, {})
    workspace = Workspace(repo, tmp_path / "trees", "run1", "refs/heads/feature")
    counter = iter(range(100))

    def fresh():
        return workspace.provision(f"w{next(counter)}", base)

    return SimpleNamespace(repo=repo, ws=workspace, base=base, project=project, fresh=fresh,
                           tmp=tmp_path, path=fresh())


def propose(env, path=None, scope=SCOPE, **kwargs):
    return env.ws.proposal(path or env.path, env.base, scope, **kwargs)


def test_provision_detached_worktree_outside_checkout(env):
    path = env.path
    assert path == env.tmp / "trees" / "run1" / "w0"
    assert env.project not in path.parents
    assert git(path, "rev-parse", "HEAD") == env.base
    with pytest.raises(subprocess.CalledProcessError):
        git(path, "symbolic-ref", "-q", "HEAD")
    assert (path / "a.txt").read_text() == "before\n"
    assert (env.tmp / "trees" / "run1").stat().st_mode & 0o777 == 0o700
    assert not hasattr(env.ws, "remove")


def test_provision_refuses_existing_and_bad_label(env):
    with pytest.raises(Blocked, match="native worktree: path exists"):
        env.ws.provision("w0", env.base)
    for label in ("Bad", "a/b", "a--b", "", "-a", "..", "a_b"):
        with pytest.raises(Blocked, match="native worktree: bad label"):
            env.ws.provision(label, env.base)
    for base in ("abc", "g" * 40, "0" * 40):
        with pytest.raises(Blocked):
            env.ws.provision("ok", base)


def test_proposal_ignores_worker_index(env):
    (env.path / "a.txt").write_text("staged\n")
    git(env.path, "add", "a.txt")
    (env.path / "a.txt").write_text("working tree\n")
    result = propose(env)
    assert isinstance(result, Proposal)
    assert paths(result) == ["a.txt"]
    assert result.changes[0].after.data == b"working tree\n"
    assert result.changes[0].before.data == b"before\n"


def test_proposal_git_add_untracked_in_scope(env):
    (env.path / "new.txt").write_text("fresh\n")
    git(env.path, "add", "new.txt")
    result = propose(env)
    assert paths(result) == ["new.txt"]
    assert result.changes[0].before is None
    assert result.changes[0].after.data == b"fresh\n"


def test_proposal_git_rm_cached_is_not_a_deletion(env):
    git(env.path, "rm", "--cached", "-q", "a.txt")
    assert "D  a.txt" in git(env.path, "status", "--short")
    assert propose(env).changes == ()


def test_proposal_deletion_in_scope(env):
    (env.path / "a.txt").unlink()
    result = propose(env)
    assert paths(result) == ["a.txt"]
    assert result.changes[0].after is None


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
def test_proposal_assume_unchanged_does_not_hide_change(env, flag):
    (env.path / "a.txt").write_text("hidden\n")
    git(env.path, "update-index", flag, "a.txt")
    assert git(env.path, "status", "--short") == ""
    assert paths(propose(env)) == ["a.txt"]


def test_proposal_untracked_in_scope_and_dir_expansion(env):
    (env.path / "new.txt").write_text("one\n")
    (env.path / "newdir").mkdir()
    (env.path / "newdir" / "n1.txt").write_text("n1\n")
    (env.path / "newdir" / "n2.txt").write_text("n2\n")
    (env.path / "newdir" / "extra.txt").write_text("extra\n")
    result = propose(env)
    assert paths(result) == ["new.txt", "newdir/n1.txt", "newdir/n2.txt"]
    assert [entry["path"] for entry in result.unexpected] == ["newdir/"]


def test_proposal_unexpected_untracked_outside_scope_listed_not_proposed(env):
    (env.path / "scratch.txt").write_text("12345")
    (env.path / "dir").mkdir()
    (env.path / "dir" / "f.txt").write_text("x")
    (env.path / "a.txt").write_text("after\n")
    result = propose(env)
    assert paths(result) == ["a.txt"]
    assert {entry["path"] for entry in result.unexpected} == {"scratch.txt", "dir/"}
    assert {e["path"]: e["size"] for e in result.unexpected}["scratch.txt"] == 5
    assert (env.path / "scratch.txt").read_text() == "12345"


def test_proposal_ignored_cache_tree_is_one_unexpected_entry(env):
    cache = env.path / "__pycache__"
    cache.mkdir()
    for number in range(150):
        (cache / f"m{number}.pyc").write_bytes(b"\0")
    result = propose(env)
    assert result.changes == ()
    assert [entry["path"] for entry in result.unexpected] == ["__pycache__/"]


def test_proposal_ignored_in_scope_rejected(env):
    (env.path / "notes.log").write_text("notes\n")
    with pytest.raises(Blocked, match=re.escape("native scope: ignored path in scope: notes.log")):
        propose(env)
    other = env.fresh()
    (other / "pkg" / ".gitignore").write_text("new.txt\n")
    (other / "pkg" / "new.txt").write_text("hidden\n")
    with pytest.raises(Blocked, match=re.escape("native scope: ignored path in scope: pkg/new.txt")):
        propose(env, other)


def test_proposal_out_of_scope_change_hidden_by_assume_unchanged_rejected(env):
    for flag in ("--assume-unchanged", "--skip-worktree"):
        path = env.fresh()
        (path / "outside.txt").write_text("sneaky\n")
        git(path, "update-index", flag, "outside.txt")
        with pytest.raises(Blocked) as error:
            propose(env, path)
        assert str(error.value) == OUTSIDE


def test_proposal_staged_out_of_scope_then_restored_accepted(env):
    (env.path / "outside.txt").write_text("temporary\n")
    git(env.path, "add", "outside.txt")
    (env.path / "outside.txt").write_text("before\n")
    (env.path / "a.txt").write_text("after\n")
    assert paths(propose(env)) == ["a.txt"]


def test_proposal_symlink_rejected(env):
    message = "native scope: link or special file"
    (env.path / "new.txt").symlink_to("a.txt")
    with pytest.raises(Blocked, match=message):
        propose(env)
    replaced = env.fresh()
    (replaced / "a.txt").unlink()
    (replaced / "a.txt").symlink_to("outside.txt")
    with pytest.raises(Blocked, match=message):
        propose(env, replaced)
    directory = env.fresh()
    for name in ("x.txt", "y.txt"):
        (directory / "pkg" / name).unlink()
    (directory / "pkg").rmdir()
    (directory / "pkg").symlink_to("/tmp")
    with pytest.raises(Blocked, match=message):
        propose(env, directory)


def test_proposal_mode_change_rejected(env):
    (env.path / "a.txt").chmod(0o755)
    with pytest.raises(Blocked, match="worker changed a file mode or added an executable"):
        propose(env)
    other = env.fresh()
    (other / "run.sh").chmod(0o644)
    with pytest.raises(Blocked, match="worker changed a file mode"):
        propose(env, other)


def test_proposal_tracked_change_outside_scope_rejected(env):
    (env.path / "outside.txt").write_text("changed\n")
    with pytest.raises(Blocked) as error:
        propose(env)
    assert str(error.value) == OUTSIDE
    assert (env.path / "outside.txt").read_text() == "changed\n"


def test_proposal_head_moved_or_branch_rejected(env):
    moved = "native invariants: the worktree commit moved"
    (env.path / "a.txt").write_text("committed\n")
    git(env.path, "commit", "-qam", "worker commit")
    with pytest.raises(Blocked, match=moved):
        propose(env)
    other = env.fresh()
    git(env.project, "branch", "feature", env.base)
    git(other, "switch", "-q", "feature")
    with pytest.raises(Blocked, match=moved):
        propose(env, other)
    third = env.fresh()
    (third / "a.txt").write_text("committed\n")
    git(third, "commit", "-qam", "worker commit")
    git(third, "reset", "-q", "--hard", env.base)
    (third / "b.txt").write_text("edited\n")
    assert paths(propose(env, third)) == ["b.txt"]


def test_proposal_git_dir_path_rejected(env, monkeypatch):
    real = repository_module.Repository.git

    def fake(self, *args, **kwargs):
        if "status" in args and "--ignored=traditional" in args:
            return b"? .git/config\0"
        return real(self, *args, **kwargs)

    monkeypatch.setattr(repository_module.Repository, "git", fake)
    with pytest.raises(Blocked, match=re.escape("native invariants: path inside .git")):
        propose(env)


def test_proposal_worker_index_untouched_and_evidence_written(env, monkeypatch):
    gitdir = env.ws._dirs[str(env.path)][1]
    index = gitdir / "index"
    (env.path / "a.txt").write_text("staged\n")
    git(env.path, "add", "a.txt")
    (env.path / "a.txt").write_text("again\n")
    before = sha(index)
    evidence = env.tmp / "evidence"
    assert paths(propose(env, evidence=evidence)) == ["a.txt"]
    assert sha(index) == before
    text = (evidence / "worker-index.txt").read_text()
    assert "a.txt" in text and "M" in text
    # rejected proposals still leave the evidence file
    other = env.fresh()
    (other / "outside.txt").write_text("x\n")
    rejected = env.tmp / "evidence2"
    with pytest.raises(Blocked):
        propose(env, other, evidence=rejected)
    assert (rejected / "worker-index.txt").exists()
    # a failing capture is recorded and changes nothing
    real = repository_module.Repository.git

    def fake(self, *args, **kwargs):
        if "ls-files" in args:
            raise Blocked("controller git ls-files failed (exit 1)")
        return real(self, *args, **kwargs)

    third = env.fresh()
    (third / "a.txt").write_text("after\n")
    failing = env.tmp / "evidence3"
    monkeypatch.setattr(repository_module.Repository, "git", fake)
    assert paths(propose(env, third, evidence=failing)) == ["a.txt"]
    assert "evidence_error" in (failing / "worker-index.txt").read_text()


def test_too_many_unexpected_rejected(env):
    for number in range(101):
        (env.path / f"junk{number}.txt").write_text("x")
    with pytest.raises(Blocked, match="native invariants: more than 100 unexpected entries"):
        propose(env)


def test_worker_commit_is_never_the_proposal(env):
    (env.path / "a.txt").write_text("after\n")
    git(env.path, "commit", "-qam", "worker commit")
    worker = git(env.path, "rev-parse", "HEAD")
    git(env.path, "reset", "-q", "--soft", env.base)
    result = propose(env)
    commit = env.repo.stage(env.base, result.changes, "TLD local worker proposal")
    assert commit != worker
    assert worker not in git(env.project, "rev-list", commit).split()
    assert git(env.project, "rev-parse", f"{commit}^") == env.base
    assert git(env.project, "show", f"{commit}:a.txt") == "after"


def test_shared_state_unrelated_ref_changes_accepted(env):
    before_state, before_refs = env.ws.shared_state(env.path), env.ws.refs()
    git(env.project, "branch", "other", env.base)
    git(env.project, "update-ref", "refs/remotes/origin/main", env.base)
    git(env.project, "tag", "v1", env.base)
    (env.project / "outside.txt").write_text("dirty\n")
    git(env.project, "stash", "push", "-q")
    after_state, after_refs = env.ws.shared_state(env.path), env.ws.refs()
    assert env.ws.compare(before_state, after_state) == []
    diff = env.ws.refs_diff(before_refs, after_refs)
    for name in ("refs/heads/other", "refs/remotes/origin/main", "refs/tags/v1", "refs/stash"):
        assert f"added {name} " in diff
    git(env.project, "update-ref", "refs/heads/other", git(env.project, "rev-parse", "stash@{0}"))
    assert f"moved refs/heads/other {env.base} " in env.ws.refs_diff(after_refs, env.ws.refs())
    git(env.project, "branch", "-D", "other")
    assert "removed refs/heads/other " in env.ws.refs_diff(after_refs, env.ws.refs())


def test_shared_state_config_hooks_exclude_rejected(env):
    before = env.ws.shared_state(env.path)
    git(env.project, "config", "core.example", "changed")
    assert env.ws.compare(before, env.ws.shared_state(env.path)) == ["native invariants: config changed"]
    before = env.ws.shared_state(env.path)
    hook = env.project / ".git" / "hooks" / "post-checkout"
    hook.write_text("#!/bin/sh\n")
    assert env.ws.compare(before, env.ws.shared_state(env.path)) == ["native invariants: hooks changed"]
    before = env.ws.shared_state(env.path)
    exclude = env.project / ".git" / "info" / "exclude"
    exclude.parent.mkdir(exist_ok=True)
    exclude.write_text(exclude.read_text() + "*.keep\n" if exclude.exists() else "*.keep\n")
    assert env.ws.compare(before, env.ws.shared_state(env.path)) == ["native invariants: info/exclude changed"]
    before = env.ws.shared_state(env.path)
    (env.project / ".git" / "info" / "attributes").write_text("* text\n")
    assert env.ws.compare(before, env.ws.shared_state(env.path)) == ["native invariants: info/attributes changed"]


def test_shared_state_same_size_hook_and_config_content_change_rejected(env):
    hook = env.project / ".git" / "hooks" / "post-checkout"
    hook.write_text("#!/bin/sh\nexit 0\n")
    before = env.ws.shared_state(env.path)
    hook.write_text("#!/bin/sh\nexit 1\n")  # same size, different bytes
    assert hook.stat().st_size == len("#!/bin/sh\nexit 0\n")
    assert env.ws.compare(before, env.ws.shared_state(env.path)) == ["native invariants: hooks changed"]
    exclude = env.project / ".git" / "info" / "exclude"
    exclude.parent.mkdir(exist_ok=True)
    exclude.write_text("*.aaa\n")
    before = env.ws.shared_state(env.path)
    exclude.write_text("*.bbb\n")
    assert env.ws.compare(before, env.ws.shared_state(env.path)) == ["native invariants: info/exclude changed"]


def test_shared_state_hook_symlink_is_recorded_not_followed(env):
    hooks = env.project / ".git" / "hooks"
    target, other = env.tmp / "target-hook", env.tmp / "other-hook"
    target.write_text("#!/bin/sh\nexit 0\n")
    other.write_text("#!/bin/sh\nexit 0\n")
    link = hooks / "pre-commit"
    link.symlink_to(target)
    before = env.ws.shared_state(env.path)
    target.write_text("#!/bin/sh\nexit 9\n")  # the target's bytes are not read through the link
    assert env.ws.compare(before, env.ws.shared_state(env.path)) == []
    link.unlink()
    link.symlink_to(other)  # a new target is a change, whatever the bytes
    assert env.ws.compare(before, env.ws.shared_state(env.path)) == ["native invariants: hooks changed"]
    before = env.ws.shared_state(env.path)
    link.unlink()
    link.write_bytes(other.read_bytes())  # a regular copy of the same bytes is not the link
    assert env.ws.compare(before, env.ws.shared_state(env.path)) == ["native invariants: hooks changed"]


def test_shared_state_special_hook_is_not_opened_and_large_files_are_bounded(env, monkeypatch):
    hooks = env.project / ".git" / "hooks"
    os.mkfifo(hooks / "pre-push")
    assert env.ws.shared_state(env.path)["hooks"]  # returns: a FIFO is never opened for reading
    monkeypatch.setattr(worktree, "MAX_STATE_BYTES", 16)
    big = hooks / "post-merge"
    big.write_bytes(b"x" * 64)
    before = env.ws.shared_state(env.path)
    big.write_bytes(b"x" * 65)
    assert env.ws.compare(before, env.ws.shared_state(env.path)) == ["native invariants: hooks changed"]
    assert worktree._read(big).startswith("oversize:65:")


def test_shared_state_hooks_directory_symlink_is_not_followed(env):
    hooks = env.project / ".git" / "hooks"
    (hooks / "pre-commit").write_text("#!/bin/sh\n")
    copy = env.tmp / "hooks-copy"
    shutil.copytree(hooks, copy)
    before = env.ws.shared_state(env.path)
    shutil.rmtree(hooks)
    hooks.symlink_to(copy)  # same listing and bytes behind a link
    assert env.ws.compare(before, env.ws.shared_state(env.path)) == ["native invariants: hooks changed"]


def test_shared_state_gitfile_rewrite_rejected(env):
    before = env.ws.shared_state(env.path)
    gitfile = env.path / ".git"
    gitfile.write_text(gitfile.read_text() + "\n")
    assert env.ws.compare(before, env.ws.shared_state(env.path)) == ["native invariants: gitfile changed"]


def test_shared_state_controller_refs_ignored(env):
    before_state, before_refs = env.ws.shared_state(env.path), env.ws.refs()
    git(env.project, "branch", "feature--p1", env.base)
    git(env.project, "branch", "feature", env.base)
    assert env.ws.compare(before_state, env.ws.shared_state(env.path)) == []
    assert env.ws.refs() == before_refs
    assert env.ws.refs_diff(before_refs, env.ws.refs()) == ""


def test_shared_state_reverted_change_is_not_detected(env):
    config = env.project / ".git" / "config"
    original = config.read_bytes()
    before = env.ws.shared_state(env.path)
    config.write_bytes(original + b"[core]\n\texample = changed\n")
    config.write_bytes(original)
    assert env.ws.compare(before, env.ws.shared_state(env.path)) == []


def test_shared_state_commondir_redirect_changes_snapshot_and_proposal_rejects(env):
    before = env.ws.shared_state(env.path)
    gitdir = env.ws._dirs[str(env.path)][1]
    (gitdir / "commondir").write_text("../../elsewhere\n")
    assert env.ws.compare(before, env.ws.shared_state(env.path)) == ["native invariants: commondir changed"]
    with pytest.raises(Blocked):
        propose(env)


def test_proposal_attributes_conversion_does_not_hide_change(env):
    (env.path / ".gitattributes").write_text("outside.txt text eol=crlf\n")
    (env.path / "outside.txt").write_bytes(b"before\r\n")
    with pytest.raises(Blocked) as error:
        propose(env)
    assert str(error.value) == OUTSIDE


def test_proposal_nested_repo_filter_never_runs(env):
    marker = env.tmp / "MARK"
    sub = env.path / "sub"
    git(env.path, "init", "-q", "sub")
    git(sub, "config", "user.name", "W")
    git(sub, "config", "user.email", "w@example.invalid")
    (sub / "f.txt").write_text("one\n")
    git(sub, "add", "f.txt")
    git(sub, "commit", "-qm", "sub")
    git(sub, "config", "filter.evil.clean", f"touch {marker}; cat")
    (sub / ".git" / "info" / "attributes").write_text("* filter=evil\n")
    git(env.path, "update-index", "--add", "--cacheinfo", f"160000,{git(sub, 'rev-parse', 'HEAD')},sub")
    (sub / "f.txt").write_text("two\n")
    result = propose(env, evidence=env.tmp / "evidence")
    assert not marker.exists()
    assert result.changes == ()


def test_shared_state_symlinked_config_is_not_followed(env):
    config = env.project / ".git" / "config"
    copy = env.tmp / "copy"
    copy.write_bytes(config.read_bytes())
    before = env.ws.shared_state(env.path)
    config.unlink()
    config.symlink_to(copy)
    assert env.ws.compare(before, env.ws.shared_state(env.path)) == ["native invariants: config changed"]


def test_shared_state_config_worktree_and_head_changes_rejected(env):
    gitdir = env.ws._dirs[str(env.path)][1]
    before = env.ws.shared_state(env.path)
    (gitdir / "config.worktree").write_text("[core]\n\thooksPath = /tmp/x\n")
    assert env.ws.compare(before, env.ws.shared_state(env.path)) == ["native invariants: config.worktree changed"]
    before = env.ws.shared_state(env.path)
    git(env.path, "-c", "user.name=W", "-c", "user.email=w@example.invalid", "commit", "-q", "--allow-empty", "-m", "moved")
    assert env.ws.compare(before, env.ws.shared_state(env.path)) == ["native invariants: HEAD changed"]


# -- Workspace.seed (plan 150, section 3.7) -----------------------------------------------------------------


def worked(env):
    """An earlier attempt's checked changes: an edit, a deletion, a new file and a new file in a new directory."""
    (env.path / "a.txt").write_text("edited\n")
    (env.path / "b.txt").unlink()
    (env.path / "pkg" / "new.txt").write_text("fresh\n")
    (env.path / "newdir").mkdir()
    (env.path / "newdir" / "n1.txt").write_text("deep\n")
    return propose(env).changes


def test_seed_reproduces_the_changes_uncommitted_and_deletion_applies(env):
    changes = worked(env)
    names = [change.path for change in changes]
    assert names == ["a.txt", "b.txt", "newdir/n1.txt", "pkg/new.txt"]
    second = env.fresh()
    assert env.ws.seed(second, env.base, changes) == tuple(names)
    assert (second / "a.txt").read_text() == "edited\n" and not (second / "b.txt").exists()
    assert (second / "pkg" / "new.txt").read_text() == "fresh\n" and (second / "newdir" / "n1.txt").read_text() == "deep\n"
    assert git(second, "rev-parse", "HEAD") == env.base and git(second, "diff", "--cached", "--name-only") == ""
    assert propose(env, second).changes == changes  # the seed is exactly the proposal it came from
    assert (second / "pkg" / "x.txt").read_text() == "before\n"  # what the seed does not name is untouched


def test_seed_leaves_the_first_worktree_and_the_modes_alone(env):
    changes = worked(env)
    before = sha(env.path / "a.txt")
    (env.path / "run.sh").write_text("#!/bin/sh\necho\n")
    changes = propose(env).changes
    second = env.fresh()
    env.ws.seed(second, env.base, changes)
    assert sha(env.path / "a.txt") == before and (env.path / "run.sh").read_text() == "#!/bin/sh\necho\n"
    assert (second / "run.sh").stat().st_mode & 0o777 == 0o755  # an executable keeps its mode
    assert (second / "pkg" / "new.txt").stat().st_mode & 0o777 == 0o644


def test_seed_skips_a_path_whose_base_content_moved(env):
    changes = worked(env)
    second = env.fresh()
    (second / "a.txt").write_text("moved\n")  # another content than the change was made from
    (second / "pkg" / "new.txt").write_text("exists\n")  # a new file that is not new any more
    written = env.ws.seed(second, env.base, changes)
    assert written == ("b.txt", "newdir/n1.txt")
    assert (second / "a.txt").read_text() == "moved\n" and (second / "pkg" / "new.txt").read_text() == "exists\n"
    assert not (second / "b.txt").exists()


def test_seed_refuses_a_link_in_a_parent_directory_before_writing_anything(env):
    changes = worked(env)
    second = env.fresh()
    outside = env.tmp / "outside"
    outside.mkdir()
    shutil.rmtree(second / "pkg")
    os.symlink(outside, second / "pkg")
    with pytest.raises(NeedsHuman, match="a link in the parent directories of pkg/new.txt"):
        env.ws.seed(second, env.base, changes)
    assert list(outside.iterdir()) == [] and (second / "a.txt").read_text() == "before\n"  # nothing was written
    assert (second / "b.txt").exists()


def test_a_parent_swapped_for_a_link_after_the_check_is_never_followed(env):
    from tld.workers.worktree import Workspace
    second = env.fresh()
    outside = env.tmp / "outside"
    outside.mkdir()
    shutil.rmtree(second / "pkg")
    os.symlink(outside, second / "pkg")  # what the check saw as a directory is now a link
    for before, after in ((None, File(0o644, b"x\n")), (File(0o644, b"x\n"), None)):
        with pytest.raises(NeedsHuman, match="a link in the parent directories of pkg/new.txt"):
            Workspace._put(second, Change("pkg/new.txt", before, after))
    assert list(outside.iterdir()) == []
    Workspace._put(second, Change("fresh/deeper/new.txt", None, File(0o755, b"y\n")))  # a new directory is created
    assert (second / "fresh" / "deeper" / "new.txt").read_bytes() == b"y\n"
    assert (second / "fresh" / "deeper" / "new.txt").stat().st_mode & 0o777 == 0o755


def test_seed_refuses_a_link_or_a_file_in_the_way_and_bad_paths(env):
    second = env.fresh()
    (second / "newdir").write_text("a file where a directory is needed\n")
    new = repository_module.Change("newdir/n1.txt", None, repository_module.File(0o644, b"x\n"))
    with pytest.raises(NeedsHuman, match="a link in the parent directories"):
        env.ws.seed(second, env.base, (new,))
    (second / "a.txt").unlink()
    os.symlink("b.txt", second / "a.txt")  # the file itself is a link
    old = repository_module.Change("a.txt", repository_module.File(0o644, b"before\n"),
                                   repository_module.File(0o644, b"x\n"))
    with pytest.raises(NeedsHuman, match="link or special file: a.txt"):
        env.ws.seed(second, env.base, (old,))
    for bad in (".git/config", "../a.txt", "/etc/passwd", ".env"):
        change = repository_module.Change(bad, None, repository_module.File(0o644, b"x\n"))
        with pytest.raises(NeedsHuman, match="not a visible regular file path"):
            env.ws.seed(second, env.base, (change,))


def test_seed_needs_a_worktree_of_this_workspace_and_a_base(env):
    with pytest.raises(Blocked, match="not provisioned here"):
        env.ws.seed(env.tmp, env.base, ())
    with pytest.raises(Blocked, match="bad base commit"):
        env.ws.seed(env.path, "abc", ())
    assert env.ws.seed(env.path, env.base, ()) == ()


def test_one_helper_finds_a_link_or_a_file_in_a_parent_directory(tmp_path):
    from tld.workers import native, worktree
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    (tmp_path / "file").write_text("x")
    assert worktree.linked_parent(tmp_path, "link/a.txt") and worktree.linked_parent(tmp_path, "file/a.txt")
    assert not worktree.linked_parent(tmp_path, "real/a.txt") and not worktree.linked_parent(tmp_path, "absent/b/a.txt")
    assert not worktree.linked_parent(tmp_path, "link")  # only the parents count
    assert native.linked_parent is worktree.linked_parent
    assert native.FOREIGN_MARK in native.FOREIGN_STOP
