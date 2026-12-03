from vision.pcb import (
    PcbLink,
    compare_leds,
    driven_leds,
    fake_stat,
    led_mask,
    make_frame,
    parse_line,
)

STAT = "$STAT,57,100,25,00,0,0,1,1,-,0,8401E,0*43"


def test_documented_example_parses():
    data = parse_line(STAT + "\r\n")
    assert data and data["sump"] == 100 and data["tank"] == 25 and data["fb"] is None
    assert driven_leds(data["leds"]) == ["LED2", "LED3", "LED4", "LED5", "LED15", "LED20"]
    ident = parse_line("$ID,WLC,1.0,0123456789ABCDEF01234567*50")
    assert ident and ident["uid"] == "0123456789ABCDEF01234567"


def test_bad_lines_are_rejected():
    for line in ("", "STAT,1", STAT[:-2] + "00", make_frame("STAT,1,2"),
                 make_frame("STAT,x,100,25,00,0,0,1,1,-,0,8401E,0"), "$" + "A" * 500 + "*00"):
        assert parse_line(line) is None


def test_mask_round_trip():
    names = ["LED2", "LED15", "LED20"]
    assert driven_leds(led_mask(names)) == names


def test_link_goes_stale():
    link = PcbLink("COM9", simulated=False)
    assert link.snapshot()["state"] == "waiting"
    link.feed(STAT, now=100.0)
    link.feed("# station 0.1.0 ip none", now=100.0)
    link.feed("$rubbish", now=100.0)
    fresh = link.snapshot(now=101.0)
    assert fresh["state"] == "ok" and fresh["bad_lines"] == 1
    stale = link.snapshot(now=110.0)
    assert stale["state"] == "stale" and stale["stat"] is None and stale["driven"] == []


def test_compare_leds():
    seen = {"LED2": "red", "LED20": "green", "LED7": "green"}
    assert compare_leds({"LED2", "LED3"}, seen, skip={"LED7"}) == []
    found = compare_leds({"LED4"}, {"LED5": "green"}, skip=set())
    assert [m["led"] for m in found] == ["LED4", "LED5"]


def test_fake_line_is_valid():
    data = parse_line(fake_stat(300, "tank_25", ["LED2", "LED15"]))
    assert data and data["seq"] == 44 and data["tank"] == 25 and data["motor"] == 1
