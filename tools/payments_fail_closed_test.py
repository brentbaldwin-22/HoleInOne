#!/usr/bin/env python3
"""Payments must fail closed.

Two fallbacks used to turn a misconfigured deployment into a free one:

  * no STRIPE_SECRET_KEY  -> a fake PaymentIntent reporting "succeeded",
    so every golfer was marked paid and sent a confirmation.
  * no STRIPE_WEBHOOK_SECRET -> any unsigned JSON posted to the public
    webhook was trusted, so anyone could forge payment_intent.succeeded.

Both are silent: the app looks like it is taking money. These assertions
exist so neither can come back by accident.

Run: python3 tools/payments_fail_closed_test.py
"""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from app.config import settings  # noqa: E402
from app.services import stripe_service as ss  # noqa: E402

fails = []


def check(label, cond):
    if not cond:
        fails.append(label)


class keys:
    """Temporarily set the Stripe-related settings."""

    def __init__(self, secret="", webhook="", allow_unpaid=False):
        self.want = {
            "stripe_secret_key": secret,
            "stripe_webhook_secret": webhook,
            "allow_unpaid_registration": allow_unpaid,
        }

    def __enter__(self):
        self.saved = {k: getattr(settings, k) for k in self.want}
        for k, v in self.want.items():
            setattr(settings, k, v)

    def __exit__(self, *exc):
        for k, v in self.saved.items():
            setattr(settings, k, v)


def raises(fn, exc_type):
    try:
        fn()
    except exc_type:
        return True
    except Exception:
        return False
    return False


# --- 1. no secret key, no opt-in: refuse, do not fake a success ------------
with keys(secret="", allow_unpaid=False):
    check(
        "a missing secret key refuses the charge",
        raises(lambda: ss.create_registration_payment_intent(1), ss.PaymentsNotConfigured),
    )
    check("payments_configured() is False with no key", ss.payments_configured() is False)

# --- 2. the opt-in still works, for a box where nobody can pay -------------
with keys(secret="", allow_unpaid=True):
    intent = ss.create_registration_payment_intent(1)
    check("the opt-in restores the mock intent", intent.status == "succeeded")
    check("the mock intent is marked mock", intent.id.startswith("pi_mock_"))
    check("payments_configured() is True under the opt-in", ss.payments_configured() is True)

# --- 3. a real key means configured, opt-in or not -------------------------
with keys(secret="sk_test_pretend", allow_unpaid=False):
    check("payments_configured() is True with a key", ss.payments_configured() is True)

# --- 4. no webhook secret: never trust an unsigned body --------------------
#     Not gated by the opt-in. There is no safe unsigned mode: even the
#     Stripe CLI signs what it forwards.
for allow in (False, True):
    with keys(webhook="", allow_unpaid=allow):
        check(
            f"an unsigned webhook is refused (allow_unpaid={allow})",
            raises(lambda: ss.verify_webhook(b'{"type":"payment_intent.succeeded"}', ""),
                   ss.WebhookNotVerifiable),
        )

# --- 5. the register endpoint guards BEFORE it writes anything -------------
#     Otherwise a refused registration still leaves a participant row and
#     an orphaned selfie file behind a 500.
pub = (ROOT / "backend/app/routers/public.py").read_text()
guard = pub.find("if not payments_configured():")
add_row = pub.find("db.add(participant)")
write_selfie = pub.find("fpath.write_bytes(")
check("the register endpoint calls payments_configured()", guard != -1)
if guard != -1:
    check("the guard runs before the participant row is added", guard < add_row)
    check("the guard runs before the selfie is written to disk", guard < write_selfie)

# --- 6. an unverifiable webhook is 503, not 400 ----------------------------
#     Stripe retries 5xx for hours, so events that arrive while the secret
#     is missing still land once it is set. A 400 would discard them.
wh = (ROOT / "backend/app/routers/webhooks.py").read_text()
check("webhooks.py handles WebhookNotVerifiable", "except WebhookNotVerifiable" in wh)
check("an unverifiable webhook answers 503", "HTTPException(503" in wh)
check("a bad signature still answers 400", 'HTTPException(400, f"bad signature' in wh)

# --- 7. the dangerous default stays off ------------------------------------
cfg = (ROOT / "backend/app/config.py").read_text()
check(
    "allow_unpaid_registration defaults to False",
    "allow_unpaid_registration: bool = False" in cfg,
)

if fails:
    for f in fails:
        print(f"FAIL  {f}")
    sys.exit(1)
print("all good")
