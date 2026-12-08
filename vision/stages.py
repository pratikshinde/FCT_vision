"""Stage and water-flow checks against the measured sequence (variants/<board>/sequence.json).

Pure functions: no camera and no OpenCV, so they are easy to test. The lab commands
``stage <name>`` and ``flow`` feed them what the camera sees.
"""
from __future__ import annotations

import json
from collections import Counter
from itertools import pairwise
from pathlib import Path
from typing import Any

# Two LEDs that sit too close together to be told apart reliably (see sequence.json notes).
INDISTINGUISHABLE = ("LED3", "LED20")


class SequenceError(Exception):
    pass


def load_sequence(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise SequenceError(f"no sequence.json in {path.parent}")
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def stage_names(seq: dict[str, Any]) -> list[str]:
    return [s["stage"] for s in seq["stages"]]


def chase_order(seq: dict[str, Any]) -> list[str]:
    for stage in seq["stages"]:
        if stage["stage"] == "water_flow" and stage.get("flow_chase"):
            return list(stage["flow_chase"]["leds_in_order"])
    raise SequenceError("sequence.json has no water_flow chase")


def stage_expected(seq: dict[str, Any], name: str) -> dict[str, str]:
    """Steady LEDs expected at the end of a stage. Chase LEDs are left out (they blink)."""
    chase = set(chase_order(seq))
    for stage in seq["stages"]:
        if stage["stage"] == name:
            return {k: v for k, v in stage["end_state_lit"].items() if k not in chase}
    raise SequenceError(f"unknown stage {name!r}; choose from {', '.join(stage_names(seq))}")


def compare_stage(
    observed: dict[str, str], expected: dict[str, str], chase: set[str]
) -> tuple[bool, list[str]]:
    """Return (ok, problems). Chase LEDs are ignored; LED3 / LED20 are judged as a pair."""
    seen = {k: v for k, v in observed.items() if k not in chase}
    problems: list[str] = []
    pair = set(INDISTINGUISHABLE)
    for name, colour in sorted(expected.items()):
        if name in pair:
            continue
        got = seen.get(name)
        if got is None:
            problems.append(f"{name} should be {colour} but is off")
        elif got != colour:
            problems.append(f"{name} should be {colour} but is {got}")
    for name in sorted(seen):
        if name not in expected and name not in pair:
            problems.append(f"{name} is {seen[name]} but should be off")
    expected_pair = sorted(c for n, c in expected.items() if n in pair)
    seen_pair = sorted(c for n, c in seen.items() if n in pair)
    if expected_pair and not seen_pair:
        problems.append(f"{'/'.join(INDISTINGUISHABLE)} should be {expected_pair[0]} but are off")
    elif seen_pair and not expected_pair:
        problems.append(f"{'/'.join(INDISTINGUISHABLE)} are lit but should be off")
    elif expected_pair and set(seen_pair) != set(expected_pair):
        problems.append(
            f"{'/'.join(INDISTINGUISHABLE)} show {seen_pair} but should show {expected_pair}"
        )
    return not problems, problems


def lit_includes(observed: dict[str, str], expected: dict[str, str]) -> bool:
    """True when every expected LED is lit in its colour, whatever else is lit too."""
    pair = set(INDISTINGUISHABLE)
    pair_colours = {c for n, c in observed.items() if n in pair}
    return bool(expected) and all(
        colour in pair_colours if name in pair else observed.get(name) == colour
        for name, colour in expected.items()
    )


def flow_verdict(events: list[dict[str, Any]], order: list[str]) -> tuple[bool, list[str], list[str]]:
    """Judge a recorded chase.

    ``events`` are the stable states from ``stable_events`` (each ``{"ms", "observed"}``).
    Returns (ok, problems, seen_in_order). Passes when every LED of ``order`` lit, in the
    expected cyclic order, for at least one full pass.
    """
    appearances: list[str] = []
    for event in events:
        lit = [n for n in event["observed"] if n in order]
        if len(lit) == 1 and (not appearances or appearances[-1] != lit[0]):
            appearances.append(lit[0])
    seen = set(appearances)
    problems = [f"{n} never lit" for n in order if n not in seen]
    present = [n for n in order if n in seen]
    for a, b in pairwise(appearances):
        expected_next = present[(present.index(a) + 1) % len(present)]
        if b != expected_next:
            problems.append(f"order wrong: {b} followed {a}, expected {expected_next}")
            break
    if len(appearances) < len(order) and not problems:
        problems.append(f"only {len(appearances)} steps seen, need a full pass of {len(order)}")
    return not problems, problems, appearances


def steady_pattern(patterns: list[dict[str, str]], skip: set[str]) -> dict[str, str] | None:
    """The LEDs that are steadily lit over a window of frames, or None while they are changing.

    Judged per LED, so a short drop-out (LED2 blinks off once per chase cycle) does not count:
    lit in at least 65% of the frames is on, in at most 35% is off, anything between is changing.
    """
    if not patterns:
        return None
    steady: dict[str, str] = {}
    for name in {n for p in patterns for n in p} - skip:
        colours = Counter(p[name] for p in patterns if name in p)
        share = sum(colours.values()) / len(patterns)
        if share >= 0.65:
            steady[name] = colours.most_common(1)[0][0]
        elif share > 0.35:
            return None
    return steady
