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
EXPORT_SECONDS = 60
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
    step ends with `tool-calls`. A cancelled client left `step_start` as its last line. No error event was captured, so
    none is decoded here: a stream that does not end in `step_finish`/`stop` is incomplete, whatever it holds."""
    part = last.get("part") if last else None
    return bool(last) and last.get("type") == "step_finish" and isinstance(part, dict) and part.get("reason") == "stop"


def confirm(config, session, *, cwd, env):
    invalid = SessionInvalid("the server did not confirm the session")
    try:
        done = process.run([str(config.executable), "session", "export", session, "--server", config.server],
                           cwd, env, Limits(seconds=EXPORT_SECONDS, log_bytes=config.output_bytes),
                           threading.Event(), lambda: None)
    except (OSError, subprocess.SubprocessError, ValueError):
        raise invalid from None
    if done.state != State.COMPLETED or done.code != 0:
        raise invalid
    try:
        data = json.loads(done.stdout)
    except (ValueError, RecursionError):
        raise invalid from None
    info = data.get("info") if isinstance(data, dict) else None
    if not isinstance(info, dict) or info.get("id") != session:
        raise invalid
    if info.get("outcome") != "succeeded":  # the captured export of a completed turn reads `succeeded`
        raise invalid
    location = info.get("location")
    directory = location.get("directory") if isinstance(location, dict) else None
    if not isinstance(directory, str) or os.path.realpath(directory) != os.path.realpath(cwd):
        raise invalid


def run_turn(config, *, argv, cwd, env, cancel, started) -> Exit:
    return process.run(argv, cwd, env, Limits(seconds=config.deadline_seconds, log_bytes=config.output_bytes),
                       cancel, started, stall=config.stall_seconds)
