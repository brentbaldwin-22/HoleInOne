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

# --- 8. the payment is committed BEFORE anyone is told about it ----------
#     notify_registration_confirmed used to run before db.commit(). That
#     was harmless while send_email only wrote a log line, but once SMTP
#     was configured a Gmail auth failure raised, the commit never ran,
#     and a golfer who had paid was recorded as unpaid.
def body(src, start, end_markers):
    i = src.index(start)
    ends = [src.index(m, i + 1) for m in end_markers if m in src[i + 1:]]
    return src[i:min(ends)] if ends else src[i:]


hook = body(wh, "async def stripe_webhook", ["\n@router.", "\n# ---"])
commit = hook.find("db.commit()")
notify = hook.find("notify_registration_confirmed")
check("the webhook commits the payment", commit != -1)
check("the webhook still sends a confirmation", notify != -1)
if commit != -1 and notify != -1:
    check("the webhook commits BEFORE it notifies", commit < notify)
# Scoped to AFTER the notify call: stripe_webhook already has an
# `except Exception` for the signature check further up, which made
# an unscoped search pass even with the notify guard removed.
if notify != -1:
    check("the webhook's notify cannot undo the payment",
          "except Exception" in hook[notify:])

reg = body(pub, "async def register(", ["\n@router."])
r_commit = reg.find("db.commit()")
r_notify = reg.find("notify_registration_confirmed")
check("register commits the row", r_commit != -1)
if r_commit != -1 and r_notify != -1:
    check("register commits BEFORE it notifies", r_commit < r_notify)
    check("register's notify is guarded", "except Exception" in reg[r_notify:])

# --- 9. a golfer who pays must be reachable -------------------------------
#     Registration accepted "mobile or email". SMS is unconfigured, so a
#     mobile-only golfer got nothing: not the confirmation, and not the
#     gallery link they paid $20 for. send_email(None, ...) returns
#     silently, so nothing anywhere flagged it.
# Anchored to the raise, not the bare condition: public.py already had
# an `if not email.strip():` inside the `if user:` block for defaulting
# the address from the account, which made a looser check pass even with
# this guard removed.
check(
    "register requires an email address",
    'if not email.strip():\n        raise HTTPException(400, "email required")' in pub,
)
check(
    "register no longer accepts mobile-only",
    "if not (mobile.strip() or email.strip()):" not in pub,
)

reg_jsx = (ROOT / "frontend/src/pages/Register.jsx").read_text()
check(
    "the email field is required in the form",
    'required type="email"' in reg_jsx or 'type="email" required' in reg_jsx,
)
check("the form validates email before submitting", "if (!email)" in reg_jsx)

# Promising a text that cannot arrive is the same defect one layer up.
conf = (ROOT / "frontend/src/pages/Confirmation.jsx").read_text()
check("the confirmation page does not promise a text", "in your texts" not in conf)

if fails:
    for f in fails:
        print(f"FAIL  {f}")
    sys.exit(1)
print("all good")
