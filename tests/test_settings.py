"""Startup check of the account, Stripe and mail settings (settings.py, DECISIONS item 49)."""

import json
from pathlib import Path

import pytest

from nextrecordable.settings import ConfigError, config_check, read_env_file, stripe_link_tiers

EXAMPLE = Path(__file__).resolve().parents[1] / "deploy" / "env.example"

LIVE = {
    "NEXTRECORDABLE_BASE_URL": "https://risk.example.com",
    "NEXTRECORDABLE_CONTACT_EMAIL": "hello@example.com",
    "NEXTRECORDABLE_MAIL_PROVIDER": "smtp",
    "NEXTRECORDABLE_MAIL_FROM": "nextrecordable <keys@example.com>",
    "NEXTRECORDABLE_SMTP_HOST": "smtp.example.com",
    "NEXTRECORDABLE_STRIPE_WEBHOOK_SECRET": "whsec_abc123",
    "NEXTRECORDABLE_STRIPE_LINK_TIERS": json.dumps({"plink_1": "pro", "plink_2": "team"}),
    "NEXTRECORDABLE_PAYMENT_LINK_PRO": "https://buy.stripe.com/abc",
    "NEXTRECORDABLE_PAYMENT_LINK_TEAM": "https://buy.stripe.com/def",
    "NEXTRECORDABLE_STRIPE_PORTAL_URL": "https://billing.stripe.com/p/login/abc",
}


def test_empty_environment_is_fine():
    """CI's container and local runs set nothing; that must start."""
    assert config_check({}) == ([], [])


def test_a_complete_live_setup_is_clean():
    assert config_check(LIVE) == ([], [])


def test_the_example_env_file_starts_but_warns():
    """deploy/env.example is what the runbook copies first: test values must not stop the server."""
    errors, warnings = config_check(read_env_file(EXAMPLE))
    assert errors == []
    text = " ".join(warnings)
    for fragment in ("placeholder id", "WEBHOOK_SECRET", "PAYMENT_LINK_PRO", "dryrun"):
        assert fragment in text, fragment


@pytest.mark.parametrize("value, message", [
    ('{"plink_1": "pro",}', "not valid JSON"),
    ('["plink_1"]', "JSON object"),
    ('{"plink_1": "gold"}', "unknown tier"),
    ('{"plink_1": 3}', "unknown tier"),
])
def test_bad_link_map_is_an_error(value, message):
    env = dict(LIVE, NEXTRECORDABLE_STRIPE_LINK_TIERS=value)
    errors, _ = config_check(env)
    assert len(errors) == 1 and message in errors[0]
    with pytest.raises(ConfigError, match=message):
        stripe_link_tiers(env)


def test_link_map_parses():
    assert stripe_link_tiers(LIVE) == {"plink_1": "pro", "plink_2": "team"}
    assert stripe_link_tiers({}) == {}


@pytest.mark.parametrize("change, message", [
    ({"NEXTRECORDABLE_MAIL_PROVIDER": "pigeon"}, "MAIL_PROVIDER"),
    ({"NEXTRECORDABLE_SMTP_HOST": ""}, "SMTP_HOST is empty"),
    ({"NEXTRECORDABLE_SMTP_PORT": "five"}, "SMTP_PORT"),
    ({"NEXTRECORDABLE_STRIPE_WEBHOOK_SECRET": ""}, "WEBHOOK_SECRET is empty"),
    ({"NEXTRECORDABLE_BASE_URL": "risk.example.com"}, "BASE_URL"),
    ({"NEXTRECORDABLE_TRUSTED_PROXIES": "10.0.0.0/8,caddy"}, "TRUSTED_PROXIES"),
    ({"NEXTRECORDABLE_PAYMENT_LINK_PRO": "http://buy.stripe.com/abc"}, "not an https"),
])
def test_settings_that_would_lose_a_key_are_errors(change, message):
    errors, _ = config_check(dict(LIVE, **change))
    assert any(message in e for e in errors), errors


