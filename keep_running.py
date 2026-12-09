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

It also re-enables these workflows (GitHub turns scheduled workflows off
after 60 days without commits; re-enabling resets that), but never one
someone turned off by hand, and it doesn't restart the booker while
config.yaml or a commented-out schedule has it off. Nothing is emailed;
it only logs what it did.

  python keep_running.py             (in CI: GH_TOKEN with actions: write)
  python keep_running.py --dry-run   (say what it would do)
"""

import argparse
import json
import os
import re
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

PACIFIC = ZoneInfo("America/Los_Angeles")

# The booker's morning: any run that starts in this window watches until
# 8:40 (autobook.py WATCH_FROM / WATCH_UNTIL), so start one whenever
# none is going
MORNING = ((3, 0), (8, 30))
# workflow -> (first hour, last hour, minutes since its last start
# before it's overdue)
DAYTIME = {
    "autobook.yml": (8, 22, 60),
    "sync.yml": (6, 22, 240),
    "check-email.yml": (6, 22, 120),
}
# Runs that never really ran don't count as its last start
NOT_RUN = ("cancelled", "skipped", "startup_failure")
# A run queued longer than this is stuck, not "going" (GitHub glitch);
# runs waiting behind a running one don't matter: that one is going
STUCK_QUEUED = timedelta(minutes=60)


def _pacific(stamp):
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")) \
        .astimezone(PACIFIC).replace(tzinfo=None)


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
    started = [_pacific(r["createdAt"]) for r in runs
               if r.get("status") == "completed"
               and r.get("conclusion") not in NOT_RUN
               and r.get("event") in ("schedule", "workflow_dispatch")]
    last = max(started) if started else None
    hm = (now.hour, now.minute)
    if wf == "autobook.yml" and MORNING[0] <= hm < MORNING[1]:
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


def booking_switched_on(path=Path("config.yaml")):
    """config.yaml's autobook.enabled (on if it can't be read: the
    booker then decides for itself)."""
    try:
        import yaml
        return (yaml.safe_load(path.read_text()) or {}).get(
            "autobook", {}).get("enabled", True) is not False
    except Exception:
        return True


def has_schedule(wf):
    """Someone parks a workflow by commenting out its cron lines."""
    try:
        text = (Path(".github/workflows") / wf).read_text()
    except OSError:
        return True
    return bool(re.search(r"^\s+- cron:", text, re.M))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    repo = os.environ.get("GITHUB_REPOSITORY",
                          "connordy8/tice-creek-calendar")
    now = datetime.now(PACIFIC).replace(tzinfo=None)
    for wf in DAYTIME:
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
        if wf == "autobook.yml" and not booking_switched_on():
            print("{}: auto-booking is off in config.yaml".format(wf))
            continue
        try:
            runs = json.loads(_gh(
                "run", "list", "--repo", repo, "--workflow", wf, "-L", "20",
                "--json", "status,conclusion,createdAt,event"))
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
        cmd = ["workflow", "run", wf, "--repo", repo]
        if wf == "autobook.yml":
            cmd += ["-f", "mode=auto"]  # what a scheduled run does
        try:
            _gh(*cmd)
        except Exception as e:
            print("{}: couldn't start it ({})".format(wf, e))


if __name__ == "__main__":
    main()
