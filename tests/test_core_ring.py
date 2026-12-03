import cv2
import pytest

from vision.config import ConfigError
from vision.detect import load_templates, observe
from vision.synth import board_config, make_board_frame


@pytest.fixture
def bcfg():
    return board_config()


@pytest.fixture
def btemplates(bcfg):
    return load_templates(cv2.cvtColor(make_board_frame(), cv2.COLOR_BGR2GRAY), bcfg)


def test_all_leds_off(bcfg, btemplates):
    assert observe(make_board_frame(), bcfg, btemplates).pattern == {}


@pytest.mark.parametrize("name", ["A", "B", "C"])
@pytest.mark.parametrize("colour", ["green", "red"])
def test_single_lit_led(bcfg, btemplates, name, colour):
    assert observe(make_board_frame({name: colour}), bcfg, btemplates).pattern == {name: colour}


def test_mixed_pattern(bcfg, btemplates):
    lit = {"A": "red", "B": "green", "C": "green"}
    assert observe(make_board_frame(lit), bcfg, btemplates).pattern == lit


def test_shifted_board_is_still_invalid(bcfg, btemplates):
    assert observe(make_board_frame({"A": "green"}, shift=(12, 0)), bcfg, btemplates).pattern is None


def test_bad_mode_is_rejected():
    led = {"roi": [135, 215, 30, 30], "v_min": 200, "s_min": 70, "on_px": 25,
           "colour_fraction": 0.6, "mode": "magic"}
    with pytest.raises(ConfigError):
        board_config(leds={"A": led})


def test_glow_ring_must_fit_in_the_frame():
    led = {"roi": [0, 0, 30, 30], "v_min": 200, "s_min": 70, "on_px": 25,
           "colour_fraction": 0.6, "mode": "core_ring"}
    with pytest.raises(ConfigError):
        board_config(leds={"A": led})
