import csv
import io
import json
import sqlite3

import pytest

from vision.db import SCHEMA_VERSION, HistoryDB, csv_safe, normalize_board_uid


def sample_run(
    *,
    serial: str = "wlc-001",
    verdict: str = "PASS",
    finished: str = "2026-12-03T06:26:25+00:00",
    file: str | None = "20261203T062625Z_wlc001.json",
    steps: dict | None = None,
    missing_steps: list[str] | None = None,
    reason: str = "all stages judged",
) -> dict:
    return {
        "variant": "WLC",
        "serial": serial,
        "verdict": verdict,
        "reason": reason,
        "started": "2026-12-03T06:25:25+00:00",
        "finished": finished,
        "missing_steps": missing_steps or [],
        "file": file,
        "steps": steps
        if steps is not None
        else {
            "all_sensors_off": {
                "ok": True,
                "problems": [],
                "seen": {"LED3": "red"},
                "image": None,
                "utc": "2026-12-03T06:25:30+00:00",
            },
            "water_flow": {
                "ok": verdict == "PASS",
                "problems": [] if verdict == "PASS" else ["LED12 never lit"],
                "seen": ["LED6", "LED7", "LED8"],
                "image": None if verdict == "PASS" else "20261203T062622Z.jpg",
                "utc": "2026-12-03T06:26:22+00:00",
            },
        },
    }


def test_schema_version_indexes_and_constraints(tmp_path):
    db_file = tmp_path / "data" / "fct.db"
    HistoryDB(db_file)

    conn = sqlite3.connect(db_file)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        indexes = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
        }
        assert "idx_runs_board_id" in indexes
        assert "idx_stage_results_run_id" in indexes
        views = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='view'").fetchall()
        }
        assert "board_summary" in views

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO runs(variant, verdict, finished_at) VALUES ('WLC', 'BOGUS', '2026-01-01T00:00:00+00:00')"
            )
    finally:
        conn.close()


def test_normalize_board_uid():
    assert normalize_board_uid("  wlc   001 \t ") == "WLC 001"
    assert normalize_board_uid("   ") == ""
    long_id = "a" * 39 + "  bbb"
    assert len(normalize_board_uid(long_id)) <= 40
    assert normalize_board_uid("x" * 50) == "X" * 40


def test_save_run_and_stages_including_not_run(tmp_path):
    db = HistoryDB(tmp_path / "fct.db")
    run = sample_run(
        serial="  wlc  10 ",
        verdict="INCOMPLETE",
        reason="board removed",
        steps={
            "all_sensors_off": {
                "ok": False,
                "problems": ["LED3 off"],
                "seen": {},
                "image": "fail1.jpg",
                "utc": "2026-12-03T06:25:30+00:00",
            }
        },
        missing_steps=["sump_25", "water_flow"],
    )
    run_id = db.record_run(run, stage_order=["all_sensors_off", "sump_25", "water_flow"])
    assert run_id is not None

    detail = db.get_run(run_id)
    assert detail is not None
    assert detail["board_uid"] == "WLC 10"
    assert detail["verdict"] == "INCOMPLETE"
    assert detail["passed"] == 0 and detail["total"] == 3
    assert [(s["position"], s["stage"], s["result"]) for s in detail["stages"]] == [
        (1, "all_sensors_off", "FAIL"),
        (2, "sump_25", "NOT_RUN"),
        (3, "water_flow", "NOT_RUN"),
    ]
    assert detail["stages"][0]["problem"] == "LED3 off"
    assert detail["stages"][0]["picture"] == "fail1.jpg"
    assert detail["stages"][0]["seen"] == {}
    assert detail["stages"][1]["seen"] is None


def test_retest_keeps_every_run_and_updates_summary(tmp_path):
    db = HistoryDB(tmp_path / "fct.db")
    r1 = db.record_run(
        sample_run(
            serial="wlc-42",
            verdict="FAIL",
            finished="2026-12-03T06:00:00+00:00",
            file="run1.json",
        )
    )
    r2 = db.record_run(
        sample_run(
            serial="  WLC-42 ",
            verdict="PASS",
            finished="2026-12-03T07:00:00+00:00",
            file="run2.json",
        )
    )
    assert r1 != r2

    runs = db.list_runs(board="wlc-42")
    assert [r["id"] for r in runs] == [r2, r1]
    assert [r["verdict"] for r in runs] == ["PASS", "FAIL"]

    boards = db.list_boards()
    assert len(boards) == 1
    assert boards[0]["board_uid"] == "WLC-42"
    assert boards[0]["test_count"] == 2
    assert boards[0]["latest_verdict"] == "PASS"
    assert boards[0]["last_tested_at"] == "2026-12-03T07:00:00+00:00"


def test_run_without_id_then_attached_once(tmp_path):
    db = HistoryDB(tmp_path / "fct.db")
    run_id = db.record_run(sample_run(serial="", verdict="PASS", file="noid.json"))
    assert run_id is not None

    before = db.get_run(run_id)
    assert before is not None and before["board_uid"] is None
    assert db.list_boards() == []

    assert db.attach_board(run_id, "  sn-99 ") is True
    after = db.get_run(run_id)
    assert after is not None and after["board_uid"] == "SN-99"

    # Must never overwrite an already assigned board ID.
    assert db.attach_board(run_id, "SN-100") is False
    still = db.get_run(run_id)
    assert still is not None and still["board_uid"] == "SN-99"


