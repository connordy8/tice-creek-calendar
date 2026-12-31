"""Tests for autobook.py's booking rules. No network, no browser.

    python test_autobook.py           the logic, against a fixed copy of
                                      Connor's rules (so editing
                                      config.yaml never breaks booking)
    python test_autobook.py --config  also check config.yaml still holds
                                      Connor's rules (flags a change)
"""

import json
import os
import sys
import tempfile
import traceback
from datetime import datetime, timedelta
from pathlib import Path

import autobook as ab

# Connor's rules as of Oct 2026 (config.yaml's `autobook` section)
RULES_YAML = """
include_classes: [zumba, ujam, aquacise, "water aerobics", posture,
                  "mat yoga", foreverfit, "functional fitness",
                  "let's stretch", "pilates mat"]
exclude_classes: [cancelled, "introduction to", pickleball, "tai chi"]
autobook:
  enabled: true
  classes:
    - name: zumba
    - name: aquacise
      instructor: bob huff
    - name: ujam
    - name: posture
    - name: mat yoga
  earliest_hour: 11
  book_days_ahead: 1
  max_spots_left: 2
  max_per_day: 2
  buffer_minutes: 15
  min_lead_minutes: 120
  signin_reset: 0
"""
RULES = ab.load_rules(text=RULES_YAML)
NOW = datetime(2026, 10, 19, 9, 0)        # Mon 9 AM
TOMORROW = "2026-10-20"
LATER = "2026-10-23"                      # Fri, 4 days out


def cls(name="Zumba", date=TOMORROW, time="13:00", minutes=50, cap=25,
        reg=10, bookable=True, instructor="Sabrina Monahan", cid=None,
        club=False, cancelled=False, source="group_fitness"):
    start = datetime.fromisoformat("{}T{}".format(date, time))
    end = start + timedelta(minutes=minutes)
    return {
        "mindbody_id": cid or "{}-{}-{}".format(name, date, time),
        "name": name, "instructor": instructor, "source": source,
        "date": date, "day": start.strftime("%A"),
        "time": start.strftime("%I:%M %p").lstrip("0"),
        "start_iso": start.isoformat(timespec="minutes"),
        "end_iso": end.isoformat(timespec="minutes"),
        "capacity": cap, "registered": reg, "bookable": bookable,
        "cancelled": cancelled, "is_club": club,
    }


def state(**bookings):
    return {"bookings": dict(bookings), "problems": {}, "phone_only": {},
            "signin_pause": {}}


def booked(c, result="booked", ctype=None):
    return {"date": c["date"], "type": ctype or ab.class_type(c, RULES),
            "name": c["name"], "time": c["time"], "start": c["start_iso"],
            "end": c["end_iso"], "result": result, "at": NOW.isoformat()}


def event(date, start, end, summary="Dentist", end_date=None):
    return {"start": datetime.fromisoformat("{}T{}".format(date, start)),
            "end": datetime.fromisoformat("{}T{}".format(end_date or date,
                                                         end)),
            "summary": summary, "all_day": False}


def ids(targets):
    return [t[0]["mindbody_id"] for t in targets]


def plan(classes, st=None, events=(), now=NOW, **kw):  # noqa
    return ab.plan(classes, RULES, now, st or state(), list(events), **kw)


# --- config ------------------------------------------------------------

def config_matches_connors_rules():
    """Run with --config: has config.yaml drifted from Connor's rules?"""
    live = ab.load_rules()
    for k in ("earliest_hour", "book_days_ahead", "max_spots_left",
              "max_per_day", "buffer_minutes", "min_lead_minutes"):
        assert live[k] == RULES[k], (k, live[k], RULES[k])
    assert live["classes"] == RULES["classes"], live["classes"]
    assert live.get("enabled", True) is True


def test_live_config_is_valid():
    ab.load_rules()  # raises ValueError if malformed


def test_bad_config_is_rejected():
    for bad in ["max_per_day: two", "earliest_hour: 25", "enabled: maybe",
                "max_spots_left: -1"]:
        text = RULES_YAML.replace("  max_per_day: 2", "  " + bad) \
            if "max_per_day" in bad else RULES_YAML.replace(
                "  signin_reset: 0", "  signin_reset: 0\n  " + bad)
        try:
            ab.load_rules(text=text)
        except ValueError:
            continue
        raise AssertionError("accepted " + bad)


def test_fixture_matches_connors_rules():
    names = [r["name"] for r in RULES["classes"]]
    assert names == ["zumba", "aquacise", "ujam", "posture", "mat yoga"]
    assert RULES["classes"][1]["instructor"] == "bob huff"
    assert RULES["earliest_hour"] == 11
    assert RULES["book_days_ahead"] == 1
    assert RULES["max_spots_left"] == 2
    assert RULES["max_per_day"] == 2


# --- which classes count ------------------------------------------------

def test_class_types():
    t = lambda **kw: ab.class_type(cls(**kw), RULES)
    assert t(name="Zumba") == "zumba"
    assert t(name="UJAM and Stretch") == "ujam"
    assert t(name="Aqua:  Aquacise", instructor="BOB HUFF") == "aquacise"
    assert t(name="Aqua: Aquacise", instructor="") is None
    assert t(name="Aqua: Aquacise", instructor="Cathy Steen") is None
    assert t(name="Aqua: Aquacise", instructor="Bobbie Ray") is None
    assert t(name="Aqua: Aquacise", instructor="Bob Martinez") is None
    assert t(name="Aqua: Aquacise", instructor="Bob  Huff") == "aquacise"
    assert t(name="Posture, Balance, Core and Strength") == "posture"
    assert t(name="Mat Yoga") == "mat yoga"
    assert t(name="Pilates Mat") is None
    assert t(name="Balance, Strength and Stretch") is None
    assert t(name="CLUB: Zumba", club=True) is None
    assert t(name="Zumba", cancelled=True) is None
    assert t(name="Tai Chi") is None


# --- when a class is due -------------------------------------------------

def test_blank_book_button_is_the_book_button():
    # Tice Creek's aquatics schedule has a blank book-button label
    booker = ab.Booker()
    booker._book_label = ""
    assert booker._row_state("") == "book"
    assert booker._row_state("Full") == "unavailable"
    booker._book_label = "Sign Up"
    assert booker._row_state("Sign Up") == "book"
    # a blank button isn't Sign Up here: _read_row asks the schedule data
    assert booker._row_state("") is None


SCHEDULE_HTML = """<body>
<div><h1>Monday, Dec 14</h1></div>
<div class="MuiGrid-container"><h6>10:00 AM</h6>
  <h6>Aqua: Deep Water Aerobics</h6><button>Sally Gearhart</button></div>
<div class="MuiGrid-container"><h6>11:30 AM</h6><h6>Aqua: Aquacise</h6>
  <button>BOB HUFF</button><button class="MuiButton-contained"></button>
</div>
<div><h2>Wednesday, Dec 16</h2></div>
<div class="MuiGrid-container"><h6>11:30 AM</h6><h6>Aqua: Aquacise</h6>
  Cancelled</div>
<div class="MuiGrid-container"><h6>11:30 AM</h6><h6>Aqua: Aquacise</h6>
  <button>BOB HUFF</button> Full</div>
<div><h2>Friday, Dec 18</h2></div>
<div class="MuiGrid-container"><h6>11:30 AM</h6><h6>Aqua: Aquacise</h6>
  <button>BOB HUFF</button> Full</div>
<div class="MuiGrid-container"><h6>11:30 AM</h6><h6>Aqua: Aquacise</h6>
  <button>BOB HUFF</button> Full</div>
</body>"""


def test_class_row_stays_on_its_day():
    # Dec 2026: the aquatics schedule lists the following days below the
    # selected one, and the same 11:30 Aquacise on later days made the
    # bot find 3 rows and give up at the 8 AM opening.
    try:
        import playwright  # noqa: F401
    except ImportError:
        return  # no browser here (CI runs the rule tests before installing it)
    try:
        booker = ab.Booker().__enter__()
    except Exception:
        return  # browser not installed
    try:
        booker.page.set_content(SCHEDULE_HTML)

        def row(date):
            return booker._class_row(cls("Aqua: Aquacise", date=date,
                                         time="11:30", instructor="BOB HUFF"))

        mon = row("2026-12-14")
        assert mon.count() == 1
        assert mon.locator("button.MuiButton-contained").count() == 1
        booker._book_label = ""  # the aquatics schedule's blank Sign Up
        assert booker._row_state(booker._row_button(mon)) == "book"
        # Two on Wednesday: the cancelled one has no instructor
        wed = row("2026-12-16")
        assert wed.count() == 1 and "Full" in wed.inner_text()
        # A full pool row's only button is the instructor's name: it
        # reads as full, not as an error (the 8 AM race, Dec 2026)
        assert booker._row_button(wed) is None
        assert booker._row_state(None, wed.inner_text()) == "unavailable"
        for date, why in [("2026-12-18", "found 2"),        # same day twice
                          ("2026-12-15", "heading, found 0")]:  # not listed
            try:
                row(date)
                assert False, date
            except ab.BookingError as e:
                assert why in str(e), str(e)
    finally:
        booker.__exit__(None, None, None)


