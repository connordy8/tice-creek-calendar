#!/usr/bin/env python3
"""Keep the calendar workflows running when GitHub's scheduler doesn't.

GitHub drops most scheduled runs in this repo: in Dec 2026 the booker
got 2-4 of its ~100 daily slots, the sync 1-3 of 6, and on 18 of 30
days no booker run started early enough for the 8 AM sign-up watch. So
every workflow runs this as its last step, and any run that does happen
restarts the others when they're overdue (Pacific time):

  autobook.yml     3:00-8:30 AM: whenever no booker run is going, so a
                   watch is up for the 8 AM sign-up opening.
                   8:30 AM-10 PM: when none started in the last hour.
  sync.yml         6 AM-10 PM: when none started in the last 4 hours.
  check-email.yml  6 AM-10 PM: when none started in the last 2 hours.
  overnight.yml    9:20 PM-3 AM: whenever none is going. It waits up
                   until 3 AM and starts the booker itself (--overnight),
                   because some nights nothing else runs: on Dec 28 2026
                   GitHub started nothing from 2:09 AM to 12:47 PM, and
                   the 8 AM opening went unwatched.

It also re-enables these workflows (GitHub turns scheduled workflows off
after 60 days without commits; re-enabling resets that), but never one
someone turned off by hand, and it doesn't restart the booker while
config.yaml or a commented-out schedule has it off. It only logs
what it did.

  python keep_running.py             (in CI: GH_TOKEN with actions: write)
  python keep_running.py --dry-run   (say what it would do)
  python keep_running.py --overnight (overnight.yml: wait, then start the
                                      8 AM watch)
"""

import argparse
import json
import os
import re
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

PACIFIC = ZoneInfo("America/Los_Angeles")

# The booker's morning: any run that starts in this window watches until
# 8:40 (autobook.py WATCH_FROM / WATCH_UNTIL), so start one whenever
# none is going
MORNING = ((3, 0), (8, 30))
# The night before, one overnight.yml run waits up from here until the
# morning starts. Late enough that it gets there within GitHub's 6-hour
# job limit. All but one night in Dec 2026 (the 2nd) had a run in this
# window to start it; overnight.yml's own schedule is for such a night.
NIGHT_FROM = (21, 20)
OVERNIGHT_MINUTES = 350   # its job limit is 355
SETTLED = (3, 6)          # a short check begun before 3 is over by now
# workflow -> (first hour, last hour, minutes since its last start
# before it's overdue)
DAYTIME = {
    "autobook.yml": (8, 22, 60),
    "sync.yml": (6, 22, 240),
    "check-email.yml": (6, 22, 120),
}
WORKFLOWS = tuple(DAYTIME) + ("overnight.yml",)
# Runs that never really ran don't count as its last start
NOT_RUN = ("cancelled", "skipped", "startup_failure")
# A run queued longer than this is stuck, not "going" (GitHub glitch);
# runs waiting behind a running one don't matter: that one is going
STUCK_QUEUED = timedelta(minutes=60)


def _pacific(stamp):
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")) \
        .astimezone(PACIFIC).replace(tzinfo=None)


def is_night(now):
    hm = (now.hour, now.minute)
    return hm >= NIGHT_FROM or hm < MORNING[0]


def is_morning(now):
    return MORNING[0] <= (now.hour, now.minute) < MORNING[1]


