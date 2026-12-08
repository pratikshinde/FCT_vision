import json
import threading
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from types import SimpleNamespace

from vision.camera import CameraState
from vision.evidence import EvidenceLog
from vision.pcb import PcbLink, fake_stat, make_frame
from vision.synth import synthetic_config
from vision.webapp import App, make_handler

SEQ = {
    "stages": [
        {"stage": "all_sensors_off", "end_state_lit": {"LED1": "red"}},
        {"stage": "water_flow", "end_state_lit": {}, "flow_chase": {"leds_in_order": ["LED9"]}},
    ],
    "led_map": {"fitted": {"LED1": {"role_proposed": "test"}}},
}


def make_app(tmp_path, db_path=None, pcb=None):
    cfg = synthetic_config()
    capture = SimpleNamespace(last_observation=None, error=None)
    return App(
        cfg,
        CameraState(cfg),
        capture,
        SEQ,
        EvidenceLog(tmp_path / "ev"),
        tmp_path / "runs",
        db_path=db_path or (tmp_path / "data" / "fct.db"),
        pcb=pcb,
    )


def feed(app, start, pattern, seconds):
    for i in range(int(seconds * 30)):
        app.state.publish(start + i / 30, pattern, None)
        app.pump()


@contextmanager
def serve_app(app):
    stop = threading.Event()
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app, stop))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        stop.set()
        server.shutdown()
        server.server_close()


def http_req(port, method, path, body=None, headers=None):
    conn = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        return resp.status, dict(resp.getheaders()), resp.read()
    finally:
        conn.close()


def test_status(tmp_path):
    status = make_app(tmp_path).status()
    assert [s["id"] for s in status["steps"]] == ["all_sensors_off", "water_flow"]
    assert status["auto"]["phase"] == "waiting" and status["board"] == "unknown"
    assert status["db_error"] is None
    assert status["can_attach_serial"] is False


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

    history = app.list_history()
    assert len(history) == 1
    assert history[0]["board_uid"] == "SN 1/../X"
    assert history[0]["verdict"] == "INCOMPLETE"


def test_reset_drops_the_board_and_clears_serial(tmp_path):
    app = make_app(tmp_path)
    app.set_serial("wlc-55")
    feed(app, 1.0, {"LED1": "red"}, 3)
    app.reset()
    status = app.status()
    assert status["auto"]["phase"] == "waiting"
    assert status["auto"]["serial"] == ""
    assert status["auto"]["last_run"] is None


def test_attach_serial_after_unidentified_run_only_once(tmp_path):
    app = make_app(tmp_path)
    feed(app, 1.0, {"LED1": "red"}, 3)
    feed(app, 4.0, {"LED1": "red", "LED9": "green"}, 9)  # flow done; board stays on the bench
    assert app.status()["auto"]["phase"] == "done"

    assert app.status()["can_attach_serial"] is True
    runs = app.list_history()
    assert len(runs) == 1 and runs[0]["board_uid"] is None

    # Typing an ID after an unidentified run attaches it and leaves next board serial blank.
    res = app.set_serial("  wlc-07 ")
    assert res["attached_run_id"] == runs[0]["id"]
    assert res["serial"] == ""
    assert app.status()["auto"]["serial"] == ""
    assert app.status()["can_attach_serial"] is False
    assert app.get_history_run(runs[0]["id"])["board_uid"] == "WLC-07"

    # Typing another ID now sets serial for the NEXT board without overwriting run #1.
    res2 = app.set_serial("wlc-08")
    assert res2["attached_run_id"] is None
    assert res2["serial"] == "WLC-08"
    assert app.get_history_run(runs[0]["id"])["board_uid"] == "WLC-07"


def test_database_error_does_not_stop_live_testing_or_json(tmp_path):
    # Point db_path at an existing directory so sqlite3 cannot open it as a database.
    bad_db = tmp_path / "not_a_file"
    bad_db.mkdir()
    app = make_app(tmp_path, db_path=bad_db)
    assert app.status()["db_error"] is not None

    feed(app, 1.0, {"LED1": "red"}, 3)
    feed(app, 10.0, None, 6)

    json_files = list((tmp_path / "runs").glob("*.json"))
    assert len(json_files) == 1
    assert app.status()["db_error"] is not None
    assert len(app.recent_runs()) == 1


def test_http_history_and_board_endpoints(tmp_path):
    app = make_app(tmp_path)
    app.set_serial("WLC-101")
    feed(app, 1.0, {"LED1": "red"}, 3)
    feed(app, 10.0, None, 6)

    with serve_app(app) as port:
        code, _, html = http_req(port, "GET", "/history")
        assert code == 200 and b"FCT Vision" in html

        # POST without Content-Type: application/json must be rejected.
        code, _, _ = http_req(port, "POST", "/api/boards", body=b'{"ids": ["X"]}')
        assert code == 415

        # Bulk registration larger than the old 4096-byte body limit must succeed.
        bulk_ids = [f"BULK-{i:04d}" for i in range(400)]
        payload = json.dumps({"ids": bulk_ids}).encode("utf-8")
        assert len(payload) > 4096
        code, _, raw = http_req(
            port,
            "POST",
            "/api/boards",
            body=payload,
            headers={"Content-Type": "application/json"},
        )
        assert code == 200
        reg = json.loads(raw)
        assert len(reg["added"]) == 400

        code, _, raw = http_req(port, "GET", "/api/boards")
        assert code == 200
        boards = json.loads(raw)
        assert any(b["board_uid"] == "WLC-101" and b["test_count"] == 1 for b in boards)
        assert any(b["board_uid"] == "BULK-0001" and b["latest_verdict"] == "NOT TESTED" for b in boards)

        code, _, raw = http_req(port, "GET", "/api/history?board=wlc-101&verdict=INCOMPLETE")
        assert code == 200
        runs = json.loads(raw)
        assert len(runs) == 1
        run_id = runs[0]["id"]

        code, _, raw = http_req(port, "GET", f"/api/history/{run_id}")
        assert code == 200
        detail = json.loads(raw)
        assert detail["board_uid"] == "WLC-101"
        assert [s["stage"] for s in detail["stages"]] == ["all_sensors_off", "water_flow"]

        code, _, _ = http_req(port, "GET", "/api/history/999999")
        assert code == 404

        code, headers, raw = http_req(port, "GET", "/api/export.csv?board=WLC-101")
        assert code == 200
        assert "text/csv" in headers.get("Content-Type", "")
        assert b"WLC-101" in raw and b"INCOMPLETE" in raw


