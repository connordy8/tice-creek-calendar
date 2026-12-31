"""Sign Beth up for her favorite classes, without hoarding spots.

Connor's rules (Oct 2026), configured under `autobook` in config.yaml:

  * Classes, in priority order (Connor's ranking for conflicts): Zumba,
    Aquacise (Bob Huff's only; she doesn't like the other instructors),
    UJAM, Posture/Balance/Core and Strength, Mat Yoga.
  * Book a class only the day before, or sooner once it's down to its
    last couple of spots. The Tice Creek staff don't like people
    signing up for lots of future classes.
  * Never a class that starts before 11 AM.
  * At most one of each class a day (the latest session when several
    qualify) and at most two classes a day in total. Never two that
    overlap, and never over anything else on Beth's calendar. Classes
    Beth booked herself (any class, not just these) count.
  * Never pay, never join a waitlist, never cancel anything.

Modes:

  python autobook.py --check       # what's due; no browser, no booking
  python autobook.py               # check, then book what's due
  python autobook.py --watch       # between 3:00 and 8:40 AM Pacific,
                                   # keep checking until 8:40 (every 20s
                                   # from 7:40: sign-ups open at 8 AM and
                                   # popular classes fill in minutes);
                                   # otherwise the same as no flag
  python autobook.py --dry-run     # sign in and go as far as Mindbody's
                                   # "Confirm booking" for the first due
                                   # class, without pressing it
  python autobook.py --dry-run --class-id cinst_...
                                   # same, for a class that passes every
                                   # rule except "due"

Booking drives Mindbody's branded-web schedule widget (the page Tice
Creek embeds). Per the widget's own code: Sign Up opens a sign-in
popup if needed, then a cart page; only the cart's "Confirm booking"
books anything. The bot presses it only for a free booking: a price
above $0 (other than the cancellation-policy fees), a card form, a
waiver, a pass to choose, or a purchase/waitlist button stops it.

Failure handling: every attempt is recorded in autobook_state.json
(committed by the workflow). Nothing is emailed (Connor asked, Dec 2026):
problems go in the state file's "problems" (calendar_audit.py lists
them) and the bot checks for itself what it used to ask people to check:

  * A failure before "Confirm booking" was pressed is retried a few
    times; a cart that wants something the bot won't do isn't retried.
  * A failure after it was pressed, or Mindbody's ambiguous "can no
    longer be booked", counts toward that day's limits (it may have gone
    through) until a later run checks: Sign Up on a class she holds says
    "You are already booked", and otherwise opens a cart (left alone).
  * When Mindbody says a kind of class can't be booked online ("Please
    call to schedule": Aquacise from Dec 2026, after booking online with
    a $0 "FREE Aqua: Aquacise" option in Nov), her calendar says to call
    and the bot tries that kind online again every few days, so booking
    resumes by itself if the gym brings the option back.
  * A row with no Sign Up button means "just filled up" only if the
    schedule data agrees; otherwise the widget changed (a problem).

The repo is public, so the Actions log shows signed-in pages only as
Mindbody's own UI words (anything else, like Beth's name, is masked).
After Mindbody rejects the password, sign-in pauses until the
MINDBODY_PASSWORD secret changes, so a stale password can't lock her
account.
"""

import argparse
import contextlib
import hashlib
import hmac
import json
import logging
import os
import re
import sys
import time
import traceback
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import tice_schedule
from problems import (check_alive, email_problems,  # noqa: F401
                      mail_is_dead, open_problems, private, problem, resolved)

log = logging.getLogger("autobook")

PACIFIC = ZoneInfo("America/Los_Angeles")
STATE_FILE = Path("autobook_state.json")
CONFIG_FILE = Path("config.yaml")

DEFAULT_RULES = {
    "classes": [],
    "earliest_hour": 11,
    "book_days_ahead": 1,
    "max_spots_left": 2,
    "max_per_day": 2,
    "buffer_minutes": 15,
    "min_lead_minutes": 120,
}

# Problems (state["problems"]) are kept this long after they last
# happened or were resolved
PROBLEM_KEEP_DAYS = 14
# A kind of class Mindbody says to call for is tried online again this
# often, in case the gym (or her account) changes back: Aquacise booked
# online on Nov 21 2026 and not on Dec 9. A refused try costs nothing.
PHONE_ONLY_RECHECK_DAYS = 3
# A booking that may or may not have gone through is checked on
# Mindbody up to this many times, this far apart
VERIFY_MAX_CHECKS = 3
VERIFY_EVERY_MINUTES = 30
# A class that filled up before we got to it is retried after this
# long, up to this many attempts
UNAVAILABLE_RETRY_MINUTES = 60
UNAVAILABLE_MAX_ATTEMPTS = 4
# A failure before "Confirm booking" was pressed (page didn't load, row
# not found, cart never appeared) is retried after this long, up to
# this many attempts. Before that button nothing can have been booked:
# Sign Up only opens a cart.
ERROR_RETRY_MINUTES = 15
ERROR_MAX_ATTEMPTS = 3
# After a sign-in failure that isn't a wrong password (verification
# code, unexpected page), wait this long before signing in again
SIGNIN_PAUSE_HOURS = {"otp": 24, "stuck": 6, "locked": 24}
# A repeat of the same sign-in problem pauses longer each time; after
# this many in a row it stays paused until Connor resets it
SIGNIN_MAX_REPEATS = 3
# How long the cart gets to offer "Confirm booking", and then to say
# "You're booked!"
CART_WAIT_SECONDS = 60
BOOKED_WAIT_SECONDS = 90
# Two calendar entries this close together are the same class
SAME_CLASS_MINUTES = 20
# Runs that start in this Pacific-time window keep watching until the
# end of it: sign-ups open at 8:00 AM, 7 days ahead, and popular classes
# fill within minutes. GitHub's scheduler drops most runs around then,
# so any run from 3 AM on stays up for it.
WATCH_FROM = (3, 0)
WATCH_RUSH = (7, 40)      # poll every 20s from here...
WATCH_UNTIL = (8, 40)     # ...to here
OPENING = (8, 0)
WATCH_SLOW_SECONDS = 600  # before the rush, check every 10 min
WATCH_FAST_SECONDS = 20
# While sign-ups are opening, look only at the day that's opening, every
# few seconds
PEAK = ((7, 59), (8, 20))
PEAK_SECONDS = 4
# ...and once a class of hers is this close to full, sign in and get its
# cart ready (that takes 15 s), then press "Confirm booking" the moment
# it's down to max_spots_left. Mindbody keeps a cart for 15 minutes.
PREPARE_SPOTS = 8
PREPARED_WAIT_SECONDS = 11 * 60
PREPARED_POLL_SECONDS = 2
# During the peak, tries at a class that's opening come quickly, and
# don't use up its lifetime tries (ERROR_/UNAVAILABLE_MAX_ATTEMPTS)
PEAK_RETRY_SECONDS = 15
PEAK_MAX_TRIES = 4
# ...and no more browser sessions than this: each one signs in
PEAK_MAX_SESSIONS = 8
# A class whose sign-ups just opened, with spots, that Mindbody calls
# not bookable: a stale copy from before they opened (seen for 10
# minutes after 8:00, Dec 2026)
STALE_MINUTES = 20
# Email Connor once no 8 AM watch has run this many mornings in a row
# (one missed morning is only noted, and stays listed for a week)
WATCH_MISSED_DAYS = 3

# --- Mindbody's own wording (from the widget's text catalog, Oct 2026) ---
# Sign Up never books by itself: it opens a cart page (/book/cartv2/...)
# or shows one of these messages on the schedule.
# Exact sentences only: the family-account attendee step shows "Already
# booked" next to *other* people.
ALREADY_RE = re.compile(r"\b(you are|all attendees are) already booked for "
                        r"this class", re.I)
# Mindbody shows these when she may already hold the class (it can't
# tell us which), so they count as "maybe booked", never as "full"
GONE_RE = re.compile(r"can no longer be booked|"
                     r"you already have a booking at", re.I)
ALREADY_WAITLISTED_RE = re.compile(r"already on the waitlist", re.I)
CART_OPEN_ERROR_RE = re.compile(r"couldn'?t open your cart", re.I)
# "Call us": Mindbody won't sell her this kind of class online (catalog
# keys cannotBePurchasedOnline, invalidLocationError,
# errorOnlinePurchasesDisabled, errorContractMissingTerms,
# ItemNotPurchasable). Aquacise, Dec 9 2026, after Sign Up: "We're
# sorry, the business does not allow this service to be purchased
# online. Please call to schedule." Zumba books fine: Tice Creek sells
# a $0 "FREE Zumba" option online, and nothing like it for Aquacise.
PHONE_ONLY_RE = re.compile(
    r"not allow this service to be purchased online|"
    r"can'?t be purchased online|cannot be purchased online|"
    r"does not have online (booking|purchases) enabled|"
    r"please call to (schedule|book)|"
    r"call [^.\n]{0,60} to purchase|contact us to enroll|"
    r"unable to determine pricing for the selected service", re.I)
# The cart's success screen
SUCCESS_RE = re.compile(r"you'?re booked!?|booking confirmed", re.I)
WAITLISTED_RE = re.compile(r"added to the waitlist|on the waitlist", re.I)
# Anything on the cart that means "don't go on"
# (pattern, why, kind): "retry" = a passing Mindbody error (nothing was
# booked; try again later), "stop" = it wants something the bot won't do
# The cart, once someone else got the last spot, or her session lapsed:
# definitely not booked, even just after Confirm booking
LOST_SPOT_RE = re.compile(
    r"\b(this|that) (time|class) is (no longer available|full)|"
    r"\bis fully booked", re.I)
LAPSED_RE = re.compile(r"session (has )?expired|sign in again to continue",
                       re.I)
CART_STOP_PATTERNS = [
    (r"booking failed|cannot be made|couldn'?t complete your booking|"
     r"something went wrong|error occurred|can'?t be finished here|"
     r"can no longer be changed or booked|sign in with the account you used",
     "Mindbody reported an error", "retry"),
    (r"unable to complete this booking|suspended",
     "Mindbody won't let her book online", "stop"),
    (r"requires payment|card was declined|payment could not|"
     r"payment couldn'?t|complete your payment|scan qr", "it wants a payment",
     "stop"),
    (r"pay after your service|pricing will be determined|due after service",
     "it would book her as pay-later (unpaid)", "stop"),
    (r"membership (is )?required|do not have the membership|"
     r"requires an active membership", "it says she needs a membership",
     "stop"),
    (r"prerequisite|complete something else first", "a prerequisite", "stop"),
    (r"liability waiver|type your full name", "a liability waiver to sign",
     "stop"),
    (r"select a booking option|is required for this booking|"
     r"select an option below", "it wants a pass or pricing option chosen",
     "stop"),
    (r"who are you booking for|select the person who will attend",
     "it asks who the booking is for (family account)", "stop"),
    (r"request (has been )?submitted|request booking", "request-only class",
     "stop"),
]
# The one button that books: "Confirm booking", optionally with a $0
# total ("Confirm booking · $0.00"). Never "Confirm purchase", "Pay",
# "Join waitlist" or "Request booking".
CONFIRM_BUTTON_RE = re.compile(
    r"^\s*(confirm booking|book|book now|confirm)"
    r"(\s*·\s*\$\s*0(\.00)?)?\s*$", re.I)
FORBIDDEN_BUTTON_RE = re.compile(
    r"purchase|\bpay\b|\bbuy\b|waitlist|request|add card|checkout", re.I)
MONEY_RE = re.compile(r"\$\s*([0-9]+(?:,[0-9]{3})*(?:\.[0-9]{2})?)")
# The cart's cancellation-policy banner quotes fees ("Late cancellations
# will be charged $5.00"): those sentences aren't a price for booking.
POLICY_SENTENCE_RE = re.compile(
    r"[^.\n]*\b(late cancel\w*|no-?shows?|cancellation fees?|cancellations?"
    r" or no-show)\b[^.\n]*[.\n]?", re.I)
CARD_SELECTOR = ("input[autocomplete^=cc-], iframe[src*=pay], "
                 "iframe[title*=card i], iframe[name*=card i]")
# Sign-in pages
OTP_RE = re.compile(r"enter the code|verification code|one-time|"
                    r"we sent (you )?a code|check your email", re.I)
# Mindbody's sign-in errors (signin.mindbodyonline.com's own text, Oct
# 2026): "Incorrect email or password. Try again or send a code
# instead.", "Please check your email and password", "Incorrect password
# for the Mindbody account linked to ..."
REJECTED_RE = re.compile(r"incorrect (email or )?password|wrong password|"
                         r"password (is )?incorrect|check your email and "
                         r"password|invalid (email|password|credentials)|"
                         r"doesn'?t match", re.I)