def overdue(wf, now, runs):
    """Why `wf` should be started now, or None. now: naive Pacific
    time. runs: its recent runs as `gh run list` gives them
    ({"status", "conclusion", "createdAt", "event"}), any order."""
    for r in runs:
        if r.get("status") == "in_progress":
            return None
        if r.get("status") != "completed" and \
                now - _pacific(r["createdAt"]) < STUCK_QUEUED:
            return None  # queued: it'll start
    if wf == "overnight.yml":
        return "nobody is waiting up to start the 8 AM sign-up watch" \
            if is_night(now) else None
    started = [_pacific(r["createdAt"]) for r in runs
               if r.get("status") == "completed"
               and r.get("conclusion") not in NOT_RUN
               and r.get("event") in ("schedule", "workflow_dispatch")]
    last = max(started) if started else None
    if wf == "autobook.yml" and is_morning(now):
        return "no booker run is going for the 8 AM sign-up watch"
    first, end, minutes = DAYTIME[wf]
    if not first <= now.hour < end:
        return None
    if last is None:
        return "no recent run"
    if now - last >= timedelta(minutes=minutes):
        return "last started {} ({} min ago)".format(
            last.strftime("%-I:%M %p"), int((now - last).total_seconds() // 60))
    return None


def _gh(*args):
    return subprocess.run(["gh"] + list(args), check=True, timeout=60,
                          capture_output=True, text=True).stdout


def booking_switched_on(path=Path("config.yaml"), text=None):
    """config.yaml's autobook.enabled (on if it can't be read: the
    booker then decides for itself)."""
    try:
        import yaml
        return (yaml.safe_load(path.read_text() if text is None else text)
                or {}).get("autobook", {}).get("enabled", True) is not False
    except Exception:
        return True


def has_schedule(wf, text=None):
    """Someone parks a workflow by commenting out its cron lines."""
    try:
        text = text or (Path(".github/workflows") / wf).read_text()
    except OSError:
        return True
    return bool(re.search(r"^\s+- cron:", text, re.M))


def _now():
    return datetime.now(PACIFIC).replace(tzinfo=None)


def _recent_runs(repo, wf):
    return json.loads(_gh(
        "run", "list", "--repo", repo, "--workflow", wf, "-L", "20",
        "--json", "status,conclusion,createdAt,event"))


def _start(repo, wf):
    cmd = ["workflow", "run", wf, "--repo", repo]
    if wf == "autobook.yml":
        cmd += ["-f", "mode=auto"]  # what a scheduled run does
    _gh(*cmd)


def _booker_is_off(repo):
    """Is it turned off now, in any of the three ways (by hand on GitHub,
    in config.yaml, or by commenting out its schedule)? If GitHub can't
    say, no: the booker checks the first two itself."""
    on_main = lambda path: _gh(
        "api", "repos/{}/contents/{}".format(repo, path),
        "-H", "Accept: application/vnd.github.raw+json")
    try:
        return _gh("api", "repos/{}/actions/workflows/autobook.yml".format(
            repo), "--jq", ".state").strip() == "disabled_manually" or \
            not booking_switched_on(text=on_main("config.yaml")) or \
            not has_schedule("autobook.yml", on_main(
                ".github/workflows/autobook.yml"))
    except Exception as e:
        print("Couldn't check whether booking is on ({})".format(
            type(e).__name__))
        return False


def overnight(repo):
    """Wait until 3 AM, then get two booker runs in: one that watches for
    the 8 AM opening, and one queued behind it, which GitHub starts at
    once if the first one dies (and which otherwise just does a normal
    check at 8:40)."""
    ends = time.monotonic() + OVERNIGHT_MINUTES * 60
    left = lambda: ends - time.monotonic()
    pause = lambda seconds: time.sleep(max(1, min(seconds, left())))
    if not (is_night(_now()) or is_morning(_now())):
        print("It isn't night: nothing to wait for")
        return
    print("Waiting until {}:{:02d} AM Pacific".format(*MORNING[0]), flush=True)
    while is_night(_now()) and left() > 0:
        now = _now()
        three = now.replace(hour=MORNING[0][0], minute=MORNING[0][1],
                            second=0, microsecond=0)
        if three <= now:
            three += timedelta(days=1)
        pause(min(600, (three - now).total_seconds()))
    tries = 0
    while is_morning(_now()) and left() > 0:
        if _booker_is_off(repo):
            print("Auto-booking is turned off; nothing to start")
            return
        try:
            live = [r["status"] for r in _recent_runs(repo, "autobook.yml")
                    if r["status"] != "completed" and r.get("event") in
                    ("schedule", "workflow_dispatch")]
            print("{:%H:%M} booker runs: {}".format(
                _now(), ", ".join(live) or "none"), flush=True)
            if "in_progress" not in live or len(live) < 2:
                _start(repo, "autobook.yml")
            elif (_now().hour, _now().minute) >= SETTLED:
                print("The 8 AM watch is up, with another run behind it")
                return
        except Exception as e:
            print("Couldn't start the booker; trying again ({})".format(
                type(e).__name__), flush=True)
        tries += 1
        pause(60 if tries < 10 else 600)
    if left() <= 0:
        # The night the clocks go back is longer than a job may run
        print("Out of time for one job: starting another")
        for _ in range(6):  # its limit leaves a few minutes for this
            try:
                _start(repo, "overnight.yml")
                return
            except Exception as e:
                print("That didn't work ({})".format(type(e).__name__),
                      flush=True)
                time.sleep(20)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--overnight", action="store_true")
    args = ap.parse_args()
    repo = os.environ.get("GITHUB_REPOSITORY",
                          "connordy8/tice-creek-calendar")
    if args.overnight:
        overnight(repo)
        return
    now = _now()
    for wf in WORKFLOWS:
        try:
            state = _gh("api", "repos/{}/actions/workflows/{}".format(
                repo, wf), "--jq", ".state").strip()
        except Exception as e:
            print("{}: couldn't read its state ({})".format(wf, e))
            continue
        if state not in ("active", "disabled_inactivity"):
            print("{}: {}; leaving it alone".format(wf, state))
            continue
        if not args.dry_run:
            try:
                _gh("workflow", "enable", wf, "--repo", repo)
                if state != "active":
                    print("{}: re-enabled (GitHub had turned it off)"
                          .format(wf))
            except Exception as e:
                print("{}: couldn't enable it ({})".format(wf, e))
        if not has_schedule(wf):
            print("{}: its schedule is commented out; not restarting it"
                  .format(wf))
            continue
        if wf in ("autobook.yml", "overnight.yml") and not (
                booking_switched_on() and has_schedule("autobook.yml")):
            print("{}: auto-booking is switched off".format(wf))
            continue
        try:
            runs = _recent_runs(repo, wf)
        except Exception as e:
            print("{}: couldn't list its runs ({})".format(wf, e))
            continue
        why = overdue(wf, now, runs)
        if not why:
            print("{}: fine".format(wf))
            continue
        print("{}: starting it: {}".format(wf, why))
        if args.dry_run:
            continue
        try:
            _start(repo, wf)
        except Exception as e:
            print("{}: couldn't start it ({})".format(wf, e))


if __name__ == "__main__":
    main()
