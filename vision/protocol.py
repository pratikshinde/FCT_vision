"""ESP32 <-> vision PC wire protocol: UTF-8 JSON, one object per LF-terminated line."""
from __future__ import annotations

import json
from typing import Any

LIMIT = 8192  # maximum line length including the LF
REQUIRED_OPS = {"BEGIN", "CHECK", "TRACE_START", "TRACE_END"}


class LineAssembler:
    """Splits a byte stream into lines, dropping any line longer than LIMIT.

    After an overflow it discards input up to the next LF and resynchronises, so one
    oversized line never corrupts the following request.
    """

    def __init__(self) -> None:
        self._buffer = bytearray()
        self._discarding = False

    def feed(self, chunk: bytes) -> list[bytes]:
        lines: list[bytes] = []
        for byte in chunk:
            if self._discarding:
                if byte == 0x0A:
                    self._discarding = False
                continue
            self._buffer.append(byte)
            if byte == 0x0A:
                lines.append(bytes(self._buffer))
                self._buffer.clear()
            elif len(self._buffer) >= LIMIT:
                self._buffer.clear()
                self._discarding = True
        return lines


def parse_request(raw: bytes) -> dict[str, Any] | None:
    """Return the request, or None if it is malformed (the caller sends no reply)."""
    try:
        request = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(request, dict):
        return None
    op, run, step = request.get("op"), request.get("run"), request.get("step")
    if not isinstance(op, str) or not isinstance(run, str) or not 1 <= len(run) <= 64:
        return None
    if type(step) is not int or step < 0:
        return None
    return request


def encode_reply(reply: dict[str, Any]) -> bytes:
    line = (json.dumps(reply, separators=(",", ":")) + "\n").encode()
    if len(line) > LIMIT:
        slim = {k: v for k, v in reply.items() if k != "events"}
        slim.update(status="FIXTURE_FAULT", reason="response too large")
        line = (json.dumps(slim, separators=(",", ":")) + "\n").encode()
    return line
