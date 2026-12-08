"""The target PCB's status stream (docs/pcb_uart.md): parsing, live state, and a fake board.

The PCB only transmits. Lines come either from a real serial port (USB-to-serial adapter or the
ESP32 passing them on) or from the fake board (``run_fake``) while the firmware and station do not exist yet.
This data is shown next to the camera result; it does not change any PASS / FAIL verdict.
"""
from __future__ import annotations

import os
import re
import threading
import time
from collections import deque
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from .stages import INDISTINGUISHABLE

BAUD = 115200
STALE_S = 3.0  # no valid STAT for this long: the link is not healthy
SILENT_S = 25.0  # network station sends at least every 10 s; longer silence means reconnect
TEST_QUIET_S = 60.0  # longer than the longest step: the end message must have been missed
FRAME = re.compile(r"^\$([^$*]{1,120})\*([0-9A-Fa-f]{2})$")
STAT_FIELDS = ("seq", "state", "sump", "tank", "sin", "flow", "motor", "rly", "sw", "leds", "fault")
HEX_FIELDS = {"sin", "rly", "leds", "fault"}
STATION_PASSWORD = re.compile(r"^# station password (\S+)$")
STATION_STATUS = re.compile(r"^# station \S+ ip (\S+)(?: ap (\S+) (\S+))?")
STATES = {
    1: "boot", 4: "motor on, primary dry-run check", 5: "motor on, secondary dry-run check",
    7: "motor off, dry-run fault", 8: "motor off, off delay", 9: "motor off, idle",
    10: "motor off, voltage fault",
}
# Bit order of the ``leds`` field: firmware signal names, not PCB designators.
LED_SIGNALS = (
    "L_SUMP_25", "L_SUMP_50", "L_SUMP_100", "L_TANK_25", "L_TANK_50", "L_TANK_75", "L_TANK_100",
    "L_FLOW_1", "L_FLOW_2", "L_FLOW_3", "L_FLOW_4", "L_FLOW_5", "L_FLOW_6",
    "L_DRY_RUN_FAULT", "L_VOLT_FAULT",
)
SENSOR_BITS = {0: "sump 25", 1: "sump 50", 3: "sump 100", 4: "tank 25", 5: "tank 50",
               6: "tank 75", 7: "tank 100"}
RELAY_BITS = {0: "main relay", 1: "start pulse", 2: "stop pulse / buzzer"}
FAULT_BITS = {0: "sensor anomaly", 1: "dry run", 2: "AC voltage", 3: "watchdog reset",
              4: "brown-out reset"}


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


def driven_signals(mask: int | None) -> list[str]:
    """Firmware LED signals that are on in the ``leds`` field."""
    return [name for bit, name in enumerate(LED_SIGNALS) if (mask or 0) >> bit & 1]


def led_mask(signals: list[str]) -> int:
    return sum(1 << LED_SIGNALS.index(name) for name in set(signals))


def bit_names(mask: int | None, names: dict[int, str]) -> list[str]:
    return [names.get(bit, f"bit {bit}") for bit in range(8) if (mask or 0) >> bit & 1]


