from vision.auto import AutoTester, Timing
from vision.stages import steady_pattern

CHASE = ["LED6", "LED7", "LED8"]
SEQ = {
    "ignore_in_stage_checks": ["LED16"],
    "stages": [
        {"stage": "all_sensors_off", "end_state_lit": {"LED16": "red", "LED3": "red"}},
        {"stage": "sump_25", "end_state_lit": {"LED3": "green", "LED20": "green"}},
        {"stage": "sump_50", "end_state_lit": {"LED3": "green", "LED4": "green", "LED2": "red"}},
        {"stage": "water_flow", "end_state_lit": {}, "flow_chase": {"leds_in_order": CHASE}},
        {"stage": "tank_25", "end_state_lit": {"LED3": "green", "LED4": "green", "LED2": "red",
                                               "LED15": "green"}},
        {"stage": "tank_50", "end_state_lit": {"LED3": "green", "LED4": "green", "LED2": "red",
                                               "LED15": "green", "LED14": "green"}},
    ],
}
OFF = {"LED16": "red", "LED3": "red"}
S25 = {"LED3": "green", "LED20": "green"}
S50 = {"LED3": "green", "LED4": "green", "LED2": "red"}
T25 = {**S50, "LED15": "green"}
T50 = {**T25, "LED14": "green"}


class Bench:
    """Feeds the tester at 30 fps."""

    def __init__(self):
        self.finished = []
        self.tester = AutoTester(SEQ, "T", Timing(), on_finish=self.finished.append)
        self.t = 0.0

    def hold(self, pattern, seconds, chase=()):
        for i in range(int(seconds * 30)):
            frame = None if pattern is None else dict(pattern)
            if chase:
                frame[chase[int(i / 11) % len(chase)]] = "green"
            self.t += 1 / 30
            self.tester.feed(self.t, frame)

    def verdicts(self):
        return {k: v["ok"] for k, v in self.tester.results.items()}


def test_starts_itself_and_start_state_passes():
    bench = Bench()
    bench.hold({}, 3)
    assert bench.tester.phase == "waiting"
    bench.hold(OFF, 3)
    assert bench.tester.phase == "testing" and bench.verdicts() == {"all_sensors_off": True}
    bench.hold(OFF, 20)  # operator is idle: nothing may be judged as a fault
    assert bench.verdicts() == {"all_sensors_off": True}


def test_full_good_board_passes_without_clicks():
    bench = Bench()
    for pattern in (OFF, S25, S50):
        bench.hold(pattern, 6)
    bench.hold(S50, 10, chase=CHASE)
    bench.hold(T25, 6)
    bench.hold(T50, 6)
    assert bench.finished and bench.finished[0]["verdict"] == "PASS", bench.finished
    assert bench.tester.phase == "done"


def test_next_board_after_removal():
    bench = Bench()
    bench.hold(OFF, 3)
    bench.hold(None, 6)
    assert bench.finished[0]["verdict"] == "INCOMPLETE" and bench.tester.phase == "waiting"
    bench.hold(OFF, 3)
    assert bench.tester.phase == "testing" and bench.tester.last_run is None


def test_missing_chase_led_is_named():
    bench = Bench()
    bench.hold(OFF, 3)
    bench.hold(S25, 4)
    bench.hold(S50, 4)
    bench.hold(S50, 10, chase=["LED6", "LED8"])
    flow = bench.tester.results["water_flow"]
    assert not flow["ok"] and "LED7 never lit" in flow["problems"]


def test_dead_level_led_fails_its_stage_when_the_next_one_appears():
    bench = Bench()
    bench.hold(OFF, 3)
    bench.hold(S25, 4)
    bench.hold(S50, 4)
    bench.hold(S50, 8)  # tank 25 with LED15 dead looks like nothing happened
    assert "tank_25" not in bench.verdicts()
    bench.hold({**S50, "LED14": "green"}, 8)
    assert bench.tester.results["tank_25"]["problems"] == ["this stage was never detected"]
    assert bench.tester.results["tank_50"]["problems"] == ["LED15 should be green but is off"]


def test_a_wrong_pattern_is_judged_once_and_can_be_corrected():
    bench = Bench()
    bench.hold(OFF, 3)
    bench.hold({"LED3": "green", "LED20": "green", "LED5": "green"}, 20)
    assert bench.verdicts() == {"all_sensors_off": True, "sump_25": False}
    bench.hold(S25, 4)
    assert bench.verdicts()["sump_25"] is True


def test_listed_stage_passes_when_its_led_lights_only_with_the_next_one():
    bench = Bench()
    bench.tester.late_pass = {"sump_25"}
    bench.hold(OFF, 3)
    bench.hold(S50, 4)
    result = bench.tester.results["sump_25"]
    assert result["ok"] is True and result["note"] == "lit only together with sump_50"


def test_listed_stage_still_fails_when_its_led_never_lights():
    bench = Bench()
    bench.tester.late_pass = {"sump_25"}
    bench.hold(OFF, 3)
    bench.hold({"LED4": "green", "LED2": "red"}, 8)  # the 25% LED stays dark
    assert bench.tester.results["sump_25"]["ok"] is False


def test_short_dropout_is_still_steady():
    frames = [{"LED2": "red"}] * 34 + [{}] * 11
    assert steady_pattern(frames, set()) == {"LED2": "red"}
    assert steady_pattern([{"LED2": "red"}] * 20 + [{}] * 20, set()) is None
