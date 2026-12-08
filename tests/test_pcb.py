import threading

from vision.pcb import (
    PcbLink,
    compare_leds,
    describe,
    driven_signals,
    fake_stat,
    led_mask,
    make_frame,
    parse_line,
    read_serial,
)
from vision.pcb import (
    start_line as station_command,
)

# captured from the WLC_ECO firmware
STAT = "$STAT,32,9,0,0,00,0,0,0,0,0008,00*0E"


def test_captured_lines_parse():
    data = parse_line(STAT + "\r\n")
    assert data and data["seq"] == 32 and data["state"] == 9 and data["sump"] == 0
    assert driven_signals(data["leds"]) == ["L_TANK_25"]
    assert describe(data)["state"] == "motor off, idle"
    ident = parse_line("$ID,WLC_ECO,1.0,02BC1400AC477B0437040000*36")
    assert ident and ident["uid"] == "02BC1400AC477B0437040000"


def test_coded_fields_are_described():
    data = parse_line(make_frame("STAT,1,7,100,25,1B,0,0,5,0,6007,02"))
    assert data
    text = describe(data)
    assert text["sensors"] == ["sump 25", "sump 50", "sump 100", "tank 25"]
    assert text["relays"] == ["main relay", "stop pulse / buzzer"]
    assert text["faults"] == ["dry run"]
    assert text["signals"][-2:] == ["L_DRY_RUN_FAULT", "L_VOLT_FAULT"]


def test_bad_lines_are_rejected():
    for line in ("", "STAT,1", STAT[:-2] + "00", make_frame("STAT,1,2"),
                 make_frame("STAT,x,9,0,0,00,0,0,0,0,0008,00"), "$" + "A" * 500 + "*00"):
        assert parse_line(line) is None


def test_mask_round_trip():
    names = ["L_SUMP_25", "L_FLOW_6", "L_VOLT_FAULT"]
    assert driven_signals(led_mask(names)) == names


def test_link_goes_stale():
    link = PcbLink("COM9", simulated=False)
    assert link.snapshot()["state"] == "waiting"
    link.feed(STAT, now=100.0)
    link.feed("# station 0.1.0 ip none", now=100.0)
    link.feed("$rubbish", now=100.0)
    fresh = link.snapshot(now=101.0)
    assert fresh["state"] == "ok" and fresh["bad_lines"] == 1
    stale = link.snapshot(now=110.0)
    assert stale["state"] == "stale" and stale["stat"] is None and stale["text"] is None


def test_compare_leds():
    seen = {"LED2": "red", "LED20": "green", "LED7": "green"}
    assert compare_leds({"LED2", "LED3"}, seen, skip={"LED7"}) == []
    found = compare_leds({"LED4"}, {"LED5": "green"}, skip=set())
    assert [m["led"] for m in found] == ["LED4", "LED5"]


def test_fake_line_is_valid():
    data = parse_line(fake_stat(300, "tank_25"))
    assert data and data["seq"] == 44 and data["tank"] == 25 and data["motor"] == 1
    assert "L_TANK_25" in driven_signals(data["leds"])


def test_a_test_request_is_sent_to_the_station(monkeypatch):
    sent = []
    stop = threading.Event()

    class Device:
        def __init__(self, *args, **kwargs):
            self.reads = 0

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def readline(self):
            self.reads += 1
            if self.reads == 1:
                link.test_request.set()
            else:
                stop.set()
            return b""

        def write(self, data):
            sent.append(data)

    link = PcbLink("COM9", simulated=False)
    monkeypatch.setattr("serial.serial_for_url", Device)
    read_serial(link, "COM9", stop)
    assert sent == [b"test\n"]


def test_network_command_carries_the_password(monkeypatch):
    monkeypatch.setenv("FCT_STATION_PASSWORD", "example-pass")
    assert station_command("socket://192.168.4.1:3333") == b"test example-pass\n"
    assert station_command("COM8") == b"test\n"


def test_station_password_stays_out_of_status_and_logs(tmp_path):
    link = PcbLink("COM9", simulated=False, log_dir=tmp_path)
    link.feed("# station 0.1.0 ip none ap FCT-Station-0000 192.168.4.1")
    link.feed("# station password examplekey")
    shown = link.snapshot()
    assert shown["has_password"] and link.station_password == "examplekey"
    assert shown["station"] == {"ip": None, "ap": "FCT-Station-0000", "ap_ip": "192.168.4.1"}
    assert "examplekey" not in str(shown)
    assert "examplekey" not in "".join(p.read_text() for p in tmp_path.iterdir())
