"""Command line: python -m vision <command> --variant-dir variants/<name> [options]."""
from __future__ import annotations

import argparse
import json
import queue
import sys
import threading
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from .alignment import BoardTracker
from .camera import CameraState, CaptureThread, open_camera, stable_events
from .checks import flow_check, format_result, stage_check
from .config import VisionConfig, load_config
from .detect import draw_overlay, load_templates, observe
from .evidence import EvidenceLog
from .lab import LabSession, serial_transport
from .pcb import PcbLink
from .service import VisionService, compute_revision, serve
from .sources import VideoSource
from .stages import SequenceError, chase_order, load_sequence, stage_names
from .synth import make_frame
from .timeline import led_intervals


def load_variant(
    directory: Path, need_reference: bool
) -> tuple[VisionConfig, bytes, np.ndarray | None, bytes]:
    cfg, config_bytes = load_config(directory / "vision.json")
    reference_path = directory / "reference.png"
    if not reference_path.exists():
        if need_reference:
            raise SystemExit(f"No reference image: run 'setup' and press S ({reference_path})")
        return cfg, config_bytes, None, b""
    reference = cv2.imread(str(reference_path), cv2.IMREAD_GRAYSCALE)
    if reference is None:
        raise SystemExit(f"Cannot read {reference_path}")
    return cfg, config_bytes, reference, reference_path.read_bytes()


def open_source(args: argparse.Namespace, cfg: VisionConfig) -> Any:
    return VideoSource(Path(args.video), cfg) if args.video else open_camera(cfg)


def preview_loop(
    capture: CaptureThread, state: CameraState, cfg: VisionConfig, banner: Any,
    on_key: Any = None, between: Any = None,
) -> None:
    while True:
        if capture.error:
            raise RuntimeError(capture.error)
        if between:
            between()
        frame = state.latest
        if frame is not None:
            view = draw_overlay(frame, cfg, capture.last_observation, banner())
            cv2.imshow("FCT LED vision", view)
        key = cv2.waitKey(1) & 0xFF
        if key == ord("q"):
            return
        if on_key:
            on_key(key, frame)


def cmd_setup(args: argparse.Namespace) -> None:
    directory = Path(args.variant_dir)
    cfg, _, _, _ = load_variant(directory, need_reference=False)
    state = CameraState(cfg)
    capture = CaptureThread(open_source(args, cfg), cfg, None, state)
    capture.start()

    def on_key(key: int, frame: np.ndarray | None) -> None:
        if key == ord("s") and frame is not None:
            if not cv2.imwrite(str(directory / "reference.png"), frame):
                raise RuntimeError("Cannot save reference image")
            print("Saved reference.png (use a frame with ALL LEDs OFF)")

    try:
        preview_loop(capture, state, cfg, lambda: "SETUP: S save reference (LEDs off), Q quit", on_key)
    finally:
        capture.stop_event.set()
        cv2.destroyAllWindows()


def cmd_observe(args: argparse.Namespace) -> None:
    directory = Path(args.variant_dir)
    cfg, _, reference, _ = load_variant(directory, need_reference=False)
    templates = load_templates(reference, cfg) if reference is not None else None
    state = CameraState(cfg)
    capture = CaptureThread(open_source(args, cfg), cfg, templates, state)
    capture.start()
    try:
        preview_loop(capture, state, cfg, lambda: "OBSERVE: Q quit")
    finally:
        capture.stop_event.set()
        cv2.destroyAllWindows()