def test_day_before_is_due():
    assert plan([cls(date=TOMORROW, reg=3)])


def test_far_ahead_not_due_until_nearly_full():
    assert not plan([cls(date=LATER, reg=22)])          # 3 left
    assert plan([cls(date=LATER, reg=23)])              # 2 left
    assert plan([cls(date=LATER, reg=24)])              # 1 left


def test_never_before_11am():
    assert not plan([cls(time="10:59", reg=24)])
    assert not plan([cls(time="10:00", date=TOMORROW)])
    assert plan([cls(time="11:00")])


def test_full_waitlist_and_overbooked_classes_skipped():
    assert not plan([cls(reg=25)])                       # full
    assert not plan([cls(reg=30, bookable=False)])       # waitlist only
    assert not plan([cls(reg=10, bookable=False)])       # not open yet
    assert not plan([cls(cap=0, reg=0)])                 # drop-in
    assert not plan([cls(cap=17, reg=24, bookable=True)])  # bogus count


def test_online_spots_come_from_mindbody():
    # Real numbers, Dec 21 2026: 36 of 28 registered, 1 online spot left
    bob = dict(cls("Aqua:  Aquacise", date=LATER, instructor="BOB HUFF",
                   cap=28, reg=36, cid="bob"), online_left=1)
    assert ids(plan([bob])) == ["bob"]
    assert plan([bob])[0][2] == "1 left"
    # 22 of 25 registered but 5 online spots left: not nearly full
    z = dict(cls(date=LATER, cap=25, reg=22), online_left=5)
    assert not plan([z])
    # Spots only by phone: nothing to book online
    assert not plan([dict(cls(cap=25, reg=10), online_left=0)])
    # Mindbody doesn't say: fall back on capacity - registered
    assert ab.spots_left(dict(cls(cap=25, reg=22), online_left=None)) == 3


def _sunday(**kw):
    """Classes a week out: Zumba is easy to get the day before."""
    d = "2026-10-25"
    return [dict(cls("Zumba", date=d, time="17:30", reg=5, cid="z"), **kw),
            cls("UJAM and Stretch", date=d, time="15:30", cap=25, reg=24,
                cid="u"),
            cls("Mat Yoga", date=d, time="14:00", cap=17, reg=16, cid="m")]


def test_early_bookings_leave_room_for_higher_ranked_classes():
    z, u, m = _sunday()
    # Two a day: UJAM may go early (Zumba still fits); Mat Yoga may not
    assert ids(plan([z, u, m])) == ["u"]
    assert ids(plan([z, m])) == ["m"]
    taken = state(u=booked(u))
    assert ids(plan([z, u, m], taken)) == []      # the last place is Zumba's
    # Zumba can't be had online any more: its place is free
    for gone in (dict(bookable=False, registered=25), dict(cancelled=True),
                 dict(start_iso="2026-10-25T10:00")):
        z2 = _sunday(**gone)[0]
        assert ids(plan([z2, u, m], taken)) == ["m"], gone
    # ...nor when it clashes with her own plans
    ev = [event("2026-10-25", "17:00", "19:00", "Dinner")]
    assert ids(plan([z, u, m], taken, ev)) == ["m"]
    # A lower-ranked class that would clash with it waits
    clash = cls("UJAM and Stretch", date="2026-10-25", time="17:00", cap=25,
                reg=24, cid="c")
    assert ids(plan([z, clash])) == []
    # The day before, everything's due at once: ranking decides as before
    eve = datetime(2026, 10, 24, 9, 0)
    assert ids(plan([z, u, m], now=eve)) == ["z", "u"]


def test_next_weeks_classes_are_parsed():
    import tice_schedule as ts
    text = "<div>a\n9:[\"not a row\"]</div>\u2019"
    n = len(text.encode())
    body = ('0:["$@1",["build",null]]\n2:T{:x},{}1:[{{"id":"c1","name":'
            '"UJAM","description":"$2","staff":"$3"}}]\n'
            '3:[{{"displayLabel":"Tracy"}}]\n').format(n, text).encode()
    rows = ts.flight_rows(body)
    assert rows["2"] == text and sorted(rows) == ["0", "1", "2", "3"]
    token = "x" * 60
    page = json.dumps('5:["$","x",null,{"fetchClasses":"$h24"}]\n'
                      '24:{"id":"act","bound":"$@25"}\n25:["$@68"]\n'
                      '68:"' + token + '"\n')[1:-1]
    assert ts.class_reader('<script>self.__next_f.push([1,"' + page +
                           '"])</script>') == ("act", token)


def test_too_soon_not_booked():
    now = datetime(2026, 10, 20, 11, 30)
    assert not plan([cls(date=TOMORROW, time="13:00")], now=now)  # 90 min
    assert plan([cls(date=TOMORROW, time="13:30")], now=now)      # 2 h


def test_same_day_catch_up_allowed():
    now = datetime(2026, 10, 20, 7, 0)
    assert plan([cls(date="2026-10-20", time="13:00")], now=now)


# --- one per class per day, latest wins -----------------------------------

def test_latest_of_same_class_wins():
    a = cls(time="11:00", cid="a")
    b = cls(time="17:30", cid="b")
    c = cls(time="13:00", cid="c")
    assert ids(plan([a, b, c])) == ["b"]


def test_one_per_class_per_day():
    a = cls(time="11:00", cid="a")
    b = cls(time="17:30", cid="b")
    assert ids(plan([a, b], state(b=booked(b)))) == []


def test_latest_that_fits_when_latest_clashes():
    a = cls(time="11:00", cid="a")
    b = cls(time="17:30", cid="b")
    ev = [event(TOMORROW, "17:00", "19:00", "Dinner")]
    assert ids(plan([a, b], events=ev)) == ["a"]


# --- two a day, priority, no overlaps -----------------------------------

def test_max_two_a_day_by_priority():
    z = cls("Zumba", time="17:30", cid="z")
    m = cls("Mat Yoga", time="14:00", cid="m", cap=17, reg=5)
    u = cls("UJAM and Stretch", time="13:00", cid="u", cap=30, reg=5)
    assert sorted(ids(plan([m, u, z]))) == ["u", "z"]


def test_beths_own_classes_count_toward_two():
    z = cls("Zumba", time="17:30", cid="z")
    u = cls("UJAM and Stretch", time="11:00", cid="u", cap=30, reg=5)
    ev = [event(TOMORROW, "13:00", "13:50", " Aqua: Aquacise"),
          event(TOMORROW, "15:00", "15:50", "Mat Yoga")]
    assert ids(plan([z, u], events=ev)) == []
    ev = ev[:1]
    assert ids(plan([z, u], events=ev)) == ["z"]


def test_her_own_zumba_blocks_ours():
    z = cls("Zumba", time="17:30", cid="z")
    ev = [event(TOMORROW, "11:00", "11:50", "Zumba")]
    assert ids(plan([z], events=ev)) == []


def test_mindbody_app_copy_of_our_booking_not_double_counted():
    z = cls("Zumba", time="13:00", cid="z")
    u = cls("UJAM and Stretch", time="17:00", cid="u", cap=30, reg=5)
    st = state(z=booked(z))
    ev = [event(TOMORROW, "13:00", "13:50", "Zumba")]   # app's copy
    assert ids(plan([z, u], st, ev)) == ["u"]


def test_no_overlap_with_buffer():
    z = cls("Zumba", time="13:00", minutes=50, cid="z")      # 1:00-1:50
    u = cls("UJAM and Stretch", time="14:00", cid="u", cap=30, reg=5)
    m = cls("Mat Yoga", time="14:05", cid="m", cap=17, reg=5)
    # UJAM at 2:00 is only 10 min after Zumba ends: too tight
    assert ids(plan([z, u])) == ["z"]
    assert ids(plan([z, cls("UJAM and Stretch", time="14:05", cid="u2",
                            cap=30, reg=5)])) == ["z", "u2"]
    assert "m" in ids(plan([z, m]))


def test_appointment_blocks_class():
    z = cls("Zumba", time="13:00", cid="z")
    assert ids(plan([z], events=[event(TOMORROW, "12:00", "13:00")])) == []
    assert ids(plan([z], events=[event(TOMORROW, "10:00", "12:50")])) == []
    assert ids(plan([z], events=[event(TOMORROW, "10:00", "12:45")])) == ["z"]


def test_aquacise_only_with_bob():
    bob = cls("Aqua: Aquacise", instructor="BOB HUFF", time="11:30",
              cid="bob", cap=28, reg=5, source="aquatics")
    other = cls("Aqua: Aquacise", instructor="", time="11:30",
                date="2026-10-21", cid="x", cap=28, reg=27,
                source="aquatics")
    assert ids(plan([bob, other])) == ["bob"]


