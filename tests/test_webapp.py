import json
from types import SimpleNamespace

from vision.camera import CameraState
from vision.evidence import EvidenceLog
from vision.synth import synthetic_config
from vision.webapp import App

SEQ = {
    "stages": [
        {"stage": "all_sensors_off", "end_state_lit": {"LED1": "red"}},
        {"stage": "water_flow", "end_state_lit": {}, "flow_chase": {"leds_in_order": ["LED9"]}},
    ],
    "led_map": {"fitted": {"LED1": {"role_proposed": "test"}}},
}


def make_app(tmp_path):
    cfg = synthetic_config()
    capture = SimpleNamespace(last_observation=None, error=None)
    return App(cfg, CameraState(cfg), capture, SEQ, EvidenceLog(tmp_path / "ev"), tmp_path / "runs")


def feed(app, start, pattern, seconds):
    for i in range(int(seconds * 30)):
        app.state.publish(start + i / 30, pattern, None)
        app.pump()


def test_status(tmp_path):
    status = make_app(tmp_path).status()
    assert [s["id"] for s in status["steps"]] == ["all_sensors_off", "water_flow"]
    assert status["auto"]["phase"] == "waiting" and status["board"] == "unknown"


def test_run_starts_by_itself_and_is_saved_when_board_leaves(tmp_path):
    app = make_app(tmp_path)
    app.set_serial("SN 1/../x")
    feed(app, 1.0, {"LED1": "red"}, 3)
    assert app.status()["auto"]["phase"] == "testing"
    feed(app, 10.0, None, 6)
    run = app.recent_runs()[0]
    assert run["verdict"] == "INCOMPLETE" and ".." not in run["file"]
    saved = json.loads((tmp_path / "runs" / run["file"]).read_text(encoding="utf-8"))
    assert saved["missing_steps"] == ["water_flow"]


def test_reset_drops_the_board(tmp_path):
    app = make_app(tmp_path)
    feed(app, 1.0, {"LED1": "red"}, 3)
    app.reset()
    assert app.status()["auto"]["phase"] == "waiting"
