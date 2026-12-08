"""Typed, validated vision configuration (vision.json)."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

Rect = tuple[int, int, int, int]  # x, y, width, height in frame pixels

RESERVED_COLOUR = "unknown"


class ConfigError(ValueError):
    """Raised when vision.json is missing fields or has unsafe values."""


@dataclass(frozen=True)
class CoreRingParams:
    """Limits for the "core_ring" mode: an LED core compared with the glow around it.

    A lit LED has a white-hot core inside a saturated coloured halo; an unlit LED is a
    pale package on the board. Deltas are core minus ring, per channel, in 0-255 units.
    """

    core_radius: int = 7
    ring_inner: int = 18
    ring_outer: int = 28
    green_dg_max: float = 15.0  # green halo: core G barely above ring G ...
    green_min_dr_db: float = 104.0  # ... but R and B both well above it
    red_dg_min: float = 105.0  # red halo: G and B well above the ring ...
    red_db_min: float = 100.0
    red_dr_max: float = 100.0  # ... while R is already saturated in the ring


LED_MODES = ("hsv", "core_ring", "glow")
GLOW_REACH = 22  # "glow" mode looks this far from the LED centre


@dataclass(frozen=True)
class LedConfig:
    roi: Rect
    v_min: int
    s_min: int
    on_px: int
    colour_fraction: float
    # Count only saturated pixels, so white silkscreen / glare inside the ROI is ignored.
    ignore_white: bool = False
    mode: str = "hsv"


@dataclass(frozen=True)
class VisionConfig:
    variant: str
    camera: int
    port: str
    width: int
    height: int
    fps: int
    settle_ms: int
    sample_ms: int
    stable_frames: int
    max_gap_ms: int
    max_trace_ms: int
    landmark_score: float
    landmarks: tuple[Rect, ...]
    leds: dict[str, LedConfig]
    hue_ranges: dict[str, tuple[tuple[int, int], ...]]
    core_ring: CoreRingParams = CoreRingParams()


def _rect(value: Any, what: str) -> Rect:
    try:
        x, y, w, h = (int(v) for v in value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{what}: expected [x, y, width, height]") from exc
    return (x, y, w, h)


def parse_config(raw: dict[str, Any]) -> VisionConfig:
    try:
        leds = {
            name: LedConfig(
                roi=_rect(led["roi"], f"LED {name} roi"),
                v_min=int(led["v_min"]),
                s_min=int(led["s_min"]),
                on_px=int(led["on_px"]),
                colour_fraction=float(led["colour_fraction"]),
                ignore_white=bool(led.get("ignore_white", False)),
                mode=str(led.get("mode", "hsv")),
            )
            for name, led in raw["leds"].items()
        }
        cfg = VisionConfig(
            variant=str(raw["variant"]),
            camera=int(raw["camera"]),
            port=str(raw.get("port", "")),
            width=int(raw["width"]),
            height=int(raw["height"]),
            fps=int(raw["fps"]),
            settle_ms=int(raw["settle_ms"]),
            sample_ms=int(raw["sample_ms"]),
            stable_frames=int(raw["stable_frames"]),
            max_gap_ms=int(raw["max_gap_ms"]),
            max_trace_ms=int(raw["max_trace_ms"]),
            landmark_score=float(raw["landmark_score"]),
            landmarks=tuple(_rect(r, "landmark") for r in raw["landmarks"]),
            leds=leds,
            hue_ranges={
                name: tuple((int(lo), int(hi)) for lo, hi in ranges)
                for name, ranges in raw["hue_ranges"].items()
            },
            core_ring=CoreRingParams(**raw.get("core_ring", {})),
        )
    except KeyError as exc:
        raise ConfigError(f"missing field: {exc.args[0]}") from exc
    except (TypeError, ValueError, AttributeError) as exc:
        if isinstance(exc, ConfigError):
            raise
        raise ConfigError(f"malformed configuration: {exc}") from exc
    validate(cfg)
    return cfg


def validate(cfg: VisionConfig) -> None:
    if len(cfg.landmarks) < 2:
        raise ConfigError("configure at least two landmarks")
    if not 1 <= len(cfg.leds) <= 32:
        raise ConfigError("configure 1-32 LEDs")
    for key in ("width", "height", "fps", "stable_frames", "max_gap_ms", "max_trace_ms"):
        if getattr(cfg, key) <= 0:
            raise ConfigError(f"{key} must be positive")
    if not 0 <= cfg.settle_ms < cfg.sample_ms:
        raise ConfigError("settle_ms must be shorter than sample_ms")
    if not 0 < cfg.landmark_score <= 1:
        raise ConfigError("landmark_score must be in (0, 1]")
    rects = list(cfg.landmarks) + [led.roi for led in cfg.leds.values()]
    for x, y, w, h in rects:
        if min(x, y) < 0 or min(w, h) < 3 or x + w > cfg.width or y + h > cfg.height:
            raise ConfigError(f"rectangle outside the image: {(x, y, w, h)}")
    for name, led in cfg.leds.items():
        _, _, w, h = led.roi
        if not name or len(name) > 24:
            raise ConfigError(f"invalid LED id: {name!r}")
        if not 1 <= led.on_px <= w * h:
            raise ConfigError(f"{name}: on_px must be within the ROI area")
        if not 0 < led.colour_fraction <= 1:
            raise ConfigError(f"{name}: colour_fraction must be in (0, 1]")
        if not (0 <= led.s_min <= 255 and 0 <= led.v_min <= 255):
            raise ConfigError(f"{name}: s_min / v_min must be 0-255")
        if led.mode not in LED_MODES:
            raise ConfigError(f"{name}: mode must be one of {LED_MODES}")
        if led.mode == "core_ring":
            x, y, w, h = led.roi
            cx, cy, reach = x + w // 2, y + h // 2, cfg.core_ring.ring_outer
            if cx - reach < 0 or cy - reach < 0 or cx + reach >= cfg.width or cy + reach >= cfg.height:
                raise ConfigError(f"{name}: the glow ring does not fit inside the frame")
        if led.mode == "glow":
            x, y, w, h = led.roi
            cx, cy = x + w // 2, y + h // 2
            if not (GLOW_REACH <= cx < cfg.width - GLOW_REACH and GLOW_REACH <= cy < cfg.height - GLOW_REACH):
                raise ConfigError(f"{name}: too close to the picture edge for glow mode")
    ring = cfg.core_ring
    if not 0 < ring.core_radius < ring.ring_inner < ring.ring_outer:
        raise ConfigError("core_ring radii must satisfy 0 < core_radius < ring_inner < ring_outer")
    if not cfg.hue_ranges:
        raise ConfigError("define at least one hue range")
    for colour, ranges in cfg.hue_ranges.items():
        if colour == RESERVED_COLOUR or not ranges:
            raise ConfigError(f"invalid colour name or empty ranges: {colour!r}")
        if any(not 0 <= lo <= hi <= 179 for lo, hi in ranges):
            raise ConfigError(f"{colour}: hue ranges must satisfy 0 <= lo <= hi <= 179")


def load_config(path: Path) -> tuple[VisionConfig, bytes]:
    """Return the validated config and its raw bytes (hashed into the vision revision)."""
    raw_bytes = path.read_bytes()
    try:
        raw = json.loads(raw_bytes)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{path}: invalid JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: expected a JSON object")
    return parse_config(raw), raw_bytes
