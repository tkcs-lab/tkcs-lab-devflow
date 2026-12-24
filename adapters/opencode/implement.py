"""Run an approved multi-phase plan with the pinned local worker runtime."""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote, urlencode

from install import TOOLKIT
from plan import context, load_approved, read_regular, state_root
from quick_git import Blocked as GitFailed, Remote, output
from worker import OpenCode
from tld.guard import trust
from tld.guard.quick import Scope
from tld.implementation.controller import Implementation, MAX_PARALLEL
from tld.implementation.ledger import Ledger
from tld.implementation.publication import PullRequest, pr_body, publish
from tld.plan import local, summary
from tld.plan.phases import PlanError
from tld.roles.dispatch import RolesError
from tld.sysml.model import ModelError
from tld.workers import native_config, native_preflight
from tld.workers.local import Controller
from tld.workers.native import NativeController

LEDGER_READ_LIMIT = 16 * 1024 * 1024  # the early read of a ledger of a run to resume
from tld.workers.repository import Blocked, Repository


class GitHub(Remote):
    """Use the quick transport's scoped identity and shared push/PR guards."""

    expected = None  # the approved plan commit of a plan-file approval; None keeps the quick route's rules

    def identity(self):
        self.login = super().identity()
        return self.login

    def inspect(self):
        ref = f"refs/heads/{self.scope.branch}"
        result = output(self.git_argv("ls-remote", "--refs", self.url, ref), cwd=self.project, env=self.env)
        head = None
        if result:
            pieces = result.decode().strip().split("\t")
            if len(pieces) != 2 or pieces[1] != ref or not trust.SHA_RE.fullmatch(pieces[0]):
                raise Blocked("invalid remote feature ref")
            head = pieces[0]
        query = urlencode({"head": f"{self.repo.split('/')[0]}:{self.scope.branch}", "state": "all", "per_page": 2})
        rows = self.api(f"/pulls?{query}")
        if len(rows) > 1:
            raise Blocked("multiple pull requests use this feature branch")
        return head, self._pull(rows[0]) if rows else None

    def _pull(self, row):
        number = self.number(row)
        url = f"https://github.com/{self.repo}/pull/{number}"
        head, base = row["head"], row["base"]
        if (row["state"] != "open" or row["html_url"].casefold() != url.casefold()
                or row["user"]["login"].casefold() != self.login.casefold()
                or head["ref"] != self.scope.branch or base["ref"] != self.scope.main
                or any(side["repo"]["full_name"].casefold() != self.repo.casefold() for side in (base, head))
                or not trust.SHA_RE.fullmatch(head["sha"])):
            raise Blocked("pull request is closed or bound to a different repository or branch")
        return PullRequest(number, url, head["sha"])

    def branch_available(self):
        if self.expected is None:
            return super().branch_available()
        if self.inspect() != (self.expected, None):
            raise Blocked("the remote feature branch moved since approval")

    def push(self, head):
        self.branch_available()
        if trust.origin_url(str(self.project)) != self.url or trust.remote_default(str(self.project), self.url) != (
                self.scope.main, self.scope.base):
            raise Blocked("the trusted remote default moved before publication")
        refspec = f"{head}:refs/heads/{self.scope.branch}"
        self.guard("git", "push", self.url, refspec)
        if self.expected is None:
            output(self.git_argv("push", "--no-follow-tags", "--recurse-submodules=no", self.url, refspec),
                   cwd=self.project, env=self.env, timeout=60)
            return
        try:
            output(self.git_argv("merge-base", "--is-ancestor", self.expected, head), cwd=self.project, env=self.env)
        except GitFailed:
            raise Blocked("the publication head does not descend from the approved plan commit") from None
        lease = f"--force-with-lease=refs/heads/{self.scope.branch}:{self.expected}"
        try:
            output(self.git_argv("push", "--no-follow-tags", "--recurse-submodules=no", lease, self.url, refspec),
                   cwd=self.project, env=self.env, timeout=60)
        except (GitFailed, Blocked, subprocess.TimeoutExpired):
            remote = self.inspect()[0]
            if remote == self.expected:
                raise Blocked("the push failed; the remote is unchanged") from None
            if remote != head:
                raise Blocked("the remote feature branch changed before the push; nothing was overwritten") from None
        if self.inspect()[0] != head:
            raise Blocked("the remote feature branch changed during publication")

    def create(self, head, title, body):
        self.guard("gh", "pr", "create", "--repo", self.repo, "--base", self.scope.main, "--head", self.scope.branch)
        return self._pull(self.api("/pulls", "-f", f"title={title}", "-f", f"body={body}",
                                   "-f", f"base={self.scope.main}", "-f", f"head={self.scope.branch}"))

    def checks(self, number, head):
        if self._pull(self.api(f"/pulls/{number}")).head != head:
            raise Blocked("the pull request head changed")
        evidence = super().checks(number, head)
        rules = self.api(f"/rules/branches/{quote(self.scope.main, safe='')}")
        required = {check["context"] for rule in rules if rule["type"] == "required_status_checks"
                    for check in rule["parameters"]["required_status_checks"]}
        reported = {row["name"] for row in evidence["checks"]} | {row["context"] for row in evidence["statuses"]}
        evidence["missing_required"] = sorted(required - reported)
        return evidence


