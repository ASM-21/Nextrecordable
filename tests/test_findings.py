"""FINDINGS.md and the README's status and results are rendered from reports/*.json."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from nextrecordable import findings, refresh

ROOT = Path(__file__).resolve().parent.parent
REPORTS = ROOT / "reports"


def test_committed_findings_match_the_committed_results():
    """FINDINGS.md is generated; edit findings.py and rerun `nextrecordable findings`."""
    r = findings.load(REPORTS)
    assert (ROOT / "FINDINGS.md").read_text() == findings.render_findings(r)


def test_committed_readme_status_and_results_match_the_committed_results():
    readme = (ROOT / "README.md").read_text()
    assert findings.render_readme(readme, findings.load(REPORTS)) == readme


def _official(r: dict) -> dict:
    r = copy.deepcopy(r)
    prov = r["metrics"]["data_provenance"]
    prov["kind"], prov["notice"] = "official", None
    r["official_vs_copy"] = {"years": {
        "2022": {"official": {"rows": 346799}, "copy": {"rows": 346799}},
        "2023": {"official": {"rows": 391020}, "copy": {"rows": 374662}},
    }}
    return r


def test_official_inputs_drop_the_copy_caveats_everywhere():
    r = _official(findings.load(REPORTS))
    text = findings.render_findings(r)
    assert "third-party copies of OSHA's published CSVs, not downloads" not in text
    assert "official downloads from osha.gov" in text
    assert "same row counts as the third-party copies used before for 2022" in text
    assert "2023 has 391,020 rows against 374,662 in the copy" in text
    assert "The ITA copies against OSHA's own files" not in text
    assert "has not been repeated" in text
    status = findings.render_status_line(r)
    assert "third-party copies" not in status and "official downloads" in status


def test_verdicts_follow_the_numbers():
    r = findings.load(REPORTS)
    worse = copy.deepcopy(r)
    worse["falsification"]["size_bands"]["bands"][0]["model"] = 0.5
    text = findings.render_findings(worse)
    assert "### 1. Is it just size? Partly." in text
    assert "not every check below held" in text
    assert "It did not hold every size band." in findings.render_results_section(worse)

    better = copy.deepcopy(r)
    better["metrics"]["metrics"]["test_rate"]["deviance_skill_vs_credibility"] = 0.05
    better["metrics"]["rate_served"] = "model"
    text = findings.render_findings(better)
    assert "**yes**: deviance skill 5.0%" in text and "the product serves the boosted model" in text


def test_more_years_give_more_rows_and_churn_years():
    r = findings.load(REPORTS)
    more = copy.deepcopy(r)
    more["falsification"]["other_years"].insert(0, {
        "train_through": 2018, "val_year": 2019, "test_year": 2020, "auc": 0.861, "baseline_auc": 0.82,
        "rate_skill_vs_credibility": -0.02})
    more["metrics"]["sst"]["filing_churn"]["2024"] = 0.31
    more["metrics"]["sst"]["selection_year"] = 2024
    more["metrics"]["sst"]["selection_year_snapshot"] = "through 2025-12-31"
    text = findings.render_findings(more)
    assert "| 2020 | 2018 | 0.861 | 0.820 | -2.0% |" in text
    assert "loses in 2020 and 2022" in text
    assert "31.0% (2024)" in text
    assert "includes the early snapshot" not in text              # a complete final year


def test_region_commands_rebuild_each_region_from_its_definition(tmp_path):
    (tmp_path / "lv.json").write_text(json.dumps({
        "region": "Lehigh Valley, PA", "definition": {"state": "PA", "zip3": ["180", "181"], "naics2": ["31"]}}))
    (tmp_path / "broken.json").write_text(json.dumps({"region": "x"}))
    assert refresh.region_commands(tmp_path) == [[
        "region-summary", "--name", "Lehigh Valley, PA", "--state", "PA", "--zip3", "180", "--zip3", "181",
        "--naics2", "31"]]


def _repo(tmp_path: Path, kind: str) -> Path:
    (tmp_path / "reports").mkdir()
    (tmp_path / "reports" / "metrics.json").write_text(json.dumps({"data_provenance": {"kind": kind}}))
    return tmp_path


def test_push_refuses_results_that_are_not_official(tmp_path):
    calls = []
    with pytest.raises(refresh.RefreshError, match="not official"):
        refresh.push_official(_repo(tmp_path, "third_party_copy"), git=calls.append, run_tests=lambda: 0)
    assert not calls


def test_push_refuses_when_the_document_tests_fail(tmp_path):
    calls = []
    with pytest.raises(refresh.RefreshError, match="nothing was committed"):
        refresh.push_official(_repo(tmp_path, "official"), git=calls.append, run_tests=lambda: 1)
    assert not calls


def test_push_stages_only_results_and_docs_on_a_new_branch(tmp_path):
    calls: list[list[str]] = []

    def git(args: list[str]) -> str:
        calls.append(args)
        return "FINDINGS.md\n" if args[:2] == ["diff", "--cached"] else ""

    branch = refresh.push_official(_repo(tmp_path, "official"), branch="official-test", git=git,
                                   run_tests=lambda: 0, log=lambda _m: None)
    assert branch == "official-test"
    assert [c[0] for c in calls] == ["checkout", "add", "diff", "commit", "push"]
    assert calls[0] == ["checkout", "-b", "official-test"]
    assert calls[1] == ["add", "--", "reports", "docs/broker", "FINDINGS.md", "README.md"]
    assert calls[-1] == ["push", "-u", "origin", "official-test"]


def test_refresh_regenerates_every_document_after_training(tmp_path, monkeypatch):
    synth_dir = tmp_path / "raw" / "ita_summary"
    synth_dir.mkdir(parents=True)
    regions = tmp_path / "reports" / "regions"
    regions.mkdir(parents=True)
    (regions / "lv.json").write_text(json.dumps({"region": "LV", "definition": {"state": "PA", "zip3": ["180"]}}))
    monkeypatch.setattr(refresh, "_dol_has_table", lambda _db: True)
    monkeypatch.setattr(refresh, "verify_zip", lambda _p: {"csv": "x.csv", "csv_bytes": 1})
    monkeypatch.setattr(refresh, "extract_zip", lambda _src, dest: dest.mkdir(parents=True, exist_ok=True))
    calls: list[str] = []
    refresh.run([2024], train=True, raw_dir=tmp_path / "raw", processed_dir=tmp_path / "p",
                reports_dir=tmp_path / "reports", db_path=tmp_path / "db.duckdb", log=lambda _m: None,
                head=lambda _u: 200, fetch=lambda _u, dest: dest.write_bytes(b"zip"),
                run_cli=lambda args: calls.append(args[0]))
    assert calls == ["load", "build", "sanity", "train", "falsify", "validate", "broker-docs", "region-summary",
                     "findings"]
