"""Local web app: live camera view and a hands-free test that follows the board by itself.

Runs on the laptop next to the camera: ``python -m vision app --variant-dir variants/wlc_live``.
The phone only supplies the picture. Standard library only (http.server), no extra packages.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
import webbrowser
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import cv2

from .auto import AutoTester
from .camera import CameraState, CaptureThread
from .checks import camera_blank
from .config import VisionConfig
from .db import HistoryDB, normalize_board_uid
from .detect import draw_overlay
from .evidence import EvidenceLog
from .pcb import PcbLink, compare_leds, read_serial, run_fake
from .stages import chase_order, stage_names

WEB_DIR = Path(__file__).parent / "web"
PAGE = WEB_DIR / "index.html"
HISTORY_PAGE = WEB_DIR / "history.html"
REACT_DIR = WEB_DIR / "app"  # built from ui/ with `npm run build`
ASSET_NAME = re.compile(r"^/app/assets/([A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*\.(js|css))$")
MISMATCH_AFTER_S = 3.0  # the PCB reports once a second; ignore disagreements while changing
COMMAND_WAIT_S = 5.0  # a start or stop the station has not confirmed by then is forgotten
EVIDENCE_NAME = re.compile(r"^[A-Za-z0-9_.-]+\.jpg$")
HISTORY_ID = re.compile(r"^/api/history/(\d+)$")
MAX_BODY_BYTES = 262_144  # 256 KiB, enough for bulk board ID registration
INSTRUCTIONS = {
    "all_sensors_off": "Load the board and power it, with every sensor input off.",
    "sump_25": "Set the sump level input to 25%.",
    "sump_50": "Set the sump level input to 50%.",
    "sump_100": "Set the sump level input to 100%.",
    "water_flow": "Start the water flow and keep the LEDs chasing for about 8 s.",
    "tank_25": "Set the tank level input to 25%.",
    "tank_50": "Set the tank level input to 50%.",
    "tank_100_motor_off": "Set the tank level to 100% and wait for the motor LED to go off.",
}


class DatabaseError(RuntimeError):
    """Raised when the SQLite history database is unavailable."""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class App:
    """Everything the web page can see or do, kept independent of the HTTP layer."""

    def __init__(
        self,
        cfg: VisionConfig,
        state: CameraState,
        capture: CaptureThread,
        seq: dict[str, Any],
        evidence: EvidenceLog,
        runs_dir: Path,
        db_path: Path | None = None,
        pcb: PcbLink | None = None,
    ) -> None:
        self.cfg, self.state, self.capture = cfg, state, capture
        self.evidence, self.runs_dir = evidence, runs_dir
        runs_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path if db_path is not None else runs_dir.parent / "data" / "fct.db"
        self.db: HistoryDB | None = None
        self.db_error: str | None = None
        self._unassigned_run_id: int | None = None
        self.lock = threading.Lock()
        self.stage_order = stage_names(seq)
        self.seq, self.pcb = seq, pcb
        self.run_uid = ""  # board id reported by a real PCB during the current run
        self.mismatch_since: dict[str, float] = {}
        self.fake_stage = "all_sensors_off"
        self.tester = AutoTester(
            seq, cfg.variant, on_finish=self.save_run, save_image=self.save_image,
            stable_frames=cfg.stable_frames,
        )
        self.fed_until = 0.0
        self.seen_run = 0  # the camera run for which the station test was already dealt with
        self.command: tuple[str, float] | None = None  # "start"/"stop" sent, not yet confirmed
        self.auto_hold = False  # the operator stopped the test: wait for Reset
        self.roles = {
            name: info.get("role_proposed", "")
            for name, info in seq.get("led_map", {}).get("fitted", {}).items()
        }
        self.steps = [
            {"id": s, "instruction": INSTRUCTIONS.get(s, "Set the board to this stage.")}
            for s in self.stage_order
        ]
        self._ensure_db()

    def _ensure_db(self) -> HistoryDB | None:
        if self.db is not None:
            return self.db
        try:
            self.db = HistoryDB(self.db_path)
            self.db_error = None
        except (sqlite3.Error, OSError) as exc:
            self.db_error = f"Database error: {exc}"
            return None
        return self.db

    def _require_db(self) -> HistoryDB:
        db = self._ensure_db()
        if db is None:
            raise DatabaseError(self.db_error or "Database unavailable")
        return db

    # ---- the PCB's own data ----
    def start_pcb(self, stop: threading.Event) -> None:
        if self.pcb is None:
            return
        link = self.pcb
        if link.simulated:
            thread = threading.Thread(target=run_fake, args=(link, self.fake_state, stop), daemon=True)
        else:
            thread = threading.Thread(target=read_serial, args=(link, link.source, stop), daemon=True)
        thread.start()

    def _station_blocker(self) -> str | None:
        """Why the station cannot be told to start or stop, or None."""
        if self.pcb is None or self.pcb.simulated:
            return "No station is connected. Start the app with --pcb COMx."
        if "://" in self.pcb.source and not os.environ.get("FCT_STATION_PASSWORD"):
            return "Set FCT_STATION_PASSWORD before starting the app to control a network station."
        if self.pcb.snapshot()["state"] != "ok":
            return "No PCB data is arriving, so the sensor test was not started."
        return None

    def _send(self, kind: str) -> None:
        """The station has one command that starts or stops; ``kind`` is what we expect of it."""
        assert self.pcb is not None
        self.command = (kind, time.monotonic())
        self.pcb.test_request.set()

    def station_test(self) -> str | None:
        """Start (or stop) the sensor sequence on the ESP32 station; returns why it cannot."""
        problem = self._station_blocker()
        if problem:
            return problem
        assert self.pcb is not None
        stopping = self.pcb.station_running()
        self.reset()
        self.auto_hold = stopping
        self._send("stop" if stopping else "start")
        return None

    def new_board(self) -> None:
        """Reset button: forget the board, stop a running sensor test, start afresh."""
        self.reset()
        self.auto_hold = False
        if self._station_blocker() is None and self.pcb is not None and self.pcb.station_running():
            self._send("stop")

    def auto_start(self) -> None:
        """Start the station's sensor test once for every run the camera begins."""
        if self.tester.phase != "testing" or self.tester.runs == self.seen_run:
            return
        if self._station_blocker() is not None or self.pcb is None:
            return  # try again on the next frame
        running = self.pcb.station_running()
        if self.command is not None:
            kind, sent = self.command
            confirmed = running == (kind == "start")
            if confirmed or time.monotonic() - sent > COMMAND_WAIT_S:
                self.command = None
            elif kind == "stop":
                return  # start only after the old test has stopped
        starting = self.command is not None and self.command[0] == "start"
        self.seen_run = self.tester.runs
        if not (running or starting or self.auto_hold):
            self._send("start")

    def fake_state(self) -> str:
        """The simulated PCB follows whichever stage the camera currently recognises."""
        with self.lock:
            if self.tester.phase == "waiting":
                self.fake_stage = "all_sensors_off"
            else:
                self.fake_stage = self.tester.current or self.fake_stage
        return self.fake_stage

    def pcb_status(self) -> dict[str, Any] | None:
        if self.pcb is None:
            return None
        data = self.pcb.snapshot()
        with self.lock:
            seen = self.tester.seen
        found: list[dict[str, str]] = []
        # Which PCB LED each firmware signal drives. Unlisted LEDs are not compared.
        led_map: dict[str, str] = self.seq.get("pcb_led_map", {})
        signals = data["text"]["signals"] if data["text"] else []
        data["driven"] = sorted(led_map[s] for s in signals if s in led_map)
        data["mapped"] = sorted(set(led_map.values()))
        if data["state"] == "ok" and seen is not None and led_map:
            skip = set(chase_order(self.seq)) | set(self.seq.get("ignore_in_stage_checks", []))
            known = {name: colour for name, colour in seen.items() if name in led_map.values()}
            found = compare_leds(set(data["driven"]), known, skip)
        now = time.monotonic()
        keys = {m["led"] + m["problem"] for m in found}
        self.mismatch_since = {k: self.mismatch_since.get(k, now) for k in keys}
        data["mismatches"] = [
            m for m in found if now - self.mismatch_since[m["led"] + m["problem"]] >= MISMATCH_AFTER_S
        ]
        return data

    # ---- following the board ----
    def pump(self) -> None:
        """Hand every new camera frame to the tester."""
        if self.pcb is not None and not self.pcb.simulated and self.tester.phase == "testing":
            ident = self.pcb.snapshot()["id"]
            if ident:
                self.run_uid = ident["uid"]
        with self.state.cv:
            new = [(ts, p) for ts, p in self.state.frames if ts > self.fed_until]
        with self.lock:
            for ts, pattern in new:
                self.tester.feed(ts, pattern)
                if self.tester.phase != "done":
                    self._unassigned_run_id = None
                self.fed_until = ts
            self.state.summary = self.headline()
        self.auto_start()

    def monitor(self, stop: threading.Event) -> None:
        while not stop.wait(0.2):
            self.pump()

    def headline(self) -> str:
        t = self.tester
        if t.phase == "done" and t.last_run:
            return f"BOARD {t.last_run['verdict']}"
        if t.phase == "testing":
            return f"TESTING  now: {t.current or '...'}  next: {t.next_stage()}"
        return "WAITING FOR BOARD"

    def save_image(self) -> str | None:
        if self.state.latest is None:
            return None
        saved = self.evidence.save_image(self.state.latest)
        return Path(saved).name if saved else None

    def save_run(self, run: dict[str, Any]) -> None:
        safe = re.sub(r"[^A-Za-z0-9_-]", "", run["serial"]) or "board"
        name = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ") + f"_{safe}.json"
        if not run.get("serial") and self.run_uid:
            run["serial"] = normalize_board_uid(self.run_uid)
        self.run_uid = ""
        run["file"] = name
        (self.runs_dir / name).write_text(json.dumps(run, indent=2), encoding="utf-8")

        db = self._ensure_db()
        if db is None:
            self._unassigned_run_id = None
            return
        try:
            run_id = db.record_run(run, stage_order=self.stage_order, source_file=name)
            self.db_error = None
            if run_id is not None:
                run["id"] = run_id
                uid = normalize_board_uid(str(run.get("serial") or ""))
                self._unassigned_run_id = None if uid else run_id
        except (sqlite3.Error, OSError, ValueError) as exc:
            self.db_error = f"Database error: {exc}"
            self._unassigned_run_id = None

    # ---- reading ----
    def status(self) -> dict[str, Any]:
        obs = self.capture.last_observation
        pattern = obs.pattern if obs else None
        counts = obs.counts if obs else {}
        blank = camera_blank(self.state)
        leds = [
            {
                "name": name,
                "role": self.roles.get(name, ""),
                "state": "?" if pattern is None else pattern.get(name, "off"),
                "reading": counts.get(name),
            }
            for name in self.cfg.leds
        ]
        with self.lock:
            auto = json.loads(json.dumps(self.tester.snapshot()))
            can_attach = (
                self._unassigned_run_id is not None
                and self.tester.phase == "done"
                and self.tester.last_run is not None
                and not self.tester.last_run.get("serial")
            )
            db_error = self.db_error
        return {
            "variant": self.cfg.variant,
            "camera": "error" if self.capture.error else ("blank" if blank else "ok"),
            "camera_error": self.capture.error,
            "board": "unknown" if obs is None else ("ok" if pattern is not None else "shifted"),
            "leds": leds,
            "steps": self.steps,
            "auto": auto,
            "pcb": self.pcb_status(),
            "can_attach_serial": can_attach,
            "db_error": db_error,
        }

    def recent_runs(self, limit: int = 8) -> list[dict[str, Any]]:
        db = self._ensure_db()
        if db is not None:
            try:
                rows = db.list_runs(limit=limit)
                self.db_error = None
                return [
                    {
                        "id": r["id"],
                        "file": r["source_file"],
                        "serial": r["board_uid"] or "",
                        "verdict": r["verdict"],
                        "finished": r["finished_at"],
                    }
                    for r in rows
                ]
            except (sqlite3.Error, OSError) as exc:
                self.db_error = f"Database error: {exc}"
        files = sorted(self.runs_dir.glob("*.json"), reverse=True)[:limit]
        out = []
        for path in files:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                out.append({"file": path.name, "serial": data.get("serial"),
                            "verdict": data.get("verdict"), "finished": data.get("finished")})
            except (OSError, ValueError):
                continue
        return out

    # ---- history queries ----
    def list_boards(self, board: str = "") -> list[dict[str, Any]]:
        db = self._require_db()
        try:
            rows = db.list_boards(board=board)
            self.db_error = None
            return rows
        except (sqlite3.Error, OSError) as exc:
            self.db_error = f"Database error: {exc}"
            raise DatabaseError(self.db_error) from exc

    def register_boards(self, ids: list[str]) -> dict[str, Any]:
        db = self._require_db()
        try:
            res = db.register_boards(ids, variant=self.cfg.variant)
            self.db_error = None
            return res
        except (sqlite3.Error, OSError) as exc:
            self.db_error = f"Database error: {exc}"
            raise DatabaseError(self.db_error) from exc

    def list_history(
        self, *, board: str = "", verdict: str = "", limit: int = 200
    ) -> list[dict[str, Any]]:
        db = self._require_db()
        try:
            rows = db.list_runs(board=board, verdict=verdict, limit=limit)
            self.db_error = None
            return rows
        except (sqlite3.Error, OSError) as exc:
            self.db_error = f"Database error: {exc}"
            raise DatabaseError(self.db_error) from exc

    def get_history_run(self, run_id: int) -> dict[str, Any] | None:
        db = self._require_db()
        try:
            row = db.get_run(run_id)
            self.db_error = None
            return row
        except (sqlite3.Error, OSError) as exc:
            self.db_error = f"Database error: {exc}"
            raise DatabaseError(self.db_error) from exc

    def export_csv(self, *, board: str = "", verdict: str = "") -> str:
        db = self._require_db()
        try:
            text = db.export_csv(board=board, verdict=verdict)
            self.db_error = None
            return text
        except (sqlite3.Error, OSError) as exc:
            self.db_error = f"Database error: {exc}"
            raise DatabaseError(self.db_error) from exc

    # ---- the few things an operator may do ----
    def set_serial(self, serial: str) -> dict[str, Any]:
        uid = normalize_board_uid(serial)
        with self.lock:
            if not uid:
                self.tester.serial = ""
                return {"ok": True, "serial": "", "board_uid": "", "attached_run_id": None}
            # Only while the finished board is still on the bench: once it is removed, a scanned
            # id belongs to the next board.
            if (
                self.tester.phase == "done"
                and self._unassigned_run_id is not None
                and self.tester.last_run is not None
                and not self.tester.last_run.get("serial")
            ):
                run_id = self._unassigned_run_id
                db = self._ensure_db()
                if db is not None:
                    try:
                        attached = db.attach_board(run_id, uid, variant=self.cfg.variant)
                        self.db_error = None
                    except (sqlite3.Error, OSError) as exc:
                        self.db_error = f"Database error: {exc}"
                        attached = False
                    if attached:
                        self._unassigned_run_id = None
                        self.tester.last_run["serial"] = uid
                        self.tester.serial = ""
                        return {
                            "ok": True,
                            "serial": "",
                            "board_uid": uid,
                            "attached_run_id": run_id,
                        }
                    self._unassigned_run_id = None
            self.tester.serial = uid
            return {"ok": True, "serial": uid, "board_uid": uid, "attached_run_id": None}

    def reset(self) -> None:
        """Drop the current board (saved runs stay) and wait for the next one."""
        with self.lock:
            self.tester.reset()
            self.tester.serial = ""
            self.tester.last_run = None
            self.run_uid = ""
            self._unassigned_run_id = None


