"""Native OpenCode configuration and the append-only journal (plan 143, sections 3.4 and 3.4b)."""
import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from tld.plan.local import Invalid, safe_text, unique
from tld.workers.progress import Limits as SupervisionLimits
from tld.workers.repository import Blocked

MAX_CONFIG = 65536
MAX_JOURNAL = 64 * 1024 * 1024
MAX_FIELD = 256
LEVELS = ("fast", "standard", "strong")
AGENT_KEYS = ("implement", "review")
REQUIRED = ("version", "server", "executable", "opencode_version", "models", "local_models", "agents",
            "worktree_root", "assets_dir", "verify_path", "deadline_seconds", "stall_seconds", "verify_seconds",
            "runner")
OPTIONAL = ("output_bytes", "max_parallel", "dir_flag", "verify_seed", "verify_seed_sha256", "supervision")
SUPERVISION_MODES = ("record", "enforce")
SUPERVISION_NUMBERS = ("no_progress_requests", "no_progress_seconds", "repeat_reads", "repeat_failures",
                       "assess_seconds", "inspect_requests", "inspect_compactions", "oversized_read_bytes",
                       "phase_max_requests", "phase_max_seconds", "phase_max_output_tokens")
PATH_KEYS = ("executable", "worktree_root", "assets_dir")
SECONDS_KEYS = ("deadline_seconds", "stall_seconds", "verify_seconds")

# Typed turn outcomes after which the OpenCode server may still be running the turn: the controller killed or lost
# the client (cancel, timeout, stall, output cap, a failed client exit) or could not confirm what the turn did
# (incomplete, session_missing, session_invalid). A dead client says nothing about the server's turn. `unsettled` is a
# turn whose export never showed it finished (plan 150, section 3.5).
POSSIBLY_ACTIVE = ("cancelled", "timed_out", "stalled", "output_limit", "incomplete", "session_missing",
                   "session_invalid", "failed", "unsettled")
EVENTS = ("worktree", "turn.start", "session", "turn.end", "attempt.abandoned", "resume", "supervision")
ROLES = ("implement", "review", "role", "helper")
JOURNAL_KEYS = ("v", "ts", "event", "run", "task", "attempt", "role", "session", "phase", "outcome",
                "revision", "worktree")
JOURNAL_STRINGS = ("run", "task", "session", "phase", "outcome", "revision", "worktree")


@dataclass(frozen=True)
class NativeConfig:
    version: int
    server: str
    executable: Path
    opencode_version: str
    models: dict
    local_models: tuple
    agents: dict
    worktree_root: Path
    assets_dir: Path
    verify_path: str
    deadline_seconds: int
    stall_seconds: int
    verify_seconds: int
    output_bytes: int
    max_parallel: int
    dir_flag: bool
    verify_seed: Path | None = None
    verify_seed_sha256: str | None = None
    supervision: SupervisionLimits | None = None  # None: no `supervision` key, the monitor runs with its defaults
    # the administrator-provisioned runner that runs every command holding repository content (`worker-verify` mode of
    # docs/guides/opencode-workers.md); a controller without one refuses to start
    runner: Path | None = None


def _invalid(key):
    return Blocked(f"native config: {key} is missing or invalid")


def _int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _text(value):
    return isinstance(value, str) and safe_text(value) and value == value.strip() and "\n" not in value


def _inside(path, parent):
    return path == parent or parent in path.parents


def _outside(path, roots):
    resolved = Path(path).resolve()
    return not any(_inside(resolved, Path(root).resolve()) for root in roots)


def _apart(path, roots):
    """Outside every root and not an ancestor of one (resolved paths)."""
    resolved = Path(path).resolve()
    return not any(_inside(resolved, root) or _inside(root, resolved) for root in map(lambda r: Path(r).resolve(), roots))


