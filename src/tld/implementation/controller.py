"""Execute an authenticated, operator-scoped plan with the local worker runtime."""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import time
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory

from tld.guard.quick import canonical_path
from tld.implementation import brief, finish, git
from tld.ops import deps_checks
from tld.plan import deviations, local, manifest, phases, scope
from tld.roles import dispatch
from tld.workers import native_config
from tld.workers.local import (FEEDBACK_ALLOWANCE, Job, Kind, MAX_PROMPT_BYTES, MAX_SCOPE, PROMPT_MARGIN, State,
                               encode_prompt)
from tld.workers import process
from tld.workers.repository import Blocked, Change, File, InfrastructureStop, NeedsHuman

MAX_PARALLEL = 8
ATTEMPTS = 2
ATTEMPT_BUDGET = 4
EVAL_ATTEMPTS = 2  # a phase evaluation (plan 150, section 3.8): attempts of its phase in all, a resume included
EVAL_RESUMES = 1
BUDGET_KEYS = ("requests", "seconds", "output_tokens")  # the phase budgets of the native `supervision` key
LABEL = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
START_GATES = ("manual-before", "post-integration commands")
SEEDED_NOTE = ("The earlier attempt ended because the model's context compaction reached its output token limit. "
               "Its checked, uncommitted changes to the files in seeded_files are already in your worktree: continue "
               "from them and do not redo them, but review them and report any deviation or protected change they need, "
               "as for your own work. The list may be cut: run git status for the rest.")


RECOVERY_GATE = "orphan session recovery"


class HumanRequired(NeedsHuman):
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


def result_record(result, native=False):
    record = {"worker": result.events[0].worker_id, "states": [event.state for event in result.events],
              "base": result.job.base, "result": result.commit, "exit": exit_record(result.exit),
              "report": _safe(result.report), "role": result.job.role.name if result.job.role else None}
    if native:
        record.update(session=result.session, worktree=result.workspace, outcome=result.outcome,
                      identity=result.identity, stop=_safe(result.stop))
    return record


def verification_records(evidence):
    return [{"commit": row.commit, "gate": row.gate, "command": row.command, "cwd": row.cwd,
             "exit": exit_record(row.exit)} for row in evidence]


