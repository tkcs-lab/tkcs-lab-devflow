"""Execute an authenticated, operator-scoped plan with the local worker runtime."""
from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory

from tld.guard.quick import canonical_path
from tld.implementation import finish, git
from tld.ops import deps_checks
from tld.plan import deviations, local, manifest, phases, scope
from tld.roles import dispatch
from tld.workers.local import Job, Kind, MAX_SCOPE, State
from tld.workers.repository import Blocked, Change, File

MAX_PARALLEL = 8
ATTEMPTS = 2


class HumanRequired(Blocked):
    """Continue only after a human has resolved a policy gate."""


@dataclass(frozen=True)
class Phase:
    id: str
    deps: tuple[str, ...]
    touches: tuple[str, ...]
    edits: frozenset[str]
    reads: frozenset[str]
    brief: str
    acceptance: tuple[str, ...]
    level: str
    human_gate: bool
    retire: bool
    verify: tuple = ()


def overlaps(left, right):
    return left == right or left.startswith(right + "/") or right.startswith(left + "/")


def ready_wave(phases, done, capacity):
    """Select a stable wave with no parent/child path conflicts or read/write hazards."""
    wave = []
    for phase in phases:
        if phase.id in done or not done.issuperset(phase.deps):
            continue
        if any(other.human_gate or phase.human_gate or
               any(overlaps(a, b) for a in phase.edits for b in other.edits | other.reads) or
               any(overlaps(a, b) for a in phase.reads for b in other.edits) for other in wave):
            continue
        wave.append(phase)
        if len(wave) == capacity or phase.human_gate:
            break
    return wave


def _safe(value):
    return value if local.safe_text(value) else ""


def exit_record(exit):
    return {"state": exit.state, "code": exit.code, "reason": _safe(exit.reason),
            "stdout": _safe(exit.stdout.decode(errors="replace"))[-2000:],
            "stderr": _safe(exit.stderr.decode(errors="replace"))[-2000:]}


def result_record(result):
    return {"worker": result.events[0].worker_id, "states": [event.state for event in result.events],
            "base": result.job.base, "result": result.commit, "exit": exit_record(result.exit),
            "report": _safe(result.report), "role": result.job.role.name if result.job.role else None}


def verification_records(evidence):
    return [{"commit": row.commit, "gate": row.gate, "command": row.command, "cwd": row.cwd,
             "exit": exit_record(row.exit)} for row in evidence]


