"""Check the server's account, billing and mail settings before it takes money.

A typo in these settings fails quietly and late. Malformed
NEXTRECORDABLE_STRIPE_LINK_TIERS used to surface only when Stripe delivered
the first webhook, as a 500 on every event, so a paying broker got no key
until someone read the Stripe log. `config_check` reads the settings once at
startup: errors stop the server, warnings are logged. `nextrecordable
check-config` runs the same check against the live environment or an env file
before a restart.

Errors are settings that would lose a customer's key or money. Warnings are
settings that are fine for a test run but wrong for real customers (dry-run
mail, test-mode Payment Links, placeholder values from deploy/env.example).
"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlparse

from .accounts import load_tiers
from .clientip import parse_trusted_proxies

MAIL_PROVIDERS = ("dryrun", "smtp")
PLACEHOLDER = "replace"          # deploy/env.example marks every value to fill in with it
DEFAULT_SENDER_DOMAIN = "example.invalid"


class ConfigError(ValueError):
    """Settings that would lose a paying customer's key; the server refuses to start."""


def stripe_link_tiers(env: dict[str, str]) -> dict[str, str]:
    """The Payment Link to tier map, validated. Raises ConfigError."""
    raw = (env.get("NEXTRECORDABLE_STRIPE_LINK_TIERS") or "").strip()
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"NEXTRECORDABLE_STRIPE_LINK_TIERS is not valid JSON ({exc.msg} at "
                          f"character {exc.pos}). Expected an object like "
                          '{"plink_123": "pro"}.') from exc
    if not isinstance(value, dict):
        raise ConfigError("NEXTRECORDABLE_STRIPE_LINK_TIERS must be a JSON object mapping Payment Link "
                          'ids to tiers, like {"plink_123": "pro"}.')
    tiers = load_tiers()
    bad = {k: v for k, v in value.items() if not isinstance(v, str) or v not in tiers}
    if bad:
        raise ConfigError(f"NEXTRECORDABLE_STRIPE_LINK_TIERS names unknown tier(s) {bad}. "
                          f"Known tiers: {', '.join(tiers)}.")
    return {str(k): v for k, v in value.items()}


