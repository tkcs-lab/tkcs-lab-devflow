"""Framed messages between client, launcher and holder: one type byte, four bytes big-endian length, payload."""
from __future__ import annotations

import struct
from typing import Any, BinaryIO

MAX_PAYLOAD = 1 << 20
MIB = 1024**2
REASON_BYTES = 200

HEADER = b"H"
READY = b"K"
IMPORT_DATA = b"D"
IMPORT_END = b"E"
STDOUT = b"O"
STDERR = b"X"
RESULT = b"R"
EXPORT_NOW = b"G"
EXPORT_DATA = b"P"
EXPORT_END = b"Q"
EXPORT_REFUSED = b"N"
CLEANED = b"C"
ABORT = b"A"
FAILURE = b"F"

TYPES = frozenset({HEADER, READY, IMPORT_DATA, IMPORT_END, STDOUT, STDERR, RESULT, EXPORT_NOW, EXPORT_DATA,
                   EXPORT_END, EXPORT_REFUSED, CLEANED, ABORT, FAILURE})
EMPTY_TYPES = frozenset({READY, IMPORT_END, EXPORT_NOW, EXPORT_END, CLEANED, ABORT})
_PREFIX = struct.Struct(">cI")


class ProtocolError(Exception):
    """A malformed, truncated or oversized frame, or an unexpected frame type."""


class DuplicateKey(ValueError):
    """A JSON object with the same key twice."""


def no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """`object_pairs_hook` that refuses a repeated key."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise DuplicateKey("duplicate key")
        result[key] = value
    return result


def one_line(text: str | bytes, limit: int = REASON_BYTES) -> str:
    """One printable ASCII line of at most `limit` bytes; anything else becomes a space."""
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    cleaned = " ".join("".join(char if " " <= char <= "~" else " " for char in text).split())
    return cleaned[:limit]


def send(stream: BinaryIO, type: bytes, payload: bytes = b"") -> None:
    if type not in TYPES:
        raise ProtocolError("unknown frame type")
    if len(payload) > MAX_PAYLOAD:
        raise ProtocolError("payload too large")
    view = memoryview(_PREFIX.pack(type, len(payload)) + payload)
    while view:
        written = stream.write(view)
        if written is None or written <= 0:
            raise ProtocolError("short write")
        view = view[written:]
    flush = getattr(stream, "flush", None)
    if flush is not None:
        flush()


def _exact(stream: BinaryIO, size: int) -> bytes:
    chunks: list[bytes] = []
    while size > 0:
        chunk = stream.read(size)
        if not chunk:
            break
        chunks.append(chunk)
        size -= len(chunk)
    return b"".join(chunks)


def recv(stream: BinaryIO) -> tuple[bytes, bytes] | None:
    """The next frame, or None at the end of the stream; a short, unknown or oversized frame raises ProtocolError."""
    prefix = _exact(stream, _PREFIX.size)
    if not prefix:
        return None
    if len(prefix) != _PREFIX.size:
        raise ProtocolError("truncated frame header")
    type, length = _PREFIX.unpack(prefix)
    if type not in TYPES:
        raise ProtocolError("unknown frame type")
    if length > MAX_PAYLOAD:
        raise ProtocolError("oversized frame")
    if length and type in EMPTY_TYPES:
        raise ProtocolError("payload on an empty frame type")
    payload = _exact(stream, length)
    if len(payload) != length:
        raise ProtocolError("truncated frame payload")
    return type, payload


class FrameWriter:
    """A write-only byte stream that sends its bytes as frames of one type. `close` sends nothing."""

    def __init__(self, stream: BinaryIO, type: bytes):
        self._stream = stream
        self._type = type

    def write(self, data: bytes) -> int:
        view = memoryview(data)
        for start in range(0, len(view), MAX_PAYLOAD):
            send(self._stream, self._type, bytes(view[start:start + MAX_PAYLOAD]))
        return len(view)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        pass


class FrameReader:
    """A read-only byte stream over data frames; the end frame is the end of the stream (b"")."""

    def __init__(self, stream: BinaryIO, data_type: bytes, end_type: bytes):
        self._stream = stream
        self._data = data_type
        self._end = end_type
        self._buffer = bytearray()
        self._done = False

    def _fill(self) -> None:
        frame = recv(self._stream)
        if frame is None:
            raise ProtocolError("stream ended before the end frame")
        type, payload = frame
        if type == self._data:
            if not payload:
                raise ProtocolError("empty data frame")
            self._buffer += payload
        elif type == self._end:
            self._done = True
        elif type in (FAILURE, ABORT):
            raise ProtocolError("peer reported a failure" if type == FAILURE else "peer aborted")
        else:
            raise ProtocolError("unexpected frame type")

    def read(self, size: int = -1) -> bytes:
        while not self._done and (size < 0 or len(self._buffer) < size):
            self._fill()
        if size < 0 or size > len(self._buffer):
            size = len(self._buffer)
        data = bytes(self._buffer[:size])
        del self._buffer[:size]
        return data
