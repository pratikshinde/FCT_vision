"""The target PCB's status stream (docs/pcb_uart.md): parsing, live state, and a fake board.

The PCB only transmits. Lines come either from a real serial port (USB-to-serial adapter or the
ESP32 passing them on) or from the fake board (``run_fake``) while the firmware and station do not exist yet.
This data is shown next to the camera result; it does not change any PASS / FAIL verdict.
"""
from __future__ import annotations

import re
import threading
import time
from collections import deque
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from .stages import INDISTINGUISHABLE

BAUD = 9600
STALE_S = 3.0  # no valid STAT for this long: the link is not healthy
FRAME = re.compile(r"^\$([^$*]{1,120})\*([0-9A-Fa-f]{2})$")
STAT_FIELDS = ("seq", "sump", "tank", "sin", "flow", "pulses", "motor", "relay", "fb", "sw",
               "leds", "fault")
HEX_FIELDS = {"sin", "leds", "fault"}


def checksum(text: str) -> int:
    value = 0
    for byte in text.encode("ascii", errors="replace"):
        value ^= byte
    return value


def make_frame(text: str) -> str:
    return f"${text}*{checksum(text):02X}"


def parse_line(line: str) -> dict[str, Any] | None:
    """One UART line as a dict, or None if the frame, checksum or fields are wrong."""
    match = FRAME.match(line.strip())
    if match is None or checksum(match[1]) != int(match[2], 16):
        return None
    kind, *values = match[1].split(",")
    if kind == "ID" and len(values) == 3:
        return {"type": "ID", "variant": values[0], "fw": values[1], "uid": values[2]}
    if kind != "STAT" or len(values) != len(STAT_FIELDS):
        return None
    parsed: dict[str, Any] = {"type": "STAT"}
    try:
        for name, value in zip(STAT_FIELDS, values, strict=True):
            parsed[name] = None if value == "-" else int(value, 16 if name in HEX_FIELDS else 10)
    except ValueError:
        return None
    return parsed


def driven_leds(mask: int | None) -> list[str]:
    """LED names for the ``leds`` field: bit (n-1) is LEDn."""
    return [f"LED{bit + 1}" for bit in range(32) if (mask or 0) >> bit & 1]


def led_mask(names: list[str]) -> int:
    return sum(1 << (int(name.removeprefix("LED")) - 1) for name in set(names))


def compare_leds(driven: set[str], seen: dict[str, str], skip: set[str]) -> list[dict[str, str]]:
    """Where the PCB's LED outputs and the camera disagree. LED3 / LED20 count as one."""
    pair = set(INDISTINGUISHABLE)

    def collapse(names: set[str]) -> set[str]:
        return (names - pair) | ({"/".join(INDISTINGUISHABLE)} if names & pair else set())

    on_pcb, on_camera = collapse(driven - skip), collapse(set(seen) - skip)
    return [
        {"led": name, "problem": "PCB drives it but the camera sees it off"}
        for name in sorted(on_pcb - on_camera)
    ] + [
        {"led": name, "problem": "camera sees it lit but the PCB is not driving it"}
        for name in sorted(on_camera - on_pcb)
    ]


class PcbLink:
    """Thread-safe latest state of the PCB's status stream."""

    def __init__(
        self, source: str, simulated: bool, log_dir: Path | None = None, baud: int = BAUD
    ) -> None:
        self.source, self.simulated, self.log_dir, self.baud = source, simulated, log_dir, baud
        self.lock = threading.Lock()
        self.ident: dict[str, Any] | None = None
        self.stat: dict[str, Any] | None = None
        self.stat_at = 0.0
        self.bad_lines = 0
        self.error: str | None = None
        self.recent: deque[str] = deque(maxlen=6)

    def feed(self, line: str, now: float | None = None) -> None:
        line = line.strip()
        if not line:
            return
        parsed = parse_line(line)
        with self.lock:
            self.recent.append(line[:130])
            if parsed is None:
                self.bad_lines += "$" in line  # station log lines are not broken frames
            elif parsed["type"] == "ID":
                self.ident = parsed
            else:
                self.stat, self.stat_at = parsed, time.monotonic() if now is None else now
        self._log(line)

    def _log(self, line: str) -> None:
        """Keep the raw lines of a real port, for debugging the firmware."""
        if self.log_dir is None or self.simulated:
            return
        try:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            path = self.log_dir / f"pcb_{datetime.now():%Y%m%d}.log"
            with path.open("a", encoding="utf-8") as out:
                out.write(f"{datetime.now():%H:%M:%S} {line}\n")
        except OSError:
            self.log_dir = None

    def snapshot(self, now: float | None = None) -> dict[str, Any]:
        now = time.monotonic() if now is None else now
        with self.lock:
            age = None if self.stat is None else now - self.stat_at
            fresh = age is not None and age <= STALE_S
            return {
                "source": self.source,
                "simulated": self.simulated,
                "state": "ok" if fresh else ("waiting" if age is None else "stale"),
                "age_s": None if age is None else round(age, 1),
                "id": self.ident if fresh else None,
                "stat": self.stat if fresh else None,
                "driven": driven_leds(self.stat["leds"]) if fresh and self.stat else [],
                "bad_lines": self.bad_lines,
                "error": self.error,
                "recent": list(self.recent),
            }


def read_serial(link: PcbLink, port: str, stop: threading.Event) -> None:
    """Feed ``link`` from a serial port until stopped, reconnecting if the adapter drops."""
    import serial

    while not stop.is_set():
        try:
            with serial.Serial(port, link.baud, timeout=1) as device:
                link.error = None
                while not stop.is_set():
                    link.feed(device.readline().decode("ascii", errors="replace"))
        except (serial.SerialException, OSError) as exc:
            link.error = str(exc)
            stop.wait(2.0)


# ---- fake board -------------------------------------------------------------------------------
LEVELS = {  # stage -> (sump %, tank %, flow)
    "all_sensors_off": (0, 0, 0), "sump_25": (25, 0, 0), "sump_50": (50, 0, 0),
    "sump_100": (100, 0, 0), "water_flow": (100, 0, 1), "tank_25": (100, 25, 0),
    "tank_50": (100, 50, 0), "tank_100_motor_off": (100, 100, 0),
}
FAKE_ID = "ID,WLC,SIM,00000000SIMULATED0000000"


def fake_stat(seq_number: int, stage: str, lit: list[str]) -> str:
    sump, tank, flow = LEVELS.get(stage, (0, 0, 0))
    motor = int("LED2" in lit)
    return make_frame(
        f"STAT,{seq_number % 256},{sump},{tank},00,{flow},{flow * 12},{motor},{motor},-,0,"
        f"{led_mask(lit):05X},0"
    )


def run_fake(
    link: PcbLink, current: Callable[[], tuple[str, list[str]]], stop: threading.Event
) -> None:
    """Send one STAT line a second for the stage ``current()`` reports."""
    number = 0
    while not stop.wait(1.0):
        if number % 5 == 0:
            link.feed(make_frame(FAKE_ID))
        stage, lit = current()
        link.feed(fake_stat(number, stage, lit))
        number += 1
