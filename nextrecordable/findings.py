"""FINDINGS.md and the README's status line and results, rendered from the results files.

`nextrecordable findings` rewrites them from reports/metrics.json,
reports/falsification.json, reports/link_audit.json and, after a switch to
official files, reports/official_vs_copy.json. The verdicts ("survived every
check", "is it just size? No.") are computed from the same numbers, so a
rerun on new data cannot leave a sentence claiming something the numbers no
longer show. tests/test_findings.py checks the committed files match.

Judgment that numbers cannot make stays as fixed text: the list of data
problems found on the way and what could not be verified.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path
from typing import Any

MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September",
          "October", "November", "December")
STATUS_PREFIX = "> **Status ("
RESULTS_HEADING = "## Results on real data"


# ---------------------------------------------------------------- formatting

def _f3(x: float) -> str:
    return f"{x:.3f}"


def _pct(x: float) -> str:
    return f"{100 * x:.1f}%"


def _int(x: float) -> str:
    return f"{int(x):,}"


def _join(items: list[str]) -> str:
    if len(items) <= 2:
        return " and ".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def _month_year(iso: str) -> str:
    d = dt.date.fromisoformat(iso[:10])
    return f"{MONTHS[d.month - 1]} {d.year}"


def _long_date(iso: str) -> str:
    d = dt.date.fromisoformat(iso[:10])
    return f"{MONTHS[d.month - 1]} {d.day}, {d.year}"


def _share_words(x: float) -> str:
    for target, words in ((1 / 4, "A quarter"), (1 / 3, "A third"), (1 / 2, "Half"), (2 / 3, "Two thirds"),
                          (3 / 4, "Three quarters")):
        if abs(x - target) < 0.04:
            return words
    return "Most" if x > 0.5 else "A minority"


# ---------------------------------------------------------------- inputs

def load(reports_dir: Path) -> dict[str, Any]:
    reports_dir = Path(reports_dir)

    def read(name: str) -> dict | None:
        p = reports_dir / name
        return json.loads(p.read_text()) if p.exists() else None

    return {"metrics": read("metrics.json"), "falsification": read("falsification.json"),
            "link_audit": read("link_audit.json"), "official_vs_copy": read("official_vs_copy.json")}


def facts(r: dict[str, Any]) -> dict[str, Any]:
    """Every number and verdict the documents use, in one place."""
    m, f = r["metrics"], r["falsification"]
    mm, tb, tr = m["metrics"], m["metrics"]["test_binary"], m["metrics"]["test_rate"]
    prov = m.get("data_provenance") or {}
    ita_years = sorted(int(k.rsplit("_", 1)[1]) for k in m.get("raw_rows_by_table", {})
                       if re.fullmatch(r"ita_summary_\d{4}", k))
    dol = [x for x in prov.get("files", []) if str(x.get("file", "")).startswith("dol/")]
    dol_snap = next((x["snapshot"] for x in dol if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(x.get("snapshot")))), None)
    served = m.get("rate_served") or mm.get("rate_served")
    bands = f["size_bands"]["bands"]
    ident = f["identity"]
    test_year = m["split"]["test_year"]
    years = sorted(f.get("other_years", []), key=lambda y: y["test_year"])
    if not any(y["test_year"] == test_year for y in years):
        years.append({"test_year": test_year, "train_through": m["split"]["train_through"],
                      "val_year": m["split"]["val_year"], "auc": tb["auc"], "baseline_auc": tb["baseline_auc"],
                      "rate_skill_vs_credibility": tr["deviance_skill_vs_credibility"]})
        years.sort(key=lambda y: y["test_year"])
    unseen = ident["unseen_by_key_and_id"]
    checks = {
        "every size band": all(b["model"] > b["size_naics_baseline"] for b in bands),
        "establishments never seen in training": unseen["model"] > unseen["size_naics_baseline"],
        "every test year": all(y["auc"] > y["baseline_auc"] for y in years),
    }
    return {
        "m": m, "f": f, "mm": mm, "tb": tb, "tr": tr,
        "kind": prov.get("kind"), "official": prov.get("kind") == "official",
        "ita_years": ita_years, "dol_snapshot": dol_snap,
        "generated": m.get("generated_at", dt.date.today().isoformat()),
        "served": served, "bands": bands, "ident": ident, "unseen": unseen,
        "years": years, "checks": checks, "all_checks": all(checks.values()),
    }


def _year_range(years: list[int]) -> str:
    return f"{years[0]} to {years[-1]}" if years else "the loaded years"


def _rate_by_year(x: dict[str, Any]) -> str:
    """'ties the credibility estimate in 2021 and loses in 2022'."""
    groups: dict[str, list[str]] = {"ties": [], "loses": [], "beats": []}
    for y in x["years"]:
        s = y.get("rate_skill_vs_credibility")
        if s is None:
            continue
        key = "ties" if abs(s) < 0.0005 else ("beats" if s > 0 else "loses")
        groups[key].append(str(y["test_year"]))
    parts, first = [], True
    for verb in ("ties", "beats", "loses"):
        if not groups[verb]:
            continue
        parts.append(f"{verb} the credibility estimate in {_join(groups[verb])}" if first
                     else f"{verb} in {_join(groups[verb])}")
        first = False
    return _join(parts)


# ---------------------------------------------------------------- FINDINGS.md

def _provenance_paragraph(x: dict[str, Any], ovc: dict | None) -> str:
    years = _year_range(x["ita_years"])
    dol = f" and DOL enforcement records through {_long_date(x['dol_snapshot'])}" if x["dol_snapshot"] else ""
    head = f"{_month_year(x['generated'])}. ITA Form 300A summaries for calendar years {years}{dol}."
    if x["official"]:
        text = (f"{head} All input files are official downloads from osha.gov and data.dol.gov, declared in "
                "`data/raw/SOURCES.json`, so no output carries a data notice.")
        if ovc and ovc.get("years"):
            same = [y for y, c in sorted(ovc["years"].items()) if c["official"]["rows"] == c["copy"]["rows"]]
            diff = [(y, c) for y, c in sorted(ovc["years"].items()) if c["official"]["rows"] != c["copy"]["rows"]]
            bits = []
            if same:
                bits.append(f"the official files have the same row counts as the third-party copies used before "
                            f"for {_join(same)}")
            for y, c in diff:
                bits.append(f"{y} has {_int(c['official']['rows'])} rows against {_int(c['copy']['rows'])} "
                            "in the copy")
            text += f" Compared in `reports/official_vs_copy.json`: {'; '.join(bits)}."
        return text
    if x["kind"] == "third_party_copy":
        return (f"{head} **The ITA files are third-party copies of OSHA's published CSVs, not downloads from "
                "osha.gov** (see `DATA-GAPS.md`); every output says so until official files replace them.")
    return (f"{head} **Some input files are not declared as official downloads** (see `DATA-GAPS.md`); "
            "every output says so.")


def render_findings(r: dict[str, Any]) -> str:
    x = facts(r)
    m, f, tb, tr, mm = x["m"], x["f"], x["tb"], x["tr"], x["mm"]
    audit, ovc = r.get("link_audit"), r.get("official_vs_copy")
    out: list[str] = ["# Findings on real data", "", _provenance_paragraph(x, ovc), ""]
    out += ["Numbers here come from `reports/metrics.json`, `reports/falsification.json` and "
            "`reports/link_audit.json`, and the verdicts are computed from them: `nextrecordable findings` "
            "rewrites this page after `nextrecordable train` and `nextrecordable falsify`, and "
            "`tests/test_findings.py` fails if it was not rerun.", ""]

    # headline
    skill_c, skill_i = tr["deviance_skill_vs_credibility"], tr["deviance_skill_vs_industry"]
    ece = mm.get("test_ece")
    cal = "good" if ece is not None and ece <= 0.02 else "fair" if ece is not None and ece <= 0.05 else "poor"
    served = ("the product serves the credibility estimate" if x["served"] == "credibility"
              else "the product serves the boosted model")
    cred_better = tr["credibility"]["poisson_deviance"] < tr["model"]["poisson_deviance"]
    out += [
        "## Headline, and how far to trust it", "",
        "| claim | number | trust |", "|---|---|---|",
        f'| Binary model ranks "any recordable case next year" | AUC {_f3(tb["auc"])} vs '
        f'{_f3(tb["baseline_auc"])} for a size + NAICS model | '
        f'{"survived every check below" if x["all_checks"] else "not every check below held"} |',
        f"| Probabilities are calibrated on a year the calibrator never saw | expected calibration error "
        f"{_f3(ece)}; Brier {_f3(tb['brier'])} vs {_f3(tb['brier_reference'])} for always predicting the "
        f"base rate | {cal} |",
        f"| The boosted rate model improves on experience rating | "
        f"{'**no**' if skill_c < 0 else '**yes**'}: deviance skill {_pct(skill_c)} vs the credibility estimate "
        f"| {served} |",
        f"| The credibility estimate improves on the industry rate | deviance skill of the boosted model vs "
        f"industry {_pct(skill_i)}; the credibility estimate is "
        f"{'better still' if cred_better else 'a little behind it'} | "
        f"{'good, and it is plain actuarial math' if cred_better else 'good'} |",
        "",
    ]
    top = [name for name, _ in m.get("binary_feature_importance_top10", [])[:2]]
    exposure = {"n_recordable", "tcr", "hours_worked", "employees", "dart_rate", "n_recordable_lag1"}
    lead = ("The binary model is mostly a measure of exposure plus last year's record. That is useful for triage"
            if top and set(top) <= exposure else
            f"The binary model leans most on {_join([f'`{t}`' for t in top])}. That is useful for triage")
    out += [f"{lead} (the top 10% of establishments by predicted probability hold "
            f"{_pct(tb['capture_cases_top10'])} of next year's cases, against "
            f"{_pct(tb['baseline_capture_cases_top10'])} for the size + NAICS model), but it is not a "
            "safety-culture detector.", ""]

    # 1. size
    out += ["## Attempts to break the headline", ""]
    bands = x["bands"]
    wins = sum(b["model"] > b["size_naics_baseline"] for b in bands)
    if wins == len(bands):
        out += ["### 1. Is it just size? No.", "", "Inside every employee-count band the model beats the size + "
                "NAICS model:", ""]
    else:
        out += ["### 1. Is it just size? Partly.", "", f"The model beats the size + NAICS model in {wins} of "
                f"{len(bands)} employee-count bands:", ""]
    out += ["| employees | AUC, model | AUC, size + NAICS |", "|---|---|---|"]
    out += [f"| {b['employees']} | {_f3(b['model'])} | {_f3(b['size_naics_baseline'])} |" for b in bands]
    ov = f["size_bands"]["overall"]
    simple = {"rank by hours worked": ov["hours_worked_only"], '"had a case this year"': ov["had_case_this_year"],
              '"number of cases this year"': ov["cases_this_year"]}
    best = max(simple, key=simple.get)
    persist = ov["cases_this_year"] >= ov["size_naics_baseline"] - 0.005
    out += ["", "Simpler rules for comparison, on the whole holdout year: "
            + ", ".join(f"{k} {_f3(v)}" for k, v in simple.items())
            + f". {best[0].upper() + best[1:]} is the baseline a skeptic should quote. "
            + ('Plain persistence alone does as well as size + NAICS, so the model\'s margin is over "same as '
               'last year", not just over "big sites log cases".' if persist else
               "Plain persistence alone trails size + NAICS."), ""]

    # 2. identity
    ident, unseen = x["ident"], x["unseen"]
    seen_share = ident["key_seen"]["n"] / ident["n_test"]
    drop = tb["auc"] - unseen["model"]
    beats = unseen["model"] > unseen["size_naics_baseline"]
    renamed = ident["key_unseen_but_id_seen"]["n"]
    rare = renamed < 0.05 * ident["key_unseen"]["n"]
    out += [f"### 2. Is it recognition of establishments seen in training? {'Mostly no.' if beats and drop < 0.03 else 'Partly.'}",
            "",
            f"{_share_words(seen_share)} of holdout rows belong to establishments that also appear in training "
            "years. Scoring only establishments never seen in training or validation, by name-state-ZIP key and by "
            f"OSHA establishment_id (which catches renames and moves): n = {_int(unseen['n'])}, AUC "
            f"{_f3(unseen['model'])} vs {_f3(unseen['size_naics_baseline'])} for the size + NAICS model. "
            + (f"Only {_int(renamed)} holdout establishments had a new key but an old establishment_id, so the coarse "
               "key rarely splits one site into two." if rare else
               f"{_int(renamed)} holdout establishments had a new key but an old establishment_id, so the coarse key "
               "does split sites."), ""]

    # 3. other years
    yrs = x["years"]
    held = all(y["auc"] > y["baseline_auc"] for y in yrs)
    out += [f"### 3. Is the holdout year special? {'No.' if held else 'Possibly.'}", "",
            "The same pipeline retrained with each test year in turn (validated on the year before it):", "",
            "| test year | trained through | AUC, model | AUC, size + NAICS | rate model vs credibility |",
            "|---|---|---|---|---|"]
    for y in yrs:
        s = y.get("rate_skill_vs_credibility")
        out.append(f"| {y['test_year']} | {y['train_through']} | {_f3(y['auc'])} | {_f3(y['baseline_auc'])} | "
                   f"{'' if s is None else _pct(s)} |")
    out += ["", f"The boosted rate model {_rate_by_year(x)}"
            + (", so it is not served." if x["served"] == "credibility" else "."), ""]

    # 4. leakage
    out += ["### 4. Leakage across years", "",
            "The panel only takes lags and next-year outcomes across adjacent calendar years, enforcement features use "
            "inspections opened in years t-1 and t, and validation and test years are strictly later than training "
            "years (pinned by existing tests). The establishment check above is the leakage test that matters on real "
            f"data: restricting to never-seen establishments {'lowered AUC only' if drop < 0.03 else 'lowered AUC'} "
            f"from {_f3(tb['auc'])} to {_f3(unseen['model'])}.", ""]

    # 5. denominators
    den = f["denominators"]
    hb = den["rate_by_hours_band"]
    loses = [b["skill_vs_credibility"] < 0 for b in hb]
    extremes_worst = len(hb) > 2 and min(hb[0]["skill_vs_credibility"], hb[-1]["skill_vs_credibility"]) <= min(
        b["skill_vs_credibility"] for b in hb[1:-1]) and max(hb[0]["skill_vs_credibility"],
                                                             hb[-1]["skill_vs_credibility"]) < min(
        b["skill_vs_credibility"] for b in hb[1:-1])
    where = ("in every hours band" if all(loses) else f"in {sum(loses)} of {len(hb)} hours bands")
    verb = "loses to" if any(loses) else "never loses to"
    out += ["### 5. Tiny denominators", "",
            f"The rate model {verb} the credibility estimate {where if any(loses) else 'in any hours band'}"
            f"{', worst at the extremes' if extremes_worst and any(loses) else ''}: "
            f"{_pct(hb[0]['skill_vs_credibility'])} under 40,000 hours (about 20 full-time workers) and "
            f"{_pct(hb[-1]['skill_vs_credibility'])} above 1,000,000 hours. Sites under 20 FTE hold "
            f"{_pct(hb[0]['share_of_next_year_cases'])} of next year's cases.", ""]
    sst = m.get("sst") or {}
    top = {t["sst_group"]: t for t in den.get("sst_top_decile", [])}
    mf, nm = top.get("manufacturing"), top.get("non_manufacturing")
    p90 = den.get("cases_median_to_p90_at_50_fte", {}).get("manufacturing")
    if mf and nm and p90 is not None:
        out += [f"For the SST report this matters more than for the model. Among establishments in the top 10% of their "
                f"SST group by CY {sst.get('selection_year')} DART rate, {_pct(mf['share_two_or_fewer'])} "
                f"(manufacturing) and {_pct(nm['share_two_or_fewer'])} (non-manufacturing) got there with two or "
                f"fewer DART cases, and {_pct(mf['share_under_50_fte'])} and {_pct(nm['share_under_50_fte'])} work "
                f"under 100,000 hours a year. For a 50-FTE manufacturer, about {p90:.1f} more DART cases move it "
                "from the group median to the 90th percentile. The report states the case counts next to every rate "
                "so a reader can see this.", ""]

    # 6. data problems (fixed text, with the counts from this run)
    ex = m.get("exposure_checks") or {}
    out += ["### 6. Data problems found and fixed on the way (each now a test)", "",
            "- Line breaks inside quoted address fields stopped the CSV load.",
            "- One year file writes every number with two decimals, identifiers included, so a year's establishments "
            "never linked to the years around them.",
            '- Four timestamp spellings meant "latest amendment wins" was decided by string order.',
            f"- {_int(ex.get('exposure_rejected', 0))} establishment-years report hours that cannot be true for their "
            "headcount (one seven-person site reported 16.8 trillion hours, which alone pulled the pooled 2019 case "
            "rate for all filers from 4.0 to 0.02). They keep their counts but get no rate.",
            f"- {_int(ex.get('counts_rejected', 0))} establishment-years report impossible case counts (three filings "
            "of 1,923 cases at sites of 25 to 218 people); they get no rate and are never a training label.",
            '- DOL\'s bulk files are chunked pandas exports with "nan" and "NaT" placeholders.', ""]

    # matching
    lr = m["link_rates"]
    share, (y0, y1) = lr["panel_years"]["linked_share"], lr["panel_years_range"]
    text = f"{_pct(share)} of DOL inspections opened {y0} to {y1} link to an ITA filer. "
    if share < 0.15:
        text += ("The sanity gate warns below 15%, but most inspections are of construction sites and small "
                 "employers that never file with ITA, so a low share is expected; the gate threshold was set before "
                 "real data existed. ")
    if audit:
        population = re.sub(r"(\d{4})-(\d{4})", r"\1 to \2", audit["population"].split(" with ")[0])
        text += (f"Precision of the fuzzy links: a random sample of {audit['n']} fuzzy links from {population}, "
                 "reviewed pair by pair (name, street, city, ZIP), held "
                 f"{audit['same_establishment']} correct links out of {audit['n']}, so precision is at least "
                 f"{_pct(audit['precision_lower_bound_one_sided_95'])} (one-sided 95% bound). The reviewer was "
                 "Claude, not a second person; labels are in `reports/link_audit.json` by DOL activity number. The "
                 "closest calls were an adjacent street number in a neighboring town and a parent-company name at the "
                 "same address. ")
        if x["official"]:
            text += ("The audit was done on the build from the third-party copies and has not been repeated; the "
                     "matcher is unchanged. ")
    text += "Recall (inspections that should have linked and did not) is not measured."
    out += ["## Matching", "", text, ""]

    # churn
    churn = sst.get("filing_churn") or {}
    if churn:
        snap = sst.get("selection_year_snapshot") or ""
        ms = re.search(r"(\d{4})-(\d{2})-(\d{2})", snap)
        last = max(churn)
        early = bool(ms) and ms.group(0) < f"{int(sst.get('selection_year', last)) + 1}-12-31"
        out += ["## Missing filings are mostly churn, not non-compliance", "",
                "Among establishments with 20 or more employees outside construction, the share that filed one year "
                "and is not found under the same name, state and ZIP the next was "
                + _join([f"{_pct(v)} ({k})" for k, v in sorted(churn.items())]) + "."
                + (f" The {last} figure includes the early snapshot." if early else "")
                + " The SST report therefore never calls an establishment a non-responder; it says no filing was "
                "found and gives this background rate.", ""]

    # could not verify
    out += ["## What I could not verify", ""]
    if not x["official"]:
        out.append("- The ITA copies against OSHA's own files (osha.gov refused this machine).")
    elif audit:
        out.append("- Whether the fuzzy-link precision above holds unchanged on the official files.")
    out += ['- Whether OSHA reads "twice the private sector national average" as a DART rate or a total case rate. '
            "The product states its reading (DART, BLS 2022 private industry 1.7, so 3.4) as its own.",
            "- The BLS figure itself was read from BLS state releases that reproduce the national table, not from the "
            "national release.",
            "- Whether a successor SST directive has been issued; none was found by search on 2026-11-16."]
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- README

def render_status_line(r: dict[str, Any]) -> str:
    x = facts(r)
    dol = (f" and DOL enforcement records through {_month_year(x['dol_snapshot'])}" if x["dol_snapshot"] else "")
    head = (f"{STATUS_PREFIX}{_month_year(x['generated'])}).** Trained and evaluated on real data: ITA Form 300A "
            f"summaries for {_year_range(x['ita_years'])}{dol}.")
    if x["official"]:
        body = (" All of them are official downloads from osha.gov and data.dol.gov, declared in "
                "`data/raw/SOURCES.json`.")
    elif x["kind"] == "third_party_copy":
        body = (" The ITA files used are **third-party copies** of OSHA's published CSVs, because osha.gov was "
                "unreachable from the build machine; every output says so until `DATA-GAPS.md` is followed.")
    else:
        body = " Some input files are not declared as official downloads; every output says so."
    return head + body + " Results: `reports/METRICS.md`; attempts to break them: `FINDINGS.md`."


def render_results_section(r: dict[str, Any]) -> str:
    x = facts(r)
    m, tb, tr, mm, unseen = x["m"], x["tb"], x["tr"], x["mm"], x["unseen"]
    sp = m["split"]
    skill_c = tr["deviance_skill_vs_credibility"]
    note = " (so it is not served)" if x["served"] == "credibility" else " (served)"
    held = [k for k, v in x["checks"].items() if v]
    failed = [k for k, v in x["checks"].items() if not v]
    survived = "What survived: the binary model's edge holds " + (
        _join([("inside " if k == "every size band" else "for " if k.startswith("establishments") else "on ") + k
               for k in held]) if held else "in none of the checks") + "."
    if failed:
        survived += " It did not hold " + _join(failed) + "."
    survived += (" What did not: the boosted rate model, which loses to plain experience rating." if skill_c < 0
                 else " The boosted rate model also beats plain experience rating.")
    lr = m["link_rates"]
    y0, y1 = lr["panel_years_range"]
    lines = [
        RESULTS_HEADING, "",
        f"Holdout year {sp['test_year']} (predicting {sp['test_year'] + 1}), trained through {sp['train_through']}. "
        "Full tables in `reports/METRICS.md`; checks in `FINDINGS.md`.", "",
        "| | model | baseline |", "|---|---|---|",
        f"| AUC, any recordable case next year | {_f3(tb['auc'])} | {_f3(tb['baseline_auc'])} (size + NAICS) |",
        f"| AUC, establishments never seen in training | {_f3(unseen['model'])} | "
        f"{_f3(unseen['size_naics_baseline'])} |",
        f"| Brier score | {_f3(tb['brier'])} | {_f3(tb['brier_reference'])} (always predict the base rate) |",
        f"| expected calibration error, holdout year | {_f3(mm['test_ece'])} | |",
        f"| next year's cases in the top 10% | {_pct(tb['capture_cases_top10'])} | "
        f"{_pct(tb['baseline_capture_cases_top10'])} |",
        f"| boosted rate model, deviance skill vs experience rating | {_pct(skill_c)}{note} | |",
        "",
        f"{survived} Matching links {_pct(lr['panel_years']['linked_share'])} of DOL inspections opened {y0} to {y1} "
        "to an ITA filer; most inspections are of sites that never file.",
    ]
    return "\n".join(lines) + "\n"


def render_readme(readme: str, r: dict[str, Any]) -> str:
    """The README with its status line and results section replaced; everything else untouched."""
    lines = readme.split("\n")
    i = next(n for n, line in enumerate(lines) if line.startswith(STATUS_PREFIX))
    lines[i] = render_status_line(r)
    text = "\n".join(lines)
    start = text.index(RESULTS_HEADING)
    end = text.find("\n## ", start + len(RESULTS_HEADING))
    end = len(text) if end == -1 else end + 1
    return text[:start] + render_results_section(r) + "\n" + text[end:]


def write_all(reports_dir: Path, root: Path) -> list[Path]:
    r = load(reports_dir)
    findings, readme = Path(root) / "FINDINGS.md", Path(root) / "README.md"
    findings.write_text(render_findings(r))
    readme.write_text(render_readme(readme.read_text(), r))
    return [findings, readme]
