"""Demo pack for a broker meeting: real establishments, one per risk band, as finished PDFs.

    nextrecordable demo-pack --state PA --zip3 180 --zip3 181

picks establishments in a territory (by default manufacturers with 50 to 500
employees and at least three years of filings), one from each risk band, and
writes for each the injury risk PDF, the SST exposure PDF and the JSON behind
them, plus an index. `--key` picks specific establishments instead.

It also scores a sample book: up to 40 recent filers in the same territory,
picked the same blind way, written as the ranked spreadsheet, the book summary
PDF and renewal sheets for the three accounts with the most expected cases.
That is what a broker gets from an upload, shown on their own territory.

Output goes to reports/examples/, which is gitignored: the files name real
establishments, and scores about named employers are not republished without
legal review (DECISIONS.md, item 16). The pack is for showing a broker what
the product produces, in a meeting, not for sending.
"""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Any

from .models.baseline import RISK_BANDS
from .report import percentile_label

INTERNAL_HEADER = (
    "INTERNAL. These files name real establishments, from OSHA's public injury data. Show them in a meeting; "
    "do not send, post or republish them without legal review."
)


BOOK_SIZE = 40
RENEWAL_SHEETS = 3


def _slug(text: str, n: int = 40) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "site").lower()).strip("-")[:n] or "site"


def pick_sites(
    con,
    *,
    state: str,
    zip3: list[str],
    naics2: list[str] | None = None,
    employees_min: int = 50,
    employees_max: int | None = 500,
    min_years: int = 3,
    per_band: int = 1,
    panel_table: str = "ita_panel",
    scores_table: str = "estab_scores",
) -> list[dict[str, Any]]:
    """One establishment (or `per_band`) from each risk band, among recent filers in the territory.

    Within a band the choice is by a hash of the key: repeatable, and blind to
    name, size and score, so the pack is not cherry-picked.
    """
    params: list[Any] = [state.upper(), [z[:3] for z in zip3]]
    naics_sql = ""
    if naics2:
        naics_sql = "AND p.naics_2 IN (SELECT unnest(?))"
        params.append(list(naics2))
    emp_sql = f"AND p.employees >= {int(employees_min)}"
    if employees_max is not None:
        emp_sql += f" AND p.employees <= {int(employees_max)}"
    rows = con.execute(
        f"""
        WITH latest AS (
            SELECT * FROM {panel_table}
            QUALIFY ROW_NUMBER() OVER (PARTITION BY estab_key ORDER BY year DESC) = 1
        ),
        years AS (SELECT estab_key, COUNT(*) AS n_years FROM {panel_table} GROUP BY 1)
        SELECT p.estab_key, p.establishment_name, p.city, p.naics_code, p.year, p.employees,
               s.expected_tcr_next, s.peer_pctile, s.risk_band, y.n_years
        FROM latest p
        JOIN years y USING (estab_key)
        JOIN {scores_table} s USING (estab_key)
        WHERE p.state = ? AND substr(p.zip5, 1, 3) IN (SELECT unnest(?)) {naics_sql} {emp_sql}
          AND y.n_years >= {int(min_years)}
          AND p.year = (SELECT max(year) FROM {panel_table})
          AND s.peer_pctile IS NOT NULL AND s.risk_band IS NOT NULL
        ORDER BY md5(p.estab_key)
        """,
        params,
    ).fetchall()
    cols = ("estab_key", "establishment_name", "city", "naics_code", "latest_year", "employees",
            "expected_tcr_next", "peer_pctile", "risk_band", "n_years")
    out: list[dict[str, Any]] = []
    for _upper, band in RISK_BANDS:
        out += [dict(zip(cols, r, strict=True)) for r in rows if r[8] == band][:per_band]
    return out


