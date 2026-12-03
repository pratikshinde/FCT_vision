import json
import queue
import threading
import time

import numpy as np
import pytest

from vision.camera import CameraState
from vision.evidence import EvidenceLog
from vision.service import VisionService, compute_revision, serve

DT = 1 / 30
VARIANT = "TEST-VARIANT"


def fill(state, pattern, start, count=14, first=0):
    for i in range(first, first + count):
        state.publish(start + (i + 1) * DT, pattern, np.zeros((8, 8, 3), np.uint8))


def req(op, run="RUN1", step=0, **extra):
    return {"op": op, "run": run, "step": step, "variant": VARIANT, **extra}


@pytest.fixture
def svc(cfg, tmp_path):
    state = CameraState(cfg)
    return VisionService(cfg, state, "rev-test", EvidenceLog(tmp_path)), state


def begin(svc, state, t=1000.0):
    fill(state, {}, t)
    return svc.handle(req("BEGIN"), t)


def test_begin_with_all_leds_off_is_ready(svc):
    service, state = svc
    reply = begin(service, state)
    assert reply["status"] == "READY" and reply["vision_rev"] == "rev-test"


def test_begin_with_a_stuck_on_led_is_a_fixture_fault(svc):
    service, state = svc
    fill(state, {"L1": "green"}, 1000.0)
    reply = service.handle(req("BEGIN"), 1000.0)
    assert reply["status"] == "FIXTURE_FAULT" and "all-off" in reply["reason"]


def test_matching_pattern_passes(svc):
    service, state = svc
    begin(service, state)
    fill(state, {"L1": "green"}, 2000.0)
    reply = service.handle(req("CHECK", step=1, expected={"L1": "green"}), 2000.0)
    assert reply["status"] == "PASS" and reply["observed"] == {"L1": "green"}


def test_mismatch_fails_and_keeps_evidence(svc, tmp_path):
    service, state = svc
    begin(service, state)
    fill(state, {"L1": "red"}, 2000.0)
    reply = service.handle(req("CHECK", step=1, expected={"L1": "green"}), 2000.0)
    assert reply["status"] == "FAIL" and reply["observed"] == {"L1": "red"}
    assert list(tmp_path.glob("*.jpg")) and (tmp_path / "results.jsonl").exists()


def test_unclassified_light_is_a_fixture_fault_not_a_fail(svc):
    service, state = svc
    begin(service, state)
    fill(state, {"L1": "unknown"}, 2000.0)
    reply = service.handle(req("CHECK", step=1, expected={"L1": "green"}), 2000.0)
    assert reply["status"] == "FIXTURE_FAULT"


def test_empty_expected_map_requires_all_off(svc):
    service, state = svc
    begin(service, state)
    fill(state, {}, 2000.0)
    assert service.handle(req("CHECK", step=1, expected={}), 2000.0)["status"] == "PASS"


@pytest.mark.parametrize("expected", [None, [], {"NOPE": "green"}, {"L1": "purple"}, {"L1": 5}])
def test_invalid_expected_map_is_rejected(svc, expected):
    service, state = svc
    begin(service, state)
    fill(state, {"L1": "green"}, 2000.0)
    reply = service.handle(req("CHECK", step=1, expected=expected), 2000.0)
    assert reply["status"] == "FIXTURE_FAULT" and "expected" in reply["reason"]


def test_wrong_variant_is_rejected(svc):
    service, state = svc
    fill(state, {}, 1000.0)
    reply = service.handle({**req("BEGIN"), "variant": "OTHER"}, 1000.0)
    assert reply["status"] == "FIXTURE_FAULT" and reply["reason"] == "variant mismatch"


def test_check_before_begin_is_rejected(svc):
    service, state = svc
    fill(state, {"L1": "green"}, 1000.0)
    reply = service.handle(req("CHECK", step=1, expected={"L1": "green"}), 1000.0)
    assert reply["status"] == "FIXTURE_FAULT"


def test_stale_or_repeated_step_is_rejected(svc):
    service, state = svc
    begin(service, state)
    fill(state, {"L1": "green"}, 2000.0)
    assert service.handle(req("CHECK", step=2, expected={"L1": "green"}), 2000.0)["status"] == "PASS"
    stale = service.handle(req("CHECK", step=2, expected={"L1": "green"}), 2000.0)
    older = service.handle(req("CHECK", step=1, expected={"L1": "green"}), 2000.0)
    assert stale["status"] == older["status"] == "FIXTURE_FAULT"


def test_a_new_run_must_begin_again(svc):
    service, state = svc
    begin(service, state)
    fill(state, {"L1": "green"}, 2000.0)
    reply = service.handle(req("CHECK", run="OTHER", step=1, expected={"L1": "green"}), 2000.0)
    assert reply["status"] == "FIXTURE_FAULT"


def test_failed_begin_blocks_later_checks(svc):
    service, state = svc
    fill(state, {"L1": "green"}, 1000.0)
    service.handle(req("BEGIN"), 1000.0)
    fill(state, {"L1": "green"}, 2000.0)
    assert service.handle(req("CHECK", step=1, expected={"L1": "green"}), 2000.0)["status"] == "FIXTURE_FAULT"


def test_trace_flow_returns_ordered_events(svc):
    service, state = svc
    begin(service, state)
    start = 2000.0
    assert service.handle(req("TRACE_START", step=1), start)["status"] == "READY"
    fill(state, {"EMPTY": "red"}, start, 10)
    fill(state, {"L1": "green"}, start, 10, first=10)
    reply = service.handle(req("TRACE_END", step=2), start + 21 * DT)
    assert reply["status"] == "OBSERVED"
    assert [e["observed"] for e in reply["events"]] == [{"EMPTY": "red"}, {"L1": "green"}]


def test_trace_end_without_start_is_rejected(svc):
    service, state = svc
    begin(service, state)
    assert service.handle(req("TRACE_END", step=1), 2000.0)["status"] == "FIXTURE_FAULT"


def test_revision_changes_with_config_and_reference():
    base = compute_revision(b"cfg", b"img")
    assert compute_revision(b"cfg2", b"img") != base
    assert compute_revision(b"cfg", b"img2") != base
    assert compute_revision(b"cfg", b"img") == base


class FakeLink:
    """In-memory serial double: the test writes requests in, reads replies out."""

    def __init__(self):
        self.incoming: queue.Queue[bytes] = queue.Queue()
        self.outgoing: queue.Queue[bytes] = queue.Queue()
        self.in_waiting = 0

    def read(self, size=1):
        try:
            return self.incoming.get(timeout=0.02)
        except queue.Empty:
            return b""

    def write(self, data):
        self.outgoing.put(data)


def test_serial_loop_round_trip(cfg, tmp_path):
    state = CameraState(cfg)
    service = VisionService(cfg, state, "rev-test", EvidenceLog(tmp_path))
    link, stop = FakeLink(), threading.Event()
    worker = threading.Thread(target=serve, args=(link, service, stop), daemon=True)
    worker.start()

    # Camera thread stand-in: keeps publishing an all-off pattern in real time.
    def publish():
        while not stop.is_set():
            state.publish(time.monotonic(), {}, None)
            time.sleep(0.01)

    threading.Thread(target=publish, daemon=True).start()
    link.incoming.put(b"garbage that must be ignored\n")
    link.incoming.put((json.dumps(req("BEGIN")) + "\n").encode())
    reply = json.loads(link.outgoing.get(timeout=3))
    stop.set()
    assert reply["status"] == "READY" and reply["run"] == "RUN1"
