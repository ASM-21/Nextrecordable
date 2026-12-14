"""Book of business: ranked spreadsheet, portfolio summary, PDF, and the notices they carry."""

from __future__ import annotations

import io
import warnings
from datetime import date

import pytest

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from fastapi.testclient import TestClient

from nextrecordable import book
from nextrecordable.accounts import AccountStore
from nextrecordable.api import create_app
from nextrecordable.mailer import DryRunMailer
from nextrecordable.report import STANDARD_CAVEATS


@pytest.fixture(scope="module")
def client(world):
    return TestClient(create_app(world["con"], world["result"]))


def _book(world, n=40, extra=('"Nobody Here Inc",IL,60601',)):
    lines = ["Insured,ST,Zip"] + [
        f'"{e["establishment_name"]}",{e["state"]},{e["zip_code"]}' for e in world["estabs"][:n]] + list(extra)
    return {"file": ("book.csv", io.BytesIO("\n".join(lines).encode()), "text/csv")}


def test_freshness_flags_a_database_missing_a_published_year(world):
    con = world["con"]
    newest = book.newest_filing_year(con, "ita_panel")
    assert book.freshness(con, "ita_panel", today=date(newest + 2, 6, 1))["stale"] is False
    late = book.freshness(con, "ita_panel", today=date(newest + 3, 1, 15))
    assert late["stale"] is True and late["note"].startswith("STALE DATA") and str(newest) in late["note"]


def test_filing_note_marks_accounts_scored_on_an_older_filing():
    assert book.filing_note(2021, 2023).startswith("No filing found for 2023; latest filing is 2021")
    assert book.filing_note(2023, 2023) is None and book.filing_note(None, 2023) is None


def test_summary_concentration_and_lists_on_hand_rows():
    rows = [{"input_row": i, "establishment_name": f"Site {i}", "expected_cases_next": c, "risk_band": "typical for peers",
             "current_tcr": t, "prior_tcr": p, "naics4_tcr_median": 3.0, "latest_year": y,
             "enf_inspections_2y": insp, "enf_initial_penalty_2y": 1000.0 * insp}
            for i, (c, t, p, y, insp) in enumerate([
                (50.0, 8.0, 4.0, 2023, 1), (10.0, 2.0, 1.0, 2023, 0), (5.0, 4.0, 3.9, 2022, 0),
                (5.0, None, 2.0, 2023, 0), (0.0, 1.0, 1.0, 2023, 2)] + [(3.0, 1.0, 1.0, 2023, 0)] * 15, start=1)]
    s = book.summarize(rows, [{"input_row": 99, "input_name": "x", "reason": "ambiguous"},
                              {"input_row": 98, "input_name": "y", "reason": "unmatched"}],
                       n_input_rows=22, newest_year=2023)
    assert s["expected_cases_total"] == 115.0
    assert s["top10_accounts"] == 2 and s["top10_share_of_expected_cases"] == pytest.approx(60 / 115)
    assert s["visit_first"][0]["establishment_name"] == "Site 1"
    # Site 2 doubled but sits below the industry median; site 3 barely moved; only site 1 is rising.
    assert [r["establishment_name"] for r in s["rising"]] == ["Site 1"]
    assert [r["establishment_name"] for r in s["inspected_2y"]] == ["Site 5", "Site 1"]
    assert s["n_older_filing"] == 1 and s["n_ambiguous"] == 1 and s["n_unmatched"] == 1


def test_csv_export_leads_with_the_data_notice_and_round_trips_its_stamp(client, world):
    r = client.post("/score-batch?format=csv", files=_book(world))
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    lines = r.text.splitlines()
    assert lines[0].startswith("# SYNTHETIC DATA")
    stamp, rows = book.read_export(r.content)
    assert stamp["newest_filing_year"] == book.newest_filing_year(world["con"], "ita_panel")
    assert stamp["data_provenance"] == "synthetic" and stamp["scored_on"]
    assert len(rows) == 40 and all(len(x["estab_key"]) == 32 for x in rows)
    assert "Nobody Here Inc,unmatched" in r.text
    rates = [float(x["expected_tcr_next"]) for x in rows]
    assert rates == sorted(rates, reverse=True)


def test_json_batch_carries_book_summary_freshness_and_stamp(client, world):
    body = client.post("/score-batch", files=_book(world)).json()
    assert body["book"]["n_matched"] == 40 and body["book"]["visit_first"]
    assert body["summary"]["freshness"]["newest_filing_year"] == body["data_stamp"]["newest_filing_year"]
    assert body["summary"]["warnings"][0].startswith("SYNTHETIC DATA")
    assert all("filing_note" in r for r in body["results"])
    assert client.post("/score-batch?format=xml", files=_book(world)).status_code == 400