# Lockouts and rate limits ("Too many attempts, account is locked."): a
# timed pause, not "wrong password"
LOCKED_RE = re.compile(r"too many|try again later|temporarily locked|"
                       r"account (is )?locked", re.I)
# Anything else on the sign-in page's error banner
SIGNIN_ERROR_RE = re.compile(r"something went wrong|no longer supported|"
                             r"don'?t have permission|staff only", re.I)
# Row statuses the widget shows instead of its book button (its i18n
# catalog, Dec 2026), as a filled button or as plain text at the end of
# the row ("Full" on a full class); the book button itself is the
# widget's bookButtonText ("Sign Up" at Tice Creek, blank on the
# aquatics schedule). Anything else is checked against the schedule
# data (Booker._read_row).
UNBOOKABLE_LABELS = {"full", "closed", "not yet open", "unavailable",
                     "cancelled", "join waitlist", "members only"}
ROW_STATUS = {label: "unavailable" for label in UNBOOKABLE_LABELS}
ROW_STATUS.update({"call to book": "call-to-book",
                   "book by phone or in studio": "call-to-book",
                   "already booked": "already", "booked": "already",
                   "fully booked": "unavailable"})
# Labels a class whose sign-ups just opened can still show for a while
STALE_LABEL_RE = re.compile(r"^\s*(unavailable|not yet open|opens\b.*)\s*$",
                            re.I)
# "Opens Dec 16", "Members only until Dec 16"
ROW_STATUS_PREFIXES = ("opens ", "members only")
ROW_STATUS_END_RE = re.compile(r"(?:^|\s)({})\s*$".format("|".join(
    re.escape(s) for s in sorted(ROW_STATUS, key=len, reverse=True))), re.I)
# Since Dec 17 2026 Sign Up opens a new tab: Mindbody makes the cart
# there (/book/cart-launch/...), signs her in on its own page
# (/book/auth/otp/...: email, then a code it emails her, or "Enter my
# password instead"), and goes on to the cart in that same tab.
_GO = r"^https://go\.mindbodyonline\.com/book/(?:[A-Za-z-]{2,5}/)?"
CART_URL_RE = re.compile(_GO + r"cartv2/")
HOSTED_URL_RE = re.compile(_GO + r"(?:cart-launch|cart/launch|auth)/")
# ...and what the older password window shows (its last page is on /api/)
SIGNIN_WINDOW_RE = re.compile(
    r"^https://(?:signin\.mindbodyonline\.com/|"
    r"go\.mindbodyonline\.com/book/api/)")
PASSWORD_INSTEAD_RE = re.compile(r"enter my password instead", re.I)
# It can also stop to ask for missing details: only Beth can answer
PROFILE_RE = re.compile(r"a bit more about you|complete profile", re.I)
EMAIL_INPUT = ("#username, input[type=email], input[autocomplete=username], "
               "input[name=email]")

# Attempt results that mean Beth has (or may have) the class: they count
# toward the day's limits and are never retried. Only "booked" (Mindbody
# said "You're booked!" to us) gets the ✅ on her calendar.
COMMITTED = ("booked", "booked-by-beth", "maybe-booked", "failed")


class BookingError(RuntimeError):
    """kind: "error" (retry later), "blocked" (Mindbody needs something
    the bot won't do, e.g. a payment or waiver: don't retry this class).
    The message is our own words, never page text: it goes in the
    public state file."""

    def __init__(self, message, kind="error"):
        super().__init__(message)
        self.kind = kind


class ConfigError(ValueError):
    """config.yaml's `autobook` section is malformed (our own message)."""


class SignInError(BookingError):
    def __init__(self, message, kind):
        # "rejected" | "otp" | "locked" | "stuck"
        super().__init__(message, kind)


def _now():
    return datetime.now(PACIFIC).replace(tzinfo=None)


def _dt(s):
    return datetime.fromisoformat(s)


# =========================================================================
# Config + state
# =========================================================================

def load_rules(path=CONFIG_FILE, text=None):
    """Rules from config.yaml (or YAML `text`). Raises ConfigError on a
    malformed `autobook` section, so a bad edit stops booking (a noted
    problem) instead of booking by surprise."""
    import yaml
    config = yaml.safe_load(text if text is not None
                            else Path(path).read_text()) or {}
    rules = dict(DEFAULT_RULES)
    rules.update(config.get("autobook") or {})
    classes = []
    for entry in rules.get("classes") or []:
        if isinstance(entry, str):
            entry = {"name": entry}
        name = (entry.get("name") or "").strip().lower()
        if name:
            classes.append({
                "name": name,
                "instructor": (entry.get("instructor") or "").strip().lower(),
            })
    rules["classes"] = classes
    rules["exclude"] = [e.lower() for e in config.get("exclude_classes") or []
                        if e]
    # Every class Beth likes (for recognising ones she booked herself)
    rules["include"] = [
        (e.get("name") if isinstance(e, dict) else e).strip().lower()
        for e in config.get("include_classes") or []
        if (e.get("name") if isinstance(e, dict) else e)]
    _check_rules(rules)
    return rules


def _check_rules(rules):
    ints = {"earliest_hour": (0, 23), "book_days_ahead": (0, 7),
            "max_spots_left": (0, 100), "max_per_day": (0, 10),
            "buffer_minutes": (0, 240), "min_lead_minutes": (0, 1440)}
    for k, (lo, hi) in ints.items():
        v = rules.get(k)
        if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
            raise ConfigError("config.yaml autobook.{} must be a whole number "
                             "from {} to {} (got {!r})".format(k, lo, hi, v))
    if not isinstance(rules.get("enabled", True), bool):
        raise ConfigError("config.yaml autobook.enabled must be true or false")
    names = [r["name"] for r in rules["classes"]]
    if len(set(names)) != len(names):
        raise ConfigError("config.yaml autobook.classes has a duplicate name")


def load_state(path=STATE_FILE):
    state = {}
    if path.exists():
        state = json.loads(path.read_text())
    state.setdefault("bookings", {})    # class id -> attempt record
    state.setdefault("problems", {})    # key -> {first, last, count,
                                        #         message, resolved?}
    state.setdefault("phone_only", {})  # service key -> {name, status,
                                        #   since, checked}
    state.setdefault("signin_pause", {})
    state.setdefault("last_watch", "")
    state.pop("alerts", None)  # email throttle, before emails went (Dec 2026)
    return state


def _problem_time(p):
    return max(p.get("last", ""), p.get("resolved", ""))


def save_state(state, path=STATE_FILE, now=None):
    now = now or _now()
    cutoff = (now - timedelta(days=21)).strftime("%Y-%m-%d")
    state["bookings"] = {k: v for k, v in state["bookings"].items()
                         if v.get("date", "9999") >= cutoff}
    old = (now - timedelta(days=PROBLEM_KEEP_DAYS)).isoformat()
    state["problems"] = {k: v for k, v in state["problems"].items()
                         if _problem_time(v) >= old}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n")
    tmp.replace(path)


def merge_states(ours, theirs):
    """Combine two versions of the state file (used when a push races
    another run). Per class, the record that commits Beth wins, then the
    newer one; problems and phone-only notes keep the newer record; the
    newer sign-in pause wins."""
    rank = {r: i for i, r in enumerate(
        ("blocked", "failed", "maybe-booked", "booked-by-beth", "booked"))}
    # The ones that may be tried again: the latest try counts
    rank.update(dict.fromkeys(("error", "unavailable", "phone-only"), -0.5))
    key = lambda r: (rank.get(r.get("result"), -1), r.get("attempts", 0),
                     r.get("at", ""))
    out = {"bookings": dict(theirs["bookings"]),
           "problems": dict(theirs.get("problems") or {}),
           "phone_only": dict(theirs.get("phone_only") or {}),
           "signin_pause": theirs.get("signin_pause") or {}}
    for cid, rec in ours["bookings"].items():
        old = out["bookings"].get(cid)
        if old is None or key(rec) > key(old):
            out["bookings"][cid] = rec
    for k, p in (ours.get("problems") or {}).items():
        old = out["problems"].get(k)
        if old is None or _problem_time(p) > _problem_time(old):
            out["problems"][k] = p
    for k, p in (ours.get("phone_only") or {}).items():
        old = out["phone_only"].get(k)
        if old is None or p.get("checked", "") > old.get("checked", ""):
            out["phone_only"][k] = p
    mine = ours.get("signin_pause") or {}
    if mine.get("since", "") > out["signin_pause"].get("since", ""):
        out["signin_pause"] = mine
    for k in ("last_watch", "last_run"):
        out[k] = max(ours.get(k, ""), theirs.get(k, ""))
    out["mail"] = max(ours.get("mail") or {}, theirs.get("mail") or {},
                      key=lambda m: m.get("tried", ""))
    return out


def service_key(cls):
    """Which kind of class this is to Mindbody (its "service"): what
    "can't be purchased online" applies to. Every Aquacise session,
    whoever teaches it, is one service."""
    return cls.get("service_id") or "name:" + " ".join(
        (cls.get("name") or "").lower().split())


def phone_only(state, cls, now):
    """Mindbody said to call for this kind of class, and it isn't time
    to try it online again yet."""
    p = state.get("phone_only", {}).get(service_key(cls))
    return bool(p) and p.get("status") == "phone-only" and \
        p.get("checked", "") > (now - timedelta(
            days=PHONE_ONLY_RECHECK_DAYS)).isoformat()


def phone_only_services(path=STATE_FILE):
    """Service keys Mindbody says Beth must call for; gcal_sync shows
    "call to sign up" on those classes."""
    try:
        return {k for k, p in load_state(path)["phone_only"].items()
                if p.get("status") == "phone-only"}
    except Exception as e:
        log.warning("Couldn't read %s: %s", path, e)
        return set()


def booked_class_ids(path=STATE_FILE):
    """Mindbody class ids the bot booked and Mindbody confirmed ("You're
    booked!"); gcal_sync marks them ✅. Classes Beth booked herself, or
    may hold, aren't claimed."""
    try:
        return {k for k, v in load_state(path)["bookings"].items()
                if v.get("result") == "booked"}
    except Exception as e:
        log.warning("Couldn't read %s: %s", path, e)
        return set()


# =========================================================================
# Choosing what to book (pure functions: see test_autobook.py)
# =========================================================================

# Why not, in the public log: the real reason can say what's on her calendar
NOT_NOW = "not booking (the daily limits, or her calendar)"

_GENERIC_WORDS = {"class", "club", "with", "and", "the", "for", "aqua",
                  "new", "apt"}


def _sig_words(text):
    return {w for w in re.findall(r"[a-z]+", (text or "").lower())
            if len(w) >= 3 and w not in _GENERIC_WORDS}


def class_type(cls, rules):
    """The autobook rule name this Mindbody class falls under, or None."""
    if cls.get("is_club") or cls.get("cancelled"):
        return None
    name = re.sub(r"\s+", " ", cls.get("name") or "").lower()
    if any(x in name for x in rules["exclude"]):
        return None
    instructor = re.sub(r"\s+", " ", cls.get("instructor") or "").lower()
    for rule in rules["classes"]:
        if rule["name"] not in name:
            continue
        if rule["instructor"] and not re.search(
                r"\b{}\b".format(re.escape(rule["instructor"])), instructor):
            continue
        return rule["name"]
    return None


def summary_type(summary, rules):
    """Class type of one of Beth's own calendar entries (e.g. the
    " Aqua: Aquacise" the Mindbody app adds when she books)."""
    text = re.sub(r"\s+", " ", summary or "").lower()
    for rule in rules["classes"]:
        if rule["name"] in text:
            return rule["name"]
    return None


def is_class_event(ev, rules, day_classes):
    """Is this entry on Beth's calendar a fitness class (any kind)? Either
    it names a class she likes, or it lines up with a Tice Creek class
    on the schedule (same time, a shared name word)."""
    text = re.sub(r"\s+", " ", ev["summary"]).lower()
    if summary_type(text, rules) or any(k in text for k in rules["include"]):
        return True
    words = _sig_words(text)
    for c in day_classes:
        if abs((_dt(c["start_iso"]) - ev["start"]).total_seconds()) <= \
                SAME_CLASS_MINUTES * 60 and words & _sig_words(c["name"]):
            return True
    return False


def spots_left(cls):
    """Spots left for online sign-up. Mindbody's own count when it gives
    one: capacity - registered is often wrong both ways (the gym keeps
    spots for phone sign-ups and registers past capacity)."""
    if cls.get("online_left") is not None:
        return cls["online_left"]
    return cls["capacity"] - cls["registered"]