def _read(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError as error:
        raise Blocked(f"native config: cannot read the file: {error.strerror or error}") from error
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_CONFIG:
            raise Blocked("native config: the file must be a regular file of at most 65536 bytes")
        raw = b""
        while len(raw) <= MAX_CONFIG:
            chunk = os.read(fd, MAX_CONFIG + 1 - len(raw))
            if not chunk:
                break
            raw += chunk
    except OSError as error:
        raise Blocked(f"native config: cannot read the file: {error.strerror or error}") from error
    finally:
        os.close(fd)
    if len(raw) > MAX_CONFIG:
        raise Blocked("native config: the file must be a regular file of at most 65536 bytes")
    return raw


def _server(value):
    bad = Blocked("native config: the server must be an http loopback address")
    if not isinstance(value, str):
        raise _invalid("server")
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError as error:
        raise bad from error
    if (parts.scheme != "http" or parts.hostname not in ("127.0.0.1", "localhost") or not port
            or parts.path or parts.query or parts.fragment or parts.username or parts.password
            or value != f"http://{parts.hostname}:{port}"):
        raise bad
    return value


def _range(data, key, low, high, default=None):
    value = data.get(key, default)
    if not _int(value) or not low <= value <= high:
        raise _invalid(key)
    return value


def _seed(data, project, state, worktree_root, verify_path):
    """`verify_seed` and `verify_seed_sha256`: both or neither; the directory lies apart from the checkout, the state, the worktree root and verify_path."""
    if ("verify_seed" in data) != ("verify_seed_sha256" in data):
        raise Blocked("native config: verify_seed and verify_seed_sha256 are given together or not at all")
    if "verify_seed" not in data:
        return None, None
    value, sha = data["verify_seed"], data["verify_seed_sha256"]
    roots = (project, state, worktree_root, *verify_path.split(":"))
    if (not isinstance(value, str) or not value or "\0" in value or not os.path.isabs(value)
            or not _apart(value, roots)):
        raise Blocked("native config: verify_seed must be an absolute directory outside the checkout, the controller "
                      "state, the worktree root and verify_path")
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise _invalid("verify_seed_sha256")
    return Path(value), sha


def _runner(value, project, state, worktree_root):
    """The runner: an absolute path apart from the checkout, the state and the worktree root (where a worker or the
    server could replace it). Whether it exists and is executable is checked before any ledger (`native_preflight`)."""
    roots = (project, state, worktree_root)
    if (not isinstance(value, str) or not value or "\0" in value or not os.path.isabs(value)
            or not _apart(value, roots)):
        raise Blocked("native config: runner must be an absolute path outside the checkout, the controller state and "
                      "the worktree root")
    return Path(value)


def checked_runner(config, *, project, state) -> Path:
    """The resolved runner of `config`, or Blocked: there is no fallback and no override (docs/guides/opencode-workers.md,
    "Administrator-provisioned runner"). A native controller and the native entry both call it before any work."""
    if config.runner is None:
        raise Blocked("native execution requires an administrator-provisioned runner (runner in the native config)")
    given = Path(config.runner)
    try:
        resolved = given.resolve(strict=True)
    except (OSError, RuntimeError):
        raise Blocked("native runner: the administrator-provisioned runner does not exist") from None
    places = (project, state, config.worktree_root)
    if (not given.is_absolute() or not resolved.is_file() or not os.access(resolved, os.X_OK)
            or any(resolved.is_relative_to(Path(place).resolve()) for place in places)):
        raise Blocked("native runner: the administrator-provisioned runner must be an executable file outside the "
                      "checkout, the controller state and the worktree root")
    return resolved


def _supervision(data, opencode_version):
    """The optional `supervision` object (plan 150, section 3.6): `mode`, `probed_opencode_version` and positive integers.

    `enforce` needs `probed_opencode_version` equal to the configured `opencode_version`."""
    if not isinstance(data, dict):
        raise _invalid("supervision")
    for key in data:
        if key not in ("mode", "probed_opencode_version", *SUPERVISION_NUMBERS):
            raise _invalid(f"supervision.{key}")
    mode = data.get("mode", "record")
    if mode not in SUPERVISION_MODES:
        raise _invalid("supervision.mode")
    probed = data.get("probed_opencode_version")
    if "probed_opencode_version" in data and not _text(probed):
        raise _invalid("supervision.probed_opencode_version")
    numbers = {}
    for key in SUPERVISION_NUMBERS:
        if key in data:
            if not _int(data[key]) or data[key] < 1:
                raise _invalid(f"supervision.{key}")
            numbers[key] = data[key]
    if mode == "enforce" and probed != opencode_version:
        raise Blocked("native config: supervision mode enforce needs probed_opencode_version equal to "
                      "opencode_version")
    return SupervisionLimits(mode=mode, **numbers)


def load(path, *, project, state):
    if not _outside(path, (project, state)):
        raise Blocked("native config: the file must lie outside the checkout and the controller state")
    raw = _read(path)
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    except (UnicodeDecodeError, ValueError, Invalid, RecursionError) as error:
        raise Blocked(f"native config: the file is not valid JSON with unique keys: {error}") from error
    if not isinstance(data, dict):
        raise _invalid("file")
    for key in data:
        if key not in REQUIRED and key not in OPTIONAL:
            raise _invalid(key)
    for key in REQUIRED:
        if key not in data:
            raise _invalid(key)
    if not _int(data["version"]) or data["version"] != 1:
        raise _invalid("version")
    server = _server(data["server"])
    if not _text(data["opencode_version"]):
        raise _invalid("opencode_version")
    models = data["models"]
    if not isinstance(models, dict) or set(models) != set(LEVELS) or not all(_text(m) for m in models.values()):
        raise _invalid("models")
    local = data["local_models"]
    if not isinstance(local, list) or not local or not all(_text(m) for m in local):
        raise _invalid("local_models")
    for level in LEVELS:
        if models[level] not in local:
            raise Blocked(f"native config: model {models[level]} for level {level} is not listed in local_models")
    agents = data["agents"]
    if not isinstance(agents, dict) or set(agents) != set(AGENT_KEYS) or not all(_text(a) for a in agents.values()):
        raise _invalid("agents")
    paths = {}
    for key in PATH_KEYS:
        value = data[key]
        if (not isinstance(value, str) or not value or "\0" in value or not os.path.isabs(value)
                or not _apart(value, (project, state))):
            raise Blocked(f"native config: {key} must be an absolute path outside the checkout and the controller state")
        paths[key] = Path(value)
    verify_path = data["verify_path"]
    if (not _text(verify_path)
            or not all(os.path.isabs(item) and _apart(item, (project, state, paths["worktree_root"]))
                       for item in verify_path.split(":"))):
        raise _invalid("verify_path")
    seconds = {key: _range(data, key, 60, 14400) for key in SECONDS_KEYS}
    output_bytes = _range(data, "output_bytes", 1048576, 67108864, 16777216)
    max_parallel = _range(data, "max_parallel", 1, 2, 1)
    dir_flag = data.get("dir_flag", False)
    if not isinstance(dir_flag, bool):
        raise _invalid("dir_flag")
    if dir_flag and data["opencode_version"] == "2.6.4":
        raise Blocked("native config: dir_flag is not supported by OpenCode 2.6.4 (it has no --dir)")
    seed, seed_sha = _seed(data, project, state, paths["worktree_root"], verify_path)
    supervision = _supervision(data["supervision"], data["opencode_version"]) if "supervision" in data else None
    runner = _runner(data["runner"], project, state, paths["worktree_root"])
    return NativeConfig(1, server, paths["executable"], data["opencode_version"], dict(models), tuple(local),
                        dict(agents), paths["worktree_root"], paths["assets_dir"], verify_path,
                        seconds["deadline_seconds"], seconds["stall_seconds"], seconds["verify_seconds"],
                        output_bytes, max_parallel, dir_flag, seed, seed_sha, supervision, runner)


def _check(record):
    if not isinstance(record, dict):
        raise Blocked("native journal: a record must be an object")
    for key in record:
        if key not in JOURNAL_KEYS:
            raise Blocked(f"native journal: unknown key {key}")
    if not _int(record.get("v")) or record["v"] != 1:
        raise Blocked("native journal: v must be 1")
    if record.get("event") not in EVENTS:
        raise Blocked("native journal: event is missing or invalid")
    for key in ("ts", "attempt"):
        if key in record and (not _int(record[key]) or record[key] < 0):
            raise Blocked(f"native journal: {key} must be a non-negative integer")
    if "role" in record and record["role"] not in ROLES:
        raise Blocked("native journal: role is invalid")
    for key in JOURNAL_STRINGS:
        value = record.get(key)
        if value is not None and not (isinstance(value, str) and safe_text(value) and len(value) <= MAX_FIELD
                                      and "\n" not in value and "\t" not in value):
            raise Blocked(f"native journal: {key} must be short safe text or null")
    for key in ("outcome", "phase"):
        if record.get(key) is not None and not re.fullmatch(r"[a-z0-9_.-]{1,64}", record[key]):
            raise Blocked(f"native journal: {key} must be a typed word or null")
    if record.get("worktree") is not None and not os.path.isabs(record["worktree"]):
        raise Blocked("native journal: worktree must be an absolute path")
    revision = record.get("revision")
    if revision is not None and not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise Blocked("native journal: revision must be 40 hex characters or null")
    if "worktree" in record and record["event"] != "worktree":
        raise Blocked("native journal: worktree belongs to the worktree event only")


def read(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return []
    except OSError as error:
        raise Blocked(f"native journal: {error.strerror or error}") from error
    try:
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise Blocked("native journal: not a regular file")
            raw = handle.read(MAX_JOURNAL + 1)
        if len(raw) > MAX_JOURNAL:
            raise Blocked("native journal: the file is too large")
    except OSError as error:
        raise Blocked(f"native journal: {error.strerror or error}") from error
    records = []
    for number, line in enumerate(raw.split(b"\n"), 1):
        if not line:
            continue
        try:
            record = json.loads(line.decode("utf-8"), object_pairs_hook=unique)
            _check(record)
        except (UnicodeDecodeError, ValueError, Invalid, RecursionError) as error:
            raise Blocked(f"native journal: malformed line {number}") from error
        except Blocked as error:
            raise Blocked(f"{error} (line {number})") from error
        records.append(record)
    return records


def append(path, record):
    _check(record)
    try:
        line = (json.dumps(record, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                     0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
                raise Blocked("native journal: not a regular file of this user")
            if info.st_mode & 0o077:
                os.fchmod(fd, 0o600)
            if os.write(fd, line) != len(line):
                raise Blocked("native journal: short write")
            os.fsync(fd)
        finally:
            os.close(fd)
    except (OSError, ValueError) as error:
        raise Blocked(f"native journal: {getattr(error, 'strerror', None) or error}") from error
