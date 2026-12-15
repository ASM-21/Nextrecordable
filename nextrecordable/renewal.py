"""Renewal preparation: one establishment's record turned into an agenda.

A broker going into a renewal meeting needs three things on one sheet: the
number and why it is what it is (report.risk_report with its explanation),
how the site compares (peer benchmark, SST position), and what to ask about.
`topics()` writes the last part from the filings alone. Each topic states the
finding with the numbers it rests on and pairs it with an open question; none
predicts an inspection or a loss.
"""

from __future__ import annotations

from typing import Any

from . import sst
from .report import _clean, percentile_label

RISE_FACTOR = 1.25
HOURS_SHIFT = 0.25
SEVERE_SHARE = 0.6
SST_HIGH_SHARE = 0.90
# Pennsylvania Department of Labor & Industry, State-Certified Workplace Safety Committee program
# (pa.gov program page and FAQ): a 5% workers' compensation premium discount, renewed each policy year.
PA_SAFETY_COMMITTEE = (
    "Pennsylvania gives a 5% workers' compensation premium discount to employers with a workplace safety "
    "committee certified by the Department of Labor & Industry; certification covers one policy year and is "
    "renewed each year."
)


def _f(v: Any) -> float | None:
    v = _clean(v)
    return None if v is None else float(v)


def _r(v: Any, d: int = 1) -> str:
    v = _f(v)
    return "n/a" if v is None else f"{v:,.{d}f}"


def _plural(n: float | None, word: str) -> str:
    n = int(n or 0)
    return f"{n:,} {word}" + ("" if n == 1 else "s")