class Implementation:
    def __init__(self, workers, ledger, record, scopes, toolkit, confirm, *, package=None):
        self.workers, self.repo, self.ledger = workers, workers.repo, ledger
        self.record, self.toolkit, self.confirm = record, toolkit, confirm
        self.binding, self.candidate = record["binding"], record["candidate"]
        self.plan_file = record.get("source") == "plan-file"
        self.plan_commit = record["binding"]["plan_commit"] if self.plan_file else None
        self.profile, self.base = self.repo.profile, self.binding["base"]
        if local.digest(self.profile) != self.binding["profile"]:
            raise Blocked("implementation requires the approved trusted profile")
        if self.profile.get("project_steward"):
            raise Blocked("the local controller cannot enforce the configured project steward")
        catalog = self.repo.catalog(self.base)
        self.data, _ = local.validate(self.candidate, self.profile, self.binding, catalog, self.repo.guarded)
        data = self.data
        self.slug, self.branch = data["plan_slug"], data["feature_branch"]
        self.ref = f"refs/heads/{self.branch}"
        self.plan_path = record["plan_path"]
        self.deviations_path = str(Path(self.plan_path).with_name("deviations.md"))
        docs = self.profile["docs"]
        expected_path = f"{docs['plan_dir'].rstrip('/')}/{data.get('tracking_issue', self.slug)}/plan.md"
        if self.plan_path != expected_path:
            raise Blocked("the authenticated plan path is inconsistent with its manifest")
        self.bundle = {**self.candidate["files"], self.plan_path: self.candidate["plan"]}
        self.repo.check_scope(catalog, self.bundle.keys() | {self.deviations_path})
        if (self.bundle.keys() | {self.deviations_path}) & catalog.keys():
            raise Blocked("approved records must use new paths")
        commands = data.get("verify_after_merge", [])
        if any(not local.safe_text(cmd) for cmd in commands):
            raise Blocked("post-integration commands must be nonempty safe text")
        self.after = phases.check_commands(data, self.profile)
        if any(phases.DISPATCH.fullmatch(cmd.strip()) for cmd in data.get("verify_after_merge", [])):
            raise Blocked("per-phase workflow dispatch requires remote intermediate publication")
        if data.get("screenshots_after_merge"):
            raise Blocked("this route cannot collect screenshot evidence after phase integration")
        self.tool = finish.openspec_tool(package, self.profile["spec"]["version"]) if "spec_change" in data else None
        self.verify_allowed = set()
        if self.plan_file:
            scopes = self._plan_file_scopes(scopes, catalog)
        self.phases = self._scopes(scopes)
        self.refs = []

    def _plan_file_scopes(self, given, catalog):
        """A plan-file approval derives its scopes; a scope file is the manual route of a version 1 manifest."""
        if given is not None and manifest.manifest_version(self.data)[0] != 2:
            return given
        try:
            derived = manifest.derive_scopes(self.data, frozenset(catalog), plan_dir=self.profile["docs"]["plan_dir"])
        except ValueError as error:
            raise Blocked(str(error)) from None
        if given is not None and given != derived:
            raise Blocked("the scope file differs from the derived scopes")
        return derived

    def _scopes(self, requested):
        if not isinstance(requested, dict) or set(requested) != {p["id"] for p in self.data["phases"]}:
            raise Blocked("provide literal scopes for each approved phase")
        result = []
        docs = self.profile["docs"]
        lockfiles = deps_checks.entry_globs(self.profile.get("deps", {}).get("lock_freshness", []))
        plan_dir = str(Path(self.plan_path).parent)
        for index, row in enumerate(self.data["phases"]):
            paths = requested[row["id"]]
            if not isinstance(paths, dict) or set(paths) != {"edit", "read"}:
                raise Blocked("a phase scope needs edit and read path lists")
            for entries in paths.values():
                if (not isinstance(entries, list) or not all(isinstance(p, str) and canonical_path(p) for p in entries)
                        or len(entries) != len(set(entries))):
                    raise Blocked("phase paths must be unique canonical literals")
            edits = frozenset(paths["edit"])
            reads = frozenset(paths["read"]) | frozenset(docs.get("must_read", ())) | {self.plan_path}
            if docs.get("index"):
                reads |= {docs["index"]}
            last = index == len(self.data["phases"]) - 1
            retirement = last and ("spec_change" in self.data or "sysml_change" in self.data)
            fenced = [pattern for key, fence in manifest.FENCES.items() if key in self.data
                      for pattern in fence["paths"]]
            if ((not edits and not retirement) or len(edits | reads) > MAX_SCOPE
                    or any(overlaps(path, plan_dir) or any(overlaps(path, artifact) for artifact in self.bundle)
                           or any(manifest.path_matches(path, pattern) for pattern in fenced) for path in edits)
                    or any(deps_checks.is_lockfile(path, lockfiles) for path in edits)
                    or not last and edits & {"AGENTS.md", "CLAUDE.md", docs.get("index"), docs.get("adr_index")}
                    or scope.classify(list(edits), row["touches"], {}, [])["out_of_scope"]):
                raise Blocked(f"invalid or unauthorized literal scope for {row['id']}")
            self.repo.check_scope({}, edits)
            verify = tuple(row.get("verify", ()))
            if not all(local.safe_text(entry["run"]) for entry in verify):
                raise Blocked("unsafe verification command")
            result.append(Phase(row["id"], tuple(row.get("depends_on", [])), tuple(row["touches"]), edits, reads,
                                row["brief"], tuple(row["acceptance"]), row.get("worker_level") or
                                self.profile["models"]["worker"], row.get("human_gate", False), retirement, verify))
        return result

    def initialize(self):
        if self.ledger.data:
            raise Blocked("this approval already has an execution ledger")
        approval = {key: self.record[key] for key in ("id", "digest", "approved_at", "operator_uid")}
        phases = {p.id: {"dependencies": p.deps, "state": "pending", "edit": sorted(p.edits), "read": sorted(p.reads),
                         "attempts": []} for p in self.phases}
        self.ledger.save(version=1, state="preparing", approval=approval, binding=self.binding, phases=phases,
                         final=[], preserved_refs=[], publication={})
        for row in self.data.get("manual_before", []):
            self._confirm("manual-before", {"id": row["id"], "title": row["title"], "done_when": row["done_when"],
                                            "why": row["why"], "approval": approval["digest"]})
        confirmed = set(self.record.get("confirmed_commands", []))
        if unknown := [cmd for cmd in self.after["unknown"] if cmd not in confirmed]:
            self._confirm("post-integration commands", {"commands": unknown, "approval": approval["digest"]})
        # Every unknown command is now confirmed: in the approval record or by the owner at the gate just passed.
        self.verify_allowed = set(self.after["trusted"]) | set(self.after["unknown"])

    def _confirm(self, gate, evidence):
        passed = self.confirm(gate, evidence)
        self.ledger.data.setdefault("human", []).append({"gate": gate, "evidence": evidence, "confirmed": passed})
        self.ledger.save()
        if passed is not True:
            raise HumanRequired(f"operator confirmation is required for {gate}")

    def execute(self, parallelism):
        try:
            self.initialize()
            approved = {path: File(0o644, text.encode()) for path, text in self.bundle.items()}
            plan_blob = self.repo.git("hash-object", "--stdin", data=approved[self.plan_path].data).decode().strip()
            message = f"Start {self.slug}\n\nPlan-Started: {self.slug} {plan_blob}"
            if self.plan_file:
                if (self.repo.changed(self.base, self.plan_commit) != tuple(sorted(approved))
                        or self.repo.files(self.repo.catalog(self.plan_commit), approved.keys()) != approved):
                    raise Blocked("the approved plan commit does not hold the approved bundle")
                anchor = self.repo.stage(self.plan_commit, (), message)
            else:
                anchor = self.repo.stage(self.base, tuple(Change(path, None, blob)
                                                          for path, blob in sorted(approved.items())), message)
            if self.repo.files(self.repo.catalog(anchor), approved.keys()) != approved:
                raise Blocked("materialized Git blobs differ from the approved plan bundle")
            git.create_ref(self.repo, self.ref, anchor)
            self.ledger.save(state="implementing", anchor=anchor, head=anchor)
            with git.integration_tree(self.repo, self.ledger.path.parent / "integration", anchor) as worktree:
                self._implement_phases(worktree, min(parallelism, self.data.get("max_parallel") or 2))
                self._finalize(worktree)
            if (self.ledger.path.parent / "integration").exists():
                self.ledger.save(preserved_worktree=True)
            self.ledger.save(state="verified")
        except (Exception, KeyboardInterrupt) as error:
            self.ledger.save(state="blocked", reason=_safe(str(error)))
            raise
        finally:
            if self.refs:
                preserved = git.cleanup(self.repo, self.ledger.data["head"], self.refs)
                self.ledger.save(preserved_refs=preserved)

    def _start(self, phase, task, base):
        state = self.ledger.data["phases"][phase.id]
        attempt = {"base": base, "state": "running", "number": len(state["attempts"]) + 1}
        state["attempts"].append(attempt)
        state["state"] = "running"
        self.ledger.save()
        handle = None
        if phase.edits:
            self.repo.check_scope(self.repo.catalog(base), phase.edits)
            job = Job(Kind.IMPLEMENT, base, task, phase.level, phase.edits, phase.reads - phase.edits)
            handle = self.workers.start(job)
            attempt["worker"] = handle.events[0].worker_id
            self.ledger.save()
        return attempt, handle

    def _retain(self, phase, attempt, commit):
        ref = attempt.get("ref")
        if not ref:
            suffix = "" if attempt["number"] == 1 else f"-rev{attempt['number'] - 1}"
            ref = f"{self.ref}--{phase.id}{suffix}"
            git.create_ref(self.repo, ref, commit)
            self.refs.append((ref, commit))
        elif commit != attempt["result"]:
            git.advance(self.repo, ref, attempt["result"], commit)
            self.refs[self.refs.index((ref, attempt["result"]))] = (ref, commit)
        attempt.update(ref=ref, result=commit)
        self.ledger.save()

    def _collect(self, phase, attempt, handle):
        if handle is None:
            return
        result = handle.result()
        attempt["implementation"] = result_record(result)
        attempt["deviations"] = [line.partition(":")[2].strip() for line in result.report.splitlines()
                                 if line.startswith("Deviations:") and line.partition(":")[2].strip().lower()
                                 not in ("", "none", "none.")]
        if result.commit:
            try:
                git.validate(self.repo, attempt["base"], result.commit, phase.edits, parents=(attempt["base"],))
            except Blocked as error:
                attempt["rejection"] = _safe(str(error))
            else:
                self._retain(phase, attempt, result.commit)
        self.ledger.save()

    def _phase_task(self, phase, feedback):
        return json.dumps({"phase": phase.id, "plan": self.plan_path, "brief": phase.brief,
                           "acceptance": phase.acceptance, "feedback": feedback,
                           "instructions": "Follow the approved plan. Report deviations and any protected change needed."},
                          ensure_ascii=False)

    def _implement_phases(self, worktree, capacity):
        done = set()
        while len(done) != len(self.phases):
            wave = ready_wave(self.phases, done, capacity)
            if not wave:
                raise Blocked("no dependency-ready phase can be scheduled")
            base = self.ledger.data["head"]
            running = [(phase, *self._start(phase, self._phase_task(phase, ""), base)) for phase in wave]
            for phase, attempt, handle in running:
                self._collect(phase, attempt, handle)
            for phase, attempt, _ in running:
                self._try_phase(worktree, phase, attempt, retry=True)
                done.add(phase.id)

    def _checks(self, commit, gate, sink, commands=None):
        rows = (self.workers.verify(commit, gate) if commands is None else
                self.workers.verify_commands(commit, gate, commands))
        sink.extend(verification_records(rows))
        self.ledger.save()
        if not rows or any(row.exit.state != State.COMPLETED for row in rows):
            raise Blocked(f"{gate} checks failed")

    def _roles(self, point, commit, base, entry, phase=None):
        roles = self.workers.required_roles(self.toolkit / "roles", point, commit, against=base,
                                            scopes=dict.fromkeys(dispatch.EDIT_ROLES, phase.edits) if phase else None,
                                            read_paths=phase.reads - phase.edits if phase else frozenset())
        entry[point] = {"passed": roles.passed, "messages": roles.messages,
                        "results": [result_record(row) for row in roles.results]}
        if phase:
            for row in roles.results:
                if row.commit:
                    git.validate(self.repo, commit, row.commit, phase.edits, parents=(commit,))
                    self._retain(phase, entry, row.commit)
                    commit = row.commit
        self.ledger.save()
        if not roles.passed or roles.commit != commit:
            raise Blocked(f"required roles did not clear {point}")
        if any("protected-change:" in row.report.lower() for row in roles.results):
            raise HumanRequired("role reported a protected change requiring a separate authorized workflow")
        return roles

    def _accept_phase(self, worktree, phase, attempt, *, retirement=True, fix=False):
        head, base = self.ledger.data["head"], attempt["base"]
        if "rejection" in attempt:
            raise Blocked(attempt["rejection"])
        if attempt.get("result") is None and phase.edits:
            raise Blocked(attempt["implementation"]["exit"]["reason"] or "worker did not produce a valid proposal")
        if "protected-change:" in attempt.get("implementation", {}).get("report", "").lower():
            raise HumanRequired("phase reported a protected change requiring a separate authorized workflow")
        proposal = attempt.get("result", base)
        allowed = set(phase.edits)
        if phase.retire and retirement:
            delta = finish.retire(self.workers, proposal, phase, self.data, self.record, self.tool)
            allowed.update(change.path for change in delta)
            proposal = self.repo.stage(proposal, delta, f"Retire approved change for {self.slug}")
            self._retain(phase, attempt, proposal)
        self._checks(proposal, "fast", attempt.setdefault("verification", []))
        checked_proposal = proposal
        roles = self._roles("implement_phase", proposal, base, attempt, phase)
        proposal = roles.commit
        if proposal != checked_proposal:
            self._checks(proposal, "fast", attempt["verification"])
        delta = git.validate(self.repo, base, proposal, allowed)
        trailer = "" if fix else f"\n\nPlan-Phase: {self.slug}/{phase.id}"
        merged = git.integrate(worktree, head, base, proposal, delta, f"Integrate {self.slug} {phase.id}{trailer}")
        expected = git.validate(self.repo, head, merged, allowed, parents=(head, proposal))
        if expected != delta:
            raise Blocked("integration differs from the checked phase delta")
        attempt["integration_candidate"] = merged
        self._checks(merged, "fast", attempt["verification"])
        if commands := self.data.get("verify_after_merge"):
            self._checks(merged, "after-merge", attempt["verification"], commands)
        if phase.verify:
            for row in phase.verify:
                if phases.verify_key(row) not in self.verify_allowed:
                    raise Blocked("verification command was not trusted or confirmed")
            self._checks(merged, "phase-verify", attempt["verification"], [dict(row) for row in phase.verify])
        if phase.human_gate:
            self._confirm("phase approval", {"phase": phase.id, "commit": merged, "base": head,
                                             "paths": sorted(change.path for change in delta),
                                             "result": attempt.get("implementation", {}).get("report", "")})
            tree = self.repo.git("rev-parse", f"{merged}^{{tree}}").decode().strip()
            approved = self.repo.git("commit-tree", tree, "-p", merged, "-m",
                                     f"Approve {self.slug} {phase.id}\n\nPlan-Gate-Approved: {self.slug}/{phase.id}")
            merged = approved.decode().strip()
        attempt.update(state="integrating", integration=merged)
        self.ledger.save()
        git.advance(self.repo, self.ref, head, merged)
        attempt["state"] = "integrated"
        self.ledger.data["phases"][phase.id].update(state="integrated", integration=merged)
        self.ledger.save(head=merged)

    def _try_phase(self, worktree, phase, attempt, *, retry):
        for index in range(ATTEMPTS if retry else 1):
            try:
                self._accept_phase(worktree, phase, attempt, retirement=retry, fix=not retry)
            except Blocked as error:
                reason = _safe(str(error))
                attempt.update(state="failed", failure=reason)
                self.ledger.data["phases"][phase.id]["state"] = "failed"
                self.ledger.save()
                if (not retry or index + 1 == ATTEMPTS or attempt.get("integration") or
                        isinstance(error, HumanRequired) or not phase.edits):
                    raise
                feedback = {"failure": reason[:2000],
                            "failed_checks": [row for row in attempt.get("verification", [])
                                              if row["exit"]["state"] != State.COMPLETED][:3],
                            "role_messages": attempt.get("implement_phase", {}).get("messages", ())}
                attempt, handle = self._start(phase, self._phase_task(phase, feedback), self.ledger.data["head"])
                self._collect(phase, attempt, handle)
            else:
                return

    def _deviations(self):
        with TemporaryDirectory(prefix="tld-deviations-") as directory:
            plan_path, log_path = Path(directory) / "plan.md", Path(directory) / "deviations.md"
            plan_path.write_text(self.candidate["plan"], encoding="utf-8")
            deviations.do_init(str(plan_path), str(log_path))
            for phase in self.phases:
                attempts = self.ledger.data["phases"][phase.id]["attempts"]
                if any(row["state"] == "failed" for row in attempts):
                    deviations.do_add(str(log_path), phase.id, "retry", "A rejected proposal was retried locally.")
                if any(row.get("repair") for row in attempts):
                    deviations.do_add(str(log_path), phase.id, "review", "A bounded final review repair was integrated.")
                if any(row.get("deviations") for row in attempts if row["state"] == "integrated"):
                    deviations.do_add(str(log_path), phase.id, "worker", "The worker reported a deviation for review.")
                elif len(attempts) == 1:
                    deviations.do_add(str(log_path), phase.id, "worker", None)
            for section in (deviations.FINAL, deviations.FINISHING):
                deviations.do_add(str(log_path), section, "final", None)
            if deviations.do_check(str(log_path), str(plan_path), [], True, None):
                raise Blocked("deviations record did not pass the plan check")
            head = self.ledger.data["head"]
            before = self.repo.files(self.repo.catalog(head), {self.deviations_path}).get(self.deviations_path)
            after = File(0o644, log_path.read_bytes())
            if before != after:
                commit = self.repo.stage(head, (Change(self.deviations_path, before, after),), "Record TLD plan deviations")
                git.advance(self.repo, self.ref, head, commit)
                self.ledger.save(head=commit)

    def _finalize(self, worktree):
        previous = []
        for iteration in range(2):
            self._deviations()
            head = self.ledger.data["head"]
            entry = {"commit": head, "verification": []}
            self.ledger.data["final"].append(entry)
            self.ledger.save()
            changed = self.repo.changed(self.base, head)
            catalog = self.repo.catalog(head)
            self.repo.check_scope(catalog, changed)
            if any(deps_checks.is_lockfile(path, []) for path in changed):
                raise Blocked("lockfiles require a separate authorized workflow")
            plan = self.repo.files(catalog, {self.plan_path}).get(self.plan_path)
            if plan != File(0o644, self.candidate["plan"].encode()):
                raise Blocked("the final plan blob differs from the approved plan")
            checks = finish.structural_checks(self.workers, self.base, head, self.data, self.candidate, self.tool)
            entry["structural"] = checks
            self.ledger.save()
            if any(row.get("errors") for row in checks):
                raise Blocked("the docs index failed the final gate")
            self._checks(head, "fast", entry["verification"])
            self._checks(head, "dod", entry["verification"])
            for point in ("implement_final", "dod"):
                self._roles(point, head, self.base, entry)
            worker_deviations = {phase: [note for row in data["attempts"] for note in row.get("deviations", [])
                                         if row["state"] == "integrated"]
                                 for phase, data in self.ledger.data["phases"].items()}
            result = self.workers.execute(finish.review_job(
                self.profile, head, self.base, self.plan_path,
                {"final_checks": self.data.get("final_checks", []), "earlier_findings": previous,
                 "worker_deviations": worker_deviations}, self.toolkit))
            entry["review"] = result_record(result)
            self.ledger.save()
            if result.exit.state != State.COMPLETED:
                raise Blocked("the complete integrated diff did not receive a valid final review")
            findings = finish.review_findings(result.report)
            entry["findings"] = findings
            self.ledger.save()
            if not findings:
                self._dod_attestations(head, entry)
                return
            if iteration:
                raise Blocked("findings remain after the single scoped final review repair")
            self._repair(worktree, findings)
            previous = findings

    def _repair(self, worktree, findings):
        repairs = {}
        for item in findings:
            phase = next((p for p in self.phases if p.id == item["phase"]), None)
            if phase is None or item["path"] not in phase.edits:
                raise Blocked("final finding needs human triage outside the authorized repair paths")
            repairs.setdefault(phase.id, []).append(item)
        for phase in self.phases:
            if phase.id in repairs:
                paths = frozenset(item["path"] for item in repairs[phase.id])
                repair = replace(phase, edits=paths, reads=phase.reads | (phase.edits - paths))
                attempt, handle = self._start(repair, self._phase_task(repair, repairs[phase.id]),
                                              self.ledger.data["head"])
                attempt["repair"] = True
                self._collect(repair, attempt, handle)
                self._try_phase(worktree, repair, attempt, retry=False)

    def _dod_attestations(self, head, entry):
        verify = self.profile["verify"]
        changed = self.repo.changed(self.base, head)
        required = {}
        for point in ("implement_final", "dod"):
            for result in entry[point]["results"]:
                match = next(dispatch.REPORT_LINE.finditer(result["report"]))
                if int(match["b"]) or int(match["nb"]):
                    required[f"{match['agent']}@{point}"] = {"blocking": int(match["b"]),
                                                             "non_blocking": int(match["nb"])}
        if required:
            # A role report is free text and has no mechanically trusted phase/path assignment.
            raise Blocked("required role findings need human disposition before publication")
        conditional = [row["do"] for row in verify.get("dod_conditional", ())
                       if any(manifest.path_matches(path, rule) for path in changed for rule in row["when"])]
        manual = verify.get("dod_manual", [])
        if conditional or manual:
            self._confirm("DoD judgement", {"commit": head, "conditional": conditional, "manual": manual,
                                            "reference": verify.get("dod_doc")})
