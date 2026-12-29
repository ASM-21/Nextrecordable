"""A broker's book of business: ranked spreadsheet, portfolio summary and PDF.

`POST /score-batch` already scores a CSV of insureds. This module turns those
rows into what a broker works from:

  - a spreadsheet (`/score-batch?format=csv`) whose first lines say what data
    it rests on, with a machine-readable stamp that `book-changes` reads back;
  - a summary of the whole book: where next year's expected cases concentrate,
    which accounts to visit first, whose rate is rising, who was inspected;
  - a PDF of that summary (`POST /book-report-pdf`);
  - what changed since an earlier export (`POST /book-changes`): new filing
    years, band moves, rate swings, new inspections. Books are not stored, so
    the broker uploads the earlier export and it is re-scored by establishment
    key; its stamp says whether the data could have changed at all.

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

from . import coverage
from .models.baseline import RISK_BANDS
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
    *coverage.EXPORT_COLUMNS,   # unmatched rows only: did the site have to file at all
    "renewal_date", "days_to_renewal",
)

VISIT_LIST = 15
RISING_FACTOR = 1.25
# Brokers start renewal work 60 to 120 days out; the book lists accounts renewing inside this window.
RENEWAL_WINDOW_DAYS = 120
RENEWAL_DATE_FORMATS = ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%m-%d-%Y", "%Y/%m/%d")
# Band order for display, low to high, taken from the model so a renamed band cannot drop to the end.
BAND_ORDER = [label for _, label in RISK_BANDS] + ["no score"]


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


# ------------------------------------------------------------- renewal dates

def parse_renewal_date(text: Any) -> date | None:
    """A policy renewal (expiration) date as brokers write it: 2027-03-01, 3/1/2027 or 3/1/27."""
    t = str(text or "").strip()
    if not t:
        return None
    for fmt in RENEWAL_DATE_FORMATS:
        try:
            return datetime.strptime(t, fmt).date()
        except ValueError:
            continue
    return None


def next_renewal(d: date, today: date) -> date:
    """Policies renew every year, so a date already past means the same day next year (or the year after)."""
    while d < today:
        try:
            d = d.replace(year=d.year + 1)
        except ValueError:  # February 29 in a year without one
            d = d.replace(year=d.year + 1, day=28)
    return d


def renewing_within(results: list[dict[str, Any]], days: int) -> list[dict[str, Any]]:
    """Accounts whose next renewal is within `days`, soonest first, then most expected cases."""
    soon = (r for r in results if (d := _num(r.get("days_to_renewal"))) is not None and d <= days)
    return sorted(soon, key=lambda r: (_num(r["days_to_renewal"]), -(_num(r.get("expected_cases_next")) or 0.0)))


def attach_renewals(results: list[dict[str, Any]], unmatched: list[dict[str, Any]], rows: list[dict[str, str]],
                    *, today: date | None = None) -> int:
    """Copy each uploaded row's renewal date onto its scored (or unmatched) row.

    `input_row` is the 1-based row of the upload. Adds `renewal_date` (the next one, ISO) and
    `days_to_renewal`, both None when the row has no readable date. Unmatched rows get them only when
    the upload has a renewal column, so their shape is unchanged otherwise. Returns how many rows had
    a date that could not be read, so the caller can say so.
    """
    now = _today(today)
    unreadable = 0
    has_column = any("renewal_date" in row for row in rows)
    for r in [*results, *(unmatched if has_column else [])]:
        i = int(r.get("input_row") or 0)
        raw = rows[i - 1].get("renewal_date") if 0 < i <= len(rows) else None
        d = parse_renewal_date(raw)
        if raw and d is None:
            unreadable += 1
        d = next_renewal(d, now) if d else None
        r["renewal_date"] = d.isoformat() if d else None
        r["days_to_renewal"] = (d - now).days if d else None
    return unreadable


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
            "peer_pctile", "risk_band", "enf_inspections_2y", "enf_citations_2y", "enf_initial_penalty_2y",
            "renewal_date", "days_to_renewal")}

    rising = sorted((r for r in results if is_rising(r)), key=lambda r: -(_num(r.get("current_tcr")) or 0))
    inspected = sorted((r for r in results if (_num(r.get("enf_inspections_2y")) or 0) > 0),
                       key=lambda r: -(_num(r.get("enf_initial_penalty_2y")) or 0))
    stale = [r for r in results if filing_note(r.get("latest_year"), newest_year)]
    dated = [r for r in results if _num(r.get("days_to_renewal")) is not None]
    soon = renewing_within(results, RENEWAL_WINDOW_DAYS)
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
        "renewal_window_days": RENEWAL_WINDOW_DAYS,
        "n_with_renewal_date": len(dated),
        "renewing_soon": [brief(r) for r in soon[:VISIT_LIST]],
        "n_renewing_soon": len(soon),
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
        w.writerow({"input_row": u["input_row"], "input_name": u["input_name"], "match_status": u["reason"],
                    **{k: u.get(k, "") for k in coverage.EXPORT_COLUMNS}})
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


# ------------------------------------------------------------------ changes

RATE_CHANGE = 0.20
STAMP_FIELDS = (
    ("newest_filing_year", "newest filing year"),
    ("data_provenance", "data source"),
    ("model_trained_through", "model training year"),
    ("rate_served", "rate method"),
)
CHANGE_KINDS = ("new_filing", "band_move", "rate_change", "new_inspection", "now_older_filing", "not_found")


def data_changes(prev: dict[str, Any] | None, now: dict[str, Any]) -> dict[str, Any]:
    """What differs between the stamp an export was scored on and the data loaded now."""
    if not prev:
        return {"known": False, "refreshed": None, "differences": [],
                "note": "The uploaded export has no data stamp, so it cannot say whether the data was refreshed. "
                        "Accounts are compared as filed."}
    diffs = [{"field": f, "label": label, "before": prev.get(f), "now": now.get(f)}
             for f, label in STAMP_FIELDS if prev.get(f) != now.get(f)]
    if not diffs:
        note = (f"Nothing in the data has changed since this export was scored on {prev.get('scored_on')} "
                f"(filings through {prev.get('newest_filing_year')}), so no score could have moved. Any "
                "difference below comes from a bug, not from new information.")
    else:
        note = "Data refreshed since the export: " + "; ".join(
            f"{d['label']} {d['before']} to {d['now']}" for d in diffs) + "."
    if prev.get("data_provenance") != now.get("data_provenance"):
        note += (" The export and today's scores rest on different data sources, so changes may reflect the switch "
                 "rather than the establishments.")
    return {"known": True, "refreshed": bool(diffs), "differences": diffs, "note": note}


def _pct_change(before: float | None, now: float | None) -> float | None:
    if before is None or now is None or before <= 0:
        return None
    return now / before - 1


def account_changes(before: dict[str, Any], now: dict[str, Any] | None, *, newest_year: int | None) -> list[dict[str, Any]]:
    """Changes worth a broker's attention for one account, each with a plain sentence."""
    if now is None:
        return [{"kind": "not_found", "text": "No longer in the loaded filings; it may have been renamed or merged."}]
    out = []
    y0, y1 = _num(before.get("latest_year")), _num(now.get("latest_year"))
    if y0 is not None and y1 is not None and y1 > y0:
        out.append({"kind": "new_filing", "text": f"New filing for {int(y1)} (export had {int(y0)})."})
    b0, b1 = before.get("risk_band") or None, now.get("risk_band") or None
    if b0 != b1 and b1 is not None:
        out.append({"kind": "band_move", "text": f"Risk band moved from {b0 or 'no score'} to {b1}."})
    r0, r1 = _num(before.get("expected_tcr_next")), _num(now.get("expected_tcr_next"))
    ch = _pct_change(r0, r1)
    if ch is not None and abs(ch) >= RATE_CHANGE:
        out.append({"kind": "rate_change", "change": ch,
                    "text": f"Expected case rate {'up' if ch > 0 else 'down'} {abs(round(100 * ch))}%, "
                            f"from {r0:.1f} to {r1:.1f}."})
    i0, i1 = _num(before.get("enf_inspections_2y")) or 0, _num(now.get("enf_inspections_2y"))
    if i1 is not None and i1 > i0:
        pen = _num(now.get("enf_initial_penalty_2y"))
        out.append({"kind": "new_inspection",
                    "text": f"OSHA inspections in the last two years went from {int(i0)} to {int(i1)}"
                            + (f"; initial penalties now ${pen:,.0f}." if pen else ".")})
    if not (before.get("filing_note") or "").strip() and filing_note(now.get("latest_year"), newest_year):
        out.append({"kind": "now_older_filing",
                    "text": f"No filing for {newest_year}; the score still rests on {int(y1) if y1 else 'an older year'}."})
    return out


