"""Live stage and flow checks, shared by the lab commands and the web app.

Each check reads the camera state and returns a plain dict, so callers decide how to show it:
    {"kind", "name", "ok", "problems", "seen", "image", "utc"}
"""
from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .camera import CameraState, stable_events
from .config import VisionConfig
from .evidence import EvidenceLog
from .stages import (
    SequenceError,
    chase_order,
    compare_stage,
    flow_verdict,
    stage_expected,
)

NO_PICTURE = "NO CAMERA PICTURE: the phone / Iriun is disconnected, reconnect it"


def camera_blank(state: CameraState) -> bool:
    """True when the camera delivers a near-black frame (phone / Iriun disconnected)."""
    frame = state.latest
    return frame is not None and float(frame.mean()) < 8.0


def _result(
    state: CameraState,
    evidence: EvidenceLog | None,
    kind: str,
    name: str,
    ok: bool,
    problems: list[str],
    seen: Any,
) -> dict[str, Any]:
    if not ok and camera_blank(state):
        problems = [NO_PICTURE]
    image = None
    if not ok and evidence is not None and state.latest is not None:
        saved = evidence.save_image(state.latest)
        image = Path(saved).name if saved else None
    text = f"{kind} {name}: {'PASS' if ok else 'FAIL'}" + ("" if ok else " - " + "; ".join(problems))
    state.summary = text
    return {
        "kind": kind, "name": name, "ok": ok, "problems": problems, "seen": seen,
        "image": image, "utc": datetime.now(UTC).isoformat(timespec="seconds"),
    }


def stage_check(
    state: CameraState, cfg: VisionConfig, seq: dict[str, Any], name: str,
    evidence: EvidenceLog | None,
) -> dict[str, Any]:
    """Compare the steady LEDs seen over the last 0.8 s with a stage of sequence.json."""
    try:
        expected = stage_expected(seq, name)
    except SequenceError as exc:
        return _result(state, evidence, "stage", name, False, [str(exc)], None)
    # LEDs whose behaviour is not confirmed yet are left out of the stage comparison.
    ignored = set(seq.get("ignore_in_stage_checks", []))
    expected = {k: v for k, v in expected.items() if k not in ignored}
    now = time.monotonic()
    with state.cv:
        recent = [p for ts, p in state.frames if ts > now - 0.8]
    if len(recent) < 8 or any(p is None for p in recent):
        return _result(state, evidence, "stage", name, False,
                       ["no clear camera frames (board shifted?)"], None)
    chase = set(chase_order(seq)) | ignored
    steady = [json.dumps({k: v for k, v in p.items() if k not in chase}, sort_keys=True)
              for p in recent if p is not None]
    common, count = max(((s, steady.count(s)) for s in set(steady)), key=lambda x: x[1])
    if count < 0.8 * len(steady):
        return _result(state, evidence, "stage", name, False,
                       ["LEDs are still changing, try again"], None)
    seen = json.loads(common)
    ok, problems = compare_stage(seen, expected, chase)
    return _result(state, evidence, "stage", name, ok, problems, seen)


def wait_for_stage(
    state: CameraState, cfg: VisionConfig, seq: dict[str, Any], name: str,
    evidence: EvidenceLog | None, timeout: float, interval: float = 0.5,
) -> dict[str, Any]:
    """Repeat a stage check until it passes or ``timeout`` passes (for delayed changes).

    Only the final failing attempt saves an evidence picture.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = stage_check(state, cfg, seq, name, None)
        if result["ok"]:
            return result
        time.sleep(interval)
    return stage_check(state, cfg, seq, name, evidence)


def flow_check(
    state: CameraState, cfg: VisionConfig, seq: dict[str, Any], seconds: float,
    evidence: EvidenceLog | None,
) -> dict[str, Any]:
    """Watch the chase for ``seconds`` (blocking) and judge it against the expected order."""
    order = chase_order(seq)
    start = time.monotonic()
    time.sleep(seconds)
    end = time.monotonic()
    with state.cv:
        samples = [(ts, p) for ts, p in state.frames if start < ts <= end]
    invalid = sum(1 for _, p in samples if p is None)
    if not samples or invalid:
        reason = f"{invalid} of {len(samples)} camera frames invalid (board shifted?)"
        return _result(state, evidence, "flow", "water_flow", False, [reason], [])
    events = stable_events(samples, cfg.stable_frames, start)
    ok, problems, seen = flow_verdict(events, order)
    return _result(state, evidence, "flow", "water_flow", ok, problems, seen)


def format_result(result: dict[str, Any]) -> str:
    text = f"{result['kind']} {result['name']}: {'PASS' if result['ok'] else 'FAIL'}"
    if not result["ok"]:
        text += " - " + "; ".join(result["problems"])
    seen = result["seen"]
    if isinstance(seen, dict):
        lit = ", ".join(f"{k}={v}" for k, v in sorted(seen.items())) or "all off"
        text += f"\n  steady LEDs seen: {lit}"
    elif isinstance(seen, list):
        text += f"\n  chase seen: {' > '.join(seen) or 'nothing'}"
    if result["image"]:
        text += f"\n  image: {result['image']}"
    return text