def write_pack(con, result, keys: list[str], out_dir: Path, *, panel_table: str | None = None,
               scores_table: str = "estab_scores", as_of: date | None = None) -> Path:
    """PDFs and JSON for each key, plus index.md. Returns the index path."""
    from . import provenance, sst
    from .report import render_pdf, risk_report

    panel = panel_table or result.panel_table
    notice = provenance.notice(con)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    lines = [f"# Demo pack, {(as_of or date.today()).isoformat()}", "", f"> **{INTERNAL_HEADER}**", ""]
    if notice:
        lines += [f"> **{notice}**", ""]
    lines += ["| establishment | city | NAICS | latest filing | expected rate next year | peer percentile | band | files |",
              "|---|---|---|---|---|---|---|---|"]
    for key in keys:
        rep = risk_report(con, key, result, panel_table=panel, scores_table=scores_table)
        if rep.get("error"):
            lines.append(f"| {key} | | | | | | | {rep.get('message', 'no data')} |")
            continue
        rep["data_notice"] = notice
        stem = f"{_slug(rep.get('establishment_name'))}-{key[:8]}"
        exposure = sst.sst_exposure(con, key, panel_table=panel, as_of=as_of)
        (out_dir / f"{stem}-risk.pdf").write_bytes(render_pdf(rep))
        (out_dir / f"{stem}-sst.pdf").write_bytes(sst.render_pdf(exposure))
        (out_dir / f"{stem}.json").write_text(json.dumps({"risk": rep, "sst_exposure": exposure}, indent=2,
                                                          default=str))
        rate = rep.get("expected_tcr_next")
        pct = rep.get("peer_pctile")
        lines.append(
            f"| {rep.get('establishment_name')} | {rep.get('city') or ''} | {rep.get('naics_code') or ''} | "
            f"{rep.get('latest_year')} | {'n/a' if rate is None else f'{rate:.1f}'} | "
            f"{'n/a' if pct is None else percentile_label(pct)} | {rep.get('risk_band') or ''} | "
            f"`{stem}-risk.pdf`, `{stem}-sst.pdf` |")
    lines += ["", "Expected rate: recordable cases per 100 full-time workers next year. Peer percentile: position of "
              "that rate within the establishment's NAICS group. Read the caveats on each report before relying on it.",
              ""]
    index = out_dir / "index.md"
    index.write_text("\n".join(lines))
    return index


def pick_book(
    con,
    *,
    state: str,
    zip3: list[str],
    naics2: list[str] | None = None,
    employees_min: int = 20,
    employees_max: int | None = None,
    size: int = BOOK_SIZE,
    panel_table: str = "ita_panel",
    scores_table: str = "estab_scores",
) -> list[str]:
    """Keys of up to `size` scored recent filers in the territory, ordered by a hash of the key.

    Like a real book it mixes sizes, industries and bands, and it is not chosen by score.
    """
    params: list[Any] = [state.upper(), [z[:3] for z in zip3]]
    naics_sql = ""
    if naics2:
        naics_sql = "AND p.naics_2 IN (SELECT unnest(?))"
        params.append(list(naics2))
    emp_sql = f"AND p.employees >= {int(employees_min)}"
    if employees_max is not None:
        emp_sql += f" AND p.employees <= {int(employees_max)}"
    rows = con.execute(
        f"""
        WITH latest AS (
            SELECT * FROM {panel_table}
            QUALIFY ROW_NUMBER() OVER (PARTITION BY estab_key ORDER BY year DESC) = 1
        )
        SELECT p.estab_key
        FROM latest p
        JOIN {scores_table} s USING (estab_key)
        WHERE p.state = ? AND substr(p.zip5, 1, 3) IN (SELECT unnest(?)) {naics_sql} {emp_sql}
          AND p.year >= (SELECT max(year) FROM {panel_table}) - 1
          AND s.expected_tcr_next IS NOT NULL
        ORDER BY md5(p.estab_key)
        LIMIT {max(int(size), 0)}
        """,
        params,
    ).fetchall()
    return [r[0] for r in rows]


