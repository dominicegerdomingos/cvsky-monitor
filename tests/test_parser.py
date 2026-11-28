"""Offline tests for the page parser. Run:  python -m pytest -q  (or python tests/test_parser.py)"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import monitor  # noqa: E402

FIX = Path(__file__).with_name("fixtures")


def page(name):
    return (FIX / name).read_text()


def test_sold_out():
    r = monitor.parse_page(page("sold_out.html"))
    assert r["status"] == "SOLD_OUT"
    assert [f["flight_no"] for f in r["flights"]] == ["7B-121"]
    f = r["flights"][0]
    assert (f["dep_time"], f["arr_time"]) == ("13:50", "14:45")


def test_mixed_available():
    r = monitor.parse_page(page("mixed.html"))
    assert r["status"] == "AVAILABLE"
    av = [f for f in r["flights"] if f["status"] == "AVAILABLE"]
    assert len(av) == 1 and av[0]["flight_no"] == "7B-123"
    assert av[0]["fares"] == [{"name": "Flex", "price": "CVE 11 005.00"},
                              {"name": "Plus", "price": "CVE 12 005.00"}]
    assert av[0]["best_price"] == "CVE 11 005.00"


def test_no_flights():
    assert monitor.parse_page(page("no_flights.html"))["status"] == "NO_FLIGHTS"


def test_error_page_never_available():
    assert monitor.parse_page(page("error.html"))["status"] == "ERROR"
    assert monitor.parse_page("")["status"] == "ERROR"


def test_message_contains_link():
    r = monitor.parse_page(page("mixed.html"))
    f = [f for f in r["flights"] if f["status"] == "AVAILABLE"][0]
    msg = monitor.msg_available("2027-01-05", f, False)
    assert "https://booking.cvsky.cv/ibe/availability/?" in msg
    assert "departureDate=05%2F01%2F2027" in msg
    assert "7B-123" in msg and "CVE 11 005.00" in msg


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
