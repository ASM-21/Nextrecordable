"""CY 2025 Form 300A in the official refresh, offline, with a synthetic CY 2025 file.

The 2025 address follows the 2023 and 2024 pattern but is unconfirmed, so a
default run must keep working while OSHA has not posted it, and must pick it up
with no code change once it is posted.
"""

from __future__ import annotations

import csv
import datetime as dt
import importlib.util
import json
import re
import zipfile
from pathlib import Path

import duckdb
import httpx
import pytest

from nextrecordable import book, config, download, load, pipeline, refresh
from nextrecordable.config import ITA_SUMMARY_PENDING_YEARS, ITA_SUMMARY_URLS
from tests.synthetic import CY2025, build_cy2025_csv, build_synthetic_dataset

N = 150
URL_2025 = ITA_SUMMARY_URLS[2025]
YEAR_OF = {v: k for k, v in ITA_SUMMARY_URLS.items()}


def _zip_csv(csv_path: Path, dest: Path) -> Path:
    rows = list(csv.reader(csv_path.open(newline="")))
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z, z.open(f"ITA_{csv_path.stem}.csv", "w") as f:
        f.write("\n".join(",".join(f'"{c}"' for c in r) for r in rows).encode())
    return dest


@pytest.fixture(scope="module")
def files(tmp_path_factory) -> dict[int, Path]:
    root = tmp_path_factory.mktemp("cy2025")
    out = build_synthetic_dataset(root, n_establishments=N)
    out[CY2025] = build_cy2025_csv(root, n_establishments=N)
    return out


def _fetch(files: dict[int, Path]):
    """Stand-in for the download: any configured year gets a synthetic file (2016-2018 reuse 2019's)."""
    def fetch(url: str, dest: Path) -> Path:
        return _zip_csv(files.get(YEAR_OF[url], files[2019]), dest)
    return fetch


def _head(status_2025: int):
    return lambda url: status_2025 if url == URL_2025 else 200


# ------------------------------------------------------------------ the configured address


def test_cy2025_address_follows_the_2023_and_2024_pattern():
    pattern = "https://www.osha.gov/sites/default/files/ITA_300A_Summary_Data_{y}_through_12-31-{n}.zip"
    for y in (2023, 2024, 2025):
        assert ITA_SUMMARY_URLS[y] == pattern.format(y=y, n=y + 1)
    assert refresh.snapshot_label(URL_2025, dt.date(2027, 3, 1)) == "through 2026-12-31"


def test_cy2025_is_pending_and_the_early_snapshot_is_not_configured():
    assert 2025 in ITA_SUMMARY_PENDING_YEARS
    assert max(ITA_SUMMARY_URLS) == 2025
    assert not any("08-31" in u or u.endswith(".csv") for u in ITA_SUMMARY_URLS.values())


# ------------------------------------------------------------------ schema / column checks


def test_cy2025_file_passes_the_column_check(files, tmp_path):
    info = refresh.verify_zip(_zip_csv(files[CY2025], tmp_path / "ita_summary_2025.zip"))
    assert info["csv"] == "ITA_ita_summary_2025.csv"


def test_cy2025_loads_from_its_zip_beside_older_copies(files, tmp_path, monkeypatch):
    raw = tmp_path / "raw"
    (raw / "ita_summary").mkdir(parents=True)
    for y in (2023, 2024):
        (raw / "ita_summary" / f"ita_summary_{y}.csv").write_bytes(files[y].read_bytes())
    _zip_csv(files[CY2025], raw / "ita_summary" / "ita_summary_2025.zip")
    monkeypatch.setattr(load, "PROCESSED_DIR", tmp_path / "processed")
    con = duckdb.connect()
    counts = load.load_all_summary(con, raw)
    assert sorted(counts) == [2023, 2024, 2025]
    assert counts[2025] == sum(1 for _ in files[CY2025].open()) - 1


# ------------------------------------------------------------------ refresh-official


def test_default_refresh_skips_cy2025_until_it_is_posted(files, tmp_path):
    raw = tmp_path / "raw"
    (raw / "ita_summary").mkdir(parents=True)
    logs: list[str] = []
    out = refresh.run(
        None, train=False, raw_dir=raw, processed_dir=tmp_path / "p", reports_dir=tmp_path / "r",
        db_path=tmp_path / "db.duckdb", log=logs.append, head=_head(404), fetch=_fetch(files),
    )
    assert out["skipped_not_posted"] == [2025]
    assert any("CY 2025 is not posted yet" in m and "DATA-GAPS.md" in m for m in logs)
    assert not (raw / "ita_summary" / "ita_summary_2025.zip").exists()
    src = json.loads((raw / "SOURCES.json").read_text())
    assert src["kind"] == "official"
    assert "ita_summary/ita_summary_2025.zip" not in src["files"]
    assert "ita_summary/ita_summary_2024.zip" in src["files"]


def test_default_refresh_picks_up_cy2025_once_posted(files, tmp_path):
    raw = tmp_path / "raw"
    (raw / "ita_summary").mkdir(parents=True)
    out = refresh.run(
        None, train=False, raw_dir=raw, processed_dir=tmp_path / "p", reports_dir=tmp_path / "r",
        db_path=tmp_path / "db.duckdb", log=lambda _m: None, head=_head(200), fetch=_fetch(files),
    )
    assert out["skipped_not_posted"] == []
    assert 2025 in out["checked"]
    assert list((tmp_path / "p" / "ita_summary" / "2025").glob("*.csv"))
    entry = json.loads((raw / "SOURCES.json").read_text())["files"]["ita_summary/ita_summary_2025.zip"]
    assert entry == {**entry, "kind": "official", "origin": URL_2025, "snapshot": "through 2026-12-31"}


