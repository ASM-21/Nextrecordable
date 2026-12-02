"""Broker-facing documents rendered from the results files, so their numbers cannot drift.

    docs/broker/ONE-PAGER.md     what a score is, what it is good for, how well it works, its limits
    docs/broker/one-pager.pdf    the same page as a leave-behind
    docs/broker/VALIDATION.md    the evidence a buyer's analyst asks for

`nextrecordable broker-docs` rewrites all three from reports/metrics.json,
reports/falsification.json and, once `nextrecordable validate` has run,
reports/validation.json. tests/test_broker_docs.py checks the committed files
match what the committed results produce.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

INDEPENDENCE = ("An independent project. Not affiliated with, endorsed by, or produced on behalf of OSHA "
                "or the U.S. Department of Labor. Not legal, insurance or underwriting advice.")


def _pct(x: float | None, d: int = 1) -> str:
    return "n/a" if x is None else f"{100 * x:.{d}f}%"


def _n(x: float | None, d: int = 3) -> str:
    return "n/a" if x is None else f"{x:.{d}f}"


def _int(x: float | None) -> str:
    return "n/a" if x is None else f"{int(x):,}"


def load_results(reports_dir: Path) -> tuple[dict, dict, dict | None]:
    reports_dir = Path(reports_dir)
    metrics = json.loads((reports_dir / "metrics.json").read_text())
    falsification = json.loads((reports_dir / "falsification.json").read_text())
    vpath = reports_dir / "validation.json"
    validation = json.loads(vpath.read_text()) if vpath.exists() else None
    return metrics, falsification, validation


def headline(metrics: dict, falsification: dict) -> dict[str, Any]:
    """Every number the one-pager quotes, in one place."""
    m = metrics["metrics"]
    tb, tr = m["test_binary"], m["test_rate"]
    served = metrics.get("rate_served") or m.get("rate_served")
    served_key = "credibility" if served == "credibility" else "model"
    unseen = m.get("test_binary_unseen_establishments") or {}
    other = [y for y in falsification.get("other_years", []) if y["test_year"] != metrics["split"]["test_year"]]
    sst = metrics.get("sst") or {}
    return {
        "split": metrics["split"],
        "rate_served": served,
        "notice": (metrics.get("data_provenance") or {}).get("notice"),
        "auc": tb["auc"], "baseline_auc": tb["baseline_auc"],
        "unseen_auc": unseen.get("auc"), "unseen_baseline_auc": unseen.get("baseline_auc"),
        "ece": m.get("test_ece"), "brier": tb["brier"], "brier_reference": tb["brier_reference"],
        "capture_any": tb["capture_cases_top10"], "capture_any_baseline": tb["baseline_capture_cases_top10"],
        "capture_expected": tr[served_key]["capture_cases_top10"],
        "capture_largest": tr["largest_sites_capture_cases_top10"],
        "capture_industry": tr["industry"]["capture_cases_top10"],
        "pred_over_actual": tr[served_key]["predicted_over_actual_cases"],
        "skill_vs_credibility": tr["deviance_skill_vs_credibility"],
        "skill_vs_industry": tr["deviance_skill_vs_industry"],
        "n_test": tb["n"],
        "other_years": other,
        "filers_selection_year": sst.get("filed_selection_year"),
        "selection_year": sst.get("selection_year"),
    }


# ------------------------------------------------------------------ one-pager

def one_pager_sections(h: dict[str, Any]) -> list[tuple[str, list[str]]]:
    """(heading, paragraphs) pairs shared by the Markdown and PDF versions. Plain text, no markup."""
    s = h["split"]
    test, nxt = s["test_year"], s["test_year"] + 1
    served = ("the experience-rated estimate, because the boosted model did not beat it on the holdout year"
              if h["rate_served"] == "credibility" else "the boosted model, which beat experience rating on the holdout year")
    other = "; ".join(f"{y['test_year']}: AUC {_n(y['auc'])} vs {_n(y['baseline_auc'])}" for y in h["other_years"])
    over = h["pred_over_actual"]
    level = (f"Expected cases ran {_pct(over - 1, 0)} above realized cases in {nxt}, "
             "so use the rate to rank and compare sites, not as a loss pick."
             if over is not None and over > 1.02 else
             f"Expected cases ran {_pct(1 - over, 0)} below realized cases in {nxt}; use the rate to rank and compare "
             "sites, not as a loss pick." if over is not None and over < 0.98 else
             "Expected and realized case totals agreed within 2%.")
    filers = (f"{_int(h['filers_selection_year'])} establishments filed for {h['selection_year']} in the current files"
              if h.get("filers_selection_year") else "hundreds of thousands of establishments file each year")
    return [
        ("What it is", [
            "For any U.S. establishment that files OSHA's Form 300A injury summary, nextrecordable gives its "
            "expected recordable case rate next year, where that rate sits among industry peers, the injury history "
            "it filed, and its OSHA inspections, citations and penalties. One page per site, or one spreadsheet for a "
            f"whole book of business. Built only on public OSHA and Department of Labor data ({filers}).",
        ]),
        ("Where a broker uses it", [
            "Prospecting: find accounts in a territory whose filed record is better or worse than their peers.",
            "Renewal prep: see where a client sits against its industry before the underwriter does.",
            "Loss control: rank a book to decide which sites get a visit first.",
            "Manufacturing clients: show where a plant sits against OSHA's Site-Specific Targeting criteria "
            "(position only; the report never predicts an inspection).",
        ]),
        ("How the estimate is built", [
            "Start from the site's own last two years of recordable cases and hours, blended with its NAICS industry "
            "rate; the more hours a site works, the more its own record counts (the credibility idea behind an "
            "experience mod, applied to OSHA counts).",
            "A boosted model may correct that starting point, but only if it beats it on a year it never saw. "
            f"Today the served rate is {served}.",
            "A separate calibrated model gives the chance of at least one recordable case next year.",
        ]),
        (f"How well it works (trained through {s['train_through']}, tested on {test} filings predicting {nxt})", [
            f"Rank a book by expected cases and the top 10% of sites held {_pct(h['capture_expected'])} of the next "
            f"year's recordable cases, against {_pct(h['capture_largest'])} for ranking by size alone and "
            f"{_pct(h['capture_industry'])} for the industry rate.",
            f"Chance of any case: AUC {_n(h['auc'])} against {_n(h['baseline_auc'])} for a size and industry model; "
            f"{_n(h['unseen_auc'])} on establishments never seen in training. Calibration error "
            f"{_n(h['ece'])} on the holdout year." + (f" Another test year, {other}." if other else ""),
            f"Scored on {_int(h['n_test'])} establishments. Every number here is recomputed from published "
            "results files, and the attempts to break them are published with the method.",
        ]),
        ("Limits a buyer should know", [
            "It predicts OSHA-recordable cases, not workers' compensation claims, costs or severity, and it does not "
            "replace loss runs or an experience mod.",
            "Employers' logs undercount injuries (published estimates of the share missed run from about 30 to 70 "
            "percent), so a low rate can mean careful work or careless recording.",
            "Coverage is OSHA's filing rule: mostly establishments with 20 or more employees in designated industries "
            "and 250 or more elsewhere. Most small accounts are not in the data.",
            "Sites are matched across years by name and address, so a rename can split one site's history.",
            level,
        ]),
    ]


def render_one_pager_md(metrics: dict, falsification: dict) -> str:
    h = headline(metrics, falsification)
    lines = ["# nextrecordable for workers' comp brokers", ""]
    lines += [f"> **{h['notice']}** Results below will be rerun on osha.gov's own files.", ""] if h["notice"] else []
    for heading, paras in one_pager_sections(h):
        lines += [f"## {heading}", ""]
        bullet = heading.startswith("Where") or heading.startswith("Limits")
        lines += [(f"- {p}" if bullet else p) + ("" if bullet else "\n") for p in paras]
        lines.append("")
    lines += ["---", "", INDEPENDENCE + " Do not republish scores about named establishments without legal review.", "",
              "Generated by `nextrecordable broker-docs` from `reports/metrics.json` and `reports/falsification.json`. "
              "Evidence in detail: [VALIDATION.md](VALIDATION.md). A sample report on a fictional site: "
              "[sample-report.pdf](sample-report.pdf).", ""]
    return "\n".join(_squash(lines))


def _squash(lines: list[str]) -> list[str]:
    out: list[str] = []
    for line in lines:
        for part in line.split("\n"):
            if part == "" and out and out[-1] == "":
                continue
            out.append(part)
    return out


def render_one_pager_pdf(metrics: dict, falsification: dict) -> bytes:
    """The one-pager as a letter-size PDF. Requires reportlab."""
    import io

    from reportlab import rl_config
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    rl_config.invariant = 1  # same input, same bytes
    h = headline(metrics, falsification)

    def esc(t: str) -> str:
        return t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    ss = getSampleStyleSheet()
    body = ParagraphStyle("b", parent=ss["BodyText"], fontSize=8.9, leading=11.4, spaceAfter=2.5)
    bullet = ParagraphStyle("li", parent=body, leftIndent=10, bulletIndent=0, spaceAfter=1.5)
    h1 = ParagraphStyle("h1", parent=ss["Heading1"], fontSize=15, spaceAfter=1, textColor=colors.HexColor("#14213d"))
    sub = ParagraphStyle("sub", parent=body, textColor=colors.HexColor("#555555"), spaceAfter=4)
    h2 = ParagraphStyle("h2", parent=ss["Heading2"], fontSize=10.2, spaceBefore=4, spaceAfter=2,
                        textColor=colors.HexColor("#14213d"))
    warn = ParagraphStyle("w", parent=body, fontName="Helvetica-Bold", textColor=colors.HexColor("#8a1f11"),
                          borderColor=colors.HexColor("#8a1f11"), borderWidth=0.7, borderPadding=4,
                          spaceBefore=2, spaceAfter=7)
    small = ParagraphStyle("s", parent=body, fontSize=7, leading=8.6, textColor=colors.HexColor("#555555"))
    story: list[Any] = [Paragraph("nextrecordable for workers' comp brokers", h1),
                        Paragraph("Forward-looking injury risk for any establishment that files OSHA injury logs.", sub)]
    if h["notice"]:
        story.append(Paragraph(esc(h["notice"]) + " Results will be rerun on osha.gov's own files.", warn))
    big = ParagraphStyle("big", parent=body, fontSize=19, leading=22, fontName="Helvetica-Bold",
                         textColor=colors.HexColor("#14213d"), spaceAfter=0)
    cap = ParagraphStyle("cap", parent=body, fontSize=7.6, leading=9.2, textColor=colors.HexColor("#444444"))
    test = h["split"]["test_year"]
    tiles = [
        (_pct(h["capture_expected"]), f"of {test + 1} recordable cases in the top 10% of sites by expected cases "
                                      f"({_pct(h['capture_largest'])} ranking by size alone)"),
        (_n(h["auc"]), f"AUC, chance of any case next year ({_n(h['baseline_auc'])} for a size and industry model)"),
        (_int(h["filers_selection_year"]) if h.get("filers_selection_year") else _int(h["n_test"]),
         f"establishments filed for {h['selection_year']}, each with history, peer rank and OSHA enforcement"
         if h.get("filers_selection_year") else "establishments scored on the holdout year"),
    ]
    grid = Table([[[Paragraph(esc(v), big), Paragraph(esc(c), cap)] for v, c in tiles]],
                 colWidths=[2.36 * inch] * 3, hAlign="LEFT")
    grid.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                              ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f1f3f7")),
                              ("LINEAFTER", (0, 0), (1, 0), 2, colors.white),
                              ("LEFTPADDING", (0, 0), (-1, -1), 7), ("TOPPADDING", (0, 0), (-1, -1), 5),
                              ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
    story += [grid, Spacer(1, 2)]
    for heading, paras in one_pager_sections(h):
        story.append(Paragraph(esc(heading), h2))
        is_list = heading.startswith("Where") or heading.startswith("Limits")
        for p in paras:
            story.append(Paragraph(esc(p), bullet, bulletText="•") if is_list else Paragraph(esc(p), body))
    story += [Spacer(1, 5), Paragraph(esc(INDEPENDENCE + " Do not republish scores about named establishments "
                                          "without legal review."), small)]
    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=letter, leftMargin=0.7 * inch, rightMargin=0.7 * inch, topMargin=0.55 * inch,
                      bottomMargin=0.5 * inch, title="nextrecordable for workers' comp brokers",
                      author="nextrecordable").build(story)
    return buf.getvalue()


# ----------------------------------------------------------------- validation

def render_validation_md(metrics: dict, falsification: dict, validation: dict | None) -> str:
    h = headline(metrics, falsification)
    m = metrics["metrics"]
    s = h["split"]
    test, nxt = s["test_year"], s["test_year"] + 1
    tr = m["test_rate"]
    out: list[str] = ["# Validation evidence for buyers", ""]
    if h["notice"]:
        out += [f"> **{h['notice']}**", ""]
    out += [
        f"Everything here is measured on a holdout year: models trained on filings through {s['train_through']}, "
        f"early-stopped and calibrated on {s['val_year']}, then scored on {test} filings and judged on what those "
        f"establishments filed for {nxt}. Nothing from {test} or {nxt} touched training. Generated by "
        "`nextrecordable broker-docs`; every number comes from `reports/*.json`.",
        "",
        "## 1. Ranking a book: who holds next year's cases",
        "",
        "| rank the holdout year's establishments by | share of next year's recordable cases in the top 10% |",
        "|---|---|",
        f"| expected cases (served rate x hours) | {_pct(h['capture_expected'])} |",
        f"| hours worked (largest sites first) | {_pct(h['capture_largest'])} |",
        f"| industry rate x hours | {_pct(h['capture_industry'])} |",
        f"| chance of any case (binary model) | {_pct(h['capture_any'])} |",
        f"| chance of any case, size + NAICS model | {_pct(h['capture_any_baseline'])} |",
        "",
        "Expected cases is the ranking to use for a book: it combines size and rate. The chance of any case is "
        "mostly a function of headcount and is reported for completeness.",
        "",
    ]
    hv = (validation or {}).get("holdout")
    if hv:
        out += ["Full gains table, ranking by expected cases:", "",
                "| tenth of the book | sites | share of cases | cumulative | share of DART cases |", "|---|---|---|---|---|"]
        for g in hv["gains_by_expected_cases"]:
            out.append(f"| {g['group']} | {_int(g['n'])} | {_pct(g['share_of_cases'])} | "
                       f"{_pct(g['cumulative_share_of_cases'])} | {_pct(g['share_of_dart_cases'])} |")
        out.append("")
    else:
        out += ["A full gains table (every tenth of the book) is written by `nextrecordable validate` and appears "
                "here after the next run.", ""]

    out += ["## 2. Is the chance of a case calibrated?", "",
            f"Calibrator fitted on {s['val_year']}, checked on {test}. Expected calibration error "
            f"{_n(h['ece'])}; Brier score {_n(h['brier'])} against {_n(h['brier_reference'])} for always predicting "
            "the base rate.", "",
            "| tenth by predicted chance | sites | predicted | observed |", "|---|---|---|---|"]
    for b in m.get("test_calibration", []):
        out.append(f"| {b['bin']} | {_int(b['n'])} | {_pct(b['mean_predicted'])} | {_pct(b['observed_rate'])} |")
    out.append("")
    if hv:
        for title, key in (("By size", "segments_by_size"), ("By sector", "segments_by_sector")):
            out += [f"{title}:", "", "| segment | sites | predicted chance | observed | expected / realized cases |",
                    "|---|---|---|---|---|"]
            for r in hv[key]:
                out.append(f"| {r['segment']} | {_int(r['n'])} | {_pct(r.get('mean_predicted_any_case'))} | "
                           f"{_pct(r.get('observed_any_case'))} | {_n(r.get('expected_over_realized_cases'), 2)} |")
            out.append("")
    else:
        out += ["Calibration by size band and by sector is written by `nextrecordable validate` and appears here "
                "after the next run.", ""]

    served = "credibility" if h["rate_served"] == "credibility" else "model"
    out += ["## 3. The expected rate: better than the industry rate, not better than experience rating", "",
            "| on the holdout year | boosted model | experience-rated (credibility) | industry rate |",
            "|---|---|---|---|",
            f"| Poisson deviance, lower is better | {_n(tr['model']['poisson_deviance'])} | "
            f"{_n(tr['credibility']['poisson_deviance'])} | {_n(tr['industry']['poisson_deviance'])} |",
            f"| rank correlation with realized rate | {_n(tr['model']['spearman_vs_realized_tcr'])} | "
            f"{_n(tr['credibility']['spearman_vs_realized_tcr'])} | {_n(tr['industry']['spearman_vs_realized_tcr'])} |",
            f"| expected / realized cases | {_n(tr['model']['predicted_over_actual_cases'], 2)} | "
            f"{_n(tr['credibility']['predicted_over_actual_cases'], 2)} | "
            f"{_n(tr['industry']['predicted_over_actual_cases'], 2)} |",
            "",
            f"Served today: the {'experience-rated estimate' if served == 'credibility' else 'boosted model'}. "
            f"The boosted model's deviance skill against experience rating was {_pct(h['skill_vs_credibility'])}, so "
            "it is not served; the rule is automatic and re-decided on every retrain. Against the industry rate the "
            f"gain is large ({_pct(h['skill_vs_industry'])} for the boosted model, more for experience rating). The "
            "honest pitch is plain actuarial math, applied consistently to every filer, with the data assembled and "
            "cleaned.",
            ""]
    over = tr[served]["predicted_over_actual_cases"]
    out += [f"Level: the served estimate's expected cases were {_n(over, 2)} times realized cases on {nxt}'s hours. "
            "An estimate built from past years carries the old level forward when rates drift; the check below "
            "measures whether a correction fitted on the validation year helps.", ""]
    lc = (validation or {}).get("rate_level_check")
    if lc and lc.get("validation_factor") is not None:
        verdict = ("would help" if lc.get("scaling_helps") else "would not help")
        out += [f"One scale factor fitted on {s['val_year']} ({_n(lc['validation_factor'], 3)}) {verdict} on the holdout "
                f"year: deviance {_n(lc['holdout_deviance'])} unscaled, {_n(lc.get('holdout_deviance_scaled'))} scaled; "
                f"expected / realized {_n(lc['holdout_expected_over_realized'], 2)} unscaled, "
                f"{_n(lc.get('holdout_expected_over_realized_scaled'), 2)} scaled.", ""]
        if hv:
            out += ["| tenth by expected rate, lowest first | sites | expected rate | realized rate | expected / realized |",
                    "|---|---|---|---|---|"]
            for r in hv["rate_level_by_decile"]:
                out.append(f"| {r['group']} | {_int(r['n'])} | {_n(r['expected_tcr'], 2)} | {_n(r['realized_tcr'], 2)} | "
                           f"{_n(r['expected_over_realized'], 2)} |")
            out.append("")
    else:
        out += ["Whether one scale factor fitted on the validation year fixes the level on the holdout year is "
                "measured by `nextrecordable validate`, and reported here after the next run. Until then, use the rate "
                "to rank and compare, not as a loss pick.", ""]

    unseen = m.get("test_binary_unseen_establishments") or {}
    bands = [b for b in falsification["size_bands"]["bands"]
             if b.get("model") is not None and b.get("size_naics_baseline") is not None]
    wins = sum(b["model"] > b["size_naics_baseline"] for b in bands)
    size_answer = (f"{'No' if wins == len(bands) else 'Partly'}: the binary model beats a size + NAICS model in "
                   f"{wins} of {len(bands)} employee-count bands (`reports/falsification.json`).")
    out += ["## 4. Checks that tried to break it", "",
            "| question | answer |", "|---|---|",
            f"| Is it just size? | {size_answer} |",
            f"| Is it recognizing sites it trained on? | Mostly no: AUC {_n(unseen.get('auc'))} on "
            f"{_int(unseen.get('n'))} establishments never seen in training. |"]
    for y in h["other_years"]:
        out.append(f"| Is {test} a lucky year? | No: with {y['test_year']} as the test year, AUC {_n(y['auc'])} vs "
                   f"{_n(y['baseline_auc'])}; rate skill vs experience rating {_pct(y['rate_skill_vs_credibility'])}. |")
    out += ["| Leakage across years? | Lags and outcomes only across adjacent calendar years; enforcement features "
            "use inspections opened before the outcome year; pinned by tests. |", "",
            "Details: `FINDINGS.md`, `reports/METRICS.md`.", "",
            "## 5. What this evidence does not cover", "",
            "- Workers' compensation claims, costs and severity. The target is OSHA-recordable cases as filed.",
            "- Establishments that do not file with OSHA's Injury Tracking Application (most under 20 employees).",
            "- Whether an employer records carefully. Logs undercount injuries, and a low rate can reflect either.",
            "- Performance on a broker's own book. Run `POST /score-batch` on a past year's book and compare with "
            "the loss runs that followed; that is the test that matters for a buyer.", "",
            INDEPENDENCE, ""]
    return "\n".join(out)


# --------------------------------------------------------------------- sample

def sample_report(sample: dict, metrics: dict) -> dict[str, Any]:
    """The fictional site in docs/broker/sample-report.json, with the current run's model results and caveats."""
    from .report import STANDARD_CAVEATS

    if not sample.get("sample_notice"):
        raise ValueError("the sample report must carry a sample_notice")
    m = metrics["metrics"]
    return {
        **sample,
        "data_notice": None,
        "model_metadata": {
            **metrics["split"],
            "test_auc": m["test_binary"]["auc"],
            "test_capture_cases_top10": m["test_binary"]["capture_cases_top10"],
            "test_rate_deviance_skill_vs_credibility": m["test_rate"]["deviance_skill_vs_credibility"],
        },
        "caveats": STANDARD_CAVEATS,
    }


def write_all(reports_dir: Path, docs_dir: Path) -> list[Path]:
    from reportlab import rl_config

    from .report import render_pdf

    metrics, falsification, validation = load_results(reports_dir)
    docs_dir = Path(docs_dir)
    docs_dir.mkdir(parents=True, exist_ok=True)
    paths = [docs_dir / "ONE-PAGER.md", docs_dir / "VALIDATION.md", docs_dir / "one-pager.pdf",
             docs_dir / "sample-report.pdf"]
    paths[0].write_text(render_one_pager_md(metrics, falsification))
    paths[1].write_text(render_validation_md(metrics, falsification, validation))
    paths[2].write_bytes(render_one_pager_pdf(metrics, falsification))
    rl_config.invariant = 1
    sample = json.loads((docs_dir / "sample-report.json").read_text())
    paths[3].write_bytes(render_pdf(sample_report(sample, metrics)))
    return paths