def _tree(value: Any) -> Any:
    from .report import _clean

    if isinstance(value, dict):
        return {k: _tree(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_tree(v) for v in value]
    return _clean(value)


def write_book(con, result, keys: list[str], out_dir: Path, *, panel_table: str | None = None,
               scores_table: str = "estab_scores", today: date | None = None,
               renewal_sheets: int = RENEWAL_SHEETS) -> dict[str, Any]:
    """Score `keys` as a book and write what an upload returns: ranked CSV, book summary PDF and JSON,
    and renewal sheets for the accounts with the most expected cases. Returns the summary and file names.
    """
    from . import book, provenance, renewal, sst
    from .report import STANDARD_CAVEATS, risk_report, score_keys

    panel = panel_table or result.panel_table
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    notice = provenance.notice(con)
    fresh = book.freshness(con, panel, today=today)
    stamp = book.data_stamp(con, panel, result, provenance.summary(con)["kind"], today=today)
    warnings = [INTERNAL_HEADER, *book.warnings_for(notice, fresh)]
    newest = fresh["newest_filing_year"]

    by_key = {r["estab_key"]: _tree(r) for r in
              score_keys(con, keys, panel_table=panel, scores_table=scores_table).to_dict("records")}
    results = []
    for i, key in enumerate(keys, start=1):
        r = by_key.get(key)
        if r is None:
            continue
        results.append({"input_row": i, "input_name": r.get("establishment_name"), "match_probability": None, **r})
    results.sort(key=lambda r: (r["expected_tcr_next"] is None, -(r["expected_tcr_next"] or 0.0),
                                -(r["p_any_next"] or 0.0)))
    book.attach_renewals(results, [], [{} for _ in keys], today=today)  # a sample has no renewal dates
    summary = book.summarize(results, [], n_input_rows=len(keys), newest_year=newest)

    files = {"csv": "book-ranked.csv", "pdf": "book-summary.pdf", "json": "book-summary.json", "renewal": []}
    (out_dir / files["csv"]).write_text(book.to_csv(results, [], warnings=warnings, stamp=stamp, newest_year=newest))
    (out_dir / files["pdf"]).write_bytes(book.render_pdf(summary, warnings=warnings, stamp=stamp,
                                                         caveats=STANDARD_CAVEATS))
    (out_dir / files["json"]).write_text(json.dumps({"warnings": warnings, "data_stamp": stamp, "book": summary},
                                                    indent=2, default=str))

    top = sorted((r for r in results if r.get("expected_cases_next") is not None),
                 key=lambda r: -r["expected_cases_next"])[:max(renewal_sheets, 0)]
    for r in top:
        risk = _tree(risk_report(con, r["estab_key"], result, panel_table=panel, scores_table=scores_table))
        if risk.get("error"):
            continue
        risk.update(data_notice=notice, freshness=fresh, stale_notice=fresh["note"],
                    filing_note=book.filing_note(risk.get("latest_year"), newest))
        prep = renewal.renewal_prep(risk, _tree(sst.sst_exposure(con, r["estab_key"], panel_table=panel)),
                                    newest_year=newest)
        prep["data_notice"] = notice
        name = f"renewal-{_slug(r.get('establishment_name'))}-{r['estab_key'][:8]}.pdf"
        (out_dir / name).write_bytes(renewal.render_pdf(prep))
        files["renewal"].append(name)
    return {"summary": summary, "files": files, "n_scored": len(results)}


def book_index_lines(book_out: dict[str, Any]) -> list[str]:
    """The index section for the sample book."""
    s, f = book_out["summary"], book_out["files"]
    share = s.get("top10_share_of_expected_cases")
    lines = ["", "## Sample book", "",
             f"{book_out['n_scored']} recent filers in the territory, picked blind to score, scored the way an "
             "upload is. No renewal dates: a real book adds them as a `renewal_date` column.", "",
             f"- `{f['csv']}`: the ranked spreadsheet.",
             f"- `{f['pdf']}` (and `{f['json']}`): the book summary."]
    if share is not None:
        n_top = s.get("top10_accounts")
        who = (f"The {n_top} account{'s' if n_top != 1 else ''} with the most expected cases (the top 10%)"
               if n_top else "The top 10% of accounts by expected cases")
        verb = "carries" if n_top == 1 else "carry"
        lines.append(f"- {who} {verb} {round(100 * share)}% of the book's expected cases.")
    lines += [f"- `{name}`: renewal sheet." for name in f["renewal"]]
    return [*lines, ""]
