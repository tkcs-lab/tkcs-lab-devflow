"""plan-gate (UserPromptSubmit and PreToolUse): a session that no tld command started cannot write to the repository.

On by default (`hooks.plan_gate.enabled: false` switches it off; a gate the default branch turns on stays on). A prompt that starts a tld command opens the session; a plain prompt gets
one sentence of context; a write into the repository is denied while the session is not open. See docs/architecture/hooks.md.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path

from tld.dod.gate import state_dir
from tld.guard import _writes, markers, protect_paths
from tld.guard._common import Ctx, ProfileError, gate_enabled
from tld.guard._shell import is_dynamic

NAME = "plan-gate"
OPENING = ("make-plan", "implement", "review", "setup", "migrate", "land", "deps", "upstream", "questions", "docs", "repo-admin", "release", "spec", "sysml", "quick", "git-ops", "dod", "ci", "board", "usage", "open")
CONTENT_WRITES = ("push_files", "create_or_update_file", "delete_file")   # GitHub MCP tools that write files
SESSION_TTL_SECONDS = 24 * 3600
WORKER_COMMAND = "tld guard allow-" + "plan"   # in an /implement worker brief; split so the deny text path never names it

WORKER_TOKEN = re.compile(r"(?m)^tld-worker: \S")   # first line of an /implement worker brief

PROMPT_CONTEXT = ("tld plan-gate: this session has no plan, so writes to files inside this repository are denied. "
                  "Answering, research, read-only commands and work outside the repository (a clone elsewhere, a "
                  "remote branch, an issue) are not blocked by this gate. If the message asks for a change to the "
                  "repository, restate it in one or two sentences and propose /tld:make-plan (or /tld:quick for a "
                  "small change); a prompt that starts with /tld:open opens this session without a plan. The tld:ask "
                  "skill describes how.")
DENY = ("blocked: {what} would change the repository, but this session was not started with a tld command, so there "
        "is no plan. Do not retry and do not look for another way to write. Tell the user what you would change and "
        "suggest /tld:make-plan (or /tld:open if the user wants to proceed without a plan). The tld:ask skill "
        "describes how.")

CHECKOUT_FLAGS = {"-q", "--quiet", "-f", "--force", "-b", "-B", "--orphan", "-t", "--track", "--no-track", "-d",
                  "--detach", "-m", "--merge", "--guess", "--no-guess", "--progress", "--no-progress"}
CHECKOUT_VALUE_OPTS = {"-b", "-B", "--orphan", "--conflict", "--pathspec-from-file"}


def enabled(ctx: Ctx) -> bool:
    return gate_enabled(ctx, "plan_gate")


def session_file(project: str, sid: object) -> Path:
    return state_dir(project) / "plan-gate" / (hashlib.sha256(str(sid).encode()).hexdigest()[:16] + ".json")


def open_session(project: str, sid: object) -> None:
    path = session_file(project, sid)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"written_at": time.strftime(markers.STAMP, time.gmtime())}))


def session_open(project: str, sid: object) -> bool:
    """True while the session's file is younger than the TTL; every look refreshes it."""
    path = session_file(project, sid)
    try:
        if time.time() - path.stat().st_mtime > SESSION_TTL_SECONDS:
            return False
        os.utime(path)
    except OSError:
        return False
    return True


def gate_open(ctx: Ctx) -> bool:
    if markers.read(ctx.project_dir, "plan-open") is not None:
        return True
    sid = ctx.action.session_id
    return bool(sid) and session_open(ctx.project_dir, sid)


def evaluate(ctx: Ctx) -> str | None:
    try:
        return _evaluate(ctx)
    except ProfileError as exc:
        ctx.notice = str(exc)
        return None


def _counts(ctx: Ctx, path: str, here: str) -> bool:
    return any(rel != ".git" and not rel.startswith(".git/") for rel in protect_paths.relative(ctx, path, here))


def _branch_switch(it) -> bool:
    """`git checkout <ref>` and `git checkout -b <new> [<start>]` where the one word named is plainly a ref."""
    git = it.git
    if git is None or git.sub != "checkout" or "--" in git.args:
        return False
    if any(op in protect_paths.WRITE_OPS and t for op, t in it.redirects):
        return False
    pos, opts = protect_paths.parse_args(git.args, CHECKOUT_VALUE_OPTS)
    if any(name not in CHECKOUT_FLAGS for name, _ in opts) or len(pos) > 1:
        return False
    if not pos:
        return True
    word = pos[0]
    if is_dynamic(word) or any(ch in word for ch in "*?[{:\\"):
        return False
    return not os.path.lexists(os.path.join(it.dir, os.path.expanduser(word)))


def _target(ctx: Ctx) -> str | None:
    """What the action would write inside the repository ("writing `x`" and so on); None when nothing."""
    a = ctx.action
    if a.kind == "write":
        if a.path and _counts(ctx, a.path, a.cwd):
            return f"writing `{a.path}`"
    elif a.kind == "shell":
        try:
            for path, here in _writes.iter_write_targets(ctx, a.command or "", _branch_switch):
                if _counts(ctx, path, here):
                    return f"a command that writes `{path}`"
        except _writes.TooManyPaths as exc:
            return f"a command that writes `{exc}`"
    elif a.kind == "github_op" and a.op in CONTENT_WRITES:
        return f"the GitHub `{a.op}` call"
    return None


def _evaluate(ctx: Ctx) -> str | None:
    if not enabled(ctx):
        return None
    a = ctx.action
    if a.kind == "prompt":
        if ctx.disabled_or_on(NAME):
            return None
        if a.invoked in OPENING and a.session_id:
            open_session(ctx.project_dir, a.session_id)
            return None
        if a.invoked is None and a.session_id and WORKER_TOKEN.search(a.prompt or ""):
            open_session(ctx.project_dir, a.session_id)
            return None
        if a.invoked is not None or gate_open(ctx):
            return None
        if WORKER_COMMAND in (a.prompt or ""):
            return None
        ctx.context = PROMPT_CONTEXT
        return None
    what = _target(ctx)
    if what is None:
        return None
    if ctx.disabled_or_on(NAME):
        return None
    if not a.session_id and markers.read(ctx.project_dir, "plan-open") is None:
        return None
    if gate_open(ctx):
        return None
    return DENY.format(what=what)