def cmd_replay(args: argparse.Namespace) -> None:
    """Run the detector over a recorded video and print when each LED state changes."""
    cfg, _, reference, _ = load_variant(Path(args.variant_dir), need_reference=False)
    templates = load_templates(reference, cfg) if reference is not None and not args.no_align else None
    cap = cv2.VideoCapture(args.video)
    if not cap.isOpened():
        raise SystemExit(f"Cannot open {args.video}")
    fps = cap.get(cv2.CAP_PROP_FPS) or cfg.fps
    writer = None
    samples, invalid, index = [], 0, 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        frame = cv2.resize(frame, (cfg.width, cfg.height), interpolation=cv2.INTER_AREA)
        obs = observe(frame, cfg, templates)
        invalid += obs.pattern is None
        samples.append((index / fps, obs.pattern))
        if args.annotate:
            if writer is None:
                writer = cv2.VideoWriter(
                    args.annotate, cv2.VideoWriter.fourcc(*"mp4v"), fps, (cfg.width, cfg.height)
                )
            writer.write(draw_overlay(frame, cfg, obs, f"t={index / fps:6.2f}s"))
        index += 1
    cap.release()
    if writer:
        writer.release()
    print(f"{index} frames, {invalid} invalid, {fps:.1f} fps")
    events = stable_events(samples, cfg.stable_frames, 0.0)
    if args.timeline or args.json:
        intervals = led_intervals(events, index / fps, list(cfg.leds))
        if args.timeline:
            for name, spans in intervals.items():
                if spans:
                    text = "  ".join(f"{s['colour']} {s['from_s']:.1f}-{s['to_s']:.1f}s" for s in spans)
                    print(f"  {name:6s} {text}")
        if args.json:
            report = {"video": Path(args.video).name, "frames": index, "invalid_frames": invalid,
                      "fps": round(fps, 2), "led_intervals": intervals}
            Path(args.json).write_text(json.dumps(report, indent=2), encoding="utf-8")
    else:
        for event in events:
            print(f"  t={event['ms'] / 1000:7.2f}s  {event['observed'] or 'all off'}")


def cmd_record(args: argparse.Namespace) -> None:
    cfg, _, _, _ = load_variant(Path(args.variant_dir), need_reference=False)
    cap = open_camera(cfg)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    writer = cv2.VideoWriter(str(out), cv2.VideoWriter.fourcc(*"mp4v"), cfg.fps, (cfg.width, cfg.height))
    end = time.monotonic() + args.seconds
    print(f"Recording {args.seconds}s to {out} - press Q in the window to stop early")
    try:
        while time.monotonic() < end:
            ok, frame = cap.read()
            if not ok:
                raise RuntimeError("Camera read failed")
            writer.write(frame)
            cv2.imshow("recording", frame)
            if cv2.waitKey(1) & 0xFF == ord("q"):
                break
    finally:
        writer.release()
        cap.release()
        cv2.destroyAllWindows()


def build_service(args: argparse.Namespace, *, track_board: bool = False) -> tuple[Any, ...]:
    directory = Path(args.variant_dir)
    cfg, config_bytes, reference, reference_bytes = load_variant(directory, need_reference=True)
    assert reference is not None
    templates = load_templates(reference, cfg)
    state = CameraState(cfg)
    tracker = BoardTracker(reference, cfg, templates) if track_board else None
    capture = CaptureThread(open_source(args, cfg), cfg, templates, state, tracker=tracker)
    revision = compute_revision(config_bytes, reference_bytes)
    service = VisionService(cfg, state, revision, EvidenceLog(Path(args.evidence)))
    return cfg, state, capture, service


def cmd_lab(args: argparse.Namespace) -> None:
    """Live camera + the ESP32 side typed by hand: no serial port or ESP32 needed."""
    cfg, state, capture, service = build_service(args)
    capture.start()

    def state_text() -> str:
        obs = capture.last_observation
        if obs is None:
            return "no frame yet"
        return f"pattern={obs.pattern} counts={obs.counts} landmarks={obs.landmark_scores}"

    sequence_path = Path(args.variant_dir) / "sequence.json"

    def stage_cmd(words: list[str]) -> str:
        try:
            seq = load_sequence(sequence_path)
        except SequenceError as exc:
            return str(exc)
        if not words:
            return "stages: " + ", ".join(stage_names(seq))
        return format_result(stage_check(state, cfg, seq, words[0], service.evidence))

    def flow_cmd(words: list[str]) -> str:
        try:
            seq = load_sequence(sequence_path)
            order = chase_order(seq)
            seconds = float(words[0]) if words else 8.0
        except (SequenceError, ValueError) as exc:
            return str(exc)

        def work() -> None:
            print(format_result(flow_check(state, cfg, seq, seconds, service.evidence)), flush=True)

        threading.Thread(target=work, daemon=True).start()
        return f"watching the chase for {seconds:g} s (expected {' > '.join(order)}) ..."

    session = LabSession(
        lambda req: service.handle(req, time.monotonic()),
        cfg.variant,
        state_text,
        {"stage": stage_cmd, "flow": flow_cmd},
    )
    lines: queue.Queue[str] = queue.Queue()

    def read_stdin() -> None:
        for line in sys.stdin:
            lines.put(line.strip())
        lines.put("quit")

    threading.Thread(target=read_stdin, daemon=True).start()
    print(f"vision_rev {service.revision[:12]}  variant {cfg.variant}")
    print("type 'help' for commands")
    done = threading.Event()

    def between() -> None:
        while not lines.empty():
            line = lines.get()
            if line.lower() in ("quit", "exit"):
                done.set()
                return
            print(session.execute(line), flush=True)

    try:
        preview_loop(capture, state, cfg, lambda: state.summary, between=between) if not args.no_preview \
            else _headless(between, done, capture)
    finally:
        capture.stop_event.set()
        cv2.destroyAllWindows()


