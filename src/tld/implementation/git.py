"""Compare-and-swap local refs and integrate only checked Git blobs."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

from tld.workers.repository import Blocked, Repository, checked_changes


def create_ref(repo, ref, commit):
    repo.git("update-ref", "--no-deref", ref, commit, "0" * len(commit))


def advance(repo, ref, old, new):
    # update-ref alone also updates refs checked out in another working tree.
    assert_unchecked(repo, ref)
    repo.git("update-ref", "--no-deref", ref, new, old)


def assert_unchecked(repo, ref):
    rows = repo.git("worktree", "list", "--porcelain", "-z").split(b"\0")
    if f"branch {ref}".encode() in rows:
        raise Blocked("a controller ref is checked out in another worktree")


@contextmanager
def integration_tree(repo, path, base):
    # The worktree only hosts Git plumbing. Checkout could run a repository filter
    # or materialize unsafe entries. Workers and verifiers never see this metadata.
    repo.git("worktree", "add", "--detach", "--no-checkout", str(path), base)
    worktree = Repository(path, repo.profile)
    try:
        yield worktree
    finally:
        metadata = path / ".git"
        if sorted(p.name for p in path.iterdir()) == [".git"] and not metadata.is_symlink() and metadata.is_file():
            head = worktree.git("rev-parse", "HEAD").decode().strip()
            index = Path(worktree.git("rev-parse", "--path-format=absolute", "--git-path", "index").decode().strip())
            if head == base and not index.exists() and not index.is_symlink():
                repo.git("worktree", "remove", "--force", str(path))


def validate(repo, base, head, allowed, *, parents=None):
    if parents is not None:
        actual = repo.git("rev-list", "--parents", "-n", "1", head).decode().split()[1:]
        if actual != list(parents):
            raise Blocked("proposal is not based on its exact assigned commit")
    old, new = repo.catalog(base), repo.catalog(head)
    paths = repo.changed(base, head)
    if not paths or set(paths) - allowed:
        raise Blocked("proposal is empty or outside its exact scope")
    repo.check_scope(old, paths)
    repo.check_scope(new, paths)
    before, after = repo.files(old, set(paths)), repo.files(new, set(paths))
    return checked_changes(before, after, allowed, repo.profile)


class Conflict(Blocked):
    """The phase delta cannot be replayed without changing its reviewed inputs."""


def integrate(repo, head, base, proposal, delta, message):
    # An earlier phase in this wave may advance the branch on disjoint paths. An
    # exact match of the changed inputs permits replay without invoking a merge driver.
    paths = {change.path for change in delta}
    current = repo.catalog(head)
    original = repo.catalog(base)
    if any(current.get(path) != original.get(path) for path in paths):
        raise Conflict("integrated changes overlap the proposal's base")
    try:
        repo.check_scope(current, paths)
    except Blocked as error:
        raise Conflict("proposal paths collide with the current tree") from error
    applied = repo.stage(head, delta, message)
    tree = repo.git("rev-parse", f"{applied}^{{tree}}").decode().strip()
    return repo.git("commit-tree", tree, "-p", head, "-p", proposal, "-m", message).decode().strip()


def cleanup(repo, feature, refs):
    preserved = []
    ancestors = set(repo.git("rev-list", feature).decode().splitlines())
    for ref, commit in refs:
        if commit not in ancestors:
            preserved.append(ref)
            continue
        try:
            assert_unchecked(repo, ref)
            repo.git("update-ref", "-d", "--no-deref", ref, commit)
        except Blocked:
            preserved.append(ref)
    return preserved
