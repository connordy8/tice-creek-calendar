"""Fetch the Tice Creek class schedule from Mindbody's branded-web widget.

In May 2026 Tice Creek's schedule pages switched from the old healcode
DOM widget to Mindbody's Next.js "branded web" widget (an iframe on
go.mindbodyonline.com). That page is server-rendered and embeds the
next 7 days of classes as JSON in its Next.js flight payload, so a plain
HTTP GET gives us structured data: no Playwright, no login.

Each class carries capacity, numberRegistered, cancelled, waitlistable,
bookingWindowStart/End, staff, roomName and description, which is
everything Beth needs to decide whether to sign up.

Widget IDs are resolved at runtime from the healcode IDs embedded on
ticefitnesscenter.com (healcode → branded-web mapping JSON), with the
last-known IDs as a fallback, so a widget swap on their side doesn't
silently break us.
"""

import html as html_lib
import json
import logging
import re
import time
import urllib.request
from datetime import date, datetime, time as dtime, timedelta, timezone
from zoneinfo import ZoneInfo

log = logging.getLogger("tice_schedule")

PACIFIC = ZoneInfo("America/Los_Angeles")
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36")

SCHEDULE_PAGES = {
    "group_fitness": "https://www.ticefitnesscenter.com/schedule/",
    "aquatics": "https://www.ticefitnesscenter.com/aquatic-schedule/",
}

# Last-known branded-web widget IDs (Oct 2026). Used only if runtime
# discovery fails.
FALLBACK_WIDGET_IDS = {
    "group_fitness": "3355016f2c5",
    "aquatics": "3355017f2c5",
}

HEALCODE_MAP_URL = (
    "https://widgets.mindbodyonline.com/widgets/schedules/{}.json"
    "?mobile=false&version=1")
WIDGET_URL = (
    "https://go.mindbodyonline.com/book/widgets/schedules/view/{}/schedule")

# A healthy week at Tice Creek has 100+ group fitness sessions. Far
# fewer means the payload shape changed, not that the gym is empty.
MIN_EXPECTED_SESSIONS = {"group_fitness": 30, "aquatics": 3}


# Sign-ups open this many days ahead (8 AM), so that day must be read
# too. The fitness widget's page stops a day short of it (today + 6), so
# until Dec 2026 classes that fill at 8 AM were first seen when full.
SIGNUP_DAYS_AHEAD = 7
# label -> why its last day couldn't be read (the rest still can)
gaps = {}


class ScheduleError(RuntimeError):
    pass


def _get(url, timeout=30, retries=3):
    last = None
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", errors="replace")
        except Exception as e:
            last = e
            if attempt < retries:
                time.sleep(2 * attempt)
    raise ScheduleError("GET {} failed: {}".format(url, last))


_resolved = {}  # label -> widget id, for the life of the process


def resolve_widget_id(label):
    """Find the current branded-web widget ID for a Tice Creek page.
    Cached per process: autobook's morning watch checks every 20s and
    shouldn't hit ticefitnesscenter.com each time."""
    if label in _resolved:
        return _resolved[label]
    try:
        page = _get(SCHEDULE_PAGES[label])
        hc = re.search(r'<healcode-widget[^>]*data-widget-id="([^"]+)"', page)
        if hc:
            mapping = json.loads(_get(HEALCODE_MAP_URL.format(hc.group(1))))
            m = re.search(r'data-widget-id="([^"]+)"',
                          mapping.get("contents", ""))
            if m:
                _resolved[label] = m.group(1)
                return m.group(1)
        # Page might embed the branded widget directly some day
        m = re.search(r'schedules/view/([0-9a-z]+)/schedule', page)
        if m:
            _resolved[label] = m.group(1)
            return m.group(1)
        log.warning("  Couldn't discover widget id for %s; using fallback",
                    label)
        _resolved[label] = FALLBACK_WIDGET_IDS[label]
    except Exception as e:
        log.warning("  Widget discovery for %s failed (%s); using fallback",
                    label, e)
        # For the rest of this run: each failed lookup can cost 90 s
        _resolved[label] = FALLBACK_WIDGET_IDS[label]
    return FALLBACK_WIDGET_IDS[label]


def _payload(page):
    """The page's Next.js flight payload, as one string."""
    chunks = re.findall(
        r'self\.__next_f\.push\(\[1,"(.*?)"\]\)</script>', page, re.S)
    if not chunks:
        raise ScheduleError("No Next.js flight payload in widget page")
    return "".join(json.loads('"{}"'.format(c)) for c in chunks)


