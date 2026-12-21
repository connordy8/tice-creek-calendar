"""Browser tests of autobook.Booker against an offline copy of Mindbody's
booking flow: every request is answered here, nothing reaches Mindbody.

    pip install playwright && playwright install chromium
    python test_autobook_flow.py [words in a scenario's name]

Not run in CI (needs a browser). Run it after touching Booker. The mock
follows the widget's own code (Dec 2026): Sign Up opens a new tab that
makes a cart (/book/cart-launch), signs her in on /book/auth/otp (email, then a code or
"Enter my password instead", which opens the password window) and goes on
to the cart. That tab stays signed in, and Sign Up on a schedule opened
there goes straight to the cart. mode="popup" is the flow before that.
"""

import json
import logging
import os
import sys
import time
from multiprocessing import Pool

import autobook as ab

GO = "https://go.mindbodyonline.com/book"
BASE = GO + "/widgets/schedules/view/FAKE/schedule"
CART = GO + "/cartv2/72039/0a1b2c3d-0000-0000-0000-00000000abcd"
SIGNIN = "https://signin.mindbodyonline.com/signin"

SCHEDULE = """<html><body>
<script>self.__cfg = {"bookButtonText":"%(book)s"};</script>
<div class="MuiGrid-container"><div role=button onclick="show(19)">Today19</div>
<div role=button onclick="show(20)">Tue20</div></div><div id=list></div>
<script>
var S = %(S)s, ready = false; setTimeout(function(){ready = true}, S.auth_delay);
function signed(){ return ready && sessionStorage.getItem('key') == '1'; }
function toast(m){ var t=document.createElement('div'); t.setAttribute('role','alert');
  t.innerText=m; document.body.appendChild(t); setTimeout(function(){t.remove()},6000); }
function proceed(){
  if(S.message){ setTimeout(function(){toast(S.message)},400); return; }
  setTimeout(function(){location.href='%(cart)s/confirm'},400); }
window.addEventListener('message',function(e){ if(e.data=='key'){
  sessionStorage.setItem('key','1'); proceed(); } });
function click_book(){
  if(S.mode=='hosted' && sessionStorage.getItem('cartLaunchTab')!='true'){
    var t=window.open('%(go)s/%(launch)s/72039?intent=x','_blank'); t.opener=null; return; }
  if(!signed()){ window.open('%(signin)s?x=1','_blank','popup'); return; }
  proceed(); }
function row(time,label){ return '<div class="MuiGrid-container"><h6>'+time+
  '</h6><h6>Zumba</h6><button>Sabrina Monahan</button>'+(label===null?'':
  '<button class="MuiButton-contained" onclick="click_book()">'+label+'</button>')+'</div>'; }
function show(d){ document.getElementById('list').innerHTML = d!=20 ?
  '<h6>Monday, Oct 19</h6>' : '<h6>Tuesday, Oct 20</h6>'+row('1:00 PM','Sign Up')+
  row('5:30 PM',S.label)+'<h6>Wednesday, Oct 21</h6>'+row('5:30 PM','Sign Up'); }
</script></body></html>"""

LAUNCH = """<html><body>Loading<script>setTimeout(function(){location.replace(
'%(go)s/auth/otp/72039?next=%%2Fcartv2%%2F72039%%2Fabc&context=branded')},300)</script></body></html>"""

