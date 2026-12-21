# Auto-Booking Beth's Fitness Classes

## What this is for

Beth is a member of Tice Creek Fitness Center in Rossmoor, Walnut Creek, CA. The bot signs her up for her favorite classes so she doesn't miss them.

The gym doesn't like members reserving lots of classes far in advance. So the bot signs her up **at the last minute**: the day before the class, not earlier. The one exception is a class that's about to fill up.

## Websites

- Fitness class schedule and sign-up: https://www.ticefitnesscenter.com/schedule/
- Pool (aquatics) class schedule and sign-up: https://www.ticefitnesscenter.com/aquatic-schedule/
- Sign-up runs through Mindbody. Clicking **Sign Up** on a class opens Mindbody's sign-in. The Mindbody app uses the same login.

## Which classes

Only these five, in order of priority:

1. **Zumba** (her favorite)
2. **Aquacise**, only when **Bob Huff** teaches it (she doesn't like the other instructors)
3. **UJAM**
4. **Posture, Balance, Core and Strength**
5. **Mat Yoga**

Never sign her up for anything else.

## When to sign her up

- **The day before the class.** If that was missed, signing up on the day is fine.
- **Earlier only if the class is almost full**: 2 or fewer spots left for *online* sign-up (Mindbody shows that number; the gym keeps other spots for phone sign-ups). Sign-up opens 7 days ahead at 8 AM, and some classes (UJAM, Mat Yoga, Posture) fill within minutes. Those need to be caught right at 8 AM.
- **Never a class that starts before 11 AM.** She's not a morning person.
- **Never a class starting within 2 hours.** She needs time to notice it and get there.

## Limits

- **At most 2 classes a day.** Classes she signed up for herself count toward the 2.
- **At most one of each class a day.** If there are two Zumbas, pick the later one.
- If more classes qualify than fit, go by the priority order above. When signing up early, keep room for a higher-priority class that day she can still get (Zumba is usually booked the day before).
- **Nothing that overlaps** another class or anything else on her calendar (appointments, trips). Leave at least 15 minutes between things.

## Never

- Never pay for anything or enter card details.
- Never join a waitlist.
- Never cancel a booking.
- Never sign her up for drop-in classes (like "Zumba Club"); those don't need sign-up.
- If the sign-up asks for anything unexpected (payment, a waiver, a pass to choose), stop and note it instead of guessing.

## When something goes wrong

Don't send routine emails (Connor, Dec 2026: "stop sending me emails. Do the checks yourself"). Fix what the bot can by itself, and note the rest where the calendar check (`calendar_audit.py`) lists it. The one exception: if sign-ups or the calendar have actually stopped working, email Connor once, and remind him every 3 days until it's fixed.

- A sign-up that fails is retried a few times.
- If it's unclear whether a sign-up went through, check on Mindbody, and never book it twice.
- If Mindbody says to call for a class, her calendar says "call to sign up", and the bot tries online again every few days.
- Don't keep retrying a password that Mindbody rejects, because that could lock Beth's account.

## On her calendar

When the bot signs her up, her calendar should show that class as **booked**. Every class description should say just what the class is and whether she's enrolled.
