"""The 8 AM sign-up rush, simulated: autobook's real watch() loop from
7:58 to 8:40, with the clock, schedule, calendar and browser faked. Runs
in seconds, no network, no browser.

    python test_autobook_rush.py
"""

import logging
import os
import sys
import tempfile
import traceback
import types
from datetime import datetime, timedelta

import autobook as ab
import test_autobook as T
import tice_schedule

EIGHT = datetime(2026, 10, 19, 8, 0)     # Monday
DAY = "2026-10-26"                       # opens at EIGHT
RULES = T.RULES


def filling(secs, start=20, name="UJAM and Stretch", time="17:00", cid="ujam",
            source="group_fitness", instructor="Tracy", then=None):
    """A class that opens at 8:00 with `start` online spots and fills
    evenly in `secs` (or has then(seconds) spots)."""
    def at(t):
        left = start if t < 0 else then(t) if then else \
            max(0, int(start * (1 - t / secs)))
        return dict(T.cls(name, date=DAY, time=time, cap=25, reg=25 - left,
                          bookable=t >= 0 and left > 0, cid=cid,
                          source=source, instructor=instructor),
                    online_left=left, booking_opens=EIGHT.isoformat())
    return at


def bob(secs=400, **kw):
    return filling(secs, name="Aqua:  Aquacise", time="11:30", cid="bob",
                   source="aquatics", instructor="BOB HUFF", **kw)


def zumba(t):
    return dict(T.cls("Zumba", date=DAY, time="13:00", reg=3, cid="zumba"),
                online_left=20, booking_opens=EIGHT.isoformat())


def rush(classes, events=lambda t: [], stale=lambda t, cid: False,
         read_fails=lambda t, label: False, book_fails=lambda n: None,
         full_check=3):
    """Run the watch. Returns (booked: [(id, seconds after 8:00, spots
    left)], sign-ins, state)."""
    clock, mono = [EIGHT - timedelta(minutes=2)], [0.0]
    booked, tries = [], []

    def sleep(s):
        clock[0] += timedelta(seconds=s)
        mono[0] += s
    secs = lambda: (clock[0] - EIGHT).total_seconds()

    def now(cid=None):
        out = [c(secs()) for c in classes]
        return [dict(c, bookable=False, registered=0, online_left=28)
                if stale(secs(), c["mindbody_id"]) else c for c in out]

    def fetch_day(label, day):
        sleep(0.3)
        if read_fails(secs(), label):
            raise OSError("no answer")
        return [c for c in now() if c["date"] == day and c["source"] == label]

    def fetch_classes():
        sleep(full_check)
        bad = {lb: "no answer" for lb in tice_schedule.SCHEDULE_PAGES
               if read_fails(secs(), lb)}
        return [c for c in now() if c["source"] not in bad], bad

    class Browser:
        def __init__(self, **kw):
            self.signed_in = self.confirm_pressed = False

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def book(self, c, check_only=False, ready=None):
            tries.append(c["mindbody_id"])
            sleep(3 if self.signed_in else 15)
            self.signed_in = True
            fail = book_fails(len(tries))
            if fail:
                raise fail
            if ready is not None and ready() != "go":
                return "released"
            sleep(2)
            left = next(k(secs()) for k in classes if k(secs())[
                "mindbody_id"] == c["mindbody_id"])["online_left"]
            if left < 1:
                return "unavailable"
            booked.append((c["mindbody_id"], int(secs()), left))
            return "booked"

    fakes = dict(time=types.SimpleNamespace(sleep=sleep,
                                            monotonic=lambda: mono[0]),
                 _now=lambda: clock[0], fetch_classes=fetch_classes,
                 beths_events=lambda a, b: sleep(0.4) or events(secs()),
                 Booker=Browser, push_state=lambda: True,
                 live_rules=lambda r: r, email_problems=lambda *a: False)
    keep = {k: getattr(ab, k) for k in fakes}
    keep_day, keep_gaps = tice_schedule.fetch_day, dict(tice_schedule.gaps)
    st = dict(T.state(), last_watch="")
    here = os.getcwd()
    logging.disable(logging.CRITICAL)
    try:
        for k, v in fakes.items():
            setattr(ab, k, v)
        tice_schedule.fetch_day = fetch_day
        tice_schedule.gaps.clear()
        with tempfile.TemporaryDirectory() as d:
            os.chdir(d)
            try:
                ab.watch(types.SimpleNamespace(
                    class_id=None, dry_run=False, check=False), st, RULES)
            finally:
                os.chdir(here)
    finally:
        logging.disable(logging.NOTSET)
        for k, v in keep.items():
            setattr(ab, k, v)
        tice_schedule.fetch_day = keep_day
        tice_schedule.gaps.update(keep_gaps)
    assert clock[0] < EIGHT + timedelta(minutes=53), clock[0]
    return booked, len(tries), st


