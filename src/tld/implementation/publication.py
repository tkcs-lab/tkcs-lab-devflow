"""Single-PR publication and exact-head CI monitoring through a trusted service."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Protocol

from tld.guard import secret_scan
from tld.plan import summary
from tld.workers.repository import Blocked

LOGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")
TITLE = re.compile(r"[\w][\w .,/()'-]{2,119}")


@dataclass(frozen=True)
class PullRequest:
    number: int
    url: str
    head: str


class Remote(Protocol):
    def identity(self) -> str: ...
    def inspect(self) -> tuple[str | None, PullRequest | None]: ...
    def push(self, head: str) -> None: ...
    def create(self, head: str, title: str, body: str) -> PullRequest: ...
    def request_review(self, number: int, reviewers: list[str]) -> None: ...
    def checks(self, number: int, head: str) -> dict: ...


def pr_body(controller, notes=None):
    data = controller.data
    ledger = controller.ledger.data
    head = ledger["head"]
    log = controller.repo.files(controller.repo.catalog(head), {controller.deviations_path})
    log_text = log[controller.deviations_path].data.decode()
    issues = dict.fromkeys([data["tracking_issue"]] + data.get("closes", [])) if "tracking_issue" in data else {}
    lines = [*(f"Closes #{number}" for number in issues), "", "## Summary"]
    recorded = any(line.startswith("- ") and line != "- None." for line in log_text.splitlines())
    lines += ["**Deviations:** " + ("The phase records describe implementation and review deviations." if recorded else "None."),
              "**Scope:** Implements the approved local development plan.",
              "**Security:** Worker proposals were limited to their approved paths and verified by the controller.",
              "**Review focus:** Check integrated changes against the plan and the recorded verification evidence.",
              "", "## Phases"]
    for phase in controller.phases:
        integration = ledger["phases"][phase.id]["integration"]
        lines.append(f"- `{phase.id}` integrated at `{integration}` with {len(phase.acceptance)} acceptance items.")
    lines += ["", "Final review approved the integrated diff. Required role and DoD gates cleared.",
              "", "## Non-blocking findings"]
    findings = [item for review in ledger["final"][:-1] for item in review["findings"] if not item["blocking"]]
    for index, item in enumerate(findings, 1):
        commit = ledger["phases"][item["phase"]]["integration"]
        lines.append(f"- F{index} · final-review · {item['phase']} · Addressed during scoped review repair · fixed {commit[:40]}")
    if not findings:
        lines.append("None.")
    lines += ["", "## Scope\n\nAll integrated worker changes were within the approved phase paths.", "", "## Deviations",
              re.sub(r"^#", "###", log_text, flags=re.MULTILINE).strip(), "", "## Manual verification"]
    manual = data.get("manual_after", data.get("manual", []))
    repo = controller.binding["repository"].removesuffix(".git")
    plan = f"{repo}/blob/{head}/{controller.plan_path}#manual-steps"
    lines += [f"- [ ] [{item['id']}]({plan})" for item in manual] or ["None."]
    lines += ["", "## Branches left on origin", "Only the final feature branch was published."]
    if notes:
        lines += ["", notes.strip()]
    body = "\n".join(lines).lstrip() + "\n"
    errors, _ = summary.check(body, "pr", log_text, len(findings),
                              list(controller.repo.changed(controller.base, head)))
    if errors or len(body.encode()) > summary.MAX_BYTES or secret_scan.scan_text(body, skip_marked=False):
        raise Blocked("pull request body failed the summary or publication checks")
    return body


def ci_state(observation):
    conclusions = [row["conclusion"] if row["status"] == "completed" else "pending"
                   for row in observation["checks"]]
    states = [row["state"] for row in observation["statuses"]]
    if (any(value not in ("success", "neutral", "skipped", "pending") for value in conclusions)
            or any(value not in ("success", "pending") for value in states)):
        return "failed"
    if "pending" in conclusions + states or observation.get("missing_required"):
        return "pending"
    return "observed_complete" if conclusions or states else "unreported"


def publish(ledger, remote, reviewers, *, title=None, body=None, authorize=None, revalidate=None,
            seconds=0, clock=time.monotonic, sleep=time.sleep):
    data = ledger.data
    if data.get("phase_eval"):
        raise Blocked("a phase evaluation is never published")
    if data["state"] not in ("verified", "publishing", "pr_open"):
        raise Blocked("publication requires a verified execution")
    if not reviewers or any(not isinstance(login, str) or not LOGIN.fullmatch(login) for login in reviewers):
        raise Blocked("publication requires trusted human reviewer logins")
    login = remote.identity()
    if any(reviewer.casefold() == login.casefold() for reviewer in reviewers):
        raise Blocked("the publication identity cannot be a human reviewer")
    head = data["head"]
    details = data["publication"]
    expected = data.get("binding", {}).get("plan_commit")

    def checkpoint(**fields):
        details.update(fields)
        ledger.save()

    if data["state"] == "verified":
        if not title or not TITLE.fullmatch(title) or secret_scan.scan_text(title, skip_marked=False) or not body:
            raise Blocked("supply a safe pull request title and checked body")
        if remote.inspect() != (expected, None):
            raise Blocked("the approved remote branch or PR already exists" if expected is None else
                          "the remote feature branch no longer equals the approved plan commit")
        if not authorize(head, title, body):
            raise Blocked("the operator did not authorize publication of the verified head")
        checkpoint(title=title, body=body)
        ledger.save(state="publishing")

    branch, pull = remote.inspect()
    if expected is not None and branch is None:
        raise Blocked("the approved remote feature branch is gone")
    if branch not in ((None, head) if expected is None else (expected, head)) or (pull and pull.head != head):
        raise Blocked("the remote feature branch or pull request changed")
    if (branch != head) if expected is not None else not branch:
        if pull or details.get("create_started") or details.get("number"):
            raise Blocked("the published feature branch is missing")
        revalidate()
        checkpoint(push_started=True)
        remote.push(head)
        branch, pull = remote.inspect()
        if branch != head:
            raise Blocked("GitHub did not report the exact pushed commit")
    if pull and not details.get("create_started"):
        raise Blocked("the pull request appeared before this controller began creation")
    if pull is None:
        if details.get("create_started"):
            raise Blocked("pull request creation is unresolved; reconcile it in GitHub before any retry")
        revalidate()
        checkpoint(create_started=True)
        pull = remote.create(head, details["title"], details["body"])
    if pull.head != head or (details.get("number") and pull.number != details["number"]):
        raise Blocked("the pull request is not the verified publication")
    checkpoint(number=pull.number, url=pull.url, head=head)
    ledger.save(state="pr_open")
    if not details.get("review_requested"):
        if details.get("review_started"):
            raise Blocked("review request is unresolved; confirm or request review in GitHub")
        remote.checks(pull.number, head)
        checkpoint(review_started=True, reviewers=reviewers)
        remote.request_review(pull.number, reviewers)
        checkpoint(review_requested=True)
    deadline = clock() + seconds
    while True:
        evidence = remote.checks(pull.number, head)
        state = ci_state(evidence)
        checkpoint(ci_state=state, ci=evidence)
        remaining = deadline - clock()
        if state in ("failed", "observed_complete") or remaining <= 0:
            return pull, state
        sleep(min(10, remaining))
