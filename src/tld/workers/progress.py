"""Pure progress and budget monitor of one native implementation turn (plan 150, section 3.6).

`Monitor.feed(chunk)` takes the stdout of `opencode run --format json` as it arrives and returns the typed outcome a
rule wants the turn stopped with, or `""`. It does no I/O of its own: the clock, the digest of the edit paths and the
usage of earlier attempts are injected. It buffers partial lines and ignores whatever it cannot parse or that lacks a
field it needs, so an unknown event shape never stops a turn by a progress or budget rule.

The capability check is the exception and fails closed: a completed tool outside the implementer's tools, a completed
tool without a name (also in an event it cannot parse) and a completed write outside the worktree stop in `record` mode
too; every other rule is only recorded there (`would_stop`)."""
from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

NO_PROGRESS = "no_progress"
LIMIT_EXCEEDED = "limit_exceeded"
CAPABILITY_VIOLATION = "capability_violation"

FORBIDDEN_TOOLS = frozenset({"webfetch", "websearch", "subagent", "task"})
WRITE_TOOLS = frozenset({"edit", "write", "patch", "apply_patch", "multiedit"})
READ_TOOLS = frozenset({"read", "glob", "grep"})
SHELL_TOOLS = frozenset({"shell", "bash"})
# The implementer's tools: a completed tool outside this set (an MCP or other network tool included) is a violation.
ALLOWED_TOOLS = WRITE_TOOLS | READ_TOOLS | SHELL_TOOLS | frozenset({"list", "todowrite", "todoread", "skill"})
PATH_FIELDS = ("filePath", "file_path", "path")
PENDING = frozenset({"pending", "running", "completed"})
MAX_BUFFER = 16 * 1024 * 1024
TAIL = 256 * 1024  # an unterminated tail longer than this is parsed only when its line ends
HEAD = 64 * 1024  # prefix of an overlong or unparsable line that is still scanned for a forbidden tool
FAILURE_PREFIXES = ("FAILED ", "ERROR ")
TOOL_NAME = re.compile(rb'"tool":"([^"]*)"')


@dataclass(frozen=True)
class Limits:
    """The `supervision` keys; `None` leaves a rule inert."""
    mode: str = "record"
    no_progress_requests: int | None = None
    no_progress_seconds: int | None = None
    repeat_reads: int | None = None
    repeat_failures: int | None = None
    assess_seconds: int | None = None
    inspect_requests: int | None = None
    inspect_compactions: int | None = None
    oversized_read_bytes: int = 40000
    phase_max_requests: int | None = None
    phase_max_seconds: int | None = None
    phase_max_output_tokens: int | None = None

    @property
    def enforce(self) -> bool:
        return self.mode == "enforce"


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