def compare(previous: list[dict[str, str]], current: dict[str, dict[str, Any]], *, prev_stamp: dict[str, Any] | None,
            stamp: dict[str, Any], newest_year: int | None) -> dict[str, Any]:
    """Compare an earlier export (rows from read_export) with today's scores keyed by estab_key."""
    data = data_changes(prev_stamp, stamp)
    changed, seen = [], set()
    for row in previous:
        key = row["estab_key"].strip()
        if key in seen:
            continue
        seen.add(key)
        now = current.get(key)
        items = account_changes(row, now, newest_year=newest_year)
        if not items:
            continue
        name = (now or {}).get("establishment_name") or row.get("establishment_name") or row.get("input_name")
        changed.append({"estab_key": key, "input_name": row.get("input_name") or "", "establishment_name": name,
                        "city": (now or row).get("city"), "state": (now or row).get("state"),
                        "risk_band": (now or {}).get("risk_band"),
                        "expected_tcr_next": _num((now or {}).get("expected_tcr_next")),
                        "expected_cases_next": _num((now or {}).get("expected_cases_next")),
                        "kinds": [i["kind"] for i in items], "changes": items})
    changed.sort(key=lambda r: (-len(r["kinds"]), -(r["expected_cases_next"] or 0.0)))
    counts = {k: sum(k in r["kinds"] for r in changed) for k in CHANGE_KINDS}
    return {"report": "book_changes", "previous_stamp": prev_stamp, "data_stamp": stamp, "data": data,
            "n_accounts_compared": len(seen), "n_changed": len(changed), "counts": counts, "changed": changed}


