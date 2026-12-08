"""Hands-free testing: follow the board through its stages without any clicks.

``AutoTester`` is fed one observed LED pattern per camera frame and decides by itself when a run
starts (board powered, start state seen), which stage has been reached, whether the water-flow
chase is complete, and when the board is finished. It is a pure state machine (no camera, no
OpenCV) so it can be tested and replayed against recordings.

The stages of a variant always come in the order of sequence.json. Rules:
* a stage PASSES when its steady LEDs hold exactly for ``hold`` seconds;
* a stage FAILS when a new steady pattern, close to it but not equal, holds for ``fault_hold``;
* reaching a later stage fails every earlier steady stage that was never detected;
* water flow is judged from the blinking chase;
* a skipped stage listed in ``pass_if_lit_later`` passes if its LEDs are lit at the later stage;
* a later exact match can turn a FAIL into a PASS (the operator corrected something).
"""
from __future__ import annotations

from collections import Counter, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from .camera import Pattern, Sample, stable_events
from .stages import (
    chase_order,
    compare_stage,
    flow_verdict,
    lit_includes,
    stage_expected,
    stage_names,
    steady_pattern,
)

FLOW = "water_flow"


@dataclass(frozen=True)
class Timing:
    window: float = 1.5  # seconds of frames used to decide the steady LEDs
    hold: float = 1.5  # an exact stage must hold this long
    fault_hold: float = 5.0  # a wrong pattern must hold this long before it is a fault
    power_off: float = 4.0  # all LEDs dark this long: board unpowered or removed
    remove: float = 4.0  # no usable picture this long: board removed
    flow_window: float = 7.5  # chase time judged (cycle is about 2.6 s)
    flow_gap: float = 4.0  # chase LEDs dark this long: chase stopped
    delayed: dict[str, float] = field(
        # The motor LED goes off some seconds after the tank is full.
        default_factory=lambda: {"tank_100_motor_off": 35.0}
    )


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class AutoTester:
    def __init__(
        self,
        seq: dict[str, Any],
        variant: str,
        timing: Timing | None = None,
        on_finish: Callable[[dict[str, Any]], None] | None = None,
        save_image: Callable[[], str | None] | None = None,
        stable_frames: int = 3,
    ) -> None:
        self.variant, self.timing = variant, timing or Timing()
        self.on_finish, self.save_image, self.stable_frames = on_finish, save_image, stable_frames
        self.order = stage_names(seq)
        self.chase = chase_order(seq)
        self.ignored = set(seq.get("ignore_in_stage_checks", []))
        self.skip = set(self.chase) | self.ignored
        self.late_pass = set(seq.get("pass_if_lit_later", []))
        self.expected = {
            s: {k: v for k, v in stage_expected(seq, s).items() if k not in self.ignored}
            for s in self.order
        }
        self.steady_stages = [s for s in self.order if s != FLOW]
        self.serial = ""
        self.last_run: dict[str, Any] | None = None
        self.runs = 0  # counts runs begun, so a caller can tell a new one from the last
        self.reset()

    # ---- state ----
    def reset(self) -> None:
        """Forget the current board and wait for the next one."""
        self.phase = "waiting"  # waiting -> testing -> done -> waiting
        self.results: dict[str, dict[str, Any]] = {}
        self.started: str | None = None
        self.seen: Pattern | None = None  # current steady LEDs
        self.current: str | None = None  # stage they match exactly
        self._buffer: deque[Sample] = deque()
        self._candidate: Pattern | None = None
        self._since = 0.0
        self._judged: Pattern | None = None  # a wrong pattern is only judged once
        self._invalid_since: float | None = None
        self._chase_since: float | None = None
        self._chase_last = 0.0
        self._chase_samples: list[Sample] = []
        self.chase_seconds = 0.0

    def next_stage(self) -> str | None:
        return next((s for s in self.order if s not in self.results), None)

    def snapshot(self) -> dict[str, Any]:
        return {
            "phase": self.phase,
            "current": self.current,
            "next": self.next_stage() if self.phase == "testing" else None,
            "seen": self.seen,
            "chase_seconds": round(self.chase_seconds, 1),
            "flow_window": self.timing.flow_window,
            "results": self.results,
            "serial": self.serial,
            "last_run": self.last_run,
        }

    # ---- input ----
    def feed(self, ts: float, pattern: Pattern | None) -> None:
        """One camera frame: its time (seconds, increasing) and lit LEDs, or None if unusable."""
        t = self.timing
        if pattern is None:
            if self._invalid_since is None:
                self._invalid_since = ts
            elif ts - self._invalid_since >= t.remove:
                self._board_gone("board removed or camera lost")
            return
        self._invalid_since = None
        self._buffer.append((ts, pattern))
        while self._buffer and ts - self._buffer[0][0] > t.window:
            self._buffer.popleft()
        if self.phase == "testing":
            self._feed_chase(ts, pattern)
        self._feed_steady(ts)

    def _board_gone(self, reason: str) -> None:
        if self.phase == "testing":
            self._finish(reason)
        if self.phase == "done":
            last = self.last_run
            self.reset()
            self.last_run = last
        else:
            self._buffer.clear()
            self._candidate, self.seen, self.current = None, None, None

    def _feed_steady(self, ts: float) -> None:
        t = self.timing
        if not self._buffer or ts - self._buffer[0][0] < 0.9 * t.window:
            return
        steady = steady_pattern([p for _, p in self._buffer if p is not None], set(self.chase))
        if steady is None:
            self._candidate, self.current = None, None
            return
        if steady != self._candidate:
            self._candidate, self._since = steady, ts
        held = ts - self._since
        self.seen = steady
        matches = [s for s in self.steady_stages if self._compare(steady, s)[0]]
        self.current = matches[0] if matches else None
        if not steady:
            if held >= t.power_off:
                self._board_gone("board powered off")
            return
        if self.phase == "waiting":
            self._try_start(steady, held)
        elif self.phase == "testing":
            if matches:
                if held >= t.hold:
                    self._judge_match(matches)
            elif steady != self._judged:
                self._try_fault(steady, held)

    def _compare(self, steady: Pattern, stage: str) -> tuple[bool, list[str]]:
        seen = {k: v for k, v in steady.items() if k not in self.ignored}
        return compare_stage(seen, self.expected[stage], self.skip)

    def _try_start(self, steady: Pattern, held: float) -> None:
        first = self.steady_stages[0]
        ok, problems = self._compare(steady, first)
        if ok and held >= self.timing.hold:
            self._begin()
            self._mark(first, True, [], steady)
        elif not ok and len(problems) == 1 and held >= self.timing.fault_hold:
            self._begin()
            self._judged = steady
            self._mark(first, False, problems, steady)

    def _begin(self) -> None:
        self.phase, self.started, self.results, self.last_run = "testing", _now(), {}, None
        self.runs += 1
        self._judged, self._chase_since, self.chase_seconds = None, None, 0.0

    def _judge_match(self, matches: list[str]) -> None:
        stage = next((s for s in matches if not self.results.get(s, {}).get("ok")), None)
        if stage is not None:
            self._fail_skipped(stage)
            self._mark(stage, True, [], self.seen)

    def _try_fault(self, steady: Pattern, held: float) -> None:
        options = []
        for index, stage in enumerate(self.steady_stages):
            if stage in self.results:
                continue
            problems = self._compare(steady, stage)[1]
            options.append((len(problems), index, stage, problems))
        if not options:
            return
        count, _, stage, problems = min(options)
        needed = self.timing.delayed.get(stage, self.timing.fault_hold)
        if count <= 2 and held >= needed:
            self._judged = steady
            self._fail_skipped(stage)
            self._mark(stage, False, problems, steady)

    def _fail_skipped(self, stage: str) -> None:
        for earlier in self.steady_stages[: self.steady_stages.index(stage)]:
            if earlier in self.results:
                continue
            if earlier in self.late_pass and lit_includes(self.seen or {}, self.expected[earlier]):
                self.results[earlier] = {
                    "ok": True, "problems": [], "note": f"lit only together with {stage}",
                    "seen": self.seen, "image": None, "utc": _now(),
                }
            else:
                self.results[earlier] = {
                    "ok": False, "problems": ["this stage was never detected"],
                    "seen": None, "image": None, "utc": _now(),
                }

    def _feed_chase(self, ts: float, pattern: Pattern) -> None:
        t = self.timing
        if self.results.get(FLOW, {}).get("ok"):
            self.chase_seconds = 0.0
            return
        lit = any(name in pattern for name in self.chase)
        if lit:
            if self._chase_since is None:
                self._chase_since, self._chase_samples = ts, []
            self._chase_last = ts
        if self._chase_since is None:
            return
        self._chase_samples.append((ts, pattern))
        if ts - self._chase_last > t.flow_gap:
            self._chase_since, self.chase_seconds = None, 0.0
            return
        self.chase_seconds = ts - self._chase_since
        if self.chase_seconds >= t.flow_window:
            events = stable_events(self._chase_samples, self.stable_frames, self._chase_since)
            ok, problems, seen = flow_verdict(events, self.chase)
            self._chase_since, self.chase_seconds = None, 0.0
            self._mark(FLOW, ok, problems, seen)

    # ---- output ----
    def _mark(self, stage: str, ok: bool, problems: list[str], seen: Any) -> None:
        image = None if ok or self.save_image is None else self.save_image()
        self.results[stage] = {
            "ok": ok, "problems": problems, "seen": seen, "image": image, "utc": _now(),
        }
        if all(s in self.results for s in self.order):
            self._finish("all stages judged")

    def _finish(self, reason: str) -> None:
        if self.phase != "testing":
            return
        missing = [s for s in self.order if s not in self.results]
        failed = [s for s in self.order if s in self.results and not self.results[s]["ok"]]
        verdict = "FAIL" if failed else ("INCOMPLETE" if missing else "PASS")
        counts = Counter(r["ok"] for r in self.results.values())
        self.last_run = {
            "variant": self.variant, "serial": self.serial, "verdict": verdict, "reason": reason,
            "started": self.started, "finished": _now(), "passed": counts[True],
            "total": len(self.order), "failed_steps": failed, "missing_steps": missing,
            "steps": dict(self.results),
        }
        self.phase, self.serial = "done", ""
        if self.on_finish:
            self.on_finish(self.last_run)
