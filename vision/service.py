"""Request handling: BEGIN / CHECK / TRACE_START / TRACE_END against the camera state."""
from __future__ import annotations

import hashlib
import time
from pathlib import Path
from typing import Any, Protocol

from .camera import CameraState
from .config import VisionConfig
from .evidence import EvidenceLog
from .protocol import LineAssembler, encode_reply, parse_request


def compute_revision(config_bytes: bytes, reference_bytes: bytes) -> str:
    """SHA-256 over config, reference image and every module of this package.

    The ESP32 whitelists the approved revision, so any change to thresholds, the
    reference picture or the code is visible in every result record.
    """
    digest = hashlib.sha256()
    digest.update(config_bytes)
    digest.update(reference_bytes)
    for source in sorted(Path(__file__).parent.glob("*.py")):
        digest.update(source.read_bytes())
    return digest.hexdigest()


class VisionService:
    def __init__(
        self,
        cfg: VisionConfig,
        state: CameraState,
        revision: str,
        evidence: EvidenceLog | None = None,
    ) -> None:
        self.cfg, self.state, self.revision, self.evidence = cfg, state, revision, evidence
        self.active_run: str | None = None
        self.trace_start: float | None = None
        self.last_step = -1
        self.ready = False

    def handle(self, request: dict[str, Any], received: float) -> dict[str, Any]:
        """Process one validated request. ``received`` is the host monotonic arrival time."""
        op, run, step = request["op"], request["run"], request["step"]
        reply: dict[str, Any] = {
            "op": op,
            "run": run,
            "step": step,
            "variant": self.cfg.variant,
            "vision_rev": self.revision,
            "status": "FIXTURE_FAULT",
        }
        reason = self._dispatch(request, received, reply)
        if reason:
            reply["reason"] = reason
        failed = reply["status"] in ("FAIL", "FIXTURE_FAULT")
        if failed and self.evidence is not None and self.state.latest is not None:
            image = self.evidence.save_image(self.state.latest)
            if image:
                reply["image"] = image
        if self.evidence is not None:
            self.evidence.record(request, reply)
        self.state.summary = f"{op} {step}: {reply['status']}"
        return reply

    def _dispatch(self, request: dict[str, Any], received: float, reply: dict[str, Any]) -> str:
        op, run, step = request["op"], request["run"], request["step"]
        if request.get("variant") != self.cfg.variant:
            return "variant mismatch"

        if op == "BEGIN" and step == 0 and run != self.active_run:
            self.active_run, self.trace_start, self.last_step, self.ready = run, None, 0, False
            result = self.state.check(received, self.cfg)
            reply["observed"] = result.pattern
            if result.status != "OBSERVED":
                return result.reason
            if result.pattern:
                return "all-off reference check failed"
            reply["status"] = "READY"
            self.ready = True
            return ""

        if run != self.active_run or not self.ready or step <= self.last_step:
            return "unknown run, failed BEGIN, or stale step"
        self.last_step = step

        if op == "CHECK":
            return self._check(request, received, reply)
        if op == "TRACE_START" and self.trace_start is None:
            self.trace_start = received
            reply["status"] = "READY"
            return ""
        if op == "TRACE_END" and self.trace_start is not None:
            return self._trace_end(received, reply)
        return "invalid operation or trace state"

    def _check(self, request: dict[str, Any], received: float, reply: dict[str, Any]) -> str:
        expected = request.get("expected")
        if not isinstance(expected, dict) or any(
            name not in self.cfg.leds
            or not isinstance(colour, str)
            or colour not in self.cfg.hue_ranges
            for name, colour in expected.items()
        ):
            return "invalid expected LED map"
        result = self.state.check(received, self.cfg)
        reply["observed"] = result.pattern
        if result.status != "OBSERVED":
            return result.reason
        assert result.pattern is not None
        if "unknown" in result.pattern.values():
            return "unclassified light, check exposure or colour calibration"
        if result.pattern == expected:
            reply["status"] = "PASS"
            return ""
        reply["status"] = "FAIL"
        return "visible pattern differs from expected"

    def _trace_end(self, received: float, reply: dict[str, Any]) -> str:
        assert self.trace_start is not None
        result = self.state.trace(self.trace_start, received, self.cfg)
        self.trace_start = None
        if result.events is None:
            return result.reason
        if any("unknown" in event["observed"].values() for event in result.events):
            return "unclassified colour in trace"
        reply["events"] = result.events
        reply["status"] = "OBSERVED"
        return ""


class SerialLink(Protocol):
    def read(self, size: int = ...) -> bytes: ...
    def write(self, data: bytes) -> Any: ...


def serve(link: SerialLink, service: VisionService, stop: Any) -> None:
    """Blocking request loop over a serial-like object (pyserial port or a test double)."""
    assembler = LineAssembler()
    while not stop.is_set():
        chunk = link.read(max(1, getattr(link, "in_waiting", 0)))
        if not chunk:
            continue
        received = time.monotonic()
        for line in assembler.feed(chunk):
            request = parse_request(line)
            if request is not None:
                link.write(encode_reply(service.handle(request, received)))
