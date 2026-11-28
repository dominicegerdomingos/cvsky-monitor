"""
CVSky seat monitor  —  VXE (São Vicente) -> RAI (Praia), one-way, 1 adult.

One run = one check of every watched date. Designed to be started every
2 minutes by an external scheduler (GitHub Actions + cron-job.org).
State lives in state.json so alerts survive restarts and are not repeated.

Statuses per date:   AVAILABLE | SOLD_OUT | NO_FLIGHTS | ERROR
Statuses per flight: AVAILABLE | SOLD_OUT | UNKNOWN | GONE
An ERROR or UNKNOWN is never treated as a free seat.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

# ---------------------------------------------------------------- config
DATES = ["2027-01-05", "2027-01-06"]          # ISO, watched dates
ORIGIN, DEST = "VXE", "RAI"
ERROR_ALERT_AFTER = 5        # consecutive failed runs before an error alert (~10 min)
HEARTBEAT_HOUR_BERLIN = 9    # daily "still alive" message after this hour
HTTP_TIMEOUT = 30
HTTP_ATTEMPTS = 3
HISTORY_KEEP = 100

CV_TZ = ZoneInfo("Atlantic/Cape_Verde")
DE_TZ = ZoneInfo("Europe/Berlin")
STATE_FILE = Path(__file__).with_name("state.json")
BASE_URL = "https://booking.cvsky.cv/ibe/availability/"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")

PRICE_RE = re.compile(r"CVE\s*([\d\s.,]+\d)")


# ---------------------------------------------------------------- helpers
def log(msg: str) -> None:
    print(f"[{datetime.now(timezone.utc):%Y-%m-%d %H:%M:%S}Z] {msg}", flush=True)


def booking_url(iso_date: str) -> str:
    d = date.fromisoformat(iso_date)
    params = {
        "lang": "en",
        "tripType": "ONE_WAY",
        "depPort": ORIGIN,
        "arrPort": DEST,
        "passengerQuantities[0].passengerType": "ADULT",
        "passengerQuantities[0].quantity": "1",
        "passengerQuantities[1].passengerType": "CHILD",
        "passengerQuantities[1].quantity": "0",
        "passengerQuantities[2].passengerType": "INFANT",
        "passengerQuantities[2].quantity": "0",
        "departureDate": d.strftime("%d/%m/%Y"),
    }
    return BASE_URL + "?" + urlencode(params)


def norm(text: str | None) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def now_stamp() -> str:
    n = datetime.now(timezone.utc)
    return (f"{n.astimezone(CV_TZ):%d.%m.%Y %H:%M} Kap Verde · "
            f"{n.astimezone(DE_TZ):%H:%M} Deutschland")


# ---------------------------------------------------------------- fetching
class FetchError(Exception):
    pass


def fetch(url: str) -> str:
    last = None
    for attempt in range(1, HTTP_ATTEMPTS + 1):
        try:
            r = requests.get(url, headers={"User-Agent": UA,
                                           "Accept-Language": "en"},
                             timeout=HTTP_TIMEOUT)
            if r.status_code == 200 and len(r.text) > 20_000:
                return r.text
            last = f"HTTP {r.status_code}, {len(r.text)} bytes"
        except requests.RequestException as e:
            last = f"{type(e).__name__}: {e}"
        log(f"  attempt {attempt} failed: {last}")
        if attempt < HTTP_ATTEMPTS:
            time.sleep(5 * attempt)
    raise FetchError(last or "unknown")


# ---------------------------------------------------------------- parsing
def parse_page(html: str) -> dict:
    """Return {'status': ..., 'flights': [...], 'detail': str}."""
    soup = BeautifulSoup(html, "html.parser")
    container = soup.select_one(".js-scheduled-flights-container")
    if container is None:
        # Not the result page we know (maintenance, block page, layout change)
        title = norm(soup.title.string if soup.title else "")
        return {"status": "ERROR", "flights": [],
                "detail": f"result list missing (title: {title!r})"}

    flights = []
    for j in container.select(".js-journey"):
        f = parse_journey(j)
        if f:
            flights.append(f)

    if not flights:
        return {"status": "NO_FLIGHTS", "flights": [], "detail": ""}
    if any(f["status"] == "AVAILABLE" for f in flights):
        status = "AVAILABLE"
    elif all(f["status"] == "SOLD_OUT" for f in flights):
        status = "SOLD_OUT"
    else:
        status = "ERROR"   # some flight could not be read -> don't guess
    return {"status": status, "flights": flights, "detail": ""}


def parse_journey(j) -> dict | None:
    route = j.select_one(".mobile-route-block") or j
    left = route.select_one(".left-info-block")
    right = route.select_one(".right-info-block")
    fno = route.select_one(".middle-block .flight-no") or j.select_one(".flight-no")
    if not (left and right and fno):
        return None

    def pick(block, sel):
        el = block.select_one(sel)
        return norm(el.get_text()) if el else ""

    flight = {
        "flight_no": norm(fno.get_text()),
        "dep_time": pick(left, ".time"),
        "arr_time": pick(right, ".time"),
        "dep_date": pick(left, ".date"),
        "arr_date": pick(right, ".date"),
        "stops": pick(route, ".total-stop"),
        "duration": pick(route, ".flight-duration"),
        "fares": [],
    }

    # Fare families with prices (e.g. Flex CVE 11 005.00, Plus CVE 12 005.00)
    for card in j.select(".fare-card-header"):
        name_el = card.select_one(".fare-name")
        m = PRICE_RE.search(card.get_text(" "))
        if name_el and m:
            flight["fares"].append({"name": norm(name_el.get_text()),
                                    "price": "CVE " + norm(m.group(1))})
    # De-duplicate (page renders mobile + desktop variants)
    seen, uniq = set(), []
    for fa in flight["fares"]:
        k = (fa["name"], fa["price"])
        if k not in seen:
            seen.add(k)
            uniq.append(fa)
    flight["fares"] = uniq

    best = j.select_one(".currency-best-offer")
    best_m = PRICE_RE.search(best.get_text(" ")) if best else None
    flight["best_price"] = "CVE " + norm(best_m.group(1)) if best_m else ""

    has_price = bool(flight["fares"] or flight["best_price"])
    has_no_seat = j.select_one(".no-seat-text") is not None
    if has_price:
        flight["status"] = "AVAILABLE"
    elif has_no_seat:
        flight["status"] = "SOLD_OUT"
    else:
        flight["status"] = "UNKNOWN"
    return flight


# ---------------------------------------------------------------- telegram
def telegram(text: str) -> bool:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        log("Telegram not configured — message would be:\n" + text)
        return False
    for attempt in range(1, 4):
        try:
            r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                              json={"chat_id": chat, "text": text,
                                    "parse_mode": "HTML",
                                    "disable_web_page_preview": True},
                              timeout=20)
            if r.ok:
                return True
            log(f"  telegram attempt {attempt}: HTTP {r.status_code} {r.text[:200]}")
        except requests.RequestException as e:
            log(f"  telegram attempt {attempt}: {e}")
        time.sleep(3 * attempt)
    return False


def de_date(iso: str) -> str:
    d = date.fromisoformat(iso)
    wd = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"][d.weekday()]
    return f"{wd} {d:%d.%m.%Y}"


def flight_line(f: dict) -> str:
    stops = "" if f["stops"].lower() == "nonstop" else f" · {f['stops']}"
    return f"{f['flight_no']}  {f['dep_time']} → {f['arr_time']}{stops}"


def msg_available(iso: str, f: dict, is_new: bool) -> str:
    lines = ["✈️ <b>SITZ FREI – CVSky</b>" + (" (neuer Flug)" if is_new else ""),
             "",
             f"<b>{de_date(iso)}</b> · São Vicente → Praia",
             f"Flug {f['flight_no']}",
             f"Abflug {f['dep_time']} · Ankunft {f['arr_time']} (Ortszeit)"]
    if f["stops"] and f["stops"].lower() != "nonstop":
        lines.append(f"{f['stops']} · {f['duration']}")
    lines.append("")
    if f["fares"]:
        for fa in f["fares"]:
            lines.append(f"• {fa['name']}: {fa['price']}")
    elif f["best_price"]:
        lines.append(f"• ab {f['best_price']}")
    lines += ["",
              f"👉 Jetzt buchen:\n{booking_url(iso)}",
              "",
              f"Geprüft: {now_stamp()}"]
    return "\n".join(lines)


# ---------------------------------------------------------------- state
def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text())
        except json.JSONDecodeError:
            log("state.json unreadable — starting fresh")
    return {}


def save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False,
                                     sort_keys=True) + "\n")


def remember(state: dict, kind: str, text: str) -> None:
    h = state.setdefault("history", [])
    h.append({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "kind": kind, "text": text[:300]})
    del h[:-HISTORY_KEEP]


# ---------------------------------------------------------------- main run
def run() -> int:
    state = load_state()
    first_run = not state
    state.setdefault("flights", {})
    state.setdefault("dates", {})

    today_cv = datetime.now(CV_TZ).date()
    active = [d for d in DATES if date.fromisoformat(d) >= today_cv]

    if not active:
        if not state.get("finished"):
            telegram("🏁 CVSky-Monitor beendet: Alle Reisetage sind vorbei.\n"
                     "Du kannst den cron-job.org-Job jetzt deaktivieren.")
            state["finished"] = True
            remember(state, "finished", "all dates passed")
            save_state(state)
        log("All dates passed — nothing to do.")
        return 0

    run_had_error = False
    summary = {}

    for iso in active:
        url = booking_url(iso)
        log(f"Checking {iso}")
        try:
            result = parse_page(fetch(url))
        except FetchError as e:
            result = {"status": "ERROR", "flights": [], "detail": str(e)}

        summary[iso] = result
        log(f"  -> {result['status']} {result['detail']}  "
            + ", ".join(f"{f['flight_no']} {f['dep_time']} {f['status']}"
                        for f in result["flights"]))

        if result["status"] == "ERROR":
            run_had_error = True
            continue          # never touch flight states on a bad read

        state["dates"][iso] = result["status"]
        seen_keys = set()
        for f in result["flights"]:
            key = f"{iso}|{f['flight_no']}|{f['dep_time']}"
            seen_keys.add(key)
            prev = state["flights"].get(key)
            prev_status = prev["status"] if prev else None
            is_new = prev is None and not first_run

            if f["status"] == "AVAILABLE" and prev_status != "AVAILABLE":
                text = msg_available(iso, f, is_new)
                if telegram(text):
                    remember(state, "available", f"{key} {f['best_price']}")
                else:
                    # alert failed -> keep old status so we retry next run
                    run_had_error = True
                    continue
            elif is_new and f["status"] == "SOLD_OUT":
                telegram(f"ℹ️ Neuer Flug erschienen, aber ausgebucht:\n"
                         f"{de_date(iso)} · {flight_line(f)}\n{booking_url(iso)}")
                remember(state, "new_flight", key)

            if prev_status != f["status"]:
                state["flights"][key] = {
                    "status": f["status"],
                    "since": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                }

        # flights that vanished from a valid page
        for key, v in state["flights"].items():
            if key.startswith(iso + "|") and key not in seen_keys and v["status"] != "GONE":
                v["status"] = "GONE"
                v["since"] = datetime.now(timezone.utc).isoformat(timespec="seconds")

    # ---- error streak handling
    if run_had_error:
        state["error_streak"] = state.get("error_streak", 0) + 1
        if state["error_streak"] >= ERROR_ALERT_AFTER and not state.get("error_alerted"):
            details = "\n".join(f"{de_date(d)}: {r['status']} {r['detail']}"
                                for d, r in summary.items())
            telegram(f"⚠️ CVSky-Monitor: {state['error_streak']} Prüfungen in Folge "
                     f"fehlgeschlagen.\n{details}\n\nIch prüfe weiter und melde mich, "
                     f"sobald es wieder klappt.")
            state["error_alerted"] = True
            remember(state, "error_alert", details)
    else:
        if state.get("error_alerted"):
            telegram("✅ CVSky-Monitor läuft wieder normal.")
            remember(state, "recovered", "")
        state["error_streak"] = 0
        state["error_alerted"] = False

    # ---- startup + daily heartbeat
    now_de = datetime.now(DE_TZ)
    status_lines = "\n".join(
        f"{de_date(d)}: {label(summary[d]['status'])}" for d in active)
    if first_run:
        telegram("🟢 <b>CVSky-Monitor gestartet</b>\n"
                 "VXE → RAI · 1 Erwachsener · alle 2 Minuten\n\n"
                 f"{status_lines}\n\nGeprüft: {now_stamp()}")
        remember(state, "started", status_lines)
        state["last_heartbeat"] = now_de.date().isoformat()
    elif (now_de.hour >= HEARTBEAT_HOUR_BERLIN
          and state.get("last_heartbeat") != now_de.date().isoformat()):
        telegram("💤 CVSky-Monitor läuft.\n\n"
                 f"{status_lines}\n\nGeprüft: {now_stamp()}")
        remember(state, "heartbeat", status_lines)
        state["last_heartbeat"] = now_de.date().isoformat()

    save_state(state)
    return 0


def label(status: str) -> str:
    return {"AVAILABLE": "✈️ Plätze frei",
            "SOLD_OUT": "ausgebucht",
            "NO_FLIGHTS": "keine Flüge gelistet",
            "ERROR": "⚠️ Abruf fehlgeschlagen"}.get(status, status)


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--probe":
        # Phase-6 test: check any date and send real alerts, without touching state
        iso = sys.argv[2]
        res = parse_page(fetch(booking_url(iso)))
        log(f"probe {iso}: {res['status']} {res['detail']}")
        sent = 0
        for f in res["flights"]:
            log(f"  {f['flight_no']} {f['dep_time']} {f['status']} {f['fares'] or f['best_price']}")
            if f["status"] == "AVAILABLE":
                sent += telegram("🧪 TESTMELDUNG (kein echter Alarm)\n\n"
                                 + msg_available(iso, f, False))
        if not sent:
            telegram(f"🧪 Testprüfung {de_date(iso)}: {label(res['status'])}, "
                     f"keine freien Plätze gefunden.")
        sys.exit(0)
    if len(sys.argv) > 1 and sys.argv[1] == "--test-telegram":
        ok = telegram("🧪 Test vom CVSky-Monitor (GitHub). Telegram funktioniert.\n"
                      f"Beispiel-Link:\n{booking_url(DATES[0])}")
        sys.exit(0 if ok else 1)
    sys.exit(run())
