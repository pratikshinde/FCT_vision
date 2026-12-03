import copy
import json

import pytest

from vision.config import ConfigError, load_config, parse_config
from vision.synth import synthetic_config


def raw_config() -> dict:
    cfg = synthetic_config()
    return {
        "variant": cfg.variant, "camera": 0, "port": "COM5", "width": 640, "height": 480,
        "fps": 30, "settle_ms": 100, "sample_ms": 300, "stable_frames": 3, "max_gap_ms": 150,
        "max_trace_ms": 30000, "landmark_score": 0.75,
        "landmarks": [list(r) for r in cfg.landmarks],
        "leds": {
            n: {"roi": list(c.roi), "v_min": c.v_min, "s_min": c.s_min, "on_px": c.on_px,
                "colour_fraction": c.colour_fraction}
            for n, c in cfg.leds.items()
        },
        "hue_ranges": {"red": [[0, 12], [165, 179]], "green": [[35, 95]]},
    }


def test_valid_config_parses():
    assert parse_config(raw_config()).variant == "TEST-VARIANT"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda r: r["landmarks"].pop(),  # fewer than two landmarks
        lambda r: r["leds"]["L1"].update(roi=[630, 230, 20, 20]),  # outside image
        lambda r: r["leds"]["L1"].update(on_px=10_000),  # more than the ROI area
        lambda r: r["leds"]["L1"].update(colour_fraction=0),
        lambda r: r.update(settle_ms=400),  # settle >= sample
        lambda r: r["hue_ranges"].update(unknown=[[1, 2]]),  # reserved name
        lambda r: r["hue_ranges"].update(red=[[20, 10]]),  # lo > hi
        lambda r: r.update(fps=0),
        lambda r: r.pop("leds"),
    ],
)
def test_unsafe_config_is_rejected(mutate):
    raw = copy.deepcopy(raw_config())
    mutate(raw)
    with pytest.raises(ConfigError):
        parse_config(raw)


def test_load_config_reports_bad_json(tmp_path):
    path = tmp_path / "vision.json"
    path.write_text("{not json")
    with pytest.raises(ConfigError):
        load_config(path)


def test_load_config_returns_raw_bytes_for_hashing(tmp_path):
    path = tmp_path / "vision.json"
    path.write_text(json.dumps(raw_config()))
    cfg, raw = load_config(path)
    assert cfg.variant == "TEST-VARIANT" and raw == path.read_bytes()