def topics(risk: dict[str, Any], sst_report: dict[str, Any] | None, *, newest_year: int | None) -> list[dict[str, str]]:
    """Discussion topics for a renewal, most pressing first. Each: kind, finding, question."""
    out: list[dict[str, str]] = []
    hist = [h for h in (risk.get("history") or []) if _f(h.get("tcr")) is not None]
    latest = risk.get("latest_year")

    if newest_year is not None and latest is not None and int(latest) < newest_year:
        out.append({"kind": "filing", "finding": (
            f"No Form 300A filing for {newest_year} was found under this name and address; the latest is {latest}."),
            "question": f"Did the site file its {newest_year} summary, and under what name and address? A missing "
                        "filing is often a rename or move."})

    enf = risk.get("enforcement") or {}
    if (_f(enf.get("enf_inspections_2y")) or 0) > 0:
        out.append({"kind": "enforcement", "finding": (
            f"{_plural(enf.get('enf_inspections_2y'), 'OSHA inspection')} in the last two years, with "
            f"{_plural(enf.get('enf_citations_2y'), 'citation')} and ${_r(enf.get('enf_initial_penalty_2y'), 0)} "
            "in initial penalties."),
            "question": "Are all citations abated, and is the abatement documented? What changed afterwards?"})

    above = [h for h in hist if _f(h.get("naics4_tcr_median")) is not None and _f(h["tcr"]) > _f(h["naics4_tcr_median"])]
    if len(hist) >= 2 and hist[-1] in above and hist[-2] in above:
        a, b = hist[-2], hist[-1]
        out.append({"kind": "above_industry", "finding": (
            f"Case rate above the industry median in both {a['year']} and {b['year']}: {_r(a['tcr'])} and "
            f"{_r(b['tcr'])} against {_r(a['naics4_tcr_median'])} and {_r(b['naics4_tcr_median'])}."),
            "question": "Which injury types drive the rate, and what corrective actions are in place for them?"})

    if len(hist) >= 2 and int(hist[-1]["year"]) == int(hist[-2]["year"]) + 1:
        prev, cur = _f(hist[-2]["tcr"]), _f(hist[-1]["tcr"])
        if prev and cur >= RISE_FACTOR * prev:
            out.append({"kind": "rising", "finding": (
                f"Case rate rose from {_r(prev)} in {hist[-2]['year']} to {_r(cur)} in {hist[-1]['year']}."),
                "question": "What changed that year: new hires, a new process or line, overtime, a contractor?"})
        elif prev and cur <= prev / RISE_FACTOR:
            out.append({"kind": "improving", "finding": (
                f"Case rate fell from {_r(prev)} in {hist[-2]['year']} to {_r(cur)} in {hist[-1]['year']}."),
                "question": "What did the site change? Documenting it supports the renewal."})

    cur_m = risk.get("current_year_metrics") or {}
    n_rec, n_dart = _f(cur_m.get("n_recordable")), _f(cur_m.get("n_dart"))
    if n_rec and n_rec >= 3 and n_dart is not None and n_dart / n_rec >= SEVERE_SHARE:
        out.append({"kind": "severity", "finding": (
            f"{int(n_dart)} of {int(n_rec)} recordable cases in {latest} ({round(100 * n_dart / n_rec)}%) involved "
            "days away, restricted duty or job transfer."),
            "question": "Is there a return-to-work and transitional duty program, and how quickly are claims reported?"})

    hours = [h for h in (risk.get("history") or []) if (_f(h.get("hours_worked")) or 0) > 0]
    if len(hours) >= 2 and int(hours[-1]["year"]) == int(hours[-2]["year"]) + 1:
        h0, h1 = _f(hours[-2]["hours_worked"]), _f(hours[-1]["hours_worked"])
        change = h1 / h0 - 1
        if abs(change) >= HOURS_SHIFT:
            out.append({"kind": "exposure", "finding": (
                f"Hours worked {'rose' if change > 0 else 'fell'} {round(100 * abs(change))}% from "
                f"{hours[-2]['year']} to {hours[-1]['year']} ({h0:,.0f} to {h1:,.0f})."),
                "question": ("How are new workers onboarded and trained, and is payroll on the policy current?"
                             if change > 0 else "Did the site cut a shift or a line? Is payroll on the policy current?")})

    peers = (sst_report or {}).get("peers") or {}
    group = peers.get("group") or {}
    share = _f(group.get("share_with_lower_rate"))
    if share is not None and share >= SST_HIGH_SHARE:
        out.append({"kind": "sst", "finding": (
            f"Its CY {peers.get('year')} DART rate is higher than {round(100 * share)}% of "
            f"{group.get('label', 'its SST group').lower()} filers in OSHA's Site-Specific Targeting comparison. "
            f"{sst.STATEMENT}"),
            "question": "Are written programs, training records and the OSHA 300 log ready to show an inspector?"})

    band = risk.get("risk_band") or ""
    if band in ("lower than peers", "much lower than peers") and not any(t["kind"] == "above_industry" for t in out):
        out.append({"kind": "strength", "finding": (
            f"Expected case rate {_r(risk.get('expected_tcr_next'))}, {band} in {risk.get('peer_group')}."),
            "question": "Which practices keep it there? Written evidence of them strengthens the submission."})

    if (risk.get("state") or "").upper() == "PA":
        out.append({"kind": "pa_safety_committee", "finding": PA_SAFETY_COMMITTEE,
                    "question": "Does the site have a certified safety committee, and is its certification current "
                                "for the coming policy year?"})

    if risk.get("confidence") == "low":
        out.append({"kind": "thin_record", "finding": risk.get("confidence_note") or "Short filing record.",
                    "question": "Can the site share its own OSHA 300 logs for earlier years to fill in the record?"})
    return out


def renewal_prep(risk: dict[str, Any], sst_report: dict[str, Any] | None, *, newest_year: int | None) -> dict[str, Any]:
    """The renewal sheet as data: the risk report, the SST summary it needs, and the topics."""
    peers = (sst_report or {}).get("peers") or {}
    return {
        "report": "renewal_prep",
        "risk": risk,
        "sst": None if sst_report is None else {
            "in_scope": sst_report.get("in_scope"), "scope_note": sst_report.get("scope_note"),
            "group": (peers.get("group") or {}).get("label"),
            "share_with_lower_rate": (peers.get("group") or {}).get("share_with_lower_rate"),
            "year": peers.get("year"), "statement": sst.STATEMENT,
        },
        "topics": topics(risk, sst_report, newest_year=newest_year),
    }


def _styles() -> dict[str, Any]:
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet

    ss = getSampleStyleSheet()
    body = ParagraphStyle("b", parent=ss["BodyText"], fontSize=9.5, leading=13)
    small = ParagraphStyle("s", parent=body, fontSize=7.8, leading=9.6, textColor=colors.HexColor("#444444"))
    h1 = ParagraphStyle("h1", parent=ss["Heading1"], fontSize=16, spaceAfter=2)
    h2 = ParagraphStyle("h2", parent=ss["Heading2"], fontSize=11, spaceBefore=8, spaceAfter=3)
    warn = ParagraphStyle("w", parent=body, fontName="Helvetica-Bold", textColor=colors.HexColor("#8a1f11"),
                          borderColor=colors.HexColor("#8a1f11"), borderWidth=0.8, borderPadding=6,
                          spaceBefore=6, spaceAfter=10)
    q = ParagraphStyle("q", parent=body, leftIndent=12, textColor=colors.HexColor("#1d3d8f"))

    return {"body": body, "small": small, "h1": h1, "h2": h2, "warn": warn, "q": q}


