"""Excel (.xlsx) book uploads read the same as CSV."""

from __future__ import annotations

import io
from datetime import datetime

import openpyxl
import pytest

from nextrecordable import spreadsheet


def _xlsx(rows):
    wb = openpyxl.Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_cells_read_as_a_spreadsheet_shows_them():
    data = _xlsx([["Named Insured", "ST", "Zip", "Expiration Date", "NAICS"],
                  ["Fab, Inc", "PA", 18101, datetime(2027, 3, 1), 332710.0],
                  [None, None, None, None, None],
                  ["Harbor Marine", "MA", "02108", None, None]])
    assert spreadsheet.is_xlsx(data)
    text = spreadsheet.xlsx_to_csv(data, max_rows=10).decode()
    assert text.splitlines() == ["Named Insured,ST,Zip,Expiration Date,NAICS",
                                 '"Fab, Inc",PA,18101,2027-03-01,332710',
                                 "Harbor Marine,MA,02108"]


def test_reading_stops_one_row_past_the_limit():
    data = _xlsx([["name", "state", "zip"]] + [[f"Co {i}", "PA", 18101] for i in range(50)])
    assert len(spreadsheet.xlsx_to_csv(data, max_rows=5).decode().splitlines()) == 6


def test_not_a_workbook():
    with pytest.raises(spreadsheet.SpreadsheetError):
        spreadsheet.xlsx_to_csv(b"PK\x03\x04 not really a zip", max_rows=5)
    assert not spreadsheet.is_xlsx(b"name,state,zip\n")


@pytest.fixture(scope="module")
def client(world):
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        from fastapi.testclient import TestClient
    from nextrecordable.api import create_app

    return TestClient(create_app(world["con"], world["result"]))


XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def test_an_xlsx_book_scores_like_the_same_csv(client, world):
    estabs = world["estabs"][:12]
    header = ["Insured", "ST", "Zip"]
    xlsx = _xlsx([header] + [[e["establishment_name"], e["state"], e["zip_code"]] for e in estabs])
    csv_text = "\n".join([",".join(header)] + [f'"{e["establishment_name"]}",{e["state"]},{e["zip_code"]}'
                                               for e in estabs])
    a = client.post("/score-batch", files={"file": ("book.xlsx", io.BytesIO(xlsx), XLSX_TYPE)})
    b = client.post("/score-batch", files={"file": ("book.csv", io.BytesIO(csv_text.encode()), "text/csv")})
    assert a.status_code == 200, a.text
    ka = [r["estab_key"] for r in a.json()["results"]]
    assert ka and ka == [r["estab_key"] for r in b.json()["results"]]


def test_a_broken_xlsx_says_so(client):
    r = client.post("/score-batch", files={"file": ("book.xlsx", io.BytesIO(b"PK\x03\x04junk"), XLSX_TYPE)})
    assert r.status_code == 400 and "Excel" in r.json()["detail"]


def test_other_file_types_are_refused(client):
    r = client.post("/score-batch", files={"file": ("book.xls", io.BytesIO(b"x"), "application/vnd.ms-excel")})
    assert r.status_code == 400 and ".xlsx" in r.json()["detail"]