def flight_rows(body):
    """Split a flight payload (bytes) into {row id: text}. Rows are
    "id:value\\n", except text rows "id:T<hex byte length>,<text>", which
    end by length and may contain anything."""
    rows, i = {}, 0
    while i < len(body):
        colon = body.find(b":", i)
        if colon < 0:
            break
        rid, i = body[i:colon].decode("ascii", "replace").strip(), colon + 1
        if body[i:i + 1] == b"T":
            comma = body.find(b",", i)
            end = comma + 1 + int(body[i + 1:comma], 16)
            rows[rid], i = body[comma + 1:end], end
        else:
            end = body.find(b"\n", i)
            end = len(body) if end < 0 else end
            rows[rid], i = body[i:end], end + 1
    return {k: v.decode("utf-8", "replace") for k, v in rows.items()}


def class_reader(page):
    """How to ask the widget for other days: (action id, its token), the
    server call its own date strip makes. Both change whenever Mindbody
    deploys, so they're read from the page each run."""
    rows = flight_rows(_payload(page).encode("utf-8"))
    ref = next((m.group(1) for v in rows.values() for m in
                [re.search(r'"fetchClasses":"\$h([0-9a-f]+)"', v)] if m), None)
    if not ref or ref not in rows:
        raise ScheduleError("the widget page has no fetchClasses call")
    action = json.loads(rows[ref])
    token = action.get("bound")
    for _ in range(5):  # "$@25" -> ["$@68"] -> "<token>"
        if isinstance(token, list):
            token = token[0]
        m = isinstance(token, str) and re.fullmatch(r"\$@?([0-9a-f]+)", token)
        if not m:
            break
        token = json.loads(rows[m.group(1)])
    if not isinstance(token, str) or len(token) < 40:
        raise ScheduleError("the widget's fetchClasses token wasn't found")
    return action["id"], token