HOSTED = """<html><body><div id=a><h1>Enter your email to continue</h1>
<input type=email name=email><button type=submit onclick="next()">Continue</button></div>
<div id=b style="display:none"><h1>Enter the code we sent you</h1><input id=code>
<button type=button>Resend code</button><span id=alt></span></div><div id=c></div>
<script>
var S = %(S)s;
function el(i){return document.getElementById(i)}
function next(){ setTimeout(function(){ el('a').style.display='none'; el('b').style.display='block';
  if(S.password_offered) el('alt').innerHTML='<button id=pw type=button onclick="pw()">Enter my password instead</button>'; },400); }
function pw(){ el('pw').disabled=true; window.open('%(signin)s?login_hint=x','_blank','popup'); }
window.addEventListener('message',function(e){ if(e.data!='key') return;
  sessionStorage.setItem('key','1'); sessionStorage.setItem('cartLaunchTab','true');
  el('b').style.display='none';
  if(S.profile){ el('c').innerHTML='<h1>A bit more about you for Rossmoor</h1><button>Complete profile</button>'; return; }
  el('c').innerHTML='<h2>Signed in</h2>';
  setTimeout(function(){location.replace('%(cart)s/booking-options?hostedAuth=true')}, S.success_delay); });
</script></body></html>"""

SIGNIN_PAGE = """<html><body><div id=e style="display:%(e)s"><h1>Sign in</h1>
<input id=username><button type=submit onclick="next()">Continue</button></div>
<div id=p style="display:%(p)s"><h1>Enter your Mindbody password</h1><input type=password id=pw>
<button type=submit onclick="done()">Sign In</button><button type=button>Send me a code instead</button></div>
<div role=alert id=msg></div><script>
var S = %(S)s;
if(S.sso) location.href='%(go)s/api/auth-complete';
function next(){ document.getElementById('e').style.display='none'; document.getElementById('p').style.display='block'; }
function done(){ if(S.signin_error){ document.getElementById('msg').innerText=S.signin_error; return; }
  location.href='%(go)s/api/auth-complete'; }
</script></body></html>"""

COMPLETE = """<html><body>ok<script>window.opener.postMessage('key','*');
setTimeout(function(){window.close()},300)</script></body></html>"""

# The cart passes through booking-options on its way to confirm
OPTIONS = """<html><body><h1>Who are you booking for?</h1><script>
if(!%(family)s) setTimeout(function(){location.replace('%(cart)s/confirm')},300)</script></body></html>"""

CONFIRM = """<html><body><h1>Confirm booking</h1><h2>Summary</h2><p>FREE Zumba</p>%(extra)s
<h6>Cancellation policy</h6><p>Free cancellations up to 12 hours before your booking. Late cancellations will be charged $5.00. No-shows will be charged $10.00.</p>
<p id=total>Total due today $0.00</p><button>Back</button>
<button id=cb %(disabled)s onclick="setTimeout(function(){location.href='%(cart)s/%(done)s'},300)">%(confirm)s</button>
<script>if('%(late)s') setTimeout(function(){document.getElementById('total').innerText='Total due today $15.00';
document.getElementById('cb').disabled=false},2500)</script></body></html>"""

DEFAULTS = dict(mode="hosted", label="Sign Up", book="Sign Up", message="",
                auth_delay=0, password_offered=True, profile=False,
                success_delay=600, signin_error="", sso=False,
                password_first=True, family=False, extra="",
                confirm="Confirm booking", disabled="", late="",
                done="complete", launch_dead=False, slow_done=False,
                stale_rows=0, launch="cart-launch")

CLS = {"source": "group_fitness", "start_iso": "2026-10-20T17:30",
       "end_iso": "2026-10-20T18:20", "date": "2026-10-20", "day": "Tuesday",
       "time": "5:30 PM", "name": "Zumba", "instructor": "", "registered": 10,
       "capacity": 25, "online_left": 9, "bookable": True, "mindbody_id": "x"}