def bookable_now(cls, rules, now):
    """Open for sign-up with a real free spot, at/after 11 AM, and far
    enough ahead for Beth to notice. Says nothing about *when* to book."""
    if not cls.get("bookable") or cls.get("cancelled"):
        return False
    if cls.get("bookable_online") is False:
        return False  # Mindbody: "Book by phone or in studio"
    if cls["capacity"] <= 0 or spots_left(cls) < 1:
        return False
    if cls.get("online_left") is None and spots_left(cls) > cls["capacity"]:
        return False
    start = _dt(cls["start_iso"])
    if start.hour < rules["earliest_hour"]:
        return False
    return start - now >= timedelta(minutes=rules["min_lead_minutes"])


def due_reason(cls, rules, now):
    """Why this class should be booked now, or None. Doesn't look at
    Beth's calendar: plan() does that."""
    if not bookable_now(cls, rules, now):
        return None
    start = _dt(cls["start_iso"])
    last_day = now.date() + timedelta(days=rules["book_days_ahead"])
    if start.date() <= last_day:
        return "day before" if start.date() > now.date() else "today"
    left = spots_left(cls)
    if left <= rules["max_spots_left"]:
        return "{} left".format(left)
    return None


def _overlaps(start, end, busy, buffer):
    pad = timedelta(minutes=buffer)
    for b_start, b_end, _ in busy:
        if start < b_end + pad and b_start < end + pad:
            return True
    return False


def day_commitments(date, state, events, rules, day_classes=()):
    """What Beth already has on `date`: (taken, busy).

    taken: [(type or None, start)] every class she has that day: ours
           (including failed attempts, which may have gone through) and
           her own (any class, typed when it's one of the auto-book
           types), de-duplicated (the Mindbody app may add its own entry
           for a class we booked). len(taken) is the day's class count.
    busy:  [(start, end, label)] everything she's committed to that
           touches the day, including multi-day events.
    day_classes: the schedule for that date, to recognise her own class
           entries and drop bookings the gym has since cancelled.
    """
    taken, busy = [], []
    day_start = _dt(date)
    day_end = day_start + timedelta(days=1)
    cancelled = {c["mindbody_id"] for c in day_classes if c.get("cancelled")}

    def _add_taken(ctype, start):
        for i, (t, s) in enumerate(taken):
            if abs((s - start).total_seconds()) <= SAME_CLASS_MINUTES * 60 \
                    and (t == ctype or t is None or ctype is None):
                if t is None:
                    taken[i] = (ctype, s)
                return
        taken.append((ctype, start))

    for cid, rec in state["bookings"].items():
        if rec.get("date") != date or rec.get("result") not in COMMITTED:
            continue
        if cid in cancelled:
            continue  # the gym cancelled it: frees the slot
        start, end = _dt(rec["start"]), _dt(rec["end"])
        _add_taken(rec.get("type"), start)
        busy.append((start, end, rec.get("name", rec.get("type"))))
    for ev in events:
        if not (ev["start"] < day_end and ev["end"] > day_start):
            continue
        busy.append((ev["start"], ev["end"], ev["summary"]))
        if ev.get("all_day") or ev["start"] < day_start:
            continue
        if is_class_event(ev, rules, day_classes):
            _add_taken(summary_type(ev["summary"], rules), ev["start"])
    return taken, busy


def in_peak(now):
    """Sign-ups are opening (8 AM)."""
    return PEAK[0] <= (now.hour, now.minute) < PEAK[1]


def opening_now(cls, now):
    """Is it the peak, and this class (or its record) one of those whose
    sign-ups are opening?"""
    return in_peak(now) and cls["date"] == (now.date() + timedelta(
        days=tice_schedule.SIGNUP_DAYS_AHEAD)).isoformat()


def _used_up(rec):
    """No tries left outside the peak."""
    return rec.get("attempts", 1) >= {
        "error": ERROR_MAX_ATTEMPTS,
        "unavailable": UNAVAILABLE_MAX_ATTEMPTS}.get(rec.get("result"), 99)


def _retry_ok(rec, now):
    """Can a class with this attempt record be tried again now?"""
    if rec is None:
        return True
    if rec.get("result") in ("unavailable", "error"):
        at = rec.get("at", "")
        if opening_now(rec, now):
            peak = rec.get("peak") or {}
            return (peak.get("day") != now.date().isoformat() or
                    peak.get("tries", 0) < PEAK_MAX_TRIES) and at <= (
                now - timedelta(seconds=PEAK_RETRY_SECONDS)).isoformat()
        return not _used_up(rec) and at <= (now - timedelta(
            minutes=ERROR_RETRY_MINUTES if rec["result"] == "error"
            else UNAVAILABLE_RETRY_MINUTES)).isoformat()
    if rec.get("result") == "phone-only":
        # Mindbody can change its mind (Aquacise, Dec 2026), so once its
        # kind of class is due another try (phone_only), so is this one
        return rec.get("at", "") <= (now - timedelta(
            days=PHONE_ONLY_RECHECK_DAYS)).isoformat()
    # booked / failed / maybe-booked / blocked: never again (failed and
    # maybe-booked are checked instead: verify_targets)
    return False


def still_to_come(day_classes, date, rules, now, state, busy, types_taken):
    """Higher- or lower-ranked, the classes of hers on `date` that she
    could still get: {type: latest session that fits}. An early booking
    (days ahead, because it's nearly full) must leave room for the ones
    ranked above it: Zumba is booked the day before, so without this a
    UJAM that fills a week ahead would use up Zumba's place."""
    out = {}
    for c in sorted(day_classes, key=lambda c: c["start_iso"]):
        ctype = class_type(c, rules)
        if not ctype or ctype in types_taken or c.get("cancelled") or \
                c.get("bookable_online") is False or phone_only(state, c, now):
            continue
        rec = state["bookings"].get(c["mindbody_id"])
        if rec and (rec.get("result") == "blocked" or
                    rec.get("result") == "phone-only" and
                    not _retry_ok(rec, now)):
            continue
        start, end = _dt(c["start_iso"]), _dt(c["end_iso"])
        if start.hour < rules["earliest_hour"] or start - now < timedelta(
                minutes=rules["min_lead_minutes"]):
            continue
        if rec and rec.get("result") not in COMMITTED and \
                _used_up(rec):
            continue
        opens = c.get("booking_opens")
        since = now - _dt(opens) if opens else timedelta(days=1)
        if c["capacity"] <= 0:
            continue  # drop-in
        if since >= timedelta() and (spots_left(c) < 1 or (
                not c.get("bookable") and
                since > timedelta(minutes=STALE_MINUTES))):
            continue  # already full online
        if _overlaps(start, end, busy, rules["buffer_minutes"]):
            continue
        out[ctype] = (start, end, c["name"])
    return out


def _schedule_of(rule_name):
    """Which Tice Creek schedule a class type is on."""
    return "aquatics" if re.search(r"aqua|water|swim", rule_name) \
        else "group_fitness"


def plan(classes, rules, now, state, events, only_id=None, within=None,
         unread=()):
    """Classes to book now, in booking order: [(class, type, reason)].

    events: Beth's own calendar entries (and forwarded appointments) as
    {"start", "end", "summary", "all_day"} naive Pacific datetimes.
    only_id: rehearsal target; it must pass every rule except "due".
    within: also count classes this close to full as due (the 8 AM rush
    gets their carts ready; they're still confirmed only once down to
    max_spots_left).
    unread: schedules that couldn't be read just now. A class can't be
    booked early while one ranked above it may be on a schedule we
    can't see.
    """
    if within is not None:
        rules = dict(rules, max_spots_left=max(within,
                                               rules["max_spots_left"]))
    tomorrow = (now.date() + timedelta(
        days=rules["book_days_ahead"])).isoformat()
    priority = {r["name"]: i for i, r in enumerate(rules["classes"])}
    due, by_date = {}, {}
    for c in classes:
        by_date.setdefault(c["date"], []).append(c)
        ctype = class_type(c, rules)
        if not ctype:
            continue
        if only_id:
            if c["mindbody_id"] != only_id:
                continue
            reason = due_reason(c, rules, now) or (
                "requested" if bookable_now(c, rules, now) else None)
        else:
            reason = due_reason(c, rules, now)
        if not reason:
            continue
        if not _retry_ok(state["bookings"].get(c["mindbody_id"]), now):
            continue
        if not only_id and phone_only(state, c, now):
            continue  # her calendar says to call; tried every few days
        due.setdefault(c["date"], []).append((ctype, c, reason))

    targets = []
    for date in sorted(due):
        taken, busy = day_commitments(date, state, events, rules,
                                      by_date.get(date, []))
        types_taken = {t for t, _ in taken if t}
        count = len(taken)
        if count >= rules["max_per_day"]:
            log.info("  %s: %s", date, private(
                "already has {} classes".format(count), NOT_NOW))
            continue
        for rule in rules["classes"]:
            ctype = rule["name"]
            options = sorted((x for x in due[date] if x[0] == ctype),
                             key=lambda x: x[1]["start_iso"], reverse=True)
            if not options:
                continue
            if ctype in types_taken:
                log.info("  %s: %s: %s", date, ctype, private(
                    "she already has one", NOT_NOW))
                continue
            if count >= rules["max_per_day"]:
                log.info("  %s: %s: %s", date, ctype, private(
                    "due, but the day is full", NOT_NOW))
                continue
            ahead = []
            if date > tomorrow and not only_id:
                hidden = [r["name"] for r in
                          rules["classes"][:priority[ctype]]
                          if _schedule_of(r["name"]) in unread
                          and r["name"] not in types_taken]
                if hidden:
                    log.info("  %s: %s waits until the schedule with %s can "
                             "be read", date, ctype, " and ".join(hidden))
                    continue
                ahead = [(t, v) for t, v in still_to_come(
                    by_date.get(date, []), date, rules, now, state, busy,
                    types_taken).items() if priority[t] < priority[ctype]]
                if count + len(ahead) >= rules["max_per_day"]:
                    log.info("  %s: %s is due, but the day's places are kept "
                             "for %s, ranked higher", date, ctype,
                             " and ".join(sorted(t for t, _ in ahead)))
                    continue
            for _, c, reason in options:  # latest session first
                start, end = _dt(c["start_iso"]), _dt(c["end_iso"])
                if _overlaps(start, end, busy, rules["buffer_minutes"]):
                    log.info("  %s: %s: %s", date, ctype, private(
                        "the {} one clashes with something on her calendar"
                        .format(c["time"]), NOT_NOW))
                    continue
                if _overlaps(start, end, [v for _, v in ahead],
                             rules["buffer_minutes"]):
                    log.info("  %s %s %s: would clash with a class ranked "
                             "higher that she can still get", date,
                             c["time"], c["name"])
                    continue
                targets.append((c, ctype, reason))
                busy.append((start, end, c["name"]))
                types_taken.add(ctype)
                count += 1
                break
    targets.sort(key=lambda t: (t[0]["date"], priority[t[1]]))
    return targets


def verify_targets(classes, state, rules, now):
    """Bookings that may or may not have gone through, to check on
    Mindbody instead of asking anyone to: "failed" (Confirm booking was
    pressed but "You're booked!" never came) and "maybe-booked" ("can no
    longer be booked"). Sign Up on a class she holds says "You are
    already booked"; a cart means she doesn't (it's left unconfirmed).
    [(class, type, "verify")], never more than VERIFY_MAX_CHECKS per
    booking, VERIFY_EVERY_MINUTES apart, while there's time to act."""
    by_id = {c["mindbody_id"]: c for c in classes}
    since = (now - timedelta(minutes=VERIFY_EVERY_MINUTES)).isoformat()
    out = []
    for cid, rec in sorted(state["bookings"].items(),
                           key=lambda kv: kv[1].get("start", "")):
        if rec.get("result") not in ("failed", "maybe-booked"):
            continue
        if rec.get("checks", 0) >= VERIFY_MAX_CHECKS or \
                rec.get("checked_at", rec.get("at", "")) > since:
            continue
        c = by_id.get(cid)
        if not c or c.get("cancelled") or _dt(c["start_iso"]) - now < \
                timedelta(minutes=rules["min_lead_minutes"]):
            continue
        out.append((c, rec.get("type"), "verify"))
    return out


# =========================================================================
# Inputs: schedule + Beth's calendar
# =========================================================================

def fresh_class(cls):
    """This class as Tice Creek's schedule shows it right now (None if
    it's gone). Raises if the schedule can't be read."""
    classes = tice_schedule.fetch_day(cls["source"], cls["date"])
    return next((c for c in classes
                 if c["mindbody_id"] == cls["mindbody_id"]), None)