CHANGE_COLUMNS = ("estab_key", "input_name", "establishment_name", "city", "state", "risk_band",
                  "expected_tcr_next", "expected_cases_next", "kinds", "changes")


def changes_csv(report: dict[str, Any], *, warnings: list[str]) -> str:
    buf = io.StringIO()
    for w in [*warnings, report["data"]["note"]]:
        buf.write(f"# {w}\n")
    w = csv.DictWriter(buf, fieldnames=list(CHANGE_COLUMNS), extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    for r in report["changed"]:
        w.writerow({**{k: _clean(r.get(k)) for k in CHANGE_COLUMNS}, "kinds": " ".join(r["kinds"]),
                    "changes": " ".join(c["text"] for c in r["changes"])})
    return buf.getvalue()


# ---------------------------------------------------------------------- PDF

def _clip(text: str, limit: int) -> str:
    """Shorten to `limit` characters at a word boundary, marking the cut."""
    if len(text) <= limit:
        return text
    return text[: limit - 3].rsplit(" ", 1)[0].rstrip(",;:") + "..."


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
    order = BAND_ORDER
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

    if s.get("renewing_soon"):
        window = s.get("renewal_window_days", RENEWAL_WINDOW_DAYS)
        story.append(Paragraph(f"Renewing in the next {window} days", h2))
        story.append(Paragraph(
            f"{s['n_renewing_soon']:,} of the {s['n_with_renewal_date']:,} matched accounts with a renewal date renew "
            f"within {window} days, soonest first. A renewal sheet for each lists what to ask about.", small))
        rows = [["Account", "Renews", "Days", "Expected rate", "Expected cases", "Band"]]
        rows += [[name(r), esc(r.get("renewal_date") or ""), num(r.get("days_to_renewal"), 0),
                  num(r.get("expected_tcr_next")), num(r.get("expected_cases_next")),
                  Paragraph(esc(r.get("risk_band") or ""), cell)] for r in s["renewing_soon"]]
        story.append(table(rows, [2.5 * inch, 0.8 * inch, 0.5 * inch, 0.85 * inch, 0.9 * inch, 1.2 * inch]))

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
    footer_text = _clip(" ".join(warnings), 150)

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
