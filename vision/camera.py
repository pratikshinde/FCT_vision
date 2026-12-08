"""Frame capture and the time-aware checks built on top of per-frame observations."""
from __future__ import annotations

import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np

from .alignment import BoardTracker
from .config import VisionConfig
from .detect import Observation, Pattern, frame_ok, observe

MAX_TRACE_EVENTS = 64

Sample = tuple[float, Pattern | None]  # (monotonic timestamp, observed pattern)


@dataclass(frozen=True)
class CheckResult:
    status: str  # "OBSERVED" or "FIXTURE_FAULT"
    reason: str
    pattern: Pattern | None


@dataclass(frozen=True)
class TraceResult:
    events: list[dict[str, Any]] | None
    reason: str


def stable_events(samples: list[Sample], stable_frames: int, origin: float) -> list[dict[str, Any]]:
    """Collapse frame samples into ordered stable states.

    A state only counts after ``stable_frames`` identical consecutive frames; an invalid
    frame (``None``) resets the run. ``ms`` is the time the state first appeared,
    relative to ``origin``.
    """
    events: list[dict[str, Any]] = []
    candidate: Pattern | None = None
    first_seen = 0.0
    run = 0
    for stamp, pattern in samples:
        if pattern is None:
            candidate, run = None, 0
            continue
        if pattern != candidate or run == 0:
            candidate, first_seen, run = pattern, stamp, 0
        run += 1
        if run >= stable_frames and (not events or events[-1]["observed"] != candidate):
            events.append({"ms": round((first_seen - origin) * 1000), "observed": candidate})
    return events


class CameraState:
    """Thread-safe ring buffer of observed frames plus the latest raw frame."""

    def __init__(self, cfg: VisionConfig) -> None:
        self.cv = threading.Condition()
        size = max(128, int(cfg.fps * cfg.max_trace_ms / 1000 * 3))
        self.frames: deque[Sample] = deque(maxlen=size)
        self.latest: np.ndarray | None = None
        self.summary = "Awaiting test step"

    def publish(self, stamp: float, pattern: Pattern | None, frame: np.ndarray | None) -> None:
        with self.cv:
            self.latest = frame
            self.frames.append((stamp, pattern))
            self.cv.notify_all()

    def check(self, start: float, cfg: VisionConfig) -> CheckResult:
        """Wait for a stable observation made after the stimulus settled."""
        earliest = start + cfg.settle_ms / 1000
        deadline = start + cfg.sample_ms / 1000
        gap = cfg.max_gap_ms / 1000
        last, previous, stable = earliest, None, 0
        with self.cv:
            while True:
                for stamp, pattern in self.frames:
                    if not last < stamp <= deadline:
                        continue
                    if stamp - last > gap or pattern is None:
                        return CheckResult("FIXTURE_FAULT", "invalid or missing camera frames", None)
                    last = stamp
                    stable = stable + 1 if pattern == previous else 1
                    previous = pattern
                    if stable >= cfg.stable_frames:
                        return CheckResult("OBSERVED", "", pattern)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return CheckResult("FIXTURE_FAULT", "no stable fresh observation", None)
                self.cv.wait(remaining)

    def trace(self, start: float, end: float, cfg: VisionConfig) -> TraceResult:
        if end - start > cfg.max_trace_ms / 1000:
            return TraceResult(None, "trace exceeded its time budget")
        with self.cv:
            samples = [(ts, p) for ts, p in self.frames if start < ts <= end]
        gap = cfg.max_gap_ms / 1000
        last = start
        for stamp, pattern in samples:
            if stamp - last > gap or pattern is None:
                return TraceResult(None, "invalid frame or capture gap in trace")
            last = stamp
        if not samples or end - last > gap:
            return TraceResult(None, "incomplete camera trace")
        events = stable_events(samples, cfg.stable_frames, start)
        if not events:
            return TraceResult(None, "incomplete camera trace")
        if len(events) > MAX_TRACE_EVENTS:
            return TraceResult(None, "trace exceeded event capacity")
        return TraceResult(events, "")


def open_camera(cfg: VisionConfig) -> cv2.VideoCapture:
    backend = cv2.CAP_DSHOW if sys.platform.startswith("win") else cv2.CAP_ANY
    cap = cv2.VideoCapture(cfg.camera, backend)
    if not cap.isOpened():
        raise RuntimeError("Cannot open the USB camera")
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, cfg.width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, cfg.height)
    cap.set(cv2.CAP_PROP_FPS, cfg.fps)
    return cap


class CaptureThread(threading.Thread):
    """Reads frames, observes them and publishes the result with a monotonic timestamp."""

    def __init__(
        self,
        cap: cv2.VideoCapture,
        cfg: VisionConfig,
        templates: list[np.ndarray] | None,
        state: CameraState,
        tracker: BoardTracker | None = None,
    ) -> None:
        super().__init__(daemon=True)
        self.cap, self.cfg, self.templates, self.state = cap, cfg, templates, state
        self.tracker = tracker
        self.stop_event = threading.Event()
        self.error: str | None = None
        self.last_observation: Observation | None = None

    def run(self) -> None:
        while not self.stop_event.is_set():
            ok, frame = self.cap.read()
            stamp = time.monotonic()
            if not ok or not frame_ok(frame, self.cfg):
                self.error = "Camera read failed or delivered an unexpected frame size"
                return
            if self.tracker is None:
                obs = observe(frame, self.cfg, self.templates)
            else:
                frame, obs = self.tracker.read(frame, stamp)
            self.last_observation = obs
            self.state.publish(stamp, obs.pattern, frame)