def fetch_opening(now):
    """Just the day whose sign-ups open this morning, right now:
    (classes, schedules that couldn't be read)."""
    day = (now.date() + timedelta(
        days=tice_schedule.SIGNUP_DAYS_AHEAD)).isoformat()
    out, unread = [], []
    for label in tice_schedule.SCHEDULE_PAGES:
        try:
            out += tice_schedule.fetch_day(label, day)
        except Exception as e:
            log.warning("  %s %s: %s", label, day, type(e).__name__)
            unread.append(label)
    return out, unread


def wait_for_last_spots(cls, state, rules):
    """With cls's cart ready, wait until it's nearly full. "go": press
    Confirm booking now. "yield": another class of hers needs booking
    first. "no": it isn't filling, can't be read, or no longer fits her
    day. (An unconfirmed cart lapses by itself.)"""
    deadline = time.monotonic() + PREPARED_WAIT_SECONDS
    checked = time.monotonic()
    shown, misses = None, 0
    events = _quiet(lambda: beths_events(cls["date"], cls["date"]))
    while time.monotonic() < deadline and misses < 20:
        if time.monotonic() - checked >= 120:
            rules = live_rules(rules)
            checked = time.monotonic()
            if not rules["classes"] or not rules.get("enabled", True):
                log.info("    Auto-booking was turned off")
                return "no"
        now = _now()
        classes, unread = fetch_opening(now)
        fresh = next((c for c in classes
                      if c["mindbody_id"] == cls["mindbody_id"]), None)
        if fresh is None and cls["source"] in unread:
            misses += 1
            time.sleep(PREPARED_POLL_SECONDS)
            continue
        if fresh is None or fresh.get("cancelled"):
            return "no"
        left = spots_left(fresh)
        if left != shown:
            log.info("    Cart ready; %d online spots left", left)
            shown = left
        # None left counts too: our own cart may be holding the last
        if left <= rules["max_spots_left"]:
            # Her calendar may have changed since the cart was opened
            try:
                events = beths_events(cls["date"], cls["date"])
            except Exception as e:
                log.warning("    Couldn't re-read her calendar (%s)",
                            type(e).__name__)
                misses += 5
                continue
            others = [c for c in classes if c is not fresh]
            mine = dict(fresh, online_left=max(1, left), bookable=True)
            if any(t[0] is mine for t in plan(
                    others + [mine], rules, now, dict(state, bookings={
                        k: v for k, v in state["bookings"].items()
                        if k != cls["mindbody_id"]}),
                    events, unread=unread)):
                return "go"
            if not unread:
                return "no"
            misses += 1  # can't tell without the other schedule
            time.sleep(PREPARED_POLL_SECONDS)
            continue
        if not unread and events is not None and \
                plan(classes, rules, now, state, events):
            log.info("    Another class of hers is filling; it goes first")
            return "yield"
        time.sleep(PREPARED_POLL_SECONDS)
    return "no"


def fetch_classes():
    """All Tice Creek classes. Returns (classes, errors)."""
    classes, _, errors = tice_schedule.fetch_all()
    return classes, errors


def calendar_events(items):
    """Beth's commitments from Google Calendar API items: her own events
    and forwarded appointments, not our class/movie listings. All-day
    events count only when marked busy (Google's default for all-day
    events is "free", which keeps birthdays and reminders out)."""
    from gcal_sync import ALL_PREFIXES, MANUAL_EVENT_PREFIX
    events = []
    to_local = lambda v: datetime.fromisoformat(v).astimezone(
        PACIFIC).replace(tzinfo=None)
    for item in items:
        eid = item.get("id", "")
        if eid.startswith(ALL_PREFIXES) and \
                not eid.startswith(MANUAL_EVENT_PREFIX):
            continue
        if item.get("status") == "cancelled":
            continue
        if item.get("eventType") in ("birthday", "workingLocation"):
            continue
        s, e = item.get("start", {}), item.get("end", {})
        if s.get("dateTime") and e.get("dateTime"):
            events.append({"start": to_local(s["dateTime"]),
                           "end": to_local(e["dateTime"]),
                           "summary": item.get("summary") or "",
                           "all_day": False})
        elif s.get("date") and e.get("date") and \
                item.get("transparency") != "transparent":
            events.append({"start": _dt(s["date"]), "end": _dt(e["date"]),
                           "summary": item.get("summary") or "",
                           "all_day": True})
    return events


def beths_events(first_date, last_date):
    """Beth's calendar commitments touching the two dates (inclusive)."""
    from gcal_sync import gcal_api_call, get_calendar_service
    service = get_calendar_service()
    start = _dt(first_date).replace(tzinfo=PACIFIC)
    end = _dt(last_date).replace(tzinfo=PACIFIC) + timedelta(days=1)
    items, page_token = [], None
    while True:
        resp = gcal_api_call(
            service.events().list,
            calendarId=os.environ.get("GOOGLE_CALENDAR_ID", "primary"),
            timeMin=start.isoformat(), timeMax=end.isoformat(),
            maxResults=2500, singleEvents=True, pageToken=page_token)
        items.extend(resp.get("items", []))
        page_token = resp.get("nextPageToken")
        if not page_token:
            return calendar_events(items)


# =========================================================================
# Booking (Playwright)
# =========================================================================

_UI_WORDS = None
# Public schedule words (class and instructor names) allowed in the log
_SCHEDULE_WORDS = set()


def _ui_words():
    global _UI_WORDS
    if _UI_WORDS is None:
        try:
            _UI_WORDS = {w.strip() for w in Path(
                __file__).with_name("autobook_ui_words.txt").read_text()
                .splitlines() if w.strip() and not w.startswith("#")}
        except Exception:
            _UI_WORDS = set()
    return _UI_WORDS | _SCHEDULE_WORDS


def _mask(text):
    """Make text from Mindbody's signed-in pages safe for the public
    log: only words from Mindbody's own UI vocabulary, numbers and
    prices survive; anything else (Beth's name, say) becomes "•"."""
    text = text or ""
    password = os.environ.get("MINDBODY_PASSWORD")
    if password:
        text = text.replace(password, "<password>")
    text = re.sub(r"\S+@\S+", "<email>", text)
    words = _ui_words()

    def _word(m):
        w = m.group(0)
        return w if w.lower() in words else "•"
    text = re.sub(r"[A-Za-z][A-Za-z']*", _word, text)
    return re.sub(r"\s+", " ", text).strip()


def _quiet(fn, default=None):
    try:
        return fn()
    except Exception:
        return default


def cart_verdict(text, buttons):
    """What to do on the booking cart, from its visible text and button
    labels. Returns (action, detail):

      ("booked", "")      Mindbody's "You're booked!"
      ("already", "")     she's already in the class
      ("maybe", why)      Mindbody says it can't be booked, possibly
                          because she already holds it
      ("lost", why)       someone else got the last spot
      ("lapsed", why)     her session or the cart expired
      ("phone", why)      Mindbody won't sell this kind of class to
                          her online: call to book
      ("stop", why)       something the bot must not go past
      ("retry", why)      a passing Mindbody error; nothing was booked
      ("confirm", label)  safe to press this button (free booking)
      ("wait", "")        still loading (or the page couldn't be read)
    """
    if not (text or "").strip():
        return "wait", ""  # never decide from a page we couldn't read
    if SUCCESS_RE.search(text):
        return "booked", ""
    if ALREADY_RE.search(text):
        return "already", ""
    if GONE_RE.search(text) or ALREADY_WAITLISTED_RE.search(text):
        return "maybe", "Mindbody says it can no longer be booked"
    if WAITLISTED_RE.search(text):
        return "stop", "the cart put her on a waitlist"
    if LOST_SPOT_RE.search(text):
        return "lost", "it just filled up"
    if LAPSED_RE.search(text):
        return "lapsed", "her Mindbody session expired"
    if PHONE_ONLY_RE.search(text):
        return "phone", "Mindbody says to call to book it"
    everything = text + "\n" + "\n".join(buttons)
    for pattern, why, kind in CART_STOP_PATTERNS:
        if re.search(pattern, everything, re.I):
            return kind, why
    priced = POLICY_SENTENCE_RE.sub(" ", text)
    for label in buttons:
        priced += " " + label
    amounts = [float(a.replace(",", "")) for a in MONEY_RE.findall(priced)]
    if any(a > 0 for a in amounts):
        return "stop", "it shows a price ({})".format(", ".join(
            "${:.2f}".format(a) for a in amounts if a > 0))
    for label in buttons:
        if CONFIRM_BUTTON_RE.search(label):
            if any(FORBIDDEN_BUTTON_RE.search(b) for b in buttons) and \
                    not re.search(r"confirm booking", label, re.I):
                return "stop", ("it offers a purchase or waitlist button "
                                "and no plain 'Confirm booking'")
            return "confirm", label
    if any(FORBIDDEN_BUTTON_RE.search(b) for b in buttons):
        return "stop", "it only offers a purchase or waitlist button"
    return "wait", ""


DAY_HEADING_RE = (r"^(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|"
                  r"Sunday), [A-Z][a-z]{2} \d{1,2}$")


def _day_heading(cls):
    """The schedule's heading for a class's day: "Monday, Dec 14"."""
    day = _dt(cls["start_iso"])
    return "{}, {} {}".format(day.strftime("%A"), day.strftime("%b"),
                              day.day)


# Given the rows matching a class's time and name, keep those under its
# day's heading (after it, before the next day heading in page order),
# narrow by instructor if several, and mark a single survivor.
_PICK_DAY_ROW_JS = r"""(els, a) => {
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const re = new RegExp(a.dayRe);
  const heads = [...document.querySelectorAll('body *')].filter(
    e => !e.childElementCount && re.test(norm(e.textContent)));
  const mine = heads.filter(h => norm(h.textContent) === a.heading);
  if (mine.length !== 1)
    return {error: 'Expected 1 "' + a.heading + '" heading, found ' +
                   mine.length};
  const h0 = mine[0];
  const follows = (x, y) =>
    !!(x.compareDocumentPosition(y) & Node.DOCUMENT_POSITION_FOLLOWING);
  let day = els.filter(el => follows(h0, el) && !heads.some(
    h => h !== h0 && follows(h0, h) && follows(h, el)));
  const onDay = day.length;
  if (day.length > 1 && a.instructor)
    day = day.filter(el => norm(el.innerText).toLowerCase()
                             .includes(a.instructor));
  if (day.length === 1) day[0].setAttribute('data-autobook-row', a.token);
  return {count: day.length, onDay: onDay, total: els.length};
}"""