def template_notes(repo, base, path):
    catalog = repo.catalog(base)
    templates = {name for name in catalog if re.fullmatch(
        r"(?:(?:[.]github|docs)/)?pull_request_template(?:/[^/]+)?[.](?:md|txt)", name, re.I)}
    if templates and path is None:
        raise Blocked("supply completed pull request template sections using --pr-template-notes")
    if path is None:
        return None
    notes = read_regular(path, summary.MAX_BYTES).decode()
    if not local.safe_text(notes) or re.search(
            r"(?im)<!--|<details|(?<![\w.-])@[a-z]|^\s*(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+#", notes):
        raise Blocked("pull request template notes must be safe text without hidden markup, mentions or issue directives")
    return notes


def attended(gate, evidence):
    # JSON string quoting prevents terminal control sequences in diagnostic text.
    print(json.dumps({"gate": gate, "evidence": evidence}, indent=2, ensure_ascii=True), flush=True)
    challenge = f"confirm {secrets.token_hex(5)}"
    return input(f"Type {challenge} to confirm this evidence, or press Enter to stop: ") == challenge


def external_paths(args, names, project, root):
    """Resolve the named path options; each must lie outside the project and the controller state."""
    found = {}
    for name in names:
        value = getattr(args, name)
        if value is not None:
            path = value.resolve(strict=True)
            if path.is_relative_to(project) or path.is_relative_to(root):
                raise Blocked(f"{name} must be provided outside the project and controller state")
            found[name] = path
    return found


def load_scopes(paths):
    if "scopes" not in paths:
        return None
    return json.loads(read_regular(paths["scopes"], local.MAX_CANDIDATE), object_pairs_hook=local.unique)


def native_config_first(native_path, project, root):
    """The native config, with its runner checked: before the approval is read and before any ledger exists. Without
    an administrator-provisioned runner no native run starts (no fallback, no variable replaces it)."""
    config = native_config.load(native_path, project=project, state=root)
    native_config.checked_runner(config, project=project, state=root)
    return config


def native_context(args, config, project, root, record, profile, confirm, phase_eval=False):
    """Refuse an unusable installation or profile before any ledger exists."""
    facts = native_preflight.check(config, project)
    given = external_paths(args, ("scopes", "openspec_package"), project, root)
    scopes = load_scopes(given)
    # The approved plan, its derived scopes and the profile are only known here; the throwaway object reads nothing
    # else from the workers, so the real controller is built later exactly as for the legacy runtime.
    probe = Implementation(SimpleNamespace(repo=Repository(project, profile)), None, record, scopes, TOOLKIT, confirm,
                           package=given.get("openspec_package"), native=facts, phase_eval=phase_eval)
    native_preflight.roles(probe.profile, probe.phases, probe.plan_path, probe.deviations_path, phase_eval=phase_eval)
    return config, facts, scopes


