"""Buyer evidence, broker documents and the demo pack."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from nextrecordable import broker_docs, validation
from nextrecordable.report import render_pdf

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs" / "broker"


# ------------------------------------------------------------ arithmetic

def test_gains_table_puts_the_cases_where_the_score_ranks_them():
    score = np.arange(10, dtype=float)               # highest score last
    cases = np.zeros(10)
    cases[9], cases[8] = 6, 4                        # all cases in the two highest scores
    g = validation.gains_table(score, cases > 0, cases, cases, n_groups=5)
    assert [r["n"] for r in g] == [2] * 5
    assert g[0]["share_of_cases"] == pytest.approx(1.0)
    assert g[-1]["cumulative_share_of_cases"] == pytest.approx(1.0)
    assert all(r["share_of_cases"] == 0 for r in g[1:])


def test_level_check_fits_on_validation_and_judges_on_holdout():
    rng = np.random.default_rng(0)
    hours = rng.uniform(50_000, 400_000, 4000)
    true_rate = rng.uniform(1, 8, 4000) / 200_000
    served = 1.25 * true_rate                         # 25% too high in both years
    val = {"rate": served[:2000], "hours": hours[:2000], "cases": rng.poisson(true_rate[:2000] * hours[:2000]).astype(float)}
    test = {"rate": served[2000:], "hours": hours[2000:], "cases": rng.poisson(true_rate[2000:] * hours[2000:]).astype(float)}
    out = validation.level_check(val, test)
    assert out["validation_factor"] == pytest.approx(0.8, abs=0.03)
    assert out["holdout_expected_over_realized"] == pytest.approx(1.25, abs=0.04)
    assert out["holdout_expected_over_realized_scaled"] == pytest.approx(1.0, abs=0.04)
    assert out["scaling_helps"] is True


def test_rate_level_table_reports_expected_and_realized_on_next_years_hours():
    rate = np.array([1, 1, 2, 2]) / 200_000
    hours = np.full(4, 200_000.0)
    cases = np.array([1, 1, 4, 4], dtype=float)
    t = validation.rate_level_table(rate, cases, hours, n_groups=2)
    assert [r["expected_tcr"] for r in t] == pytest.approx([1.0, 2.0])
    assert [r["realized_tcr"] for r in t] == pytest.approx([1.0, 4.0])
    assert t[1]["expected_over_realized"] == pytest.approx(0.5)


def test_sector_labels_cover_manufacturing_and_fall_back_to_other():
    import pandas as pd

    got = validation.sector_of(pd.Series(["31", "33", "23", "99", None]))
    assert list(got[:3]) == ["Manufacturing (31-33)", "Manufacturing (31-33)", "Construction (23)"]
    assert list(got[3:]) == [validation.OTHER_SECTOR] * 2


# ------------------------------------------------------- on a trained model

def test_validation_runs_on_the_synthetic_world(world, tmp_path):
    rep = validation.run(world["con"], world["result"], out_path=tmp_path / "validation.json")
    hv = rep["holdout"]
    for key in ("gains_by_chance_of_any_case", "gains_by_expected_cases", "gains_by_hours_worked"):
        assert len(hv[key]) == 10
        assert hv[key][-1]["cumulative_share_of_cases"] == pytest.approx(1.0)
    assert sum(r["n"] for r in hv["segments_by_size"]) <= hv["n"]
    assert {"validation_factor", "holdout_deviance", "holdout_expected_over_realized"} <= set(rep["rate_level_check"])
    assert json.loads((tmp_path / "validation.json").read_text())["split"] == rep["split"]
    # The evidence renders into the buyer document.
    metrics = json.loads((world["root"] / "reports" / "metrics.json").read_text())
    falsification = json.loads((ROOT / "reports" / "falsification.json").read_text())
    md = broker_docs.render_validation_md(metrics, falsification, rep)
    assert "Full gains table" in md and "By sector" in md and "One scale factor" in md


def test_demo_pack_picks_one_site_per_band_and_writes_pdfs(world, tmp_path):
    from nextrecordable import demo
    from nextrecordable.report import ensure_scores

    con, result = world["con"], world["result"]
    ensure_scores(con, result)
    state, z3 = con.execute(
        """SELECT state, substr(zip5, 1, 3) FROM ita_panel WHERE year = 2024
           GROUP BY 1, 2 ORDER BY COUNT(*) DESC LIMIT 1""").fetchone()
    sites = demo.pick_sites(con, state=state, zip3=[z3], employees_min=1, employees_max=None, min_years=1)
    assert sites, "the busiest territory in the synthetic world should yield sites"
    bands = [s["risk_band"] for s in sites]
    assert len(bands) == len(set(bands))                       # at most one per band
    assert sites == demo.pick_sites(con, state=state, zip3=[z3], employees_min=1, employees_max=None, min_years=1)
    index = demo.write_pack(con, result, [s["estab_key"] for s in sites[:2]], tmp_path)
    text = index.read_text()
    assert demo.INTERNAL_HEADER in text
    assert len(list(tmp_path.glob("*-risk.pdf"))) == len(list(tmp_path.glob("*-sst.pdf"))) == min(2, len(sites))


def test_demo_pack_sample_book_writes_what_an_upload_returns(world, tmp_path):
    from nextrecordable import demo
    from nextrecordable.report import ensure_scores

    con, result = world["con"], world["result"]
    ensure_scores(con, result)
    state, z3 = con.execute(
        """SELECT state, substr(zip5, 1, 3) FROM ita_panel WHERE year = 2024
           GROUP BY 1, 2 ORDER BY COUNT(*) DESC LIMIT 1""").fetchone()
    keys = demo.pick_book(con, state=state, zip3=[z3], employees_min=1, size=12)
    assert keys and len(keys) <= 12 and len(set(keys)) == len(keys)
    assert keys == demo.pick_book(con, state=state, zip3=[z3], employees_min=1, size=12)   # repeatable
    assert demo.pick_book(con, state=state, zip3=[z3], employees_min=1, size=0) == []

    out = demo.write_book(con, result, keys, tmp_path, renewal_sheets=2)
    assert out["n_scored"] == len(keys)
    text = (tmp_path / "book-ranked.csv").read_text()
    assert demo.INTERNAL_HEADER in text and "renewal_date" in text
    assert (tmp_path / "book-summary.pdf").read_bytes()[:4] == b"%PDF"
    assert out["summary"]["n_with_renewal_date"] == 0
    assert len(out["files"]["renewal"]) == min(2, len(keys))
    for name in out["files"]["renewal"]:
        assert (tmp_path / name).read_bytes()[:4] == b"%PDF"
    lines = "\n".join(demo.book_index_lines(out))
    assert "book-summary.pdf" in lines and "renewal sheet" in lines
    n_top = out["summary"]["top10_accounts"]
    assert "The ten accounts" not in lines
    assert f"The {n_top} account" in lines and "(the top 10%)" in lines


def test_percentile_labels_read_as_ordinals():
    from nextrecordable.report import ordinal, percentile_label

    assert [ordinal(n) for n in (1, 2, 3, 4, 11, 12, 13, 21, 22, 23, 101, 111)] == [
        "1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "21st", "22nd", "23rd", "101st", "111th"]
    assert percentile_label(0.21) == "21st"
    assert percentile_label(0.0) == "1st" and percentile_label(0.999) == "99th"


def test_demo_index_uses_ordinal_percentiles(world, tmp_path):
    import re

    from nextrecordable import demo
    from nextrecordable.report import ensure_scores, ordinal

    con, result = world["con"], world["result"]
    ensure_scores(con, result)
    keys = [r[0] for r in con.execute("SELECT estab_key FROM estab_scores ORDER BY estab_key LIMIT 25").fetchall()]
    text = demo.write_pack(con, result, keys, tmp_path).read_text()
    found = re.findall(r"\| (\d+)(st|nd|rd|th) \|", text)
    assert found
    for n, suffix in found:
        assert ordinal(int(n)) == f"{n}{suffix}"


def test_demo_pack_default_folder_is_gitignored():
    import shutil
    import subprocess

    if not shutil.which("git") or not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    ignored = subprocess.run(["git", "check-ignore", "-q", "reports/examples/demo-2026-12-01/index.md"], cwd=ROOT)
    assert ignored.returncode == 0


# ------------------------------------------------------------ documents

def test_committed_broker_docs_match_the_committed_results():
    """docs/broker/*.md are generated; edit broker_docs.py and rerun `nextrecordable broker-docs`."""
    metrics, falsification, validation_rep = broker_docs.load_results(ROOT / "reports")
    assert (DOCS / "ONE-PAGER.md").read_text() == broker_docs.render_one_pager_md(metrics, falsification)
    assert (DOCS / "VALIDATION.md").read_text() == broker_docs.render_validation_md(
        metrics, falsification, validation_rep)
    for pdf in ("one-pager.pdf", "sample-report.pdf"):
        assert (DOCS / pdf).read_bytes().startswith(b"%PDF")


def test_one_pager_keeps_the_limits_a_buyer_needs():
    metrics, falsification, _ = broker_docs.load_results(ROOT / "reports")
    text = broker_docs.render_one_pager_md(metrics, falsification)
    for phrase in ("not workers' compensation claims", "undercount", "20 or more employees",
                   "Not affiliated with", "legal review", "not as a loss pick"):
        assert phrase in text, phrase
    notice = metrics["data_provenance"]["notice"]
    assert (notice in text) if notice else "NOTICE" not in text


def test_sample_report_is_fictional_and_says_so():
    metrics, _f, _v = broker_docs.load_results(ROOT / "reports")
    sample = json.loads((DOCS / "sample-report.json").read_text())
    assert "(fictional)" in sample["establishment_name"] and sample["zip5"] == "00000"
    raw = render_pdf(broker_docs.sample_report(sample, metrics), compress=False)
    assert b"SAMPLE: a fictional establishment" in raw and b"undercount" in raw
    with pytest.raises(ValueError):
        broker_docs.sample_report({k: v for k, v in sample.items() if k != "sample_notice"}, metrics)


def test_risk_pdf_says_one_inspection_not_one_inspections():
    rep = {"establishment_name": "X", "latest_year": 2023, "forecast_year": 2024, "history": [],
           "enforcement": {"enf_inspections_2y": 1, "enf_citations_2y": 1, "enf_initial_penalty_2y": 5000}}
    raw = render_pdf(rep, compress=False)
    assert b"1 inspection, 1 citation, $5,000" in raw
    rep["enforcement"] = {"enf_inspections_2y": 2, "enf_citations_2y": 3, "enf_initial_penalty_2y": 5000}
    assert b"2 inspections, 3 citations" in render_pdf(rep, compress=False)
