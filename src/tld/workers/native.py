"""Native OpenCode execution behind the existing Controller interface (plan 143, sections 3.7 and 3.7b).

`NativeController` overrides `_execute` and `_offline` only. Every other call, the pool and the capacity check are
inherited. The OpenCode client runs as the controller's own user: worktrees and scratch copies are not a sandbox.
Every command that runs repository content (verification, the baseline, the seed check and the seed preparation, in a
fresh tree or in a worktree) goes through the administrator-provisioned runner in `worker-verify` mode; the controller
never runs one itself and refuses to start without a runner.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import queue
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, replace
from pathlib import Path

from tld.guard import secret_scan
from tld.plan import local as plan
from tld.roles import dispatch
from tld.workers import native_config, opencode_run, process, progress, verify_seed
from tld.workers.local import Controller, Kind, Result, runner_result, scratch_directory
from tld.workers.process import Exit, Limits, State
from tld.workers.repository import Blocked, InfrastructureStop, NeedsHuman, read_snapshot
from tld.workers.worktree import Workspace, linked_parent

INVARIANTS = "native invariants:"
SETTLE_SECONDS = 30  # how long an ended turn may take to show itself finished in the server's export
SETTLE_INTERVAL = 2
# the typed outcomes of a started implementation turn that did not end `completed`: each must settle before any retry
SETTLE_OUTCOMES = ("failed", "timed_out", "stalled", "cancelled", "output_limit", "incomplete", "session_missing",
                   "session_invalid", "compaction_failed", "no_progress", "limit_exceeded", "capability_violation")
# a cause that is not itself a doubt about the server becomes `unsettled`; the others already say it
UNSETTLED_CAUSES = ("no_progress", "limit_exceeded", "capability_violation", "compaction_failed")
FOREIGN_STOP = "native session: the turn used a model outside local_models ({models}; {session})"
FOREIGN_MARK = "outside local_models"
SALVAGE_MESSAGE = "output token limit"  # only this compaction failure is recovered from (plan 150, section 3.7)
SNAPSHOT_SECONDS = 30  # the monitor writes its evidence at turn start, this often while the turn runs, and at its end
DIGEST_BYTES = 8 * 1024 * 1024  # a larger edit-path file is digested by size and time only
SNAPSHOTS = ".snapshots"  # under worktree_root: role and review snapshots the server can read (random names only)
NOTES = 64  # operator lines waiting for the writer thread; more are dropped and counted
NOTE_DRAIN_SECONDS = 2  # how long shutdown waits for queued operator lines, never for a blocked consumer
REVIEW_CHANGED = "native review: the snapshot changed during the turn"
EXPORT_UNREADABLE = {"tool": "unknown", "why": "the capability check could not read the export"}


def _checkpoint_key(row):
    """The one name of a checkpoint row: `name:reason` when it has a reason, else `name`."""
    return f"{row['name']}:{row['reason']}" if row.get("reason") else row["name"]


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
        self.infrastructure = ""
        self.identity = "unverified"
        self.data = None
        self.monitor = None  # the progress monitor of an implementation turn
        self.watch_stop = ""  # `capability_violation` once the monitor asked for the turn to end
        self.watch_errors = []
        self.announced = set()  # checkpoints already in the journal and told to the operator
        self.snapshot_at = 0.0
        self.snapshot_failed = False
        self.provisional = ""  # the violation text `stop` got at detection, before the session was known
        self.logged = False  # the capability rule is already in the journal
        self.settled = True  # the server showed the turn finished (an implementation turn that ended abnormally is checked)
        self.cause = ""  # the typed outcome an `unsettled` turn had before it was not shown finished
        self.compaction = None  # the message of a `compaction.failed` error event of the stream
        self.snapshots = None  # shared Git state and refs of the worktree before the turn (an implementation turn)
        self.salvage = ()  # the checked changes of a settled `compaction_failed` turn
        self.snapshot_files = None  # the files of a role or review snapshot as materialized, to detect a change
        self.snapshot_stamps = None  # their inodes and change times
        self.found = None  # a violation the export showed in a turn without a monitor (a role or review turn)


class NativeController(Controller):
    # the clock and the wait of the settlement poll; a test replaces them so that nothing waits
    _settle_clock = staticmethod(time.monotonic)
    _settle_sleep = staticmethod(lambda cancel, seconds: cancel.wait(seconds))

    def __init__(self, repository, config, *, state: Path, run_id: str, parallelism: int, feature: str):
        if type(parallelism) is not int or parallelism < 1:
            raise Blocked("parallelism must be a positive integer")
        self.runner = native_config.checked_runner(config, project=repository.project, state=Path(state))
        self._setup(repository, None, Limits(seconds=config.deadline_seconds, log_bytes=config.output_bytes),
                    min(parallelism, config.max_parallel))
        self.config = config
        self.state = Path(state)
        self.run_id = run_id
        self.journal = self.state / "native-journal.jsonl"
        self.workspace = Workspace(repository, config.worktree_root, run_id, f"refs/heads/{feature}")
        self._titles = None  # seeded once from the journal, then counted in memory
        self._clock = time.monotonic
        self._notes = queue.Queue(maxsize=NOTES)  # operator lines: written by one thread, never under a lock
        self._writer = None
        self.dropped_notes = 0

    def __exit__(self, *exc):
        try:
            return super().__exit__(*exc)
        finally:
            # queued operator lines get a short chance to reach stderr; a blocked consumer never holds up shutdown
            until = time.monotonic() + NOTE_DRAIN_SECONDS
            while self._notes.unfinished_tasks and time.monotonic() < until:
                time.sleep(0.01)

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

    # -- supervision (plan 150, section 3.6) --------------------------------------------------

    @staticmethod
    def _digest(cwd, paths):
        """A function returning one digest of the edit paths as they are now. A link is never followed: its target
        text is digested, so swapping a file for a link and back is two changes. A link in a parent directory is digested as a marker."""
        paths = sorted(paths)

        def digest():
            result = hashlib.sha256()
            for relative in paths:
                path = os.path.join(cwd, relative)
                result.update(relative.encode("utf-8", "surrogateescape") + b"\0")
                try:
                    linked = linked_parent(cwd, relative)
                except OSError:
                    linked = False
                if linked:  # a link in the way: never read through it
                    result.update(b"p")
                    continue
                try:
                    info = os.lstat(path)
                except FileNotFoundError:
                    result.update(b"-")
                    continue
                if stat.S_ISLNK(info.st_mode):
                    result.update(b"l" + os.readlink(path).encode("utf-8", "surrogateescape"))
                elif stat.S_ISREG(info.st_mode) and info.st_size <= DIGEST_BYTES:
                    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
                    with os.fdopen(fd, "rb") as handle:
                        result.update(b"f" + hashlib.sha256(handle.read(DIGEST_BYTES + 1)).digest())
                elif stat.S_ISREG(info.st_mode):
                    result.update(f"b{info.st_size}:{info.st_mtime_ns}".encode())
                else:
                    result.update(b"o" + str(stat.S_IFMT(info.st_mode)).encode())
            return result.hexdigest()

        return digest

    def _limits(self):
        """The limits of the turn's monitor, in the configured mode: `record` only records what would have stopped."""
        return self.config.supervision or progress.Limits()

    def _deadline(self, job):
        """The turn deadline: in `enforce` mode with a time budget, no more than the time the phase has left."""
        limits, seconds = self.config.supervision, self.config.deadline_seconds
        if job.kind != Kind.IMPLEMENT or limits is None or not limits.enforce or limits.phase_max_seconds is None:
            return seconds
        left = limits.phase_max_seconds - dict(job.used).get("seconds", 0)
        return max(1, min(seconds, math.ceil(left)))

    def _monitor(self, job, cwd, notify=None):
        return progress.Monitor(self._limits(), cwd=cwd, edit_paths=job.paths, read_paths=job.read_paths,
                                checks=job.checks, baseline=dict(job.baseline), digest=self._digest(cwd, job.paths),
                                clock=self._clock, used=dict(job.used), notify=notify)

    def _announce(self, job, at, row):
        """A checkpoint fired: write its `supervision` event at once and tell the operator on stderr, one line with
        counts only. It never stops the turn and never repeats at turn end. A checkpoint judged at turn end (compactions)
        says so."""
        name = row["name"]
        key = _checkpoint_key(row)
        if key in at.announced:
            return
        try:
            self._log(job, "supervision", session=at.session, phase="checkpoint", outcome=name)
            at.announced.add(key)  # only a checkpoint that is in the journal is done: turn end writes the others
        except Blocked:
            pass  # the turn.end record that follows reports a journal that cannot be written
        seconds, requests = row.get("seconds"), row.get("requests")
        measures = row.get("measures") or {}
        text = (f"tld: native checkpoint {key} of {job.label}: {requests} requests, {seconds} s, "
                f"{row.get('compactions')} compactions, discovery {measures.get('discovery')}, "
                f"modification {measures.get('modification')}, verified {measures.get('verified')}"
                f"{', unverified' if row.get('unverified') else ''}; "
                f"{'judged at turn end, the turn has ended' if row.get('turn_ended') else 'the turn goes on'}")
        self._note(text)

    def _note(self, text):
        """Hand one operator line to the writer thread. Never blocks: this runs in the supervision callback of a turn,
        so a stderr consumer that stops reading cannot hold up the turn, a cancel or shutdown. A full queue drops it."""
        with self._lock:
            if self._writer is None:
                self._writer = threading.Thread(target=self._write_notes, name="tld-native-notes", daemon=True)
                self._writer.start()
        try:
            self._notes.put_nowait(text)
        except queue.Full:
            self.dropped_notes += 1

    def _write_notes(self):
        """The one writer of operator lines: whole lines, one at a time, so parallel jobs never mix them."""
        while True:
            text = self._notes.get()
            try:
                sys.stderr.write(text + "\n")
                sys.stderr.flush()
            except Exception:  # noqa: BLE001 - an operator line never costs a turn
                pass
            finally:
                self._notes.task_done()

    def _snapshot(self, job, at, stage):
        """Write `<state>/supervision/<label>.json`. Observation never ends a turn: a failure is remembered only."""
        if at.monitor is None:
            return
        try:
            report = at.monitor.report()
            used = dict(job.used)
            # what this turn alone used: a later attempt of the phase adds it to its own `used`
            own = {key: round(report["usage"][key] - used.get(key, 0), 3)
                   for key in ("requests", "seconds", "output_tokens")}
            record = {**report, "own": own, "used": used, "v": 1, "run": self.run_id, "label": job.label, "stage": stage,
                      "session": at.session, "identity": at.identity, "outcome": at.typed, "turn_stop": at.stop,
                      "settled": at.settled, "cause": at.cause,
                      "configured_mode": (self.config.supervision or progress.Limits()).mode,
                      "watch_errors": list(at.watch_errors)}
            directory = self.state / "supervision"
            directory.mkdir(mode=0o700, exist_ok=True)
            if directory.is_symlink():
                raise OSError("native supervision: directory is a symlink")
            temporary = directory / f".{job.label}.tmp"
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "w") as handle:
                json.dump(record, handle, sort_keys=True, ensure_ascii=True)
            os.replace(temporary, directory / f"{job.label}.json")
            at.snapshot_failed = False
        except Exception:
            at.snapshot_failed = True

    def _watcher(self, job, at):
        """The `watch` of `process.run`: feed the monitor; a stop it answers ends the turn (only a capability
        violation does in `record` mode).

        An exception from the monitor is recorded and ends nothing."""
        monitor = at.monitor
        at.snapshot_at = self._clock()

        def watch(chunk):
            try:
                stop = monitor.feed(chunk)
                if self._clock() - at.snapshot_at >= SNAPSHOT_SECONDS:
                    at.snapshot_at = self._clock()
                    self._snapshot(job, at, "running")
            except Exception as error:
                if len(at.watch_errors) < 5:
                    at.watch_errors.append(f"{type(error).__name__}: {str(error)[:200]}")
                return ""
            if stop and stop != progress.CAPABILITY_VIOLATION and monitor.report()["violation"]:
                stop = progress.CAPABILITY_VIOLATION  # a forbidden action seen in the same chunk is the cause that counts
            if stop == progress.CAPABILITY_VIOLATION:
                if at.watch_stop != stop:
                    at.watch_stop = stop
                    if not at.stop:  # durable at once: a cancel or a crash after this point cannot lose it
                        at.stop = at.provisional = self._violation_text(at)
                    try:
                        self._log(job, "supervision", session=at.session, phase="rule", outcome="capability")
                        at.logged = True
                    except Blocked:
                        pass
                return stop
            if stop:  # a rule of `enforce` mode: the turn ends and is typed by the rule
                at.watch_stop = at.watch_stop or stop
                return stop
            return ""

        return watch

    def _supervised(self, job, at):
        """The end of an implementation turn: the last snapshot and the journal event of each rule or checkpoint."""
        if at.monitor is None or not at.started:
            return
        try:  # compactions are counted from the export of this turn; no export read means `unknown`
            at.monitor.set_compactions(opencode_run.compactions(at.data))
        except Exception as error:
            if len(at.watch_errors) < 5:
                at.watch_errors.append(f"{type(error).__name__}: {str(error)[:200]}")
        self._snapshot(job, at, "end")
        try:
            report = at.monitor.report()
        except Exception:
            return
        fired = [("rule", row["rule"]) for row in report["fired"] if not (at.logged and row["rule"] == "capability")]
        fired += [("checkpoint", row["name"]) for row in report["checkpoints"]
                  if _checkpoint_key(row) not in at.announced]
        if at.watch_errors or at.snapshot_failed:
            fired.append(("observer", "observer_failed"))
        for kind, name in fired:
            try:
                self._log(job, "supervision", session=at.session, phase=kind, outcome=name)
            except Blocked:
                return  # the turn.end record that follows reports a journal that cannot be written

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
                at.snapshots = (state_before, refs_before)
                done = self._prepare_worktree(run, cwd)
                if done is not None:
                    at.typed = "cancelled"
                    return done
                if job.seed:  # the changes of the attempt that ended in a compaction failure, before the worker starts
                    seeded = self.workspace.seed(cwd, job.base, job.seed)
                    if len(seeded) != len(job.seed):  # the controller chose the seed from the same base: a race is a stop
                        raise NeedsHuman("native seed: the base content of a seeded path changed")
                    self._log(job, "worktree", outcome="seeded", worktree=str(cwd))
                prompt = f"Run git rev-parse HEAD first and stop if it is not {job.base}.\n" + prompt
            else:
                # the server sees only the shared workspace: the snapshot lives under the worktree root, holding the
                # committed files of the revision and nothing of the controller (plan 150, fix round 7)
                cwd = stack.enter_context(self._review_snapshot(before))
                at.snapshot_files, at.snapshot_stamps = before, self._stamps(cwd)
            watch = None
            if implement:
                at.monitor = self._monitor(job, cwd, notify=lambda row: self._announce(job, at, row))
                watch = self._watcher(job, at)
            seq = self._reserve()
            argv = opencode_run.argv(config, model=model, agent=self._agent(job),
                                     title=self._title(self.run_id, job, seq), prompt=prompt, cwd=str(cwd))
            env = opencode_run.client_environment(config)  # the server password, for the OpenCode client only

            def started():
                with run.lock:
                    run.record(State.RUNNING)
                at.started = True  # before the journal write: a turn whose record failed is still a started turn
                self._log(job, "turn.start")
                self._snapshot(job, at, "start")

            try:
                outcome = at.exit = process.run(argv, cwd, env, Limits(seconds=self._deadline(job),
                                                                       log_bytes=config.output_bytes),
                                                run.cancel, started, stall=config.stall_seconds, watch=watch)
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

    @contextmanager
    def _review_snapshot(self, files):
        """`<worktree_root>/.snapshots/<random>/project` holding `files`, for one role or review turn; removed after it.

        The OpenCode server, in its own container, sees only the shared workspace, so a snapshot in the controller's
        temporary directory would not exist for it. The server can write that tree (same user id), so every directory
        is created and entered by descriptor with `O_NOFOLLOW` and every file with `O_EXCL`: a directory swapped for a
        link is refused, never followed into the controller's filesystem. The name is random only."""
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        root = Path(self.config.worktree_root)
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        unsafe = Blocked("native review: unsafe snapshot directory")
        name = secrets.token_hex(16)
        fds = []
        try:
            fds.append(os.open(root, flags))
            for part in (SNAPSHOTS, name, "project"):
                try:
                    os.mkdir(part, 0o700, dir_fd=fds[-1])
                except FileExistsError:
                    if part != SNAPSHOTS:
                        raise unsafe from None
                try:
                    fds.append(os.open(part, flags, dir_fd=fds[-1]))
                except OSError:
                    raise unsafe from None
                info = os.fstat(fds[-1])
                if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
                    raise unsafe
            directory = root / SNAPSHOTS / name
            try:
                for path, file in files.items():
                    self._put_file(fds[-1], path, file)
                yield directory / "project"
            finally:
                self._remove(fds[1], name)
        finally:
            for fd in fds:
                os.close(fd)

    @staticmethod
    def _put_file(top, path, file):
        """Write one snapshot file below the directory descriptor `top`, never following a link."""
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        parts = Path(path).parts
        fd = os.dup(top)
        try:
            for part in parts[:-1]:
                try:
                    os.mkdir(part, 0o755, dir_fd=fd)
                except FileExistsError:
                    pass
                try:
                    inner = os.open(part, flags, dir_fd=fd)
                except OSError:
                    raise Blocked("native review: unsafe snapshot directory") from None
                os.close(fd)
                fd = inner
            out = os.open(parts[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600,
                          dir_fd=fd)
            with os.fdopen(out, "wb") as stream:
                stream.write(file.data)
                os.fchmod(stream.fileno(), file.mode)
        finally:
            os.close(fd)

    @staticmethod
    def _remove(parent, name):
        """Remove the snapshot `name` below the descriptor `parent`. Directories the server made unwritable are opened
        up by descriptor (never a path that could be a link), then `shutil.rmtree` removes it without following links;
        a snapshot that cannot be removed fails the turn."""
        for _root, _dirs, _files, fd in os.fwalk(name, dir_fd=parent, follow_symlinks=False):
            try:
                os.fchmod(fd, 0o700)
            except OSError:
                pass
        shutil.rmtree(name, dir_fd=parent)

    @staticmethod
    def _stamps(cwd):
        """Inode and change time of every entry of a snapshot: a file rewritten and restored during the turn changes
        its change time, which the same user cannot set back."""
        stamps = {}
        for here, dirs, files in os.walk(cwd):
            for entry in (*dirs, *files):
                info = os.lstat(os.path.join(here, entry))
                stamps[os.path.relpath(os.path.join(here, entry), cwd)] = (info.st_ino, info.st_ctime_ns, info.st_mode)
        return stamps

    def _after(self, run, job, at, outcome, cwd, env, implement, snapshots):
        config = self.config
        at.session = self._lenient(outcome.stdout)
        if at.session:
            self._log(job, "session", session=at.session)
            rejected = self._identify(run, at, outcome, cwd, env, job)
            if rejected is not None:
                return rejected
        if at.watch_stop == progress.CAPABILITY_VIOLATION:
            return self._violation(at, outcome, run.cancel.is_set())
        if at.watch_stop:
            return self._rule_stop(at, outcome, run.cancel.is_set())
        if outcome.state == State.CANCELLED:
            at.typed = "cancelled"
            return outcome
        if outcome.state == State.TIMED_OUT:
            at.typed = "stalled" if outcome.reason == "no output for the stall limit" else "timed_out"
            return outcome
        if outcome.state != State.COMPLETED:
            # the client was killed at the output cap: the server may still be running the turn
            at.typed = "output_limit" if outcome.reason == process.OUTPUT_LIMIT else "failed"
            message = opencode_run.compaction_error(outcome.stdout) if at.typed == "failed" else None
            if message is not None:  # the turn ended on a compaction error: settlement decides what may follow
                at.compaction, at.typed = message, "compaction_failed"
                shown = message if plan.safe_text(message) else "message withheld"  # scan before any cut
                return replace(outcome, reason=f"native session: compaction failed ({shown[:200]})")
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
            rejected = self._identify(run, at, outcome, cwd, env, job)
            if rejected is not None:
                return rejected
            if at.watch_stop == progress.CAPABILITY_VIOLATION:  # found in the export of a late-named session
                return self._violation(at, outcome, run.cancel.is_set())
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
            try:
                unchanged = read_snapshot(cwd) == at.snapshot_files and self._stamps(cwd) == at.snapshot_stamps
            except (Blocked, OSError):
                unchanged = False
            if not unchanged:  # the server can write the shared snapshot: a changed one proves nothing it read
                raise Blocked(REVIEW_CHANGED)
            if not plan.safe_text(report):
                raise Blocked("worker returned an empty or unsafe report")
            if job.role:
                dispatch.single_report(report, job.role.name, job.role.point)
            at.report = report
        at.typed = "completed"
        return outcome

    @staticmethod
    def _violation_text(at):
        found = (at.monitor.report()["violation"] or {}) if at.monitor else (getattr(at, "found", None) or {})
        return (f"native session: the turn completed a forbidden action ({found.get('tool', 'unknown')}: "
                f"{found.get('why', 'capability violation')}; {at.session or 'unknown session'}); "
                "the server may still be running the turn")

    def _violation_stop(self, at):
        """The violation text in `stop`: the provisional text written at detection is completed in place, and any other
        stop (a foreign model) stays and is joined, never replaced."""
        text = self._violation_text(at)
        if at.provisional and at.provisional in at.stop:
            at.stop = at.stop.replace(at.provisional, text, 1)
        elif not at.stop:
            at.stop = text
        elif "forbidden action" not in at.stop:
            at.stop = f"{at.stop}; {text}"
        at.provisional = ""

    def _violation(self, at, outcome, cancelled=False):
        """A completed forbidden tool or a write outside the worktree always stops for a human, in every mode. It is
        contained whatever else ended the turn: a cancel keeps the exit `cancelled`, never the outcome."""
        self._violation_stop(at)
        at.typed = progress.CAPABILITY_VIOLATION
        if cancelled:
            return outcome
        return replace(outcome, state=State.FAILED, reason=at.stop)

    def _rule_stop(self, at, outcome, cancelled=False):
        """A rule of `enforce` mode ended the turn: its typed outcome, never a proposal. Settlement decides whether the
        server still runs it, and so whether one retry may follow (a budget that ran out stops the next start)."""
        if cancelled:
            return outcome
        at.typed = at.watch_stop
        rule = (at.monitor.report()["stop_rule"] if at.monitor else "") or at.typed
        return replace(outcome, state=State.FAILED, reason=f"native supervision: rule {rule} stopped the turn ({at.typed})")

    def _identify(self, run, at, outcome, cwd, env, job):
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
        if self._export_violation(job, at, data, cwd):
            at.watch_stop = progress.CAPABILITY_VIOLATION  # the stdout of a stopped or killed turn is never read to its end
        foreign = opencode_run.foreign_models(data, self.config.local_models)
        if not foreign:
            # an export that shows no assistant message proves nothing: it is never `verified`
            at.identity = "verified" if opencode_run.shows_models(data) else "unverified"
            return None
        text = FOREIGN_STOP.format(models=", ".join(foreign), session=at.session)
        if FOREIGN_MARK not in at.stop:  # a violation already in `stop` stays: both are kept
            at.stop = f"{at.stop}; {text}" if at.stop else text
        if at.watch_stop == progress.CAPABILITY_VIOLATION:
            return None  # `_after` types the turn `capability_violation`, the stronger finding
        if outcome.state == State.COMPLETED and not run.cancel.is_set():
            at.typed = "rejected_capability"
            return replace(outcome, state=State.FAILED, reason=at.stop)
        try:  # the turn ends some other way: the stop must outlive a crash before the ledger holds it (`_stopped`)
            self._log(job, "supervision", session=at.session, phase="rule", outcome="capability")
        except Blocked:
            pass
        return None

    def _export_violation(self, job, at, data, cwd):
        """Run the capability check over the tool parts of an export of this turn. `True` when it newly found a
        violation: it is journalled at once, like one seen in the stream. A role or review turn has no monitor: the
        export is checked all the same."""
        try:
            found = progress.export_violation(data, cwd)
        except Exception as error:  # evidence that cannot be read is never taken as clean: the turn is contained
            if len(at.watch_errors) < 5:
                at.watch_errors.append(f"{type(error).__name__}: {str(error)[:200]}")
            found = dict(EXPORT_UNREADABLE)
        try:
            if found is None:
                return False
            if at.monitor is None:
                if at.found is not None:
                    return False
                at.found = dict(found)
            elif not at.monitor.adopt_violation(found):
                return False
        except Exception as error:
            if len(at.watch_errors) < 5:
                at.watch_errors.append(f"{type(error).__name__}: {str(error)[:200]}")
            return False
        self._violation_stop(at)
        try:
            self._log(job, "supervision", session=at.session, phase="rule", outcome="capability")
            at.logged = True
        except Blocked:
            pass
        return True

    def _proposal(self, job, at, path, state_before, refs_before, *, salvage=False):
        """The checks of a completed turn. With `salvage` (a turn that ended `compaction_failed`) the evidence goes to
        `<state>/salvage/<label>/` and a changed shared ref also refuses the changes: a completed turn only records it."""
        workspace = self.workspace
        try:
            problems = workspace.compare(state_before, workspace.shared_state(path))
            if problems:
                names = ", ".join(row.removeprefix(INVARIANTS).strip() for row in problems)
                raise Blocked(f"{INVARIANTS} {names}")
            evidence = self.state / ("salvage" if salvage else "evidence") / job.label
            evidence.mkdir(mode=0o700, parents=True, exist_ok=True)
            if evidence.is_symlink() or evidence.parent.is_symlink():
                raise OSError("native evidence: directory is a symlink")
            moved = workspace.refs_diff(refs_before, workspace.refs())
            fd = os.open(evidence / "refs.txt", os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "w") as handle:
                handle.write(moved)
            if salvage and moved:
                raise Blocked(f"{INVARIANTS} a shared ref changed")
            proposal = workspace.proposal(path, job.base, job.paths, evidence=evidence)
        except Blocked as error:
            at.typed = "rejected_invariants" if str(error).startswith(INVARIANTS) else "rejected_scope"
            raise
        at.unexpected = proposal.unexpected
        if proposal.changes:
            at.changes = proposal.changes
            at.commit = self.repo.stage(job.base, proposal.changes, "TLD local worker proposal")

    # -- compaction recovery (plan 150, section 3.7) --------------------------------------------

    def _salvage(self, job, at):
        """A turn that ended `compaction_failed` with the output-token-limit message, was shown finished and stopped for
        no human: take its changes through the checks of a completed turn (`_proposal`), then hand them to the
        controller, which validates the staged commit. The model identity must be `verified`, as for a completed turn. Any refusal is a stop for a human, never a retry. A turn that
        started from a seed is not salvaged again: there is at most one seeded retry."""
        if (at.typed != "compaction_failed" or not at.settled or at.stop or at.identity != "verified" or job.seed
                or at.snapshots is None
                or at.path is None or SALVAGE_MESSAGE not in (at.compaction or "")):
            return
        try:
            self._proposal(job, at, at.path, *at.snapshots, salvage=True)
        except (Blocked, OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as error:
            at.changes, at.commit, at.typed = (), None, "compaction_failed"
            detail = str(error) if plan.safe_text(str(error)) else "detail withheld"
            at.stop = f"native salvage: refused, a human decides ({detail})"
            outcome = "refused"
        else:
            at.salvage, at.changes, at.commit = at.changes, (), None
            outcome = "accepted" if at.salvage else "empty"
        try:
            self._log(job, "supervision", session=at.session, phase="salvage", outcome=outcome)
        except Blocked:
            pass

    # -- settlement (plan 150, section 3.5) -----------------------------------------------------

    def _foreign(self, at, data, job):
        """A model outside `local_models` seen in a polled export: a stop for a human, kept in the journal."""
        foreign = opencode_run.foreign_models(data, self.config.local_models)
        if not foreign or FOREIGN_MARK in at.stop:
            return
        text = FOREIGN_STOP.format(models=", ".join(foreign), session=at.session)
        at.stop = f"{at.stop}; {text}" if at.stop else text
        at.identity = "unverified"
        try:
            self._log(job, "supervision", session=at.session, phase="rule", outcome="capability")
        except Blocked:
            pass

    def _shows_finished(self, run, at, job):
        """Poll the export of the session until it shows this turn finished: every 2 s for up to 30 s of the settlement
        clock, and at once when the run is cancelled. A cancelled run takes one sample and no more."""
        if not at.session or at.path is None:
            return False
        if at.data is not None and opencode_run.settled(at.data, at.session, at.path):
            return True  # `_identify` already checked this export
        env = opencode_run.client_environment(self.config)
        start = self._settle_clock()
        while True:
            try:
                left = max(1, int(SETTLE_SECONDS - (self._settle_clock() - start)))  # one export never outlasts the window
                data = opencode_run.export(self.config, at.session, cwd=at.path, env=env, cancel=run.cancel,
                                           seconds=min(opencode_run.EXPORT_SECONDS, left))
            except (Blocked, OSError, subprocess.SubprocessError):
                data = None
            if data is not None and opencode_run.this_turn(data, at.session, at.path):
                self._foreign(at, data, job)  # a later export may show what the first one lacked
                if self._export_violation(job, at, data, at.path):
                    at.typed = progress.CAPABILITY_VIOLATION  # contained, whether or not the run was cancelled
            if data is not None and opencode_run.settled(data, at.session, at.path):
                return True
            if run.cancel.is_set() or self._settle_clock() - start >= SETTLE_SECONDS:
                return False
            self._settle_sleep(run.cancel, SETTLE_INTERVAL)
            if run.cancel.is_set():
                return False

    def _settle(self, job, run, at):
        """An implementation turn that ended abnormally must be shown finished before any further attempt. Otherwise the
        turn may still be running: it stops for a human, with no retry and no salvage."""
        if job.kind != Kind.IMPLEMENT or at.typed not in SETTLE_OUTCOMES:
            return
        at.settled = self._shows_finished(run, at, job)
        if at.settled:
            return
        if at.typed in UNSETTLED_CAUSES:
            at.cause, at.typed = at.typed, "unsettled"
        doubt = f"native session: the turn may still be running ({at.session or 'unknown'})"
        at.stop = f"{at.stop}; {doubt}" if at.stop and doubt not in at.stop else (at.stop or doubt)

    def _execute(self, run, job):
        outcome, at = Exit(State.FAILED), _Attempt()
        try:
            if not run.cancel.is_set():
                outcome = self._work(run, job, at)
        except NeedsHuman as error:
            outcome = replace(at.exit or outcome, state=State.FAILED, reason=str(error))
            at.stop = str(error)
            if isinstance(error, InfrastructureStop):
                at.infrastructure = error.cause
        except (OSError, ValueError, TypeError, KeyError, dispatch.RolesError, subprocess.SubprocessError) as error:
            outcome = replace(at.exit or outcome, state=State.FAILED, reason=str(error))
        finally:
            try:
                with run.lock:
                    if run.cancel.is_set():
                        outcome = replace(outcome, state=State.CANCELLED, reason="")
                        # a rejection or a violation is contained, never retyped as interrupted
                        if not (at.typed.startswith("rejected_") or at.typed == progress.CAPABILITY_VIOLATION):
                            at.typed = "cancelled"
                if not at.typed:
                    at.typed = "completed" if outcome.state == State.COMPLETED else "failed"
                if at.started and not at.ended:
                    at.ended = True
                    if at.monitor is not None:
                        at.monitor.end()  # the time figure of the turn is taken before the settlement wait
                    self._settle(job, run, at)  # before turn.end: a controller lost while waiting leaves an open turn
                    self._salvage(job, at)
                    self._supervised(job, at)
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
                      outcome=at.typed, stop=at.stop, identity=at.identity, infrastructure=at.infrastructure,
                      settled=at.settled,
                      salvage=tuple(at.salvage) if outcome.state == State.FAILED else ())

    def _offline(self, tree, home, argv, run, extra=None, *, show=True):
        """Run one command that holds repository content through the runner, in `worker-verify` mode: `tree` is its
        project (a fresh copy, or the worktree for its preparation), `home` its private home. The environment is built
        here from nothing: no controller variable, no server password, no credential reaches the command. A call that
        gives no result of the command raises `InfrastructureStop`; with `show` it may name the runner's reason line."""
        limits = Limits(seconds=self.config.verify_seconds, log_bytes=self.config.output_bytes)
        env = {"HOME": str(home), "PATH": str(self.config.verify_path), "LANG": "C.UTF-8", "TMPDIR": str(home),
               "GIT_ALLOW_PROTOCOL": "", "OPENSPEC_TELEMETRY": "0", "CI": "1", **(extra or {}),
               "TLD_WORKER_LIMITS": json.dumps(asdict(limits))}
        argv = [str(self.runner), "worker-verify", str(tree), str(home), "-", "-", "--", *map(str, argv)]
        return runner_result(lambda: process.run(argv, home, env, limits, run.cancel, lambda: None), run.cancel,
                             limits.seconds, self._runner_reason if show else lambda done: "")

    @staticmethod
    def _runner_reason(done):
        """The last line of the runner's stderr, to append to its stop. The whole output is scanned for a credential
        before the line is cut out."""
        tail = NativeController.output_tail(done)
        if tail == NativeController.WITHHELD:
            return f": {tail}"
        if tail == done.reason:  # nothing to show, or too long to scan
            return ""
        lines = [line for line in done.stderr.decode("utf-8", "replace").split("\n") if line.strip()]
        if not lines:
            return ""
        last = NativeController.output_tail(replace(done, stderr=lines[-1].encode()))
        return "" if last == done.reason else f": {last}"  # a line of control characters only shows nothing

    @staticmethod
    def _script(tree, script):
        """A preparation script run in `tree`, whatever directory the runner starts the command in."""
        return ["/bin/sh", "-ec", 'cd -- "$1" && exec "$2"', "prepare", str(tree), str(script)]


    WITHHELD = "output withheld: it may hold a credential"

    @staticmethod
    def _tail(done, script, output=True):
        """The failure of a preparation script as one printable line; output that may hold a credential is withheld."""
        if not output:
            # a worktree preparation never shows script output: only the exit
            code = f"exit {done.code}" if done.code is not None else (done.reason or done.state.value)
            return (f"verification environment: {script} failed: "
                    f"{code if plan.safe_text(code) else NativeController.WITHHELD}")
        return f"verification environment: {script} failed: {NativeController.output_tail(done)}"

    @staticmethod
    def output_tail(done):
        """The end of the stderr of a failed command as one printable line, or `WITHHELD`. The whole output is scanned
        in several readings before it is cut, and the cut text again: a cut can start inside a word, and joining lines
        can make a credential-looking assignment that no earlier reading had."""
        withheld = NativeController.WITHHELD
        raw = done.stderr.decode("utf-8", "replace")
        if len(done.stderr) > 16384 or done.reason == process.OUTPUT_LIMIT or done.state == State.TIMED_OUT:
            # cut by the supervisor or too long to scan: the end may be a fragment of a credential
            tail = done.reason or done.state.value
            return tail if plan.safe_text(tail) else withheld
        plain = re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]", "", raw)
        spaced = "".join(c if c.isprintable() or c == "\n" else " " for c in plain)
        joined = "".join(c for c in plain if c.isprintable())
        variants = (raw, spaced, joined, spaced.replace("\n", ""), re.sub(r"\s+", "", joined))
        if any(secret_scan.scan_text(text, skip_marked=False) for text in variants):
            return withheld
        whole = " ".join(spaced.split())
        tail = whole[-500:]
        if len(whole) > 500 and not whole[-501].isspace():  # the cut fell inside a word: that fragment is dropped
            tail = tail.partition(" ")[2]
        tail = tail.strip() or done.reason or done.state.value
        if not plan.safe_text(tail) or secret_scan.scan_text(tail, skip_marked=False):
            return withheld
        return tail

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
        with scratch_directory("tld-worktree-seed-") as scratch:
            home = Path(scratch)
            seed = home / "seed"
            try:
                verify_seed.copy(config.verify_seed, seed, config.verify_seed_sha256)
            except NeedsHuman:
                raise
            except (Blocked, OSError, ValueError) as error:
                raise NeedsHuman(f"verify seed: {error}") from error
            try:
                done = self._offline(tree, home, self._script(tree, seed / "bin" / "prepare-env"), run,
                                     self._seed_env(seed), show=False)
            except InfrastructureStop as stop:
                raise InfrastructureStop(stop.cause,
                                         f"verification environment: prepare-env failed: {stop}") from stop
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
                done = self._offline(tree, home, self._script(tree, seed / "bin" / script), run, extra)
            except InfrastructureStop as stop:
                raise InfrastructureStop(stop.cause, f"verification environment: {script} failed: {stop}") from stop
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
