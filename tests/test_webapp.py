import json
from types import SimpleNamespace

from vision.camera import CameraState
from vision.evidence import EvidenceLog
from vision.synth import synthetic_config
from vision.webapp import App

SEQ = {
    "stages": [
        {"stage": "sump_25", "end_state_lit": {"LED1": "green"}},
        {"stage": "water_flow", "end_state_lit": {}, "flow_chase": {"leds_in_order": ["LED1"]}},
    ],
    "led_map": {"fitted": {"LED1": {"role_proposed": "test"}}},
}


def make_app(tmp_path):
    cfg = synthetic_config()
    capture = SimpleNamespace(last_observation=None, error=None)
    return App(cfg, CameraState(cfg), capture, SEQ, EvidenceLog(tmp_path / "ev"), tmp_path / "runs")


def entry(step, ok):
    return {"step": step, "ok": ok, "results": []}


def test_status_lists_steps_and_roles(tmp_path):
    app = make_app(tmp_path)
    status = app.status()
    assert [s["id"] for s in status["steps"]] == ["sump_25", "water_flow"]
    assert status["board"] == "unknown" and status["task"] is None


def test_unknown_step_is_refused(tmp_path):
    assert make_app(tmp_path).start_check("nope") is False


def test_run_verdicts(tmp_path):
    app = make_app(tmp_path)
    app.new_run("SN 1/../x")
    app.run["steps"]["sump_25"] = entry("sump_25", True)
    incomplete = app.finish_run()
    assert incomplete["verdict"] == "INCOMPLETE" and incomplete["missing_steps"] == ["water_flow"]

    app.new_run("SN2")
    app.run["steps"] = {"sump_25": entry("sump_25", True), "water_flow": entry("water_flow", False)}
    assert app.finish_run()["verdict"] == "FAIL"

    app.new_run("SN3")
    app.run["steps"] = {"sump_25": entry("sump_25", True), "water_flow": entry("water_flow", True)}
    done = app.finish_run()
    assert done["verdict"] == "PASS"
    saved = json.loads((tmp_path / "runs" / done["file"]).read_text(encoding="utf-8"))
    assert saved["serial"] == "SN3" and ".." not in done["file"] and "/" not in done["file"]
    assert app.finish_run() is None


def test_recent_runs(tmp_path):
    app = make_app(tmp_path)
    app.new_run("A")
    app.finish_run()
    assert app.recent_runs()[0]["serial"] == "A"