class Monitor:
    def __init__(self, limits: Limits, *, cwd: str | Path, edit_paths: Iterable[str] = (),
                 read_paths: Iterable[str] = (), checks: Iterable[str] = (),
                 baseline: Mapping[str, Any] | None = None, digest: Callable[[], str] | None = None,
                 clock: Callable[[], float], used: Mapping[str, int | float] | None = None,
                 notify: Callable[[dict], None] | None = None):
        self.limits = limits
        self.cwd = str(cwd)
        self._root = os.path.realpath(self.cwd)
        self._paths = {os.path.normpath(os.path.join(self.cwd, p)) for p in (*edit_paths, *read_paths)}
        self._checks = {" ".join(c.split()) for c in checks}
        self._baseline = dict(baseline or {})
        self._digest = digest
        self._clock = clock
        self._notify = notify  # called once with each checkpoint row when it first fires
        used = used or {}
        self._used = {k: used.get(k, 0) for k in ("requests", "seconds", "output_tokens")}
        self._buffer = b""
        self._start = self._since_time = clock()
        self._ended: float | None = None
        self._requests = self._since_requests = self._output_tokens = 0
        self._completed = 0
        self._calls: dict[str, int] = {}
        self._malformed = self._digest_errors = self._compaction_errors = 0
        self._compactions: int | None = None  # compaction messages of the turn's export; `None` is `unknown`
        self._discovered: set[str] = set()
        self._verified: set[str] = set()
        self._modifications = 0
        self._seen_digests: set[str] = set()
        self._reads: dict[str, int] = {}
        self._failures: dict[tuple, int] = {}
        self._checkpoints: list[dict] = []
        self._checkpoint_keys: set[str] = set()
        self._context: list[int] = []
        self._increase = 0
        self._oversized: list[dict] = []
        self._denied: list[dict] = []
        self._denied_keys: set[tuple] = set()
        self._violation: dict | None = None
        self._fired: list[dict] = []
        self._stop = ""
        self._rule = ""
        self._skipping = False
        self._head = b""
        self._unchecked_writes = 0
        self._observe_digest()  # the state at turn start is not a modification

    # ---- input -------------------------------------------------------------------------------------------------

    def feed(self, chunk: bytes | str) -> str:
        """Consume a stdout chunk (`b""` when idle); return the outcome to stop with, or `""`.

        The caller must send a final `feed(b"")` after end of output and act on its result: an unterminated last
        line is judged only then."""
        if isinstance(chunk, str):
            chunk = chunk.encode("utf-8", "replace")
        if self._skipping:  # inside an overlong line: drop it up to its newline, then scan what was kept of it
            if b"\n" not in chunk:
                self._evaluate()
                return self._result()
            chunk = chunk.split(b"\n", 1)[1]
            self._skipping = False
            self._fallback(self._head)
        data = self._buffer + chunk
        *lines, rest = data.split(b"\n")
        self._buffer = rest
        if len(rest) > MAX_BUFFER:
            self._head, self._buffer, self._skipping = rest[:HEAD], b"", True
            self._malformed += 1
            self._fallback(self._head)
        elif rest and (not chunk or (len(rest) <= TAIL and rest.rstrip().endswith(b"}"))):
            if self._line(rest, final=True):
                self._buffer = b""
            elif not chunk:
                self._fallback(rest)
        for line in lines:
            self._line(line)
        if not chunk:
            self._observe_digest_progress()
        self._evaluate()
        return self._result()

    def _result(self) -> str:
        return self._stop or (CAPABILITY_VIOLATION if self._violation else "")

    def _fallback(self, raw: bytes) -> None:
        """A line that cannot be parsed or held still stops the turn when its prefix shows a completed tool outside the
        implementer's tools, or a completed tool it cannot name: an unreadable event must never hide one."""
        head = raw[:HEAD].replace(b" ", b"")
        if b'"status":"completed"' not in head:
            return
        names = [name.decode("utf-8", "replace") for name in TOOL_NAME.findall(head.lower())]
        if any(name in WRITE_TOOLS for name in names):
            self._unchecked_writes += 1
        if self._violation is not None or b'"tool_use"' not in head and b'"type":"tool"' not in head:
            return
        outside = [name for name in names if name not in ALLOWED_TOOLS]
        if not names or outside:
            self._violation = {"tool": (outside[0] if outside else "unknown")[:100] or "unknown",
                               "why": "tool outside the implementer's tools completed in an unreadable event"}
            self._fire("capability", CAPABILITY_VIOLATION, always=True)

    def _line(self, line: bytes, final: bool = False) -> bool:
        if not line.strip():
            return True
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            if not final:
                self._malformed += 1
                self._fallback(line)
            return False
        if not isinstance(event, dict):
            self._malformed += 1
            return True
        try:
            self._event(event)
        except Exception:  # one bad event never costs the rest of the chunk
            self._malformed += 1
            self._fallback(line)
        return True

    def _event(self, event: dict) -> None:
        kind = event.get("type")
        part = event.get("part")
        if kind == "step_finish" and isinstance(part, dict):
            self._step(part)
        elif kind == "error":
            error = _dict(event.get("error"))
            if error.get("type") == "compaction.failed":
                self._compaction_errors += 1
        elif kind == "tool_use" and isinstance(part, dict):
            self._tool(part)

    def _step(self, part: dict) -> None:
        self._requests += 1
        self._since_requests += 1
        tokens = _dict(part.get("tokens"))
        out = _int(tokens.get("output"))
        if out is not None and out > 0:
            self._output_tokens += out
        size, cached = _int(tokens.get("input")), _int(_dict(tokens.get("cache")).get("read"))
        if size is not None and cached is not None:
            now = size + cached
            if self._context:
                self._increase = max(self._increase, now - self._context[-1])
            self._context.append(now)

    # ---- tools -------------------------------------------------------------------------------------------------

    def _tool(self, part: dict) -> None:
        tool, state = part.get("tool"), _dict(part.get("state"))
        status = state.get("status")
        if not isinstance(status, str):
            return  # no status: not shown completed
        if not isinstance(tool, str) or not tool:
            if status == "completed" and self._violation is None:  # a completed tool that cannot be named
                self._violation = {"tool": "unknown", "why": "a completed tool without a name"}
                self._fire("capability", CAPABILITY_VIOLATION, always=True)
            return
        tool = tool.lower()
        if status != "completed":
            if status not in PENDING and tool in FORBIDDEN_TOOLS | WRITE_TOOLS:
                ident = part.get("partID") or part.get("id")
                key = (ident if isinstance(ident, str) else "", tool, status)
                if key not in self._denied_keys:
                    self._denied_keys.add(key)
                    self._denied.append({"tool": tool, "status": status})
            return
        if self._violation is None:  # the capability check runs before digest()
            self._capability(tool, state)
        self._completed += 1
        self._calls[tool] = self._calls.get(tool, 0) + 1
        moved = False
        if tool in READ_TOOLS:
            moved = self._read(tool, state)
        elif tool in SHELL_TOOLS:
            moved = self._shell(state)
        moved = self._observe_digest_progress() or moved
        if moved:
            self._restart()
        if tool in READ_TOOLS:
            self._count_read(tool, state)

    def _resolve(self, state: dict) -> str | None:
        input_ = _dict(state.get("input"))
        for field in PATH_FIELDS:
            value = input_.get(field)
            if isinstance(value, str) and value:
                return os.path.normpath(os.path.join(self.cwd, value))
        return None

    def _capability(self, tool: str, state: dict) -> None:
        if tool in FORBIDDEN_TOOLS:
            self._violation = {"tool": tool, "why": "forbidden tool completed"}
        elif tool not in ALLOWED_TOOLS:
            self._violation = {"tool": tool[:100], "why": "tool outside the implementer's tools completed"}
        elif tool in WRITE_TOOLS:
            input_ = _dict(state.get("input"))
            paths = [v for f in PATH_FIELDS if isinstance(v := input_.get(f), str) and v]
            if not paths:
                self._unchecked_writes += 1
            for raw in paths:  # every path field counts, so a decoy field hides nothing
                if not self._inside(raw):
                    self._violation = {"tool": tool, "why": "write outside the worktree", "path": raw[:500]}
                    break
        if self._violation is not None:
            self._fire("capability", CAPABILITY_VIOLATION, always=True)

    def adopt_violation(self, found: dict) -> bool:
        """Take a violation seen outside the event stream (the export of the session); `False` when one is known."""
        if self._violation is not None:
            return False
        self._violation = dict(found)
        self._fire("capability", CAPABILITY_VIOLATION, always=True)
        return True

    def _inside(self, raw: str) -> bool:
        """Fail closed: a path that cannot be resolved, `~` and `file:` forms, and a path that is outside either
        with `..` resolved lexically or through symlinks first are all outside."""
        if raw != raw.strip() or raw.startswith(("~", "$")) or raw.lower().startswith("file:"):
            return False
        try:
            joined = os.path.join(self.cwd, raw)
            reals = {os.path.realpath(joined), os.path.realpath(os.path.normpath(joined))}
        except (ValueError, OSError, UnicodeError):
            return False
        prefix = self._root.rstrip(os.sep) + os.sep
        return all(r == self._root or r.startswith(prefix) for r in reals)

    def _read(self, tool: str, state: dict) -> bool:
        moved = False
        path = self._resolve(state) if tool == "read" else None
        if path is not None and path in self._paths and path not in self._discovered:
            self._discovered.add(path)
            moved = True
        output = state.get("output")
        if tool == "read" and isinstance(output, str):
            size = len(output.encode("utf-8", "replace"))
            if size > self.limits.oversized_read_bytes:
                self._oversized.append({"path": path or "", "bytes": size})
        return moved

    def _count_read(self, tool: str, state: dict) -> None:
        key = json.dumps([tool, _dict(state.get("input"))], sort_keys=True, default=str)
        self._reads[key] = self._reads.get(key, 0) + 1

    def _shell(self, state: dict) -> bool:
        command = _dict(state.get("input")).get("command")
        code = _int(_dict(_dict(state.get("metadata")).get("metadata")).get("exit"))
        if not isinstance(command, str) or code is None:
            return False
        command = " ".join(command.split())
        if code != 0:
            output = state.get("output")
            lines = tuple(ln.strip() for ln in output.splitlines() if ln.startswith(FAILURE_PREFIXES)) \
                if isinstance(output, str) else ()
            signature = (command, code, lines)
            self._failures[signature] = self._failures.get(signature, 0) + 1
            return False
        before = self._baseline.get(command)
        if command in self._checks and command not in self._verified and _int(before) not in (None, 0):
            self._verified.add(command)
            return True
        return False

    def _observe_digest(self) -> bool:
        if self._digest is None:
            return False
        try:
            value = self._digest()
        except Exception:  # a broken digest is counted and never skips a rule
            self._digest_errors += 1
            return False
        if value in self._seen_digests:
            return False
        self._seen_digests.add(value)
        return True

    def _restart(self) -> None:
        self._since_time, self._since_requests, self._reads = self._clock(), 0, {}

    def _observe_digest_progress(self) -> bool:
        if self._observe_digest():
            self._modifications += 1
            self._restart()
            return True
        return False

    # ---- rules -------------------------------------------------------------------------------------------------

    def _totals(self) -> dict:
        return {"requests": self._used["requests"] + self._requests,
                "seconds": self._used["seconds"] + ((self._ended if self._ended is not None else self._clock())
                                                    - self._start),
                "output_tokens": self._used["output_tokens"] + self._output_tokens}

    def _fire(self, rule: str, outcome: str, *, always: bool = False) -> None:
        if not any(f["rule"] == rule for f in self._fired):
            self._fired.append({"rule": rule, "outcome": outcome, **self._counters()})
        if (always or self.limits.enforce) and not self._stop:
            self._stop, self._rule = outcome, rule

    def _evaluate(self) -> None:
        limits, totals, now = self.limits, self._totals(), self._clock()
        if limits.assess_seconds is not None and totals["seconds"] > limits.assess_seconds:
            self._checkpoint("assess", unverified=not self._verified)
        if limits.inspect_requests is not None and totals["requests"] > limits.inspect_requests:
            self._checkpoint("inspect:requests")
        self._judge_compactions()
        for name, used, cap in (("phase_max_requests", totals["requests"], limits.phase_max_requests),
                                ("phase_max_seconds", totals["seconds"], limits.phase_max_seconds),
                                ("phase_max_output_tokens", totals["output_tokens"], limits.phase_max_output_tokens)):
            if cap is not None and used > cap:
                self._fire(name, LIMIT_EXCEEDED)
        if (limits.no_progress_requests is not None and limits.no_progress_seconds is not None
                and self._since_requests > limits.no_progress_requests
                and now - self._since_time > limits.no_progress_seconds):
            self._fire("no_progress", NO_PROGRESS)
        if limits.repeat_reads is not None and any(n > limits.repeat_reads for n in self._reads.values()):
            self._fire("repeated_read", NO_PROGRESS)
        if limits.repeat_failures is not None and any(n > limits.repeat_failures for n in self._failures.values()):
            self._fire("repeated_failure", NO_PROGRESS)

    def _judge_compactions(self, **extra: Any) -> None:
        """The `inspect:compactions` checkpoint alone: both `_evaluate` and the turn-end judgment call it."""
        limit = self.limits.inspect_compactions
        if limit is not None and self._compactions is not None and self._compactions > limit:
            self._checkpoint("inspect:compactions", **extra)

    def _checkpoint(self, name: str, **extra: Any) -> None:
        if name in self._checkpoint_keys:
            return
        self._checkpoint_keys.add(name)
        row = {"name": name.split(":")[0], **({"reason": name.split(":")[1]} if ":" in name else {}),
               **extra, "measures": self._measures(), **self._counters()}
        self._checkpoints.append(row)
        if self._notify is not None:
            try:
                self._notify(dict(row))
            except Exception:  # telling the operator never costs the turn
                pass

    def end(self) -> None:
        """The turn is over: its time figure is taken now. The controller's own settlement wait after it is not turn time
        (plan 150, section 3.6)."""
        if self._ended is None:
            self._ended = self._clock()

    def set_compactions(self, count: int | None) -> None:
        """At turn end: the compaction messages of this turn's export (`None` when no export was read: `unknown`).
        Judges `inspect_compactions` on that count and nothing else: the turn has ended, so no other rule is evaluated
        and no stop or would-stop is recorded. A compaction error of the stream alone is not a count."""
        if count is None or (isinstance(count, int) and not isinstance(count, bool) and count >= 0):
            self._compactions = count
            self._judge_compactions(turn_ended=True)

    # ---- output ------------------------------------------------------------------------------------------------

    def _measures(self) -> dict:
        return {"discovery": len(self._discovered), "modification": self._modifications,
                "verified": len(self._verified)}

    def _known_compactions(self) -> int | str:
        return "unknown" if self._compactions is None else self._compactions

    def _counters(self) -> dict:
        totals = self._totals()
        return {"requests": totals["requests"], "seconds": round(totals["seconds"], 3),
                "output_tokens": totals["output_tokens"], "compactions": self._known_compactions(),
                "requests_since_progress": self._since_requests,
                "seconds_since_progress": round(self._clock() - self._since_time, 3)}

    def report(self) -> dict:
        """The evidence of the turn so far: measures, checkpoints, counters, context figures, would-stop rule."""
        context = {"first": self._context[0], "largest": max(self._context), "largest_increase": self._increase,
                   "steps": len(self._context)} if self._context else {}
        totals = self._totals()
        first = self._fired[0] if self._fired else {}
        return {"mode": self.limits.mode, "limits": asdict(self.limits), "measures": self._measures(),
                "unverified": not self._verified, "checkpoints": list(self._checkpoints),
                "counters": {"requests": self._requests, "completed_calls": self._completed,
                             "calls": dict(self._calls), "compactions": self._known_compactions(),
                             "compaction_errors": self._compaction_errors,
                             "malformed_lines": self._malformed, "digest_errors": self._digest_errors,
                             "unchecked_writes": self._unchecked_writes},
                "usage": {"requests": totals["requests"], "seconds": round(totals["seconds"], 3),
                          "output_tokens": totals["output_tokens"]},
                "context": context, "oversized_reads": list(self._oversized), "denied": list(self._denied),
                "violation": self._violation, "would_stop": bool(self._fired), "rule": first.get("rule", ""),
                "fired": list(self._fired), "stop": self._stop, "stop_rule": self._rule}


def export_violation(data: Any, cwd: str | Path) -> dict | None:
    """The first completed tool part of an exported session that the capability check refuses, or `None`.

    It applies the rules of the event stream (`Monitor._capability`) to the tool parts of the assistant messages, so a
    turn whose stdout was cut after a stop or a kill is judged by what the server recorded."""
    messages = data.get("messages") if isinstance(data, dict) else None
    probe = Monitor(Limits(), cwd=cwd, clock=lambda: 0.0)
    for message in messages if isinstance(messages, list) else ():
        content = message.get("content") if isinstance(message, dict) and message.get("type") == "assistant" else None
        for part in content if isinstance(content, list) else ():
            if not isinstance(part, dict) or part.get("type") != "tool":
                continue
            name, state = part.get("name"), _dict(part.get("state"))
            if state.get("status") != "completed":
                continue
            if not isinstance(name, str) or not name:  # a completed tool that cannot be named is never taken as allowed
                return {"tool": "unknown", "why": "a completed tool without a name"}
            probe._capability(name.lower(), state)
            if probe._violation is not None:
                return dict(probe._violation)
    return None
