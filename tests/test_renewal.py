"""Renewal preparation: topics come from the filings, cite their numbers, and never predict."""

from __future__ import annotations

import warnings

import pytest

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from fastapi.testclient import TestClient

from nextrecordable import renewal, sst
from nextrecordable.accounts import AccountStore
from nextrecordable.api import create_app
from nextrecordable.mailer import DryRunMailer


def _risk(**over):
    base = {
        "latest_year": 2023, "risk_band": "much higher than peers", "peer_group": "NAICS 3323",
        "expected_tcr_next": 7.1, "confidence": "high", "confidence_note": "5 years of filings",
        "current_year_metrics": {"n_recordable": 9, "n_dart": 6},
        "enforcement": {"enf_inspections_2y": 1, "enf_citations_2y": 3, "enf_initial_penalty_2y": 16131},
        "history": [
            {"year": 2021, "tcr": 4.0, "naics4_tcr_median": 4.0, "hours_worked": 100_000},
            {"year": 2022, "tcr": 6.0, "naics4_tcr_median": 4.0, "hours_worked": 140_000},
            {"year": 2023, "tcr": 9.4, "naics4_tcr_median": 3.9, "hours_worked": 192_100},
        ],
    }
    return {**base, **over}


def test_topics_cite_the_numbers_they_rest_on():
    sst_report = {"peers": {"year": 2023, "group": {"label": "Manufacturing", "share_with_lower_rate": 0.93}}}
    t = {x["kind"]: x for x in renewal.topics(_risk(), sst_report, newest_year=2023)}
    assert set(t) == {"enforcement", "above_industry", "rising", "severity", "exposure", "sst"}
    assert "$16,131" in t["enforcement"]["finding"] and "1 OSHA inspection " in t["enforcement"]["finding"]
    assert "6.0 and 9.4 against 4.0 and 3.9" in t["above_industry"]["finding"]
    assert "from 6.0 in 2022 to 9.4 in 2023" in t["rising"]["finding"]
    assert "6 of 9" in t["severity"]["finding"] and "rose 37%" in t["exposure"]["finding"]
    assert "93%" in t["sst"]["finding"] and sst.STATEMENT in t["sst"]["finding"]
    assert all(x["question"].endswith("?") for x in t.values())


def test_quiet_good_record_gets_a_strength_topic_and_missing_filing_comes_first():
    quiet = _risk(risk_band="lower than peers", enforcement=None, current_year_metrics={"n_recordable": 1, "n_dart": 0},
                  history=[{"year": 2021, "tcr": 2.0, "naics4_tcr_median": 4.0, "hours_worked": 100_000},
                           {"year": 2022, "tcr": 1.9, "naics4_tcr_median": 4.0, "hours_worked": 101_000}],
                  latest_year=2022)
    t = renewal.topics(quiet, None, newest_year=2023)
    assert [x["kind"] for x in t] == ["filing", "strength"]
    assert "No Form 300A filing for 2023" in t[0]["finding"] and "rename" in t[0]["question"]


def test_no_topic_predicts_an_inspection_or_a_loss():
    sst_report = {"peers": {"year": 2023, "group": {"label": "Manufacturing", "share_with_lower_rate": 0.99}}}
    text = " ".join(x["finding"] + " " + x["question"] for x in renewal.topics(_risk(), sst_report, newest_year=2024))
    for banned in ("will be inspected", "likely to be inspected", "will have", "expect a claim"):
        assert banned not in text.lower()


@pytest.fixture(scope="module")
def query(world):
    name, state, z = world["con"].execute(
        "SELECT establishment_name, state, zip5 FROM ita_panel WHERE year = 2024 ORDER BY estab_key LIMIT 1").fetchone()
    return {"name": name, "state": state, "zip_code": z}


def test_renewal_endpoints(world, query):
    c = TestClient(create_app(world["con"], world["result"]))
    body = c.post("/renewal-prep", json=query).json()
    assert body["report"] == "renewal_prep" and isinstance(body["topics"], list)
    assert body["data_notice"].startswith("SYNTHETIC DATA") and body["risk"]["explanation"]["sentences"]
    assert body["sst"]["statement"] == sst.STATEMENT
    r = c.post("/renewal-pdf", json=query)
    assert r.status_code == 200 and r.content.startswith(b"%PDF")
    raw = renewal.render_pdf({**body, "risk": {**body["risk"], "stale_notice": "STALE DATA: test"}}, compress=False)
    for needle in (b"SYNTHETIC DATA", b"STALE DATA: test", b"Topics for the renewal", b"Why this number", b"undercount"):
        assert needle in raw, needle


def test_renewal_needs_a_pdf_tier(world, query, tmp_path):
    store = AccountStore(tmp_path / "accounts.sqlite")
    c = TestClient(create_app(world["con"], world["result"], accounts=store, mailer=DryRunMailer(tmp_path / "o"), env={}))
    assert c.post("/renewal-pdf", json=query).status_code == 401
    _, free_key = store.create("f@example.com", "free")
    assert c.post("/renewal-pdf", json=query, headers={"X-API-Key": free_key}).status_code == 403
    _, pro_key = store.create("p@example.com", "pro")
    assert c.post("/renewal-pdf", json=query, headers={"X-API-Key": pro_key}).status_code == 200