def test_days_are_independent():
    a = cls(date=TOMORROW, cid="a")
    b = cls(date=LATER, reg=24, cid="b")
    assert ids(plan([a, b])) == ["a", "b"]


# --- attempts -------------------------------------------------------------

def test_failed_attempt_counts_and_is_not_retried():
    a = cls(time="11:00", cid="a")
    b = cls(time="17:30", cid="b")
    st = state(b=booked(b, "failed"))
    assert ids(plan([a, b], st)) == []


def test_failed_attempts_count_toward_two():
    z = cls("Zumba", time="17:30", cid="z")
    u = cls("UJAM and Stretch", time="11:00", cid="u", cap=30, reg=5)
    m = cls("Mat Yoga", time="14:00", cid="m", cap=17, reg=5)
    st = state(z=booked(z, "failed"), u=booked(u, "booked"))
    assert ids(plan([z, u, m], st)) == []


def test_unavailable_retried_after_an_hour():
    z = cls(cid="z")
    rec = booked(z, "unavailable")
    rec["at"] = (NOW - timedelta(minutes=30)).isoformat()
    assert ids(plan([z], state(z=rec))) == []
    rec["at"] = (NOW - timedelta(minutes=61)).isoformat()
    assert ids(plan([z], state(z=rec))) == ["z"]


def test_booked_by_beth_counts():
    z = cls("Zumba", time="17:30", cid="z")
    u = cls("UJAM and Stretch", time="11:00", cid="u", cap=30, reg=5)
    m = cls("Mat Yoga", time="14:00", cid="m", cap=17, reg=5)
    st = state(z=booked(z, "booked-by-beth"), u=booked(u, "booked"))
    assert ids(plan([z, u, m], st)) == []


# --- rehearsal (dry run) ---------------------------------------------------

def test_rehearsal_target_must_follow_the_rules():
    far = cls(date=LATER, reg=5, cid="far")
    early = cls(date=TOMORROW, time="10:00", reg=5, cid="early")
    other = cls("Pilates Mat", cid="other")
    assert ids(plan([far], only_id="far")) == ["far"]
    assert ids(plan([early], only_id="early")) == []
    assert ids(plan([other], only_id="other")) == []
    busy = state(x=booked(cls(time="17:30", cid="x")))
    assert ids(plan([far, cls(date=LATER, time="12:00", reg=5, cid="y")],
                    busy, only_id="far")) == ["far"]
    z = cls(time="13:00", cid="z")
    assert ids(plan([z], events=[event(TOMORROW, "12:30", "14:00")],
                    only_id="z")) == []


def test_cart_verdicts():
    v = ab.cart_verdict
    ok_buttons = ["Edit your booking", "Confirm booking"]
    # a plain free booking: press Confirm booking
    assert v("Your Bookings Zumba Subtotal $0.00 Total due today $0.00",
             ok_buttons) == ("confirm", "Confirm booking")
    assert v("Zumba", ["Confirm booking · $0.00"]) == \
        ("confirm", "Confirm booking · $0.00")
    # cancellation-policy fees aren't a price for booking
    policy = ("Cancellation policy Zumba Free cancellations up to 12 hours "
              "before your booking. Late cancellations will be charged "
              "$5.00. No-shows will be charged $10.00. By confirming, you "
              "agree to the full Cancellation Policy.")
    assert v(policy, ok_buttons) == ("confirm", "Confirm booking")
    # anything that costs money stops it
    assert v("Zumba drop-in $15.00", ok_buttons)[0] == "stop"
    assert v("Zumba", ["Confirm booking · $15.00"])[0] == "stop"
    assert v("Total due today $12.00 " + policy, ok_buttons)[0] == "stop"
    assert v("Zumba", ["Confirm purchase"])[0] == "stop"
    # things the bot won't do
    for text in ["Liability Waiver Type your full name to confirm",
                 "Select a booking option",
                 "A membership is required to book this class.",
                 "This booking requires payment. Please contact us to book.",
                 "You've been added to the waitlist!"]:
        assert v(text, ok_buttons)[0] == "stop", text
    # outcomes
    assert v("You're booked! A confirmation has been sent to your email.",
             []) == ("booked", "")
    assert v("You are already booked for this class.",
             ok_buttons) == ("already", "")
    assert v("Loading", []) == ("wait", "")
    # waitlist / request buttons never count as confirm
    assert v("Zumba", ["Confirm and join waitlist"])[0] == "stop"
    assert v("Zumba", ["Request booking"])[0] == "stop"
    # an unreadable page never confirms
    assert v("", ok_buttons) == ("wait", "")
    # passing errors are retried, not given up on
    assert v("An error occurred and this booking cannot be made.",
             ok_buttons)[0] == "retry"
    assert v("Your session has expired", ok_buttons)[0] == "lapsed"
    # Someone else got it: definitely not booked, whatever was pressed
    assert v("This time is no longer available. Choose another time.",
             ok_buttons)[0] == "lost"
    assert v("Unable to determine pricing for the selected service.",
             ok_buttons)[0] == "phone"
    assert v("We're sorry, your booking failed.", ok_buttons)[0] == "retry"
    # "can no longer be booked" may mean she has it
    assert v("This can no longer be booked. You may already be booked for "
             "it, or it may no longer be available.", ok_buttons)[0] == \
        "maybe"
    # pay-later carts and family-account steps stop
    assert v("Zumba Pricing will be determined at time of service",
             ok_buttons)[0] == "stop"
    assert v("Who are you booking for? Beth Already booked Bob",
             ok_buttons)[0] == "stop"
    # another attendee's "Already booked" isn't her
    assert v("Already booked", ok_buttons) == ("confirm", "Confirm booking")
    assert v("This attendee is already booked for this class.",
             ok_buttons) == ("confirm", "Confirm booking")


def test_retry_caps():
    z = cls(cid="z")
    rec = dict(booked(z, "unavailable"), attempts=3)
    rec["at"] = (NOW - timedelta(minutes=61)).isoformat()
    assert ids(plan([z], state(z=rec))) == ["z"]
    rec["attempts"] = 4
    assert ids(plan([z], state(z=rec))) == []
    assert ids(plan([z], state(z=booked(z, "blocked")))) == []


def test_blocked_class_doesnt_use_the_days_slots():
    z = cls("Zumba", time="17:30", cid="z")
    u = cls("UJAM and Stretch", time="13:00", cid="u", cap=30, reg=5)
    st = state(z=booked(z, "blocked"))
    assert ids(plan([z, u], st)) == ["u"]


def test_watch_window():
    w = ab.watching_now
    assert not w(datetime(2026, 10, 20, 2, 59))
    assert w(datetime(2026, 10, 20, 3, 0))
    assert w(datetime(2026, 10, 20, 8, 39))
    assert not w(datetime(2026, 10, 20, 8, 40))
    assert not w(datetime(2026, 10, 20, 13, 0))


def test_watch_health_notes_a_problem_only_after_days_without_a_watch():
    st = state()
    st["last_watch"] = ""
    ab.check_watch_health(st, datetime(2026, 10, 20, 12, 0))
    assert st["last_watch"] == "2026-10-20" and not st["problems"]
    ab.check_watch_health(st, datetime(2026, 10, 22, 12, 0))
    assert "watch-missed" not in st["problems"]
    ab.check_watch_health(st, datetime(2026, 10, 23, 8, 39))
    assert "watch-missed" not in st["problems"]
    ab.check_watch_health(st, datetime(2026, 10, 23, 12, 0))
    assert "watch-missed" in ab.open_problems(st)     # 3 mornings


def test_one_missed_morning_is_noted_for_a_week_without_an_email():
    from problems import to_email
    st = state()
    st["last_watch"] = "2026-12-27"
    ab.check_watch_health(st, datetime(2026, 12, 28, 8, 30))
    assert not st["problems"]                         # not over yet
    noon = datetime(2026, 12, 28, 12, 47)
    ab.check_watch_health(st, noon)
    key = "missed-morning:2026-12-28"
    assert list(st["problems"]) == [key]
    assert "Mon Jan 4" in st["problems"][key]["message"]
    ab.check_watch_health(st, noon + timedelta(hours=1))
    assert st["problems"][key]["count"] == 1          # noted once
    assert to_email(st, noon + timedelta(days=2)) == []
    # it stays listed until the classes it was about are over
    ab.settle(st, datetime(2027, 1, 4, 12, 0))
    assert key in ab.open_problems(st)
    ab.settle(st, datetime(2027, 1, 5, 12, 0))
    assert not ab.open_problems(st)
    # days when nothing ran at all are noted by the next run
    st = state()
    st["last_watch"] = "2026-12-27"
    ab.note_missed_mornings(st, datetime(2026, 12, 30, 3, 5))
    assert sorted(st["problems"]) == ["missed-morning:2026-12-28",
                                      "missed-morning:2026-12-29"]
    # switched off (or never started): nothing was missed, and no email
    st = state()
    st["last_watch"] = ""
    ab.note_missed_mornings(st, noon)
    assert not st["problems"]
    for days in (3, 4, 10):
        st = state()
        st["last_watch"] = st["last_run"] = (
            noon - timedelta(days=days)).date().isoformat()
        ab.note_missed_mornings(st, noon)
        ab.check_watch_health(st, noon)
        assert not st["problems"] and st["last_watch"] == "2026-12-28", days


