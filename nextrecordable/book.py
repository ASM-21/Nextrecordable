"""A broker's book of business: ranked spreadsheet, portfolio summary and PDF.

`POST /score-batch` already scores a CSV of insureds. This module turns those
rows into what a broker works from:

  - a spreadsheet (`/score-batch?format=csv`) whose first lines say what data
    it rests on, with a machine-readable stamp that `book-changes` reads back;
  - a summary of the whole book: where next year's expected cases concentrate,
    which accounts to visit first, whose rate is rising, who was inspected;
  - a PDF of that summary (`POST /book-report-pdf`).

Every output carries the data notice (third-party, undeclared or synthetic
files) and a freshness note when the newest filings loaded are old, so a
spreadsheet forwarded to a client still says what it rests on.

Uploaded books are scored in memory and never stored (see the privacy page).
"""

from __future__ import annotations

import csv
import io
import json
import math
from datetime import UTC, date, datetime
from typing import Any

from .report import _clean, _table_exists

STAMP_PREFIX = "# data_stamp: "
# OSHA collects calendar year Y's Form 300A by March 2 of Y+1 and publishes the
# files during Y+1. A database whose newest filings are older than two calendar
# years before today is missing at least one published year.
STALE_AFTER_YEARS = 2

EXPORT_COLUMNS = (
    "input_row", "input_name", "match_status", "match_probability", "estab_key",
    "establishment_name", "street_address", "city", "state", "zip5", "naics_code",
    "latest_year", "employees", "current_tcr", "prior_tcr", "naics4_tcr_median",
    "expected_tcr_next", "expected_cases_next", "experience_rated_tcr_next", "p_any_next",
    "peer_pctile", "peer_group", "risk_band",
    "enf_inspections_2y", "enf_citations_2y", "enf_initial_penalty_2y", "filing_note",
)

VISIT_LIST = 15
RISING_FACTOR = 1.25


def _today(today: date | None) -> date:
    return today or datetime.now(UTC).date()


def newest_filing_year(con, panel_table: str) -> int | None:
    if not _table_exists(con, panel_table):
        return None
    v = con.execute(f"SELECT MAX(year) FROM {panel_table}").fetchone()[0]
    return None if v is None else int(v)


def freshness(con, panel_table: str, *, today: date | None = None) -> dict[str, Any]:
    """How current the loaded filings are. `stale` is True when a newer year has very likely been published."""
    newest = newest_filing_year(con, panel_table)
    t = _today(today)
    expected = t.year - STALE_AFTER_YEARS
    stale = newest is None or newest < expected
    if newest is None:
        note = "STALE DATA: no injury filings are loaded."
    elif stale:
        note = (f"STALE DATA: the newest injury filings loaded are for calendar year {newest}. OSHA publishes each "
                f"year's filings during the following year, so at least calendar year {expected} has very likely "
                "been published and is not reflected here.")
    else:
        note = None
    return {"newest_filing_year": newest, "expected_newest_year": expected, "stale": stale, "note": note,
            "checked_on": t.isoformat()}


def data_stamp(con, panel_table: str, model, provenance_kind: str, *, today: date | None = None) -> dict[str, Any]:
    """What a scored book rests on. Written into every export so a later comparison can tell what changed."""
    f = freshness(con, panel_table, today=today)
    return {
        "scored_on": f["checked_on"],
        "newest_filing_year": f["newest_filing_year"],
        "data_provenance": provenance_kind,
        "model_trained_through": getattr(model, "train_through", None),
        "rate_served": getattr(model, "rate_served", None),
    }


def filing_note(latest_year: Any, newest: int | None) -> str | None:
    """Per-account staleness: the score rests on an older filing than the rest of the data."""
    if latest_year is None or newest is None:
        return None
    if int(latest_year) < newest:
        return (f"No filing found for {newest}; latest filing is {int(latest_year)}, so this score rests on older "
                "data. A missing filing is often a rename or move, not proof the site stopped filing.")
    return None


def warnings_for(data_notice: str | None, fresh: dict[str, Any]) -> list[str]:
    """The sentences every book output leads with: data source first, then age."""
    return [w for w in (data_notice, fresh.get("note")) if w]


# ------------------------------------------------------------------ summary