def read_days(url, reader, first, last, timeout=20):
    """Raw classes from `first` to `last` (Pacific dates, inclusive), as
    of right now."""
    action, token = reader
    utc = lambda d, t: datetime.combine(d, t, PACIFIC).astimezone(
        timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    parts = {"1": json.dumps(token),
             "0": json.dumps(["$@1", {"fromDate": utc(first, dtime()),
                                      "toDate": utc(last, dtime(23, 59, 59))}])}
    edge = "----autobook"
    body = "".join(
        '--{}\r\nContent-Disposition: form-data; name="{}"\r\n\r\n{}\r\n'
        .format(edge, k, v) for k, v in parts.items()) + "--{}--\r\n".format(edge)
    req = urllib.request.Request(url, data=body.encode(), headers={
        "User-Agent": UA, "Accept": "text/x-component",
        "Next-Action": action, "Origin": "https://go.mindbodyonline.com",
        "Content-Type": "multipart/form-data; boundary=" + edge})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        rows = flight_rows(resp.read())
    head = json.loads(rows.get("0", "null"))
    ref = head[0] if isinstance(head, list) and head else ""
    raw = json.loads(rows.get(str(ref).lstrip("$@"), "null"))
    if not isinstance(raw, list):
        raise ScheduleError("fetchClasses answered in an unexpected shape")

    def _resolve(v, depth=0):
        m = isinstance(v, str) and re.fullmatch(r"\$([0-9a-f]+)", v)
        if m and m.group(1) in rows and depth < 10:
            text = rows[m.group(1)]
            return _resolve(json.loads(text), depth + 1) \
                if text[:1] in "[{" else text
        if isinstance(v, list):
            return [_resolve(x, depth + 1) for x in v]
        if isinstance(v, dict):
            return {k: _resolve(x, depth + 1) for k, x in v.items()}
        return v
    return [_resolve(c) for c in raw]


def parse_widget_html(page):
    """Extract the raw class list from a branded-web widget page."""
    payload = _payload(page)
    key = '"initialClasses":'
    i = payload.find(key)
    if i < 0:
        raise ScheduleError("initialClasses missing from widget payload")
    decoder = json.JSONDecoder()
    obj, _ = decoder.raw_decode(payload, i + len(key))
    classes = obj.get("classes") if isinstance(obj, dict) else None
    if not isinstance(classes, list):
        raise ScheduleError("initialClasses has unexpected shape")

    # The flight format de-duplicates repeated objects into separate
    # rows ("2f:{...}") and references them as "$2f". Resolve those so
    # e.g. staff entries come back as dicts, not "$2f" strings.
    rows = {}

    def _row(ref_id):
        if ref_id not in rows:
            m = re.search(r'(?:^|\n){}:(?=[\[{{])'.format(re.escape(ref_id)),
                          payload)
            rows[ref_id] = (decoder.raw_decode(payload, m.end())[0]
                            if m else None)
        return rows[ref_id]

    def _resolve(v, depth=0):
        if depth > 10:
            return v
        if isinstance(v, str) and re.fullmatch(r"\$[0-9a-f]+", v):
            target = _row(v[1:])
            return v if target is None else _resolve(target, depth + 1)
        if isinstance(v, list):
            return [_resolve(x, depth + 1) for x in v]
        if isinstance(v, dict):
            return {k: _resolve(x, depth + 1) for k, x in v.items()}
        return v

    return [_resolve(c) for c in classes]


def _clean_text(s):
    s = re.sub(r"<[^>]+>", " ", s or "")
    s = html_lib.unescape(s).replace("\xa0", " ")
    return re.sub(r"\s+", " ", s).strip()


def _utc_to_pacific(s):
    # "2026-10-03T17:00:00.0000000Z" -> aware Pacific datetime
    s = re.sub(r"\.\d+Z$", "Z", s).replace("Z", "+00:00")
    return datetime.fromisoformat(s).astimezone(PACIFIC)


def normalize(raw, label):
    """Turn a raw Mindbody class into the dict shape the rest of the
    pipeline uses (naive Pacific ISO strings, like the old scraper)."""
    start = _utc_to_pacific(raw["startDateTime"])
    end = _utc_to_pacific(raw["endDateTime"])
    staff = [s for s in (raw.get("staff") or []) if isinstance(s, dict)]
    instructor = (staff[0].get("displayLabel") or "").strip() if staff else ""
    name = re.sub(r"\s+", " ", raw.get("name") or "").strip()
    is_club = (instructor.upper() == "CLUB CLASS"
               or name.upper().startswith("CLUB"))
    if instructor.upper() == "CLUB CLASS":
        instructor = ""
    # Friendly name: "Aqua:  Aquacise" -> "Aquacise",
    # "CLUB: Zumba" -> "Zumba Club" (what Carol and Beth call it)
    display = re.sub(r"^aqua\s*:\s*", "", name, flags=re.I)
    club = re.match(r"^club(?:\s*:\s*|\s+)(.+)$", display, flags=re.I)
    if club:
        display = club.group(1).strip()
        if not display.lower().endswith("club"):
            display += " Club"

    def _ts(key):
        v = raw.get(key)
        return _utc_to_pacific(v).replace(tzinfo=None).isoformat() if v else ""

    return {
        "mindbody_id": raw.get("id", ""),
        # The kind of class to Mindbody (every Aquacise session shares
        # one): what "can't be purchased online" applies to
        "service_id": raw.get("classServiceId") or "",
        "source": label,
        "name": name,
        "raw_name": name,
        "display_name": display,
        "instructor": instructor,
        "room": re.sub(r"\s+", " ", raw.get("roomName") or "").strip(),
        "description": _clean_text(raw.get("description")),
        "start_iso": start.replace(tzinfo=None).isoformat(timespec="minutes"),
        "end_iso": end.replace(tzinfo=None).isoformat(timespec="minutes"),
        "date": start.strftime("%Y-%m-%d"),
        "day": start.strftime("%A"),
        "time": start.strftime("%I:%M %p").lstrip("0"),
        "start_hour": start.hour,
        "duration_minutes": int(raw.get("duration") or
                                (end - start).total_seconds() // 60),
        "capacity": int(raw.get("capacity") or 0),
        "registered": int(raw.get("numberRegistered") or 0),
        # Spots left for online sign-up. Not capacity - registered: the
        # gym keeps some for phone sign-ups and registers past capacity
        # (Dec 2026: 36 of 28 registered, 1 online spot left). None if
        # Mindbody doesn't say.
        "online_left": (None if raw.get("availableOnlineBookings") is None
                        else int(raw["availableOnlineBookings"])),
        "cancelled": bool(raw.get("cancelled")),
        "waitlistable": bool(raw.get("waitlistable")),
        "bookable": bool(raw.get("bookable")),
        # None if Mindbody stops sending it: only an explicit False means
        # "book by phone or in studio"
        "bookable_online": (bool(raw["isBookableOnline"])
                            if raw.get("isBookableOnline") is not None
                            else None),
        "booking_opens": _ts("bookingWindowStart"),
        "booking_closes": _ts("bookingWindowEnd"),
        "is_club": is_club,
        "is_aquatics": label == "aquatics" or any(
            w in name.lower() for w in ("aqua", "water", "swim")),
    }


def fetch_schedule(label):
    """Fetch and normalize one schedule (group_fitness or aquatics).

    Returns (classes, (first_date, last_date)) where the date range is
    the span the widget actually covered, so callers only reconcile
    calendar events inside it. Raises ScheduleError when the data looks
    broken.
    """
    widget_id = resolve_widget_id(label)
    log.info("  %s: widget %s", label, widget_id)
    url = WIDGET_URL.format(widget_id)
    page = _get(url)

    def _normalized(raw):
        out = []
        for r in raw:
            try:
                out.append(normalize(r, label))
            except Exception as e:
                log.warning("  Skipping unparseable class %s: %s",
                            r.get("name", "?"), e)
        return out

    classes = _normalized(parse_widget_html(page))
    if len(classes) < MIN_EXPECTED_SESSIONS[label]:
        raise ScheduleError(
            "{}: only {} sessions parsed (expected {}+); widget format "
            "may have changed".format(
                label, len(classes), MIN_EXPECTED_SESSIONS[label]))
    dates = sorted(c["date"] for c in classes)
    # The page may stop short of the day whose sign-ups open next
    gaps.pop(label, None)
    today = datetime.now(PACIFIC).date()
    end = today + timedelta(days=SIGNUP_DAYS_AHEAD)
    seen = max(date.fromisoformat(dates[-1]), today - timedelta(days=1))
    if seen < end:
        try:
            have = {c["mindbody_id"] for c in classes}
            more = _normalized(read_days(url, class_reader(page),
                                         seen + timedelta(days=1), end))
            classes += [c for c in more if c["mindbody_id"] not in have
                        and seen.isoformat() < c["date"] <= end.isoformat()]
            dates = sorted([c["date"] for c in classes] + [end.isoformat()])
        except Exception as e:
            gaps[label] = "{}: {}".format(type(e).__name__, str(e)[:120])
            log.warning("  %s: couldn't read %s to %s (%s)", label,
                        seen + timedelta(days=1), end, gaps[label])
    log.info("  %s: %d sessions, %s to %s", label, len(classes),
             dates[0], dates[-1])
    return classes, (dates[0], dates[-1])


_readers = {}  # label -> (url, class_reader), for the life of the process


def fetch_day(label, day):
    """One day's classes as they are right now, in one small request (the
    8 AM rush asks every few seconds). day: "YYYY-MM-DD"."""
    d = date.fromisoformat(day)
    for fresh in (False, True):
        if fresh or label not in _readers:
            url = WIDGET_URL.format(resolve_widget_id(label))
            _readers[label] = (url, class_reader(_get(url)))
        url, reader = _readers[label]
        try:
            raw = read_days(url, reader, d, d, timeout=10)
            break
        except Exception:
            if fresh:
                raise  # not just a stale token (Mindbody redeployed)
    out = []
    for r in raw:
        try:
            out.append(normalize(r, label))
        except Exception as e:  # one odd class mustn't hide the rest
            log.warning("  Skipping unparseable class %s: %s",
                        r.get("name", "?"), e)
    return [c for c in out if c["date"] == day]


def fetch_all():
    """Fetch every schedule. Returns (classes, coverage, errors) where
    coverage maps label -> (first_date, last_date) for schedules that
    succeeded and errors maps label -> message for those that didn't."""
    classes, coverage, errors = [], {}, {}
    for label in SCHEDULE_PAGES:
        try:
            got, span = fetch_schedule(label)
            classes.extend(got)
            coverage[label] = span
        except Exception as e:
            log.error("  %s schedule failed: %s", label, e)
            errors[label] = str(e)
    return classes, coverage, errors


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s [%(levelname)s] %(message)s")
    cls, cov, err = fetch_all()
    for c in cls:
        print(c["date"], c["time"], c["name"], "|", c["instructor"], "|",
              c["room"], "| cap", c["capacity"], "reg", c["registered"],
              "| club" if c["is_club"] else "",
              "| CANCELLED" if c["cancelled"] else "")
    print(cov, err)
