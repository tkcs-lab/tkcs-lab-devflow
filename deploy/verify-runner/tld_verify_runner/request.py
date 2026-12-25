"""Validation of the request header (plan 153, section 3.3). A refusal names the rule, never the value."""
from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping

from .config import MIN_SCRATCH, PATH_CHARS, LauncherConfig

ENV_NAMES = frozenset("HOME PATH LANG TMPDIR GIT_ALLOW_PROTOCOL OPENSPEC_TELEMETRY CI TLD_VERIFY_SEED TLD_CACHE_DIR "
                      "PIP_NO_INDEX PIP_FIND_LINKS TLD_WORKER_LIMITS".split())
LIMIT_KEYS = ("seconds", "log_bytes", "memory_bytes", "scratch_bytes", "processes", "cpus")
HEADER_KEYS = ("v", "shape", "project", "home", "argv", "env", "limits")
MAX_PATH = 4096
MAX_ARGV = 1000
MAX_ARGV_BYTES = 131072
MAX_ENV_VALUE = 4096
_WORD = r"[A-Za-z0-9_]+"


class Refused(Exception):
    """The request breaks a rule; the message names the rule only."""


@dataclass(frozen=True)
class Limits:
    seconds: int
    log_bytes: int
    memory_bytes: int
    scratch_bytes: int
    processes: int
    cpus: int


@dataclass(frozen=True)
class Request:
    v: int
    shape: str
    project: str
    home: str
    argv: tuple[str, ...]
    env: Mapping[str, str]
    limits: Limits


def _fail(rule: str):
    raise Refused(rule)


def _encode(text: str) -> bytes | None:
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError:
        return None


def _is_int(value: object) -> bool:
    return type(value) is int


def _check_path(value: object, what: str) -> str:
    if (not isinstance(value, str) or not value.startswith("/") or posixpath.normpath(value) != value
            or "//" in value or ".." in value.split("/")):
        _fail(f"{what}: not an absolute normalized path")
    if len(value) > MAX_PATH:
        _fail(f"{what}: too long")
    if PATH_CHARS.fullmatch(value) is None:
        _fail(f"{what}: character outside the allowed set")
    return value


def _check_paths(data: dict, config: LauncherConfig) -> None:
    project = _check_path(data["project"], "project")
    home = _check_path(data["home"], "home")
    scratch = re.escape(config.scratch_root)
    if data["shape"] == "tree":
        if re.fullmatch(rf"{scratch}/tld-(verify|retire|final)-{_WORD}/(project|tree)", project) is None:
            _fail("project: not a tree path of the runner")
        sibling = re.fullmatch(rf"{scratch}/tld-verify-{_WORD}/project", project) is not None
        if not ((sibling and home == posixpath.dirname(project) + "/runtime")
                or re.fullmatch(rf"{scratch}/tld-offline-{_WORD}", home)):
            _fail("home: not the home of a tree request")
        return
    prefix = config.worktree_root + "/"
    rest = project[len(prefix):] if project.startswith(prefix) else ""
    if len(rest.split("/")) != 2:
        _fail("project: not a worktree path of the runner")
    if re.fullmatch(rf"{scratch}/tld-worktree-seed-{_WORD}", home) is None:
        _fail("home: not the home of a worktree request")
    expected = ["/bin/sh", "-ec", 'cd -- "$1" && exec "$2"', "prepare", project, home + "/seed/bin/prepare-env"]
    if data["argv"] != expected:
        _fail("argv: not the worktree preparation call")


def _check_argv(argv: object) -> tuple[str, ...]:
    if not isinstance(argv, list) or not 1 <= len(argv) <= MAX_ARGV:
        _fail("argv: wrong number of arguments")
    if not all(isinstance(item, str) for item in argv):
        _fail("argv: not a list of strings")
    if any("\0" in item for item in argv):
        _fail("argv: NUL byte")
    sizes = [_encode(item) for item in argv]
    if None in sizes:
        _fail("argv: not encodable")
    total = sum(len(item) for item in sizes)  # type: ignore[arg-type]
    if total > MAX_ARGV_BYTES:
        _fail("argv: too large")
    if "=" in argv[0]:
        _fail("argv: first argument holds '='")
    return tuple(argv)


def _check_env(env: object, home: str) -> Mapping[str, str]:
    if not isinstance(env, dict):
        _fail("env: not an object")
    for name, value in env.items():
        if name not in ENV_NAMES:
            _fail("env: name outside the allowed list")
        if not isinstance(value, str) or "\0" in value:
            _fail("env: value is not a string without NUL")
        encoded = _encode(value)
        if encoded is None:
            _fail("env: value not encodable")
        if len(encoded) > MAX_ENV_VALUE:
            _fail("env: value too large")
    if any(env.get(name) != home for name in ("HOME", "TMPDIR")):
        _fail("env: HOME and TMPDIR must be set and equal home")
    return MappingProxyType(dict(env))


def _check_limits(raw: object, config: LauncherConfig) -> Limits:
    if not isinstance(raw, dict) or set(raw) != set(LIMIT_KEYS):
        _fail("limits: unknown or missing keys")
    if not all(_is_int(raw[key]) and raw[key] > 0 for key in LIMIT_KEYS):
        _fail("limits: not positive integers")
    limits = Limits(**raw)
    for key in ("memory_bytes", "processes", "cpus"):
        if getattr(limits, key) != getattr(config.unit, key):
            _fail(f"limits: {key} differs from the configured unit")
    for key in ("seconds", "log_bytes", "scratch_bytes"):
        if getattr(limits, key) > getattr(config.max, key):
            _fail(f"limits: {key} above the configured maximum")
    if limits.scratch_bytes < MIN_SCRATCH:
        _fail("limits: scratch_bytes below the minimum")
    return limits


def validate(data: object, config: LauncherConfig) -> Request:
    """The request, or `Refused`. Nothing is corrected or shortened."""
    if not isinstance(data, dict) or set(data) != set(HEADER_KEYS):
        _fail("header: unknown or missing keys")
    if not _is_int(data["v"]) or data["v"] != 1:
        _fail("header: unsupported version")
    if data["shape"] not in ("tree", "worktree"):
        _fail("header: unknown shape")
    _check_paths(data, config)
    argv = _check_argv(data["argv"])
    env = _check_env(data["env"], data["home"])
    limits = _check_limits(data["limits"], config)
    return Request(1, data["shape"], data["project"], data["home"], argv, env, limits)