def _esc(t: Any) -> str:
    return str(t).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _sheet(prep: dict[str, Any], st: dict[str, Any]) -> tuple[list[Any], list[str]]:
    """One account's renewal sheet as reportlab flowables, and the warnings it leads with."""
    from reportlab.lib import colors
    from reportlab.platypus import Paragraph, Spacer, Table, TableStyle

    esc = _esc
    body, small, h1, h2, warn, q = (st[k] for k in ("body", "small", "h1", "h2", "warn", "q"))
    r = prep["risk"]
    warnings = [w for w in (r.get("data_notice"), r.get("stale_notice"), r.get("filing_note")) if w]
    story: list[Any] = [Paragraph("Renewal preparation", h1)]
    story += [Paragraph(esc(w), warn) for w in warnings]
    if r.get("error"):
        story.append(Paragraph(esc(r.get("message", "No data.")), body))
    else:
        addr = ", ".join(str(r[k]) for k in ("street_address", "city", "state", "zip5") if r.get(k))
        story.append(Paragraph(f"<b>{esc(r.get('establishment_name') or '')}</b><br/>{esc(addr)}<br/>NAICS "
                               f"{esc(r.get('naics_code') or 'n/a')} &middot; latest filing {esc(r.get('latest_year'))}",
                               body))
        story.append(Spacer(1, 6))
        band = (r.get("risk_band") or "").capitalize()
        pct = r.get("peer_pctile")
        story.append(Paragraph(
            f"<b>{_r(r.get('expected_tcr_next'))}</b> expected recordable cases per 100 full-time workers in "
            f"{esc(r.get('forecast_year'))}" + (f". {esc(band)}: {percentile_label(pct)} percentile in "
                                                  f"{esc(r.get('peer_group'))}." if pct is not None else "."), body))

        story.append(Paragraph("Topics for the renewal conversation", h2))
        tps = prep.get("topics") or []
        if not tps:
            story.append(Paragraph("Nothing in the filings stands out; the record is close to its industry's.", body))
        for i, t in enumerate(tps, start=1):
            story.append(Paragraph(f"{i}. {esc(t['finding'])}", body))
            story.append(Paragraph(f"Ask: {esc(t['question'])}", q))

        expl = r.get("explanation") or {}
        if expl.get("sentences"):
            story.append(Paragraph("Why this number", h2))
            story += [Paragraph(esc(s), body) for s in expl["sentences"]]
        bench = r.get("peer_benchmark") or {}
        if bench.get("sentences"):
            story.append(Paragraph("Against similar sites", h2))
            story.append(Paragraph(esc(bench["sentences"][0]), body))
        s = prep.get("sst")
        if s and s.get("share_with_lower_rate") is not None:
            story.append(Paragraph("OSHA Site-Specific Targeting position", h2))
            story.append(Paragraph(
                f"CY {esc(s.get('year'))} DART rate higher than {round(100 * s['share_with_lower_rate'])}% of "
                f"{esc((s.get('group') or '').lower())} filers in the comparison. {esc(s['statement'])}", body))
        elif s:
            story.append(Paragraph("OSHA Site-Specific Targeting position", h2))
            story.append(Paragraph(esc(s.get("scope_note") or ""), small))

        story.append(Paragraph("Filed with OSHA", h2))
        rows = [["Year", "Employees", "Recordable", "DART", "Case rate", "DART rate", "Industry median"]]
        for h in reversed(r.get("history") or []):
            rows.append([str(h["year"]), _r(h.get("employees"), 0), _r(h.get("n_recordable"), 0),
                         _r(h.get("n_dart"), 0), _r(h.get("tcr")), _r(h.get("dart_rate")),
                         _r(h.get("naics4_tcr_median"))])
        t = Table(rows, hAlign="LEFT")
        t.setStyle(TableStyle([("FONTSIZE", (0, 0), (-1, -1), 8.5), ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                               ("LINEBELOW", (0, 0), (-1, 0), 0.6, colors.black), ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
                               ("TOPPADDING", (0, 0), (-1, -1), 1.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5)]))
        story.append(t)
        story.append(Paragraph("Read before relying on this", h2))
        for c in r.get("caveats") or []:
            story.append(Paragraph("&bull; " + esc(c), small))
        story.append(Paragraph("Topics are drawn from public filings only and are prompts for a conversation, not "
                               "findings about the employer. Independent analysis of public OSHA and Department of "
                               "Labor data; not affiliated with, endorsed by, or produced on behalf of OSHA or the U.S. "
                               "Department of Labor. Not legal advice. Do not republish scores about named "
                               "establishments without legal review.", small))
    return story, warnings


