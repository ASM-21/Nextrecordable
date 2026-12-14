"""Stripe webhook: verify, then create, upgrade or downgrade accounts.

Payment Links create Checkout Sessions. On `checkout.session.completed` the
session names its payment link (`payment_link`, a plink_ id); the mapping
from link to tier comes from NEXTRECORDABLE_STRIPE_LINK_TIERS, a JSON object
such as {"plink_123": "pro", "plink_456": "team"}. A new account gets a key
by email. Events are processed once each (Stripe retries).

Payment that has not cleared yet: a Checkout Session paid by a delayed
method (ACH bank debit, which brokers' finance teams often use) completes
with `payment_status = "unpaid"`. No account is made then; the key goes out
on `checkout.session.async_payment_succeeded`, once the money has arrived.
A failed delayed payment (`async_payment_failed`) creates nothing.

Cancellation: `customer.subscription.deleted` drops to Free only the
accounts paid for by that subscription. A broker who bought Team and then
cancelled the old Pro subscription keeps Team. Accounts made before the
subscription id was recorded fall back to the old rule (every account of the
customer).

Signature check follows Stripe's documented scheme: the Stripe-Signature
header carries `t=<unix time>` and one or more `v1=<hex>`; the expected value
is HMAC-SHA256(endpoint secret, f"{t}.{raw body}"). Requests older than five
minutes are refused.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Any

from .accounts import AccountStore, load_tiers
from .mailer import Mailer, key_email

TOLERANCE_SECONDS = 300
# Checkout payment_status values that mean the money is in (or none was due).
PAID_STATUSES = ("paid", "no_payment_required")


class SignatureError(Exception):
    pass


def sign(payload: bytes, secret: str, timestamp: int | None = None) -> str:
    """A valid Stripe-Signature header for `payload` (tests and local replays)."""
    t = int(time.time()) if timestamp is None else timestamp
    mac = hmac.new(secret.encode(), f"{t}.".encode() + payload, hashlib.sha256).hexdigest()
    return f"t={t},v1={mac}"


def verify(payload: bytes, header: str | None, secret: str, *, now: float | None = None) -> dict[str, Any]:
    if not secret:
        raise SignatureError("webhook secret not configured")
    if not header:
        raise SignatureError("missing Stripe-Signature header")
    parts: dict[str, list[str]] = {}
    for item in header.split(","):
        k, _, v = item.strip().partition("=")
        parts.setdefault(k, []).append(v)
    try:
        t = int(parts["t"][0])
    except (KeyError, ValueError) as exc:
        raise SignatureError("no timestamp in signature") from exc
    if abs((now or time.time()) - t) > TOLERANCE_SECONDS:
        raise SignatureError("timestamp outside tolerance")
    expected = hmac.new(secret.encode(), f"{t}.".encode() + payload, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(expected, v) for v in parts.get("v1", [])):
        raise SignatureError("signature mismatch")
    return json.loads(payload)


def handle_event(event: dict[str, Any], store: AccountStore, mailer: Mailer, *,
                 link_tiers: dict[str, str], base_url: str, portal_url: str | None = None) -> dict[str, Any]:
    """Apply one verified event. Returns what happened (never the key).

    If anything fails (the key email above all), the event is forgotten and
    the error propagates: the webhook answers 500 and Stripe retries, rather
    than a paying customer holding an account whose key never arrived.
    """
    etype, eid = event.get("type", ""), event.get("id", "")
    if store.seen_event(eid, etype):
        return {"status": "duplicate", "type": etype}
    try:
        return _apply(event, etype, store, mailer, link_tiers=link_tiers, base_url=base_url,
                      portal_url=portal_url)
    except Exception:
        store.forget_event(eid)
        raise


def _apply(event: dict[str, Any], etype: str, store: AccountStore, mailer: Mailer, *,
           link_tiers: dict[str, str], base_url: str, portal_url: str | None = None) -> dict[str, Any]:
    obj = (event.get("data") or {}).get("object") or {}
    if etype == "checkout.session.completed" and obj.get("payment_status") not in PAID_STATUSES:
        return {"status": "awaiting_payment", "type": etype,
                "reason": "payment not cleared; the key is sent on checkout.session.async_payment_succeeded"}
    if etype in ("checkout.session.completed", "checkout.session.async_payment_succeeded"):
        tier = link_tiers.get(obj.get("payment_link") or "") or (obj.get("metadata") or {}).get("tier")
        email = (obj.get("customer_details") or {}).get("email") or obj.get("customer_email")
        if tier not in load_tiers() or not email:
            return {"status": "ignored", "type": etype, "reason": "unknown payment link or no email"}
        customer, subscription = obj.get("customer"), obj.get("subscription")
        existing = store.by_stripe_customer(customer) if customer else []
        if existing:
            for a in existing:
                store.set_tier(a.id, tier)
                if subscription:
                    store.set_subscription(a.id, subscription)
            return {"status": "upgraded", "type": etype, "tier": tier, "accounts": [a.id for a in existing]}
        account, key = store.create(email, tier, stripe_customer=customer, stripe_subscription=subscription)
        subject, body = key_email(load_tiers()[tier]["name"], key, base_url, portal_url)
        try:
            mailer.send(email, subject, body)
        except Exception:
            # The key was never delivered: remove the account so the retry starts clean.
            store.delete(account.id)
            raise
        return {"status": "created", "type": etype, "tier": tier, "account": account.id,
                "key_prefix": account.key_prefix}
    if etype == "customer.subscription.deleted":
        sub = obj.get("id") or ""
        accounts = [a for a in store.by_stripe_customer(obj.get("customer") or "")
                    if store.stripe_subscription(a.id) in (None, sub)]
        if sub:
            accounts += [a for a in store.by_stripe_subscription(sub) if a.id not in {b.id for b in accounts}]
        for a in accounts:
            store.set_tier(a.id, "free")
        return {"status": "downgraded", "type": etype, "accounts": [a.id for a in accounts]}
    return {"status": "ignored", "type": etype}