def test_register_boards_in_advance(tmp_path):
    db = HistoryDB(tmp_path / "fct.db")
    res = db.register_boards([" wlc-01 ", "WLC-02", "", "  ", "WLC-01"], variant="WLC")
    assert res["added"] == ["WLC-01", "WLC-02"]
    assert res["existing"] == ["WLC-01"]
    assert res["ignored"] == 2

    res2 = db.register_boards(["WLC-02", "wlc-03"], variant="WLC")
    assert res2["added"] == ["WLC-03"]
    assert res2["existing"] == ["WLC-02"]

    boards = {b["board_uid"]: b for b in db.list_boards()}
    assert set(boards) == {"WLC-01", "WLC-02", "WLC-03"}
    assert boards["WLC-01"]["test_count"] == 0
    assert boards["WLC-01"]["latest_verdict"] == "NOT TESTED"
    assert boards["WLC-01"]["last_tested_at"] is None


def test_search_and_filter(tmp_path):
    db = HistoryDB(tmp_path / "fct.db")
    db.record_run(sample_run(serial="ALPHA-01", verdict="PASS", file="a.json"))
    db.record_run(sample_run(serial="ALPHA-02", verdict="FAIL", file="b.json"))
    db.record_run(sample_run(serial="BETA-01", verdict="INCOMPLETE", file="c.json"))
    db.record_run(sample_run(serial="", verdict="FAIL", file="d.json"))

    assert len(db.list_runs()) == 4
    assert [r["board_uid"] for r in db.list_runs(board="alpha")] == ["ALPHA-02", "ALPHA-01"]
    assert [r["board_uid"] for r in db.list_runs(board="alpha", verdict="FAIL")] == ["ALPHA-02"]
    assert len(db.list_runs(verdict="FAIL")) == 2
    assert [r["board_uid"] for r in db.list_runs(verdict="INCOMPLETE")] == ["BETA-01"]
    # Wildcards in search query must be treated literally, not as SQL wildcards.
    assert db.list_runs(board="%") == []


def test_csv_export_and_formula_injection_protection(tmp_path):
    assert csv_safe("=SUM(A1)") == "'=SUM(A1)"
    assert csv_safe("+44123") == "'+44123"
    assert csv_safe("-bad") == "'-bad"
    assert csv_safe("@cmd") == "'@cmd"
    assert csv_safe(" =cmd") == "' =cmd"
    assert csv_safe("WLC-001") == "WLC-001"

    db = HistoryDB(tmp_path / "fct.db")
    db.record_run(
        sample_run(
            serial="=CMD|' /C calc'!A0",
            verdict="FAIL",
            reason="+manual",
            file="evil.json",
            steps={
                "s1": {
                    "ok": False,
                    "problems": ["-bad led", "@fault"],
                    "seen": {},
                    "image": None,
                }
            },
        )
    )
    text = db.export_csv()
    rows = list(csv.DictReader(io.StringIO(text)))
    assert len(rows) == 1
    assert rows[0]["board_uid"].startswith("'=")
    assert rows[0]["reason"].startswith("'+")


def test_import_runs_dir_both_formats_and_idempotent(tmp_path):
    runs_dir = tmp_path / "runs"
    runs_dir.mkdir()

    # Legacy format (steps = {name: {step, ok, results: [{problems, seen, image}]}})
    legacy = {
        "serial": "old-01",
        "started": "2026-12-03T05:41:35+00:00",
        "finished": "2026-12-03T05:42:45+00:00",
        "verdict": "FAIL",
        "variant": "WLC",
        "missing_steps": ["tank_25"],
        "steps": {
            "all_sensors_off": {
                "step": "all_sensors_off",
                "ok": True,
                "results": [
                    {
                        "kind": "stage",
                        "name": "all_sensors_off",
                        "ok": True,
                        "problems": [],
                        "seen": {"LED20": "red"},
                        "image": None,
                        "utc": "2026-12-03T05:42:00+00:00",
                    }
                ],
            },
            "water_flow": {
                "step": "water_flow",
                "ok": False,
                "results": [
                    {
                        "kind": "stage",
                        "name": "water_flow",
                        "ok": True,
                        "problems": [],
                        "seen": {"LED2": "red"},
                        "image": None,
                    },
                    {
                        "kind": "flow",
                        "name": "water_flow",
                        "ok": False,
                        "problems": ["LED12 never lit"],
                        "seen": ["LED6", "LED7", "LED8"],
                        "image": "20261203T054351Z.jpg",
                    },
                ],
            },
        },
    }
    (runs_dir / "20261203T054245Z_old.json").write_text(json.dumps(legacy), encoding="utf-8")

    # Current AutoTester format
    current = sample_run(
        serial="new-02",
        verdict="PASS",
        finished="2026-12-03T06:26:25+00:00",
        file="20261203T062625Z_new.json",
    )
    (runs_dir / "20261203T062625Z_new.json").write_text(json.dumps(current), encoding="utf-8")

    db = HistoryDB(tmp_path / "fct.db")
    first = db.import_runs_dir(runs_dir)
    assert first == {"imported": 2, "skipped": 0, "errors": []}

    # Running import a second time must skip both files with no duplicates.
    second = db.import_runs_dir(runs_dir)
    assert second == {"imported": 0, "skipped": 2, "errors": []}

    runs = db.list_runs()
    assert len(runs) == 2
    by_uid = {r["board_uid"]: r for r in runs}
    assert set(by_uid) == {"OLD-01", "NEW-02"}

    old_detail = db.get_run(by_uid["OLD-01"]["id"])
    assert old_detail is not None
    by_stage = {s["stage"]: s for s in old_detail["stages"]}
    assert by_stage["all_sensors_off"]["result"] == "PASS"
    assert by_stage["water_flow"]["result"] == "FAIL"
    assert by_stage["water_flow"]["problem"] == "LED12 never lit"
    assert by_stage["water_flow"]["picture"] == "20261203T054351Z.jpg"
    assert by_stage["water_flow"]["seen"] == ["LED6", "LED7", "LED8"]
    assert by_stage["tank_25"]["result"] == "NOT_RUN"