def test_a_watch_that_starts_after_8_isnt_that_mornings_watch():
    saved = ab._now, ab.watching_now
    try:
        for hm, counts in [((3, 5), True), ((7, 59), True), ((8, 0), False),
                           ((8, 35), False)]:
            now = datetime(2026, 12, 28, *hm)
            ab._now, ab.watching_now = lambda: now, lambda n: False
            st = state()
            st["last_watch"], st["last_run"] = "2026-12-27", "2026-12-27"
            ab.watch(None, st, RULES)
            assert (st["last_watch"] == "2026-12-28") == counts, hm
            ab.check_watch_health(st, datetime(2026, 12, 28, 12, 0))
            assert bool(ab.open_problems(st)) == (not counts), hm
    finally:
        ab._now, ab.watching_now = saved


def test_merge_states_keeps_both_runs_records():
    a = cls(cid="a")
    b = cls(cid="b", time="17:00")
    ours = state(a=booked(a))
    ours["problems"] = {"k": {"last": "2026-10-19T08:00", "count": 2},
                        "r": {"last": "2026-10-19T05:00",
                              "resolved": "2026-10-19T09:00"}}
    ours["phone_only"] = {"svc": {"status": "online",
                                  "checked": "2026-10-19T08:00"}}
    theirs = state(b=booked(b, "failed"), a=booked(a, "unavailable"))
    theirs["problems"] = {"k": {"last": "2026-10-19T07:00", "count": 1},
                          "j": {"last": "2026-10-19T06:00", "count": 1},
                          "r": {"last": "2026-10-19T08:30", "count": 3}}
    theirs["phone_only"] = {"svc": {"status": "phone-only",
                                    "checked": "2026-10-12T08:00"}}
    m = ab.merge_states(ours, theirs)
    assert m["bookings"]["a"]["result"] == "booked"
    assert m["bookings"]["b"]["result"] == "failed"
    assert m["problems"]["k"]["count"] == 2 and "j" in m["problems"]
    # a resolution newer than the other copy's last sighting wins
    assert m["problems"]["r"].get("resolved")
    assert m["phone_only"]["svc"]["status"] == "online"
    ours["last_watch"], theirs["last_watch"] = "2026-10-19", "2026-10-18"
    assert ab.merge_states(ours, theirs)["last_watch"] == "2026-10-19"
    # a final "blocked" beats an older retryable record; more attempts win
    c = cls(cid="c")
    m = ab.merge_states(state(c=dict(booked(c, "blocked"), attempts=3)),
                        state(c=dict(booked(c, "error"), attempts=2)))
    assert m["bookings"]["c"]["result"] == "blocked"
    m = ab.merge_states(state(c=dict(booked(c, "error"), attempts=3)),
                        state(c=dict(booked(c, "error"), attempts=1)))
    assert m["bookings"]["c"]["attempts"] == 3
    # of those that may be tried again, the latest try counts
    old = dict(booked(c, "phone-only"), attempts=1, at="2026-10-12T08:00")
    new = dict(booked(c, "error"), attempts=2, at="2026-10-19T08:00")
    for ours, theirs in [(old, new), (new, old)]:
        assert ab.merge_states(state(c=ours), state(c=theirs))[
            "bookings"]["c"]["result"] == "error"


# --- state + sign-in pause -------------------------------------------------

def test_state_roundtrip_and_pruning():
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "s.json"
        st = state(old=dict(booked(cls(date="2026-09-01")), result="booked"),
                   new=booked(cls(cid="new")))
        st["problems"] = {
            "x": {"last": (NOW - timedelta(days=20)).isoformat()},
            "y": {"last": NOW.isoformat()},
            "z": {"last": (NOW - timedelta(days=20)).isoformat(),
                  "resolved": (NOW - timedelta(days=1)).isoformat()}}
        ab.save_state(st, p, now=NOW)
        back = ab.load_state(p)
        assert set(back["bookings"]) == {"new"}
        assert set(back["problems"]) == {"y", "z"}
        assert ab.booked_class_ids(p) == {"new"}
        # the old email throttle goes away on load
        p.write_text(json.dumps({"bookings": {}, "alerts": {"a": "x"}}))
        assert "alerts" not in ab.load_state(p)


def test_signin_pause_lifts_when_password_changes():
    env = dict(os.environ)
    try:
        os.environ.update(MINDBODY_EMAIL="a@b.c", MINDBODY_PASSWORD="old",
                          GOOGLE_SERVICE_ACCOUNT_KEY="k")
        st = state()
        ab.pause_signin(st, ab.SignInError("wrong", "rejected"), NOW)
        assert ab.signin_paused(st, NOW + timedelta(days=30))
        assert "old" not in json.dumps(st)
        os.environ["MINDBODY_PASSWORD"] = "new"
        assert not ab.signin_paused(st, NOW)
        os.environ["MINDBODY_PASSWORD"] = "old"
        ab.pause_signin(st, ab.SignInError("code", "otp"), NOW)
        assert ab.signin_paused(st, NOW + timedelta(hours=23))
        assert not ab.signin_paused(st, NOW + timedelta(hours=25))
    finally:
        os.environ.clear()
        os.environ.update(env)


def test_mask_keeps_only_mindbody_words():
    env = dict(os.environ)
    try:
        os.environ["MINDBODY_EMAIL"] = "jdoeson@example.com"
        os.environ["MINDBODY_PASSWORD"] = "hunter2!"
        out = ab._mask("Welcome back, Jane Doeson | jdoeson@example.com | "
                       "Confirm booking | Your Bookings | pw hunter2!")
        assert "Jane" not in out and "Doeson" not in out
        assert "jdoeson" not in out and "hunter2" not in out
        assert "Confirm booking" in out and "Your Bookings" in out
    finally:
        os.environ.clear()
        os.environ.update(env)


def test_maybe_booked_counts_and_isnt_retried_or_claimed():
    late = cls(time="17:30", cid="late")
    early = cls(time="13:00", cid="early")
    st = state(late=booked(late, "maybe-booked"))
    assert ids(plan([late, early], st)) == []
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "s.json"
        st["bookings"]["early"] = booked(early, "booked-by-beth")
        ab.save_state(st, p, now=NOW)
        assert ab.booked_class_ids(p) == set()


def test_signin_pause_backs_off_and_resets():
    env = dict(os.environ)
    try:
        os.environ.update(MINDBODY_EMAIL="a@b.c", MINDBODY_PASSWORD="pw",
                          GOOGLE_SERVICE_ACCOUNT_KEY="k")
        st = state()
        otp = ab.SignInError("code", "otp")
        ab.pause_signin(st, otp, NOW)
        assert ab.signin_paused(st, NOW + timedelta(hours=23))
        assert not ab.signin_paused(st, NOW + timedelta(hours=25))
        later = NOW + timedelta(hours=25)
        ab.pause_signin(st, otp, later)                 # 2nd: 72 h
        assert ab.signin_paused(st, later + timedelta(hours=71))
        assert not ab.signin_paused(st, later + timedelta(hours=73))
        ab.pause_signin(st, otp, later + timedelta(hours=73))   # 3rd: stays
        assert ab.signin_paused(st, later + timedelta(days=60))
        # the config knob lifts it without changing the password
        assert not ab.signin_paused(st, later + timedelta(days=60), reset=1)
        # lockouts are timed, not "wrong password"
        st = state()
        ab.pause_signin(st, ab.SignInError("too many", "locked"), NOW)
        assert not ab.signin_paused(st, NOW + timedelta(hours=25))
        assert ab.LOCKED_RE.search("Too many failed attempts.")
        assert not ab.REJECTED_RE.search("Too many failed attempts.")
    finally:
        os.environ.clear()
        os.environ.update(env)


def test_signin_messages_are_recognised():
    rejected = ["Incorrect email or password. Try again or send a code "
                "instead.", "Please check your email and password",
                "Incorrect password for the Mindbody account linked to "
                "a@b.c. To access your account, reset your password."]
    for t in rejected:
        assert ab.REJECTED_RE.search(t) and not ab.LOCKED_RE.search(t), t
    locked = "Too many attempts, account is locked. Reset your password "
    assert ab.LOCKED_RE.search(locked)
    assert ab.SIGNIN_ERROR_RE.search("Sorry something went wrong please "
                                     "try again later")