class Booker:
    """One browser session; books classes one at a time.

    Mindbody's flow (from its widget code): Sign Up on a schedule row
    opens a new tab that signs her in and shows the cart (see
    HOSTED_URL_RE); self.page then moves to that tab, which stays signed
    in, and Sign Up on a schedule opened there goes straight to the cart
    or shows a message ("already booked", "can no longer be booked",
    "please call to schedule"). Until Dec 2026 a sign-in popup came
    first and the cart opened on the schedule's own page; both ways
    work. Only the cart's "Confirm booking" button books anything.
    """

    def __init__(self, dry_run=False, min_lead_minutes=0):
        self.dry_run = dry_run
        self.min_lead = timedelta(minutes=min_lead_minutes)
        self.signed_in = False
        self.confirm_pressed = False
        self._popups = []
        self._pw = self._browser = self.ctx = self.page = None
        self._widget_urls = {}
        self._book_label = "Sign Up"
        self._row_token = 0

    def __enter__(self):
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        try:
            self._browser = self._pw.chromium.launch()
            self.ctx = self._browser.new_context(
                viewport={"width": 1200, "height": 1000},
                user_agent=tice_schedule.UA,
                timezone_id="America/Los_Angeles", locale="en-US")
            self.ctx.set_default_timeout(30000)
            self.page = self.ctx.new_page()
            self.ctx.on("page", lambda p: self._popups.append(p)
                        if p is not self.page else None)
        except BaseException:
            # Otherwise Playwright stays half-started and every later
            # session in this process fails
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *exc):
        _quiet(lambda: self._browser.close())
        _quiet(lambda: self._pw.stop())
        self._browser = self._pw = None

    # --- helpers ---------------------------------------------------------

    def note_screen(self, page, name):
        """Log what's on screen as one public-safe line (the repo is
        public: no screenshots, Mindbody's own words only)."""
        log.info("    [%s] %s", name, self.describe(page))

    @staticmethod
    def describe(page):
        """One public-safe line: URL path (ids dropped), headings and
        buttons, masked to Mindbody's own vocabulary."""
        try:
            path = re.sub(r"[?#].*", "", page.url)
            path = re.sub(r"/[0-9a-f-]{16,}|/[A-Za-z0-9_-]*\d[A-Za-z0-9_-]{8,}",
                          "/…", path)
            heads = [h.strip() for h in page.locator(
                "h1, h2, h3, h4, h5, h6, [role=heading]").all_inner_texts()
                if h.strip()][:6]
            buttons = [b.strip() for b in page.locator("button:visible")
                       .all_inner_texts() if b.strip()][:10]
            alerts = [a.strip() for a in page.locator(
                "[role=alert], .MuiAlert-message, [data-testid=login-error]")
                .all_inner_texts() if a.strip()][:3]
            return "{} | headings: {} | buttons: {}{}".format(
                path, _mask(" / ".join(heads))[:300],
                _mask(" / ".join(buttons))[:300],
                " | message: " + _mask(" / ".join(alerts))[:300]
                if alerts else "")
        except Exception as e:
            return "(couldn't describe screen: {})".format(type(e).__name__)

    def widget_url(self, source):
        if source not in self._widget_urls:
            self._widget_urls[source] = tice_schedule.WIDGET_URL.format(
                tice_schedule.resolve_widget_id(source))
        return self._widget_urls[source]

    def open_class_row(self, cls):
        """Load the schedule, select the class's day, return its row."""
        if _quiet(self.page.is_closed, True):
            self.page, self.signed_in = self.ctx.new_page(), False
        page = self.page
        page.goto(self.widget_url(cls["source"]),
                  wait_until="domcontentloaded")
        # The gym can rename its book button ("Sign Up" on the fitness
        # schedule). The aquatics schedule leaves it blank (Nov 2026), so
        # its book button is an unlabeled filled button.
        m = re.search(r'\\?"bookButtonText\\?":\\?"([^"\\]{0,40})',
                      _quiet(page.content, ""))
        self._book_label = m.group(1).strip() if m else "Sign Up"
        page.locator("div[role=button]").first.wait_for(timeout=30000)
        # Signed in, the widget restores the session right after loading;
        # a click before that opens the sign-in popup again
        page.wait_for_timeout(4000 if self.signed_in else 1500)
        day = _dt(cls["start_iso"])
        label = re.compile(r"^\s*(Today|{})\s*{}\s*$".format(
            day.strftime("%a"), day.day))
        for _ in range(6):
            btn = page.locator("div[role=button]").filter(has_text=label)
            if btn.count():
                btn.first.click()
                break
            nxt = page.get_by_role("button", name="Next")
            if not nxt.count() or not nxt.first.is_enabled():
                raise BookingError("{} isn't in the widget's date strip"
                                   .format(cls["date"]))
            nxt.first.click()
            page.wait_for_timeout(1500)
        else:
            raise BookingError("Couldn't find {} in the widget".format(
                cls["date"]))
        # The list is headed by the selected day ("Tuesday, Oct 20"):
        # make sure it's this class's day before trusting any row.
        heading = _day_heading(cls)
        try:
            page.get_by_text(heading, exact=True).first.wait_for(
                timeout=15000)
        except Exception:
            raise BookingError("Widget didn't switch to {}".format(heading))
        return self._class_row(cls)

    def _class_row(self, cls):
        page = self.page
        words = lambda s: r"^\s*{}\s*$".format(
            r"\s+".join(re.escape(w) for w in s.split()))
        rows = (page.locator("div.MuiGrid-container")
                .filter(has=page.locator("h6", has_text=re.compile(
                    words(cls["time"]), re.I)))
                .filter(has=page.locator("h6", has_text=re.compile(
                    words(cls["name"]), re.I)))
                # Rows can nest; the innermost holds one class
                .filter(has_not=page.locator("div.MuiGrid-container")
                        .filter(has=page.locator("h6"))))
        for _ in range(20):  # the list renders a moment after the click
            if rows.count():
                break
            page.wait_for_timeout(500)
        # The list runs on past the selected day (the aquatics schedule
        # showed the next two weeks below it, Dec 2026), so the same
        # class on a later day matches too: keep only rows between this
        # day's heading and the next one, then mark the one we mean so a
        # re-render can't point the row at another day's class.
        self._row_token += 1
        token = str(self._row_token)
        found = rows.evaluate_all(_PICK_DAY_ROW_JS, {
            "dayRe": DAY_HEADING_RE, "heading": _day_heading(cls),
            "instructor": " ".join((cls.get("instructor") or "")
                                   .lower().split()),
            "token": token})
        if found.get("error"):
            raise BookingError(found["error"])
        if found["count"] != 1:
            raise BookingError(
                "Expected 1 row for {} {} {}, found {} ({} on other days)"
                .format(cls["date"], cls["time"], cls["name"],
                        found["count"], found["total"] - found["onDay"]))
        return page.locator('[data-autobook-row="{}"]'.format(token))

    @staticmethod
    def _row_button(row):
        """The label of the row's filled button (the book button, or a
        status like "Join waitlist"), or None if it has none. Never the
        instructor's name: that's a text button on pool classes, and a
        full pool row has nothing else (Dec 2026)."""
        buttons = row.locator("button.MuiButton-contained")
        if not buttons.count():
            return None
        return buttons.last.inner_text(timeout=10000).strip()

    def _row_state(self, label, row_text=""):
        """"book", "unavailable", "call-to-book" or "already", from the
        row's filled button (label), or with none (label None) from the
        status at the end of its text ("...Show Details Full"). None for
        anything else: _read_row then asks the schedule data."""
        if label is None:
            m = ROW_STATUS_END_RE.search(" ".join(row_text.split()))
            return ROW_STATUS[m.group(1).lower()] if m else None
        norm = " ".join(label.split()).lower()
        if norm == self._book_label.lower():
            return "book"
        if norm in ROW_STATUS:
            return ROW_STATUS[norm]
        if norm.startswith(ROW_STATUS_PREFIXES):
            return "unavailable"
        return None

    def _read_row(self, row, cls):
        """What the class's row offers (see _row_state). A row whose
        button or status we don't know counts as "unavailable" only if
        the schedule, read again now, agrees the class filled up or
        closed (it fills in minutes at 8 AM); otherwise the widget has
        changed (raises: retried, then a noted problem)."""
        label = self._row_button(row)
        log.info("    Row button: %s", "(none)" if label is None else
                 _mask(label)[:40] or "(blank)")
        state = self._row_state(label, _quiet(
            lambda: row.inner_text(timeout=5000), ""))
        if state:
            return state
        fresh = fresh_class(cls)
        if fresh is None or fresh.get("cancelled") or \
                not fresh.get("bookable") or spots_left(fresh) <= 0:
            log.info("    No Sign Up button: the schedule says it just "
                     "filled up or closed")
            return "unavailable"
        raise BookingError("The schedule row shows {} though the schedule "
                           "data shows {} spots: the widget may have changed"
                           .format("no Sign Up button" if label is None else
                                   "'{}' instead of '{}'".format(
                                       _mask(label)[:40], self._book_label),
                                   spots_left(fresh)))

    def _at(self, url_re, page=None):
        return bool(url_re.search(_quiet(
            lambda: (page or self.page).url, "").split("?")[0]))

    def _body(self, page=None):
        return _quiet(lambda: (page or self.page).locator("body").inner_text(
            timeout=3000), "")

    # --- sign in ---------------------------------------------------------

    def _sign_in(self, popup):
        """Sign in through the popup. Any surprise becomes a SignInError
        (pauses sign-in) so a changed page can't burn every due class."""
        try:
            self._sign_in_steps(popup)
        except SignInError:
            raise
        except Exception as e:
            if not _quiet(popup.is_closed, True):
                self.note_screen(popup, "sign-in-error")
            raise SignInError("Mindbody's sign-in page didn't behave as "
                              "expected ({})".format(type(e).__name__),
                              "stuck")

    def _closed_by_itself(self, popup, seconds):
        """Wait for the popup to close (Mindbody's sign-in cookie can
        finish the sign-in with no typing)."""
        for _ in range(seconds):
            if _quiet(popup.is_closed, True):
                return True
            try:
                popup.wait_for_event("close", timeout=1000)
                return True
            except Exception:
                pass
        return _quiet(popup.is_closed, True)

    def _hosted_sign_in(self, tab):
        """Sign in on Mindbody's own page (HOSTED_URL_RE): her email,
        then "Enter my password instead", which opens the password
        window. (Mindbody emails her a code as soon as the email goes
        in; nobody needs it.) Returns once the tab moves on."""
        email = os.environ.get("MINDBODY_EMAIL", "")
        if not email or not os.environ.get("MINDBODY_PASSWORD"):
            raise SignInError("MINDBODY_EMAIL / MINDBODY_PASSWORD not set",
                              "rejected")
        email_box = tab.locator(EMAIL_INPUT).first
        instead = tab.get_by_role("button", name=PASSWORD_INSTEAD_RE).first
        sent = asked = done = False
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            if _quiet(tab.is_closed, True):
                raise SignInError("Mindbody's sign-in tab closed", "stuck")
            if not self._at(HOSTED_URL_RE, tab):
                self.signed_in = True  # on to the cart
                return
            if self._popups and not done:
                self._sign_in(self._popups.pop(0))
                done, deadline = True, time.monotonic() + 40
                continue
            text = self._body(tab)
            if PROFILE_RE.search(text):
                self.note_screen(tab, "profile-details")
                raise SignInError("Mindbody wants Beth to fill in profile "
                                  "details before it signs her in", "stuck")
            if not done and LOCKED_RE.search(text):
                self.note_screen(tab, "sign-in-locked")
                raise SignInError("Mindbody says too many attempts / locked",
                                  "locked")
            if not asked and _quiet(instead.is_visible, False) and \
                    _quiet(instead.is_enabled, False):
                instead.click(timeout=5000)
                asked, deadline = True, time.monotonic() + 20
            elif not sent and _quiet(email_box.is_visible, False):
                email_box.fill(email, timeout=5000)
                tab.locator("button[type=submit]:visible").first.click(
                    timeout=5000)
                sent, deadline = True, time.monotonic() + 30
            tab.wait_for_timeout(250)
        self.note_screen(tab, "hosted-sign-in-stuck")
        if done:
            raise SignInError("Signed in, but Mindbody didn't go on to the "
                              "booking", "stuck")
        if OTP_RE.search(self._body(tab)):
            raise SignInError("Mindbody only took a code it emailed to Beth",
                              "otp")
        raise SignInError("Mindbody's sign-in page didn't behave as "
                          "expected", "stuck")

    def _sign_in_steps(self, popup):
        email = os.environ.get("MINDBODY_EMAIL", "")
        password = os.environ.get("MINDBODY_PASSWORD", "")
        if not email or not password:
            raise SignInError("MINDBODY_EMAIL / MINDBODY_PASSWORD not set",
                              "rejected")
        _quiet(lambda: popup.wait_for_load_state("domcontentloaded"))
        email_box = popup.locator(EMAIL_INPUT).first
        pw = popup.locator("input[type=password]")
        # A sign-in form appears (on the password step already, if the
        # email came with it), or the popup finishes by itself
        for _ in range(120):
            if _quiet(popup.is_closed, True):
                self.signed_in = True
                return
            if _quiet(pw.first.is_visible, False) or \
                    _quiet(email_box.is_visible, False):
                break
            if _quiet(lambda: popup.url, "").startswith(
                    "https://go.mindbodyonline.com/book/api/"):
                if self._closed_by_itself(popup, 15):
                    self.signed_in = True
                    return
            popup.wait_for_timeout(250)
        host = re.sub(r"^https://([^/]+).*", r"\1", _quiet(lambda: popup.url,
                                                           ""))
        if host not in ("signin.mindbodyonline.com", "go.mindbodyonline.com"):
            self.note_screen(popup, "unknown-sign-in-page")
            raise SignInError("Sign Up opened an unexpected page ({})".format(
                host), "stuck")
        # The visible submit button: an earlier step's may still be in
        # the page, hidden
        submit = lambda: popup.locator(
            "button[type=submit]:visible, "
            "button.MuiLoadingButton-root:visible").first
        if not _quiet(pw.first.is_visible, False):
            if self._email_step(popup, email_box, email, submit, pw):
                return  # remembered sign-in
        try:
            pw.first.fill(password, timeout=10000)
        except Exception:
            self.note_screen(popup, "password-field-stuck")
            raise SignInError("Mindbody's password field wouldn't take "
                              "input", "stuck")
        submit().click()

        # Success: Mindbody posts back to go.mindbodyonline.com and the
        # popup closes itself (give it up to 15 s there before closing it)
        on_go = 0
        for _ in range(45):
            if self._closed_by_itself(popup, 1):
                self.signed_in = True
                return
            if _quiet(lambda: popup.url, "").startswith(
                    "https://go.mindbodyonline.com"):
                on_go += 1
                if on_go >= 15:
                    _quiet(popup.close)
                    self.signed_in = True
                    return
                continue
            text = self._body(popup)
            if LOCKED_RE.search(text):
                self.note_screen(popup, "sign-in-locked")
                raise SignInError("Mindbody says too many attempts / locked",
                                  "locked")
            if REJECTED_RE.search(text):
                self.note_screen(popup, "sign-in-rejected")
                raise SignInError("Mindbody says the password is wrong",
                                  "rejected")
            if SIGNIN_ERROR_RE.search(text):
                self.note_screen(popup, "sign-in-error")
                raise SignInError("Mindbody's sign-in showed an error",
                                  "stuck")
            if OTP_RE.search(text) and not _quiet(lambda: popup.locator(
                    "input[type=password]:visible").count(), 0):
                self.note_screen(popup, "verification-code")
                raise SignInError("Mindbody asked for a code it emailed to "
                                  "Beth", "otp")
        self.note_screen(popup, "sign-in-stuck")
        raise SignInError("Sign-in didn't finish within 45s", "stuck")

    def _email_step(self, popup, email_box, email, submit, pw):
        """Type the email and get to the password box. True if Mindbody
        remembered her and needs no password."""
        try:
            email_box.fill(email, timeout=10000)
        except Exception:
            self.note_screen(popup, "no-email-field")
            raise SignInError("Mindbody's sign-in page has no email field",
                              "stuck")
        submit().click()

        try:
            pw.first.wait_for(timeout=30000)
        except Exception:
            if _quiet(popup.is_closed, True):
                self.signed_in = True
                return True
            text = self._body(popup)
            # Code-first sign-in: take the password route if offered
            alt = popup.get_by_text(re.compile(r"enter my password instead",
                                               re.I))
            if _quiet(alt.count, 0):
                alt.first.click()
                _quiet(lambda: pw.first.wait_for(timeout=15000))
            if not _quiet(pw.count, 0):
                self.note_screen(popup, "no-password-field")
                if LOCKED_RE.search(text):
                    raise SignInError("Mindbody says too many attempts / "
                                      "locked", "locked")
                if OTP_RE.search(text):
                    raise SignInError("Mindbody asked for a code it emailed "
                                      "to Beth", "otp")
                raise SignInError("Mindbody didn't ask for a password after "
                                  "the email", "stuck")
        return False

    # --- booking ---------------------------------------------------------

    def _click_sign_up(self, row, wait_s=20):
        """Click the row's book button (matched by its label, so a
        re-render can't redirect the click) and see what Mindbody does.
        Returns "cart", "already", "maybe", "phone-only" or "nothing"."""
        if self._book_label:
            btn = row.get_by_role("button", name=re.compile(
                r"^\s*{}\s*$".format(re.escape(self._book_label)), re.I))
        else:
            # The widget's book text is blank: the row's filled button
            # with no text (Full/Cancelled/etc. always have text)
            btn = row.locator("button.MuiButton-contained").filter(
                has_not_text=re.compile(r"\S"))
        if btn.count() != 1:
            raise BookingError("Row has {} '{}' buttons".format(
                btn.count(), self._book_label))
        # "Please call to ..." only counts if Sign Up put it there (a
        # class description on the page could say it too)
        calls = len(PHONE_ONLY_RE.findall(self._body()))
        self._popups.clear()
        btn.click()
        deadline = time.monotonic() + wait_s
        sign_ins = 0
        while time.monotonic() < deadline:
            if self._popups:
                popup = self._popups.pop(0)
                where = self._carries_booking(popup)
                if where is None:
                    # Nobody typed anything: a hiccup, not a sign-in problem
                    _quiet(popup.close)
                    raise BookingError("The booking tab didn't load")
                if where:
                    old, self.page = self.page, popup
                    _quiet(old.close)
                    calls = 0  # a new page: none of the schedule's text
                    deadline = time.monotonic() + 30
                    continue
                sign_ins += 1
                if sign_ins > 2:
                    _quiet(popup.close)
                    raise BookingError("Mindbody kept asking to sign in")
                self._sign_in(popup)
                log.info("    Signed in")
                # The widget carries on to the cart by itself
                deadline = time.monotonic() + 25
                continue
            if self._at(CART_URL_RE):
                return "cart"
            if self._at(HOSTED_URL_RE) and _quiet(self.page.locator(
                    EMAIL_INPUT).first.is_visible, False):
                sign_ins += 1
                if sign_ins > 2:
                    raise BookingError("Mindbody kept asking to sign in")
                try:
                    self._hosted_sign_in(self.page)
                except BookingError:  # (or a SignInError, which is one)
                    raise
                except Exception as e:
                    raise SignInError("Mindbody's sign-in page didn't behave "
                                      "as expected ({})".format(
                                          type(e).__name__), "stuck")
                log.info("    Signed in")
                deadline = time.monotonic() + 25
                continue
            body = self._body()
            if ALREADY_RE.search(body):
                return "already"
            if GONE_RE.search(body) or ALREADY_WAITLISTED_RE.search(body):
                return "maybe"
            if len(PHONE_ONLY_RE.findall(body)) > calls:
                return "phone-only"
            if CART_OPEN_ERROR_RE.search(body):
                raise BookingError("Mindbody couldn't open the cart")
            self.page.wait_for_timeout(300)
        return "nothing"

    def _carries_booking(self, popup):
        """Is this new page the tab the booking goes on in (True), or a
        sign-in window (False)? None if it never gets anywhere. Another
        page of Mindbody's gets 15 s to turn into one of those; then
        it's taken for the booking tab: no password goes in a page we
        don't know."""
        url = ""
        for _ in range(60):
            if _quiet(popup.is_closed, True):
                return False
            if self._at(HOSTED_URL_RE, popup) or self._at(CART_URL_RE, popup):
                return True
            url = _quiet(lambda: popup.url, "")
            if SIGNIN_WINDOW_RE.match(url):
                return False
            if url.startswith("chrome-error:"):
                return None
            _quiet(lambda: popup.wait_for_timeout(250))
        if url.startswith("https://go.mindbodyonline.com/"):
            self.note_screen(popup, "unknown-tab")
            return True
        return None

    def book(self, cls, check_only=False, ready=None):
        """Book one class, or with check_only just find out whether she
        holds it (a cart is left unconfirmed). ready: called with the
        cart open, just before Confirm booking; it waits for the right
        moment and says whether to go ahead. Returns "booked",
        "released" (ready said no),
        "already" (she has it), "maybe" (Mindbody refused in a way that
        may mean she has it), "unavailable" (filled up), "phone-only"
        (Mindbody won't sell her this kind of class online: call),
        "call-to-book" (this session's row says to call), "not-held"
        (check_only: Sign Up opened a cart) or "dry-run". Raises
        BookingError."""
        self.confirm_pressed = False
        self._class_start = _dt(cls["start_iso"])
        _SCHEDULE_WORDS.update(w.lower() for w in re.findall(
            r"[A-Za-z][A-Za-z']*", "{} {}".format(
                cls.get("name", ""), cls.get("instructor", ""))))
        if self._too_soon():
            return "unavailable"
        row, state = self._find_row(cls)
        if state != "book":
            return state
        was_signed_in = self.signed_in
        outcome = self._click_sign_up(row)
        # Signed out, Mindbody opens a cart whoever asks. Only signed in
        # does Sign Up say "You are already booked", so a check asks again
        asks_again = check_only and outcome == "cart" and not was_signed_in
        if asks_again or (outcome == "nothing" and not was_signed_in and
                          self.signed_in):
            # (or: signed in, but the widget didn't carry on)
            row, state = self._find_row(cls)
            if state != "book":
                return state
            outcome = self._click_sign_up(row)
        log.info("    After Sign Up: %s", outcome)
        if outcome in ("already", "maybe", "phone-only"):
            self.note_screen(self.page, outcome)
            return outcome
        if outcome != "cart":
            self.note_screen(self.page, "no-cart")
            raise BookingError("Sign Up didn't lead to a booking cart")
        if check_only:
            log.info("    A cart opened, so she doesn't hold it; leaving it "
                     "unconfirmed")
            return "not-held"
        return self._checkout(ready)

    def _find_row(self, cls):
        """The class's schedule row and what it offers (see _read_row).
        Right after 8:00 the page can be a copy from before sign-ups
        opened: if the schedule says otherwise, load it again."""
        for again in (True, True, False):
            row = self.open_class_row(cls)
            state = self._read_row(row, cls)
            if state != "unavailable" or not again or not \
                    STALE_LABEL_RE.match(self._row_button(row) or ""):
                break
            fresh = _quiet(lambda: fresh_class(cls))
            if not fresh or not fresh.get("bookable") or \
                    spots_left(fresh) < 1:
                break
            log.info("    That page is out of date; loading it again")
        return row, state

    def _too_soon(self):
        if self.min_lead and self._class_start - _now() < self.min_lead:
            log.info("    Now too close to class time; skipping")
            return True
        return False

    def _read_cart(self):
        """(verdict, detail, text, buttons) for the cart as it is now;
        ("wait", ...) when it can't be read reliably."""
        page = self.page
        card = _quiet(lambda: page.locator(CARD_SELECTOR).count(), None)
        if card is None:
            return "wait", "", "", []
        if card:
            return "stop", "it asks for a payment card", "", []
        text = self._body()
        buttons = _quiet(lambda: [b.strip() for b in page.locator(
            "button:visible").all_inner_texts() if b.strip()], None)
        if buttons is None:
            return "wait", "", text, []
        action, detail = cart_verdict(text, buttons)
        return action, detail, text, buttons

    def _checkout(self, ready=None):
        """On the cart: press "Confirm booking" if (and only if) it's a
        free booking (and ready() says it's time), then wait for "You're
        booked!"."""
        page = self.page
        last, steady = None, 0
        confirms = 0
        deadline = time.monotonic() + CART_WAIT_SECONDS
        while time.monotonic() < deadline:
            page.wait_for_timeout(1000)
            action, detail, text, buttons = self._read_cart()
            steady = steady + 1 if (action, detail) == last else 1
            if steady == 1:
                self.note_screen(page, "cart-{}".format(action))
                last = (action, detail)
            if action == "booked":
                return "booked"
            if steady < 2:
                continue  # the cart passes through other steps on the way
            if action in ("already", "maybe"):
                return action
            if action == "phone":
                return "phone-only"
            if action in ("lost", "lapsed"):
                self.confirm_pressed = False  # definitely not booked
                if action == "lost":
                    return "unavailable"
                raise BookingError("Stopped: {}".format(detail))
            if action in ("stop", "retry"):
                raise BookingError(
                    "Stopped: {}".format(detail),
                    "blocked" if action == "stop" else "error")
            if action != "confirm" or self.confirm_pressed:
                confirms = 0
                continue
            # Press only on a steady, enabled button: the same "confirm"
            # verdict twice in a row, re-checked right before the click
            confirms += 1  # (steady already means twice in a row)
            btn = page.get_by_role("button", name=re.compile(
                r"^\s*{}\s*$".format(re.escape(detail)), re.I)).first
            if not _quiet(btn.is_enabled, False):
                continue
            if self.dry_run:
                log.info("    DRY RUN: would press '%s'; stopping", detail)
                return "dry-run"
            if ready is not None:
                if ready() != "go":
                    return "released"
                ready = None
                deadline = time.monotonic() + CART_WAIT_SECONDS
            again = self._read_cart()
            if again[:2] != (action, detail) or self._too_soon():
                confirms = 0
                continue
            log.info("    Pressing '%s'", detail)
            try:
                btn.click(trial=True, timeout=3000)  # clickable right now?
            except Exception:
                confirms = 0
                continue
            self.confirm_pressed = True
            # From here it may have booked, even if the click "fails" (it
            # times out if the next page is slow to load)
            _quiet(lambda: btn.click(timeout=3000, no_wait_after=True))
            deadline = time.monotonic() + BOOKED_WAIT_SECONDS
        self.note_screen(page, "cart-timeout")
        raise BookingError("No 'You're booked!' after pressing Confirm "
                           "booking" if self.confirm_pressed else
                           "The cart never offered 'Confirm booking'")