def cmd_app(args: argparse.Namespace) -> None:
    """The local web app: live view, guided stage-by-stage test, saved results."""
    from .webapp import App, run_app

    cfg, state, capture, service = build_service(args, track_board=True)
    try:
        seq = load_sequence(Path(args.variant_dir) / "sequence.json")
    except SequenceError as exc:
        raise SystemExit(str(exc)) from exc
    capture.start()
    db_path = Path(args.db)
    pcb = None
    if args.pcb:
        simulated = args.pcb.lower() == "fake"
        source = "simulated" if simulated else args.pcb
        pcb = PcbLink(source, simulated, db_path.parent, baud=args.pcb_baud)
    app = App(cfg, state, capture, seq, service.evidence, Path(args.runs), db_path=db_path, pcb=pcb)
    try:
        run_app(app, args.host, args.port, not args.no_browser)
    finally:
        capture.stop_event.set()


def cmd_import_runs(args: argparse.Namespace) -> None:
    """Import existing runs/*.json files into the SQLite history database."""
    from .db import HistoryDB

    order: list[str] | None = None
    if args.variant_dir:
        seq_path = Path(args.variant_dir) / "sequence.json"
        if seq_path.is_file():
            try:
                order = stage_names(load_sequence(seq_path))
            except SequenceError as exc:
                raise SystemExit(str(exc)) from exc
    db = HistoryDB(Path(args.db))
    summary = db.import_runs_dir(Path(args.runs), stage_order=order)
    print(
        f"Imported {summary['imported']} runs, skipped {summary['skipped']} existing "
        f"({args.db})"
    )
    for err in summary["errors"]:
        print(f"  error: {err}", file=sys.stderr)


def _headless(between: Any, done: threading.Event, capture: CaptureThread) -> None:
    while not done.is_set():
        if capture.error:
            raise RuntimeError(capture.error)
        between()
        time.sleep(0.02)


def cmd_serve(args: argparse.Namespace) -> None:
    """Serve the ESP32 over a real serial port."""
    import serial

    cfg, state, capture, service = build_service(args)
    link = serial.Serial(args.port or cfg.port, 115200, timeout=0.05, write_timeout=0.5)
    capture.start()
    stop = threading.Event()
    worker = threading.Thread(target=serve, args=(link, service, stop), daemon=True)
    worker.start()
    print(f"serving {cfg.variant} on {link.port}, vision_rev {service.revision[:12]}")
    try:
        if args.no_preview:
            while worker.is_alive() and not capture.error:
                time.sleep(0.2)
            if capture.error:
                raise RuntimeError(capture.error)
        else:
            preview_loop(capture, state, cfg, lambda: state.summary)
    finally:
        stop.set()
        capture.stop_event.set()
        worker.join(timeout=1.5)
        link.close()
        cv2.destroyAllWindows()


