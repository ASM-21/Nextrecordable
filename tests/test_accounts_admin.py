"""Operating accounts for the first customers: admin commands, delayed payments, cancellations, client ids."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from nextrecordable import billing
from nextrecordable.accounts import AccountStore
from nextrecordable.clientip import client_address, parse_trusted_proxies
from nextrecordable.mailer import DryRunMailer

LINKS = {"plink_pro": "pro", "plink_team": "team"}


def session(eid: str, link: str, *, etype: str = "checkout.session.completed", status: str = "paid",
            customer: str = "cus_1", subscription: str = "sub_1", email: str = "broker@example.com") -> dict:
    return {"id": eid, "type": etype, "data": {"object": {
        "payment_link": link, "customer": customer, "subscription": subscription, "payment_status": status,
        "customer_details": {"email": email}}}}


def deleted(eid: str, subscription: str, customer: str = "cus_1") -> dict:
    return {"id": eid, "type": "customer.subscription.deleted",
            "data": {"object": {"id": subscription, "customer": customer}}}


def handle(event, store, mail):
    return billing.handle_event(event, store, mail, link_tiers=LINKS, base_url="https://x")


def emailed_key(mail: DryRunMailer, i: int = -1) -> str:
    return next(line.strip() for line in mail.sent[i]["body"].splitlines() if line.strip().startswith("nr_"))


# ------------------------------------------------------------------ billing

def test_bank_debit_checkout_waits_for_the_money(tmp_path):
    """Before: an ACH checkout (payment_status "unpaid") got a working key days before the debit cleared,
    and kept it if the debit then failed."""
    store, mail = AccountStore(tmp_path / "a.sqlite"), DryRunMailer(tmp_path / "o")
    res = handle(session("evt_1", "plink_team", status="unpaid"), store, mail)
    assert res["status"] == "awaiting_payment" and not mail.sent and store.list_accounts() == []
    failed = handle(session("evt_2", "plink_team", etype="checkout.session.async_payment_failed",
                            status="unpaid"), store, mail)
    assert failed["status"] == "ignored" and store.list_accounts() == []
    ok = handle(session("evt_3", "plink_team", etype="checkout.session.async_payment_succeeded"), store, mail)
    assert ok["status"] == "created" and ok["tier"] == "team" and len(mail.sent) == 1
    assert store.verify(emailed_key(mail)).tier == "team"


def test_card_checkout_still_sends_the_key_at_once(tmp_path):
    store, mail = AccountStore(tmp_path / "a.sqlite"), DryRunMailer(tmp_path / "o")
    assert handle(session("evt_1", "plink_pro"), store, mail)["status"] == "created"
    free_trial = session("evt_2", "plink_pro", status="no_payment_required", customer="cus_2", email="b@example.com")
    assert handle(free_trial, store, mail)["status"] == "created" and len(mail.sent) == 2


def test_cancelling_the_old_subscription_keeps_the_new_tier(tmp_path):
    """Before: any subscription.deleted for the customer dropped every account to Free, so a broker who
    moved from Pro to Team and then cancelled the Pro subscription lost Team while still paying for it."""
    store, mail = AccountStore(tmp_path / "a.sqlite"), DryRunMailer(tmp_path / "o")
    handle(session("evt_1", "plink_pro", subscription="sub_pro"), store, mail)
    key = emailed_key(mail)
    up = handle(session("evt_2", "plink_team", subscription="sub_team"), store, mail)
    assert up["status"] == "upgraded" and store.verify(key).tier == "team"
    old = handle(deleted("evt_3", "sub_pro"), store, mail)
    assert old["accounts"] == [] and store.verify(key).tier == "team"
    new = handle(deleted("evt_4", "sub_team"), store, mail)
    assert new["status"] == "downgraded" and store.verify(key).tier == "free"


def test_accounts_without_a_recorded_subscription_fall_back_to_the_customer(tmp_path):
    store, mail = AccountStore(tmp_path / "a.sqlite"), DryRunMailer(tmp_path / "o")
    acct, key = store.create("legacy@example.com", "pro", stripe_customer="cus_9")
    res = handle(deleted("evt_1", "sub_unknown", customer="cus_9"), store, mail)
    assert res["accounts"] == [acct.id] and store.verify(key).tier == "free"


# ------------------------------------------------------------------ store

def test_rotate_key_keeps_tier_usage_and_stripe_link(tmp_path):
    store = AccountStore(tmp_path / "a.sqlite")
    acct, old = store.create("Pilot@Example.com", "team", stripe_customer="cus_5", stripe_subscription="sub_5")
    store.meter(acct, 12)
    same, new = store.rotate_key(acct.id)
    assert new != old and store.verify(old) is None and store.verify(new).id == acct.id
    assert same.tier == "team" and same.stripe_customer == "cus_5" and store.usage(acct.id) == 12
    assert store.stripe_subscription(acct.id) == "sub_5"
    with pytest.raises(KeyError):
        store.rotate_key(999)


def test_list_accounts_shows_usage_and_never_the_key(tmp_path):
    store = AccountStore(tmp_path / "a.sqlite")
    a, key_a = store.create("a@example.com", "pro")
    b, _ = store.create("b@example.com", "free")
    store.meter(a, 3)
    store.deactivate(b.id)
    rows = store.list_accounts()
    assert [(r["id"], r["tier"], r["active"], r["lookups_this_month"]) for r in rows] == [
        (a.id, "pro", True, 3), (b.id, "free", False, 0)]
    assert key_a not in repr(rows) and "key_hash" not in rows[0]
    assert store.find(999) is None and store.find(a.id).email == "a@example.com"
    store.reactivate(b.id)
    assert store.find(b.id).active


# ------------------------------------------------------------------ client address

@pytest.mark.parametrize(("peer", "header", "expected"), [
    ("198.51.100.7", "", "198.51.100.7"),                          # direct, no header
    ("198.51.100.7", "1.2.3.4", "198.51.100.7"),                   # direct client making up a header
    ("172.18.0.3", "198.51.100.7", "198.51.100.7"),                # Caddy on the Compose network
    ("172.18.0.3", "1.2.3.4, 198.51.100.7", "198.51.100.7"),       # client-typed entry, then Caddy's
    ("127.0.0.1", "10.0.0.5, 198.51.100.7, 172.18.0.3", "198.51.100.7"),  # two proxies
    ("172.18.0.3", "10.1.2.3", "10.1.2.3"),                        # all private: the far end
    ("testclient", "1.2.3.4", "testclient"),                       # not an address: never trusted
    (None, "", "unknown"),
])
def test_client_address(peer, header, expected):
    assert client_address(peer, header, parse_trusted_proxies(None)) == expected


def test_trusted_proxies_can_be_configured():
    assert client_address("172.18.0.3", "1.2.3.4", parse_trusted_proxies("none")) == "172.18.0.3"
    only = parse_trusted_proxies("203.0.113.10, 2001:db8::/32")
    assert client_address("203.0.113.10", "198.51.100.7", only) == "198.51.100.7"
    assert client_address("172.18.0.3", "198.51.100.7", only) == "172.18.0.3"


# ------------------------------------------------------------------ CLI

def test_accounts_cli_issue_list_reissue_tier_and_deactivate(tmp_path, monkeypatch):
    typer_testing = pytest.importorskip("typer.testing")
    from nextrecordable import cli

    db = tmp_path / "accounts.sqlite"
    monkeypatch.setenv("NEXTRECORDABLE_OUTBOX_DIR", str(tmp_path / "outbox"))
    monkeypatch.delenv("NEXTRECORDABLE_MAIL_PROVIDER", raising=False)
    runner = typer_testing.CliRunner()

    def run(*args):
        res = runner.invoke(cli.app, ["accounts", *args, "--accounts-db", str(db)])
        assert res.exit_code == 0, res.output
        return res.output

    out = run("issue", "Pilot@Broker.example", "--tier", "team")
    key = next(w for w in out.split() if w.startswith("nr_"))
    store = AccountStore(db)
    acct = store.verify(key)
    assert acct.tier == "team" and acct.email == "pilot@broker.example"

    listing = run("list")
    assert "pilot@broker.example" in listing and key not in listing and "0 / 25,000" in listing

    out = run("reissue", str(acct.id), "--send")
    assert "pilot@broker.example" in out and store.verify(key) is None
    eml = next((tmp_path / "outbox").glob("*.eml")).read_text()
    new_key = next(line.strip() for line in eml.splitlines() if line.strip().startswith("nr_"))
    assert store.verify(new_key).tier == "team" and new_key not in out

    run("set-tier", str(acct.id), "pro")
    assert store.verify(new_key).tier == "pro"
    run("deactivate", str(acct.id))
    assert store.verify(new_key) is None
    run("reactivate", str(acct.id))
    assert store.verify(new_key).id == acct.id

    bad = runner.invoke(cli.app, ["accounts", "set-tier", "999", "pro", "--accounts-db", str(db)])
    assert bad.exit_code == 1 and "No account 999" in bad.output
    bad = runner.invoke(cli.app, ["accounts", "issue", "x@example.com", "--tier", "gold", "--accounts-db", str(db)])
    assert bad.exit_code == 1 and "Unknown tier" in bad.output


# ------------------------------------------------------------------ backups

def test_backup_is_a_working_copy_taken_while_the_store_is_open(tmp_path):
    from nextrecordable.accounts import backup

    store = AccountStore(tmp_path / "accounts.sqlite")
    _, key = store.create("a@example.com", "pro")
    store.create("b@example.com", "team")
    done = backup(tmp_path / "accounts.sqlite", tmp_path / "backups", now=datetime(2026, 12, 12, 9, tzinfo=UTC))
    assert done.accounts == 2 and done.path.name == "accounts-2026-12-12T090000Z.sqlite"
    assert not list((tmp_path / "backups").glob(".*partial"))
    restored = AccountStore(done.path)
    assert restored.verify(key).email == "a@example.com"


def test_backup_keeps_the_newest_and_leaves_other_files(tmp_path):
    from nextrecordable.accounts import backup

    AccountStore(tmp_path / "accounts.sqlite").create("a@example.com", "pro")
    dest = tmp_path / "backups"
    dest.mkdir()
    (dest / "notes.txt").write_text("keep me")
    made = [backup(tmp_path / "accounts.sqlite", dest, keep=3, now=datetime(2026, 12, d, tzinfo=UTC)).path
            for d in range(1, 6)]
    left = sorted(p.name for p in dest.glob("accounts-*.sqlite"))
    assert left == [p.name for p in made[-3:]]
    assert (dest / "notes.txt").exists()


def test_backup_of_a_missing_file_fails_without_creating_one(tmp_path):
    from nextrecordable.accounts import backup

    with pytest.raises(FileNotFoundError):
        backup(tmp_path / "nope.sqlite", tmp_path / "backups")
    assert not (tmp_path / "nope.sqlite").exists()


def test_backup_command(tmp_path):
    pytest.importorskip("typer.testing")
    from typer.testing import CliRunner

    from nextrecordable.cli import app

    AccountStore(tmp_path / "accounts.sqlite").create("a@example.com", "pro")
    runner = CliRunner()
    out = runner.invoke(app, ["accounts", "backup", "--accounts-db", str(tmp_path / "accounts.sqlite")])
    assert out.exit_code == 0 and "Backed up 1 account" in out.output
    assert len(list((tmp_path / "backups").glob("accounts-*.sqlite"))) == 1
    missing = runner.invoke(app, ["accounts", "backup", "--accounts-db", str(tmp_path / "none.sqlite")])
    assert missing.exit_code == 1 and not (tmp_path / "none.sqlite").exists()