# =========================================================================
# Sign-in pause (protects Beth's account from repeated bad logins)
# =========================================================================

def credentials_fingerprint(reset=0):
    """Changes whenever MINDBODY_EMAIL/PASSWORD (or config.yaml's
    autobook.signin_reset) change, without revealing them: an HMAC keyed
    by the (secret) service-account key, so the public state file can't
    be used to guess the password."""
    key = os.environ.get("GOOGLE_SERVICE_ACCOUNT_KEY", "")
    msg = "{}\0{}\0{}".format(os.environ.get("MINDBODY_EMAIL", ""),
                              os.environ.get("MINDBODY_PASSWORD", ""), reset)
    return hmac.new(key.encode(), msg.encode(), hashlib.sha256) \
        .hexdigest()[:16]


def signin_paused(state, now, reset=0):
    """Reason sign-in is paused, or None."""
    p = state.get("signin_pause") or {}
    if not p:
        return None
    if p.get("fingerprint") != credentials_fingerprint(reset):
        return None  # credentials (or the reset knob) changed: try again
    if p.get("until") and _dt(p["until"]) <= now:
        return None
    return p.get("reason", "sign-in problem")


def pause_signin(state, err, now, reset=0):
    """Pause sign-in after a failure. A wrong password stays paused until
    the secret changes; other problems pause 6-24 h, three times longer
    on each repeat, and stay paused after SIGNIN_MAX_REPEATS."""
    prev = state.get("signin_pause") or {}
    fp = credentials_fingerprint(reset)
    count = prev.get("count", 1) + 1 if (
        prev.get("kind") == err.kind and prev.get("fingerprint") == fp) else 1
    hours = SIGNIN_PAUSE_HOURS.get(err.kind)
    until = ""
    if hours and count < SIGNIN_MAX_REPEATS:
        until = (now + timedelta(hours=hours * 3 ** (count - 1))).isoformat()
    state["signin_pause"] = {
        "fingerprint": fp, "reason": str(err), "kind": err.kind,
        "count": count, "since": now.isoformat(), "until": until}


