"""Tool event translation and attended decisions for the pinned OpenCode runtime."""
from __future__ import annotations

import json
import socketserver
import time
from contextlib import contextmanager
from threading import Thread

from tld.guard.action import Action, allow, deny
from tld.guard.quick import Grant, Scope

MAX_EVENT = 1024 * 1024
WINDOW = 30 * 60


def field(obj, name, *, empty=False):
    value = obj.get(name)
    if not isinstance(value, str) or "\0" in value or (not value and not empty):
        raise ValueError(f"invalid {name}")
    return value


def action_for(scope, tool, session, args):
    root = scope.project
    if tool == "bash":
        return Action("shell", root, field(args, "workdir") if "workdir" in args else root,
                      command=field(args, "command"), session_id=session)
    if tool in ("edit", "write"):
        path = field(args, "filePath")
        if not path.startswith("/"):
            raise ValueError("the file path must be absolute")
        if tool == "edit":
            field(args, "oldString", empty=True)
            if "replaceAll" in args and type(args["replaceAll"]) is not bool:
                raise ValueError("invalid replaceAll")
        content = field(args, "content" if tool == "write" else "newString", empty=True)
        return Action("write", root, root, path=path, content=(("the new text", content),), session_id=session)
    raise ValueError(f"unsupported tool: {tool}")


class Bridge:
    def __init__(self, scope: Scope, issue: int | None, request: str, authorize):
        self.scope = scope
        self.issue = issue
        self.request = request
        self.authorize = authorize
        self.grant = None
        self.pending = None
        self.stage = "authorize"
        self.deadline = time.monotonic() + WINDOW

    def question(self):
        if self.stage == "authorize":
            question = (f"Authorize quick on {self.scope.branch}? "
                        f"Scope: {self.request} Paths: {', '.join(sorted(self.scope.paths))}. "
                        "A verified change may be pushed and opened for human review.")
            options = ("Authorize", "Stop")
            header = "Quick scope"
        else:
            question = f"Finish editing {self.scope.branch} and run the review and verification gates?"
            options = ("Finish", "Stop")
            header = "Quick finish"
        return {"questions": [{"header": header, "question": question, "multiple": False,
                               "options": [{"label": label, "description": label} for label in options]}]}

    def handle(self, event):
        if not isinstance(event, dict):
            raise ValueError("event must be an object")
        phase, tool = field(event, "phase"), field(event, "tool")
        session, call = field(event, "session"), field(event, "call")
        if time.monotonic() >= self.deadline or self.stage in ("finished", "stopped"):
            return deny("quick run is closed")
        if self.grant and session != self.grant.session:
            return deny("only the approved primary session may act")
        identity = (session, call)
        if tool == "question":
            if phase == "before" and self.pending is None and event.get("args") == self.question():
                self.pending = identity
                return allow()
            if phase == "after" and self.pending == identity:
                self.pending = None
                if self.stage == "authorize" and event.get("answers") == [["Authorize"]]:
                    # An ambiguous external result cannot be retried from another tool call.
                    self.stage = "stopped"
                    self.issue = self.authorize()
                    self.grant = Grant(self.scope, session, self.issue, self.deadline)
                    self.stage = "finish"
                elif self.stage == "finish" and event.get("answers") == [["Finish"]]:
                    self.stage = "finished"
                else:
                    self.stage = "stopped"
                return allow()
            # Ordinary questions can inform the conversation but cannot change the run state.
            if phase in ("before", "after") and self.grant and self.pending is None:
                return allow()
            return deny("use the current quick authorization question")
        if phase != "before" or not isinstance(event.get("args"), dict):
            raise ValueError("invalid phase or args")
        action = action_for(self.scope, tool, session, event["args"])
        if self.grant:
            return self.grant.check(action)
        decision = self.scope.pre_action(action)
        return deny("quick authorization is required") if decision.verdict == "allow" else decision


@contextmanager
def serve(path, bridge):
    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            self.connection.settimeout(4)
            try:
                raw = self.rfile.readline(MAX_EVENT + 1)
                if not raw.endswith(b"\n") or len(raw) > MAX_EVENT:
                    raise ValueError("invalid frame size")
                decision = bridge.handle(json.loads(raw, object_pairs_hook=unique))
            except Exception:
                decision = deny("tld quick guard rejected a malformed event or could not evaluate it")
            self.wfile.write(json.dumps({"verdict": decision.verdict, "reason": decision.reason}).encode())

    with socketserver.UnixStreamServer(str(path), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield
        finally:
            server.shutdown()
            thread.join()
            path.unlink()


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate event key")
    return obj
