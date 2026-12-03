import json

import pytest

from vision.protocol import LIMIT, LineAssembler, encode_reply, parse_request

GOOD = {"op": "CHECK", "run": "R1", "step": 1}


def line(obj) -> bytes:
    return (json.dumps(obj) + "\n").encode()


def test_complete_and_split_lines():
    a = LineAssembler()
    data = line(GOOD)
    assert a.feed(data[:10]) == []
    assert a.feed(data[10:]) == [data]
    assert a.feed(data + data) == [data, data]


def test_oversized_line_is_dropped_and_stream_recovers():
    a = LineAssembler()
    assert a.feed(b"x" * (LIMIT + 500)) == []
    assert a.feed(b"tail of the long line\n") == []  # still discarding up to the LF
    assert a.feed(line(GOOD)) == [line(GOOD)]


def test_line_exactly_at_the_limit_is_accepted():
    a = LineAssembler()
    payload = b"a" * (LIMIT - 1) + b"\n"
    assert a.feed(payload) == [payload]


@pytest.mark.parametrize(
    "raw",
    [
        b"not json\n",
        b"[1,2]\n",
        line({"op": "CHECK", "run": "R1"}),  # no step
        line({"op": "CHECK", "run": "", "step": 1}),
        line({"op": "CHECK", "run": "x" * 65, "step": 1}),
        line({"op": "CHECK", "run": "R1", "step": "1"}),
        line({"op": "CHECK", "run": "R1", "step": True}),
        line({"op": "CHECK", "run": "R1", "step": -1}),
        line({"op": 5, "run": "R1", "step": 1}),
    ],
)
def test_malformed_requests_are_ignored(raw):
    assert parse_request(raw) is None


def test_valid_request_is_returned():
    assert parse_request(line(GOOD)) == GOOD


def test_oversized_reply_is_replaced_by_a_fault():
    reply = {"op": "TRACE_END", "run": "R1", "step": 2, "status": "OBSERVED",
             "events": [{"ms": i, "observed": {"L1": "green"}} for i in range(2000)]}
    out = json.loads(encode_reply(reply))
    assert out["status"] == "FIXTURE_FAULT" and "events" not in out