def _num(v: Any) -> float | None:
    v = _clean(v)
    return None if v is None else float(v)


def is_rising(row: dict[str, Any]) -> bool:
    """Case rate up at least 25% on the prior filed year and above the industry median."""
    cur, prior, med = _num(row.get("current_tcr")), _num(row.get("prior_tcr")), _num(row.get("naics4_tcr_median"))
    if cur is None or prior is None or prior <= 0:
        return False
    return cur >= RISING_FACTOR * prior and (med is None or cur > med)


def summarize(results: list[dict[str, Any]], unmatched: list[dict[str, Any]], *, n_input_rows: int,
              newest_year: int | None) -> dict[str, Any]:
    """Portfolio view of a scored book. `results` are /score-batch rows."""
    cases = [(r, _num(r.get("expected_cases_next"))) for r in results]
    with_cases = sorted([(r, c) for r, c in cases if c is not None], key=lambda x: -x[1])
    total = sum(c for _, c in with_cases)
    n10 = max(1, math.ceil(0.10 * len(with_cases))) if with_cases else 0
    top10 = sum(c for _, c in with_cases[:n10])

    bands: dict[str, int] = {}
    for r in results:
        b = r.get("risk_band") or "no score"
        bands[b] = bands.get(b, 0) + 1

    def brief(r: dict[str, Any]) -> dict[str, Any]:
        return {k: _clean(r.get(k)) for k in (
            "input_row", "establishment_name", "city", "state", "naics_code", "latest_year", "employees",
            "current_tcr", "prior_tcr", "naics4_tcr_median", "expected_tcr_next", "expected_cases_next",
            "peer_pctile", "risk_band", "enf_inspections_2y", "enf_citations_2y", "enf_initial_penalty_2y")}

    rising = sorted((r for r in results if is_rising(r)), key=lambda r: -(_num(r.get("current_tcr")) or 0))
    inspected = sorted((r for r in results if (_num(r.get("enf_inspections_2y")) or 0) > 0),
                       key=lambda r: -(_num(r.get("enf_initial_penalty_2y")) or 0))
    stale = [r for r in results if filing_note(r.get("latest_year"), newest_year)]
    ambiguous = sum(1 for u in unmatched if u.get("reason") == "ambiguous")
    return {
        "n_input_rows": n_input_rows,
        "n_matched": len(results),
        "n_unmatched": len(unmatched) - ambiguous,
        "n_ambiguous": ambiguous,
        "expected_cases_total": round(total, 1) if with_cases else None,
        "top10_accounts": n10,
        "top10_share_of_expected_cases": (top10 / total) if total > 0 else None,
        "risk_bands": bands,
        "visit_first": [brief(r) for r, _ in with_cases[:VISIT_LIST]],
        "rising": [brief(r) for r in rising[:VISIT_LIST]],
        "n_rising": len(rising),
        "inspected_2y": [brief(r) for r in inspected[:VISIT_LIST]],
        "n_inspected_2y": len(inspected),
        "n_older_filing": len(stale),
        "level_note": ("Expected cases rank accounts; on the holdout year their total ran above the cases later "
                       "reported, so use the total to compare and prioritize, not as a loss pick."),
    }


# ---------------------------------------------------------------------- CSV

