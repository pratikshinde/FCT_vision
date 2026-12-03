"""Synthetic frames and a ready-made config, so the detector is testable without a camera."""
from __future__ import annotations

from typing import Any

import cv2
import numpy as np

from .config import VisionConfig, parse_config

BGR = {
    "red": (0, 0, 255),
    "green": (0, 255, 0),
    "blue": (255, 0, 0),  # not in the hue ranges -> classified "unknown"
    "yellow": (0, 255, 255),  # between red and green -> "unknown"
    "off": (45, 45, 45),
}

LED_CENTERS = {"EMPTY": (150, 230), "L1": (190, 230), "L2": (230, 230)}
LANDMARKS = [(70, 70, 22, 22), (530, 380, 22, 22)]


def synthetic_config(**overrides: Any) -> VisionConfig:
    raw: dict[str, Any] = {
        "variant": "TEST-VARIANT",
        "camera": 0,
        "port": "COM5",
        "width": 640,
        "height": 480,
        "fps": 30,
        "settle_ms": 100,
        "sample_ms": 300,
        "stable_frames": 3,
        "max_gap_ms": 150,
        "max_trace_ms": 30000,
        "landmark_score": 0.75,
        "landmarks": [list(r) for r in LANDMARKS],
        "leds": {
            name: {
                "roi": [cx - 10, cy - 10, 20, 20],
                "v_min": 135,
                "s_min": 95,
                "on_px": 18,
                "colour_fraction": 0.70,
            }
            for name, (cx, cy) in LED_CENTERS.items()
        },
        "hue_ranges": {"red": [[0, 12], [165, 179]], "green": [[35, 95]]},
    }
    raw.update(overrides)
    return parse_config(raw)


def make_frame(
    lit: dict[str, str] | None = None,
    shift: tuple[int, int] = (0, 0),
    landmarks_visible: bool = True,
    size: tuple[int, int] = (640, 480),
) -> np.ndarray:
    """A dark board with two textured landmarks and round LEDs (BGR, like a camera frame)."""
    width, height = size
    frame = np.full((height, width, 3), 25, np.uint8)
    dx, dy = shift
    if landmarks_visible:
        for x, y, w, h in LANDMARKS:
            x, y = x + dx, y + dy
            cv2.rectangle(frame, (x, y), (x + w, y + h), (200, 200, 200), -1)
            cv2.line(frame, (x, y), (x + w, y + h), (0, 0, 0), 3)
            cv2.rectangle(frame, (x + 2, y + h - 8), (x + 9, y + h - 2), (0, 0, 0), -1)
    for name, (cx, cy) in LED_CENTERS.items():
        colour = BGR[(lit or {}).get(name, "off")]
        cv2.circle(frame, (cx + dx, cy + dy), 8, colour, -1)
    return frame


BOARD_LEDS = {"A": (150, 230), "B": (250, 230), "C": (350, 230)}
BOARD_BG = (106, 146, 44)  # BGR green solder mask
OFF_BODY = (230, 232, 206)  # pale LED package
GREEN_HALO = (120, 250, 80)
RED_HALO = (100, 105, 170)


def board_config(**overrides: Any) -> VisionConfig:
    raw: dict[str, Any] = {
        "variant": "BOARD", "camera": 0, "port": "COM5", "width": 640, "height": 480,
        "fps": 30, "settle_ms": 100, "sample_ms": 300, "stable_frames": 3,
        "max_gap_ms": 150, "max_trace_ms": 30000, "landmark_score": 0.75,
        "landmarks": [list(r) for r in LANDMARKS],
        "leds": {
            name: {"roi": [cx - 15, cy - 15, 30, 30], "v_min": 200, "s_min": 70, "on_px": 25,
                   "colour_fraction": 0.6, "mode": "core_ring"}
            for name, (cx, cy) in BOARD_LEDS.items()
        },
        "hue_ranges": {"red": [[0, 12], [165, 179]], "green": [[35, 95]]},
    }
    raw.update(overrides)
    return parse_config(raw)


def make_board_frame(lit: dict[str, str] | None = None, shift: tuple[int, int] = (0, 0)) -> np.ndarray:
    """Green board; an unlit LED is a pale package, a lit one a white core in a coloured halo."""
    frame = np.full((480, 640, 3), BOARD_BG, np.uint8)
    dx, dy = shift
    for x, y, w, h in LANDMARKS:
        x, y = x + dx, y + dy
        cv2.rectangle(frame, (x, y), (x + w, y + h), (200, 200, 200), -1)
        cv2.line(frame, (x, y), (x + w, y + h), (0, 0, 0), 3)
        cv2.rectangle(frame, (x + 2, y + h - 8), (x + 9, y + h - 2), (0, 0, 0), -1)
    for name, (cx, cy) in BOARD_LEDS.items():
        state = (lit or {}).get(name, "off")
        centre = (cx + dx, cy + dy)
        if state == "off":
            cv2.circle(frame, centre, 8, OFF_BODY, -1)
        else:
            halo = GREEN_HALO if state == "green" else RED_HALO
            cv2.circle(frame, centre, 30, halo, -1)
            cv2.circle(frame, centre, 8, (250, 250, 250), -1)
    return frame
