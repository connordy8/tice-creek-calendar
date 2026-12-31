# Project Notes — Beth's Calendar System

Living document capturing the goals, decisions, gotchas, and steers behind this project. Future Claude sessions (and future Connor) should read this before making changes so context isn't lost.

Last updated: 2026-10-06

---

## What this project is

An automated calendar system for Beth (Connor's mom) at Rossmoor 55+ community in Walnut Creek, CA. It keeps her Google Calendar continuously in sync with three sources:

1. **Tice Creek Fitness Center** — classes (fitness + aquatics) scraped from Mindbody widgets
2. **Rossmoor Peacock Hall** — movies and concerts scraped from myrossmoor.com/events-calendar
3. **Email-based manual events** — Connor forwards emails (e.g. appointments) and Claude parses them into calendar entries

Since May 2026 the system mostly does **not** book classes. It *lists* every class Beth likes, with sign-up status in the title ("sign up · 4 left", "FULL online · call for a spot", "drop-in", "sign-up opens Mon"; Tice Creek keeps ~30% of each class for phone/walk-in sign-ups and lets members stand by, so "full online" isn't necessarily full. Dec 2026: this was "Full online: call to confirm" for two weeks, which family read as "booked, call to confirm it"; keep the wording leading with FULL and never use "confirm" on a class she isn't in), and Beth signs up herself. **Exception (Oct 2026): her favorite classes are auto-booked** by `autobook.py`, see "Class auto-booking" below. Movies show the Rotten Tomatoes score in the title and a plot summary in the description.

- **Local path:** `/Users/connordy/tice-creek-calendar`
- **GitHub:** `https://github.com/connordy8/tice-creek-calendar`
- **Runs on:** GitHub Actions (no server required)

---

## Beth's preferences (the "why" behind the filters)

These came out of many rounds of feedback. Treat them as load-bearing — don't silently change them.

### Classes she wants
- **Zumba — her favorite.** Every Zumba session is listed regardless of time, including the 9:45 AM Tue/Thu **Zumba Club** (Mindbody: "CLUB: Zumba", shown as "Zumba Club"; Carol Lehr's forwarded emails are about this one)
- UJAM
- Aquacise, Deep Water Aerobics (aquatics)
- Posture / Balance / Core and Strength
- Mat Yoga
- Functional Fitness / Functional Strength
- ForeverFit
- Let's Stretch
- Strength and Stretch

### Classes she does NOT want
- **Pickleball** (explicitly removed — Apr 2026)
- **Tai Chi** (explicitly removed — Oct 2026). Her own "Tai Chi- Begginers" entries are hers; leave them.
- Anything before 11 AM (she's not a morning person), except Zumba
- Anything cancelled

### Display tweaks she likes
- Events start **15 minutes early** on the calendar so she has travel time. The true class time is in the description.
- **Class descriptions are short (Oct 2026):** just the class with its real time, then "Enrolled", "Not enrolled" or "Drop-in, no sign-up needed" (plus any note from a forwarded email). A class the auto-booker will try for (one of its classes, incl. Bob-only Aquacise, 11 AM or later, `autobook: enabled`) says **"Not enrolled yet, will try to auto-book the day before"** until that day comes (unless it's already full online: the bot never waitlists, so then it says "Not enrolled" and calling is her way in), so Beth doesn't sign up a week early herself (`autobooks_later` in `gcal_sync.py`, using `autobook.py`'s own rules). It's only a try, since the 2-a-day limit, clashes and a free spot are decided then; from the day before, an unbooked class just says "Not enrolled". Turning the workflow off in the Actions tab doesn't change this wording; `enabled: false` does. Connor: "She knows what they are." No Mindbody blurb, sign-up instructions, instructor or room (the room is in the location).
- Class **location** (e.g. "Serenity Studio", "Aerobics Studio", "Aquatics") appears in the event so she knows where to go.
- Emoji prefixes make the calendar scannable: 🏋️ fitness, 🏊 aquatics, ✅ booked, ⏳ waitlist.
- Waitlist entries have "(waitlist)" suffix. The "(From Waitlist - Unconfirmed)" Mindbody suffix is stripped out.

---

## Architecture

```
Tice Creek (Mindbody branded-web widget, plain HTTP) ── tice_schedule.py ─┐
Rossmoor movies/concerts (myrossmoor.com, plain HTTP) ── scraper.py ──────┼─> gcal_sync.py ─> Google Calendar
  └ RT scores + plot summaries ── movie_info.py (cache: movie_info.json)  │
Forwarded emails ── email_handler.py ─> manual_events.json ───────────────┘
```

`scraper.py` is the entry point (run by `sync.yml`). No Playwright, no Mindbody login. Google Calendar is written via a service account (key in GitHub Secrets).

### Key files
| File | Role |
|---|---|
| `scraper.py` | Entry point. Fetches classes + Rossmoor events, filters to Beth's prefs, calls `gcal_sync`. Each source fails independently; exits 1 at the end if any failed. |
| `tice_schedule.py` | Fetches the Tice Creek schedule (group fitness + aquatics) from Mindbody's branded-web widget. Parses the Next.js flight payload. |
| `movie_info.py` | Rotten Tomatoes score (RT search page) + Wikipedia summary, cached in `movie_info.json`. Hand-edit an entry and set `"locked": true` to pin it. |
| `gcal_sync.py` | Reconciles the calendar. Read its docstring: the safety rules live there. |
| `email_handler.py` | IMAPs `bethcalendarupdate@gmail.com`. Two-stage Claude pipeline: classifier → extractor. Confidence-gated. Writes `manual_events.json`. |
| `config.yaml` | Target class list, filters, display preferences. Single source of truth for Beth's prefs. |
| `autobook.py` | Books Beth's favorite classes (rules below). Plain-HTTP check every 10 min; Playwright only when something's due. State in `autobook_state.json`. Tests: `python test_autobook.py`. |
| `auto_book.py` | RETIRED (manual-only). Old Playwright booker; its login broke in May 2026. |
| `canary.py`, `weekly_audit.py` | Manual-only monitors. Still use the old Playwright scraper, so currently broken. |
| `calendar_audit.py` | Read-only check (workflow `calendar-audit.yml`, manual): when each workflow last ran and any step that failed in the last 24 h, problems the auto-booker noted, phone-only classes, and her calendar against the booking rules. Prints to the log and the run's summary page. Never emails, always green. |
| `keep_running.py` | Last step of the booker, sync and check-email workflows: restarts whichever GitHub's scheduler has dropped, and keeps them enabled. With `--overnight` it's the job in `overnight.yml`. Tests in `test_autobook.py`. |

### Workflows (`.github/workflows/`)
- `sync.yml` — every 3 hours 6 AM–9 PM PT: email check + scrape + calendar sync. A failed source fails its step but not the run (failures go in `sync_state.json`; see `problems.py`).
- **Every scheduled workflow ends with `keep_running.py`** (Dec 2026). GitHub drops most scheduled runs here (Dec 2026: the booker got 2–4 of ~100 daily slots, the sync 1–3 of 6; no 8 AM watch on 18 of 30 days). So any run restarts the others when they're overdue (Pacific): the booker from 3:00 to 8:30 AM whenever no booker run is going (that's the 8 AM watch), and in the day after an hour without a start; `sync.yml` after 4 h and `check-email.yml` after 2 h (6 AM–10 PM). It also re-enables workflows GitHub turned off for inactivity (never ones turned off by hand), and leaves the booker alone while config.yaml or a commented-out schedule has it off.
- `overnight.yml` — "Overnight Handoff" (Dec 30 2026): one run waits up from the evening until 3 AM PT, then starts the booker's morning watch and a second booker run queued behind it (GitHub starts that one if the first dies). For nights when GitHub starts nothing at all: Dec 28 2026, 2:09 AM–12:47 PM. `keep_running.py` starts it from 9:20 PM whenever none is going (all but one night in Dec 2026 had a run between then and 3 AM to do so), and it has its own schedule for the other nights. It only waits from the evening on, not all day, to keep it modest.
- `check-email.yml` — every 15 min 6–11 AM PT, every 30 min until ~10 PM: polls Gmail for forwarded events, then triggers `sync.yml` if anything changed. Crons are deliberately off :00/:30 (GitHub drops many top-of-hour runs); still best-effort, so treat email latency as up to an hour or two.
- `autobook.yml` — "Auto-Book Beth's Classes": every 10 min 6 AM–10 PM PT plus early-morning starts that watch the 8 AM sign-up opening (see "Class auto-booking"). Manual run: mode `dry-run` (default, stops before Confirm booking), `book`, or `auto` (whatever a scheduled run would do; `keep_running.py` starts it this way). Runs the rule tests first. (The old `auto-book.yml` was deleted Oct 2026.)
- `dump-calendar.yml` — manual: prints the bot's events for the next 7 days (her own entries are only counted: the log is public)
- `add-event.yml` — manual: add a one-off event by form input
- `remove-events.yml` — manual: delete events matching a keyword (used to purge pickleball)
- `cleanup-dupes.yml` — manual: deduplicates events with identical (summary, start time)

---

## Event ID scheme

Deterministic MD5 hashes so reruns update instead of creating duplicates. `gcal_sync` only ever touches events with these prefixes:

- `be0ca1…` — movies + concerts (hash of title/date/time)
- `be0cc3…` — Tice Creek class listings (hash of the Mindbody class instance id; `extendedProperties.private.source` = `group_fitness`/`aquatics`)
- `be0cd4…` — appointments from `manual_events.json` (hash of the entry's `uid`)
- `be0cb2…` — legacy one-off movie events (Oct 2026), swapped out by the first good sync
- `ab00ce0d…` — legacy `auto_book.py` events

**Gotcha:** if you change the hash inputs, you'll orphan existing events. That's what caused the duplicate-events incident in April 2026. Always run `cleanup-dupes.yml` after such a change.

---

## Mindbody quirks (hard-won knowledge)

- **May 2026: Tice Creek switched to Mindbody's "branded web" widget.** The `<healcode-widget>` on their pages now just injects an iframe at `go.mindbodyonline.com/book/widgets/schedules/view/<id>/schedule`. `tice_schedule.py` resolves `<id>` at runtime (healcode id → `widgets.mindbodyonline.com/widgets/schedules/<healcode>.json`), falling back to `3355016f2c5` (group fitness) / `3355017f2c5` (aquatics).
- The widget page embeds the next 7 days (aquatics: ~4 weeks) as JSON in `self.__next_f.push(...)` chunks, under `"initialClasses"`. Repeated objects are de-duplicated into `"$2f"`-style references to other payload rows; resolve them or staff/instructor data goes missing.
- `bookable` is the reliable "can sign up now" flag. `numberRegistered` often exceeds `capacity` (the widget then shows "Only -6 spots left!"), so only show a spot count when it's between 1 and capacity.
- `capacity == 0` means no online sign-up: CLUB classes and Water Aerobics. These are listed as drop-in.
- Beth's own calendar has entries for classes she books (e.g. " Aqua: Aquacise", "Forever Fit" - apparently added by the Mindbody app). `gcal_sync` reads them (never edits them) and skips listing a class when one of hers shares a name word and starts within 20 min.
- Sign-up opens 7 days ahead at 8 AM (`bookingWindowStart`).

- Fitness classes use `sLoc=0`. Aquatics classes use `sLoc=1`. **You must scan both** — missing `sLoc=1` is why Monday Aquacise was missing for a while.
- "Functional Fitness" and "Functional Strength" are different class name strings; keep both in the include list.
- Registration windows open at Rossmoor-specific times. The booking schedule flurries at midnight and 5–7 AM PT exist to catch those windows.
- Mindbody adds a "(From Waitlist - Unconfirmed)" suffix to class names when Beth is promoted off the waitlist. We strip it with:
  ```python
  re.sub(r'\s*\(From\s+Waitlist[^)]*\)', '', name)
  ```
- The BW widget renders room names inline; we extract them from known tokens: "Serenity Studio", "Aerobics Studio", "Serenity Room", "Aquatics", etc.

---

## Self-monitoring (so bugs don't sit silently)

The system used to "succeed" green even while quietly dropping classes from Beth's calendar. We added the two monitors below, which emailed Connor. **Since Dec 2026 they don't email** (only `problems.py` does, when something is broken): both are manual-only, and the live checks are `calendar_audit.py` and `keep_running.py`.

### `weekly_audit.py` (workflow: `Weekly Calendar Audit`)
- Runs Sunday 10 PM PT.
- Scrapes Mindbody for the next 7 days, applies Beth's `include_classes` + `earliest_hour` filter.
- Pulls her actual Google Calendar.
- **Diffs the two and emails Connor any preference-matching class that exists at Tice Creek but is NOT on her calendar.**
- Silent if there are no gaps — no spam on healthy weeks.
- Manual trigger available with a `days` input.

### `canary.py` (workflow: `Schema Canary`)
- Runs daily 9 AM PT.
- Scrapes Mindbody and counts classes per day.
- Trips an alert if:
  - Any weekday returns < 5 total classes (Tice Creek normally has 10+) → suggests scraper broken or Mindbody schema changed
  - The whole week returns < 5 Beth-preference matches → suggests `include_classes` filter is out of sync with current Mindbody class names
- This catches the silent-drop failure mode where workflows finish green but scrape nothing useful.

### `booking_probe.py` (workflow: `Booking Window Probe`)
- Manual trigger only.
- Polls Mindbody for day-7 and day-8 classes and logs every (Reserved, Open) count with a timestamp.
- Run frequently across a 24h period to determine **exactly when Tice Creek's booking window opens** for each class.
- Output uploaded as a workflow artifact — review timestamps to find the moment classes flip from "not yet on schedule" to "Reserve Now (10 Open)".
- Use this data to tighten the auto-book cron schedule so Beth wins booking races.

---

## Booking races (waitlist vs. confirmed)

**Symptom:** Beth ends up on waitlists for popular classes (Aquacise, Functional Fitness, Pilates Mat).

**Diagnosis:** Classes hit capacity within minutes/hours of opening. Auto-book runs hit the booking window AFTER it has already filled.

**Why this is hard:** We don't authoritatively know when Tice Creek opens each class. Plausible rules:
- "Midnight 7 days before" (cron at 12:00–12:30 AM PT covers this)
- "Exactly 7 days before to the second" (need cron at the class's actual time on day-7)
- "6:30 AM 7 days before" (cron at 5–7 AM PT covers this)

**Current strategy:** Cast a wide net — 18+ runs/day with flurries at 12 AM and 5–7 AM PT. Plus a daytime sweep every 2 hours for cancellations.

**Next step:** Connor manually triggers `Booking Window Probe` workflow. Review the artifact — when did each class become bookable? Then tighten cron to fire at +/- 1 minute around the actual opening.

**Mindbody UI quirk (fixed Apr 2026):** The auto-booker used to log "Booking may have failed" when it didn't see a separate "Confirm" button after clicking Reserve. In fact, Mindbody now does single-click reservation/waitlist with a redirect to the dashboard. The new code recognizes the dashboard redirect as success.

---

## Class auto-booking (Oct 2026)

Connor's rules (config: `autobook` in `config.yaml`; code: `autobook.py`; tests: `test_autobook.py`):
- Classes, in Connor's priority order for conflicts: **1. Zumba, 2. Aquacise (Bob Huff only — she doesn't like the other instructors), 3. UJAM, 4. Posture/Balance/Core and Strength, 5. Mat Yoga.**
- Book only **the day before**, or sooner once a class is down to **2 or fewer spots**. Don't hoard spots days ahead: the Tice Creek staff don't like people signing up for lots of future classes.
- **Nothing that starts before 11 AM** (Zumba included; the earlier Zumbas are still *listed*).
- **At most one of each class a day** (the latest session when several qualify) and **at most 2 classes a day** in total (Connor's choice). Every class she has that day counts toward the 2, including ones she booked herself of any kind (recognised by name, or by lining up with a Tice Creek class on the schedule). When more qualify than fit, the list order decides. Never two that overlap (15 min buffer), never over anything on her calendar: her own timed events, forwarded appointments, multi-day trips, and all-day events marked busy (all-day events marked free, like birthdays, don't count).
- Never a class starting within 2 hours (she needs time to notice it). Never pay, never join a waitlist, never cancel anything. Club/drop-in classes are never booked.
- **Off switch:** `autobook: enabled: false` in config.yaml, or disable "Auto-Book Beth's Classes" in the Actions tab (`keep_running.py` only re-enables workflows that are `active` or `disabled_inactivity`, and doesn't restart the booker while config.yaml has it off). A morning watch already running re-reads both every ~2 min and stops. To stop *instantly*, switch it off first, then cancel the in-progress run in the Actions tab: the spare run queued behind a morning watch then starts, sees it's off, and stops.

How Mindbody's booking works (read from the widget's own JS/i18n, Dec 2026): Sign Up on a schedule row (the gym's configurable `bookButtonText`, read from the page) opens a **new tab**: `/book/cart-launch/…` makes the cart, `/book/auth/otp/…` signs her in (email → "Enter the code we sent you" or **"Enter my password instead"**, which opens the older password window at `signin.mindbodyonline.com`), and the tab goes on to the **cart page** (`/book/cartv2/...`). The bot takes the password route and finishes in that tab (`Booker.page` moves there), which stays signed in: Sign Up on a schedule opened there goes straight to a cart. Mindbody emails Beth a code each time the bot signs in; she can ignore it. (Before Dec 17 2026, `hostedAuthFlowEnabled` false: a sign-in popup, then the cart on the schedule's own page. Both work, and `test_autobook_flow.py` tests both offline: run it after touching `Booker`.) Only the cart's **"Confirm booking"** button books; success is **"You're booked!"**. Sign Up can instead show "You are already booked for this class." or "This can no longer be booked…" / "already on the waitlist" on the schedule. **Schedule rows never show a booked state**, so don't verify by re-reading the row. The bot presses Confirm booking only for a free booking, only when the button is enabled and the verdict is the same on two reads plus a re-check right before the click: any price above $0 (the cancellation-policy fee sentence is ignored), a card form, a liability waiver, a pass/pricing option to choose, pay-later wording, a family-account "who are you booking for?" step, a membership/prerequisite message, or a purchase/waitlist/request button stops it. A row with no Sign Up button (a full row has none: on the pool schedule its only button is the instructor's name), or with a label the bot doesn't know, counts as "filled up" only if the schedule data, re-read right then, agrees. Otherwise it's an error (retried, then a noted problem), so a widget change can't silently stop booking.

Scheduling: GitHub's scheduler drops most runs here (≈11% of check-email's slots ran in Oct 2026, almost none 6:30–9:15 AM PT). So any scheduled run that starts between **3:00 and 8:40 AM PT keeps watching until 8:40** (every 10 min, then every 20 s from 7:40 for the 8 AM sign-up opening); extra early cron triggers (every 5 min from 3 AM) and `keep_running.py` make that likely. `overnight.yml` waits up to start one at 3 AM. A morning without a watch is noted (`missed-morning:<date>`, listed for a week, no email); three in a row is `watch-missed`, which emails. Popular classes (UJAM, Mat Yoga, Posture) fill within minutes of 8 AM, so they're only caught when a watch is running.

The 8 AM opening (`PEAK`, 7:59–8:20): the watch reads just the opening day every ~4 s (`tice_schedule.fetch_day`, the widget's own `fetchClasses` request; a full check once a minute). When a class of hers is down to 8 online spots (`PREPARE_SPOTS`) it signs in and opens the cart, then presses Confirm booking the moment 2 are left, since signing in takes ~15 s. While the cart waits it keeps reading the whole opening day: another class of hers that hits 2 first goes first, and her calendar and the ranking are checked again right before Confirm. Not nearly full → never confirmed. Tries that morning are 15 s apart (4 per class, 8 sign-ins in all) and don't use up a class's normal retries. For ~10 min after 8:00 Mindbody sometimes serves copies from before sign-ups opened (0 registered, not bookable); those, or a schedule that can't be read, never count as "full" (`STALE_MINUTES`, `unread`). `test_autobook_rush.py` simulates the whole morning in a second: run it after touching the watch or `plan`. It can't catch one that fills in under a minute or so under the 2-spots rule.

**Spots** are Mindbody's `availableOnlineBookings` (`online_left`), not capacity − registered: the gym registers past capacity and keeps spots for phone sign-ups (Dec 21 2026: 36 of 28 registered, 1 online spot left).

**The 7th day:** the fitness widget's page only holds today + 6 days, but sign-ups open 7 days ahead, so `fetch_schedule` asks for the missing day separately. Until Dec 2026 it didn't, and classes that fill at 8 AM were first seen when already full.

**Ranking and early bookings:** an early booking leaves room for higher-ranked classes that day she can still get (`still_to_come`), so a UJAM a week out can't take Zumba's place.

Fail-safe rules:
- Nothing can be booked before "Confirm booking" is pressed, so failures before it are retried (3×, 15 min apart; passing Mindbody errors included); a cart that wants something the bot won't do (payment, waiver…) is `blocked` and not retried for that class. Once Confirm booking was pressed, a missing "You're booked!" is recorded `failed`: never retried, and it counts toward the day's limits (it may have gone through). "Can no longer be booked" / "already on the waitlist" are recorded `maybe-booked` (she may hold it: counts toward the limits, never booked again). Both `failed` and `maybe-booked` are **checked on Mindbody by a later run** (up to 3 checks, 30 min apart, while the class is over 2 h away): Sign Up on a class she holds says "You are already booked" (→ `booked`, ✅), and a cart means she doesn't (it's left unconfirmed; the record becomes `error`, so the rules may book it again). Only a cart opened while *signed in* counts: signed out, Mindbody makes one for anybody, so a check clicks Sign Up a second time. After 3 unclear checks it's a noted problem. A class that filled up is retried hourly (4×). Only `booked` (Mindbody said "You're booked!" to the bot) gets the ✅ on her calendar.
- **Phone-only classes:** after Sign Up, "We're sorry, the business does not allow this service to be purchased online. Please call to schedule." means Mindbody won't sell her that kind of class online. Aquacise, from Dec 9 2026: it had booked online on Nov 21 with a $0 "FREE Aqua: Aquacise" option (like Zumba's "FREE Zumba"), which has since gone, at least for her. The class is recorded `phone-only`, and its kind (Mindbody's service id, `classServiceId`) goes in the state's `phone_only`. Her calendar then says "call to sign up" on every session of that kind, and never "will try to auto-book". The bot tries that kind online again every 3 days (`PHONE_ONLY_RECHECK_DAYS`), the refused class itself included; one online booking switches it back.
- **Emails only when it's broken** (Dec 2026; `problems.py`). Problems go in `autobook_state.json` under `problems`: our own words, kept 14 days after they last happened or were resolved, and resolved by the bot when they clear. `calendar_audit.py` lists them. Runs stay green, because a red run makes GitHub email Connor. The one exception is a state file that can't be read. `problems.py` emails him (`notify.email_connor`, the only thing that emails) when booking or the calendar has really stopped: sign-in down, schedule unreadable or a crash for an hour, 2+ classes that couldn't be booked, no 8 AM watch for 3 days, a workflow silent for 24 h, a calendar source failing for 5 h. One email per problem, a reminder every 3 days while it lasts. If the email itself won't send for a day, one scheduled run a day goes red so GitHub emails instead. Workflow `test-email.yml` sends a test.
- **Dead-man check:** `keep_running.py` restarts dropped runs, and the booker and the sync each email if the other hasn't run for 24 h (`problems.check_alive`). `calendar_audit.py` reports when each workflow last ran. Only GitHub Actions being down for the whole repo stops everything; a scheduled Claude check would catch that.
- **Wrong password → sign-in pauses until the `MINDBODY_PASSWORD` secret changes** (repeated bad logins could lock Beth's account). The state file stores an HMAC fingerprint of the credentials keyed by the service-account key, never the password. A verification-code prompt pauses 24 h, a lockout/"too many attempts" 24 h, any other sign-in surprise 6 h; each repeat pauses 3× longer and the third stays paused. **To retry without changing the password, change `autobook: signin_reset` in config.yaml to any new number.**
- `test_autobook.py` tests the logic against a fixed copy of the rules, so editing config.yaml never stops booking; `test_autobook.py --config` (run on pushes, non-blocking) flags when config.yaml no longer matches Connor's rules. A malformed `autobook` section stops booking (a noted problem).
- Between 3:00 and 8:40 AM a manual run waits for the morning watch and may be replaced by a scheduled one (GitHub keeps one pending run): cancel the watch first.
- State (`autobook_state.json`) is pushed by `autobook_push_state.sh`, right after a booking during the watch and at the end of every run. Runs check out the tip of `main`; a push race is resolved by merging the two state files (`autobook.py --merge-state`).
- **The repo is public, and so are its logs.** Never print what's on her own calendar, or senders, subjects or contents of forwarded emails (`problems.private`, `gcal_sync._log_name`); that includes other libraries' error texts; 18 logs that did were deleted on Dec 30 2026. `manual_events.json` is public too.
- Logs show signed-in pages only as Mindbody's own UI words (`autobook_ui_words.txt`, from its i18n catalog) plus class/instructor names; anything else (Beth's name) becomes "•". No screenshots at all (they went by email until Dec 2026). The state file's `error` field holds only our own short messages.
- Dry runs (`workflow_dispatch` mode `dry-run`, optional `class_id`) stop on the cart before Confirm booking, so they can't book; a `class_id` must pass every rule except "due".

Known risks: Mindbody changing its widget, cart or sign-in pages (the bot stops and notes a problem), Mindbody requiring emailed sign-in codes (sign-in pauses; Beth may need to sign in once herself), and GitHub's scheduler skipping the morning watch.

## Email handler — bulletproof logic

**Inbox:** `bethcalendarupdate@gmail.com` (forward event-related emails here).

**Why this is hard:** Connor has auto-forwarded some senders (e.g. Zumba instructor). Most of those emails have no calendar impact. We must not hallucinate events from pep talks, newsletters, or "hope to see you" notes.

**Two-stage Claude pipeline:**

1. **Classifier** — strict gatekeeper. "Does this email contain a SPECIFIC, ACTIONABLE calendar change?" Biased toward NO. Rejects newsletters, thank-yous, general announcements, vague mentions of dates. Returns `{relevant: bool, reason: str}`.
2. **Extractor** — only runs if classifier said YES. Returns actions with a `confidence` score (0.0–1.0) and `reasoning`.

**Confidence gates (post-extraction):**
- `≥ 0.85` → auto-apply
- `0.60–0.84` → alert Connor for review, do not apply
- `< 0.60` → drop silently

**Hard sanity checks (all must pass to apply):**
- Date parses and is within `[today - 1 day, today + 180 days]`
- Time parses if present
- For `cancel`/`modify`, `original_class` fuzzy-matches a known class in `KNOWN_CLASS_NAMES`
- For `add`, title is ≥ 3 chars and not a generic word ("class", "event", etc.)
- Dedup on (type, title, date, start_time) — skip if already present

**Anti-spam:** the classifier stage means irrelevant emails are dropped BEFORE the extractor runs, so forwarded newsletters don't trigger review alerts.

**Audit log:** every decision (classifier verdict, extraction, final disposition) is appended to `email_audit.log` (gitignored, never uploaded: artifacts on a public repo aren't private). Run the handler locally to review it.

**Testing:**
- `python email_handler.py --audit 20` — peek at the last 20 emails (read or unread) without marking them read or modifying state. Prints a decision table.
- GitHub Actions: run the `Audit Email Handler` workflow manually with a count input. The table in its log leaves out senders, titles and reasons; run it locally to see them.

**Tuning knobs (in `email_handler.py`):**
- `CONFIDENCE_APPLY`, `CONFIDENCE_REVIEW` — raise to be more conservative
- `KNOWN_CLASS_NAMES` — add new class names Beth cares about
- `MAX_DAYS_OUT` — cap how far in the future an event can be scheduled

---

## Calendar safety rules (Oct 2026)

See the `gcal_sync.py` docstring. In short: only touch our own ID prefixes; a source that failed (None) leaves its events alone; never delete started events; class deletions are scoped to the dates the widget covered; circuit breaker refuses to delete most of a category when the scrape came back thin. The old `auto_book.py` deleted ANY event whose title contained a class keyword ("chi", "mat", "water"...). Never reintroduce keyword-based deletion.

## Reliability steers

Connor's standing direction: **"Make it bulletproof. Don't crash on bad data."** Updated Dec 2026: **"Stop sending me emails. Do the checks yourself. Make this bullet proof!"** So nothing emails him routinely. That hid a real outage (sign-in broke Dec 17 and nothing was booked for 4 days), so when asked he had emails turned back on for that case only: when the system is broken (`problems.py`). Don't add others. The system fixes what it can by itself (`keep_running.py`, the booker's own checks), and notes the rest in the logs and the state file for `calendar_audit.py`. Claude runs the checks instead of asking Connor to.

- Every entry point is wrapped in try/except. We log and note the problem rather than crashing the whole workflow.
- `notify.py` keeps its API, but only logs (as GitHub warning annotations). The exception is `email_connor`, which only `problems.py` may use (`test_autobook.py` checks).
- `healthcheck.py` (manual-only) checks for an empty or stale calendar.
- Concurrency groups are set on workflows so two scraper runs can't race each other into duplicates.
- Scraper and gcal writes have retry wrappers for transient network errors.
- The email parser validates Claude's JSON output against a schema. Unknown actions trigger an alert instead of silently being dropped.

### What NOT to do
- Don't `exit(1)` on non-critical errors: a red run makes GitHub email Connor. Log, note the problem, and continue.
  - `scraper.py` and `email_handler.py` still exit 1 when a whole source or the email API is down, after doing everything that worked. That fails their step but not the run (`continue-on-error`), and `calendar_audit.py` lists failed steps from the last 24 h. A dead source going unnoticed is how Beth went five months without classes, and that was with alerts off, so **something must still look**. That's the audit, ideally run daily by a scheduled Claude check.
- Don't commit `.env.production` or anything with the service account private key. `.env*` is in `.gitignore`.
- Don't use `--no-verify` or skip pre-commit hooks.
- Don't amend commits — create new ones.
- Don't force-push to main.

---

## Phone reminders — separate project

Phone reminders were previously in this repo and have been **removed** (Apr 2026). That's a different project now. If you see references to `phone_reminder.py` or `phone-reminder.yml`, they're stale — the code was deleted and the workflow was producing ~80 failure emails before removal.

---

## History of fixes (so we don't repeat them)

| Symptom | Root cause | Fix |
|---|---|---|
| No Monday classes | Scraper only hit `sLoc=0` (fitness), missed aquatics | Scan both `sLoc=0` and `sLoc=1` |
| Missing Functional Fitness | Keyword was `functional strength` only | Added both variants to `include_classes` |
| Auto-booker crashed 4× | `room` variable referenced before assignment | Moved `room = cls.get("room", "")` above hash line |
| Duplicate events | Event ID hash inputs changed | Built `cleanup-dupes.yml`; groups by (summary, start) and keeps newest |
| "(From Waitlist - Unconfirmed)" clutter | Mindbody suffix on waitlist promotions | Regex strip in display name |
| Pickleball appearing | In `TARGET_CLASSES` | Removed from config + ran `remove-events.yml` |
| 80 failure emails | Phone reminder workflow referenced deleted script | Removed workflow file |
| Silent workflow "successes" doing nothing | No validation of output | Added `healthcheck.py` cron |
| No classes on calendar May 12 – Oct 3 2026 | Tice Creek moved to Mindbody branded-web widget; Playwright scraper found 0 classes and auto-book couldn't find the login form. Alerts had been turned off, so nobody noticed | `tice_schedule.py` (plain HTTP, no login); sync exits non-zero when a source fails |
| No movies Jun 30 – Oct 3 2026 | 0 fitness classes made `scraper.py` exit before reaching movies; then MyRossmoor changed its data format (`movies=[...]` instead of `months=[...]`) | Sources sync independently; parser handles both formats |
| All workflows stopped Aug 9 2026 | GitHub disables scheduled workflows after 60 days without commits | Keep-alive step in `sync.yml` + `check-email.yml` (since Dec 2026: `keep_running.py`, in every scheduled workflow) |
| Forwarded appointments never reached the calendar (Mar–Oct 2026) | `gcal_sync` stopped syncing the class list (where email "add" events were merged) when auto-book took over fitness | Appointments are their own category (`be0cd4`) |
| Forwarded emails dismissed as "not relevant" (Oct 2026) | Model `claude-sonnet-4-20250514` retired (404); classifier treated API errors as "not relevant", and emails were marked read on fetch | Model → `claude-sonnet-5-5`; fetch with BODY.PEEK, mark read only after handling; API errors leave the email unread and exit 1. Recover with `check-email.yml` input `reprocess_since` |
| Auto-book gave up on Aquacise w/ Bob (Dec 14) at the 8 AM opening: "Expected 1 row … found 3" | The aquatics schedule lists the following days below the selected one, so the same 11:30 Aquacise on later days matched too | `_class_row` keeps only rows between the class's day heading and the next one (page order) and marks the one it picked; test `test_class_row_stays_on_its_day` (runs only where Playwright is installed) |
| Auto-book emailed "couldn't book" for Aquacise (Dec 16) at the 8 AM opening, Dec 9 2026 | Mindbody said "the business does not allow this service to be purchased online. Please call to schedule." The $0 "FREE Aqua: Aquacise" option it booked with on Nov 21 is gone. The bot waited for a cart, then retried and emailed | Phone-only handling (calendar says "call to sign up", retried every 3 days). No emails. Unclear bookings checked on Mindbody. Full rows read as full |
| Nothing booked Dec 17–21 2026; nobody told | Mindbody's new sign-in tab emails a code first; the bot clicked "Enter my password instead" but never looked at the window it opened. Emails were off | `_hosted_sign_in` (books in the new tab); emails when it's broken (`problems.py`) |
| UJAM, Mat Yoga, Posture never caught at 8 AM (Oct–Dec 2026) | The fitness page stops at today + 6, a day short of the opening one | `tice_schedule.read_days` fetches the 7th day |
| Nearly full classes read as full (or roomier than they were) | Spots were capacity − registered | `online_left` (Mindbody's own online count) |
| Morning watch missing on 18 of 30 days (Nov–Dec 2026) | GitHub dropped nearly all early-morning scheduled runs | `keep_running.py` at the end of every workflow starts a booker run whenever none is going 3:00–8:30 AM; extra crons every 5 min from 3 AM |
| Nothing watching at 8 AM on Dec 28 2026; Aquacise w/ Bob (Jan 4) filled unseen, and nobody knew | GitHub started no runs from 2:09 AM to 12:47 PM, so nothing was there to start the watch; only the 4th missed morning in a row was noted | `overnight.yml`; each missed morning is noted; the email comes on the 3rd |
| Zumba Club stayed on her calendar on days its organizer cancelled it; "Liz is teaching" never showed (Nov–Dec 2026) | The emails say "Carol's Zumba Club", the gym "CLUB: Zumba"; `_names_match` only looked for the first inside the second | For club classes it looks both ways; a note that matches nothing logs a warning |
| Posture (Jan 5 2027) given up on for good after one "call us" | A class's `phone-only` record never expired, though its kind's did | It expires with it (`_retry_ok`) |
| Bob missing from some Aquacise listings, so the bot ignored them (Dec 2026) | In the widget's data a staff row can start mid-line, right after a text row; the old search only looked at line starts | `flight_rows` + `_resolve` for both schedule reads |
| Scrape failure would wipe movies/concerts | Failed scrape returned `[]`, sync deleted everything not in it | Failures return None; circuit breaker |

---

## How to answer common questions

- **"Is the calendar up to date?"** → Trigger `calendar-audit.yml` (problems first, then class listings) or `dump-calendar.yml`, read its log, show the next 7 days grouped by day with ✅/⏳ markers. Neither shows her own entries.
- **"List activities for the next week"** → Same as above.
- **"Add this appointment"** (often with a screenshot) → Use `add-event.yml` workflow with form fields, OR commit to `manual_events.json` if it's a recurring thing.
- **"Remove X"** → Use `remove-events.yml` with the keyword.
- **"Why isn't class X on her calendar?"** → Check the latest `sync.yml` log ("Beth's classes this period"). Could be: not in `include_classes`, before `earliest_hour`, cancelled, or beyond the widget's 7-day window.

---

## Secrets (stored in GitHub Actions Secrets, never in the repo)

- `GOOGLE_SERVICE_ACCOUNT_KEY` — JSON service account key
- `GOOGLE_CALENDAR_ID` — Beth's calendar ID
- `MINDBODY_USERNAME` / `MINDBODY_PASSWORD` — Beth's login
- `IMAP_USERNAME` / `IMAP_PASSWORD` — for email polling
- `ANTHROPIC_API_KEY` — Claude Sonnet for email parsing
- `CALENDAR_EMAIL_PASSWORD` / `SMTP_*`: `CALENDAR_EMAIL_PASSWORD` also sends the "it's broken" emails (`notify.email_connor`)

---

## Guidance for future Claude sessions

- **Read this doc first.** It captures decisions that aren't obvious from the code.
- **Don't silently change Beth's preferences** (class list, earliest hour, early-start offset). Ask.
- **Scrapers can be tested locally** (`python tice_schedule.py` prints the parsed week; no secrets needed). Calendar writes need the GitHub secrets, so test those via Actions.
- **When in doubt, note it, don't crash, and don't email.** Connor wants no emails except when it's broken (Dec 2026). He'd still rather know than have the calendar go dark: put problems where `calendar_audit.py` reports them, and run that check yourself rather than asking him to.
- **Keep this file updated.** When you make a non-obvious decision or hit a gotcha, add a row to the relevant section.
