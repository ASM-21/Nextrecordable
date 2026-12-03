"""Why-this-number and peer benchmarks: the shown arithmetic must reproduce the served estimate."""

from __future__ import annotations

from dataclasses import replace

import pytest

from nextrecordable.explain import explain_estimate, peer_benchmark, size_band
from nextrecordable.report import render_pdf, risk_report


def _keys(con, n=60):
    return [r[0] for r in con.execute(
        "SELECT estab_key FROM estab_scores WHERE experience_rated_tcr_next IS NOT NULL "
        f"ORDER BY estab_key LIMIT {n}").fetchall()]


def test_explanation_reproduces_the_experience_rated_estimate(world):
    con, result = world["con"], world["result"]
    for key in _keys(con):
        served = con.execute("SELECT experience_rated_tcr_next FROM estab_scores WHERE estab_key = ?", [key]).fetchone()[0]
        e = explain_estimate(con, key, result)
        assert e["experience_rated_tcr_next"] == pytest.approx(served, rel=1e-9)
        w = e["weight_on_own_record"]
        if e["own_hours"] > 0:
            assert w * e["own_tcr"] + (1 - w) * e["industry_tcr"] == pytest.approx(served, rel=1e-9)
            assert e["own_years"] and e["own_years"] == sorted(e["own_years"])
            assert f"= {served:,.1f} expected" in e["sentences"][2]


def test_model_adjustment_is_shown_only_when_the_model_is_served(world):
    con, result = world["con"], world["result"]
    key = _keys(con, 1)[0]
    plain = explain_estimate(con, key, replace(result, rate_served="credibility"), served_tcr=5.0)
    assert plain["method"] == "experience_rated" and plain["model_adjustment"] is None
    boosted = explain_estimate(con, key, replace(result, rate_served="model"), served_tcr=5.0)
    assert boosted["model_adjustment"] * boosted["experience_rated_tcr_next"] == pytest.approx(5.0)
    assert "adjusts this by" in boosted["sentences"][-1]


def test_size_bands_have_no_gaps():
    assert size_band(None) is None and size_band(0) is None
    assert size_band(19)[2] == "1 to 19 employees" and size_band(20)[2] == "20 to 49 employees"
    assert size_band(49.5)[2] == "20 to 49 employees" and size_band(99.5) is not None and size_band(5000)[2] == "1,000 or more employees"


def test_peer_benchmark_matches_a_direct_count(world):
    con = world["con"]
    checked = 0
    for key in _keys(con, 40):
        b = peer_benchmark(con, key, panel_table="ita_panel")
        if not b or not b["available"]:
            continue
        year, n4, emp, tcr = con.execute(
            "SELECT year, naics_4, employees, tcr FROM ita_panel WHERE estab_key = ? ORDER BY year DESC LIMIT 1",
            [key]).fetchone()
        lo, hi, label = size_band(emp)
        if b["group"] != f"NAICS {n4} filers with {label}":
            continue
        peers = con.execute(
            "SELECT tcr FROM ita_panel WHERE year = ? AND naics_4 = ? AND employees >= ? AND employees < ? "
            "AND tcr IS NOT NULL AND estab_key <> ?", [year, n4, lo, hi if hi else 10**9, key]).df()["tcr"]
        assert b["n_peers"] == len(peers) >= 20
        assert b["share_peers_lower_tcr"] == pytest.approx((peers < tcr).mean())
        assert b["sentences"][0].startswith(f"Among {len(peers):,} NAICS {n4} filers")
        checked += 1
    assert checked >= 5


def test_report_and_pdf_carry_the_explanation(world):
    con, result = world["con"], world["result"]
    rep = risk_report(con, _keys(con, 1)[0], replace(result, rate_served="credibility"))
    assert rep["explanation"]["sentences"] and rep["peer_benchmark"] is not None
    raw = render_pdf(rep, compress=False)
    assert b"Why this number" in raw
