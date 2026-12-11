"""Private, atomic execution records and a per-approval controller lock."""
from __future__ import annotations

import fcntl
import json
import os
import stat
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

from tld.workers.repository import Blocked


class Ledger:
    def __init__(self, path, data):
        self.path, self.data = path, data

    @classmethod
    @contextmanager
    def open(cls, state: Path, approval_id: str):
        root = state / f"implement-{approval_id}"
        root.mkdir(mode=0o700, exist_ok=True)
        info = root.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise Blocked("implementation state must be a private controller directory")
        fd = os.open(root / "lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "r+") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Blocked("another controller owns this execution ledger") from None
            path = root / "ledger.json"
            yield cls(path, json.loads(path.read_bytes()) if path.exists() else {})

    def save(self, **fields):
        self.data.update(fields)
        with NamedTemporaryFile(dir=self.path.parent, delete=False) as file:
            temp = Path(file.name)
            try:
                file.write(json.dumps(self.data, indent=2, ensure_ascii=True).encode() + b"\n")
                file.flush()
                os.fsync(file.fileno())
                os.replace(temp, self.path)
            finally:
                temp.unlink(missing_ok=True)
        fd = os.open(self.path.parent, os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
