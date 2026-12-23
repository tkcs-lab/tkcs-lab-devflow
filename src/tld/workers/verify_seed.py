"""The offline verification seed (plan 150, section 3.2): a pinned directory copied for every verification command.

Layout: `bin/prepare-repo`, `bin/prepare-env`, `wheels/`, `cache/`, `base/`. Command line: `digest <dir>`.
"""
from __future__ import annotations

import hashlib
import os
import stat
import sys
from pathlib import Path

from tld.workers.repository import Blocked, NeedsHuman

MISMATCH = "verify seed: digest differs from verify_seed_sha256"


def _files(root):
    """Every regular file as (relative path, mode 0o755|0o644, absolute path); a link or special file raises Blocked."""
    found = []

    def walk(directory, prefix):
        with os.scandir(directory) as entries:
            for entry in entries:
                info = entry.stat(follow_symlinks=False)
                relative = f"{prefix}{entry.name}"
                if stat.S_ISDIR(info.st_mode):
                    walk(entry.path, relative + "/")
                elif stat.S_ISREG(info.st_mode):
                    found.append((relative, 0o755 if info.st_mode & stat.S_IXUSR else 0o644, entry.path))
                else:
                    raise Blocked(f"verify seed: {relative} is a link or special file")

    if not stat.S_ISDIR(os.lstat(root).st_mode):
        raise Blocked("verify seed: not a directory")
    walk(root, "")
    return sorted(found)


def _sha(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise Blocked("verify seed: a file changed while it was read")
        digest = hashlib.sha256()
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def digest(path) -> str:
    """SHA-256 over sorted lines `<relpath>\\0<755|644>\\0<sha256>\\n` of every regular file."""
    total = hashlib.sha256()
    for relative, mode, absolute in _files(path):
        total.update(f"{relative}\0{mode:o}\0{_sha(absolute)}\n".encode())
    return total.hexdigest()


def copy(source, target, expected) -> None:
    """Copy `source` to the new directory `target`, writable by the controller, and compare its digest."""
    target = Path(target)
    files = _files(source)
    target.mkdir(mode=0o700)
    for relative, mode, absolute in files:
        destination = target / relative
        destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(absolute, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise Blocked(f"verify seed: {relative} is a link or special file")
            out = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(out, "wb") as sink:
                while chunk := handle.read(1 << 20):
                    sink.write(chunk)
        os.chmod(destination, mode)
    if digest(target) != expected:
        raise NeedsHuman(MISMATCH)


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2 or argv[0] != "digest":
        print("usage: python -m tld.workers.verify_seed digest <dir>", file=sys.stderr)
        return 2
    try:
        print(digest(argv[1]))
    except (Blocked, OSError) as error:
        print(f"verify_seed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