def test_gcal_listing_shows_booked():
    try:
        import gcal_sync
    except ImportError:
        return  # google libs not installed locally
    tag, line = gcal_sync.class_status(dict(cls(), autobooked=True), NOW)
    assert "booked" in tag and line == "Enrolled"
    tag, line = gcal_sync.class_status(cls(), NOW)
    assert "sign up" in tag and line == "Not enrolled"
    for full in [cls(reg=25, bookable=False),
                 dict(cls(reg=30, bookable=False), waitlistable=True)]:
        tag, line = gcal_sync.class_status(full, NOW)
        assert tag == gcal_sync.FULL_ONLINE and line == "Not enrolled"
        # Nothing about a full class may read as a booking
        assert "FULL" in tag and "confirm" not in tag.lower()

    # A class the bot will try for the day before says so, so Beth
    # doesn't sign up for it days early herself
    later = gcal_sync.AUTOBOOK_LATER
    not_open = dict(cls("Aqua:  Aquacise", date=LATER, instructor="Bob Huff",
                        bookable=False), booking_opens="2026-10-20T08:00")
    for c in [cls(date=LATER), not_open]:
        assert gcal_sync.class_status(c, NOW, RULES)[1] == later, c["name"]
    # ...but not when it's already full online: the bot never waitlists,
    # so calling is her way in
    tag, line = gcal_sync.class_status(
        cls("UJAM and Stretch", date=LATER, reg=35, bookable=False),
        NOW, RULES)
    assert tag == gcal_sync.FULL_ONLINE and line == "Not enrolled"
    _, body = gcal_sync.build_class_event(cls(date=LATER), {}, NOW, RULES)
    assert body["description"].splitlines()[1] == later
    # Everything else is just "Not enrolled"
    for c, rules in [
            (cls("Aquacise", date=LATER, instructor="Ann Lee"), RULES),
            (cls(date=LATER, time="10:30"), RULES),        # before 11 AM
            (cls("Let's Stretch", date=LATER), RULES),     # not auto-booked
            (cls(), RULES),                     # tomorrow: the bot's had
                                                # its go, or will soon
            (cls(date=LATER), dict(RULES, enabled=False)),
            (cls(date=LATER), None)]:                       # rules unreadable
        assert gcal_sync.class_status(c, NOW, rules)[1] == "Not enrolled", \
            (c["name"], c["date"], c["time"])
    club = cls("CLUB: Zumba", date=LATER, cap=0, club=True)
    assert gcal_sync.class_status(club, NOW, RULES)[1] == \
        "Drop-in, no sign-up needed"


# --- Dec 2026: phone-only classes, full rows, checks, no emails --------

AQUACISE_REFUSAL = ("We're sorry, the business does not allow this service "
                    "to be purchased online. Please call to schedule.")


def test_phone_only_message_is_recognised():
    # Mindbody's words on Dec 9 2026, after Sign Up on an Aquacise class
    assert ab.PHONE_ONLY_RE.search(AQUACISE_REFUSAL)
    assert ab.cart_verdict("Your Bookings " + AQUACISE_REFUSAL,
                           ["Confirm booking"])[0] == "phone"
    for text in ["Zumba Subtotal $0.00 Total due today $0.00",
                 "Questions? Call the front desk."]:
        assert not ab.PHONE_ONLY_RE.search(text), text


def test_row_states():
    booker = ab.Booker()
    st = booker._row_state
    # Full rows have no filled button, just "Full" at the end (Dec 2026)
    assert st(None, "11:30 AM Aqua: Aquacise BOB HUFF Show Details Full") \
        == "unavailable"
    assert st(None, "1:00 PM Zumba Sabrina Monahan\nFull") == "unavailable"
    assert st(None, "11:30 AM Aqua: Aquacise BOB HUFF Show Details") is None
    assert st("Join waitlist") == "unavailable"
    assert st("Opens Dec 16") == "unavailable"
    assert st("Members only until Dec 16") == "unavailable"
    assert st("Call to book") == "call-to-book"
    assert st("Book by phone or in studio") == "call-to-book"
    assert st("Already booked") == "already"
    assert st("Something new") is None


class _Row:
    def __init__(self, text):
        self.text = text

    def inner_text(self, timeout=None):
        return self.text


def test_unknown_row_is_checked_against_the_schedule():
    booker = ab.Booker()
    c = cls()
    real_button, real_fresh = ab.Booker._row_button, ab.fresh_class
    ab.Booker._row_button = staticmethod(lambda row: None)
    try:
        row = _Row("1:00 PM Zumba Sabrina Monahan Show Details")
        # it filled up between reading the schedule and opening the page
        ab.fresh_class = lambda x: dict(x, registered=x["capacity"])
        assert booker._read_row(row, c) == "unavailable"
        ab.fresh_class = lambda x: None  # gone from the schedule
        assert booker._read_row(row, c) == "unavailable"
        # still open by the data: the page has changed, which is a problem
        ab.fresh_class = lambda x: x
        try:
            booker._read_row(row, c)
            assert False, "an open class with no Sign Up must not pass"
        except ab.BookingError as e:
            assert "15 spots" in str(e), str(e)
    finally:
        ab.Booker._row_button, ab.fresh_class = real_button, real_fresh


def test_bookable_online_false_is_never_due():
    assert ab.due_reason(dict(cls(), bookable_online=False), RULES, NOW) \
        is None
    # missing (Mindbody stopped sending it) isn't "phone only"
    assert ab.due_reason(dict(cls(), bookable_online=None), RULES, NOW)


def test_phone_only_kind_is_tried_again_after_a_few_days():
    aq = dict(cls("Aqua: Aquacise", instructor="Bob Huff", time="11:30"),
              service_id="csvc_aqua")
    zu = dict(cls(time="15:00"), service_id="csvc_zumba")
    wait = ab.PHONE_ONLY_RECHECK_DAYS
    for days, expect in [(wait - 1, {zu["mindbody_id"]}),
                         (wait + 1, {aq["mindbody_id"], zu["mindbody_id"]})]:
        st = state()
        st["phone_only"]["csvc_aqua"] = {
            "status": "phone-only",
            "checked": (NOW - timedelta(days=days)).isoformat()}
        assert set(ids(plan([aq, zu], st))) == expect, days
    # so is the very class Mindbody refused, and no sooner (Posture, Dec
    # 29 2026, was given up on for good with 7 spots left)
    for days, expect in [(wait - 1, []), (wait + 1, [aq["mindbody_id"]])]:
        at = (NOW - timedelta(days=days)).isoformat()
        st = state(**{aq["mindbody_id"]: dict(booked(aq, "phone-only"),
                                              at=at)})
        assert ids(plan([aq], st)) == expect, days
        kept = ab.still_to_come([aq], aq["date"], RULES, NOW, st, [], set())
        assert bool(kept) == bool(expect), days


def test_outcomes_are_recorded():
    aq = dict(cls("Aqua: Aquacise", instructor="Bob Huff", time="11:30"),
              service_id="csvc_aqua")
    aq2 = dict(aq, mindbody_id="aq2", date=LATER)
    st = state()
    ab._after(st, aq, "aquacise", "phone-only", False, NOW)
    assert st["bookings"][aq["mindbody_id"]]["result"] == "phone-only"
    assert st["phone_only"]["csvc_aqua"]["status"] == "phone-only"
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "state.json"
        ab.save_state(st, p, now=NOW)
        assert ab.phone_only_services(p) == {"csvc_aqua"}
    # booking one online again ends "call to book" for the kind
    ab._after(st, aq2, "aquacise", "booked", False, NOW)
    assert st["phone_only"]["csvc_aqua"]["status"] == "online"
    # a "Booking failed" problem clears once it books
    ab.problem(st, "book:aq2", "Couldn't book", NOW)
    ab._after(st, aq2, "aquacise", "booked", False, NOW)
    assert "book:aq2" not in ab.open_problems(st)


def test_unclear_bookings_are_checked_not_retried():
    c = cls()
    cid = c["mindbody_id"]
    hour_ago = dict(booked(c, "failed"), at=(NOW - timedelta(hours=1))
                    .isoformat())
    targets = ab.verify_targets([c], state(**{cid: hour_ago}), RULES, NOW)
    assert [(t[0]["mindbody_id"], t[2]) for t in targets] == [(cid, "verify")]
    for rec, cl in [
            (dict(hour_ago, result="booked"), c),                # settled
            (dict(hour_ago, checks=ab.VERIFY_MAX_CHECKS), c),    # gave up
            (dict(hour_ago, checked_at=NOW.isoformat()), c),     # just did
            (hour_ago, dict(c, cancelled=True)),
            (hour_ago, cls(cid=cid, date="2026-10-19", time="10:30"))]:
        # (the last: class time is too close to do anything about it)
        assert not ab.verify_targets([cl], state(**{cid: rec}), RULES, NOW)
    assert not ab.verify_targets([], state(**{cid: hour_ago}), RULES, NOW)

    # what a check finds
    for found, result in [("already", "booked"), ("not-held", "error"),
                          ("phone-only", "error")]:
        st = state(**{cid: dict(hour_ago)})
        ab._after(st, c, "zumba", found, True, NOW)
        assert st["bookings"][cid]["result"] == result, found
    st = state(**{cid: dict(hour_ago)})
    for _ in range(ab.VERIFY_MAX_CHECKS):
        ab._after(st, c, "zumba", "unavailable", True, NOW)
    assert st["bookings"][cid]["result"] == "failed"  # still counts
    assert "unsure:" + cid in ab.open_problems(st)


