import cv2
import numpy as np
import pytest

from vision.alignment import BoardTracker
from vision.detect import load_templates, observe
from vision.synth import LED_CENTERS, make_frame

LIT = {"L1": "green", "L2": "red"}


@pytest.fixture
def textured_board(cfg):
    """Give the synthetic PCB stable features on both sides of the LEDs."""
    base = make_frame()
    rng = np.random.default_rng(8)
    for _ in range(240):
        x, y = rng.integers((102, 100), (526, 371))
        if any(abs(cx - x) < 18 and abs(cy - y) < 18 for cx, cy in LED_CENTERS.values()):
            continue
        level = int(rng.integers(65, 190))
        cv2.circle(base, (int(x), int(y)), int(rng.integers(1, 5)), (level,) * 3, -1)
    lit = base.copy()
    led_frame = make_frame(LIT)
    for x, y in LED_CENTERS.values():
        lit[y - 10:y + 10, x - 10:x + 10] = led_frame[y - 10:y + 10, x - 10:x + 10]
    reference = cv2.cvtColor(base, cv2.COLOR_BGR2GRAY)
    templates = load_templates(reference, cfg)
    return lit, templates, BoardTracker(reference, cfg, templates)


def test_live_alignment_reacquires_the_board_while_leds_change(cfg, textured_board):
    frame, templates, tracker = textured_board
    translation = np.float32([[1, 0, 29], [0, 1, -22]])
    shifted = cv2.warpAffine(frame, translation, (cfg.width, cfg.height))
    assert observe(shifted, cfg, templates).pattern is None
    _, obs = tracker.read(shifted, 1.0)
    assert obs.realigned and obs.pattern == LIT

    # The previous pose can still be used while a light changes.
    changed = shifted.copy()
    x, y = LED_CENTERS["L2"]
    cv2.circle(changed, (x + 29, y - 22), 8, (45, 45, 45), -1)
    _, obs = tracker.read(changed, 1.03)
    assert obs.realigned and obs.pattern == {"L1": "green"}

    rotated = cv2.getRotationMatrix2D((cfg.width / 2, cfg.height / 2), 6, 0.96)
    rotated[:, 2] += (22, 15)
    _, obs = tracker.read(cv2.warpAffine(frame, rotated, (cfg.width, cfg.height)), 2.0)
    assert obs.realigned and obs.pattern == LIT

    _, obs = tracker.read(frame, 2.03)
    assert not obs.realigned and obs.pattern == LIT


def test_live_alignment_rejects_cropped_and_unreadable_frames(cfg, textured_board):
    frame, _, tracker = textured_board
    clipped = cv2.warpAffine(frame, np.float32([[1, 0, 115], [0, 1, 0]]), (cfg.width, cfg.height))
    assert tracker.read(clipped, 1.0)[1].pattern is None
    assert tracker.read(np.zeros_like(frame), 2.0)[1].pattern is None

    moved = cv2.warpAffine(frame, np.float32([[1, 0, -12], [0, 1, 21]]), (cfg.width, cfg.height))
    assert tracker.read(moved, 3.0)[1].pattern == LIT
    # A wire across a guide square can be ignored when other PCB details match.
    hidden = moved.copy()
    x, y, w, h = cfg.landmarks[0]
    hidden[y + 21:y + 21 + h, x - 12:x - 12 + w] = 0
    assert tracker.read(hidden, 3.04)[1].pattern == LIT

    # Losing the board texture makes the same cached pose unsafe to use.
    hidden[122:366, 100:510] = 0
    assert tracker.read(hidden, 3.08)[1].pattern is None