@pytest.mark.parametrize("change, message", [
    ({"NEXTRECORDABLE_MAIL_PROVIDER": "dryrun"}, "data/outbox"),
    ({"NEXTRECORDABLE_PAYMENT_LINK_PRO": "https://buy.stripe.com/test_abc"}, "test-mode"),
    ({"NEXTRECORDABLE_STRIPE_LINK_TIERS": json.dumps({"price_1": "pro"})}, "plink_"),
    ({"NEXTRECORDABLE_STRIPE_LINK_TIERS": json.dumps({"plink_1": "free"})}, "buys nothing"),
    ({"NEXTRECORDABLE_STRIPE_LINK_TIERS": ""}, "tier metadata"),
    ({"NEXTRECORDABLE_CONTACT_EMAIL": ""}, "CONTACT_EMAIL"),
    ({"NEXTRECORDABLE_MAIL_FROM": ""}, "MAIL_FROM"),
    ({"NEXTRECORDABLE_BASE_URL": "https://risk.example.com/"}, "double slash"),
])
def test_test_mode_settings_are_warnings(change, message):
    errors, warnings = config_check(dict(LIVE, **change))
    assert errors == []
    assert any(message in w for w in warnings), warnings


def test_env_file_reader(tmp_path):
    f = tmp_path / ".env"
    f.write_text('# comment\n\nA=1\nexport B="two words"\nC=\'{"x": "y"}\'\nD=a=b\nnot a line\n')
    assert read_env_file(f) == {"A": "1", "B": "two words", "C": '{"x": "y"}', "D": "a=b"}


def test_check_config_command(tmp_path):
    typer = pytest.importorskip("typer")
    from typer.testing import CliRunner

    from nextrecordable.cli import app

    good, bad = tmp_path / "good.env", tmp_path / "bad.env"
    good.write_text("\n".join(f"{k}={v}" for k, v in LIVE.items()))
    bad.write_text("NEXTRECORDABLE_STRIPE_LINK_TIERS={plink_1: pro}\n")
    runner = CliRunner()
    ok = runner.invoke(app, ["check-config", "--env-file", str(good)])
    assert ok.exit_code == 0 and "Settings OK" in ok.output
    fail = runner.invoke(app, ["check-config", "--env-file", str(bad)])
    assert fail.exit_code == 1 and "not valid JSON" in fail.output
    assert typer


def test_check_config_strict_fails_on_test_mode(tmp_path):
    """--strict is the live-mode gate: the example file's test values must fail it, a live setup passes."""
    from typer.testing import CliRunner

    from nextrecordable.cli import app

    live = tmp_path / "live.env"
    live.write_text("\n".join(f"{k}={v}" for k, v in LIVE.items()))
    runner = CliRunner()
    lenient = runner.invoke(app, ["check-config", "--env-file", str(EXAMPLE)])
    assert lenient.exit_code == 0 and "warning(s)" in lenient.output
    strict = runner.invoke(app, ["check-config", "--env-file", str(EXAMPLE), "--strict"])
    assert strict.exit_code == 1 and "not ready for real customers" in strict.output
    ok = runner.invoke(app, ["check-config", "--env-file", str(live), "--strict"])
    assert ok.exit_code == 0 and "Settings OK" in ok.output


@pytest.mark.parametrize("value, kind, message", [
    ("http://billing.stripe.com/p/login/abc", "error", "not an https"),
    ("https://example.com/portal", "warning", "billing.stripe.com"),
    ("https://billing.stripe.com/p/login/test_abc", "warning", "test-mode portal"),
    ("", "warning", "only cancel by email"),
])
def test_billing_portal_link(value, kind, message):
    errors, warnings = config_check(dict(LIVE, NEXTRECORDABLE_STRIPE_PORTAL_URL=value))
    found = errors if kind == "error" else warnings
    assert any(message in m for m in found), (errors, warnings)