class _FakeBooker:
    """Stands in for the browser: book() returns, or raises, what the
    test scripted for each class id ((exception, Confirm pressed?))."""
    script = {}

    def __init__(self, dry_run=False, min_lead_minutes=0):
        self.signed_in = True
        self.confirm_pressed = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def book(self, c, check_only=False, ready=None):
        out = _FakeBooker.script[c["mindbody_id"]]
        if isinstance(out, tuple):
            self.confirm_pressed = out[1]
            raise out[0]
        return out


def _in_temp_dir(fn):
    """fn() in an empty directory: the bot saves autobook_state.json in
    the current one."""
    here = os.getcwd()
    with tempfile.TemporaryDirectory() as d:
        os.chdir(d)
        try:
            return fn()
        finally:
            os.chdir(here)


def _book_all(st, targets, script):
    real = ab.Booker, ab._now
    ab.Booker, ab._now, _FakeBooker.script = _FakeBooker, lambda: NOW, script
    try:
        _in_temp_dir(lambda: ab.book_all(st, targets, False, RULES))
    finally:
        ab.Booker, ab._now = real


def test_booking_loop_records_every_outcome():
    zu = dict(cls(time="15:00"), service_id="csvc_zumba")
    aq = dict(cls("Aqua: Aquacise", instructor="Bob Huff", time="11:30"),
              service_id="csvc_aqua")
    uj = cls("UJAM and Stretch", date=LATER)
    my = cls("Mat Yoga", date=LATER, time="16:00")
    pressed = cls(cid="pressed", date=LATER, time="17:00")
    unclear = cls(cid="unclear", date=LATER, time="18:00")
    st = state(unclear=dict(booked(unclear, "failed"),
                            at=(NOW - timedelta(hours=1)).isoformat()))
    _book_all(st, [(zu, "zumba", "day before"),
                   (aq, "aquacise", "day before"),
                   (uj, "ujam", "2 left"), (my, "mat yoga", "1 left"),
                   (pressed, "zumba", "1 left"),
                   (unclear, "zumba", "verify")], {
        zu["mindbody_id"]: "booked",
        aq["mindbody_id"]: "phone-only",
        uj["mindbody_id"]: (ab.BookingError("Row has 0 buttons"), False),
        my["mindbody_id"]: (RuntimeError("Timeout on Beth Example's page"),
                            False),
        "pressed": (ab.BookingError("No 'You're booked!'"), True),
        "unclear": "already"})
    res = {k: v["result"] for k, v in st["bookings"].items()}
    assert res[zu["mindbody_id"]] == "booked"
    assert res[aq["mindbody_id"]] == "phone-only"
    assert st["phone_only"]["csvc_aqua"]["status"] == "phone-only"
    assert res[uj["mindbody_id"]] == res[my["mindbody_id"]] == "error"
    assert res["pressed"] == "failed"   # counts toward the day; checked later
    assert res["unclear"] == "booked" and st["bookings"]["unclear"]["verified"]
    assert {"book:" + uj["mindbody_id"], "book:" + my["mindbody_id"],
            "book:pressed"} <= set(ab.open_problems(st))
    assert "signin" not in st["problems"]
    # the state file is public: page text never gets in
    assert "Example" not in json.dumps(st)


def test_signin_failure_pauses_and_is_noted():
    zu, aq = cls(time="15:00"), cls("Aqua: Aquacise", instructor="Bob Huff",
                                   time="11:30")
    st = state()
    _book_all(st, [(zu, "zumba", "day before"), (aq, "aquacise", "today")], {
        zu["mindbody_id"]: (ab.SignInError(
            "Mindbody says the password is wrong", "rejected"), False)})
    assert st["signin_pause"]["kind"] == "rejected"
    assert not st["bookings"]          # stopped at the first failure
    assert ab.open_problems(st)["signin"]["count"] == 1
    # paused: the next run doesn't even open the browser
    _book_all(st, [(zu, "zumba", "day before")], {})
    assert ab.open_problems(st)["signin"]["count"] == 2


def test_main_keeps_runs_green():
    real = (ab.load_rules, ab.fetch_classes, sys.argv)

    def run(state_text=None):
        def go():
            if state_text is not None:
                Path("autobook_state.json").write_text(state_text)
            ab.main()
            return ab.load_state()
        return _in_temp_dir(go)

    try:
        sys.argv = ["autobook.py", "--check"]
        ab.load_rules = lambda *a, **k: RULES
        ab.fetch_classes = lambda: ([], {"aquatics": "HTTP 503"})
        st = run()
        assert "schedule:aquatics" in ab.open_problems(st)
        assert "schedule:group_fitness" not in ab.open_problems(st)

        def bad_rules(*a, **k):
            raise ab.ConfigError("autobook.max_per_day must be a number")
        ab.load_rules = bad_rules
        st = run()
        assert "max_per_day" in ab.open_problems(st)["crash"]["message"]
        # only an unreadable state file turns the run red
        try:
            run("{not json")
            assert False, "should exit 1"
        except SystemExit as e:
            assert e.code == 1
    finally:
        ab.load_rules, ab.fetch_classes, sys.argv = real


def test_crash_is_noted_not_emailed():
    st = state()
    try:
        raise ValueError("boom")
    except ValueError as e:
        ab._crash(st, e, "crashed")
    assert "crash" in ab.open_problems(st)
    ab.resolved(st, "crash")
    assert not ab.open_problems(st)


def test_only_breakage_is_emailed():
    # Connor: no routine emails, but do email "if the system breaks"
    import notify
    import problems as pr
    assert notify.send_email("x", "y") is True   # the old ones stay off
    here = Path(__file__).resolve().parent
    for f in here.glob("*.py"):
        text = f.read_text()
        if f.name not in ("notify.py", "test_autobook.py"):
            assert "smtplib" not in text and "SMTP(" not in text, f.name
        if f.name not in ("notify.py", "problems.py", "test_autobook.py"):
            assert "email_connor" not in text, f.name

    sent = []
    send = lambda subject, body: sent.append((subject, body)) or True
    st = {"problems": {}}
    at = lambda h: NOW + timedelta(hours=h)
    mail = lambda h: pr.email_problems(st, "Auto-booking", at(h), send)
    mail(0)
    assert not sent                                  # nothing wrong
    # Sign-in down: at once, one email however often it's noted...
    for h in (0, 1, 2, 30, 71):
        pr.problem(st, "signin", "Mindbody wants a code", at(h))
        mail(h)
    assert len(sent) == 1 and "Mindbody wants a code" in sent[0][1]
    mail(73)                                         # ...and a reminder
    assert len(sent) == 2
    pr.resolved(st, "signin", at(74))
    mail(200)
    assert len(sent) == 2
    # A hiccup isn't worth one; an hour of it is
    pr.problem(st, "schedule:aquatics", "Couldn't read it", at(200))
    mail(200)
    assert len(sent) == 2
    pr.problem(st, "schedule:aquatics", "Couldn't read it", at(201.5))
    mail(201.5)
    assert len(sent) == 3
    # One class that wouldn't book isn't an outage; two are
    # (that is, once it has given up on them: failures it will retry
    # don't count)
    for k in "ab":
        pr.problem(st, "book:" + k, "Couldn't book " + k, at(210))
    mail(210)
    assert len(sent) == 3
    pr.problem(st, "book:a", "Couldn't book A", at(211), gave_up=True)
    mail(211)
    assert len(sent) == 3
    pr.problem(st, "book:b", "Couldn't book B", at(212), gave_up=True)
    mail(212)
    assert len(sent) == 4 and "A" in sent[3][1] and "B" in sent[3][1]
    # ...and they're over once the classes are
    st["bookings"] = {"a": {"start": at(1).isoformat()}}
    ab.settle(st, at(213))
    assert not [k for k in pr.open_problems(st) if k.startswith("book:")]

    # A failed send is tried again an hour later, not on every pass
    tries = []
    bad = lambda s, b: tries.append(1) and False
    pr.problem(st, "crash", "boom", at(300))
    for h in (302, 302.1, 302.5, 303.5):
        pr.email_problems(st, "x", at(h), bad)
    assert len(tries) == 2 and "emailed" not in st["problems"]["crash"]
    # If email stays dead a day, one red run a day says so instead
    env = os.environ.get("GITHUB_EVENT_NAME")
    try:
        os.environ["GITHUB_EVENT_NAME"] = "schedule"
        assert not pr.mail_is_dead(st, at(310))
        assert pr.mail_is_dead(st, at(330)) and \
            not pr.mail_is_dead(st, at(330.5))
        pr.email_problems(st, "x", at(331), send)
        assert not pr.mail_is_dead(st, at(360))
    finally:
        os.environ.pop("GITHUB_EVENT_NAME")
        if env:
            os.environ["GITHUB_EVENT_NAME"] = env