def to_csv(results: list[dict[str, Any]], unmatched: list[dict[str, Any]], *, warnings: list[str],
           stamp: dict[str, Any], newest_year: int | None) -> str:
    """Ranked spreadsheet. Comment lines first: warnings, then the stamp `book-changes` reads back."""
    buf = io.StringIO()
    for w in warnings:
        buf.write(f"# {w}\n")
    buf.write("# Ranked by expected recordable case rate next year. Reported cases only; see the caveats in any "
              "PDF report. Do not republish scores about named establishments without legal review.\n")
    buf.write(STAMP_PREFIX + json.dumps(stamp, sort_keys=True) + "\n")
    w = csv.DictWriter(buf, fieldnames=list(EXPORT_COLUMNS), extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    for r in results:
        w.writerow({**{k: _clean(r.get(k)) for k in EXPORT_COLUMNS}, "match_status": "matched",
                    "filing_note": filing_note(r.get("latest_year"), newest_year) or ""})
    for u in unmatched:
        w.writerow({"input_row": u["input_row"], "input_name": u["input_name"], "match_status": u["reason"]})
    return buf.getvalue()


def read_export(data: bytes) -> tuple[dict[str, Any] | None, list[dict[str, str]]]:
    """Parse a CSV written by to_csv(): (stamp or None, matched rows with an estab_key)."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    stamp = None
    body = []
    for line in text.splitlines():
        if line.startswith(STAMP_PREFIX):
            try:
                stamp = json.loads(line[len(STAMP_PREFIX):])
            except json.JSONDecodeError:
                stamp = None
        elif not line.startswith("#"):
            body.append(line)
    reader = csv.DictReader(io.StringIO("\n".join(body)))
    if not reader.fieldnames or "estab_key" not in reader.fieldnames:
        raise ValueError("not a nextrecordable export: no estab_key column. Export a book with "
                         "POST /score-batch?format=csv first.")
    rows = [r for r in reader if (r.get("estab_key") or "").strip()]
    return stamp, rows


# ---------------------------------------------------------------------- PDF

def render_pdf(summary: dict[str, Any], *, warnings: list[str], stamp: dict[str, Any],
               caveats: list[str], compress: bool = True) -> bytes:
    """Book-of-business summary PDF: concentration, visit list, rising rates, inspections."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    def esc(t: Any) -> str:
        return str(t).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    def num(v: Any, d: int = 1) -> str:
        v = _num(v)
        return "n/a" if v is None else f"{v:,.{d}f}"

    def pct(v: Any) -> str:
        v = _num(v)
        return "n/a" if v is None else f"{round(100 * v)}%"

    ss = getSampleStyleSheet()
    body = ParagraphStyle("b", parent=ss["BodyText"], fontSize=9.5, leading=13)
    small = ParagraphStyle("s", parent=body, fontSize=7.8, leading=9.6, textColor=colors.HexColor("#444444"))
    h1 = ParagraphStyle("h1", parent=ss["Heading1"], fontSize=16, spaceAfter=2)
    h2 = ParagraphStyle("h2", parent=ss["Heading2"], fontSize=11, spaceBefore=8, spaceAfter=3)
    warn = ParagraphStyle("w", parent=body, fontName="Helvetica-Bold", textColor=colors.HexColor("#8a1f11"),
                          borderColor=colors.HexColor("#8a1f11"), borderWidth=0.8, borderPadding=6,
                          spaceBefore=6, spaceAfter=10)
    cell = ParagraphStyle("c", parent=body, fontSize=8, leading=9.5)

    def table(rows: list[list[Any]], widths: list[float] | None = None) -> Table:
        t = Table(rows, hAlign="LEFT", colWidths=widths, repeatRows=1)
        t.setStyle(TableStyle([("FONTSIZE", (0, 0), (-1, -1), 8), ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                               ("LINEBELOW", (0, 0), (-1, 0), 0.6, colors.black), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                               ("TOPPADDING", (0, 0), (-1, -1), 1.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5)]))
        return t

    def name(r: dict[str, Any]) -> Paragraph:
        place = ", ".join(str(r[k]) for k in ("city", "state") if r.get(k))
        return Paragraph(f"{esc(r.get('establishment_name') or '')}<br/><font color='#555555'>{esc(place)}</font>", cell)

    s = summary
    story: list[Any] = [Paragraph("Book of business: injury risk summary", h1)]
    story += [Paragraph(esc(w), warn) for w in warnings]
    story.append(Paragraph(
        f"{s['n_input_rows']:,} accounts uploaded; {s['n_matched']:,} matched to an OSHA filer, "
        f"{s['n_ambiguous']:,} ambiguous, {s['n_unmatched']:,} not found (most workplaces under 20 employees do "
        f"not file). Scored on {esc(stamp.get('scored_on'))} from filings through calendar year "
        f"{esc(stamp.get('newest_filing_year'))}.", body))
    story.append(Spacer(1, 6))
    share = s.get("top10_share_of_expected_cases")
    facts = [
        ["Expected recordable cases next year, matched accounts", num(s.get("expected_cases_total"))],
        [f"Share in the top {s['top10_accounts']:,} accounts (10%)", pct(share)],
        ["Accounts with a case rate up 25% or more and above their industry median", f"{s['n_rising']:,}"],
        ["Accounts inspected by OSHA in the last two years", f"{s['n_inspected_2y']:,}"],
        ["Accounts whose latest filing is older than the newest year loaded", f"{s['n_older_filing']:,}"],
    ]
    story.append(table([["", ""], *facts], [4.6 * inch, 2.2 * inch]))
    story.append(Paragraph(esc(s["level_note"]), small))

    story.append(Paragraph("Where the book sits against industry peers", h2))
    order = ["much lower than peers", "lower than peers", "typical for peers", "higher than peers",
             "much higher than peers", "no score"]
    bands = s.get("risk_bands") or {}
    rows = [["Risk band (expected rate vs same-industry filers)", "Accounts"]]
    rows += [[b.capitalize(), f"{bands[b]:,}"] for b in [*order, *sorted(set(bands) - set(order))] if b in bands]
    story.append(table(rows, [4.6 * inch, 1.2 * inch]))

    story.append(Paragraph("Visit first: most expected cases next year", h2))
    story.append(Paragraph("Expected cases combine rate and size, so these are where loss-control time reaches the "
                           "most injuries. Rate alone favors small sites.", small))
    rows = [["Account", "NAICS", "Employees", "Expected rate", "Expected cases", "Band"]]
    rows += [[name(r), esc(r.get("naics_code") or ""), num(r.get("employees"), 0), num(r.get("expected_tcr_next")),
              num(r.get("expected_cases_next")), Paragraph(esc(r.get("risk_band") or ""), cell)]
             for r in s["visit_first"]]
    story.append(table(rows, [2.5 * inch, 0.6 * inch, 0.75 * inch, 0.85 * inch, 0.9 * inch, 1.2 * inch]))

    if s["rising"]:
        story.append(Paragraph("Rising: case rate up 25% or more on the prior filing, and above the industry median", h2))
        rows = [["Account", "Filed", "Prior rate", "Latest rate", "Industry median"]]
        rows += [[name(r), esc(r.get("latest_year")), num(r.get("prior_tcr")), num(r.get("current_tcr")),
                  num(r.get("naics4_tcr_median"))] for r in s["rising"]]
        story.append(table(rows, [3.0 * inch, 0.6 * inch, 0.9 * inch, 0.9 * inch, 1.1 * inch]))
    if s["inspected_2y"]:
        story.append(Paragraph("Inspected by OSHA in the last two years", h2))
        rows = [["Account", "Inspections", "Citations", "Initial penalties"]]
        rows += [[name(r), num(r.get("enf_inspections_2y"), 0), num(r.get("enf_citations_2y"), 0),
                  "$" + num(r.get("enf_initial_penalty_2y"), 0)] for r in s["inspected_2y"]]
        story.append(table(rows, [3.0 * inch, 0.9 * inch, 0.9 * inch, 1.2 * inch]))
        story.append(Paragraph("Initial penalties as first assessed; settlements often reduce them. Inspections are "
                               "linked by name and address, so a missing record is not proof of none.", small))

    story.append(Paragraph("Read before relying on this", h2))
    for c in caveats:
        story.append(Paragraph("&bull; " + esc(c), small))
    story.append(Paragraph("Independent analysis of public OSHA and Department of Labor data. Not affiliated with, "
                           "endorsed by, or produced on behalf of OSHA or the U.S. Department of Labor. Not legal "
                           "advice. Do not republish scores about named establishments without legal review.", small))
    footer_text = " ".join(warnings)[:150]

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 7)
        canvas.drawString(0.75 * inch, 0.5 * inch, "nextrecordable book summary: public data, reported cases only.")
        if footer_text:
            canvas.setFillColor(colors.HexColor("#8a1f11"))
            canvas.drawString(0.75 * inch, 0.36 * inch, footer_text)
        canvas.restoreState()

    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=letter, leftMargin=0.75 * inch, rightMargin=0.75 * inch, topMargin=0.7 * inch,
                      bottomMargin=0.8 * inch, title="Book of business injury risk summary", author="nextrecordable",
                      pageCompression=1 if compress else 0).build(story, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()
