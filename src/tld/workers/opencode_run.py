"""OpenCode command line, run-event decoding and session check (plan 143, section 3.5)."""
import json
import os
import re
import subprocess
import threading
from dataclasses import dataclass

from tld.workers import process
from tld.workers.process import Exit, Limits, State
from tld.workers.repository import Blocked

ENVIRONMENT = ("HOME", "PATH", "LANG", "LC_ALL", "TMPDIR",
               "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME")
# The server's authentication (the dedicated OpenCode server requires a password). Only the `opencode run` and
# `opencode session export` clients get it: never a verification or preparation command, a log or a journal.
SERVER_AUTH = ("OPENCODE_PASSWORD",)
EXPORT_SECONDS = 60
# The outcomes a captured OpenCode 2.6.4 export shows in its closing `idle` message (docs/plans/150/evidence):
# a finished turn, a client ended by SIGINT, or by SIGTERM and then SIGKILL (both `interrupted`), and a failed turn.
# A client killed by SIGKILL alone left no marker. A value that no capture shows proves nothing.
TERMINAL_OUTCOMES = ("succeeded", "interrupted", "failed")
MODEL_LABEL = re.compile(r"[A-Za-z0-9._:@+-]{1,64}/[A-Za-z0-9._:@+/-]{1,96}")
SESSION_ID = re.compile(r"ses_[A-Za-z0-9]{1,64}")


class SessionMissing(Blocked):
    pass


class SessionInvalid(Blocked):
    pass


@dataclass(frozen=True)
class Decoded:
    session: str
    text: str
    complete: bool = False


def argv(config, *, model, agent, title, prompt, cwd, session=None) -> list[str]:
    return [str(config.executable), "run", "--server", config.server, "--model", model, "--agent", agent,
            "--format", "json", "--title", title,
            *(["-s", session] if session else []),
            *(["--dir", str(cwd)] if config.dir_flag else []),
            "--", prompt]


def environment(config) -> dict:
    env = {name: os.environ[name] for name in ENVIRONMENT if name in os.environ}
    env.update(TERM="dumb", NO_COLOR="1", CI="1")
    return env


def client_environment(config) -> dict:
    """`environment` plus the server authentication variables of the controller's environment, for the OpenCode
    clients (`run` and `session export`) only. No inference credential is ever forwarded."""
    env = environment(config)
    env.update({name: os.environ[name] for name in SERVER_AUTH if name in os.environ})
    return env


def _malformed():
    return Blocked("malformed OpenCode run output")


def decode(stdout: bytes) -> Decoded:
    try:
        lines = stdout.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        raise _malformed() from None
    session, text, last = None, [], None
    for line in lines:
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            raise _malformed() from None
        if not isinstance(event, dict):
            raise _malformed()
        part = event.get("part")
        if part is not None and not isinstance(part, dict):
            raise _malformed()
        for found in (event.get("sessionID"), (part or {}).get("sessionID")):
            if found is None:
                continue
            if not isinstance(found, str) or not SESSION_ID.fullmatch(found) or (session is not None and found != session):
                raise _malformed()
            session = found
        last = event
        if event.get("type") == "text" and part is not None:
            if not isinstance(part.get("text"), str):
                raise _malformed()
            text.append(part["text"])
    if session is None:
        raise SessionMissing("no session identifier in the run output")
    return Decoded(session, "".join(text), _finished(last))


def _finished(last) -> bool:
    """A turn is complete only when the stream ends with a `step_finish` whose reason is `stop`.

    The captured OpenCode 2.6.4 streams (docs/plans/143/evidence) end a finished turn this way, and an intermediate
    step ends with `tool-calls`. A cancelled client left `step_start` as its last line. An error event never makes a
    turn complete (`compaction_error` reads the one that is captured): a stream that does not end in
    `step_finish`/`stop` is incomplete, whatever it holds."""
    part = last.get("part") if last else None
    return bool(last) and last.get("type") == "step_finish" and isinstance(part, dict) and part.get("reason") == "stop"


COMPACTION_FAILED = "compaction.failed"


def compaction_error(stdout):
    """The message of the first `compaction.failed` error event of a run stream, or None when there is none.

    The captured event (docs/plans/150/evidence, probe 3) is `{"type": "error", "error": {"type": "compaction.failed",
    "message": "..."}}`. Only whole lines count and a line that is not a JSON object is ignored, so a client that was
    killed in the middle of a line still shows an earlier error. A message that is not text reads as the event type."""
    if not stdout:
        return None
    for line in stdout.split(b"\n")[:-1]:  # the last piece is empty or a partial line
        if COMPACTION_FAILED.encode() not in line:
            continue
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        error = event.get("error") if isinstance(event, dict) and event.get("type") == "error" else None
        if isinstance(error, dict) and error.get("type") == COMPACTION_FAILED:
            message = error.get("message")
            return message if isinstance(message, str) else COMPACTION_FAILED
    return None


CANCEL_EXPORT_SECONDS = 5