def test_named_cy2025_still_stops_when_missing(files, tmp_path):
    with pytest.raises(refresh.RefreshError, match="Unreachable: ITA 2025"):
        refresh.run([2025], train=False, raw_dir=tmp_path / "raw", processed_dir=tmp_path / "p",
                    reports_dir=tmp_path / "r", db_path=tmp_path / "db.duckdb", log=lambda _m: None,
                    head=_head(404), fetch=lambda *_a: pytest.fail("downloaded after a failed URL check"))


@pytest.mark.parametrize("status", [403, 500])
def test_cy2025_skip_is_only_for_not_posted(files, tmp_path, status):
    """A 403 or 5xx on the 2025 file is a network or server problem, not a file still to come."""
    with pytest.raises(refresh.RefreshError, match="ITA 2025"):
        refresh.run(None, train=False, raw_dir=tmp_path / "raw", processed_dir=tmp_path / "p",
                    reports_dir=tmp_path / "r", db_path=tmp_path / "db.duckdb", log=lambda _m: None,
                    head=_head(status), fetch=lambda *_a: pytest.fail("downloaded after a failed URL check"))


def test_an_older_year_missing_still_stops_a_default_run(files, tmp_path):
    with pytest.raises(refresh.RefreshError, match="ITA 2024"):
        refresh.run(None, train=False, raw_dir=tmp_path / "raw", processed_dir=tmp_path / "p",
                    reports_dir=tmp_path / "r", db_path=tmp_path / "db.duckdb", log=lambda _m: None,
                    head=lambda u: 404 if u == ITA_SUMMARY_URLS[2024] else 200,
                    fetch=lambda *_a: pytest.fail("downloaded after a failed URL check"))


# ------------------------------------------------------------------ download summary / run-all


def _missing(url: str, dest: Path, *, force: bool = False) -> Path:
    if url == URL_2025:
        req = httpx.Request("GET", url)
        raise httpx.HTTPStatusError("404", request=req, response=httpx.Response(404, request=req))
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(b"zip")
    return dest


def test_download_all_skips_cy2025_until_posted(tmp_path):
    logs: list[str] = []
    paths = download.download_ita_summary(raw_dir=tmp_path, fetch=_missing, log=logs.append)
    assert [p.name for p in paths] == [f"ita_summary_{y}.zip" for y in range(2016, 2025)]
    assert any(m.startswith("Skipping 2025") for m in logs)


def test_download_named_cy2025_raises_when_missing(tmp_path):
    with pytest.raises(httpx.HTTPStatusError):
        download.download_ita_summary([2025], raw_dir=tmp_path, fetch=_missing)


def test_source_url_check_warns_but_passes_on_unposted_cy2025(capsys):
    spec = importlib.util.spec_from_file_location(
        "check_source_urls", Path(__file__).resolve().parent.parent / "scripts" / "check_source_urls.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.main(head=_head(404)) == 0
    assert "summary 2025 is not posted yet" in capsys.readouterr().out
    assert mod.main(head=lambda u: 404 if u == ITA_SUMMARY_URLS[2024] else 200) == 1


# ------------------------------------------------------------------ which years train, validate and test


def _panel(files: dict[int, Path], years) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    for y in years:
        load.load_summary_csv(files[y], y, con)
    pipeline.build(con)
    return con


def test_cy2025_moves_the_holdout_by_the_documented_rule(files, tmp_path):
    """Test year = latest year with a next-year outcome; train through T-2, validate on T-1 (pipeline.default_split)."""
    without = _panel(files, range(2019, 2025))
    assert pipeline.default_split(without, "ita_panel") == (2021, 2022, 2023)
    with_2025 = _panel(files, range(2019, 2026))
    assert pipeline.default_split(with_2025, "ita_panel") == (2022, 2023, 2024)
    # 2025 rows are features only: no 2026 filing, so no target
    assert with_2025.execute(
        "SELECT COUNT(*) FROM ita_panel WHERE year = 2025 AND target_any_recordable_next IS NOT NULL"
    ).fetchone()[0] == 0
    # the 21/22 size codes fold back into 2, as in 2023 and 2024
    assert {r[0] for r in with_2025.execute(
        "SELECT DISTINCT size_code FROM ita_canonical WHERE data_year = 2025").fetchall()} <= {"1", "2", "3", "4"}
    # 2024 filings link to their 2025 filings
    linked = with_2025.execute(
        "SELECT COUNT(*) FROM ita_panel WHERE year = 2024 AND target_any_recordable_next IS NOT NULL").fetchone()[0]
    assert linked > 0.8 * N
    result = pipeline.train(with_2025, model_dir=tmp_path / "model", reports_dir=tmp_path / "reports",
                            num_boost_round=30, gate_kwargs={"min_rows_per_year": 100})
    assert (result.train_through, result.val_year, result.test_year) == (2022, 2023, 2024)
    split = json.loads((tmp_path / "reports" / "metrics.json").read_text())["split"]
    assert split == {"train_through": 2022, "val_year": 2023, "test_year": 2024}


def test_cy2025_clears_the_stale_note_in_2027(files):
    con = _panel(files, range(2023, 2026))
    assert not book.freshness(con, "ita_panel", today=dt.date(2027, 6, 1))["stale"]
    older = _panel(files, range(2022, 2025))
    f = book.freshness(older, "ita_panel", today=dt.date(2027, 6, 1))
    assert f["stale"] and re.search(r"calendar year 2025 has very likely been published", f["note"])


def test_committed_metrics_are_unchanged_by_this_change():
    """No 2025 data has been run, so the published split stays 2020 / 2021 / 2022."""
    split = json.loads((Path(config.__file__).resolve().parent.parent / "reports" / "metrics.json").read_text())
    assert split["split"]["test_year"] == 2022