def cmd_emulate(args: argparse.Namespace) -> None:
    """Pretend to be the ESP32 on a serial port (needs a COM-port pair or a real link)."""
    import serial

    cfg, _, _, _ = load_variant(Path(args.variant_dir), need_reference=False)
    link = serial.Serial(args.port, 115200, timeout=0.05, write_timeout=0.5)
    session = LabSession(serial_transport(link), cfg.variant)
    print("ESP32 emulator - type 'help' for commands")
    for line in sys.stdin:
        if line.strip().lower() in ("quit", "exit"):
            break
        print(session.execute(line.strip()), flush=True)
    link.close()


def cmd_demo_video(args: argparse.Namespace) -> None:
    """Write a synthetic LED sequence video so the pipeline can be tried without a camera."""
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    steps = [
        ({}, (0, 0), 1.0), ({"EMPTY": "red"}, (0, 0), 1.0), ({"L1": "green"}, (0, 0), 1.0),
        ({"L1": "green", "L2": "green"}, (0, 0), 1.0), ({"L1": "green"}, (14, 0), 1.0),
        ({"L1": "blue"}, (0, 0), 1.0), ({}, (0, 0), 1.0),
    ]
    writer = cv2.VideoWriter(str(out), cv2.VideoWriter.fourcc(*"mp4v"), 30, (640, 480))
    for lit, shift, seconds in steps:
        for _ in range(int(seconds * 30)):
            writer.write(make_frame(lit, shift))
    writer.release()
    reference = Path(args.variant_dir) / "reference.png"
    cv2.imwrite(str(reference), make_frame())
    print(f"wrote {out} and {reference}")


def main() -> None:
    parser = argparse.ArgumentParser(prog="vision")
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name: str, func: Any, help_text: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--variant-dir", default="variants/example")
        p.set_defaults(func=func)
        return p

    for name, func, text in [
        ("setup", cmd_setup, "live preview to place ROIs and save reference.png"),
        ("observe", cmd_observe, "live preview of the observed LED states"),
        ("lab", cmd_lab, "interactive: type begin / check commands, no ESP32 needed"),
        ("serve", cmd_serve, "answer the ESP32 on a serial port"),
        ("app", cmd_app, "local web app: live view, guided test, saved results"),
    ]:
        p = add(name, func, text)
        p.add_argument("--video", help="use a recorded video instead of the camera (loops)")
        if name in ("lab", "serve", "app"):
            p.add_argument("--evidence", default="vision_evidence")
        if name in ("lab", "serve"):
            p.add_argument("--no-preview", action="store_true")
        if name == "app":
            p.add_argument("--runs", default="runs", help="folder for saved run results")
            p.add_argument("--db", default="data/fct.db", help="SQLite history database file")
            p.add_argument("--pcb", default="", help="PCB data: a COM port, socket://STATION_IP:3333, or 'fake'")
            p.add_argument("--pcb-baud", type=int, default=115200, help="serial speed of the --pcb port")
            p.add_argument("--host", default="127.0.0.1", help="0.0.0.0 to open it from the phone too")
            p.add_argument("--port", type=int, default=8000)
            p.add_argument("--no-browser", action="store_true")
        if name == "serve":
            p.add_argument("--port", default="")
    p = add("replay", cmd_replay, "print LED state changes found in a recorded video")
    p.add_argument("video")
    p.add_argument("--annotate", help="also write an annotated video")
    p.add_argument("--no-align", action="store_true", help="skip the board-moved check")
    p.add_argument("--timeline", action="store_true", help="print per-LED lit intervals")
    p.add_argument("--json", help="write the per-LED intervals to a JSON file")
    p = add("record", cmd_record, "record the camera to a video file")
    p.add_argument("--out", required=True)
    p.add_argument("--seconds", type=float, default=10)
    p = add("emulate", cmd_emulate, "pretend to be the ESP32 on a serial port")
    p.add_argument("--port", required=True)
    p = add("demo-video", cmd_demo_video, "write a synthetic LED video and reference image")
    p.add_argument("--out", default="recordings/demo.mp4")
    p = sub.add_parser("import-runs", help="import existing runs/*.json into the SQLite database")
    p.add_argument("--runs", default="runs", help="folder containing saved run JSON files")
    p.add_argument("--db", default="data/fct.db", help="SQLite history database file")
    p.add_argument("--variant-dir", default="", help="optional variant folder for stage order")
    p.set_defaults(func=cmd_import_runs)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
