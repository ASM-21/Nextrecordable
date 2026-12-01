"""Demo pack for a broker meeting: real establishments, one per risk band, as finished PDFs.

    nextrecordable demo-pack --state PA --zip3 180 --zip3 181

picks establishments in a territory (by default manufacturers with 50 to 500
employees and at least three years of filings), one from each risk band, and
writes for each the injury risk PDF, the SST exposure PDF and the JSON behind
them, plus an index. `--key` picks specific establishments instead.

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

INTERNAL_HEADER = (
    "INTERNAL. These files name real establishments, from OSHA's public injury data. Show them in a meeting; "
    "do not send, post or republish them without legal review."
)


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
            f"{'n/a' if pct is None else f'{round(100 * pct)}th'} | {rep.get('risk_band') or ''} | "
            f"`{stem}-risk.pdf`, `{stem}-sst.pdf` |")
    lines += ["", "Expected rate: recordable cases per 100 full-time workers next year. Peer percentile: position of "
              "that rate within the establishment's NAICS group. Read the caveats on each report before relying on it.",
              ""]
    index = out_dir / "index.md"
    index.write_text("\n".join(lines))
    return index
