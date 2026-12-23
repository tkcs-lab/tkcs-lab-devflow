"""Native OpenCode execution behind the existing Controller interface (plan 143, sections 3.7 and 3.7b).

`NativeController` overrides `_execute` and `_offline` only. Every other call, the pool and the capacity check are
inherited. The process runs as the controller's own user: worktrees and scratch copies are not a sandbox.
"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
import time
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path

from tld.guard import secret_scan
from tld.plan import local as plan
from tld.roles import dispatch
from tld.workers import native_config, opencode_run, process, verify_seed
from tld.workers.local import Controller, Kind, Result
from tld.workers.process import Exit, Limits, State
from tld.workers.repository import Blocked, NeedsHuman, materialize
from tld.workers.worktree import Workspace

INVARIANTS = "native invariants:"


class _Attempt:
    """What one attempt learned, kept outside the try block so the journal and the result can use it."""

    def __init__(self):
        self.path = None
        self.session = None
        self.unexpected = ()
        self.started = False
        self.ended = False
        self.typed = ""
        self.exit = None
        self.report = ""
        self.changes = ()
        self.commit = None
        self.stop = ""
        self.identity = "unverified"
        self.data = None


class NativeController(Controller):
    def __init__(self, repository, config, *, state: Path, run_id: str, parallelism: int, feature: str):
        if type(parallelism) is not int or parallelism < 1:
            raise Blocked("parallelism must be a positive integer")
        self._setup(repository, None, Limits(seconds=config.deadline_seconds, log_bytes=config.output_bytes),
                    min(parallelism, config.max_parallel))
        self.config = config
        self.state = Path(state)
        self.run_id = run_id
        self.journal = self.state / "native-journal.jsonl"
        self.workspace = Workspace(repository, config.worktree_root, run_id, f"refs/heads/{feature}")
        self._titles = None  # seeded once from the journal, then counted in memory

    # -- journal ------------------------------------------------------------------------------

    def _log(self, job, event, **fields):
        role = job.role.name if job.role else None
        label = job.label if job.kind == Kind.IMPLEMENT else None
        task = label or role or job.kind.value
        found = re.search(r"-(\d+)$", job.label) if job.label else None
        record = {"v": 1, "ts": time.time_ns(), "event": event, "run": self.run_id, "task": task,
                  "attempt": int(found[1]) if found else 1, "role": job.kind.value, "session": None,
                  "phase": job.role.point if job.role else job.kind.value, "outcome": None, "revision": job.base}
        record.update(fields)
        native_config.append(self.journal, record)

    def _reserve(self):
        with self._lock:
            if self._titles is None:
                self._titles = sum(1 for row in native_config.read(self.journal) if row["event"] == "turn.start")
            self._titles += 1
            return self._titles

    def _unreserve(self, seq):
        with self._lock:
            if self._titles == seq:
                self._titles -= 1

    @staticmethod
    def _title(run_id, job, seq):
        if job.kind == Kind.IMPLEMENT:
            task = job.label
        elif job.role:
            task = f"{job.role.point}-{job.role.name}"
        else:
            task = job.kind.value
        return f"tld-{run_id}-{task}-{seq}"

    @staticmethod
    def _lenient(stdout):
        """The session of a possibly partial stream: only whole lines count; None when there is none."""
        if not stdout:
            return None
        if not stdout.endswith(b"\n"):
            stdout = stdout[:stdout.rfind(b"\n") + 1]
        try:
            return opencode_run.decode(stdout).session
        except Blocked:
            return None

    # -- execution ----------------------------------------------------------------------------

    def _agent(self, job):
        if job.kind == Kind.IMPLEMENT:
            return self.config.agents["implement"]
        if job.role:
            return f"tld-{job.role.name}"
        return self.config.agents["review"]

    def _work(self, run, job, at):
        config = self.config
        catalog = self.repo.catalog(job.base)
        prompt = self._prompt(job)
        model = config.models[job.level]
        if model not in config.local_models:
            raise Blocked(f"native config: model {model} for level {job.level} is not listed in local_models")
        if job.role and job.role.mode == "edit":
            raise Blocked(f"required role is unavailable in native execution: {job.role.name} in edit mode")
        self.repo.check_scope(catalog, job.paths)
        implement = job.kind == Kind.IMPLEMENT
        selected = (job.paths | job.read_paths) if job.editable else (job.read_paths or None)
        before = self.repo.files(catalog, selected)
        if job.read_paths - before.keys():
            raise Blocked("explicit worker context needs visible regular Git files")
        with ExitStack() as stack:
            if implement:
                if not job.label:
                    raise Blocked("native worktree: an implementation job needs a label")
                try:
                    cwd = at.path = self.workspace.provision(job.label, job.base)
                except (Blocked, OSError, subprocess.SubprocessError):
                    self._log(job, "worktree", outcome="failed")
                    raise
                self._log(job, "worktree", outcome="provisioned", worktree=str(cwd))
                state_before, refs_before = self.workspace.shared_state(cwd), self.workspace.refs()
                done = self._prepare_worktree(run, cwd)
                if done is not None:
                    at.typed = "cancelled"
                    return done
                prompt = f"Run git rev-parse HEAD first and stop if it is not {job.base}.\n" + prompt
            else:
                scratch = stack.enter_context(tempfile.TemporaryDirectory(prefix="tld-worker-"))
                cwd = Path(scratch) / "project"
                materialize(cwd, before)
            seq = self._reserve()
            argv = opencode_run.argv(config, model=model, agent=self._agent(job),
                                     title=self._title(self.run_id, job, seq), prompt=prompt, cwd=str(cwd))
            env = opencode_run.environment(config)

            def started():
                with run.lock:
                    run.record(State.RUNNING)
                self._log(job, "turn.start")
                at.started = True

            try:
                outcome = at.exit = opencode_run.run_turn(config, argv=argv, cwd=cwd, env=env, cancel=run.cancel,
                                                          started=started)
            except OSError as error:
                if at.started:
                    raise
                at.typed = "unavailable"
                return Exit(State.FAILED, reason=str(error))
            finally:
                if not at.started:
                    self._unreserve(seq)
            return self._after(run, job, at, outcome, cwd, env, implement,
                               (state_before, refs_before) if implement else None)

    def _after(self, run, job, at, outcome, cwd, env, implement, snapshots):
        config = self.config
        at.session = self._lenient(outcome.stdout)
        if at.session:
            self._log(job, "session", session=at.session)
            rejected = self._identify(run, at, outcome, cwd, env)
            if rejected is not None:
                return rejected
        if outcome.state == State.CANCELLED:
            at.typed = "cancelled"
            return outcome
        if outcome.state == State.TIMED_OUT:
            at.typed = "stalled" if outcome.reason == "no output for the stall limit" else "timed_out"
            return outcome
        if outcome.state != State.COMPLETED:
            # the client was killed at the output cap: the server may still be running the turn
            at.typed = "output_limit" if outcome.reason == process.OUTPUT_LIMIT else "failed"
            return outcome
        if run.cancel.is_set():
            return outcome
        try:
            decoded = opencode_run.decode(outcome.stdout)
        except opencode_run.SessionMissing as error:
            at.typed = "session_missing"
            return replace(outcome, state=State.FAILED, reason=str(error))
        except Blocked as error:
            at.typed = "session_invalid"
            return replace(outcome, state=State.FAILED, reason=str(error))
        if at.session is None:
            at.session = decoded.session
            self._log(job, "session", session=at.session)
            rejected = self._identify(run, at, outcome, cwd, env)
            if rejected is not None:
                return rejected
        if not decoded.complete:
            # exit 0 with no closing `step_finish`/`stop`: a truncated or unfinished turn is never a proposal
            at.typed = "incomplete"
            return replace(outcome, state=State.FAILED, reason="the turn did not end with a stop step")
        try:
            if at.data is None or at.identity != "verified":
                raise opencode_run.SessionInvalid("the server did not confirm the session")
            opencode_run.confirm(config, decoded.session, cwd=cwd, env=env, data=at.data)
        except (Blocked, subprocess.SubprocessError) as error:
            at.typed = "session_invalid"
            return replace(outcome, state=State.FAILED, reason=str(error))
        report = decoded.text
        if implement:
            at.report = report if plan.safe_text(report) else ""
            self._proposal(job, at, cwd, *snapshots)
            if not at.changes:
                raise Blocked("implementation returned no authorized change")
        else:
            if not plan.safe_text(report):
                raise Blocked("worker returned an empty or unsafe report")
            if job.role:
                dispatch.single_report(report, job.role.name, job.role.point)
            at.report = report
        at.typed = "completed"
        return outcome

    def _identify(self, run, at, outcome, cwd, env):
        """Export the session after the turn and check which model answered (plan 150, section 3.3).

        Identity is `verified` only when the export is this turn's and every assistant message names a local model.
        A foreign model sets `stop`; a finished turn then also ends `rejected_capability` and returns its failed exit.
        An export that is missing or is not this turn's is `unverified` and proves nothing else."""
        try:
            data = opencode_run.export(self.config, at.session, cwd=cwd, env=env, cancel=run.cancel)
        except (Blocked, subprocess.SubprocessError):
            return None
        if not opencode_run.this_turn(data, at.session, cwd):
            return None
        at.data = data
        foreign = opencode_run.foreign_models(data, self.config.local_models)
        if not foreign:
            # an export that shows no assistant message proves nothing: it is never `verified`
            at.identity = "verified" if opencode_run.shows_models(data) else "unverified"
            return None
        at.stop = f"native session: the turn used a model outside local_models ({', '.join(foreign)}; {at.session})"
        if outcome.state == State.COMPLETED and not run.cancel.is_set():
            at.typed = "rejected_capability"
            return replace(outcome, state=State.FAILED, reason=at.stop)
        return None

    def _proposal(self, job, at, path, state_before, refs_before):
        workspace = self.workspace
        try:
            problems = workspace.compare(state_before, workspace.shared_state(path))
            if problems:
                names = ", ".join(row.removeprefix(INVARIANTS).strip() for row in problems)
                raise Blocked(f"{INVARIANTS} {names}")
            evidence = self.state / "evidence" / job.label
            evidence.mkdir(mode=0o700, parents=True, exist_ok=True)
            if evidence.is_symlink() or evidence.parent.is_symlink():
                raise OSError("native evidence: directory is a symlink")
            fd = os.open(evidence / "refs.txt", os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "w") as handle:
                handle.write(workspace.refs_diff(refs_before, workspace.refs()))
            proposal = workspace.proposal(path, job.base, job.paths, evidence=evidence)
        except Blocked as error:
            at.typed = "rejected_invariants" if str(error).startswith(INVARIANTS) else "rejected_scope"
            raise
        at.unexpected = proposal.unexpected
        if proposal.changes:
            at.changes = proposal.changes
            at.commit = self.repo.stage(job.base, proposal.changes, "TLD local worker proposal")

    def _execute(self, run, job):
        outcome, at = Exit(State.FAILED), _Attempt()
        try:
            if not run.cancel.is_set():
                outcome = self._work(run, job, at)
        except NeedsHuman as error:
            outcome = replace(at.exit or outcome, state=State.FAILED, reason=str(error))
            at.stop = str(error)
        except (OSError, ValueError, TypeError, KeyError, dispatch.RolesError, subprocess.SubprocessError) as error:
            outcome = replace(at.exit or outcome, state=State.FAILED, reason=str(error))
        finally:
            try:
                with run.lock:
                    if run.cancel.is_set():
                        outcome = replace(outcome, state=State.CANCELLED, reason="")
                        at.typed = "cancelled"
                if not at.typed:
                    at.typed = "completed" if outcome.state == State.COMPLETED else "failed"
                if at.started and not at.ended:
                    at.ended = True
                    self._log(job, "turn.end", session=at.session, outcome=at.typed)
            except Blocked as error:
                outcome = replace(outcome, state=State.FAILED, reason=str(error))
                at.typed = "failed"
            finally:
                with run.lock:
                    run.record(outcome.state)
                self._release(run)
        report, changes, commit = at.report, at.changes, at.commit
        if outcome.state != State.COMPLETED:
            report, changes, commit = "", (), None
        return Result(job, tuple(run.events), outcome, report, changes, commit, session=at.session,
                      workspace=str(at.path) if at.path else None, unexpected=tuple(at.unexpected),
                      outcome=at.typed, stop=at.stop, identity=at.identity)

    def _offline(self, tree, home, argv, run, extra=None):
        env = {"HOME": str(home), "PATH": str(self.config.verify_path), "LANG": "C.UTF-8", "TMPDIR": str(home),
               "GIT_ALLOW_PROTOCOL": "", "OPENSPEC_TELEMETRY": "0", "CI": "1", **(extra or {})}
        limits = Limits(seconds=self.config.verify_seconds, log_bytes=self.config.output_bytes)
        return process.run(list(argv), tree, env, limits, run.cancel, lambda: None)


    @staticmethod
    def _tail(done, script, output=True):
        """The failure of a preparation script as one printable line; output that may hold a credential is withheld."""
        withheld = "output withheld: it may hold a credential"
        if not output:
            # a worktree preparation never shows script output: only the exit
            code = f"exit {done.code}" if done.code is not None else (done.reason or done.state.value)
            return f"verification environment: {script} failed: {code if plan.safe_text(code) else withheld}"
        raw = done.stderr.decode("utf-8", "replace")
        if len(done.stderr) > 16384 or done.reason == process.OUTPUT_LIMIT or done.state == State.TIMED_OUT:
            # cut by the supervisor or too long to scan: the end may be a fragment of a credential
            tail = done.reason or done.state.value
            if not plan.safe_text(tail):
                tail = withheld
            return f"verification environment: {script} failed: {tail}"
        plain = re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]", "", raw)
        spaced = "".join(c if c.isprintable() or c == "\n" else " " for c in plain)
        joined = "".join(c for c in plain if c.isprintable())
        variants = (raw, spaced, joined, spaced.replace("\n", ""), re.sub(r"\s+", "", joined))
        if any(secret_scan.scan_text(text, skip_marked=False) for text in variants):
            tail = withheld
        else:
            tail = " ".join(spaced.split())[-500:].strip() or done.reason or done.state.value
            if not plan.safe_text(tail):
                tail = withheld
        return f"verification environment: {script} failed: {tail}"

    @staticmethod
    def _seed_env(seed):
        return {"TLD_VERIFY_SEED": str(seed), "TLD_CACHE_DIR": str(seed / "cache"), "PIP_NO_INDEX": "1",
                "PIP_FIND_LINKS": str(seed / "wheels"), "GIT_ALLOW_PROTOCOL": "file"}

    def _prepare_worktree(self, run, tree):
        """With a seed: verify and copy it to a controller directory, then run `bin/prepare-env` in the worktree.

        `prepare-repo` never runs here. A failure raises NeedsHuman; a cancelled preparation returns its exit.
        """
        config = self.config
        if config.verify_seed is None:
            return None
        try:
            return self._prepare_in(run, tree, config)
        except OSError as error:  # cleanup of the seed copy failed: never an automatic retry
            raise NeedsHuman(f"verification environment: prepare-env cleanup failed: {error.strerror or error}") from error

    def _prepare_in(self, run, tree, config):
        with tempfile.TemporaryDirectory(prefix="tld-worktree-seed-") as scratch:
            home = Path(scratch)
            seed = home / "seed"
            try:
                verify_seed.copy(config.verify_seed, seed, config.verify_seed_sha256)
            except NeedsHuman:
                raise
            except (Blocked, OSError, ValueError) as error:
                raise NeedsHuman(f"verify seed: {error}") from error
            try:
                done = self._offline(tree, home, [str(seed / "bin" / "prepare-env")], run, self._seed_env(seed))
            except OSError as error:
                raise NeedsHuman(f"verification environment: prepare-env failed: {error.strerror or error}") from error
            if done.state == State.CANCELLED:
                return done
            if done.state != State.COMPLETED:
                raise NeedsHuman(self._tail(done, "prepare-env", output=False))
        return None

    def _check(self, tree, home, argv, run):
        """With a seed: its own copy, `prepare-repo`, `prepare-env`, then the command. Preparation never counts as a check."""
        config = self.config
        if config.verify_seed is None:
            return self._offline(tree, home, argv, run)
        seed = home / "seed"
        try:
            verify_seed.copy(config.verify_seed, seed, config.verify_seed_sha256)
        except NeedsHuman:
            raise
        except (Blocked, OSError, ValueError) as error:
            raise NeedsHuman(f"verify seed: {error}") from error
        extra = self._seed_env(seed)
        for script in ("prepare-repo", "prepare-env"):
            try:
                done = self._offline(tree, home, [str(seed / "bin" / script)], run, extra)
            except OSError as error:
                raise NeedsHuman(f"verification environment: {script} failed: {error.strerror or error}") from error
            if done.state == State.CANCELLED:
                return done
            if done.state != State.COMPLETED:
                raise NeedsHuman(self._tail(done, script))
        # a preparation script cannot leave the exit marker that `expect_exit` reads
        try:
            (home / "exit-code").unlink(missing_ok=True)
        except OSError as error:
            raise NeedsHuman(f"verification environment: cannot clear the exit marker: {error.strerror or error}") from error
        return self._offline(tree, home, argv, run, extra)
