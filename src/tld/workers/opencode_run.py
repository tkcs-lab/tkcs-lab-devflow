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
    session, text = None, []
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
        if event.get("type") == "text" and part is not None:
            if not isinstance(part.get("text"), str):
                raise _malformed()
            text.append(part["text"])
    if session is None:
        raise SessionMissing("no session identifier in the run output")
    return Decoded(session, "".join(text))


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
    location = info.get("location")
    directory = location.get("directory") if isinstance(location, dict) else None
    if not isinstance(directory, str) or os.path.realpath(directory) != os.path.realpath(cwd):
        raise invalid


def run_turn(config, *, argv, cwd, env, cancel, started) -> Exit:
    return process.run(argv, cwd, env, Limits(seconds=config.deadline_seconds, log_bytes=config.output_bytes),
                       cancel, started, stall=config.stall_seconds)
