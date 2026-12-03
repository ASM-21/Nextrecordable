"""Book changes: an earlier export re-scored by key, and the stamp says whether anything could have moved."""

from __future__ import annotations

import csv
import io
import json
import warnings

import pytest

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from fastapi.testclient import TestClient

from nextrecordable import book
from nextrecordable.accounts import AccountStore
from nextrecordable.api import create_app
from nextrecordable.mailer import DryRunMailer


@pytest.fixture(scope="module")
def client(world):
    return TestClient(create_app(world["con"], world["result"]))


@pytest.fixture(scope="module")
def export(client, world):
    lines = ["Insured,ST,Zip"] + [f'"{e["establishment_name"]}",{e["state"]},{e["zip_code"]}'
                                  for e in world["estabs"][:30]]
    r = client.post("/score-batch?format=csv",
                    files={"file": ("book.csv", io.BytesIO("\n".join(lines).encode()), "text/csv")})
    assert r.status_code == 200
    return r.text


def _upload(text):
    return {"file": ("prev.csv", io.BytesIO(text.encode()), "text/csv")}


def _edit(text, *, stamp=None, row_edits=None):
    """Rewrite an export: replace its stamp and edit fields of the first matched rows."""
    head = [ln for ln in text.splitlines() if ln.startswith("#") and not ln.startswith(book.STAMP_PREFIX)]
    old_stamp, rows = book.read_export(text.encode())
    for i, edit in enumerate(row_edits or []):
        rows[i].update(edit)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(book.EXPORT_COLUMNS), lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    s = stamp if stamp is not None else old_stamp
    stamp_line = [book.STAMP_PREFIX + json.dumps(s)] if s else []
    return "\n".join(head + stamp_line) + "\n" + buf.getvalue()


def test_unchanged_data_says_nothing_could_have_moved(client, export):
    body = client.post("/book-changes", files=_upload(export)).json()
    assert body["data"]["known"] and body["data"]["refreshed"] is False
    assert "no score could have moved" in body["data"]["note"]
    assert body["n_accounts_compared"] == 30 and body["n_changed"] == 0
    assert body["warnings"][0].startswith("SYNTHETIC DATA")


def test_changes_are_found_and_described(client, export):
    _, rows = book.read_export(export.encode())
    r0 = float(rows[0]["expected_tcr_next"])
    other_band = "much lower than peers" if rows[1]["risk_band"] != "much lower than peers" else "typical for peers"
    edited = _edit(export, row_edits=[
        {"expected_tcr_next": f"{r0 / 2:.4f}", "latest_year": str(int(rows[0]["latest_year"]) - 1)},
        {"risk_band": other_band},
        {"enf_inspections_2y": "0"} if float(rows[2]["enf_inspections_2y"] or 0) > 0 else {},
        {"estab_key": "0" * 32},
    ])
    body = client.post("/book-changes", files=_upload(edited)).json()
    by_key = {c["estab_key"]: c for c in body["changed"]}
    first = by_key[rows[0]["estab_key"]]
    assert {"rate_change", "new_filing"} <= set(first["kinds"])
    assert any("up 100%" in c["text"] for c in first["changes"])
    assert by_key[rows[1]["estab_key"]]["kinds"] == ["band_move"]
    assert by_key["0" * 32]["kinds"] == ["not_found"]
    if float(rows[2]["enf_inspections_2y"] or 0) > 0:
        assert "new_inspection" in by_key[rows[2]["estab_key"]]["kinds"]
    assert body["counts"]["not_found"] == 1 and body["counts"]["band_move"] >= 1


def test_refresh_and_missing_stamp_are_reported(client, export):
    stamp, _ = book.read_export(export.encode())
    older = {**stamp, "newest_filing_year": stamp["newest_filing_year"] - 1, "data_provenance": "official"}
    body = client.post("/book-changes", files=_upload(_edit(export, stamp=older))).json()
    assert body["data"]["refreshed"] is True
    assert "newest filing year" in body["data"]["note"] and "different data sources" in body["data"]["note"]
    body = client.post("/book-changes", files=_upload(_edit(export, stamp={}))).json()
    assert body["data"]["known"] is False and "no data stamp" in body["data"]["note"]


def test_csv_output_and_bad_uploads(client, export):
    edited = _edit(export, row_edits=[{"estab_key": "f" * 32}])
    r = client.post("/book-changes?format=csv", files=_upload(edited))
    assert r.status_code == 200 and r.text.startswith("# SYNTHETIC DATA")
    assert "not_found" in r.text and "renamed or merged" in r.text
    plain = client.post("/book-changes", files=_upload("Insured,ST,Zip\nAcme,IL,60601\n"))
    assert plain.status_code == 400 and "score-batch?format=csv" in plain.json()["detail"]
    assert client.post("/book-changes?format=pdf", files=_upload(export)).status_code == 400


def test_book_changes_needs_batch_tier(world, export, tmp_path):
    store = AccountStore(tmp_path / "accounts.sqlite")
    c = TestClient(create_app(world["con"], world["result"], accounts=store,
                              mailer=DryRunMailer(tmp_path / "o"), env={}))
    assert c.post("/book-changes", files=_upload(export)).status_code == 401
    _, free_key = store.create("f@example.com", "free")
    assert c.post("/book-changes", files=_upload(export), headers={"X-API-Key": free_key}).status_code == 403
    _, pro_key = store.create("p@example.com", "pro")
    assert c.post("/book-changes", files=_upload(export), headers={"X-API-Key": pro_key}).status_code == 200
    assert c.get("/account", headers={"X-API-Key": pro_key}).json()["lookups_this_month"] == 30
