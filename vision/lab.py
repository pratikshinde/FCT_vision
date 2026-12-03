"""Interactive lab session: plays the ESP32 side of the protocol by hand."""
from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any

from .protocol import LineAssembler

Send = Callable[[dict[str, Any]], dict[str, Any] | None]

HELP = """commands:
  begin                      start a run; all LEDs must be off
  check                      expect ALL LEDs off
  check L1=green L2=red      expect exactly these LEDs lit in these colours
  trace_start / trace_end    record the ordered LED states between the two commands
  state                      show what the camera sees right now
  stage                      list the stages from sequence.json
  stage NAME                 check the steady LEDs against that stage (no begin needed)
  flow [SECONDS]             watch the water-flow chase (default 8 s) and report PASS / FAIL
  help, quit"""


def format_reply(reply: dict[str, Any] | None) -> str:
    if reply is None:
        return "no reply (timeout) - the ESP32 would treat this as a fault"
    parts = [reply.get("status", "?")]
    if "observed" in reply:
        parts.append(f"observed={reply['observed']}")
    for event in reply.get("events", []):
        parts.append(f"\n    t+{event['ms']:>5} ms  {event['observed']}")
    if reply.get("reason"):
        parts.append(f"reason: {reply['reason']}")
    if reply.get("image"):
        parts.append(f"image: {reply['image']}")
    return " ".join(parts)


def parse_expected(tokens: list[str]) -> dict[str, str]:
    expected: dict[str, str] = {}
    for token in tokens:
        name, sep, colour = token.partition("=")
        if not sep or not name or not colour:
            raise ValueError(f"expected LED=colour, got {token!r}")
        expected[name] = colour
    return expected


class LabSession:
    def __init__(
        self,
        send: Send,
        variant: str,
        state_text: Callable[[], str] | None = None,
        extras: dict[str, Callable[[list[str]], str]] | None = None,
    ):
        self.send, self.variant, self.state_text = send, variant, state_text
        self.extras = extras or {}
        self.run: str | None = None
        self.step = 0

    def _request(self, op: str, **extra: Any) -> dict[str, Any]:
        return {"op": op, "run": self.run, "step": self.step, "variant": self.variant, **extra}

    def execute(self, line: str) -> str:
        words = line.split()
        if not words:
            return ""
        command, args = words[0].lower(), words[1:]
        if command == "help":
            return HELP
        if command == "state":
            return self.state_text() if self.state_text else "state is not available"
        if command in self.extras:
            return self.extras[command](args)
        if command == "begin":
            self.run, self.step = f"LAB-{int(time.time())}", 0
            return format_reply(self.send(self._request("BEGIN")))
        if self.run is None:
            return "send 'begin' first"
        if command == "check":
            try:
                expected = parse_expected(args)
            except ValueError as exc:
                return str(exc)
            self.step += 1
            return format_reply(self.send(self._request("CHECK", expected=expected)))
        if command in ("trace_start", "trace_end"):
            self.step += 1
            return format_reply(self.send(self._request(command.upper())))
        return f"unknown command {command!r} - type 'help'"


def serial_transport(link: Any, timeout: float = 5.0) -> Send:
    """Send a request line over a serial-like object and wait for the reply line."""

    def send(request: dict[str, Any]) -> dict[str, Any] | None:
        link.write((json.dumps(request, separators=(",", ":")) + "\n").encode())
        assembler, deadline = LineAssembler(), time.monotonic() + timeout
        while time.monotonic() < deadline:
            chunk = link.read(max(1, getattr(link, "in_waiting", 0)))
            for raw in assembler.feed(chunk):
                try:
                    return json.loads(raw)  # type: ignore[no-any-return]
                except ValueError:
                    continue
        return None

    return send
