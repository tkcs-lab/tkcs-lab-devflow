"""Validation of the install metadata: the manifest, the journal and their binding."""

import json
import os
import re
import stat
from pathlib import Path

from tld.install import assets

VERSION_RE = r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+.][0-9A-Za-z.+-]+)?"
HASH_RE = r"^[0-9a-f]{64}$"
_STATE_KEYS = {"version", "digest", "files"}
MAX_BYTES = 1 << 20


class MetadataError(Exception):
    """The metadata is malformed or inconsistent."""


def _is_str(value, pattern: str) -> bool:
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def check_state(obj, what: str) -> dict:
    if not isinstance(obj, dict):
        raise MetadataError(f"{what}: not an object")
    if set(obj) != _STATE_KEYS:
        raise MetadataError(f"{what}: unexpected or missing keys")
    if not _is_str(obj["version"], VERSION_RE):
        raise MetadataError(f"{what}: bad version")
    files = obj["files"]
    if not isinstance(files, dict):
        raise MetadataError(f"{what}: bad file entry (files is not an object)")
    if not files:
        raise MetadataError(f"{what}: bad file entry (files is empty)")
    for path, value in files.items():
        if not (isinstance(path, str) and assets.OWNED.match(path) and _is_str(value, HASH_RE)):
            raise MetadataError(f"{what}: bad file entry {path}")
    if not _is_str(obj["digest"], HASH_RE) or obj["digest"] != assets.digest(files):
        raise MetadataError(f"{what}: digest does not match files")
    return obj


def _load(target, name: str) -> dict | None:
    path = Path(target) / name
    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(mode):
        raise MetadataError(f"{name}: not a regular file")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                raise MetadataError(f"{name}: not a regular file")
            data = f.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise MetadataError(f"{name}: larger than {MAX_BYTES} bytes")
        obj = json.loads(data.decode("utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError) as e:
        raise MetadataError(f"{name}: invalid JSON ({type(e).__name__})") from None
    if not isinstance(obj, dict):
        raise MetadataError(f"{name}: not an object")
    return obj


def state_of(obj: dict) -> dict:
    return {k: obj[k] for k in _STATE_KEYS}


def load_manifest(target) -> dict | None:
    obj = _load(target, assets.MANIFEST)
    if obj is None:
        return None
    if set(obj) != {"schema", "tool", *_STATE_KEYS}:
        raise MetadataError(f"{assets.MANIFEST}: unexpected or missing keys")
    if type(obj["schema"]) is not int or obj["schema"] != assets.MANIFEST_SCHEMA:
        raise MetadataError(f"{assets.MANIFEST}: unsupported schema")
    if obj["tool"] != "tld":
        raise MetadataError(f"{assets.MANIFEST}: unsupported tool")
    check_state(state_of(obj), assets.MANIFEST)
    return obj


def load_journal(target) -> dict | None:
    name = assets.PENDING
    obj = _load(target, name)
    if obj is None:
        return None
    if set(obj) != {"schema", "from", "to", "removing"}:
        raise MetadataError(f"{name}: unexpected or missing keys")
    if type(obj["schema"]) is not int or obj["schema"] != assets.MANIFEST_SCHEMA:
        raise MetadataError(f"{name}: unsupported schema")
    old = None if obj["from"] is None else check_state(obj["from"], f"{name} from")
    new = check_state(obj["to"], f"{name} to")
    expected = sorted(set(old["files"]) - set(new["files"])) if old else []
    if obj["removing"] != expected:
        raise MetadataError(f"{name}: removing does not match from and to")
    return obj


def bind(manifest: dict | None, journal: dict) -> str:
    old, new = journal["from"], journal["to"]
    have = None if manifest is None else state_of(manifest)
    if have == (None if old is None else state_of(old)):
        return "resume"
    if have is not None and have == state_of(new):
        return "finish"
    raise MetadataError("installed state matches neither the previous nor the intended state of the pending apply")