BLOCKED, ERROR = (ab.BookingError, "blocked"), (ab.BookingError, "error")
OK = dict(want="booked", pressed=True)
NO = dict(pressed=False)
SCENARIOS = [
    # (name, mock settings, Booker/check options, expected)
    ("new tab: password route to booked", {}, {}, OK),
    ("new tab: password window asks for the email too",
     {"password_first": False}, {}, OK),
    ("new tab: password window finishes by itself", {"sso": True}, {}, OK),
    ("new tab: slow to go on to the cart", {"success_delay": 9000}, {}, OK),
    ("new tab: two classes in one session", {}, {"times": 2}, OK),
    ("new tab: second class, slow session", {"auth_delay": 5500},
     {"times": 2}, OK),
    ("new tab: dry run stops at Confirm", {}, {"dry_run": True},
     dict(want="dry-run", **NO)),
    ("new tab: cart ready, waits for the moment", {}, {"ready": "go"}, OK),
    ("new tab: cart ready, but the moment never comes", {}, {"ready": "no"},
     dict(want="released", **NO)),
    ("new tab: check only leaves the cart", {}, {"check_only": True},
     dict(want="not-held", **NO)),
    ("new tab: wrong password",
     {"signin_error": "Incorrect email or password. Try again or send a "
                      "code instead."}, {},
     dict(error=(ab.SignInError, "rejected"), **NO)),
    ("new tab: locked out",
     {"signin_error": "Too many attempts, account is locked."}, {},
     dict(error=(ab.SignInError, "locked"), **NO)),
    ("new tab: only a code is offered", {"password_offered": False}, {},
     dict(error=(ab.SignInError, "otp"), **NO)),
    ("new tab: wants profile details", {"profile": True}, {},
     dict(error=(ab.SignInError, "stuck"), **NO)),
    ("new tab: at an address we don't know", {"launch": "start-booking"},
     {}, OK),
    ("new tab: never loads", {"launch_dead": True}, {},
     dict(error=(ab.BookingError, "error"), **NO)),
    ("new tab: check on a class she holds",
     {"message": "You are already booked for this class."},
     {"check_only": True}, dict(want="already", **NO)),
    ("popup: password to booked", {"mode": "popup", "password_first": False},
     {}, OK),
    ("popup: already booked message",
     {"mode": "popup", "message": "You are already booked for this class."},
     {}, dict(want="already", **NO)),
    ("popup: can no longer be booked",
     {"mode": "popup", "message": "This can no longer be booked. You may "
      "already be booked for it."}, {}, dict(want="maybe", **NO)),
    ("popup: call to schedule",
     {"mode": "popup", "message": "We're sorry, the business does not allow "
      "this service to be purchased online. Please call to schedule."}, {},
     dict(want="phone-only", **NO)),
    ("cart: a price", {"extra": "<p>Drop-in $15.00</p>"}, {},
     dict(error=BLOCKED, **NO)),
    ("cart: price appears late", {"disabled": "disabled", "late": "1"}, {},
     dict(error=BLOCKED, **NO)),
    ("cart: waiver", {"extra": "<h3>Liability Waiver</h3>"}, {},
     dict(error=BLOCKED, **NO)),
    ("cart: family account step", {"family": True}, {},
     dict(error=BLOCKED, **NO)),
    ("cart: only a purchase button", {"confirm": "Confirm purchase"}, {},
     dict(error=BLOCKED, **NO)),
    ("cart: only a waitlist button",
     {"confirm": "Confirm and join waitlist"}, {}, dict(error=BLOCKED, **NO)),
    ("cart: Confirm never enabled", {"disabled": "disabled"}, {},
     dict(error=ERROR, **NO)),
    ("cart: pressed, never confirmed", {"done": "nothing"}, {},
     dict(error=ERROR, pressed=True)),
    ("cart: slow page after Confirm still counts as pressed",
     {"slow_done": True}, {}, OK),
    ("cart: someone else got it as Confirm was pressed",
     {"done": "lost"}, {}, dict(want="unavailable", **NO)),
    ("cart: session lapsed", {"extra": "<p>Your session expired. Sign in "
     "again to continue.</p>"}, {}, dict(error=ERROR, **NO)),
    ("cart: unclear answer after Confirm", {"done": "unclear"}, {},
     dict(want="maybe", pressed=True)),
    ("row: out-of-date page, then the real one", {"stale_rows": 1}, {}, OK),
    ("row: full", {"label": "Full"}, {}, dict(want="unavailable", **NO)),
    ("row: renamed book button", {"label": "Book", "book": "Book"}, {}, OK),
]


