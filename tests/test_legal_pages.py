"""Draft terms, privacy and refund pages: served, linked, and plainly marked as drafts."""

from __future__ import annotations

import re

import pytest

from nextrecordable.api import LEGAL_PAGES, render_legal, render_pricing
from nextrecordable.mailer import key_email

ENV = {"NEXTRECORDABLE_CONTACT_EMAIL": "hello@example.com"}


@pytest.mark.parametrize("name", LEGAL_PAGES)
def test_legal_page_renders_with_contact_and_draft_banner(name):
    page = render_legal(name, ENV)
    assert page.startswith("<!doctype html>")
    assert "Draft, pending legal review" in page
    assert "hello@example.com" in page and "{contact}" not in page
    assert not re.search(r"\{[a-z_]+\}", page), "unfilled template field"
    for other in LEGAL_PAGES:
        assert f'href="/{other}"' in page


def test_legal_page_without_contact_shows_placeholder_and_escapes():
    assert "[contact email]" in render_legal("terms", {})
    page = render_legal("privacy", {"NEXTRECORDABLE_CONTACT_EMAIL": 'x"><script>@example.com'})
    assert "<script>" not in page


def test_unknown_legal_page_is_refused():
    with pytest.raises(ValueError):
        render_legal("../README", ENV)


def test_terms_carry_the_product_caveats():
    page = render_legal("terms", ENV).lower()
    for phrase in ("not affiliated with", "never predict", "undercount", "legal review", "as is"):
        assert phrase in page, phrase


def test_privacy_matches_what_accounts_store():
    page = render_legal("privacy", ENV).lower()
    for phrase in ("email address", "hash", "stripe customer", "lookups each account makes"):
        assert phrase in page, phrase


def test_pricing_page_and_key_email_link_the_policies():
    pricing = render_pricing({})
    for name in LEGAL_PAGES:
        assert f'href="/{name}"' in pricing
    _, body = key_email("Pro", "nr_test_key", "https://nextrecordable.example.com")
    assert "https://nextrecordable.example.com/terms" in body
    assert "https://nextrecordable.example.com/refunds" in body


def test_routes_serve_the_pages(world):
    from fastapi.testclient import TestClient

    from nextrecordable.api import create_app

    client = TestClient(create_app(world["con"], world["result"], env=ENV))
    for name in LEGAL_PAGES:
        r = client.get(f"/{name}")
        assert r.status_code == 200 and "Draft, pending legal review" in r.text
