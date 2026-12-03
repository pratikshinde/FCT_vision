"""Turn stable whole-board states into a per-LED timeline (who was lit, in what colour, when)."""
from __future__ import annotations

from typing import Any

Interval = dict[str, Any]  # {"colour": "green", "from_s": 1.2, "to_s": 3.4}


def led_intervals(
    events: list[dict[str, Any]], duration_s: float, led_names: list[str]
) -> dict[str, list[Interval]]:
    """Per-LED lit intervals from ``stable_events`` output (``ms`` + ``observed``)."""
    result: dict[str, list[Interval]] = {name: [] for name in led_names}
    open_: dict[str, tuple[str, float]] = {}
    for event in events:
        t = event["ms"] / 1000
        observed = event["observed"]
        for name in led_names:
            colour = observed.get(name)
            current = open_.get(name)
            if current and current[0] != colour:
                result[name].append({"colour": current[0], "from_s": current[1], "to_s": t})
                del open_[name]
            if colour and name not in open_:
                open_[name] = (colour, t)
    for name, (colour, start) in open_.items():
        result[name].append({"colour": colour, "from_s": start, "to_s": round(duration_s, 2)})
    return result
