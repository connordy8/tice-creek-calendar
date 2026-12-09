#!/usr/bin/env python3
"""Problem notes for Beth's calendar system: logged, never emailed.

Connor asked for no emails (Dec 2026). The bots fix what they can
themselves (keep_running.py restarts stalled workflows; autobook.py
checks unclear bookings on Mindbody), and calendar_audit.py lists what
needs a person. These functions keep their old names so every caller
(email_handler.py, healthcheck.py, canary.py, weekly_audit.py) still
works, and return True.

send_alert flags the run with a GitHub warning annotation titled
"Calendar problem", whose text is just the alert's title (say "Email
Handler Review"); calendar_audit.py counts them. The details stay out:
they can be personal (the email handler's review notes quote forwarded
emails) and this repo's logs are public. Callers log what's safe.

    from notify import send_alert
    send_alert("Scraper failed", "Could not load Tice Creek website")

    python notify.py --alert "Workflow: sync" "Scraper failed"
"""

import logging
import os
import sys

log = logging.getLogger(__name__)

GITHUB_RUN_URL = (
    "https://github.com/{}/actions/runs/{}".format(
        os.environ.get("GITHUB_REPOSITORY", "connordy8/tice-creek-calendar"),
        os.environ.get("GITHUB_RUN_ID", ""),
    )
    if os.environ.get("GITHUB_RUN_ID")
    else None
)


def send_email(subject, body, recipient=None):
    """Log what used to be emailed. Nothing is sent."""
    log.warning("Not emailed (emails are off): %s", subject)
    return True


ALERT_TITLE = "Calendar problem"


def send_alert(workflow_name, error_details, extra_context=""):
    """Flag the run as having a problem (see the module docstring); the
    details are not logged here."""
    name = " ".join(str(workflow_name).split())[:80]
    print("::warning title={}::{}".format(
        ALERT_TITLE, name.replace("%", "%25")))
    return send_email("[Beth Calendar] {} problem".format(name), "")


def send_summary(workflow_name, summary_text):
    log.info("%s: %s", workflow_name, summary_text)
    return True


def main():
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s [%(levelname)s] %(message)s")
    if len(sys.argv) < 3 or sys.argv[1] not in ("--alert", "--summary"):
        print("Usage: python notify.py --alert|--summary <title> <message>")
        sys.exit(1)
    message = sys.argv[3] if len(sys.argv) > 3 else "No details provided"
    if sys.argv[1] == "--alert":
        send_alert(sys.argv[2], message)
    else:
        send_summary(sys.argv[2], message)


if __name__ == "__main__":
    main()