def test_book_pdf_says_what_it_rests_on(client, world):
    r = client.post("/book-report-pdf", files=_book(world))
    assert r.status_code == 200 and r.content.startswith(b"%PDF")
    body = client.post("/score-batch", files=_book(world)).json()
    raw = book.render_pdf(body["book"], warnings=["SYNTHETIC DATA: test", "STALE DATA: test"],
                          stamp=body["data_stamp"], caveats=STANDARD_CAVEATS, compress=False)
    for needle in (b"SYNTHETIC DATA: test", b"STALE DATA: test", b"Visit first", b"undercount", b"loss pick"):
        assert needle in raw, needle


def test_book_pdf_needs_a_batch_tier_with_pdfs(world, tmp_path):
    store = AccountStore(tmp_path / "accounts.sqlite")
    c = TestClient(create_app(world["con"], world["result"], accounts=store,
                              mailer=DryRunMailer(tmp_path / "o"), env={}))
    assert c.post("/book-report-pdf", files=_book(world, 3, ())).status_code == 401
    _, free_key = store.create("f@example.com", "free")
    assert c.post("/book-report-pdf", files=_book(world, 3, ()), headers={"X-API-Key": free_key}).status_code == 403
    _, pro_key = store.create("p@example.com", "pro")
    assert c.post("/book-report-pdf", files=_book(world, 3, ()), headers={"X-API-Key": pro_key}).status_code == 200
    assert c.get("/account", headers={"X-API-Key": pro_key}).json()["lookups_this_month"] == 3
    # The same book again, as a spreadsheet, is the same piece of work: not counted twice this month.
    assert c.post("/score-batch?format=csv", files=_book(world, 3, ()), headers={"X-API-Key": pro_key}).status_code == 200
    assert c.get("/account", headers={"X-API-Key": pro_key}).json()["lookups_this_month"] == 3
    assert c.post("/score-batch", files=_book(world, 4, ()), headers={"X-API-Key": pro_key}).status_code == 200
    assert c.get("/account", headers={"X-API-Key": pro_key}).json()["lookups_this_month"] == 7


def test_read_export_rejects_a_plain_book():
    with pytest.raises(ValueError, match="no estab_key column"):
        book.read_export(b"name,state,zip\nAcme,IL,60601\n")


def test_single_reports_carry_staleness(client, world, monkeypatch):
    from nextrecordable.report import render_pdf

    e = world["estabs"][0]
    q = {"name": e["establishment_name"], "state": e["state"], "zip_code": e["zip_code"]}
    body = client.post("/score", json=q).json()
    assert body["freshness"]["stale"] is False and body["stale_notice"] is None
    newest = body["freshness"]["newest_filing_year"]
    monkeypatch.setattr(book, "_today", lambda today: date(newest + 4, 1, 2))
    body = client.post("/score", json=q).json()
    assert body["stale_notice"].startswith("STALE DATA")
    raw = render_pdf({**body, "filing_note": book.filing_note(newest - 2, newest)}, compress=False)
    assert b"STALE DATA" in raw and b"latest filing is" in raw


def test_book_upload_reads_renewal_dates(client, world):
    from datetime import UTC, datetime, timedelta

    soon = (datetime.now(UTC).date() + timedelta(days=30)).isoformat()
    dates = [soon, "not a date", "", "1/2/2000", "2099-06-30"]
    lines = ["Insured,ST,Zip,Expiration Date"] + [
        f'"{e["establishment_name"]}",{e["state"]},{e["zip_code"]},{d}' for e, d in zip(world["estabs"][:5], dates, strict=True)]
    upload = "\n".join(lines).encode()
    r = client.post("/score-batch", files={"file": ("book.csv", io.BytesIO(upload), "text/csv")})
    assert r.status_code == 200
    body = r.json()
    assert body["summary"]["status_counts"].get("unreadable_renewal_date") == 1
    by_row = {x["input_row"]: x for x in body["results"]}
    assert by_row, "the synthetic book should match"
    if 1 in by_row:
        assert by_row[1]["renewal_date"] == soon and by_row[1]["days_to_renewal"] == 30
        assert body["book"]["n_renewing_soon"] >= 1
    if 4 in by_row:  # a past date rolls forward to the next January 2
        assert by_row[4]["renewal_date"].endswith("-01-02") and by_row[4]["days_to_renewal"] >= 0
    csv_text = client.post("/score-batch?format=csv",
                           files={"file": ("book.csv", io.BytesIO(upload), "text/csv")}).text
    header = next(line for line in csv_text.splitlines() if line.startswith("input_row,"))
    assert header.endswith(",renewal_date,days_to_renewal")