def test_sync_failures_are_noted_and_cleared():
    import scraper
    import problems as pr
    env, send = dict(os.environ), pr.email_problems
    os.environ["GITHUB_ACTIONS"] = "true"
    os.environ.pop("GH_TOKEN", None)
    pr.email_problems = lambda *a, **k: None
    try:
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.json"
            scraper.note_failures([], p)
            assert not p.exists()             # nothing to say, no commit
            now = lambda: list(pr.open_problems(json.loads(p.read_text())))
            scraper.note_failures(["Rossmoor movies/concerts: failed",
                                   "Tice Creek aquatics: HTTP 500"], p)
            # The auto-booker emails about Tice Creek; the sync needn't
            assert now() == ["sync:Rossmoor movies/concerts",
                             "tice:Tice Creek aquatics"]
            assert not pr.to_email({"problems": {
                "tice:x": {"first": "2026-01-01T00:00", "last":
                           "2026-01-01T00:00"}}}, NOW)
            # A run that died partway doesn't clear what it didn't reach
            scraper.note_failures(["The whole sync: TypeError"], p,
                                  crashed=True)
            assert "sync:Rossmoor movies/concerts" in now() and \
                "sync:The whole sync" in now()
            scraper.note_failures([], p)
            assert now() == []
    finally:
        pr.email_problems = send
        os.environ.clear()
        os.environ.update(env)


def test_unclear_answers_count_unless_the_cart_was_hers():
    # "It can no longer be booked" may mean she has it. Only with her own
    # cart already open, and Confirm not pressed, does it mean it filled
    keep = ab.wait_for_last_spots
    c = cls(cid="u")

    class Asks(_FakeBooker):
        pressed = asked = False

        def book(self, c, check_only=False, ready=None):
            self.confirm_pressed = Asks.pressed
            if Asks.asked:
                ready()
            return "maybe"
    booker, ab.Booker = ab.Booker, Asks
    clock, ab._now = ab._now, lambda: NOW
    ab.wait_for_last_spots = lambda *a: "go"
    try:
        for asked, pressed, want in [(False, False, "maybe-booked"),
                                     (True, True, "maybe-booked"),
                                     (True, False, "unavailable")]:
            Asks.asked, Asks.pressed = asked, pressed
            st = state()
            _in_temp_dir(lambda: ab.book_all(
                st, [(c, "zumba", "prepare")], False, RULES))
            assert st["bookings"]["u"]["result"] == want, (asked, pressed)
    finally:
        ab.Booker, ab.wait_for_last_spots, ab._now = booker, keep, clock


def test_browser_that_wont_start_is_noted_until_it_does():
    class Dead(_FakeBooker):
        def __enter__(self):
            raise OSError("no chromium")
    keep, st = ab.Booker, state()
    try:
        ab.Booker = Dead
        _in_temp_dir(lambda: ab.book_all(
            st, [(cls(cid="z"), "zumba", "day before")], False, RULES))
        assert list(ab.open_problems(st)) == ["browser"]
        assert not st["bookings"]          # nothing was tried
    finally:
        ab.Booker = keep


def test_gcal_says_to_call_for_phone_only_classes():
    try:
        import gcal_sync
    except ImportError:
        return  # google libs not installed locally
    aq = cls("Aqua:  Aquacise", date=LATER, instructor="Bob Huff",
             time="11:30")
    for c in [dict(aq, phone_only=True), dict(aq, bookable_online=False)]:
        tag, line = gcal_sync.class_status(c, NOW, RULES)
        assert tag == gcal_sync.CALL_TO_SIGN_UP + " · 15 left", tag
        assert line == "Not enrolled"  # never "will try to auto-book"
    tag, line = gcal_sync.class_status(
        dict(aq, phone_only=True, bookable=False,
             booking_opens="2026-10-20T08:00"), NOW, RULES)
    assert tag == "phone sign-up opens Tue" and line == "Not enrolled"


def test_keep_running_restarts_what_github_dropped():
    import keep_running as kr
    from zoneinfo import ZoneInfo

    def run(pacific, status="completed", conclusion="success",
            event="schedule"):
        utc = datetime.fromisoformat(pacific).replace(
            tzinfo=ZoneInfo("America/Los_Angeles")).astimezone(
                ZoneInfo("UTC"))
        return {"status": status, "conclusion": conclusion, "event": event,
                "createdAt": utc.strftime("%Y-%m-%dT%H:%M:%SZ")}

    at = lambda hm: datetime.fromisoformat("2026-12-09T" + hm)
    ab_yml = "autobook.yml"
    # the 8 AM watch: start one whenever none is going
    assert kr.overdue(ab_yml, at("07:50"), [run("2026-12-09T07:45")])
    assert not kr.overdue(ab_yml, at("07:50"), [
        run("2026-12-09T05:05", status="in_progress")])
    assert not kr.overdue(ab_yml, at("07:50"), [
        run("2026-12-09T07:45", status="queued")])
    assert kr.overdue(ab_yml, at("07:50"), [     # stuck in the queue
        run("2026-12-09T05:45", status="queued")])
    # daytime: after an hour without a start
    assert not kr.overdue(ab_yml, at("12:00"), [run("2026-12-09T11:30")])
    assert kr.overdue(ab_yml, at("12:00"), [run("2026-12-09T10:30")])
    assert kr.overdue(ab_yml, at("12:00"), [])
    # runs that never really ran, and push runs, don't count
    assert kr.overdue(ab_yml, at("12:00"), [
        run("2026-12-09T11:30", conclusion="cancelled"),
        run("2026-12-09T11:40", event="push")])
    assert not kr.overdue(ab_yml, at("23:30"), [])   # night: leave it
    assert not kr.overdue(ab_yml, at("02:30"), [])
    assert kr.overdue("sync.yml", at("12:00"), [run("2026-12-09T07:00")])
    assert not kr.overdue("sync.yml", at("12:00"), [run("2026-12-09T09:00")])
    assert kr.overdue("check-email.yml", at("12:00"),
                      [run("2026-12-09T09:30")])
    # one overnight run waits up from 9:20 PM to 3 AM
    for hm, up in [("21:19", 0), ("21:20", 1), ("23:59", 1), ("00:00", 1),
                   ("02:59", 1), ("03:00", 0), ("12:00", 0)]:
        assert bool(kr.overdue("overnight.yml", at(hm), [])) == bool(up), hm
    assert not kr.overdue("overnight.yml", at("02:00"), [
        run("2026-12-08T21:30", status="in_progress")])
    assert kr.overdue("overnight.yml", at("02:00"), [    # it died
        run("2026-12-08T21:30", conclusion="failure")])


def _night(start, github=None, limit=None):
    """Run keep_running.overnight() from `start` with a pretend clock and
    GitHub. github(clock, runs, started): changes runs as time passes.
    Returns (when it ended, [(when, workflow started)])."""
    import keep_running as kr
    clock = [datetime.fromisoformat(start)]
    t0 = clock[0]
    runs, started = [], []

    def gh(*args):
        if args[0] == "api":
            return "active" if ".state" in args else \
                "    - cron: x" if "autobook.yml" in args[1] else RULES_YAML
        if args[:2] == ("run", "list"):
            if github:
                github(clock[0], runs, started)
            return json.dumps(runs)
        assert args[:2] == ("workflow", "run"), args
        started.append((clock[0], args[2]))
        if args[2] == "autobook.yml":
            assert "mode=auto" in args
            runs.append({"status": "queued", "event": "workflow_dispatch",
                         "conclusion": "", "createdAt": ""})
        return ""

    def sleep(seconds):
        assert 0 < seconds <= 600
        clock[0] += timedelta(seconds=seconds)
        if runs and not any(r["status"] == "in_progress" for r in runs):
            waiting = [r for r in runs if r["status"] == "queued"]
            if waiting:
                waiting[0]["status"] = "in_progress"

    class Time:
        monotonic = staticmethod(lambda: (clock[0] - t0).total_seconds())
    Time.sleep = staticmethod(sleep)
    saved = kr._gh, kr._now, kr.time, kr.OVERNIGHT_MINUTES
    kr._gh, kr._now, kr.time = gh, lambda: clock[0], Time
    kr.OVERNIGHT_MINUTES = limit or kr.OVERNIGHT_MINUTES
    try:
        kr.overnight("o/r")
    finally:
        kr._gh, kr._now, kr.time, kr.OVERNIGHT_MINUTES = saved
    return clock[0], started


