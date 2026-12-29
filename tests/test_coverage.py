"""Whether an unmatched account had to file Form 300A (coverage.py), and how a book upload shows it."""

from __future__ import annotations

import csv
import io

import pytest

from nextrecordable import coverage as cv

# ---------------------------------------------------------------- the rule itself


@pytest.mark.parametrize(("employees", "naics", "code"), [
    (85, "332710", cv.REQUIRED),                    # machine shop, designated sector
    (85, "3327", cv.REQUIRED),
    (19, "332710", cv.NOT_REQUIRED_SIZE),           # under 20 anywhere
    (19, None, cv.NOT_REQUIRED_SIZE),
    (60, "484121", cv.REQUIRED),                    # general freight trucking (4841)
    (60, "623110", cv.REQUIRED),                    # nursing care (6231)
    (60, "561720", cv.REQUIRED),                    # janitorial (5617)
    (120, "541330", cv.NOT_REQUIRED_EXEMPT),        # engineering services, partially exempt
    (900, "541330", cv.NOT_REQUIRED_EXEMPT),        # exempt at any size
    (900, "722511", cv.NOT_REQUIRED_EXEMPT),        # 2012+ restaurants (7225)
    (120, "524210", cv.NOT_REQUIRED_EXEMPT),        # insurance agencies (5242)
    (120, "448140", cv.NOT_REQUIRED_EXEMPT),        # family clothing stores
    (120, "561320", cv.NOT_REQUIRED_INDUSTRY_SIZE), # temp help: neither list, under 250
    (300, "561320", cv.REQUIRED),                   # ... and at 250+
    (None, "561320", cv.REQUIRED_IF_250),
    (None, "332710", cv.REQUIRED_IF_20),
    (None, "541330", cv.NOT_REQUIRED_EXEMPT),
    (120, None, cv.UNKNOWN),
    (None, None, cv.UNKNOWN),
    (120, "44", cv.CHECK_NAICS),                    # sector only, mixed classes
    (120, "33", cv.REQUIRED),                       # sector only, all designated
    (120, "921110", cv.CHECK_NAICS),                # public administration
    (120, "517311", cv.CHECK_NAICS),                # 5173 means different things by edition
    (120, "459999", cv.CHECK_NAICS),                # 2022 other misc retailers, mixed
    (120, "455110", cv.REQUIRED),                   # 2022 department stores (was 4522)
    (120, "456110", cv.NOT_REQUIRED_EXEMPT),        # 2022 pharmacies (was 4461)
    (120, "457110", cv.NOT_REQUIRED_EXEMPT),        # 2022 gas stations (was 4471)
    (120, "449110", cv.REQUIRED),                   # 2022 furniture retailers (was 4421)
])
def test_requirement(employees, naics, code):
    assert cv.requirement(employees, naics) == code


def test_every_code_has_a_note_and_the_lists_do_not_overlap():
    for employees in (None, 8, 60, 300):
        for naics in (None, "33", "44", "332710", "541330", "561320", "517311", "921110"):
            assert cv.NOTES[cv.requirement(employees, naics)]
    assert not cv.DESIGNATED_4 & cv.EXEMPT_4
    assert not set(cv.LATER_EDITION_4) & cv.DESIGNATED_4
    # 5173 was telecom resellers (exempt) in 2007 and is wired and wireless carriers from 2017 on.
    assert set(cv.LATER_EDITION_4) & cv.EXEMPT_4 == {"5173"}
    assert len(cv.DESIGNATED_4) == 60 and len(cv.DESIGNATED_SECTORS) == 7   # 65 entries, 31-33 is one
    assert len(cv.EXEMPT_4) == 82


def test_no_four_digit_code_sits_in_a_designated_sector():
    # A designated sector covers every code in it, so listing its four-digit codes would be dead data.
    assert not {c for c in cv.DESIGNATED_4 | cv.EXEMPT_4 if c[:2] in cv.DESIGNATED_SECTORS}