def config_check(env: dict[str, str]) -> tuple[list[str], list[str]]:
    """Return (errors, warnings) for the account, billing and mail settings."""
    errors: list[str] = []
    warnings: list[str] = []
    tiers = load_tiers()

    link_tiers: dict[str, str] = {}
    try:
        link_tiers = stripe_link_tiers(env)
    except ConfigError as exc:
        errors.append(str(exc))
    for link, tier in link_tiers.items():
        if PLACEHOLDER in link:
            warnings.append(f"NEXTRECORDABLE_STRIPE_LINK_TIERS still has the placeholder id {link!r}; "
                            "put the real plink_ id from Stripe here.")
        elif not link.startswith("plink_"):
            warnings.append(f"NEXTRECORDABLE_STRIPE_LINK_TIERS key {link!r} does not look like a Payment "
                            "Link id (plink_...). The webhook matches on that id.")
        if tier == "free":
            warnings.append(f"Payment Link {link!r} is mapped to the free tier, so a payment buys nothing.")

    provider = (env.get("NEXTRECORDABLE_MAIL_PROVIDER") or "dryrun").strip().lower()
    base_url = (env.get("NEXTRECORDABLE_BASE_URL") or "").strip()
    sender = env.get("NEXTRECORDABLE_MAIL_FROM") or ""
    if provider not in MAIL_PROVIDERS:
        errors.append(f"NEXTRECORDABLE_MAIL_PROVIDER is {provider!r}; use one of {', '.join(MAIL_PROVIDERS)}.")
    elif provider == "smtp":
        if not (env.get("NEXTRECORDABLE_SMTP_HOST") or "").strip():
            errors.append("NEXTRECORDABLE_MAIL_PROVIDER is smtp but NEXTRECORDABLE_SMTP_HOST is empty, "
                          "so no key email could be sent.")
        port = (env.get("NEXTRECORDABLE_SMTP_PORT") or "587").strip()
        if not port.isdigit() or not 0 < int(port) < 65536:
            errors.append(f"NEXTRECORDABLE_SMTP_PORT is {port!r}; it must be a port number such as 587.")
        if not sender or DEFAULT_SENDER_DOMAIN in sender or PLACEHOLDER in sender:
            warnings.append("NEXTRECORDABLE_MAIL_FROM is unset or a placeholder; providers reject mail from "
                            "an unverified sender.")
    elif base_url.startswith("https://") and link_tiers:
        warnings.append("Mail is still dryrun on a public server with Payment Links mapped: a paying "
                        "customer's key would go to data/outbox, not to them.")

    if base_url:
        parsed = urlparse(base_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            errors.append(f"NEXTRECORDABLE_BASE_URL {base_url!r} is not an http(s) address; key emails "
                          "link to it.")
        elif base_url.endswith("/"):
            warnings.append("NEXTRECORDABLE_BASE_URL ends with '/'; links in emails would get a double slash.")

    try:
        parse_trusted_proxies(env.get("NEXTRECORDABLE_TRUSTED_PROXIES"))
    except ValueError as exc:
        errors.append(f"NEXTRECORDABLE_TRUSTED_PROXIES is not a comma list of addresses or CIDRs ({exc}).")

    secret = (env.get("NEXTRECORDABLE_STRIPE_WEBHOOK_SECRET") or "").strip()
    links = {t: (env.get(f"NEXTRECORDABLE_PAYMENT_LINK_{t.upper()}") or "").strip() for t in tiers}
    shown = {t: u for t, u in links.items() if u}
    if shown or link_tiers:
        if not secret:
            errors.append("Payment Links are set but NEXTRECORDABLE_STRIPE_WEBHOOK_SECRET is empty, so every "
                          "Stripe event would be refused and no key sent.")
        elif PLACEHOLDER in secret or not secret.startswith("whsec_"):
            warnings.append("NEXTRECORDABLE_STRIPE_WEBHOOK_SECRET is a placeholder or not a whsec_ secret; "
                            "Stripe events will fail the signature check.")
    for tier, url in shown.items():
        if tier == "free":
            warnings.append("NEXTRECORDABLE_PAYMENT_LINK_FREE is set but the free tier has no checkout.")
        if not url.startswith("https://"):
            errors.append(f"NEXTRECORDABLE_PAYMENT_LINK_{tier.upper()} is not an https address.")
        elif PLACEHOLDER in url:
            warnings.append(f"NEXTRECORDABLE_PAYMENT_LINK_{tier.upper()} is still the placeholder; the "
                            "pricing page button leads nowhere.")
        elif "/test_" in url:
            warnings.append(f"NEXTRECORDABLE_PAYMENT_LINK_{tier.upper()} is a Stripe test-mode link; no real "
                            "payment can be taken.")
    if shown and not link_tiers:
        warnings.append("Payment Links are shown on /pricing but NEXTRECORDABLE_STRIPE_LINK_TIERS is empty; "
                        "a purchase only gets a key if the link carries tier metadata.")

    portal = (env.get("NEXTRECORDABLE_STRIPE_PORTAL_URL") or "").strip()
    if portal:
        host = urlparse(portal).netloc
        if not portal.startswith("https://"):
            errors.append("NEXTRECORDABLE_STRIPE_PORTAL_URL is not an https address; it goes in key emails.")
        elif PLACEHOLDER in portal:
            warnings.append("NEXTRECORDABLE_STRIPE_PORTAL_URL is still the placeholder.")
        elif host != "billing.stripe.com":
            warnings.append(f"NEXTRECORDABLE_STRIPE_PORTAL_URL points at {host}, not billing.stripe.com; "
                            "use the customer portal login link from the Stripe dashboard.")
        elif "/test_" in portal:
            warnings.append("NEXTRECORDABLE_STRIPE_PORTAL_URL is a Stripe test-mode portal link.")
    elif shown:
        warnings.append("NEXTRECORDABLE_STRIPE_PORTAL_URL is empty, so customers can only cancel by email.")

    contact = (env.get("NEXTRECORDABLE_CONTACT_EMAIL") or "").strip()
    if shown and not contact:
        warnings.append("NEXTRECORDABLE_CONTACT_EMAIL is empty; the terms, privacy and refund pages show "
                        "a placeholder where customers look for a contact.")
    return errors, warnings


def read_env_file(path: Path | str) -> dict[str, str]:
    """KEY=VALUE lines as Docker Compose reads them: comments and blanks skipped, outer quotes removed."""
    env: dict[str, str] = {}
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        env[key.strip()] = value
    return env
