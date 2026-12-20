"""Publication from the approved plan commit against a real bare repository: a lease-guarded compare-and-swap."""
import subprocess

import pytest

from plan_contract_support import commit_on, plan_only_commit
from test_plan import BRANCH, controller, git, repo  # noqa: F401

import implement
import quick_git
from tld.guard import trust
from tld.guard.quick import Scope
from tld.implementation.ledger import Ledger
from tld.implementation.publication import PullRequest, publish
from tld.workers.repository import Blocked

REF = f"refs/heads/{BRANCH}"


def bare_git(bare, *args, check=True):
    result = subprocess.run(["git", "-C", str(bare), *args], capture_output=True, text=True, check=check)
    return result.stdout.strip()


def remote_ref(bare):
    return bare_git(bare, "rev-parse", "--verify", "-q", REF, check=False) or None


class Setup:
    """Plan commit P (on the base), a head descending from it, and a bare remote holding P on the feature branch."""

    def __init__(self, tmp_path, repo, monkeypatch, *, push_plan=True):
        self.project, pin = repo
        self.pin = pin
        self.tmp = tmp_path
        self.bare = tmp_path / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", str(self.bare)], check=True)
        self.base = pin[1]
        self.plan, _ = plan_only_commit(self.project, pin)
        self.head = commit_on(self.project, self.plan, {"work.txt": "work\n"}, "work")
        self.unrelated = commit_on(self.project, self.base, {"other.txt": "other\n"}, "unrelated")
        self.descendant = commit_on(self.project, self.plan, {"other.txt": "descendant\n"}, "descendant")
        self.sideways = commit_on(self.project, self.base, {"work.txt": "not from the plan\n"}, "no plan")
        if push_plan:
            self.set_remote(self.plan)
        binding, profile = controller.context(self.project, BRANCH, False, False)
        scope = Scope(str(self.project), binding["main"], binding["base"], BRANCH, frozenset(), profile)
        self.github = implement.GitHub(self.project, scope)  # Remote.__init__ accepts only the GitHub origin
        self.github.url = str(self.bare)
        monkeypatch.setattr(trust, "origin_url", lambda *_: str(self.bare))
        monkeypatch.setattr(trust, "remote_default", lambda *_: (scope.main, scope.base))
        monkeypatch.setattr(self.github, "api", lambda *a, **k: [])
        monkeypatch.setattr(self.github, "identity", lambda: "fixture-bot")
        self.argv = []
        real = implement.output

        def recording(argv, **options):
            self.argv.append(list(argv))
            return real(argv, **options)

        monkeypatch.setattr(implement, "output", recording)
        self.monkeypatch = monkeypatch

    def set_remote(self, sha):
        subprocess.run(["git", "-C", str(self.project), "push", "-q", "--force", str(self.bare), f"{sha}:{REF}"],
                       check=True, capture_output=True)

    def delete_remote(self):
        bare_git(self.bare, "update-ref", "-d", REF)

    def pushes(self):
        return [argv for argv in self.argv if "push" in argv]

    def lease(self, expected):
        return f"--force-with-lease={REF}:{expected}"

    def move_in_window(self, action):
        """Run `action` once, right after the first branch_available of the push (the window before git runs)."""
        original = self.github.branch_available
        done = []

        def wrapped():
            original()
            if not done:
                done.append(True)
                action()

        self.monkeypatch.setattr(self.github, "branch_available", wrapped)

    def stub_pull_request(self):
        created = []
        self.created = created

        def create(head, title, body):
            created.append(head)
            return PullRequest(1, "https://github.com/example/fixture/pull/1", head)

        self.github.create = create
        self.github.request_review = lambda *a: None
        self.github.checks = lambda number, head: {"checks": [{"name": "t", "status": "completed",
                                                              "conclusion": "success"}], "statuses": []}

    def publish(self, tmp_path, expected="plan", head=None):
        expected = self.plan if expected == "plan" else expected
        self.github.expected = expected
        self.stub_pull_request()
        with Ledger.open(tmp_path, "d" * 32) as ledger:
            binding = {} if expected is None else {"plan_commit": expected}
            ledger.save(state="verified", head=head or self.head, binding=binding, publication={})
            return publish(ledger, self.github, ["fixture-owner"], title="Update fixture behavior", body="body",
                           authorize=lambda *a: True, revalidate=lambda: None)


@pytest.fixture
def setup(tmp_path, repo, monkeypatch):
    return Setup(tmp_path, repo, monkeypatch)


