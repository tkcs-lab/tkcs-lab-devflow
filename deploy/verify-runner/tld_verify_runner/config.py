"""Launcher and client configuration: JSON files with exactly the documented keys."""
from __future__ import annotations

import json
import os
import posixpath
import re
import stat
from dataclasses import dataclass
from pathlib import Path

MIN_SCRATCH = 64 * 1024**2
PATH_CHARS = re.compile(r"[A-Za-z0-9._/-]+")
_IMAGE = re.compile(r"sha256:[0-9a-f]{64}")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
_SLICE = re.compile(r"[A-Za-z0-9_]+\.slice")


class ConfigError(Exception):
    """The configuration file is unreadable, unsafe or invalid."""


@dataclass(frozen=True)
class Unit:
    memory_bytes: int
    processes: int
    cpus: int


@dataclass(frozen=True)
class Max:
    seconds: int
    log_bytes: int
    scratch_bytes: int


@dataclass(frozen=True)
class Mount:
    source: str
    target: str


@dataclass(frozen=True)
class LauncherConfig:
    image: str
    workload_uid: int
    workload_gid: int
    compose_project: str
    compose_service: str
    worktree_root: str
    scratch_root: str
    slice: str
    unit: Unit
    max: Max
    accept_piped_core: bool
    ro_mounts: tuple[Mount, ...]
    python: str
    docker: str
    package_dir: str


@dataclass(frozen=True)
class ClientConfig:
    socket: str
    worktree_root: str
    scratch_root: str
    interpreters: tuple[str, ...]


def safe_path(value: object) -> bool:
    """Absolute, normalized, only the allowed characters, no `..` component, not the root itself."""
    return (isinstance(value, str) and value != "/" and PATH_CHARS.fullmatch(value) is not None
            and posixpath.isabs(value) and posixpath.normpath(value) == value and "//" not in value and ".." not in value.split("/"))


def _parents_problem(path: Path, owners: set[int]) -> str | None:
    """The rule of the package directory for the parents of the launcher configuration: each one a directory (never
    a link) of an allowed owner that group and others cannot write, unless it carries the sticky bit."""
    for parent in reversed(Path(os.path.abspath(path)).parents):
        try:
            info = os.lstat(parent)
        except OSError as error:
            return f"a parent directory of the configuration file cannot be inspected: {error.strerror}"
        if not stat.S_ISDIR(info.st_mode):
            return "a parent directory of the configuration file is a link or not a directory"
        if info.st_uid not in owners:
            return "a parent directory of the configuration file is not owned by root"
        if info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX:
            return "a parent directory of the configuration file is group- or world-writable"
    return None


def _read(path: Path, *, launcher: bool, require_root: bool = True) -> dict:
    if launcher:
        # Tests (`require_root=False`) may keep the file and its directories under their own user.
        problem = _parents_problem(path, {0} if require_root else {0, os.getuid()})
        if problem is not None:
            raise ConfigError(problem)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    except OSError as error:
        raise ConfigError(f"cannot open the configuration file: {error.strerror}") from error
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ConfigError("the configuration is not a regular file")
        if launcher and info.st_mode & 0o022:
            raise ConfigError("the configuration file is group- or world-writable")
        if launcher and require_root and info.st_uid != 0:
            raise ConfigError("the configuration file is not owned by root")
        try:
            data = json.loads(handle.read())
        except (ValueError, OSError, RecursionError) as error:
            raise ConfigError("the configuration file is not valid JSON") from error
    if not isinstance(data, dict):
        raise ConfigError("the configuration must be a JSON object")
    return data


def _keys(data: object, names: tuple[str, ...], what: str) -> dict:
    if not isinstance(data, dict):
        raise ConfigError(f"{what} must be an object")
    if set(data) != set(names):
        raise ConfigError(f"{what} has unknown or missing keys")
    return data


def _int(value: object, what: str, *, minimum: int = 1) -> int:
    if type(value) is not int or value < minimum:
        raise ConfigError(f"{what} must be an integer of at least {minimum}")
    return value


def _path(value: object, what: str) -> str:
    if not safe_path(value):
        raise ConfigError(f"{what} must be a safe absolute normalized path")
    return value  # type: ignore[return-value]


def _name(value: object, what: str) -> str:
    if not isinstance(value, str) or _NAME.fullmatch(value) is None:
        raise ConfigError(f"{what} is not a valid name")
    return value


def load(path: str | Path, require_root: bool = True) -> LauncherConfig:
    data = _keys(_read(Path(path), launcher=True, require_root=require_root),
                 ("image", "workload_uid", "workload_gid", "compose_project", "compose_service", "worktree_root",
                  "scratch_root", "slice", "unit", "max", "accept_piped_core", "ro_mounts", "python", "docker",
                  "package_dir"), "the configuration")
    if not isinstance(data["image"], str) or _IMAGE.fullmatch(data["image"]) is None:
        raise ConfigError("image must be sha256:<64 hex>")
    if not isinstance(data["slice"], str) or _SLICE.fullmatch(data["slice"]) is None:
        raise ConfigError("slice must be <name>.slice with no dash in the name")
    if type(data["accept_piped_core"]) is not bool:
        raise ConfigError("accept_piped_core must be a boolean")
    unit = _keys(data["unit"], ("memory_bytes", "processes", "cpus"), "unit")
    limit = _keys(data["max"], ("seconds", "log_bytes", "scratch_bytes"), "max")
    mounts = data["ro_mounts"]
    if not isinstance(mounts, list):
        raise ConfigError("ro_mounts must be a list")
    parsed = []
    for item in mounts:
        item = _keys(item, ("source", "target"), "an ro_mounts entry")
        parsed.append(Mount(_path(item["source"], "ro_mounts source"), _path(item["target"], "ro_mounts target")))
    config = LauncherConfig(
        image=data["image"],
        workload_uid=_int(data["workload_uid"], "workload_uid"),
        workload_gid=_int(data["workload_gid"], "workload_gid"),
        compose_project=_name(data["compose_project"], "compose_project"),
        compose_service=_name(data["compose_service"], "compose_service"),
        worktree_root=_path(data["worktree_root"], "worktree_root"),
        scratch_root=_path(data["scratch_root"], "scratch_root"),
        slice=data["slice"],
        unit=Unit(*(_int(unit[k], f"unit.{k}") for k in ("memory_bytes", "processes", "cpus"))),
        max=Max(*(_int(limit[k], f"max.{k}") for k in ("seconds", "log_bytes", "scratch_bytes"))),
        accept_piped_core=data["accept_piped_core"],
        ro_mounts=tuple(parsed),
        python=_path(data["python"], "python"),
        docker=_path(data["docker"], "docker"),
        package_dir=_path(data["package_dir"], "package_dir"),
    )
    if config.max.scratch_bytes < MIN_SCRATCH:
        raise ConfigError("max.scratch_bytes is below the 64 MiB minimum")
    return config


def load_client(path: str | Path) -> ClientConfig:
    data = _keys(_read(Path(path), launcher=False), ("socket", "worktree_root", "scratch_root", "interpreters"),
                 "the client configuration")
    interpreters = data["interpreters"]
    if not isinstance(interpreters, list):
        raise ConfigError("interpreters must be a list")
    return ClientConfig(
        socket=_path(data["socket"], "socket"),
        worktree_root=_path(data["worktree_root"], "worktree_root"),
        scratch_root=_path(data["scratch_root"], "scratch_root"),
        interpreters=tuple(_path(item, "interpreters entry") for item in interpreters),
    )