def test_id_scanned_after_removal_goes_to_the_next_board(tmp_path):
    app = make_app(tmp_path)
    feed(app, 1.0, {"LED1": "red"}, 3)
    feed(app, 10.0, None, 6)  # finished without an id, then removed from the bench
    assert not app.status()["can_attach_serial"]
    result = app.set_serial("next-board")
    assert result["attached_run_id"] is None and app.tester.serial == "NEXT-BOARD"


def finish_run_with_pcb(tmp_path, simulated):
    link = PcbLink("test", simulated)
    app = make_app(tmp_path, pcb=link)
    feed(app, 1.0, {"LED1": "red"}, 3)
    link.feed(make_frame("ID,WLC,1.0,ABC123"))
    link.feed(fake_stat(1, "all_sensors_off"))
    feed(app, 4.0, {"LED1": "red"}, 1)
    feed(app, 10.0, None, 6)
    return app


def test_real_pcb_id_is_used_when_none_was_typed(tmp_path):
    assert finish_run_with_pcb(tmp_path, False).list_history()[0]["board_uid"] == "ABC123"


def test_simulated_pcb_id_never_reaches_history(tmp_path):
    assert finish_run_with_pcb(tmp_path, True).list_history()[0]["board_uid"] is None


def test_pcb_disagreement_is_reported_after_a_delay(tmp_path, monkeypatch):
    link = PcbLink("test", False)
    app = make_app(tmp_path, pcb=link)
    feed(app, 1.0, {"LED1": "red"}, 3)
    app.seq = {**app.seq, "pcb_led_map": {"L_SUMP_25": "LED5", "L_SUMP_50": "LED1"}}
    clock = [100.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])
    link.feed(fake_stat(1, "sump_25"))
    assert app.status()["pcb"]["mismatches"] == []
    clock[0] += 4
    link.feed(fake_stat(2, "sump_25"))
    assert [m["led"] for m in app.status()["pcb"]["mismatches"]] == ["LED5", "LED1"]  # PCB-only first, then camera-only


def test_pcb_leds_are_not_compared_without_a_map(tmp_path, monkeypatch):
    link = PcbLink("test", False)
    app = make_app(tmp_path, pcb=link)
    feed(app, 1.0, {"LED1": "red"}, 3)
    clock = [100.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])
    link.feed(fake_stat(1, "sump_25"))
    app.status()
    clock[0] += 4
    link.feed(fake_stat(2, "sump_25"))
    status = app.status()["pcb"]
    assert status["mismatches"] == [] and status["driven"] == [] and status["mapped"] == []


def test_station_password_is_only_given_to_this_computer(tmp_path):
    link = PcbLink("test", False)
    link.feed("# station password examplekey")
    with serve_app(make_app(tmp_path, pcb=link)) as port:
        status, _, body = http_req(port, "GET", "/api/station/password")
        assert status == 200 and json.loads(body)["password"] == "examplekey"
        status, _, body = http_req(port, "GET", "/api/station/password",
                                   headers={"Host": "attacker.example"})
        assert status == 403 and b"examplekey" not in body


def station_app(tmp_path):
    link = PcbLink("COM_TEST", False)
    link.feed(fake_stat(1, "all_sensors_off"))
    return make_app(tmp_path, pcb=link), link


def sent(link):
    """True if a start/stop line was requested since the last call."""
    asked = link.test_request.is_set()
    link.test_request.clear()
    return asked


def test_sensor_test_starts_itself_once_when_the_board_is_seen(tmp_path):
    app, link = station_app(tmp_path)
    feed(app, 1.0, {"LED1": "red"}, 3)
    assert app.tester.phase == "testing" and sent(link)
    link.feed("# test start")
    feed(app, 4.0, {"LED1": "red"}, 2)
    assert not sent(link)


def test_reset_stops_a_running_test_then_starts_a_new_one(tmp_path):
    app, link = station_app(tmp_path)
    feed(app, 1.0, {"LED1": "red"}, 3)
    sent(link)
    link.feed("# test start")
    app.new_board()
    assert sent(link)  # stop
    feed(app, 10.0, {"LED1": "red"}, 3)
    assert not sent(link)  # not before the station confirms the stop
    link.feed("# test stopped, all sensors off")
    feed(app, 14.0, {"LED1": "red"}, 1)
    assert sent(link)  # start


def test_stop_button_is_not_undone_by_the_auto_start(tmp_path):
    app, link = station_app(tmp_path)
    link.feed("# test start")
    assert app.station_test() is None and sent(link)  # stop
    link.feed("# test stopped, all sensors off")
    feed(app, 1.0, {"LED1": "red"}, 3)
    assert app.tester.phase == "testing" and not sent(link)


def test_start_button_sends_only_one_command(tmp_path):
    app, link = station_app(tmp_path)
    assert app.station_test() is None and sent(link)
    feed(app, 1.0, {"LED1": "red"}, 3)
    assert not sent(link)
