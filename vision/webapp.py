"""Local web app: live camera view and a hands-free test that follows the board by itself.

Runs on the laptop next to the camera: ``python -m vision app --variant-dir variants/wlc_live``.
The phone only supplies the picture. Standard library only (http.server), no extra packages.
"""
from __future__ import annotations

import json
import re
import threading
import time
import webbrowser
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import cv2

from .auto import AutoTester
from .camera import CameraState, CaptureThread
from .checks import camera_blank
from .config import VisionConfig
from .detect import draw_overlay
from .evidence import EvidenceLog
from .stages import stage_names

PAGE = Path(__file__).parent / "web" / "index.html"
EVIDENCE_NAME = re.compile(r"^[A-Za-z0-9_.-]+\.jpg$")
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
    ) -> None:
        self.cfg, self.state, self.capture = cfg, state, capture
        self.evidence, self.runs_dir = evidence, runs_dir
        runs_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.tester = AutoTester(
            seq, cfg.variant, on_finish=self.save_run, save_image=self.save_image,
            stable_frames=cfg.stable_frames,
        )
        self.fed_until = 0.0
        self.roles = {
            name: info.get("role_proposed", "")
            for name, info in seq.get("led_map", {}).get("fitted", {}).items()
        }
        self.steps = [
            {"id": s, "instruction": INSTRUCTIONS.get(s, "Set the board to this stage.")}
            for s in stage_names(seq)
        ]

    # ---- following the board ----
    def pump(self) -> None:
        """Hand every new camera frame to the tester."""
        with self.state.cv:
            new = [(ts, p) for ts, p in self.state.frames if ts > self.fed_until]
        with self.lock:
            for ts, pattern in new:
                self.tester.feed(ts, pattern)
                self.fed_until = ts
            self.state.summary = self.headline()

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
        run["file"] = name
        (self.runs_dir / name).write_text(json.dumps(run, indent=2), encoding="utf-8")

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
        return {
            "variant": self.cfg.variant,
            "camera": "error" if self.capture.error else ("blank" if blank else "ok"),
            "camera_error": self.capture.error,
            "board": "unknown" if obs is None else ("ok" if pattern is not None else "shifted"),
            "leds": leds,
            "steps": self.steps,
            "auto": auto,
        }

    def recent_runs(self, limit: int = 8) -> list[dict[str, Any]]:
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

    # ---- the few things an operator may do ----
    def set_serial(self, serial: str) -> None:
        with self.lock:
            self.tester.serial = serial[:40]

    def reset(self) -> None:
        """Drop the current board (saved runs stay) and wait for the next one."""
        with self.lock:
            self.tester.reset()


def make_handler(app: App, stop: threading.Event) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # keep the console quiet
            pass

        def _send(self, code: int, body: bytes, kind: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, data: Any, code: int = 200) -> None:
            self._send(code, json.dumps(data).encode(), "application/json")

        def _body(self) -> dict[str, Any]:
            length = min(int(self.headers.get("Content-Length") or 0), 4096)
            try:
                data = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                return {}
            return data if isinstance(data, dict) else {}

        def do_GET(self) -> None:
            path = self.path.split("?")[0]
            if path in ("/", "/index.html"):
                self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            elif path == "/api/status":
                self._json(app.status())
            elif path == "/api/runs":
                self._json(app.recent_runs())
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

        def do_POST(self) -> None:
            path, body = self.path.split("?")[0], self._body()
            if path == "/api/serial":
                app.set_serial(str(body.get("serial", "")))
                self._json({"ok": True})
            elif path == "/api/reset":
                app.reset()
                self._json({"ok": True})
            else:
                self._json({"error": "not found"}, 404)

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
    url = f"http://{'localhost' if host in ('127.0.0.1', '0.0.0.0') else host}:{port}"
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
