"""Stripe wrapper. Refuses to pretend a payment happened when it cannot take one."""
from __future__ import annotations

import secrets
from dataclasses import dataclass

from ..config import settings


@dataclass
class PaymentIntent:
    id: str
    client_secret: str
    status: str  # "requires_payment_method" | "succeeded"


class PaymentsNotConfigured(RuntimeError):
    """No Stripe secret key, and free registration was not opted into."""


class WebhookNotVerifiable(RuntimeError):
    """No Stripe webhook secret, so no signature can be checked."""


def payments_configured() -> bool:
    """True when a card can actually be charged, or free entry is deliberate.

    The register endpoint asks this before it writes anything, so a
    deployment that has lost its Stripe key turns golfers away at the
    door instead of part-building a participant row and leaving an
    orphaned selfie on disk behind a 500.
    """
    return bool(settings.stripe_secret_key) or settings.allow_unpaid_registration


def create_registration_payment_intent(
    participant_id: int,
    amount_cents: int | None = None,
) -> PaymentIntent:
    amount = amount_cents if amount_cents is not None else settings.registration_price_cents
    if not settings.stripe_secret_key:
        if not settings.allow_unpaid_registration:
            # Returning a "succeeded" intent here is what used to hand
            # out free rounds. Refusing is the only safe answer: the
            # caller cannot tell a real payment from a fake one, and
            # the golfer cannot tell either.
            raise PaymentsNotConfigured(
                "No STRIPE_SECRET_KEY is set, so this registration cannot be "
                "charged. Set the key, or set ALLOW_UNPAID_REGISTRATION=true "
                "to let golfers register free on purpose."
            )
        fake_id = f"pi_mock_{participant_id}_{secrets.token_hex(6)}"
        return PaymentIntent(id=fake_id, client_secret=f"{fake_id}_secret", status="succeeded")

    import stripe  # imported lazily to avoid requiring a key in tests

    stripe.api_key = settings.stripe_secret_key
    intent = stripe.PaymentIntent.create(
        amount=amount,
        currency="usd",
        metadata={"participant_id": str(participant_id)},
        automatic_payment_methods={"enabled": True},
    )
    return PaymentIntent(id=intent.id, client_secret=intent.client_secret, status=intent.status)


def refund_payment_intent(payment_intent_id: str | None) -> dict:
    """Refund a Participant's payment. Mock-mode is a no-op success.
    Returns {ok, mode, refund_id?, error?}."""
    if not payment_intent_id or payment_intent_id.startswith(("pi_mock_", "group_via_")):
        return {"ok": True, "mode": "mock", "refund_id": None}
    if not settings.stripe_secret_key:
        return {"ok": True, "mode": "mock-no-key", "refund_id": None}

    import stripe

    stripe.api_key = settings.stripe_secret_key
    try:
        refund = stripe.Refund.create(payment_intent=payment_intent_id)
        return {"ok": True, "mode": "stripe", "refund_id": refund.id}
    except Exception as exc:  # pragma: no cover
        return {"ok": False, "mode": "stripe", "error": str(exc)}


def cancel_payment_intent(payment_intent_id: str | None) -> dict:
    """Stop an abandoned intent from ever being confirmed.

    Returns {ok, mode, status?, error?}. `status` is what Stripe says the
    intent is now.

    THE POINT IS THE RACE. Deleting an unpaid registration while its
    intent is still confirmable means a tab left open on the card screen
    could pay us an hour later, for a golfer who no longer exists -- the
    webhook would find nobody and return {"ok": true} either way. A
    cancelled intent cannot be confirmed, so cancelling first closes it.

    A cancel that fails with "already succeeded" is not an error, it is
    news: they paid. The caller must read `status` and keep the row.
    """
    if not payment_intent_id or payment_intent_id.startswith(("pi_mock_", "group_via_")):
        return {"ok": True, "mode": "mock", "status": "canceled"}
    if not settings.stripe_secret_key:
        return {"ok": True, "mode": "mock-no-key", "status": "canceled"}

    import stripe

    stripe.api_key = settings.stripe_secret_key
    try:
        intent = stripe.PaymentIntent.cancel(payment_intent_id)
        return {"ok": True, "mode": "stripe", "status": intent.status}
    except Exception as exc:  # pragma: no cover - network/stripe errors
        # Read the status rather than guessing from the message: the one
        # failure we must not treat as "gone" is an intent that succeeded.
        try:
            status = stripe.PaymentIntent.retrieve(payment_intent_id).status
        except Exception:  # noqa: BLE001
            status = None
        return {"ok": False, "mode": "stripe", "status": status, "error": str(exc)}


def verify_webhook(payload: bytes, sig_header: str) -> dict:
    if not settings.stripe_webhook_secret:
        # This used to json.loads() the body and hand it back unchecked,
        # which made /api/webhooks/stripe a public endpoint for marking
        # any participant paid. There is no safe unsigned mode: even the
        # Stripe CLI signs what it forwards, so local work has a secret
        # to use. Fail instead.
        raise WebhookNotVerifiable(
            "No STRIPE_WEBHOOK_SECRET is set, so this event's signature "
            "cannot be checked."
        )

    import stripe

    stripe.api_key = settings.stripe_secret_key
    return stripe.Webhook.construct_event(payload, sig_header, settings.stripe_webhook_secret)