@pytest.mark.parametrize(("text", "n"), [
    ("85", 85), ("1,200", 1200), ("85.0", 85), ("120 FTE", 120), (" 40 ", 40), (40, 40),
    ("", None), ("n/a", None), (None, None),
])
def test_parse_employees(text, n):
    assert cv.parse_employees(text) == n


@pytest.mark.parametrize(("text", "code"), [
    ("332710", "332710"), ("332710.0", "332710"), ("33-2710", "332710"), (332710, "332710"),
    (" 3327 ", "3327"), ("", None), (None, None), ("NAICS 484121 (trucking)", "484121"),
])
def test_parse_naics(text, code):
    assert cv.parse_naics(text) == code


def test_annotate_reads_the_upload_row_by_input_row_and_never_leaves_a_blank():
    rows = [{"name": "a"}, {"name": "b", "account_employees": "300", "account_naics": "561320"},
            {"name": "c", "account_employees": "12"}]
    unmatched = [{"input_row": 2, "input_name": "b", "reason": "unmatched"},
                 {"input_row": 3, "input_name": "c", "reason": "unmatched"},
                 {"input_row": 1, "input_name": "a", "reason": "ambiguous"},
                 {"input_row": 99, "input_name": "z", "reason": "unmatched"}]
    cv.annotate(unmatched, rows)
    assert [u["filing_requirement"] for u in unmatched] == [
        cv.REQUIRED, cv.NOT_REQUIRED_SIZE, cv.UNKNOWN, cv.UNKNOWN]
    assert all(u["filing_requirement_note"] for u in unmatched)
    assert cv.tally(unmatched) == {cv.UNKNOWN: 2, cv.NOT_REQUIRED_SIZE: 1, cv.REQUIRED: 1}


# ---------------------------------------------------------------- through the app


@pytest.fixture(scope="module")
def client(world):
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        from fastapi.testclient import TestClient
    from nextrecordable.api import create_app

    return TestClient(create_app(world["con"], world["result"]))


def _upload(world, extra):
    lines = ["Named Insured,ST,Zip,Employee Count,NAICS"] + [
        f'"{e["establishment_name"]}",{e["state"]},{e["zip_code"]},,' for e in world["estabs"][:10]] + list(extra)
    return {"file": ("book.csv", io.BytesIO("\n".join(lines).encode()), "text/csv")}


EXTRA = ('"Nobody Here Fabricating",IL,60601,85,332710',
         '"Nobody Here Consulting",IL,60601,120,541611',
         '"Nobody Here Tiny Shop",IL,60601,8,332710')


def test_json_batch_says_which_unmatched_accounts_had_to_file(client, world):
    body = client.post("/score-batch", files=_upload(world, EXTRA)).json()
    by_name = {u["input_name"]: u for u in body["unmatched"]}
    assert by_name["Nobody Here Fabricating"]["filing_requirement"] == cv.REQUIRED
    assert by_name["Nobody Here Consulting"]["filing_requirement"] == cv.NOT_REQUIRED_EXEMPT
    assert by_name["Nobody Here Tiny Shop"]["filing_requirement"] == cv.NOT_REQUIRED_SIZE
    counts = body["summary"]["filing_requirement_counts"]
    assert counts[cv.REQUIRED] >= 1 and sum(counts.values()) == body["summary"]["n_unmatched"]


def test_csv_export_carries_the_filing_columns_on_unmatched_rows(client, world):
    from nextrecordable import book

    r = client.post("/score-batch?format=csv", files=_upload(world, EXTRA))
    assert r.status_code == 200
    body = "\n".join(line for line in r.text.splitlines() if not line.startswith("#"))
    rows = list(csv.DictReader(io.StringIO(body)))
    assert set(cv.EXPORT_COLUMNS) <= set(rows[0])
    fab = next(x for x in rows if x["input_name"] == "Nobody Here Fabricating")
    assert fab["match_status"] == "unmatched" and fab["filing_requirement"] == cv.REQUIRED
    assert all(x["filing_requirement"] == "" for x in rows if x["match_status"] == "matched")
    stamp, matched = book.read_export(r.content)     # the export still round-trips
    assert stamp is not None and matched