RESET_HELP = (" To try again sooner without changing the password, change "
              "autobook.signin_reset in config.yaml to any new number.")
SIGNIN_HELP = {
    "rejected": ("Mindbody rejected Beth's password, so booking is paused "
                 "until the MINDBODY_PASSWORD secret changes (retrying could "
                 "lock her account): gh secret set MINDBODY_PASSWORD."),
    "otp": ("Mindbody asked for a code it emailed to Beth, so sign-in is "
            "paused a day (longer if it repeats, then until reset)."
            + RESET_HELP),
    "locked": ("Mindbody said too many attempts or a locked account, so "
               "sign-in is paused a day (longer if it repeats)."
               + RESET_HELP),
    "stuck": ("Mindbody's sign-in page didn't behave as expected (it may "
              "have changed), so sign-in is paused 6 hours (longer if it "
              "repeats)." + RESET_HELP),
}


# =========================================================================
# Main
# =========================================================================

def _describe(cls):
    left = cls.get("online_left")
    return "{} {} {} {} w/ {} ({}/{} registered{})".format(
        cls["day"][:3], cls["date"], cls["time"], cls["name"],
        cls.get("instructor") or "?", cls["registered"], cls["capacity"],
        "" if left is None else ", {} online left".format(left))


def _record(state, cls, ctype, result, error=""):
    """Note an attempt. The state file is public: `error` must be our
    own short message, never page text."""
    old = state["bookings"].get(cls["mindbody_id"]) or {}
    now, attempts, peak = _now(), old.get("attempts", 0), {}
    if opening_now(cls, now):  # quick tries, counted separately
        day, was = now.date().isoformat(), old.get("peak") or {}
        peak = {"peak": {"day": day, "tries": 1 + (
            was.get("tries", 0) if was.get("day") == day else 0)}}
    else:
        attempts += 1
    state["bookings"][cls["mindbody_id"]] = {
        "date": cls["date"], "type": ctype, "name": cls["name"],
        "time": cls["time"], "start": cls["start_iso"],
        "end": cls["end_iso"], "result": result, "at": now.isoformat(),
        "attempts": attempts, **peak,
        **({"error": _mask(error)[:160]} if error else {})}


def _note_phone_only(state, cls, now):
    """Mindbody won't sell Beth this kind of class online: her calendar
    says to call, and the bot tries it online again in a few days."""
    key = service_key(cls)
    old = state["phone_only"].get(key) or {}
    stamp = now.isoformat(timespec="seconds")
    if old.get("status") != "phone-only":
        log.warning("  Mindbody says to call for %s: her calendar will say "
                    "to call, and the bot will try online again in %d days",
                    cls["name"], PHONE_ONLY_RECHECK_DAYS)
        old = {"since": stamp}
    state["phone_only"][key] = {"name": cls["name"], "status": "phone-only",
                                "since": old["since"], "checked": stamp}


def _note_online(state, cls, now):
    """It booked online: stop saying to call for this kind of class."""
    p = state["phone_only"].get(service_key(cls))
    if p and p.get("status") == "phone-only":
        p.update(status="online", checked=now.isoformat(timespec="seconds"))
        log.info("  %s books online again", cls["name"])


def _checked(state, cls, outcome, now):
    """Record a check on a booking that may or may not have gone
    through: "held" (Mindbody says she's booked: it gets the ✅), "not
    held" (it didn't go through: the rules may book it again) or
    "unknown" (a problem once the checks run out)."""
    cid = cls["mindbody_id"]
    rec = state["bookings"].get(cid)
    if rec is None:
        return  # pruned meanwhile: nothing left to settle
    rec["checks"] = rec.get("checks", 0) + 1
    rec["checked_at"] = now.isoformat()
    log.info("  Check: %s", outcome)
    if outcome == "held":
        rec.update(result="booked", verified=now.isoformat())
    elif outcome == "not held":
        rec.update(result="error", error="checked: not booked")
    elif rec["checks"] >= VERIFY_MAX_CHECKS:
        problem(state, "unsure:" + cid, "Can't tell whether {} went "
                "through ({} checks); it counts toward that day's classes"
                .format(_describe(cls), rec["checks"]), now)
        return
    else:
        return
    resolved(state, "book:" + cid, now)
    resolved(state, "unsure:" + cid, now)


# What a check (book(check_only=True)) says about a booking that may or
# may not have gone through
CHECK_OUTCOME = {"already": "held", "not-held": "not held",
                 "phone-only": "not held"}


def _after(state, cls, ctype, result, check, now=None):
    """Record what booking (or checking) one class found."""
    now = now or _now()
    cid = cls["mindbody_id"]
    if check:
        _checked(state, cls, CHECK_OUTCOME.get(result, "unknown"), now)
        if result == "phone-only":
            _note_phone_only(state, cls, now)
        return
    if result == "booked":
        _record(state, cls, ctype, "booked")
        _note_online(state, cls, now)
    elif result == "already":
        _record(state, cls, ctype, "booked-by-beth")
    elif result == "maybe":
        # Counts toward the day (she may hold it); a later run checks
        _record(state, cls, ctype, "maybe-booked")
    elif result in ("phone-only", "call-to-book"):
        _record(state, cls, ctype, "phone-only")
        if result == "phone-only":
            _note_phone_only(state, cls, now)
    elif result == "unavailable":
        _record(state, cls, ctype, "unavailable")
    else:
        return
    resolved(state, "book:" + cid, now)


def find_opening_targets(state, rules, now, rush):
    """During the peak: classes opening this morning that are down to
    their last spots, or else one close enough to get its cart ready
    ("prepare"). rush: this morning's {"released": ids whose cart wasn't
    needed, "reads": how many worked, "misses": how many didn't}."""
    classes, unread = fetch_opening(now)
    rush["misses" if unread else "reads"] += 1
    mine = [c for c in classes if class_type(c, rules)]
    for c in sorted(mine, key=lambda c: c["start_iso"]):
        log.info("  %s  %s", _describe(c), due_reason(c, rules, now) or "")
    near = dict(rules, max_spots_left=PREPARE_SPOTS)
    if not any(due_reason(c, near, now) for c in mine):
        return []
    day = mine[0]["date"]
    events = beths_events(day, day)
    due = plan(classes, rules, now, state, events, unread=unread)
    if due:
        return due
    return [(c, t, "prepare") for c, t, _ in plan(
        classes, rules, now, state, events, within=PREPARE_SPOTS,
        unread=unread) if c["mindbody_id"] not in rush["released"]][:1]


def find_targets(state, rules, now, only_id=None):
    """What to do now: bookings to check on (verify_targets), then the
    classes to book (plan)."""
    classes, errors = fetch_classes()
    for label in tice_schedule.SCHEDULE_PAGES:
        if label in errors:
            log.error("Schedule %s failed: %s", label, errors[label])
            problem(state, "schedule:" + label, "Couldn't read the Tice "
                    "Creek {} schedule, so its classes can't be booked: {}"
                    .format(label, errors[label][:200]), now)
        else:
            resolved(state, "schedule:" + label, now)
        # Without its last day, classes that fill at 8 AM go unseen
        if label in tice_schedule.gaps:
            problem(state, "days:" + label, "Couldn't read the last day of "
                    "the {} schedule (the one whose sign-ups open next): {}"
                    .format(label, tice_schedule.gaps[label][:160]), now)
        elif label not in errors:
            resolved(state, "days:" + label, now)
    mine = [c for c in classes if class_type(c, rules)]
    log.info("Beth's auto-book classes on the schedule:")
    for c in sorted(mine, key=lambda c: c["start_iso"]):
        log.info("  %s  %s%s", _describe(c), due_reason(c, rules, now) or "",
                 " (call to book)" if phone_only(state, c, now) else "")
    checks = [] if only_id else verify_targets(classes, state, rules, now)
    candidates = [c for c in mine if due_reason(c, rules, now)
                  or c["mindbody_id"] == only_id]
    if not candidates:
        return checks
    dates = sorted(c["date"] for c in candidates)
    events = beths_events(dates[0], dates[-1])
    return checks + plan(classes, rules, now, state, events, only_id=only_id,
                         unread=tuple(errors))


class _Session:
    """close() for contextlib.closing: ends a Booker's browser."""

    def __init__(self, booker):
        self.close = lambda: booker.__exit__(None, None, None)


def book_all(state, targets, dry_run, rules, rush=None):
    """Book each target in one browser session ("verify" targets are
    only checked, never booked; "prepare" ones wait with the cart open:
    see find_opening_targets)."""
    reset = rules.get("signin_reset", 0)
    paused = signin_paused(state, _now(), reset)
    if paused:
        log.warning("Sign-in is paused (%s); not booking", paused)
        problem(state, "signin", "Classes are due but sign-in is paused: "
                "{}. {}".format(paused, SIGNIN_HELP.get(
                    state["signin_pause"].get("kind"), "")))
        return
    try:
        session = Booker(dry_run=dry_run,
                         min_lead_minutes=rules["min_lead_minutes"])
        session.__enter__()
    except Exception as e:
        log.error("The browser wouldn't start (%s)\n%s", type(e).__name__,
                  _where(e))
        problem(state, "browser", "The booking browser wouldn't start ({})"
                .format(type(e).__name__))
        save_state(state)
        return
    resolved(state, "browser")
    with contextlib.closing(_Session(session)):
        booker = session
        for cls, ctype, reason in targets:
            check = reason == "verify"
            log.info("%s %s [%s]%s", "Checking" if check else "Booking",
                     _describe(cls), reason, " (dry run)" if dry_run else "")
            answer = []  # what the wait with an open cart came to

            def wait(c=cls):
                answer.append(wait_for_last_spots(c, state, rules))
                return answer[-1]
            try:
                result = booker.book(cls, check_only=check,
                                     ready=wait if reason == "prepare"
                                     else None)
                if result == "maybe" and answer and \
                        not booker.confirm_pressed:
                    result = "unavailable"  # it filled with her cart open
                if answer == ["no"] and rush is not None:
                    rush["released"].add(cls["mindbody_id"])
            except SignInError as e:
                log.error("  Sign-in failed: %s", e)
                if not dry_run:  # (whoever ran it is reading the log)
                    pause_signin(state, e, _now(), reset)
                    problem(state, "signin", "{}. {}".format(
                        e, SIGNIN_HELP.get(e.kind, "")))
                    save_state(state)
                return
            except Exception as e:
                ours = isinstance(e, BookingError)
                msg = str(e) if ours else "{} ({})".format(
                    type(e).__name__, _mask(str(e).split("\n")[0])[:120])
                log.error("  %s: %s", "Check failed" if check else
                          "Booking failed", _mask(msg)[:300])
                if not ours:
                    log.error("  Where:\n%s", _where(e))
                if dry_run:
                    continue
                if check:
                    _checked(state, cls, "unknown", _now())
                else:
                    result = ("failed" if booker.confirm_pressed else
                              "blocked" if getattr(e, "kind", "") == "blocked"
                              else "error")
                    _record(state, cls, ctype, result,
                            msg if ours else type(e).__name__)
                    problem(state, "book:" + cls["mindbody_id"], "{} {}: {}"
                            .format({"failed": "Pressed Confirm booking but "
                                     "never saw \"You're booked!\" (a later "
                                     "run checks) for",
                                     "blocked": "Mindbody wanted something "
                                     "the bot won't do (not retried) for",
                                     "error": "Couldn't book (will retry)"}
                                    [result], _describe(cls), msg[:160]),
                            gave_up=result == "blocked" or
                            result == "error" and _used_up(
                                state["bookings"][cls["mindbody_id"]]))
                save_state(state)
                continue
            log.info("  Result: %s", result)
            if not dry_run:
                _after(state, cls, ctype, result, check)
            save_state(state)
        if booker.signed_in:
            resolved(state, "signin")
            # So "repeats" are failures in a row
            state["signin_pause"] = {"since": _now().isoformat()}