class Implementation:
    def __init__(self, workers, ledger, record, scopes, toolkit, confirm, *, package=None, native=None,
                 phase_eval=False):
        self.native = native
        self.phase_eval = phase_eval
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
        if phase_eval:
            if self.native is None:
                raise Blocked("a phase evaluation needs the native runtime")
            if not self.plan_file:
                raise Blocked("a phase evaluation accepts only a plan-file approval")
            if len(self.phases) != 1 or self.phases[0].deps:
                raise Blocked("a phase evaluation needs a manifest of exactly one phase with no depends_on")
        self.refs = []
        self.briefs = {}
        self.salvaged = {}  # attempt label -> the checked changes of a compaction failure, for the one seeded retry
        if self.native is not None:
            for phase in self.phases:
                if not LABEL.fullmatch(phase.id):
                    raise Blocked(f"native phase id is not label-safe: {phase.id}")
            self._build_briefs()

    def _build_briefs(self):
        """One self-contained brief per phase (plan 150, section 3.4), refused before any ledger when the contract is
        incomplete or a phase prompt cannot hold the brief, the retry feedback allowance and the margin."""
        texts = brief.scenarios(self.candidate["files"])
        fast = list(self.profile["verify"].get("fast", []))
        rows = {row["id"]: row for row in self.data["phases"]}
        for phase in self.phases:
            text = brief.build(self.candidate["plan"], self.data, rows[phase.id], phase.edits,
                               phase.reads - {self.plan_path}, [*fast, *phase.verify], texts)
            if not local.safe_text(text):
                raise Blocked(f"brief: the brief of phase {phase.id} holds unsafe text")
            size = len(encode_prompt(self.base, self._native_task(phase.id, text, ""), phase.edits).encode())
            if size + PROMPT_MARGIN + FEEDBACK_ALLOWANCE > MAX_PROMPT_BYTES:
                raise Blocked(f"brief: the prompt of phase {phase.id} needs {size} bytes plus {PROMPT_MARGIN} and "
                              f"{FEEDBACK_ALLOWANCE} for retry feedback, over the limit of {MAX_PROMPT_BYTES}")
            self.briefs[phase.id] = text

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
        extra = ({} if self.native is None else
                 dict(runtime="native", native=self.native, interrupted=False, orphan_sessions=[], resumes=0,
                      worktrees=[], **({"phase_eval": True} if self.phase_eval else {})))
        if self.native is not None:
            folder = self.ledger.path.parent / "briefs"
            folder.mkdir(mode=0o700, exist_ok=True)
            info = folder.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise Blocked("the brief directory must be a private controller directory")
            for phase_id, text in self.briefs.items():
                data = text.encode("utf-8")
                fd = os.open(folder / f"{phase_id}.md", os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                phases[phase_id]["brief_sha256"] = hashlib.sha256(data).hexdigest()
        self.ledger.save(version=1, state="preparing", approval=approval, binding=self.binding, phases=phases,
                         final=[], preserved_refs=[], publication={}, **extra)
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

    def execute(self, parallelism, *, resume=False):
        if resume:
            plan = self._resume_plan()  # every refusal is raised here and changes nothing
        elif self.native is not None and self.ledger.data:
            raise Blocked("this approval already has an execution ledger")
        try:
            if resume:
                self._resume(parallelism, plan)
            else:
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
                    self._conclude(worktree)
                if (self.ledger.path.parent / "integration").exists():
                    self.ledger.save(preserved_worktree=True)
            # an evaluation never reaches `verified`, `publishing` or `pr_open`: the states publication accepts
            self.ledger.save(state="phase_verified" if self.phase_eval else "verified")
        except (Exception, KeyboardInterrupt) as error:
            fields = {"state": "blocked", "reason": _safe(str(error))}
            if self.native is not None:
                fields["interrupted"] = isinstance(error, KeyboardInterrupt)
            stop = error  # an interrupt or a cleanup error on the way out must not lose a stop: it is its context
            while stop is not None and not isinstance(stop, InfrastructureStop):
                stop = stop.__context__
            if stop is not None:
                fields["infrastructure"] = stop.cause
                if self.native is not None:
                    fields["interrupted"] = False
            self.ledger.save(**fields)
            raise
        finally:
            if self.refs:
                preserved = git.cleanup(self.repo, self.ledger.data["head"], self.refs)
                self.ledger.save(preserved_refs=list(dict.fromkeys([*self.ledger.data["preserved_refs"], *preserved])))

    # -- recovery of an interrupted native run (plan 143, section 3.10) ---------------------------

    def _journal_path(self):
        return self.ledger.path.parent / "native-journal.jsonl"

    def _journal(self, event, **fields):
        native_config.append(self._journal_path(), {"v": 1, "ts": time.time_ns(), "event": event,
                                                    "run": self.record["id"], **fields})

    def _resume_plan(self):
        """Check every entry condition and read the world; nothing is written."""
        data = self.ledger.data
        if self.native is None or data.get("runtime") != "native":
            raise Blocked("resume needs a native run")
        if data.get("phase_eval", False) != self.phase_eval:
            raise Blocked("a resume must use the --phase-eval setting of the run it resumes")
        if self.phase_eval:
            if data.get("state") == "phase_verified":
                raise Blocked("this phase evaluation ended: it is not resumed")
            if data.get("resumes", 0) >= EVAL_RESUMES:
                raise Blocked(f"a phase evaluation allows {EVAL_RESUMES} resume")
            if any(len(row["attempts"]) >= EVAL_ATTEMPTS for row in data["phases"].values()):
                raise Blocked(f"a phase evaluation allows {EVAL_ATTEMPTS} attempts for its phase: they are used")
        gates = [row for row in data.get("human", []) if row["gate"] in START_GATES]
        unstarted = "nothing to resume: the run did not pass its start gates"
        if "anchor" not in data or "head" not in data or any(row["confirmed"] is not True for row in gates):
            raise Blocked(unstarted)
        state = data.get("state")
        if state in ("verified", "pr_open"):
            raise Blocked("this run is complete: use --resume-publication or --resume-ci")
        if (state != "implementing" and not (state == "blocked" and data.get("interrupted") is True)
                or any(row["confirmed"] is not True for row in data.get("human", []))):
            raise Blocked("this run stopped for a human decision: it is not resumed")
        if self.native != data.get("native"):
            raise Blocked("the installation changed since the interrupted run")
        confirmed = set(self.record.get("confirmed_commands", []))
        if any(cmd not in confirmed for cmd in self.after["unknown"]) and not any(
                row["gate"] == "post-integration commands" and row["confirmed"] is True for row in gates):
            raise Blocked(unstarted)
        if sum(1 for entry in data["final"] if entry.get("findings")) >= 2:
            raise Blocked("findings remain after the single scoped final review repair")
        if self._stopped(data):
            raise Blocked("a native turn recorded a stop for a human (a model outside local_models or another "
                          "stop): the run is not resumed")
        inventory = self._inventory()
        ref = self.repo.git("rev-parse", "--verify", self.ref).decode().strip()
        head, moved = data["head"], "the feature ref moved since the interrupted run"
        integrating = [(pid, attempt) for pid, row in data["phases"].items() for attempt in row["attempts"]
                       if attempt["state"] == "integrating"]
        adopt = None
        if integrating:
            if len(integrating) > 1:
                raise Blocked(moved)
            pid, attempt = integrating[0]
            if ref == attempt.get("integration") and self._adoptable(pid, attempt, ref, head):
                adopt = (pid, attempt)
            elif ref != head:
                raise Blocked(moved)
        elif ref != head:
            raise Blocked(moved)
        if any(attempt.get("repair") and attempt["state"] != "integrated"
               and (adopt is None or attempt is not adopt[1])
               for row in data["phases"].values() for attempt in row["attempts"]):
            raise Blocked("an interrupted final repair needs a human decision")
        recovery = self._possibly_active(native_config.read(self._journal_path()))
        if recovery:
            evidence = {"approval": self.record["digest"], "turns": [
                {key: row[key] for key in ("label", "session", "worktree", "outcome", "title")} for row in recovery]}
            if self.confirm(RECOVERY_GATE, evidence) is not True:
                named = "; ".join(f"{row['label']} session {row['session'] or 'unknown'} "
                                  f"worktree {row['worktree'] or 'none'} outcome {row['outcome']}" for row in recovery)
                raise HumanRequired(f"a previous turn may still be active on the OpenCode server ({named}): find it "
                                    "by title, stop or accept it as the guide says, then resume and confirm "
                                    f"{RECOVERY_GATE}")
        return {"inventory": inventory, "adopt": adopt, "recovery": recovery}

    @staticmethod
    def _turns(journal):
        """Every native turn of the journal in order: its key, session, closing outcome (`None` while open)."""
        turns, open_ = [], {}
        for index, record in enumerate(journal):
            key = (record["task"], record["attempt"])
            if record["event"] == "turn.start":
                open_[key] = {"index": index, "label": record["task"], "attempt": record["attempt"],
                              "session": None, "outcome": None, "ended": False}
                turns.append(open_[key])
            elif record["event"] in ("session", "turn.end") and key in open_:
                turn = open_[key]
                turn["session"] = record.get("session") or turn["session"]
                if record["event"] == "turn.end":
                    turn.update(outcome=record.get("outcome"), ended=True)
                    del open_[key]
        return turns

    def _possibly_active(self, journal):
        """Turns that were killed, lost or unconfirmed and are not yet acknowledged by a human."""
        data = self.ledger.data
        acknowledged = set(data.get("acknowledged_turns", ()))
        attempts = {attempt.get("label"): (pid, attempt) for pid, row in data["phases"].items()
                    for attempt in row["attempts"] if attempt.get("label")}
        rows = []
        for turn in self._turns(journal):
            if turn["ended"] and turn["outcome"] not in native_config.POSSIBLY_ACTIVE:
                continue  # a rejected or completed turn had finished: nothing is running
            if turn["index"] in acknowledged:
                continue
            pid, attempt = attempts.get(turn["label"], (None, {}))
            rows.append({"turn": turn["index"], "phase": pid, "attempt": turn["attempt"], "label": turn["label"],
                         "session": turn["session"], "title": attempt.get("title"),
                         "worktree": attempt.get("worktree"), "outcome": turn["outcome"] or "interrupted"})
        return rows

    def _adoptable(self, pid, attempt, integration, head):
        result = attempt.get("result")
        phase = next((p for p in self.phases if p.id == pid), None)
        if phase is None or result is None:
            return False

        def parents(commit):
            return self.repo.git("rev-list", "--parents", "-n", "1", commit).decode().split()[1:]

        if phase.human_gate:
            outer = parents(integration)
            ok = len(outer) == 1 and parents(outer[0]) == [head, result]
        else:
            ok = parents(integration) == [head, result]
        return ok and self.repo.changed(head, integration) == self.repo.changed(attempt["base"], result)

    def _inventory(self):
        """Classify every recorded worktree and list the unrecorded directories. Nothing is touched."""
        journal = native_config.read(self._journal_path())
        listed, current = {}, None
        for line in self.repo.git("worktree", "list", "--porcelain").decode().splitlines():
            if line.startswith("worktree "):
                current = os.path.realpath(line[len("worktree "):])
                listed[current] = None
            elif line.startswith("HEAD ") and current:
                listed[current] = line[len("HEAD "):]
        rows, named = [], set()
        for entry in self.ledger.data["worktrees"]:
            row = dict(entry)
            named.add(os.path.realpath(row["path"]))
            rows.append(row)
            if row.get("inventory") == "unrecorded":
                continue
            events = {record["event"] for record in journal
                      if record["task"] == row["label"] and record["event"] in ("turn.start", "turn.end")}
            if not Path(row["path"]).exists():
                row["inventory"] = "absent"
            elif "turn.start" not in events:
                row["inventory"] = "idle" if listed.get(os.path.realpath(row["path"])) == row["base"] else "partial"
            else:
                row["inventory"] = "ended" if "turn.end" in events else "interrupted"
        root = Path(self.native["worktree_root"]) / self.record["id"]
        if root.is_dir():
            rows.extend({"path": str(child), "inventory": "unrecorded"} for child in sorted(root.iterdir())
                        if os.path.realpath(child) not in named)
        return rows

    def _stopped(self, data):
        """A recorded stop for a human or an infrastructure stop, or a journaled `rejected_capability` turn: a resume never
        discards it."""
        def walk(value):
            if isinstance(value, dict):
                return bool(value.get("stop") or value.get("infrastructure")) or any(walk(item) for item in value.values())
            return isinstance(value, list) and any(walk(item) for item in value)
        # the phase rows, never the mapping itself: its keys are phase ids, and `stop` or `infrastructure` is a valid one
        if walk(list(data.get("phases", {}).values())) or walk(data.get("final", [])):
            return True
        return any(row["event"] == "turn.end" and row.get("outcome") in ("rejected_capability", "capability_violation")
                   or row["event"] == "supervision" and row.get("phase") == "rule" and row.get("outcome") == "capability"
                   or row["event"] == "supervision" and row.get("phase") == "salvage" and row.get("outcome") == "refused"
                   for row in native_config.read(self._journal_path()))

    def _resume(self, parallelism, plan=None):
        plan = plan or self._resume_plan()
        data, approval = self.ledger.data, self.record["id"]
        journal = native_config.read(self._journal_path())
        data["worktrees"] = plan["inventory"]
        adopted = None
        if plan["adopt"]:
            pid, adopted = plan["adopt"]
            adopted.update(state="integrated", adopted_integration=adopted["integration"])
            data["phases"][pid].update(state="integrated", integration=adopted["integration"])
            data["head"] = adopted["integration"]
        data["acknowledged_turns"] = sorted({*data.get("acknowledged_turns", ()),
                                             *(row["turn"] for row in plan["recovery"])})
        if plan["recovery"]:
            data.setdefault("human", []).append(
                {"gate": RECOVERY_GATE, "confirmed": True,
                 "evidence": {"turns": [{key: row[key] for key in ("label", "session", "worktree", "outcome")}
                                        for row in plan["recovery"]]}})
        abandoned = []
        for pid, row in data["phases"].items():
            for attempt in row["attempts"]:
                if attempt["state"] not in ("running", "integrating"):
                    continue
                running = attempt["state"] == "running"
                attempt["state"] = "abandoned"
                label, number = attempt.get("label"), attempt["number"]
                if running:
                    attempt["outcome"] = "abandoned"
                for entry in data["worktrees"]:
                    if entry.get("phase") == pid and entry.get("attempt") == number:
                        entry["state"] = "abandoned"
                session = attempt.get("session") or next(
                    (record["session"] for record in journal if record["event"] == "session"
                     and record["task"] == label and record["attempt"] == number), None)
                if running and label and not any(row["label"] == label for row in data["orphan_sessions"]):
                    data["orphan_sessions"].append({"phase": pid, "attempt": number, "label": label,
                                                    "session": session, "title": attempt.get("title"),
                                                    "reason": "abandoned", "outcome": "abandoned",
                                                    "worktree": attempt.get("worktree")})
                if label:
                    abandoned.append((label, number, session, attempt["base"]))
        for index, record in enumerate(journal):
            if record["event"] != "session" or not record.get("session"):
                continue
            ended = next((later for later in journal[index + 1:]
                          if later["event"] == "turn.end" and later["task"] == record["task"]
                          and later["attempt"] == record["attempt"]), None)
            # a turn that ended rejected or completed left no running session; a killed, lost or unconfirmed one may have
            if (ended is not None and ended.get("outcome") not in native_config.POSSIBLY_ACTIVE) or any(
                    row["session"] == record["session"] for row in data["orphan_sessions"]):
                continue
            data["orphan_sessions"].append({"phase": None, "attempt": record["attempt"], "label": record["task"],
                                            "session": record["session"], "title": None, "reason": "interrupted",
                                            "outcome": ended["outcome"] if ended else "interrupted", "worktree": None})
        for row in plan["recovery"]:  # a gated turn with no session id is still listed, to be found by its title
            if not any(entry["label"] == row["label"] and entry["attempt"] == row["attempt"]
                       for entry in data["orphan_sessions"]):
                data["orphan_sessions"].append({key: row[key] for key in ("phase", "attempt", "label", "session",
                                                                          "title", "outcome", "worktree")}
                                               | {"reason": "interrupted"})
        done = {pid for pid, row in data["phases"].items()
                if row.get("integration") or any(attempt["state"] == "integrated" for attempt in row["attempts"])}
        for pid, row in data["phases"].items():
            if pid not in done:
                row["state"] = "pending"
        final = data["final"]
        if final and not final[-1].get("findings"):
            final[-1]["interrupted"] = True
        reviewed = [entry for entry in final if entry.get("findings")]
        resumes = data["resumes"] = data["resumes"] + 1
        self.verify_allowed = set(self.after["trusted"]) | set(self.after["unknown"])
        self.ledger.save(state="implementing", interrupted=False)
        for label, number, session, base in abandoned:
            self._journal("attempt.abandoned", task=label, attempt=number, role="implement", session=session,
                          phase="resume", outcome="abandoned", revision=base)
        self._journal("resume", task="resume", attempt=resumes, phase="resume")
        for row in data["worktrees"]:
            self._journal("resume", task=row.get("label") or "unrecorded", attempt=row.get("attempt", 0),
                          phase=row["inventory"])
        start, previous = len(reviewed), (reviewed[-1]["findings"] if reviewed else [])
        repair = bool(final) and bool(final[-1].get("findings")) and not any(
            attempt.get("repair") for row in data["phases"].values() for attempt in row["attempts"])
        with git.integration_tree(self.repo, self.ledger.path.parent / f"integration-{resumes}",
                                  data["head"]) as worktree:
            self._implement_phases(worktree, min(parallelism, self.data.get("max_parallel") or 2), done=done)
            if repair:
                self._repair(worktree, final[-1]["findings"])
                start, previous = 1, final[-1]["findings"]
            self._conclude(worktree, start=start, previous=previous)
        if (self.ledger.path.parent / f"integration-{resumes}").exists():
            self.ledger.save(preserved_worktree=True)

    def _baseline(self, phase, base):
        """Native only: run the phase `verify` commands once on the phase base and keep each exit code (plan 150,
        section 3.6). A command that was not reached or did not exit by itself is `unknown`. The result is stored in the
        ledger, so a retry, a repair and a resume use it and never run the commands again. A failure of the verification
        environment or of the runner, a time limit included, stops for a human before any turn."""
        state = self.ledger.data["phases"][phase.id]
        if self.native is None or not phase.verify or "baseline" in state:
            return dict(state.get("baseline", {}).get("exit", {}))
        rows = [dict(row) for row in phase.verify]
        codes = {" ".join(row["run"].split()): "unknown" for row in rows}
        seen = set()
        trusted = [row for row in rows if phases.verify_key(row) in self.verify_allowed]
        if trusted:
            try:
                evidence = self.workers.verify_commands(base, "baseline", trusted)
            except NeedsHuman:
                raise
            except Blocked:  # for example a working directory the phase itself creates: nothing is known
                evidence = ()
            for row, found in zip(trusted, evidence):
                exit = found.exit
                if exit.state == State.COMPLETED:
                    code = 0  # it ended as the plan expects: never a failure on the base
                elif (exit.state == State.FAILED and isinstance(exit.code, int) and exit.code > 0
                      and exit.reason == process.UNSUCCESSFUL):
                    code = exit.code
                else:
                    code = "unknown"
                key = " ".join(row["run"].split())
                # one command text with different results (another cwd) is not known
                codes[key] = "unknown" if key in seen and codes[key] != code else code
                seen.add(key)
        state["baseline"] = {"base": base, "exit": codes}
        self.ledger.save()
        return codes

    def _turn_usage(self, label, ended=False):
        """What one turn used, from its last supervision snapshot: `None` when it is missing or unreadable, or when the
        turn ended and its snapshot is not the one written at the end (a later write failed: the figures are stale)."""
        path = self.ledger.path.parent / "supervision" / f"{label}.json"
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
            with os.fdopen(fd, "rb") as handle:
                if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                    return None
                record = json.loads(handle.read(1024 * 1024).decode("utf-8"))
            own = record["own"]
            if record["label"] != label or record["v"] != 1 or (ended and record["stage"] != "end"):
                return None
            found = {key: own[key] for key in BUDGET_KEYS}
        except (OSError, ValueError, KeyError, TypeError):
            return None
        ok = all(isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 for v in found.values())
        return found if ok else None

    def _budget(self, phase):
        """Native, `enforce` mode with a phase budget (plan 150, section 3.6): what the earlier implementation attempts
        of the phase used, as `Job.used`. The budget is cumulative over every attempt of the phase in this ledger,
        retries, repairs and attempts after a resume included. A phase with nothing left, or a started turn whose
        usage is unknown, stops for a human before any new turn. Anything else gives `()`.

        `record` mode passes nothing (`()`), on purpose: it counts nothing and refuses nothing, so the `usage` and
        would-stop figures of its snapshots cover one turn. The report and its proposed limits read `own`, the turn
        alone, which is the same in both modes, so the calibration sample is not under-reported."""
        found = (self.native or {}).get("supervision") or {}
        caps = {key: found.get(f"phase_max_{key}") for key in BUDGET_KEYS}
        if found.get("mode") != "enforce" or all(cap is None for cap in caps.values()):
            return ()
        rows = native_config.read(self._journal_path())
        started = {row["task"] for row in rows if row["event"] == "turn.start"}
        ended = {row["task"] for row in rows if row["event"] == "turn.end"}
        used = dict.fromkeys(BUDGET_KEYS, 0)
        for attempt in self.ledger.data["phases"][phase.id]["attempts"]:
            label = attempt.get("label")
            if not label or label not in started:
                continue  # no turn started: nothing was used
            turn = self._turn_usage(label, label in ended)
            if turn is None:
                raise NeedsHuman(f"native budget: the usage of {label} is unknown (no readable supervision snapshot "
                                 f"of a started turn): phase {phase.id} needs a human decision")
            for key in BUDGET_KEYS:
                used[key] += turn[key]
        for key, cap in caps.items():
            if cap is not None and used[key] >= cap:
                raise NeedsHuman(f"native budget: phase {phase.id} has no {key.replace('_', ' ')} left "
                                 f"({round(used[key], 3)} of {cap} used by earlier attempts)")
        return tuple(sorted((key, round(value, 3)) for key, value in used.items()))

    def _start(self, phase, task, base, *, repair=False, seed=()):
        state = self.ledger.data["phases"][phase.id]
        if self.phase_eval and len(state["attempts"]) >= EVAL_ATTEMPTS:
            raise Blocked(f"a phase evaluation allows {EVAL_ATTEMPTS} attempts for its phase")
        baseline = self._baseline(phase, base) if phase.edits else {}
        if len(state["attempts"]) >= ATTEMPT_BUDGET:
            raise HumanRequired(f"phase {phase.id} used {ATTEMPT_BUDGET} attempts: a human decision is required")
        used = self._budget(phase) if phase.edits else ()
        attempt = {"base": base, "state": "running", "number": len(state["attempts"]) + 1}
        if repair:
            attempt["repair"] = True
        if seed:
            attempt["seeded"] = sorted(change.path for change in seed)
        state["attempts"].append(attempt)
        state["state"] = "running"
        self.ledger.save()
        handle = None
        if phase.edits:
            self.repo.check_scope(self.repo.catalog(base), phase.edits)
            label = ""
            if self.native is not None:
                approval = self.record["id"]
                label = f"{phase.id}-{attempt['number']}"
                path = str(Path(self.native["worktree_root"]) / approval / label)
                attempt.update(label=label, title=f"tld-{approval}-{label}", worktree=path)
                self.ledger.data["worktrees"].append({"phase": phase.id, "attempt": attempt["number"],
                                                      "label": label, "path": path, "base": base,
                                                      "state": "planned", "inventory": None})
                self.ledger.save()
            job = Job(Kind.IMPLEMENT, base, task, phase.level, phase.edits, phase.reads - phase.edits, label=label,
                      checks=tuple(row["run"] for row in phase.verify) if self.native is not None else (),
                      baseline=tuple(sorted(baseline.items())), used=used, seed=tuple(seed))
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
        native = self.native is not None
        attempt["implementation"] = result_record(result, native)
        if native:
            attempt.update(session=result.session, worktree=result.workspace, outcome=result.outcome,
                           identity=result.identity, settled=result.settled,
                           unexpected=[dict(row) for row in result.unexpected])
            for row in self.ledger.data["worktrees"]:
                if row.get("phase") == phase.id and row.get("attempt") == attempt["number"]:
                    row["state"] = "used"
            if result.outcome in native_config.POSSIBLY_ACTIVE or result.outcome == "capability_violation":
                self.ledger.data["orphan_sessions"].append(
                    {"phase": phase.id, "attempt": attempt["number"], "label": attempt["label"],
                     "session": result.session, "title": attempt["title"], "reason": result.outcome,
                     "outcome": result.outcome, "worktree": result.workspace})
        if result.stop:
            attempt["stop"] = result.stop
        if result.infrastructure:
            attempt["infrastructure"] = result.infrastructure
        if result.salvage:
            self._salvage(phase, attempt, result)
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

    def _salvage(self, phase, attempt, result):
        """The changes of a turn that ended `compaction_failed` (plan 150, section 3.7) go through the check of a completed
        turn's commit: staged by the controller, then `git.validate`. A refusal stops for a human and nothing is kept."""
        base = attempt["base"]
        try:
            staged = self.repo.stage(base, result.salvage, "TLD salvage of an interrupted worker turn")
            git.validate(self.repo, base, staged, phase.edits, parents=(base,))
        except Blocked as error:
            attempt["stop"] = (_safe(f"native salvage: refused, a human decides ({error})")
                               or "native salvage: refused, a human decides")  # never an empty stop
            return
        attempt["salvage"] = sorted(change.path for change in result.salvage)
        self.salvaged[attempt["label"]] = tuple(result.salvage)

    def _seed(self, attempt, base):
        """The salvaged changes of `attempt` for a retry from `base`: only those whose base content is still the content
        they were made from. A path whose base content moved is not seeded; the retry starts it from the new base."""
        changes = self.salvaged.pop(attempt.get("label"), ())
        if not changes:
            return ()
        current = self.repo.files(self.repo.catalog(base), {change.path for change in changes})
        return tuple(change for change in changes if current.get(change.path) == change.before)

    @staticmethod
    def _native_task(phase_id, text, feedback):
        return json.dumps({"phase": phase_id, "brief": text, "feedback": feedback,
                           "instructions": "Work from the brief. Report deviations and any protected change needed."},
                          ensure_ascii=False)

    def _stored_brief(self, phase):
        """The stored brief of the phase, read back and checked against its digest and the rebuilt text: a changed
        stored brief stops the run."""
        path = self.ledger.path.parent / "briefs" / f"{phase.id}.md"
        expected = self.ledger.data["phases"][phase.id].get("brief_sha256")
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
            with os.fdopen(fd, "rb") as handle:
                if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                    raise OSError("not a regular file")
                data = handle.read(MAX_PROMPT_BYTES + 1)
        except OSError:
            data = None
        if (data is None or not expected or hashlib.sha256(data).hexdigest() != expected
                or data != self.briefs[phase.id].encode("utf-8")):
            raise NeedsHuman(f"brief: the stored brief of phase {phase.id} is missing or changed: a human decision "
                             "is required")
        return data.decode("utf-8")

    def _fit(self, phase, feedback):
        """Cut retry feedback until the prompt fits: check output (its tail), then role messages, then the end of the
        failure. The brief is never cut."""
        base = self.ledger.data["head"]

        def fits(value):
            task = self._phase_task(phase, value)
            return len(encode_prompt(base, task, phase.edits).encode()) <= MAX_PROMPT_BYTES

        def checks(value, n):
            rows = []
            for row in value["failed_checks"]:
                exit = dict(row["exit"], **{key: row["exit"][key][-n:] if n else "" for key in ("stdout", "stderr")})
                rows.append({**row, "exit": exit})
            return {**value, "failed_checks": rows}

        def messages(value, n):
            return {**value, "role_messages": [str(row)[:n] for row in value["role_messages"]]}

        def failure(value, n):
            return {**value, "failure": value["failure"][:n]}

        longest = {"failed_checks": lambda v: max([len(row["exit"][k]) for row in v["failed_checks"]
                                                   for k in ("stdout", "stderr")], default=0),
                   "role_messages": lambda v: max([len(str(row)) for row in v["role_messages"]], default=0),
                   "failure": lambda v: len(v["failure"])}
        def seeded(value, n):
            return {**value, "seeded_files": value["seeded_files"][:n]} if "seeded_files" in value else value

        longest["seeded_files"] = lambda v: len(v.get("seeded_files", ()))
        order = (("failed_checks", checks), ("role_messages", messages), ("failure", failure), ("seeded_files", seeded))
        for key, cut in order:
            if fits(feedback):
                return feedback
            low, high = 0, longest[key](feedback)
            while low < high:
                middle = (low + high + 1) // 2
                low, high = (middle, high) if fits(cut(feedback, middle)) else (low, middle - 1)
            feedback = cut(feedback, low)
        if not fits(feedback):
            raise Blocked("brief: the worker prompt exceeds the local byte limit even without retry feedback")
        return feedback

    def _phase_task(self, phase, feedback):
        if self.native is not None:
            return self._native_task(phase.id, self._stored_brief(phase), feedback)
        return json.dumps({"phase": phase.id, "plan": self.plan_path, "brief": phase.brief,
                           "acceptance": phase.acceptance, "feedback": feedback,
                           "instructions": "Follow the approved plan. Report deviations and any protected change needed."},
                          ensure_ascii=False)

    def _implement_phases(self, worktree, capacity, done=None):
        done = set(done or ())
        while len(done) != len(self.phases):
            wave = ready_wave(self.phases, done, capacity)
            if not wave:
                raise Blocked("no dependency-ready phase can be scheduled")
            base = self.ledger.data["head"]
            for phase in wave:  # before any worker of the wave holds a slot
                if phase.edits:
                    self._baseline(phase, base)
                    self._budget(phase)  # a phase with nothing left stops the wave before any turn starts
            running = [(phase, *self._start(phase, self._phase_task(phase, ""), base)) for phase in wave]
            for phase, attempt, handle in running:
                self._collect(phase, attempt, handle)
            for phase, attempt, _ in running:  # a known infrastructure stop raises before any other phase goes on
                if attempt.get("infrastructure"):
                    self._try_phase(worktree, phase, attempt, retry=True)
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
                        "results": [result_record(row, self.native is not None) for row in roles.results]}
        if phase:
            for row in roles.results:
                if row.commit:
                    git.validate(self.repo, commit, row.commit, phase.edits, parents=(commit,))
                    self._retain(phase, entry, row.commit)
                    commit = row.commit
        self.ledger.save()
        if stop := next((row.stop for row in roles.results if row.stop), ""):
            raise NeedsHuman(stop)
        if not roles.passed or roles.commit != commit:
            raise Blocked(f"required roles did not clear {point}")
        if any("protected-change:" in row.report.lower() for row in roles.results):
            raise HumanRequired("role reported a protected change requiring a separate authorized workflow")
        return roles

    def _accept_phase(self, worktree, phase, attempt, *, retirement=True, fix=False):
        head, base = self.ledger.data["head"], attempt["base"]
        if attempt.get("stop"):
            if attempt.get("infrastructure"):
                raise InfrastructureStop(attempt["infrastructure"], attempt["stop"])
            raise NeedsHuman(attempt["stop"])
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
                ended = "failed"
                if isinstance(error, InfrastructureStop):  # no failure of the work
                    ended, attempt["infrastructure"] = "infrastructure", error.cause
                attempt.update(state=ended, failure=reason)
                self.ledger.data["phases"][phase.id]["state"] = ended
                self.ledger.save()
                if (not retry or index + 1 == ATTEMPTS or attempt.get("integration") or
                        isinstance(error, NeedsHuman) or not phase.edits):
                    raise
                if self.phase_eval and len(self.ledger.data["phases"][phase.id]["attempts"]) >= EVAL_ATTEMPTS:
                    raise  # the attempts are used up (a resume counts): the run reason is the error that ended the last one
                feedback = {"failure": reason[:2000],
                            "failed_checks": [row for row in attempt.get("verification", [])
                                              if row["exit"]["state"] != State.COMPLETED][:3],
                            "role_messages": attempt.get("implement_phase", {}).get("messages", ())}
                head = self.ledger.data["head"]
                seed = self._seed(attempt, head) if self.native is not None else ()
                if seed:  # the one seeded retry: the same brief, and a note of the files already in the worktree
                    feedback = {**feedback, "seeded_files": sorted(change.path for change in seed),
                                "seeded_note": SEEDED_NOTE}
                if self.native is not None:
                    feedback = self._fit(phase, feedback)
                attempt, handle = self._start(phase, self._phase_task(phase, feedback), head, seed=seed)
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
                if any(row["state"] == "abandoned" for row in attempts):
                    deviations.do_add(str(log_path), phase.id, "retry",
                                      "Resume: an interrupted attempt was abandoned and the phase ran again.")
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

    def _conclude(self, worktree, **options):
        """What follows the phases: the final review of a plan, or for a phase evaluation only the `dod` commands."""
        if not self.phase_eval:
            return self._finalize(worktree, **options)
        entry = {"commit": self.ledger.data["head"], "verification": []}
        self.ledger.data["evaluation"] = entry
        self.ledger.save()
        self._checks(entry["commit"], "dod", entry["verification"])

    def _finalize(self, worktree, *, start=0, previous=None):
        previous = list(previous or [])
        for iteration in range(start, 2):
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
            entry["review"] = result_record(result, self.native is not None)
            self.ledger.save()
            if result.stop:
                raise NeedsHuman(result.stop)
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

    def _fit_findings(self, phase, findings):
        """The findings of the final review, each `detail` cut to the longest length at which the repair prompt fits;
        refused before any attempt is recorded when it does not fit even with empty details."""
        base = self.ledger.data["head"]

        def cut(n):
            return [{**item, "detail": item["detail"][:n]} for item in findings]

        def fits(value):
            return len(encode_prompt(base, self._phase_task(phase, value), phase.edits).encode()) <= MAX_PROMPT_BYTES

        if fits(findings):
            return findings
        low, high = 0, max(len(item["detail"]) for item in findings)
        while low < high:
            middle = (low + high + 1) // 2
            low, high = (middle, high) if fits(cut(middle)) else (low, middle - 1)
        if not fits(cut(low)):
            raise Blocked("brief: the repair prompt exceeds the local byte limit even without finding details")
        return cut(low)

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
                feedback = self._fit_findings(repair, repairs[phase.id])  # before the attempt is recorded
                attempt, handle = self._start(repair, self._phase_task(repair, feedback),
                                              self.ledger.data["head"], repair=True)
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