def describe(stat: dict[str, Any]) -> dict[str, Any]:
    """Readable form of the coded fields."""
    return {
        "state": STATES.get(stat["state"], f"state {stat['state']}"),
        "sensors": bit_names(stat["sin"], SENSOR_BITS),
        "relays": bit_names(stat["rly"], RELAY_BITS),
        "faults": bit_names(stat["fault"], FAULT_BITS),
        "signals": driven_signals(stat["leds"]),
    }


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
        self.test_request = threading.Event()  # ask the reader to send "test" to the station
        self.test_heard_at: float | None = None  # last sign that the sensor test is running
        self.station: dict[str, str | None] | None = None
        self.station_password: str | None = None  # never part of snapshot(), raw lines or logs

    def feed(self, line: str, now: float | None = None) -> None:
        line = line.strip()
        if not line:
            return
        secret = STATION_PASSWORD.match(line)
        if secret:
            with self.lock:
                self.station_password = secret[1]
            line = "# station password (use Show password)"
        status = STATION_STATUS.match(line)
        parsed = parse_line(line)
        with self.lock:
            if status:
                ip = None if status[1] == "none" else status[1]
                self.station = {"ip": ip, "ap": status[2], "ap_ip": status[3]}
            self.recent.append(line[:130])
            if line.startswith(("# test start", "# step ")):
                self.test_heard_at = time.monotonic() if now is None else now
            elif line.startswith(("# test end", "# test stopped", "# sensors ready")):
                self.test_heard_at = None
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

    def station_running(self, now: float | None = None) -> bool:
        """True while the station's sensor test runs, judged from its "#" messages."""
        now = time.monotonic() if now is None else now
        with self.lock:
            return self.test_heard_at is not None and now - self.test_heard_at < TEST_QUIET_S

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
                "text": describe(self.stat) if fresh and self.stat else None,
                "bad_lines": self.bad_lines,
                "error": self.error,
                "recent": list(self.recent),
                "station": self.station,
                "has_password": self.station_password is not None,
            }


def start_line(port: str) -> bytes:
    """The line that starts or stops the station's sensor test. Over the network it needs the
    station password, taken from the FCT_STATION_PASSWORD environment variable."""
    if "://" not in port:
        return b"test\n"
    return f"test {os.environ.get('FCT_STATION_PASSWORD', '')}\n".encode()


def read_serial(link: PcbLink, port: str, stop: threading.Event) -> None:
    """Feed ``link`` from a COM port or a ``socket://host:3333`` station, reconnecting."""
    import serial

    network = "://" in port
    while not stop.is_set():
        try:
            with serial.serial_for_url(port, baudrate=link.baud, timeout=1) as device:
                if not network:
                    # The ESP32 station can stay held in reset after the port is opened. Switching
                    # DTR and RTS off and on again lets it start (seen on a CP210x ESP32 board).
                    device.dtr = False
                    device.rts = False
                    stop.wait(0.2)
                    device.dtr = True
                    device.rts = True
                link.error = None
                link.test_request.clear()  # never replay a request made while disconnected
                heard = time.monotonic()
                while not stop.is_set():
                    if link.test_request.is_set():
                        link.test_request.clear()
                        device.write(start_line(port))
                    data = device.readline()
                    if data:
                        heard = time.monotonic()
                    elif network and time.monotonic() - heard > SILENT_S:
                        raise OSError("no data from the station; reconnecting")
                    link.feed(data.decode("ascii", errors="replace"))
        except (serial.SerialException, OSError, ValueError) as exc:
            link.error = str(exc)
            stop.wait(2.0)


# ---- fake board -------------------------------------------------------------------------------
LEVELS = {  # stage -> (sump %, tank %, flow)
    "all_sensors_off": (0, 0, 0), "sump_25": (25, 0, 0), "sump_50": (50, 0, 0),
    "sump_100": (100, 0, 0), "water_flow": (100, 0, 1), "tank_25": (100, 25, 0),
    "tank_50": (100, 50, 0), "tank_100_motor_off": (100, 100, 0),
}
FAKE_ID = "ID,WLC_ECO,SIM,00000000SIMULATED0000000"


def fake_stat(seq_number: int, stage: str) -> str:
    sump, tank, flow = LEVELS.get(stage, (0, 0, 0))
    motor = int(sump >= 50 and tank < 100)
    lit = [f"L_SUMP_{step}" for step in (25, 50, 100) if sump >= step]
    lit += [f"L_TANK_{step}" for step in (25, 50, 100) if tank >= step]
    return make_frame(
        f"STAT,{seq_number % 256},{4 if motor else 9},{sump},{tank},00,{flow},{motor},{motor:X},0,"
        f"{led_mask(lit):04X},00"
    )


def run_fake(link: PcbLink, current: Callable[[], str], stop: threading.Event) -> None:
    """Send one STAT line a second for the stage ``current()`` reports."""
    number = 0
    while not stop.wait(1.0):
        if number % 5 == 0:
            link.feed(make_frame(FAKE_ID))
        link.feed(fake_stat(number, current()))
        number += 1