def run(scenario):
    name, mock, opts, want = scenario
    logging.disable(logging.CRITICAL)
    os.environ.update(MINDBODY_EMAIL="test.user@example.com",
                      MINDBODY_PASSWORD="not-a-real-password")
    s = dict(DEFAULTS, **mock)
    if s["label"] == "Full":
        s["label"] = None
    fill = dict(s, S=json.dumps(s), go=GO, cart=CART, signin=SIGNIN,
                family=json.dumps(s["family"]),
                e="none" if s["password_first"] else "block",
                p="block" if s["password_first"] else "none")
    pages = [(BASE, SCHEDULE), (GO + "/" + s["launch"], LAUNCH),
             (GO + "/auth/otp/", HOSTED), (SIGNIN, SIGNIN_PAGE),
             (GO + "/api/auth-complete", COMPLETE),
             (CART + "/booking-options", OPTIONS), (CART + "/confirm", CONFIRM),
             (CART + "/complete", "<html><body><h1>You're booked!</h1></body></html>"),
             # (what the real pages go through on the way)
             (CART + "/lost", "<html><body><p>This time is no longer "
              "available. Choose another time.</p></body></html>"),
             (CART + "/unclear", "<html><body><p>This can no longer be "
              "booked. You may already be booked for it.</p></body></html>"),
             (CART + "/nothing", "<html><body><h2>Processing</h2></body></html>")]

    loads = [0]

    def answer(route):
        url = route.request.url
        if s["launch_dead"] and "/cart-launch/" in url:
            return route.abort("connectionreset")
        if s["slow_done"] and url.startswith(CART + "/complete"):
            time.sleep(5)
        if url.startswith(BASE):
            loads[0] += 1
            if loads[0] <= s["stale_rows"]:
                old = dict(s, label="Unavailable")
                return route.fulfill(
                    status=200, content_type="text/html",
                    body=SCHEDULE % dict(fill, S=json.dumps(old)))
        for prefix, html in pages:
            if route.request.url.startswith(prefix):
                return route.fulfill(status=200, content_type="text/html",
                                     body=html % fill if "%(" in html else html)
        return route.abort()

    ab.CART_WAIT_SECONDS, ab.BOOKED_WAIT_SECONDS = 15, 10
    ab.fresh_class = lambda cls: dict(cls, online_left=0, bookable=False) \
        if not s["stale_rows"] else dict(cls)
    t, got, exc = time.time(), None, None
    with ab.Booker(dry_run=opts.get("dry_run", False)) as b:
        b.ctx.route("**/*", answer)
        b._widget_urls["group_fitness"] = BASE
        try:
            for _ in range(opts.get("times", 1)):
                ready = (lambda: time.sleep(20) or opts["ready"]) \
                    if "ready" in opts else None
                got = b.book(dict(CLS), ready=ready,
                             check_only=opts.get("check_only", False))
        except Exception as e:
            exc = e
        pressed = b.confirm_pressed
    if "error" in want:
        kind, k = want["error"]
        ok = type(exc) is kind and exc.kind == k
    else:
        ok = exc is None and got == want["want"]
    ok = ok and pressed == want["pressed"]
    return ok, "{} {:46} {:12} {} ({:.0f}s)".format(
        "ok  " if ok else "FAIL", name, str(got),
        "" if exc is None else "{}[{}] {}".format(
            type(exc).__name__, getattr(exc, "kind", "-"), str(exc)[:80]),
        time.time() - t)


def main():
    words = " ".join(sys.argv[1:]).lower()
    chosen = [s for s in SCENARIOS if words in s[0].lower()]
    good = 0
    with Pool(min(6, len(chosen) or 1)) as pool:
        for ok, line in pool.imap(run, chosen):
            good += ok
            print(line, flush=True)
    print("{} of {} scenarios passed".format(good, len(chosen)))
    sys.exit(good != len(chosen))


if __name__ == "__main__":
    main()
