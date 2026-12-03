"""Assemble variants/wlc/sequence.json from the per-clip replay results.

Run after `python -m vision replay <clip> --json variants/wlc/clips/<n>.json` for each clip:
    python tools/build_sequence.py
The file records the LED map and the measured stage-by-stage LED behaviour, so it can be
read without re-running the video analysis.
"""
import json
from pathlib import Path
from statistics import median

DIR = Path(__file__).resolve().parent.parent / "variants" / "wlc"
CLIPS = DIR / "clips"
POS = json.loads((DIR / "led_positions_video.json").read_text(encoding="utf-8"))

# What each LED appears to mean, read from the demo. Proposed by the analysis, NOT yet
# confirmed by the board designer: change "confirmed" to true once checked.
ROLES = {
    "LED16": "tank status: red while the tank is empty, goes out as it fills",
    "LED3": "sump level 25% (sits right next to LED20, see notes)",
    "LED20": "sump level 25% (sits right next to LED3, see notes)",
    "LED4": "sump level 50%",
    "LED5": "sump level 75-100%",
    "LED2": "motor / pump running (red)",
    "LED6": "water-flow chase, step 1",
    "LED7": "water-flow chase, step 2",
    "LED8": "water-flow chase, step 3",
    "LED10": "water-flow chase, step 4",
    "LED11": "water-flow chase, step 5",
    "LED12": "water-flow chase, step 6",
    "LED15": "tank level 25%",
    "LED14": "tank level 50%",
    "LED13": "tank level 100%",
}

CHASE_LEDS = {"LED6", "LED7", "LED8", "LED10", "LED11", "LED12"}

STAGES = [
    ("1", "all_sensors_off", "1_All sensors off"),
    ("2", "sump_25", "2_Sump at 25%"),
    ("3", "sump_50", "3_Sump at 50%"),
    ("4", "sump_100", "4_Sump at 100%"),
    ("5", "water_flow", "5_Water flow sequence"),
    ("6", "tank_25", "6_Water Tank at 25%"),
    ("7", "tank_50", "7_Water Tank at 50%"),
    ("8", "tank_100_motor_off", "8_Water Tank at 100%"),
]


def load(n):
    return json.loads((CLIPS / f"{n}.json").read_text(encoding="utf-8"))


def lit_at(intervals, t):
    return {n: [s["colour"] for s in spans if s["from_s"] <= t < s["to_s"]]
            for n, spans in intervals.items()}


def steady_state(report, from_frac=0.85):
    """LEDs lit for most of the last stretch of a clip: the stage's end state.

    "Most" rather than "all": LED2 drops out for a moment once per chase cycle.
    """
    duration = report["frames"] / report["fps"]
    t0 = duration * from_frac
    state = {}
    for name, spans in report["led_intervals"].items():
        covered = {}
        for s in spans:
            overlap = min(s["to_s"], duration) - max(s["from_s"], t0)
            if overlap > 0:
                covered[s["colour"]] = covered.get(s["colour"], 0.0) + overlap
        for colour, seconds in covered.items():
            if seconds >= 0.7 * (duration - t0) and name not in CHASE_LEDS:
                state[name] = colour
    return state


def chase(report):
    """LEDs that blink briefly and repeatedly, ordered by their place in the cycle."""
    starts = {}
    for name, spans in report["led_intervals"].items():
        short = [s for s in spans if s["to_s"] - s["from_s"] < 0.7]
        if name in CHASE_LEDS and len(short) >= 4 and len(short) == len(spans):
            starts[name] = [s["from_s"] for s in short]
    if not starts:
        return None
    period = median(b - a for v in starts.values() for a, b in zip(v, v[1:], strict=False))
    ref = min(min(v) for v in starts.values())
    offset = {n: median((t - ref) % period for t in v) for n, v in starts.items()}
    order = sorted(offset, key=offset.get)
    # Start the list after the longest gap in the cycle, so it reads in natural order.
    gaps = [((offset[order[(i + 1) % len(order)]] - offset[order[i]]) % period, i) for i in range(len(order))]
    start = (max(gaps)[1] + 1) % len(order)
    order = order[start:] + order[:start]
    lit_ms = median(s["to_s"] - s["from_s"] for n in starts for s in report["led_intervals"][n])
    return {"leds_in_order": order, "cycle_s": round(period, 2), "each_lit_s": round(lit_ms, 2)}


def main():
    stages = []
    for n, key, title in STAGES:
        r = load(n)
        stages.append({
            "stage": key, "source_clip": r["video"], "duration_s": round(r["frames"] / r["fps"], 1),
            "end_state_lit": steady_state(r), "flow_chase": chase(r),
            "per_led_intervals": {k: v for k, v in r["led_intervals"].items() if v},
        })
    demo = load("9")
    d_end = demo["frames"] / demo["fps"]
    first = {n: min((s["from_s"] for s in sp if s["from_s"] > 6), default=None)
             for n, sp in demo["led_intervals"].items()}
    out = {
        "board": "Water Level Controller (WLC)",
        "how_to_read": "led_map = what exists on the board; stages = what the LEDs do, in order; "
                       "demo_timeline = the same sequence in the 97 s demo recording.",
        "led_map": {
            "fitted": {n: {"role_proposed": ROLES[n], "confirmed": False,
                           "position_in_camera_view": POS["leds"][n]} for n in ROLES},
            "pads_without_led": sorted(POS["unpopulated"]),
        },
        "ignore_in_stage_checks": ["LED16"],
        "stages": stages,
        "demo_timeline": {
            "source_clip": demo["video"], "duration_s": round(d_end, 1),
            "first_lit_s": {k: v for k, v in sorted(first.items(), key=lambda kv: (kv[1] is None, kv[1])) if v},
            "flow_chase": chase(demo),
            "per_led_intervals": {k: v for k, v in demo["led_intervals"].items() if v},
        },
        "notes": [
            "LED3 and LED20 are only about 17 px apart in the camera view; their glows overlap, so "
            "they cannot be told apart reliably. Treat them as one 'sump 25%' pair until the camera "
            "is closer or the exposure is lower.",
            "The demo clip shows every LED lit at once from 2.7 s to 5.6 s: that is an exposure glitch "
            "in the recording, not a real state.",
            "The camera moved in clips 8 and 9 (about 7 px), so they were analysed without the "
            "board-moved check; the demo clip uses its own alignment (variants/wlc_demo).",
            "LED16 is ignored in stage checks until its role is confirmed (it stayed red during the flow stage on the live board, but was off in the demo recording).",
            "LED1, LED9 and LED17 have empty pads on this board and are never monitored.",
            "The voice explanation in the demo clip was not transcribed; roles are read from the LEDs.",
        ],
    }
    (DIR / "sequence.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    print("wrote", DIR / "sequence.json")
    for s in stages:
        print(f"  {s['stage']:20s} lit at end: {s['end_state_lit']}  chase: {s['flow_chase']}")
    print("  demo first lit (s):", out["demo_timeline"]["first_lit_s"])
    print("  demo chase:", out["demo_timeline"]["flow_chase"])


if __name__ == "__main__":
    main()
