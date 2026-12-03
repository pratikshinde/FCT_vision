import json

from vision.stages import (
    SequenceError,
    chase_order,
    compare_stage,
    flow_verdict,
    load_sequence,
    stage_expected,
)

ORDER = ["LED6", "LED7", "LED8", "LED10", "LED11", "LED12"]
SEQ = {
    "stages": [
        {"stage": "sump_25", "end_state_lit": {"LED16": "red", "LED3": "green", "LED20": "green"}},
        {
            "stage": "water_flow",
            "end_state_lit": {"LED5": "green", "LED7": "green"},
            "flow_chase": {"leds_in_order": ORDER},
        },
    ]
}


def events(names):
    return [{"ms": i * 400, "observed": {n: "green"}} for i, n in enumerate(names)]


def test_stage_expected_drops_chase_leds():
    assert stage_expected(SEQ, "water_flow") == {"LED5": "green"}
    assert chase_order(SEQ) == ORDER


def test_unknown_stage():
    try:
        stage_expected(SEQ, "nope")
    except SequenceError as exc:
        assert "sump_25" in str(exc)
    else:
        raise AssertionError


def test_stage_pass_and_ignored_chase():
    expected = stage_expected(SEQ, "sump_25")
    ok, problems = compare_stage(
        {"LED16": "red", "LED3": "green", "LED6": "green"}, expected, set(ORDER)
    )
    assert ok and not problems


def test_stage_fail_missing_wrong_extra():
    expected = {"LED4": "green", "LED2": "red"}
    ok, problems = compare_stage({"LED2": "green", "LED5": "green"}, expected, set())
    assert not ok
    assert "LED4 should be green but is off" in problems
    assert "LED2 should be red but is green" in problems
    assert "LED5 is green but should be off" in problems


def test_pair_off_is_reported():
    ok, problems = compare_stage({}, {"LED3": "green", "LED20": "green"}, set())
    assert not ok and "LED3/LED20 should be green but are off" in problems


def test_flow_pass_full_cycle():
    ok, problems, seen = flow_verdict(events(ORDER + ORDER[:2]), ORDER)
    assert ok and not problems and seen[:6] == ORDER


def test_flow_missing_led8():
    chase = [n for n in ORDER if n != "LED8"]
    ok, problems, _ = flow_verdict(events(chase + chase), ORDER)
    assert not ok and problems == ["LED8 never lit"]


def test_flow_wrong_order():
    ok, problems, _ = flow_verdict(events(["LED6", "LED8", "LED7", "LED10", "LED11", "LED12"]), ORDER)
    assert not ok and any("order wrong" in p for p in problems)


def test_flow_too_short():
    ok, problems, _ = flow_verdict(events(["LED6", "LED7"]), ORDER)
    assert not ok and any("never lit" in p for p in problems)


def test_load_sequence(tmp_path):
    path = tmp_path / "sequence.json"
    path.write_text(json.dumps(SEQ), encoding="utf-8")
    assert load_sequence(path)["stages"][0]["stage"] == "sump_25"
    try:
        load_sequence(tmp_path / "missing.json")
    except SequenceError:
        pass
    else:
        raise AssertionError


def test_wait_for_stage_passes_once_the_led_goes_off(monkeypatch):
    from vision import checks

    answers = iter([False, False, True])
    monkeypatch.setattr(checks, "stage_check", lambda *a: {"ok": next(answers)})
    assert checks.wait_for_stage(None, None, SEQ, "sump_25", None, 5.0, interval=0)["ok"]
