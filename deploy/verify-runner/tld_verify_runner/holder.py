"""The holder: keeps the trees of one job in its volume and never runs repository code (plan 153, section 3.4).

It reads the import (`D`... `E`), unpacks it under `<stage>/project` and `<stage>/home`, creates `<stage>/tmp`,
sends `K`, waits for `G`, rescans and sends the complete export (`P`... `Q`), or `N` with one reason line when an
entry is refused. Any other problem is `F` with one reason line.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import BinaryIO

from . import wire
from .tree import Caps, TreeError, delta, unpack

STAGE = Path("/stage")
REASON_BYTES = 200
_STAGE_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def reason_line(text: str) -> bytes:
    """One printable ASCII line of at most 200 bytes."""
    line = "".join(char if " " <= char <= "~" else "?" for char in text)
    return line[:REASON_BYTES].encode("ascii")


class _Counting:
    """A writer that remembers whether any export byte went out."""

    def __init__(self, inner: wire.FrameWriter):
        self.inner = inner
        self.written = 0

    def write(self, data: bytes) -> int:
        self.written += len(data)
        return self.inner.write(data)

    def flush(self) -> None:
        self.inner.flush()


def _send_quietly(stream: BinaryIO, kind: bytes, payload: bytes = b"") -> None:
    try:
        wire.send(stream, kind, payload)
    except (OSError, wire.ProtocolError):
        pass


def serve(stage: Path, stdin: BinaryIO, stdout: BinaryIO, caps: Caps) -> int:
    """Run one job's holder side; return the process exit status (0 after an export or a refusal)."""
    fds: list[int] = []
    try:
        stage_fd = os.open(stage, _STAGE_FLAGS)
        fds.append(stage_fd)
        roots: dict[str, int] = {}
        for name in ("project", "home", "tmp"):
            os.mkdir(name, 0o700, dir_fd=stage_fd)
            if name != "tmp":
                roots[name] = os.open(name, _STAGE_FLAGS, dir_fd=stage_fd)
                fds.append(roots[name])
        try:
            manifest = unpack(wire.FrameReader(stdin, wire.IMPORT_DATA, wire.IMPORT_END), roots, caps)
        except (TreeError, wire.ProtocolError) as error:
            _send_quietly(stdout, wire.FAILURE, reason_line(f"import refused: {error}"))
            return 1
        except OSError as error:
            _send_quietly(stdout, wire.FAILURE, reason_line(f"import failed: {error.strerror or error}"))
            return 1
        wire.send(stdout, wire.READY)
        try:
            frame = wire.recv(stdin)
        except wire.ProtocolError:
            return 1
        if frame is None or frame[0] == wire.ABORT:
            return 1
        if frame[0] != wire.EXPORT_NOW:
            _send_quietly(stdout, wire.FAILURE, reason_line("holder: unexpected frame"))
            return 1
        writer = _Counting(wire.FrameWriter(stdout, wire.EXPORT_DATA))
        try:
            delta(writer, manifest, roots, caps)
        except TreeError as error:
            if writer.written:
                # P frames are out: a refusal would break the sequence of 3.2, so this is a runner failure.
                _send_quietly(stdout, wire.FAILURE, reason_line(f"export failed: {error}"))
                return 1
            wire.send(stdout, wire.EXPORT_REFUSED, reason_line(f"export refused: {error}"))
            return 0
        wire.send(stdout, wire.EXPORT_END)
        return 0
    except (OSError, wire.ProtocolError) as error:
        _send_quietly(stdout, wire.FAILURE, reason_line(f"holder failed: {type(error).__name__}"))
        return 1
    finally:
        for fd in fds:
            os.close(fd)


def main(argv: list[str] | None = None) -> int:
    """`holder <scratch_bytes>`: serve one job with `/stage` on standard input and output."""
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1 or not (args[0].isascii() and args[0].isdigit()) or args[0].startswith("0"):
        _send_quietly(sys.stdout.buffer, wire.FAILURE, reason_line("holder: usage: holder SCRATCH_BYTES"))
        return 2
    return serve(STAGE, sys.stdin.buffer, sys.stdout.buffer, Caps(bytes=int(args[0])))