def names(result):
    return [b[0] for b in result[0]]


def test_caught_at_the_last_spots():
    for secs in (60, 90, 120, 180, 480, 900):
        got = rush([filling(secs), zumba])
        assert names(got) == ["ujam"], (secs, got[0])
        assert got[0][0][2] <= RULES["max_spots_left"], (secs, got[0])
        assert got[1] <= 2, (secs, "sign-ins", got[1])


def test_never_booked_early_if_it_isnt_filling():
    assert rush([filling(1, then=lambda t: 20), zumba])[:2] == ([], 0)
    # Gets close, then stalls at 5: the cart is left, and that's one try
    got = rush([filling(1, then=lambda t: max(5, 20 - int(t / 10))), zumba])
    assert got[:2] == ([], 1), got[:2]


def test_higher_ranked_classes_keep_their_places():
    # Aquacise and Zumba are the day's two; UJAM fills first
    assert names(rush([filling(120), bob(), zumba])) == ["bob"]


def test_stale_copies_dont_give_the_place_away():
    # Mindbody served pre-8:00 copies of Aquacise until 8:10 (Dec 2026)
    got = rush([filling(120), bob(), zumba],
               stale=lambda t, cid: cid == "bob" and 0 < t < 600
               and int(t) % 40 < 15)
    assert names(got) == ["bob"], got[0]
    # Even if every copy of it is stale the whole time
    got = rush([filling(120), bob(), zumba],
               stale=lambda t, cid: cid == "bob" and 0 < t < 600)
    assert "ujam" not in names(got), got[0]


def test_a_schedule_that_cant_be_read_doesnt_either():
    got = rush([filling(150), bob(), zumba],
               read_fails=lambda t, label: label == "aquatics" and
               60 < t < 200)
    assert names(got) == ["bob"], got[0]
    # A flaky one still works
    count = [0]

    def flaky(t, label):
        count[0] += 1
        return count[0] % 5 == 0
    assert names(rush([filling(180), zumba], read_fails=flaky)) == ["ujam"]


def test_a_failed_first_try_isnt_the_last():
    once = lambda n: ab.BookingError("The booking tab didn't load") \
        if n == 1 else None
    assert names(rush([filling(150), zumba], book_fails=once)) == ["ujam"]


def test_quick_tries_dont_use_up_the_day():
    # Mindbody down for the whole peak: a few tries, and still allowed
    # to try later (its lifetime tries are untouched)
    got = rush([filling(1, then=lambda t: 2), zumba],
               book_fails=lambda n: ab.BookingError("cart error"))
    rec = got[2]["bookings"]["ujam"]
    assert rec["result"] == "error"
    assert got[1] <= ab.PEAK_MAX_SESSIONS + ab.ERROR_MAX_ATTEMPTS, got[1]


def test_waiting_on_one_cart_doesnt_miss_another():
    # Zumba's out, so she gets both; UJAM fills while Aquacise stalls
    slow_bob = bob(then=lambda t: max(0, 20 - int(t / 10)) if t < 130 else
                   max(0, 7 - int((t - 130) / 60)))
    got = rush([slow_bob, filling(260)])
    assert sorted(names(got)) == ["bob", "ujam"], got[0]


def test_new_plans_stop_it():
    # A dinner lands on her calendar while the cart waits
    dinner = [T.event(DAY, "17:00", "19:00", "Dinner")]
    got = rush([filling(480), zumba],
               events=lambda t: dinner if t > 330 else [])
    assert names(got) == [], got[0]


def test_unreadable_mornings_are_noted():
    got = rush([filling(120), zumba],
               read_fails=lambda t, label: 0 < t < 1200)
    assert "rush" in ab.open_problems(got[2])
    assert "rush" not in ab.open_problems(rush([zumba])[2])


def test_slow_full_checks_dont_stop_the_quick_ones():
    assert names(rush([filling(300), zumba], full_check=70)) == ["ujam"]


def main():
    failed = 0
    tests = [(n, f) for n, f in sorted(globals().items())
             if n.startswith("test_") and callable(f)]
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
