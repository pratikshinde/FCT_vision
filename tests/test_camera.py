import time

from vision.camera import CameraState, stable_events

DT = 1 / 30


def fill(state, pattern, start, count, first=0, skip=()):
    """Publish ``count`` frames at 30 fps beginning ``first`` frames after ``start``."""
    for i in range(first, first + count):
        if i not in skip:
            state.publish(start + (i + 1) * DT, pattern, None)


def test_check_returns_a_stable_pattern_after_settling(cfg):
    state, start = CameraState(cfg), 1000.0
    fill(state, {"L1": "green"}, start, 12)
    result = state.check(start, cfg)
    assert (result.status, result.pattern) == ("OBSERVED", {"L1": "green"})


def test_frames_before_the_settle_time_are_ignored(cfg):
    state, start = CameraState(cfg), 1000.0
    fill(state, {"L1": "red"}, start, 3)  # stale: inside the 100 ms settle window
    fill(state, {"L1": "green"}, start, 9, first=3)
    assert state.check(start, cfg).pattern == {"L1": "green"}


def test_unstable_frames_never_confirm(cfg):
    state, start = CameraState(cfg), time.monotonic() - 10
    for i in range(12):  # alternate every frame, never 3 identical in a row
        state.publish(start + (i + 1) * DT, {"L1": "green"} if i % 2 else {}, None)
    result = state.check(start, cfg)
    assert result.status == "FIXTURE_FAULT" and result.pattern is None


def test_capture_gap_is_a_fixture_fault(cfg):
    state, start = CameraState(cfg), 1000.0
    fill(state, {"L1": "green"}, start, 12, skip=range(3, 8))
    assert state.check(start, cfg).status == "FIXTURE_FAULT"


def test_invalid_frame_is_a_fixture_fault(cfg):
    state, start = CameraState(cfg), 1000.0
    fill(state, None, start, 12)
    assert state.check(start, cfg).status == "FIXTURE_FAULT"


def test_no_frames_times_out_as_a_fixture_fault(cfg):
    state = CameraState(cfg)
    assert state.check(time.monotonic() - 10, cfg).status == "FIXTURE_FAULT"


def test_stable_events_orders_states_and_drops_glitches():
    samples = [(i * DT, p) for i, p in enumerate(
        [{}] * 4 + [{"L1": "green"}] + [{}] * 3 + [{"L1": "green"}] * 4 + [{"L1": "green", "L2": "green"}] * 4
    )]
    events = stable_events(samples, 3, 0.0)
    assert [e["observed"] for e in events] == [{}, {"L1": "green"}, {"L1": "green", "L2": "green"}]


def test_invalid_frame_resets_a_run():
    samples = [(0.0, {"L1": "red"}), (0.03, {"L1": "red"}), (0.06, None), (0.09, {"L1": "red"})]
    assert stable_events(samples, 3, 0.0) == []


def test_trace_reports_ordered_events_with_times(cfg):
    state, start = CameraState(cfg), 1000.0
    fill(state, {"EMPTY": "red"}, start, 10)
    fill(state, {"L1": "green"}, start, 10, first=10)
    result = state.trace(start, start + 21 * DT, cfg)
    assert result.events is not None
    assert [e["observed"] for e in result.events] == [{"EMPTY": "red"}, {"L1": "green"}]
    assert result.events[1]["ms"] > result.events[0]["ms"]


def test_trace_with_a_gap_is_rejected(cfg):
    state, start = CameraState(cfg), 1000.0
    fill(state, {"L1": "green"}, start, 20, skip=range(5, 12))
    assert state.trace(start, start + 21 * DT, cfg).events is None


def test_trace_longer_than_budget_is_rejected(cfg):
    state = CameraState(cfg)
    assert state.trace(0.0, 31.0, cfg).events is None
