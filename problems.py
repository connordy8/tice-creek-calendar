"""Problems the bots note, and the few that are worth an email.

autobook.py and scraper.py (the calendar sync) note anything that goes
wrong in their state files' "problems"; calendar_audit.py lists them.
Connor asked for no emails, and then (Dec 2026, after booking had been
down four days with nobody told) for one when the system is broken. So
email_problems sends only those (EMAIL_AFTER), once each, with a
reminder every REMIND_DAYS while it lasts. Nothing else emails.

The state files and logs are public: messages are our own words, never
page text.
"""

import json
import logging
import os
import subprocess
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

log = logging.getLogger("problems")

PACIFIC = ZoneInfo("America/Los_Angeles")
# Which problems mean "it's broken" (by the start of their key), and how
# many minutes they must have lasted: a passing hiccup isn't one
EMAIL_AFTER = {
    "signin": 0,          # can't sign in to Mindbody: nothing gets booked
    "watch-missed": 0,    # no 8 AM watch for days
    "stale:": 0,          # a workflow has stopped running
    "crash": 60,
    "browser": 60,        # the booking browser won't start
    "rush": 23 * 60,      # can't read the schedule at 8 AM, twice running
    "schedule:": 60,      # can't read Tice Creek's schedule
    "days:": 24 * 60,     # can't see the day whose sign-ups open next
    "sync:": 5 * 60,      # the calendar isn't updating (2+ syncs)
}
# One class the bot gave up on isn't an outage; this many are
FAILED_BOOKINGS = 2
# An email that couldn't be sent is tried again after this long
MAIL_RETRY_MINUTES = 60
REMIND_DAYS = 3
STALE_HOURS = 24


def private(text, instead="(hidden)"):
    """For the log: `text` only when run on your own computer. Anyone can
    read this repo's logs on GitHub, so what's on her own calendar, or in
    a forwarded email, stays out of them."""
    return instead if os.environ.get("GITHUB_ACTIONS") == "true" else text


def _now():
    return datetime.now(PACIFIC).replace(tzinfo=None)


def problem(state, key, message, now=None, gave_up=False):
    """Note that something is wrong. `message` must be our own words.
    gave_up: the bot won't try again (for one class's booking)."""
    now = (now or _now()).isoformat(timespec="seconds")
    log.warning("PROBLEM [%s] %s", key, message)
    p = state["problems"].get(key)
    if not p or p.get("resolved"):
        # Back again soon after an email about it: no second email yet
        p = {"first": now, "count": 0,
             **({"emailed": p["emailed"]} if p and p.get("emailed") else {})}
    p.update(last=now, count=p["count"] + 1, message=message[:600])
    if gave_up:
        p["gave_up"] = True
    state["problems"][key] = p


def resolved(state, key, now=None):
    """The problem `key` (if any) is over."""
    p = state["problems"].get(key)
    if p and not p.get("resolved"):
        p["resolved"] = (now or _now()).isoformat(timespec="seconds")
        log.info("Resolved: %s", key)


def open_problems(state):
    return {k: p for k, p in state.get("problems", {}).items()
            if not p.get("resolved")}


def to_email(state, now):
    """Keys of the open problems Connor should hear about now."""
    out = []
    bookings = []
    for key, p in sorted(open_problems(state).items()):
        if p.get("emailed") and datetime.fromisoformat(p["emailed"]) > \
                now - timedelta(days=REMIND_DAYS):
            continue
        if key.startswith(("book:", "unsure:")):
            if p.get("gave_up") or key.startswith("unsure:"):
                bookings.append(key)
            continue
        wait = next((m for k, m in EMAIL_AFTER.items()
                     if key.startswith(k)), None)
        if wait is not None and now - datetime.fromisoformat(p["first"]) >= \
                timedelta(minutes=wait):
            out.append(key)
    return out + (bookings if len(bookings) >= FAILED_BOOKINGS else [])


def email_problems(state, what, now=None, send=None):
    """Email Connor what's broken, if anything new is (True if one was
    sent). what: which bot. A failed send is tried again later."""
    now = now or _now()
    keys = to_email(state, now)
    if not keys:
        return False
    mail = state.setdefault("mail", {})
    if mail.get("failing") and datetime.fromisoformat(mail["tried"]) > \
            now - timedelta(minutes=MAIL_RETRY_MINUTES):
        return False
    if send is None:
        from notify import email_connor as send
    lines = []
    for k in keys:
        p = state["problems"][k]
        since = datetime.fromisoformat(p["first"])
        lines.append("- {}\n  (since {})".format(
            p["message"], since.strftime("%a %b %-d, %-I:%M %p")))
    body = ("{} for Beth's calendar has a problem it can't fix itself:\n\n"
            "{}\n\nYou'll get a reminder in {} days if it's still going. "
            "To get it fixed, open Claude Code in tice-creek-calendar and "
            "say \"fix the calendar problem\".\n".format(
                what, "\n\n".join(lines), REMIND_DAYS))
    stamp = now.isoformat(timespec="seconds")
    mail["tried"] = stamp
    if not send("{} needs attention".format(what), body):
        mail.setdefault("failing", stamp)
        return False
    mail.pop("failing", None)
    for k in keys:
        state["problems"][k]["emailed"] = stamp
    return True


def mail_is_dead(state, now=None):
    """Has something been broken for a day with every email about it
    failing? True once a day, and only in a run GitHub's own schedule
    started: a red run started by a bot doesn't email anyone."""
    now = now or _now()
    mail = state.get("mail") or {}
    if os.environ.get("GITHUB_EVENT_NAME") != "schedule" or \
            not mail.get("failing") or not to_email(state, now) or \
            now - datetime.fromisoformat(mail["failing"]) < timedelta(days=1) \
            or mail.get("red") == now.date().isoformat():
        return False
    mail["red"] = now.date().isoformat()
    return True


def check_alive(state, workflow, what, now=None):
    """Note a problem if another workflow hasn't had a good run for
    STALE_HOURS (CI only; skipped if someone turned it off by hand). The auto-booker and the
    sync watch each other: neither can report its own silence."""
    repo = os.environ.get("GITHUB_REPOSITORY")
    if os.environ.get("GITHUB_ACTIONS") != "true" or not repo or \
            not os.environ.get("GH_TOKEN"):
        return
    now = now or _now()
    gh = lambda *a: subprocess.run(["gh"] + list(a), check=True, timeout=30,
                                   capture_output=True, text=True).stdout
    key = "stale:" + workflow
    try:
        off = gh("api", "repos/{}/actions/workflows/{}".format(repo, workflow),
                 "--jq", ".state").strip() == "disabled_manually"
        runs = [r for r in json.loads(gh(
            "run", "list", "--repo", repo, "--workflow", workflow, "-L", "50",
            "--json", "createdAt,status,conclusion"))
            if r["status"] == "in_progress" or r["conclusion"] == "success"]
    except Exception as e:
        log.warning("Couldn't check %s (%s)", workflow, type(e).__name__)
        return
    if off or not runs:
        resolved(state, key, now)
        return
    last = datetime.fromisoformat(runs[0]["createdAt"].replace(
        "Z", "+00:00")).astimezone(PACIFIC).replace(tzinfo=None)
    if now - last < timedelta(hours=STALE_HOURS):
        resolved(state, key, now)
    else:
        problem(state, key, "{} hasn't had a good run since {}".format(
            what, last.strftime("%a %b %-d, %-I:%M %p")), now)
