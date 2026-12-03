import numpy as np
import pytest

from vision.detect import observe
from vision.synth import make_frame


def test_all_off_is_an_empty_pattern(cfg, templates):
    obs = observe(make_frame(), cfg, templates)
    assert obs.pattern == {}


@pytest.mark.parametrize("name,colour", [("EMPTY", "red"), ("L1", "green"), ("L2", "red")])
def test_single_led_colour(cfg, templates, name, colour):
    assert observe(make_frame({name: colour}), cfg, templates).pattern == {name: colour}


def test_two_leds_lit(cfg, templates):
    lit = {"L1": "green", "L2": "green"}
    assert observe(make_frame(lit), cfg, templates).pattern == lit


def test_wrong_colour_is_reported_not_hidden(cfg, templates):
    assert observe(make_frame({"L1": "red"}), cfg, templates).pattern == {"L1": "red"}


@pytest.mark.parametrize("colour", ["blue", "yellow"])
def test_unclassifiable_light_is_unknown(cfg, templates, colour):
    assert observe(make_frame({"L1": colour}), cfg, templates).pattern == {"L1": "unknown"}


def test_dark_led_is_missing_from_the_pattern(cfg, templates):
    pattern = observe(make_frame({"EMPTY": "red"}), cfg, templates).pattern
    assert "L1" not in pattern


@pytest.mark.parametrize("shift", [(12, 0), (0, 12), (-15, 10)])
def test_shifted_board_is_an_invalid_frame(cfg, templates, shift):
    assert observe(make_frame({"L1": "green"}, shift=shift), cfg, templates).pattern is None


def test_hidden_landmarks_are_an_invalid_frame(cfg, templates):
    obs = observe(make_frame({"L1": "green"}, landmarks_visible=False), cfg, templates)
    assert obs.pattern is None


def test_blank_frame_is_invalid(cfg, templates):
    assert observe(np.zeros((480, 640, 3), np.uint8), cfg, templates).pattern is None


def test_without_templates_the_alignment_check_is_skipped(cfg):
    frame = make_frame({"L1": "green"}, landmarks_visible=False)
    assert observe(frame, cfg).pattern == {"L1": "green"}


def test_bright_counts_are_reported_for_tuning(cfg, templates):
    obs = observe(make_frame({"L1": "green"}), cfg, templates)
    assert obs.counts["L1"] > obs.counts["L2"]


def _with_ignore_white(cfg):
    from dataclasses import replace

    return replace(cfg, leds={n: replace(led, ignore_white=True) for n, led in cfg.leds.items()})


def _frame_with_white_glare(lit):
    import cv2

    frame = make_frame(lit)
    cv2.rectangle(frame, (180, 220), (190, 230), (255, 255, 255), -1)  # white block in L1's ROI
    return frame


def test_white_glare_hides_the_colour_by_default(cfg, templates):
    assert observe(_frame_with_white_glare({"L1": "red"}), cfg, templates).pattern == {"L1": "unknown"}


def test_ignore_white_reads_the_colour_through_glare(cfg, templates):
    cfg2 = _with_ignore_white(cfg)
    assert observe(_frame_with_white_glare({"L1": "red"}), cfg2, templates).pattern == {"L1": "red"}


def test_ignore_white_does_not_light_an_led_from_glare_alone(cfg, templates):
    cfg2 = _with_ignore_white(cfg)
    assert observe(_frame_with_white_glare({}), cfg2, templates).pattern == {}
