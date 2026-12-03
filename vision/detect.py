"""Per-frame observation: board alignment check, LED on/off and colour classification."""
from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np

from .config import CoreRingParams, Rect, VisionConfig

MIN_PATCH_STD = 4.0  # below this a landmark patch is blank, covered or unusable

Pattern = dict[str, str]  # LED id -> colour name (lit LEDs only)


@dataclass(frozen=True)
class Observation:
    pattern: Pattern | None  # None = invalid frame (board shifted, landmarks hidden)
    counts: dict[str, int] = field(default_factory=dict)  # bright-pixel count per LED
    landmark_scores: tuple[float, ...] = ()


def crop(image: np.ndarray, rect: Rect) -> np.ndarray:
    x, y, w, h = rect
    return image[y : y + h, x : x + w]


def frame_ok(frame: np.ndarray, cfg: VisionConfig) -> bool:
    return frame.shape[:2] == (cfg.height, cfg.width)


def load_templates(reference_gray: np.ndarray, cfg: VisionConfig) -> list[np.ndarray]:
    """Cut landmark templates from the saved all-LEDs-off reference image."""
    if not frame_ok(reference_gray, cfg):
        raise ValueError("reference image size does not match the configured frame size")
    templates = [crop(reference_gray, rect).copy() for rect in cfg.landmarks]
    if any(float(np.std(t)) < MIN_PATCH_STD for t in templates):
        raise ValueError("choose landmarks with more contrast")
    return templates


def _landmark_scores(
    gray: np.ndarray, cfg: VisionConfig, templates: list[np.ndarray]
) -> tuple[float, ...] | None:
    scores = []
    for rect, template in zip(cfg.landmarks, templates, strict=True):
        patch = crop(gray, rect)
        if float(np.std(patch)) < MIN_PATCH_STD:
            return None
        scores.append(float(cv2.matchTemplate(patch, template, cv2.TM_CCOEFF_NORMED)[0, 0]))
    return tuple(scores)


def core_ring_deltas(
    frame: np.ndarray, centre: tuple[int, int], p: CoreRingParams
) -> tuple[float, float, float]:
    """(dR, dG, dB): mean of the LED core minus mean of the ring around it."""
    cx, cy = centre
    reach = p.ring_outer + 1
    y0, y1 = max(cy - reach, 0), min(cy + reach + 1, frame.shape[0])
    x0, x1 = max(cx - reach, 0), min(cx + reach + 1, frame.shape[1])
    window = frame[y0:y1, x0:x1].astype(np.float32)
    yy, xx = np.mgrid[y0:y1, x0:x1]
    dist = np.hypot(xx - cx, yy - cy)
    core = window[dist <= p.core_radius].mean(axis=0)
    ring = window[(dist >= p.ring_inner) & (dist <= p.ring_outer)].mean(axis=0)
    delta = core - ring  # BGR order
    return float(delta[2]), float(delta[1]), float(delta[0])


def classify_core_ring(dr: float, dg: float, db: float, p: CoreRingParams) -> str | None:
    if dg <= p.green_dg_max and min(dr, db) >= p.green_min_dr_db:
        return "green"
    if dg >= p.red_dg_min and db >= p.red_db_min and dr <= p.red_dr_max:
        return "red"
    return None


def observe(
    frame: np.ndarray, cfg: VisionConfig, templates: list[np.ndarray] | None = None
) -> Observation:
    """Classify every LED in one frame.

    With ``templates`` the board alignment is verified first; a failed check yields an
    invalid frame (``pattern is None``). Without templates (setup / observe modes) the
    alignment check is skipped.
    """
    scores: tuple[float, ...] = ()
    if templates:
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        checked = _landmark_scores(gray, cfg, templates)
        if checked is None or min(checked) < cfg.landmark_score:
            return Observation(None, {}, checked or ())
        scores = checked

    found: Pattern = {}
    counts: dict[str, int] = {}
    for name, led in cfg.leds.items():
        if led.mode == "core_ring":
            x, y, w, h = led.roi
            dr, dg, db = core_ring_deltas(frame, (x + w // 2, y + h // 2), cfg.core_ring)
            counts[name] = int(dg)
            colour_name = classify_core_ring(dr, dg, db, cfg.core_ring)
            if colour_name:
                found[name] = colour_name
            continue
        hsv = cv2.cvtColor(crop(frame, led.roi), cv2.COLOR_BGR2HSV)
        hue, sat, value = cv2.split(hsv)
        bright = value >= led.v_min
        if led.ignore_white:
            bright &= sat >= led.s_min
        count = int(np.count_nonzero(bright))
        counts[name] = count
        if count < led.on_px:
            continue
        colour, best = "unknown", 0.0
        for label, ranges in cfg.hue_ranges.items():
            hue_match = np.zeros(hue.shape, dtype=bool)
            for lo, hi in ranges:
                hue_match |= (hue >= lo) & (hue <= hi)
            fraction = float(np.count_nonzero(bright & (sat >= led.s_min) & hue_match)) / count
            if fraction >= led.colour_fraction and fraction > best:
                colour, best = label, fraction
        found[name] = colour
    return Observation(found, counts, scores)


def draw_overlay(
    frame: np.ndarray, cfg: VisionConfig, obs: Observation | None, banner: str
) -> np.ndarray:
    """Annotated copy of the frame for the live preview and replay output."""
    view = frame.copy()
    for x, y, w, h in cfg.landmarks:
        cv2.rectangle(view, (x, y), (x + w, y + h), (255, 160, 20), 1)
    pattern = obs.pattern if obs else None
    counts = obs.counts if obs else {}
    for name, led in cfg.leds.items():
        x, y, w, h = led.roi
        label = (pattern or {}).get(name, "off")
        colour = (0, 220, 0) if label != "off" else (220, 220, 220)
        cv2.rectangle(view, (x, y), (x + w, y + h), colour, 1)
        text = f"{name} {label} {counts.get(name, '-')}"
        cv2.putText(view, text, (x, y - 4), cv2.FONT_HERSHEY_SIMPLEX, 0.35, colour, 1)
    if obs is not None and obs.pattern is None:
        banner = "INVALID FRAME: board shifted or landmarks hidden"
    cv2.putText(view, banner, (8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1)
    return view
