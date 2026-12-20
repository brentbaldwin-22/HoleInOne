"""Unpaid registrations are not golfers, and do not linger.

Source checks where importing the app is not possible on this Python
(deps.py uses PEP 604 `str | None` at runtime and 3.9 cannot read it),
runtime checks where the module imports cleanly on its own.

Run:  python3 tools/abandoned_registration_test.py
"""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

FAILED = []


def check(label, ok):
    print(f"  {'ok  ' if ok else 'FAIL'}  {label}")
    if not ok:
        FAILED.append(label)


src = lambda p: (ROOT / p).read_text()

cfg = src("backend/app/config.py")
stripe_src = src("backend/app/services/stripe_service.py")
swept = src("backend/app/services/abandoned.py")
gal = src("backend/app/routers/gallery.py")
pub = src("backend/app/routers/public.py")
main = src("backend/app/main.py")

print("\n1. the window exists and is live by default")
check("a 45 minute window is configured",
      "abandoned_registration_minutes: int = 45" in cfg)
check("dry run is OFF by default, so the sweeper actually sweeps",
      "abandoned_sweep_dry_run: bool = False" in cfg)

print("\n2. the intent is cancelled, and a paid one is never deleted")
check("stripe_service can cancel an intent",
      "def cancel_payment_intent(" in stripe_src)
check("cancel returns the resulting status, not just ok",
      '"status": intent.status' in stripe_src)
check("a failed cancel re-reads the status rather than guessing",
      "PaymentIntent.retrieve(payment_intent_id).status" in stripe_src)

body = swept[swept.index("def sweep_abandoned("):]
cancel_at = body.index("cancel_payment_intent(")
delete_at = body.index("db.delete(p)")
check("the intent is cancelled BEFORE the row is deleted", cancel_at < delete_at)
succeeded_at = body.index('res.get("status") == "succeeded"')
check("the succeeded case is handled before any delete", succeeded_at < delete_at)
check("a golfer who had actually paid is kept and marked paid",
      "p.paid = True" in body and "kept and marked paid" in body)
# Only the succeeded branch itself -- stopping at the next branch,
# because that one has a `continue` of its own and searching the
# whole span between here and the delete would find it instead.
seg = body[succeeded_at:body.index('if not res.get("ok")', succeeded_at)]
check("...and that branch does not fall through to the delete",
      "continue" in seg)
check("...and it is the LAST thing that branch does",
      seg.rstrip().endswith("continue"))

print("\n3. nothing with clips is swept")
check("a participant holding clips is skipped",
      "if p.clips:" in body and "leaving it" in body)
check("a delete that the database refuses is rolled back, not ignored",
      "db.rollback()" in body and "could not delete" in body)

check("a refunded golfer is never swept (a refund also sets paid=False)",
      "Participant.refunded_at.is_(None)" in body)

print("\n4. an unpaid registration is not a golfer")
check("the gallery refuses an unpaid token",
      'if not p.paid:' in gal and 'raise HTTPException(402' in gal)
check("...inside _get_participant, so every gallery route is covered",
      gal.index("def _get_participant") < gal.index("if not p.paid:")
      < gal.index("def get_gallery"))

print("\n5. abandoned rows stop holding a tee-time place")
check("seats are counted by a helper, not a raw count",
      "def _seats_taken(" in pub)
check("the helper counts paid OR still-inside-the-window",
      "or_(Participant.paid.is_(True), Participant.created_at >= cutoff)" in pub)
check("the helper uses the same window as the sweeper",
      "settings.abandoned_registration_minutes" in pub)
check("no raw all-rows seat count survives",
      "db.query(Participant).filter(Participant.tee_time_id == tt.id).count()" not in pub)
check("both seat counts go through the helper",
      pub.count("_seats_taken(db, tt.id)") == 2)

print("\n6. the route decorator is still on the endpoint")
dec = '@router.get("/courses/{course_token}/tee-times", response_model=list[TeeTimeOut])\n'
check("the tee-times decorator sits on available_tee_times",
      dec + "def available_tee_times(" in pub)
check("...and NOT on the helper", dec + "def _seats_taken" not in pub)

print("\n7. the sweeper is actually started")
check("main.py starts it", "abandoned.start_abandoned_sweeper()" in main)
check("a failure to start cannot take the app down with it",
      "abandoned sweeper did not start" in main)

print("\n8. runtime: the config and the cancel really behave")
from app.config import settings  # noqa: E402
from app.services import stripe_service  # noqa: E402

check("settings expose the window", settings.abandoned_registration_minutes == 45)
check("dry run really defaults False", settings.abandoned_sweep_dry_run is False)
r = stripe_service.cancel_payment_intent("pi_mock_1_abc")
check("a mock intent cancels without calling Stripe",
      r["ok"] and r["mode"] == "mock" and r["status"] == "canceled")
r = stripe_service.cancel_payment_intent(None)
check("a missing intent id is not an error", r["ok"])

print()
if FAILED:
    print(f"{len(FAILED)} FAILED:")
    for f in FAILED:
        print("   -", f)
    sys.exit(1)
print("all good")