def make_handler(app: App, stop: threading.Event) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # keep the console quiet
            pass

        def _send(
            self,
            code: int,
            body: bytes,
            kind: str,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra_headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, data: Any, code: int = 200) -> None:
            self._send(code, json.dumps(data).encode(), "application/json")

        def _read_json_body(self) -> tuple[dict[str, Any] | None, int | None, str | None]:
            raw_len = self.headers.get("Content-Length")
            try:
                length = int(raw_len) if raw_len is not None else 0
            except ValueError:
                return None, 400, "invalid Content-Length"
            if length < 0:
                return None, 400, "invalid Content-Length"
            if length > MAX_BODY_BYTES:
                return None, 413, f"request body too large (max {MAX_BODY_BYTES} bytes)"
            # Read the body before refusing it, or closing the socket can reset the connection.
            raw = self.rfile.read(length) if length else b"{}"
            ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if ctype != "application/json":
                return None, 415, "Content-Type must be application/json"
            try:
                data = json.loads(raw or b"{}")
            except ValueError:
                return None, 400, "invalid JSON"
            if not isinstance(data, dict):
                return None, 400, "JSON body must be an object"
            return data, None, None

        def do_GET(self) -> None:
            parsed = urlsplit(self.path)
            path = parsed.path
            params = parse_qs(parsed.query)
            def q(key: str) -> str:
                return params.get(key, [""])[0]

            try:
                if path in ("/", "/index.html"):
                    self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
                elif path in ("/app", "/app/") and (REACT_DIR / "index.html").is_file():
                    self._send(200, (REACT_DIR / "index.html").read_bytes(),
                               "text/html; charset=utf-8")
                elif (asset := ASSET_NAME.match(path)) and (REACT_DIR / "assets" / asset[1]).is_file():
                    kind = "text/javascript" if asset[1].endswith(".js") else "text/css"
                    self._send(200, (REACT_DIR / "assets" / asset[1]).read_bytes(),
                               f"{kind}; charset=utf-8")
                elif path in ("/history", "/history.html"):
                    self._send(200, HISTORY_PAGE.read_bytes(), "text/html; charset=utf-8")
                elif path == "/api/station/password":
                    host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
                    if self.client_address[0] != "127.0.0.1" or host not in ("localhost", "127.0.0.1"):
                        self._json({"error": "only available on this computer"}, 403)
                    elif app.pcb is None or app.pcb.station_password is None:
                        self._json({"error": "the station has not reported a password"}, 404)
                    else:
                        self._json({"password": app.pcb.station_password})
                elif path == "/api/status":
                    self._json(app.status())
                elif path == "/api/runs":
                    self._json(app.recent_runs())
                elif path == "/api/boards":
                    self._json(app.list_boards(board=q("board")))
                elif path == "/api/history":
                    self._json(app.list_history(board=q("board"), verdict=q("verdict")))
                elif (match := HISTORY_ID.match(path)) is not None:
                    run = app.get_history_run(int(match.group(1)))
                    if run is None:
                        self._json({"error": "not found"}, 404)
                    else:
                        self._json(run)
                elif path == "/api/export.csv":
                    csv_data = app.export_csv(board=q("board"), verdict=q("verdict"))
                    self._send(
                        200,
                        csv_data.encode("utf-8"),
                        "text/csv; charset=utf-8",
                        {"Content-Disposition": 'attachment; filename="fct_history.csv"'},
                    )
                elif path == "/stream.mjpg":
                    self._stream()
                elif path.startswith("/evidence/"):
                    name = path[len("/evidence/"):]
                    file = app.evidence.directory / name
                    if EVIDENCE_NAME.match(name) and file.is_file():
                        self._send(200, file.read_bytes(), "image/jpeg")
                    else:
                        self._json({"error": "not found"}, 404)
                else:
                    self._json({"error": "not found"}, 404)
            except DatabaseError as exc:
                self._json({"error": str(exc)}, 503)

        def do_POST(self) -> None:
            path = urlsplit(self.path).path
            body, err_code, err_msg = self._read_json_body()
            if err_code is not None or body is None:
                self._json({"error": err_msg or "bad request"}, err_code or 400)
                return

            try:
                if path == "/api/serial":
                    self._json(app.set_serial(str(body.get("serial", ""))))
                elif path == "/api/reset":
                    app.new_board()
                    self._json({"ok": True})
                elif path == "/api/station/test":
                    problem = app.station_test()
                    if problem:
                        self._json({"error": problem}, 409)
                    else:
                        self._json({"ok": True})
                elif path == "/api/boards":
                    ids = body.get("ids")
                    if not isinstance(ids, list) or not all(isinstance(x, str) for x in ids):
                        self._json({"error": "ids must be a list of strings"}, 400)
                        return
                    res = app.register_boards(ids)
                    self._json({"ok": True, **res})
                else:
                    self._json({"error": "not found"}, 404)
            except DatabaseError as exc:
                self._json({"error": str(exc)}, 503)

        def _stream(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                while not stop.is_set():
                    frame = app.state.latest
                    if frame is not None:
                        view = draw_overlay(frame, app.cfg, app.capture.last_observation, app.state.summary)
                        height = int(view.shape[0] * 960 / view.shape[1])
                        ok, jpg = cv2.imencode(".jpg", cv2.resize(view, (960, height)),
                                               [cv2.IMWRITE_JPEG_QUALITY, 70])
                        if ok:
                            self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\n\r\n")
                            self.wfile.write(jpg.tobytes())
                            self.wfile.write(b"\r\n")
                    time.sleep(0.1)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                return

    return Handler


def run_app(
    app: App, host: str, port: int, open_browser: bool
) -> None:
    stop = threading.Event()
    server = ThreadingHTTPServer((host, port), make_handler(app, stop))
    server.daemon_threads = True
    threading.Thread(target=app.monitor, args=(stop,), daemon=True).start()
    app.start_pcb(stop)
    url = f"http://{'localhost' if host in ('127.0.0.1', '0.0.0.0') else host}:{port}"
    if (REACT_DIR / "index.html").is_file():
        url += "/app/"
    print(f"FCT vision app running at {url}   (Ctrl+C to stop)")
    if open_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        server.server_close()
