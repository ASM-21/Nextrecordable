"""Renewal dates on a book: read as brokers write them, rolled forward a year, listed inside the window."""

from __future__ import annotations

from datetime import date

from nextrecordable import book, renewal
from nextrecordable.models.baseline import RISK_BANDS

TODAY = date(2026, 12, 6)


def test_renewal_dates_read_in_the_formats_brokers_use():
    for text in ("2027-03-01", "3/1/2027", "03/01/2027", "3/1/27", "03-01-2027", "2027/03/01"):
        assert book.parse_renewal_date(text) == date(2027, 3, 1), text
    for text in ("", None, "March 1", "13/45/2027", "TBD"):
        assert book.parse_renewal_date(text) is None


def test_a_past_date_rolls_forward_to_the_next_renewal():
    assert book.next_renewal(date(2025, 1, 15), TODAY) == date(2027, 1, 15)
    assert book.next_renewal(date(2026, 12, 6), TODAY) == date(2026, 12, 6)
    assert book.next_renewal(date(2024, 2, 29), TODAY) == date(2027, 2, 28)


def test_attach_renewals_copies_dates_by_input_row_and_counts_unreadable_ones():
    rows = [{"name": "A", "renewal_date": "2027-01-15"}, {"name": "B", "renewal_date": "soon"},
            {"name": "C"}, {"name": "D", "renewal_date": "1/10/2026"}]
    results = [{"input_row": 1}, {"input_row": 2}, {"input_row": 4}]
    unmatched = [{"input_row": 3, "input_name": "C", "reason": "no_match"}]
    assert book.attach_renewals(results, unmatched, rows, today=TODAY) == 1
    assert results[0]["renewal_date"] == "2027-01-15" and results[0]["days_to_renewal"] == 40
    assert results[1]["renewal_date"] is None and results[1]["days_to_renewal"] is None
    assert results[2]["renewal_date"] == "2027-01-10"
    assert unmatched[0]["renewal_date"] is None


def test_unmatched_rows_keep_their_shape_when_the_upload_has_no_renewal_column():
    unmatched = [{"input_row": 1, "input_name": "A", "reason": "unmatched"}]
    book.attach_renewals([], unmatched, [{"name": "A"}], today=TODAY)
    assert unmatched == [{"input_row": 1, "input_name": "A", "reason": "unmatched"}]


def _rows():
    spec = [(1, 30, 5.0), (2, 200, 50.0), (3, 10, 2.0), (4, None, 9.0), (5, 119, 1.0), (6, 121, 8.0)]
    return [{"input_row": i, "establishment_name": f"Site {i}", "expected_cases_next": c, "risk_band": "higher than peers",
             "latest_year": 2024, "days_to_renewal": d, "renewal_date": None if d is None else f"d{d}"}
            for i, d, c in spec]


def test_summary_lists_accounts_renewing_inside_the_window_soonest_first():
    s = book.summarize(_rows(), [], n_input_rows=6, newest_year=2024)
    assert s["renewal_window_days"] == book.RENEWAL_WINDOW_DAYS == 120
    assert s["n_with_renewal_date"] == 5 and s["n_renewing_soon"] == 3
    assert [r["establishment_name"] for r in s["renewing_soon"]] == ["Site 3", "Site 1", "Site 5"]
    assert [(r["renewal_date"], r["days_to_renewal"]) for r in s["renewing_soon"]] == [
        ("d10", 10), ("d30", 30), ("d119", 119)]


def test_book_without_renewal_dates_has_no_renewal_list():
    rows = [{k: v for k, v in r.items() if k not in ("days_to_renewal", "renewal_date")} for r in _rows()]
    s = book.summarize(rows, [], n_input_rows=6, newest_year=2024)
    assert s["n_with_renewal_date"] == 0 and s["renewing_soon"] == []


def test_export_carries_renewal_columns():
    assert book.EXPORT_COLUMNS[-2:] == ("renewal_date", "days_to_renewal")


def test_band_order_is_the_model_bands_low_to_high():
    assert book.BAND_ORDER[:-1] == [label for _, label in RISK_BANDS]
    assert book.BAND_ORDER.index("similar to peers") == 2


def test_footer_clip_cuts_at_a_word():
    text = "SAMPLE: fictional accounts with simulated filings, generated to show the layout."
    assert book._clip(text, 200) == text
    clipped = book._clip(text, 40)
    assert len(clipped) <= 40 and clipped.endswith("...") and not clipped[:-3].endswith(" ")
    assert text.startswith(clipped[:-3])


def test_pennsylvania_sites_get_the_safety_committee_question_and_others_do_not():
    base = {"latest_year": 2024, "risk_band": "similar to peers", "history": [], "enforcement": {}}
    pa = renewal.topics({**base, "state": "PA"}, None, newest_year=2024)
    oh = renewal.topics({**base, "state": "OH"}, None, newest_year=2024)
    assert [t["kind"] for t in pa] == ["pa_safety_committee"] and "5%" in pa[0]["finding"]
    assert all(t["kind"] != "pa_safety_committee" for t in oh)