def test_overnight_run_starts_the_morning_watch():
    three = datetime(2026, 12, 28, 3, 0)
    # from the start of its window, across midnight, and just before 3
    for start in ("2026-12-27T21:21", "2026-12-28T00:05",
                  "2026-12-28T02:59:30"):
        end, started = _night(start)
        # the watch at 3:00, and a spare queued behind it
        assert [w for _, w in started] == ["autobook.yml"] * 2, started
        assert started[0][0] == three
        assert end - three < timedelta(minutes=8)

    # GitHub's own schedule already started one: only add the spare
    def up(clock, runs, started):
        if not runs:
            runs.append({"status": "in_progress", "event": "schedule",
                         "conclusion": "", "createdAt": ""})
    assert len(_night("2026-12-28T01:00", up)[1]) == 1

    # a short check that began at 2:58 isn't the watch: once it's over,
    # the queued run is, and it gets a spare too
    def short(clock, runs, started):
        if not runs:
            runs.append({"status": "in_progress", "event": "schedule",
                         "conclusion": "", "createdAt": "short"})
        if clock >= three + timedelta(minutes=3) and \
                runs[0]["createdAt"] == "short":
            runs[0].update(status="completed", createdAt="")
            runs[1]["status"] = "in_progress"
    assert len(_night("2026-12-28T01:00", short)[1]) == 2

    # GitHub's API fails for a while: it keeps trying
    def down(clock, runs, started):
        if clock < three + timedelta(minutes=30):
            raise OSError("502")
    end, started = _night("2026-12-28T01:00", down)
    assert len(started) == 2 and end <= three + timedelta(minutes=60)

    # ...also when it began too early to have much time left at 3
    end, started = _night("2026-12-27T21:21", down)
    assert started[-1][1] == "overnight.yml", started

    # out of time before 3 AM (the clocks go back): hand over to another
    end, started = _night("2026-12-27T21:21", limit=200)
    assert started == [(end, "overnight.yml")]
    # not at night, or booking switched off: nothing
    assert _night("2026-12-28T12:00")[1] == []
    import keep_running as kr
    saved, kr._booker_is_off = kr._booker_is_off, lambda repo: True
    try:
        assert _night("2026-12-28T01:00")[1] == []
    finally:
        kr._booker_is_off = saved


def test_overnight_run_respects_every_off_switch():
    import keep_running as kr
    on = {"state": "active", "config.yaml": RULES_YAML,
          "autobook.yml": "on:\n  schedule:\n    - cron: '1 * * * *'\n"}
    for change, off in [
            ({}, False), ({"state": "disabled_manually"}, True),
            ({"config.yaml": RULES_YAML.replace("enabled: true",
                                                "enabled: false")}, True),
            ({"autobook.yml": "on:\n  #  - cron: '1 * * * *'\n"}, True)]:
        github = dict(on, **change)
        saved, kr._gh = kr._gh, lambda *a: github[
            "state" if ".state" in a else a[1].split("/")[-1]]
        try:
            assert kr._booker_is_off("o/r") == off, change
        finally:
            kr._gh = saved


def test_overnight_job_fits_githubs_limit():
    import keep_running as kr
    import yaml
    text = Path(".github/workflows/overnight.yml").read_text()
    limit = yaml.safe_load(text)["jobs"]["overnight"]["timeout-minutes"]
    waits = (24 + kr.MORNING[0][0] - kr.NIGHT_FROM[0]) * 60 + \
        kr.MORNING[0][1] - kr.NIGHT_FROM[1]
    assert waits + 5 <= kr.OVERNIGHT_MINUTES <= limit - 5 <= 355


def test_booking_switch_is_read_from_text_too():
    import keep_running as kr
    assert kr.booking_switched_on(text=RULES_YAML)
    assert not kr.booking_switched_on(
        text=RULES_YAML.replace("enabled: true", "enabled: false"))


# --- Dec 30 2026: organizer's notes, instructors' names, public logs ----

def test_organizers_notes_reach_the_club_class_only():
    import scraper
    day = "2026-12-31"
    club = dict(cls("CLUB: Zumba", date=day, time="09:45", club=True),
                display_name="Zumba Club")
    zumba = dict(cls("Zumba", date=day, time="13:00"), display_name="Zumba")
    note = {"type": "cancel", "date": day, "start_time": "09:45",
            "original_class": "carol's zumba club"}
    left = lambda n: [c["name"] for c in scraper.apply_manual_events(
        [dict(club), dict(zumba)], [n])]
    assert left(note) == ["Zumba"]
    assert left(dict(note, original_class="zumba club")) == ["Zumba"]
    assert left(dict(note, date="2027-01-07")) == ["CLUB: Zumba", "Zumba"]
    assert left(dict(note, original_class="carol's ujam club")) == \
        ["CLUB: Zumba", "Zumba"]
    out = scraper.apply_manual_events([dict(club), dict(zumba)], [
        dict(note, type="modify", notes="Liz is teaching")])
    assert [c.get("email_notes") for c in out] == ["Liz is teaching", None]


def test_instructor_rows_are_found_after_a_text_row():
    import tice_schedule as ts
    classes = [{"id": "a", "staff": ["$2f"], "description": "$30"},
               {"id": "b", "staff": "$31", "description": "$32"}]
    note, odd = "Bring water\nand a caf\u00e9 towel", "[pool] level 2"
    payload = '1:{"initialClasses":' + json.dumps({"classes": classes}) + \
        '}\n30:T%x,%s' % (len(note.encode()), note) + \
        '2f:{"displayLabel":"Bob Huff"}\n' + \
        '32:T%x,%s' % (len(odd), odd) + '31:["$2f"]\n'
    page = '<script>self.__next_f.push([1,{}])</script>'.format(
        json.dumps(payload))
    a, b = ts.parse_widget_html(page)
    assert a["staff"] == b["staff"] == [{"displayLabel": "Bob Huff"}]
    assert a["description"] == note and b["description"] == odd


def test_public_logs_say_nothing_about_emails_or_her_appointments():
    import logging
    import email_handler as eh
    import gcal_sync
    seen = []

    class Keep(logging.Handler):
        def emit(self, record):
            seen.append(record.getMessage())
    h = Keep()
    logging.getLogger("email_handler").addHandler(h)
    day = (datetime.now() + timedelta(days=5)).strftime("%Y-%m-%d")
    em = {"from": "Pat Secret <pat@secret.org>", "subject": "Dr Secret"}
    acts = [dict(action="add", title="Secret appt", date=day,
                 start_time="10:00", confidence=c) for c in (.95, .95, .7, .2)]
    saved, saved_alert = os.environ.get("GITHUB_ACTIONS"), eh._alert
    eh._alert = lambda *a, **k: None
    try:
        os.environ["GITHUB_ACTIONS"] = "true"
        rows = []
        events, n = eh.apply_actions([], acts, em, rows)
        text = "\n".join(seen) + eh._format_audit_table(rows)
        assert n == 1 and len(seen) == 4 and "ecret" not in text, text
        assert events[0]["source"] == "Pat Secret"      # no address
        os.environ.pop("GITHUB_ACTIONS")
        assert "Secret appt" in eh._format_audit_table(rows)
    finally:
        eh._alert = saved_alert
        logging.getLogger("email_handler").removeHandler(h)
        os.environ.pop("GITHUB_ACTIONS", None)
        if saved is not None:
            os.environ["GITHUB_ACTIONS"] = saved
    # a time like "9:45" would stop the whole sync
    assert eh._hhmm("9:45") == "09:45" and eh._hhmm("noon") == ""

    # why a class isn't booked can give away what's on her calendar
    seen.clear()
    logging.getLogger("autobook").addHandler(h)
    level = logging.getLogger("autobook").level
    logging.getLogger("autobook").setLevel(logging.INFO)
    try:
        os.environ["GITHUB_ACTIONS"] = "true"
        hers = [{"start": datetime(2026, 10, 20, 13), "all_day": False,
                 "end": datetime(2026, 10, 20, 14), "summary": "Dr Secret"},
                {"start": datetime(2026, 10, 20, 16), "all_day": False,
                 "end": datetime(2026, 10, 20, 17), "summary": "Mat Yoga"}]
        plan([cls(), cls("Mat Yoga", time="18:00")], events=hers)
        assert len(seen) == 2 and all(ab.NOT_NOW in s for s in seen), seen
    finally:
        logging.getLogger("autobook").removeHandler(h)
        logging.getLogger("autobook").setLevel(level)
        os.environ.pop("GITHUB_ACTIONS", None)
        if saved is not None:
            os.environ["GITHUB_ACTIONS"] = saved
    assert "ecret" not in gcal_sync._log_name(
        gcal_sync.MANUAL_EVENT_PREFIX + "1", "Secret appt")
    assert gcal_sync._log_name("be0ca11", "A movie") == "A movie"


def main():
    tests = [(n, f) for n, f in sorted(globals().items())
             if n.startswith("test_") and callable(f)]
    if "--config" in sys.argv:
        tests = [("config_matches_connors_rules",
                  config_matches_connors_rules)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print("ok   ", name)
        except Exception:
            failed += 1
            print("FAIL ", name)
            traceback.print_exc()
    print("{} passed, {} failed".format(len(tests) - failed, failed))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