def _build(story: list[Any], *, footer_text: str, title: str, compress: bool) -> bytes:
    import io

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.units import inch
    from reportlab.platypus import SimpleDocTemplate

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 7)
        canvas.drawString(0.75 * inch, 0.5 * inch, "nextrecordable renewal preparation: public data, reported cases only.")
        if footer_text:
            canvas.setFillColor(colors.HexColor("#8a1f11"))
            canvas.drawString(0.75 * inch, 0.36 * inch, footer_text)
        canvas.restoreState()

    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=letter, leftMargin=0.75 * inch, rightMargin=0.75 * inch, topMargin=0.7 * inch,
                      bottomMargin=0.8 * inch, title=title, author="nextrecordable",
                      pageCompression=1 if compress else 0).build(story, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()


def render_pdf(prep: dict[str, Any], *, compress: bool = True) -> bytes:
    """Two-page renewal sheet: the number, why, how it compares, what to ask."""
    story, warnings = _sheet(prep, _styles())
    return _build(story, footer_text=" ".join(warnings)[:150], title="Renewal preparation", compress=compress)


def render_book_pdf(sheets: list[tuple[dict[str, Any], dict[str, Any]]], *, window_days: int,
                    warnings: list[str], n_with_date: int, n_skipped: int = 0, compress: bool = True) -> bytes:
    """Renewal sheets for every account renewing inside the window, one per page group, after a contents page.

    `sheets` pairs a book row (name, renewal_date, days_to_renewal, expected_cases_next) with its renewal prep.
    """
    from reportlab.lib import colors
    from reportlab.lib.units import inch
    from reportlab.platypus import PageBreak, Paragraph, Table, TableStyle

    st = _styles()
    story: list[Any] = [Paragraph("Renewal preparation: accounts renewing soon", st["h1"])]
    story += [Paragraph(_esc(w), st["warn"]) for w in warnings]
    if not sheets:
        story.append(Paragraph(
            f"None of the {n_with_date:,} matched accounts with a renewal date renews in the next {window_days} days. "
            "Add a renewal_date column (x-date or expiration date also work) or widen the window.", st["body"]))
    else:
        story.append(Paragraph(
            f"{len(sheets):,} of the {n_with_date:,} matched accounts with a renewal date renew in the next "
            f"{window_days} days. Soonest first; each account's sheet follows on its own page.", st["body"]))
        rows = [["", "Account", "Renews", "Days", "Expected cases", "Topics"]]
        for i, (row, prep) in enumerate(sheets, start=1):
            rows.append([str(i), Paragraph(_esc(row.get("establishment_name") or row.get("input_name") or ""),
                                           st["small"]),
                         _esc(row.get("renewal_date") or ""), _r(row.get("days_to_renewal"), 0),
                         _r(row.get("expected_cases_next")), str(len(prep.get("topics") or []))])
        t = Table(rows, colWidths=[0.3 * inch, 3.0 * inch, 0.9 * inch, 0.5 * inch, 1.0 * inch, 0.6 * inch],
                  hAlign="LEFT", repeatRows=1)
        t.setStyle(TableStyle([("FONTSIZE", (0, 0), (-1, -1), 8.5), ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                               ("LINEBELOW", (0, 0), (-1, 0), 0.6, colors.black), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                               ("ALIGN", (2, 0), (-1, -1), "RIGHT")]))
        story.append(t)
    if n_skipped:
        story.append(Paragraph(
            f"{n_skipped:,} more account{'s' if n_skipped != 1 else ''} renew inside the window but are past the "
            f"{len(sheets):,}-sheet limit for one file; upload them separately or narrow the window.", st["small"]))
    for _, prep in sheets:
        story.append(PageBreak())
        story += _sheet(prep, st)[0]
    return _build(story, footer_text=" ".join(warnings)[:150], title="Renewal preparation: renewing soon",
                  compress=compress)