def export(config, session, *, cwd, env, cancel, seconds=EXPORT_SECONDS) -> dict:
    """The server's export of one session as a dict. After a cancel it is bounded to 5 s and no longer cancellable."""
    invalid = SessionInvalid("the server did not confirm the session")
    if cancel.is_set():
        cancel, seconds = threading.Event(), min(seconds, CANCEL_EXPORT_SECONDS)
    try:
        done = process.run([str(config.executable), "session", "export", session, "--server", config.server],
                           cwd, env, Limits(seconds=seconds, log_bytes=config.output_bytes),
                           cancel, lambda: None)
    except (OSError, subprocess.SubprocessError, ValueError):
        raise invalid from None
    if done.state != State.COMPLETED or done.code != 0:
        raise invalid
    try:
        data = json.loads(done.stdout)
    except (ValueError, RecursionError):
        raise invalid from None
    if not isinstance(data, dict):
        raise invalid
    return data


def this_turn(data, session, cwd) -> bool:
    """An export is this turn's only when its session id is `session` and its directory is the worktree `cwd`."""
    info = data.get("info") if isinstance(data, dict) else None
    if not isinstance(info, dict) or info.get("id") != session:
        return False
    location = info.get("location")
    directory = location.get("directory") if isinstance(location, dict) else None
    try:
        return isinstance(directory, str) and bool(directory) and os.path.realpath(directory) == os.path.realpath(cwd)
    except (ValueError, OSError):  # a NUL byte or a lone surrogate in the path
        return False


def foreign_models(data, allowed) -> list[str]:
    """Every assistant message model outside `allowed` (`provider/id`), in order and without repeats.

    A model the message does not name properly is listed as `unknown`: it is not shown to be local."""
    messages = data.get("messages") if isinstance(data, dict) else None
    info = data.get("info") if isinstance(data, dict) else None
    models = [info.get("model")] if isinstance(info, dict) and info.get("model") is not None else []
    # a compaction sends the history to a model of its own: a completed one that names a model is checked too
    models += [message.get("model") for message in messages if isinstance(message, dict)
               and (message.get("type") == "assistant"
                    or message.get("type") == "compaction" and message.get("model") is not None)
               ] if isinstance(messages, list) else []
    found = []
    for model in models:
        provider, name = (model.get("providerID"), model.get("id")) if isinstance(model, dict) else (None, None)
        label = f"{provider}/{name}"
        if not (isinstance(provider, str) and isinstance(name, str) and MODEL_LABEL.fullmatch(label)):
            label = "unknown"
        if label not in allowed and label not in found and len(found) < 8:
            found.append(label)
    return found


def shows_models(data) -> bool:
    """The export holds a list of messages, all objects, with at least one assistant message: models can be read."""
    messages = data.get("messages") if isinstance(data, dict) else None
    return (isinstance(messages, list) and all(isinstance(m, dict) for m in messages)
            and any(m.get("type") == "assistant" for m in messages))


def compactions(data) -> int | None:
    """The compaction messages of an export (`type` `compaction`, whatever the status), or `None` when it holds no list
    of messages: the count is then `unknown`."""
    messages = data.get("messages") if isinstance(data, dict) else None
    if not isinstance(messages, list):
        return None
    return sum(1 for m in messages if isinstance(m, dict) and m.get("type") == "compaction")


def _moment(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def terminal(data, session, cwd) -> str | None:
    """The terminal outcome the export shows for this turn, or None when it does not show the turn finished.

    The one terminal evidence of the server, for accepting a proposal and for a retry alike: the export is this turn's
    (`this_turn`), its last message is an `idle` message whose `outcome` is one of `TERMINAL_OUTCOMES`, and
    `info.time.idle` is not earlier than `info.time.busy`. A non-empty outcome proves nothing by itself."""
    if not this_turn(data, session, cwd):
        return None
    messages = data.get("messages")
    last = messages[-1] if isinstance(messages, list) and messages else None
    if not isinstance(last, dict) or last.get("type") != "idle" or last.get("outcome") not in TERMINAL_OUTCOMES:
        return None
    moments = data["info"].get("time")
    busy, idle = (moments.get("busy"), moments.get("idle")) if isinstance(moments, dict) else (None, None)
    return last["outcome"] if _moment(busy) and _moment(idle) and idle >= busy else None


def settled(data, session, cwd) -> bool:
    """The export shows this turn finished (`terminal`). A turn that ended `failed` or `interrupted` is settled too: it
    is finished, not successful (`succeeded` and `confirm` require success)."""
    return terminal(data, session, cwd) is not None


def succeeded(data, session, cwd) -> bool:
    """The export shows this turn finished (`terminal`) with outcome `succeeded`, and `info.outcome` agrees: what every
    captured export of a completed turn shows (docs/plans/150/evidence)."""
    return terminal(data, session, cwd) == "succeeded" and data["info"].get("outcome") == "succeeded"



settled_data = succeeded  # the earlier name


def confirm(config, session, *, cwd, env, data=None):
    """Raise SessionInvalid unless the server shows this turn's session finished with success (`succeeded`). `data` is
    an export already read."""
    invalid = SessionInvalid("the server did not confirm the session")
    if data is None:
        data = export(config, session, cwd=cwd, env=env, cancel=threading.Event())
    if not succeeded(data, session, cwd):
        raise invalid


def run_turn(config, *, argv, cwd, env, cancel, started) -> Exit:
    return process.run(argv, cwd, env, Limits(seconds=config.deadline_seconds, log_bytes=config.output_bytes),
                       cancel, started, stall=config.stall_seconds)