def run(args, *, runtime_factory=OpenCode, remote_factory=GitHub, confirm=attended, native_factory=NativeController):
    project = args.project.resolve(strict=True)
    root = state_root(args.state_dir, project)
    native = getattr(args, "runtime", "legacy") == "native"
    resume = getattr(args, "resume", False)
    native_path = getattr(args, "native_config", None)
    if native:
        if args.sandbox is not None or args.model_config is not None:
            raise Blocked("--sandbox and --model-config belong to the legacy runtime")
        if native_path is None:
            raise Blocked("--runtime native requires --native-config")
    elif native_path is not None or resume:
        raise Blocked("--native-config and --resume need --runtime native")
    phase_eval = getattr(args, "phase_eval", False)
    if phase_eval and not native:
        raise Blocked("--phase-eval needs --runtime native")
    if phase_eval and (args.resume_ci or args.resume_publication):
        raise Blocked("a phase evaluation is never published: --resume-publication and --resume-ci refuse it")
    if os.environ.get("TLD_BOARD_URL") or os.environ.get("TLD_BOARD_TOKEN"):
        raise Blocked("the local controller cannot enforce the configured central board")
    if not 1 <= args.parallelism <= MAX_PARALLEL:
        raise Blocked(f"parallelism must be between 1 and {MAX_PARALLEL}")
    if not re.fullmatch(r"[a-f0-9]{32}", args.approval):
        raise Blocked("invalid approval ID")

    def approved():
        return load_approved(project, root, args.approval, args.branch)

    config = facts = early = None
    if native and not (args.resume_ci or args.resume_publication):
        if not args.title:
            raise Blocked("execution requires --native-config and --title")
        config = native_config_first(native_path, project, root)
        record = approved()
        pre = record["binding"]
        fresh, profile = context(project, args.branch, pre["spec"], pre["sysml"])
        if fresh != {key: pre[key] for key in fresh}:
            raise Blocked("the approved plan no longer matches the trusted default")
        ledger_file = root / f"implement-{args.approval}" / "ledger.json"
        if resume:  # an early refusal, before any prompt; the checks under the ledger lock below stay the authority
            try:
                early_ledger = json.loads(read_regular(ledger_file, LEDGER_READ_LIMIT))  # no link, bounded
            except FileNotFoundError:
                raise Blocked("nothing to resume: no ledger for this approval") from None
            except (OSError, ValueError):  # `Invalid` is a ValueError
                raise Blocked("the execution ledger of this approval cannot be read") from None
            if not isinstance(early_ledger, dict) or early_ledger.get("phase_eval", False) != phase_eval:
                raise Blocked("a resume must use the --phase-eval setting of the run it resumes")
        config, facts, early = native_context(args, config, project, root, record, profile, confirm, phase_eval)
    with Ledger.open(root, args.approval) as ledger:
        if ledger.data.get("phase_eval"):
            if args.resume_ci or args.resume_publication:
                raise Blocked("this run is a phase evaluation: it is never published")
            if not phase_eval:
                raise Blocked("this approval holds a phase evaluation: run it with --phase-eval")
        if args.resume_ci:
            # Once the PR is open, resuming may observe and request review of that
            # immutable head even after the plan expires or default advances.
            if ledger.data.get("state") != "pr_open":
                raise Blocked("CI resume requires a recorded open pull request")
            binding = ledger.data["binding"]
            if (binding["checkout"] != str(project) or binding["branch"] != args.branch
                    or trust.origin_url(str(project)) != binding["repository"]):
                raise Blocked("the checkout and remote must match the publication ledger")
            profile = ledger.data["publication_profile"]
        else:
            record = approved()
            binding = record["binding"]
            fresh, profile = context(project, args.branch, binding["spec"], binding["sysml"])
            if fresh != {key: binding[key] for key in fresh}:
                raise Blocked("the approved plan no longer matches the trusted default")
        scope = Scope(str(project), binding["main"], binding["base"], binding["branch"], frozenset(), profile)
        remote = remote_factory(project, scope)
        expected = binding.get("plan_commit")
        remote.expected = expected
        git = profile["git"]
        reviewers = git.get("codeowners") or ([git["owner_login"]] if git.get("owner_login") else [])
        reviewers = list(dict.fromkeys(reviewers))
        budget = profile.get("ci", {}).get("time_budget_minutes", 60) * 60
        seconds = budget if args.ci_wait is None else min(budget, args.ci_wait)
        if seconds < 0:
            raise Blocked("CI wait must be non-negative")

        def revalidate():
            current = approved()
            if current["binding"] != binding or current["digest"] != ledger.data["approval"]["digest"]:
                raise Blocked("approval changed before remote publication")
            if repo.git("rev-parse", "--verify", f"refs/heads/{args.branch}").decode().strip() != ledger.data["head"]:
                raise Blocked("local feature branch moved before remote publication")

        if args.resume_ci:
            return publish(ledger, remote, reviewers, seconds=seconds)
        repo = Repository(project, profile)
        if args.resume_publication:
            if ledger.data.get("approval", {}).get("digest") != record["digest"] or ledger.data["binding"] != binding:
                raise Blocked("publication ledger does not match the approval")
            return publish(ledger, remote, reviewers, authorize=lambda head, title, body: confirm(
                "publication", {"head": head, "title": title, "body": body}), revalidate=revalidate, seconds=seconds,
                title=ledger.data["publication"].get("title"), body=ledger.data["publication"].get("body"))

        plan_file = record.get("source") == "plan-file"
        if native:
            if not (plan_file or args.scopes):
                raise Blocked("execution requires --scopes, --native-config and --title")
        elif not all((args.sandbox, args.model_config, args.title) if plan_file else
                     (args.scopes, args.sandbox, args.model_config, args.title)):
            raise Blocked("execution requires --sandbox, --model-config and --title" if plan_file else
                          "execution requires --scopes, --sandbox, --model-config and --title")
        if resume:
            if not ledger.data:
                raise Blocked("nothing to resume: no ledger for this approval")
            if ledger.data.get("approval", {}).get("digest") != record["digest"] or ledger.data.get("binding") != binding:
                raise Blocked("the execution ledger does not match the approval")
        elif ledger.data:
            raise Blocked("this approval already has an execution ledger")
        if plan_file and not resume:
            probe = trust._git(str(project), "rev-parse", "--verify", "-q", f"refs/heads/{args.branch}", timeout=30)
            if probe is None or probe.returncode not in (0, 1):
                raise Blocked("the local feature branch could not be checked")
            if probe.returncode == 0:
                raise Blocked("the feature branch exists in this checkout; delete the local branch (it stays on "
                              "origin) and approve again")
        paths = external_paths(args, ("sandbox", "model_config", "scopes", "openspec_package", "pr_template_notes"),
                               project, root)
        scopes = early if native else load_scopes(paths)
        notes = None if phase_eval else template_notes(repo, binding["base"], paths.get("pr_template_notes"))
        # Read-only preflight makes the GitHub identity and destination failures
        # visible before starting workers. All remote writes happen in publish.
        if not phase_eval:  # an evaluation makes no GitHub API call and no remote write (the default branch is still read)
            remote.identity()
            if remote.inspect() != (expected, None):
                raise Blocked("the approved remote branch or PR already exists" if expected is None else
                              "the remote feature branch no longer equals the approved plan commit, or a pull request "
                              "exists")
        if native:
            effective = min(args.parallelism, config.max_parallel)
            with native_factory(repo, config, state=ledger.path.parent, run_id=args.approval, parallelism=effective,
                                feature=binding["branch"]) as workers:
                controller = Implementation(workers, ledger, record, scopes, TOOLKIT, confirm,
                                            package=paths.get("openspec_package"), native=facts,
                                            phase_eval=phase_eval)
                if resume and any(sorted(phase.edits) != ledger.data["phases"].get(phase.id, {}).get("edit")
                                  or sorted(phase.reads) != ledger.data["phases"][phase.id].get("read")
                                  for phase in controller.phases):
                    raise Blocked("the scopes differ from the interrupted run")
                controller.execute(effective, resume=resume)
                if phase_eval:  # it ends `phase_verified`: no pull request body, no publication, no remote call
                    return None
                body = pr_body(controller, notes)
                if resume:
                    # A resume stops at `verified`; publication stays the existing --resume-publication.
                    ledger.data["publication"].update(title=args.title, body=body)
                    ledger.save(publication_profile=profile)
                    return None
        else:
            runtime = runtime_factory(project, paths["model_config"], executable=args.opencode)
            with Controller(repo, runtime, paths["sandbox"], parallelism=args.parallelism) as workers:
                controller = Implementation(workers, ledger, record, scopes, TOOLKIT, confirm,
                                                package=paths.get("openspec_package"))
                controller.execute(args.parallelism)
                body = pr_body(controller, notes)
        ledger.data["publication"].update(title=args.title, body=body)
        ledger.save(publication_profile=profile)
        return publish(ledger, remote, reviewers, title=args.title, body=body, authorize=lambda head, title, body:
                       confirm("publication", {"head": head, "title": title, "body": body}),
                       revalidate=revalidate, seconds=seconds)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--state-dir", required=True, type=Path)
    parser.add_argument("--approval", required=True)
    parser.add_argument("--branch", required=True)
    recovery = parser.add_mutually_exclusive_group()
    recovery.add_argument("--resume-publication", action="store_true")
    recovery.add_argument("--resume-ci", action="store_true")
    recovery.add_argument("--resume", action="store_true")
    parser.add_argument("--runtime", choices=("legacy", "native"), default="legacy")
    parser.add_argument("--phase-eval", action="store_true",
                        help="native only: run one dependency-free phase and its dod commands; never publish")
    parser.add_argument("--native-config", type=Path)
    parser.add_argument("--scopes", type=Path)
    parser.add_argument("--sandbox", type=Path)
    parser.add_argument("--model-config", type=Path)
    parser.add_argument("--openspec-package", type=Path)
    parser.add_argument("--opencode", default="opencode")
    parser.add_argument("--title")
    parser.add_argument("--pr-template-notes", type=Path)
    parser.add_argument("--parallelism", type=int, default=2)
    parser.add_argument("--ci-wait", type=int, metavar="SECONDS")
    args = parser.parse_args(argv)
    try:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise Blocked("implementation requires an attended operator terminal")
        result = run(args)
        if result is None and args.phase_eval:
            print("Phase evaluation ended: the phase and the dod commands passed. Nothing was published, and this "
                  "run cannot be published.")
            return 0
        if result is None:
            print("Run verified. Publish with --resume-publication.")
            return 0
        pull, ci = result
        print(f"Pull request {pull.url}\nCI for {pull.head}: {ci}\nAwaiting human approval.")
        return 0 if ci == "observed_complete" else 1
    except (KeyboardInterrupt, EOFError):
        return 130
    except (ValueError, KeyError, TypeError, RecursionError, OSError, ModelError, PlanError, RolesError,
            subprocess.SubprocessError) as error:
        print(f"tld implement: {json.dumps(str(error))}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