def test_plan_contract_publish_fast_forward_from_plan_commit(setup, tmp_path):
    assert remote_ref(setup.bare) == setup.plan
    pull, state = setup.publish(tmp_path)
    assert remote_ref(setup.bare) == setup.head == pull.head and state == "observed_complete"
    assert subprocess.run(["git", "-C", str(setup.project), "merge-base", "--is-ancestor", setup.plan,
                           setup.head]).returncode == 0
    assert setup.created == [setup.head]
    assert [argv for argv in setup.pushes() if setup.lease(setup.plan) in argv]


def refused_after_move(setup, tmp_path, move, left):
    setup.move_in_window(move)
    with pytest.raises(Blocked) as caught:
        setup.publish(tmp_path)
    assert str(caught.value) == "the remote feature branch changed before the push; nothing was overwritten"
    assert remote_ref(setup.bare) == left
    pushed = setup.pushes()
    assert len(pushed) == 1 and setup.lease(setup.plan) in pushed[0]
    assert not setup.created


def test_plan_contract_publish_remote_moved_unrelated_commit(setup, tmp_path):
    refused_after_move(setup, tmp_path, lambda: setup.set_remote(setup.unrelated), setup.unrelated)


def test_plan_contract_publish_remote_moved_to_descendant(setup, tmp_path):
    refused_after_move(setup, tmp_path, lambda: setup.set_remote(setup.descendant), setup.descendant)


def test_plan_contract_publish_remote_reset_to_ancestor(setup, tmp_path):
    refused_after_move(setup, tmp_path, lambda: setup.set_remote(setup.base), setup.base)


def test_plan_contract_publish_remote_deleted(setup, tmp_path):
    refused_after_move(setup, tmp_path, setup.delete_remote, None)


def test_plan_contract_publish_head_not_descendant_refused(setup, tmp_path):
    with pytest.raises(Blocked) as caught:
        setup.publish(tmp_path, head=setup.sideways)
    assert str(caught.value) == "the publication head does not descend from the approved plan commit"
    assert not setup.pushes() and remote_ref(setup.bare) == setup.plan and not setup.created


def test_plan_contract_publish_push_failure_reconciled(setup, tmp_path, monkeypatch):
    real = implement.output

    def failing(argv, **options):
        if "push" in argv:
            setup.argv.append(list(argv))
            raise quick_git.Blocked("git exited 1")
        return real(argv, **options)

    monkeypatch.setattr(implement, "output", failing)
    with pytest.raises(Blocked) as caught:
        setup.publish(tmp_path)
    assert str(caught.value) == "the push failed; the remote is unchanged"
    assert remote_ref(setup.bare) == setup.plan and not setup.created

    # The push reached the remote but the answer was lost: the timeout is reconciled against the remote.
    def lost(argv, **options):
        if "push" in argv:
            setup.argv.append(list(argv))
            setup.set_remote(setup.head)
            raise subprocess.TimeoutExpired(argv, 60)
        return real(argv, **options)

    monkeypatch.setattr(implement, "output", lost)
    other = tmp_path / "second"
    other.mkdir()
    pull, state = setup.publish(other)
    assert setup.created == [setup.head] and pull.head == setup.head and remote_ref(setup.bare) == setup.head


def test_plan_contract_publish_guard_decision(setup, tmp_path):
    guarded = []
    original = setup.github.guard

    def recording(*args):
        guarded.append(args)
        return original(*args)  # the real Scope.pre_action decides; it is not patched

    setup.github.guard = recording
    setup.publish(tmp_path)
    refspec = f"{setup.head}:{REF}"
    assert ("git", "push", str(setup.bare), refspec) in guarded
    assert all("--force-with-lease" not in part for args in guarded for part in args)
    pushed = setup.pushes()
    assert len(pushed) == 1 and setup.lease(setup.plan) in pushed[0] and pushed[0][-2:] == [str(setup.bare), refspec]
    assert remote_ref(setup.bare) == setup.head


def test_plan_contract_publish_version_one_push_has_no_lease(tmp_path, repo, monkeypatch):
    setup = Setup(tmp_path, repo, monkeypatch, push_plan=False)
    setup.github.expected = None
    setup.github.push(setup.head)
    refspec = f"{setup.head}:{REF}"
    assert setup.pushes() == [setup.github.git_argv("push", "--no-follow-tags", "--recurse-submodules=no",
                                                    str(setup.bare), refspec)]
    assert not any("--force-with-lease" in part for part in setup.pushes()[0])
    assert remote_ref(setup.bare) == setup.head