def run_once(args, state, rules, rush=None):
    """Check once and book what's due. True if --check left something
    for the booking step (which may yet crash). rush (the peak only): look just
    at the day that's opening (see find_opening_targets)."""
    now = _now()
    if rush is not None:
        targets = find_opening_targets(state, rules, now, rush)
        if targets:
            rush["sessions"] += 1
            if rush["sessions"] > PEAK_MAX_SESSIONS:
                log.warning("Enough tries for one morning")
                return
    else:
        targets = find_targets(state, rules, now, only_id=args.class_id)
    if args.class_id:
        targets = [t for t in targets if t[0]["mindbody_id"] == args.class_id]
        if not targets:
            log.error("Class %s isn't one the rules would book (not one of "
                      "her classes, before 11 AM, too soon, full, or it "
                      "clashes/exceeds the day's limits)", args.class_id)
            return
    if args.dry_run:
        targets = [t for t in targets if t[2] != "verify"][:1]
    if not targets:
        log.info("Nothing to book or check.")
        return
    for cls, ctype, reason in targets:
        log.info("%s: %s [%s]", "To check" if reason == "verify" else "Due",
                 _describe(cls), reason)
    if args.check:
        out = os.environ.get("GITHUB_OUTPUT")
        if out:
            with open(out, "a") as f:
                f.write("targets={}\n".format(len(targets)))
        return True
    book_all(state, targets, args.dry_run, rules, rush)


def _at(now, hm):
    return now.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0)


def watching_now(now):
    """True from 3:00 to 8:40 AM Pacific: stay up for the 8 AM opening."""
    return _at(now, WATCH_FROM) <= now < _at(now, WATCH_UNTIL)


def push_state():
    """Commit and push autobook_state.json right away (CI only), so a
    booking made early in a long watch isn't lost if the job dies.
    Returns True when pushed (or not in CI)."""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return True
    import subprocess
    try:
        return subprocess.run(["bash", "autobook_push_state.sh"],
                              check=False, timeout=240).returncode == 0
    except Exception as e:
        log.warning("Couldn't push state mid-run: %s", type(e).__name__)
        return False


def live_rules(current):
    """config.yaml as it is on GitHub now (CI only), so turning
    auto-booking off stops a morning watch that's already running.
    Falls back to `current` if it can't be read."""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return current
    import subprocess
    try:
        subprocess.run(["git", "fetch", "-q", "origin", "main"], check=True,
                       timeout=60)
        text = subprocess.run(["git", "show", "origin/main:config.yaml"],
                              check=True, timeout=30, capture_output=True,
                              text=True).stdout
        rules = load_rules(text=text)
    except Exception as e:
        log.warning("Couldn't re-read config.yaml from GitHub (%s); keeping "
                    "the rules I have", type(e).__name__)
        return current
    if os.environ.get("GH_TOKEN") and os.environ.get("GITHUB_REPOSITORY"):
        try:
            state = subprocess.run(
                ["gh", "api", "repos/{}/actions/workflows/autobook.yml".format(
                    os.environ["GITHUB_REPOSITORY"]), "--jq", ".state"],
                check=True, timeout=30, capture_output=True,
                text=True).stdout.strip()
            if state == "disabled_manually":
                rules["enabled"] = False
        except Exception:
            pass
    return rules


def _was_off(state, now):
    """No run at all for days: someone had switched the bot off."""
    ran = state.get("last_run", "")
    return bool(ran) and ran <= (now.date() - timedelta(
        days=WATCH_MISSED_DAYS)).isoformat()


def note_missed_mornings(state, now):
    """Note each morning since the last watch that had none, once (no
    email: that's check_watch_health's). settle() clears it when the
    classes that opened that morning are over."""
    last = state.get("last_watch", "")
    if not last or _was_off(state, now):
        return
    day = max(_dt(last).date(), now.date() - timedelta(days=7))
    until = now.date() if now >= _at(now, WATCH_UNTIL) \
        else now.date() - timedelta(days=1)
    while day < until:
        day += timedelta(days=1)
        key = "missed-morning:" + day.isoformat()
        if key not in state["problems"]:
            opened = day + timedelta(days=tice_schedule.SIGNUP_DAYS_AHEAD)
            problem(state, key, "Nothing was watching at 8 AM on {:%a %b} {}, "
                    "so a class on {:%a %b} {} that filled then was missed"
                    .format(day, day.day, opened, opened.day), now)


def check_watch_health(state, now):
    """Note a problem if GitHub hasn't let an 8 AM watch run for a few
    days: popular classes are only caught then. (keep_running.py starts
    a watch whenever any workflow runs early in the morning, and has
    overnight.yml wait up to start one.)"""
    last, today = state.get("last_watch", ""), now.date().isoformat()
    was_off, state["last_run"] = _was_off(state, now), today
    if not last or was_off:
        # First run ever, or since someone switched the bot back on
        state["last_watch"] = today  # start counting
        resolved(state, "watch-missed")
        return
    note_missed_mornings(state, now)
    if now < _at(now, WATCH_UNTIL):
        return
    if last > (now.date() - timedelta(days=WATCH_MISSED_DAYS)).isoformat():
        return
    problem(state, "watch-missed", "No 8 AM watch since {}: GitHub dropped "
            "every early-morning run, so classes that fill at the 8 AM "
            "opening can't be caught".format(last), now)


def watch(args, state, rules):
    """Keep checking until 8:40 AM: every 10 min, every 20 s from 7:40,
    and every few seconds while sign-ups open (PEAK), when only the
    opening day is read, with a full check once a minute."""
    log.info("Watching until %02d:%02d Pacific", *WATCH_UNTIL)
    note_missed_mornings(state, _now())
    if _now() < _at(_now(), OPENING):  # later, it's too late to count
        state["last_watch"] = _now().date().isoformat()
        resolved(state, "watch-missed")
    unpushed = False
    rush = {"released": set(), "sessions": 0, "reads": 0, "misses": 0}
    rules_checked = full_check = time.monotonic()
    tracked = lambda: json.dumps([state["bookings"], state["signin_pause"],
                                  state["phone_only"]], sort_keys=True)
    while watching_now(_now()):
        if time.monotonic() - rules_checked >= 120:
            rules = live_rules(rules)
            rules_checked = time.monotonic()
        if not rules["classes"] or not rules.get("enabled", True):
            log.info("Auto-booking was turned off; stopping the watch")
            break
        before = tracked()
        try:
            if in_peak(_now()) and time.monotonic() - full_check < 60:
                run_once(args, state, rules, rush)
            else:
                try:
                    run_once(args, state, rules)
                finally:
                    full_check = time.monotonic()
                resolved(state, "crash")
        except Exception as e:
            _crash(state, e, "check failed")
        if not in_peak(_now()):
            _note_rush(state, rush)
            settle(state)
            if _quiet(lambda: email_problems(state, "Auto-booking")):
                unpushed = True
        save_state(state)
        if tracked() != before or unpushed:
            unpushed = not push_state()
        now = _now()
        pause = PEAK_SECONDS if in_peak(now) else \
            WATCH_FAST_SECONDS if now >= _at(now, WATCH_RUSH) \
            else WATCH_SLOW_SECONDS
        # Don't sleep through the start of the rush or the opening
        for start in (WATCH_RUSH, PEAK[0]):
            if now < _at(now, start):
                pause = min(pause, (_at(now, start) - now).total_seconds())
        time.sleep(max(1, min(pause, (_at(now, WATCH_UNTIL) - now)
                              .total_seconds())))


def _note_rush(state, rush):
    """After the peak: could the bot see the classes that opened? (A
    good read resolves everything else that would tell, so this keeps
    its own count.)"""
    if rush["misses"] > rush["reads"]:
        problem(state, "rush", "At the 8 AM opening the schedule couldn't "
                "be read ({} of {} tries), so classes that fill then were "
                "missed".format(rush["misses"],
                                rush["misses"] + rush["reads"]))
    elif rush["reads"]:
        resolved(state, "rush")
    rush["reads"] = rush["misses"] = 0


def settle(state, now=None):
    """Problems about a class are over once the class is."""
    now = now or _now()
    for key in list(open_problems(state)):
        kind, _, cid = key.partition(":")
        if kind == "missed-morning" and cid < (now.date() - timedelta(
                days=tice_schedule.SIGNUP_DAYS_AHEAD)).isoformat():
            resolved(state, key, now)
        rec = state["bookings"].get(cid)
        if kind in ("book", "unsure") and (
                rec is None or _dt(rec["start"]) < now):
            resolved(state, key, now)


def _where(e):
    """Where an exception came from: file, line and code of each frame
    (this public repo's code and its libraries), never its message."""
    return "".join(traceback.format_tb(e.__traceback__))[-1500:]


def _crash(state, e, what):
    """Something unexpected: log it and note it as a problem. Only our
    own messages go out unmasked (others could quote a signed-in page or
    a URL with her calendar id)."""
    text = str(e).split("\n")[0]
    if not isinstance(e, (BookingError, ConfigError)):
        text = _mask(text)
    text = "{}: {}".format(type(e).__name__, text)[:200]
    log.error("%s: %s\n%s", what, text, _where(e))
    problem(state, "crash", "Auto-book {}: {}".format(what, text))


def main():
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s [%(levelname)s] %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true",
                    help="only report what's due")
    ap.add_argument("--dry-run", action="store_true",
                    help="sign in and walk the flow, never confirm")
    ap.add_argument("--class-id", help="dry run against this class id")
    ap.add_argument("--watch", action="store_true",
                    help="if it's 3:00-8:40 AM Pacific, keep checking "
                         "until 8:40 (otherwise just run once)")
    ap.add_argument("--merge-state", metavar="OURS",
                    help="merge OURS into autobook_state.json and exit")
    args = ap.parse_args()
    if args.class_id:
        args.dry_run = True

    if args.merge_state:
        merged = merge_states(load_state(Path(args.merge_state)),
                              load_state())
        save_state(merged)
        return

    try:
        state = load_state()
    except Exception as e:
        # Only a hand edit can break it (the bot writes atomically), and
        # problems can't be noted without it: the one case that turns
        # the run red. Don't overwrite it.
        log.error("autobook_state.json is unreadable (%s); fix or delete it",
                  type(e).__name__)
        sys.exit(1)
    # Everything else is noted in the state file's problems, and the run
    # stays green: a red run makes GitHub email Connor every time.
    # email_problems tells him, once, when it's really broken.
    try:
        # GitHub starts a queued run even after someone turned booking
        # off, so look again (there's one behind every morning watch)
        rules = live_rules(load_rules())
        if not rules["classes"] or not rules.get("enabled", True):
            log.info("Auto-booking is turned off")
            if state.get("last_watch") or open_problems(state):
                state["last_watch"] = ""  # start counting when it's back
                for key in list(open_problems(state)):
                    resolved(state, key)
                save_state(state)
            return
        if args.watch and watching_now(_now()) and not args.dry_run:
            watch(args, state, rules)
        else:
            if not run_once(args, state, rules):
                resolved(state, "crash")
            check_watch_health(state, _now())
            check_alive(state, "sync.yml", "The calendar sync")
    except Exception as e:
        _crash(state, e, "crashed")
    _quiet(lambda: settle(state))
    if not args.dry_run:
        _quiet(lambda: email_problems(state, "Auto-booking"))
    silent = _quiet(lambda: mail_is_dead(state), False)
    _quiet(lambda: save_state(state))
    if silent:
        # The email itself fails: a red run, once a day, makes GitHub
        # tell him instead
        log.error("Something's broken and the email about it won't send "
                  "(is CALENDAR_EMAIL_PASSWORD still valid?)")
        sys.exit(1)


if __name__ == "__main__":
    main()
