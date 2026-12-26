# Data gaps: finishing the real run with official files

**Status (2026-12-06).** The model, METRICS.md and the SST report run on real data, but the ITA files are third-party copies, and only five years are loaded. The DOL enforcement files are official (data.dol.gov bulk downloads, snapshot 2026-11-15).

**Why it isn't done yet.** The cloud machines this repo is built on cannot reach osha.gov or data.dol.gov. On 2026-11-25, and again on 2026-12-06, their outbound proxy refused the connection to both hosts before any request reached OSHA, so the 403s first seen on 2026-11-18 most likely came from that network, not from OSHA's CDN. A home or office connection should work. The download links themselves were checked against OSHA's listing page, https://www.osha.gov/itadata, on 2026-11-25 and again on 2026-12-05: all nine 2016 to 2024 links in `config.py` are unchanged.

| year | what is loaded now | what to load |
|---|---|---|
| 2016, 2017, 2018 | nothing | official summary file |
| 2019, 2020, 2022 | copy from a public GitHub repo, snapshot date unknown | official summary file |
| 2021 | copy, "submitted thru 8-29-2022" | official summary file |
| 2023 | copy, "through 3-16-2024" (early, so late filers look like non-filers) | official file through 12-31-2024. **This year matters most: SST selects on it.** |
| 2024 | nothing | official summary file through 12-31-2025 |
| 2025 | nothing | official summary file through 12-31-2026, once OSHA posts it. Configured, but the file name is **unconfirmed** (see "Calendar year 2025" below). The early CSV "through 08-31-2026" is left out on purpose (note under `ITA_SUMMARY_URLS` in `config.py`) |

Copies came from `github.com/nbrady387/DSCI-235-Final` at commit `936d58068d3262ea099e031ea1ac82b5c4c918c2`, a 2024 student project. They match OSHA's column layout, but nothing confirms they are unmodified.

## Two commands (about an hour, most of it waiting)

On a machine that can reach osha.gov, from the repo root with the virtualenv active and the existing `data/` folder in place:

```bash
git pull
nextrecordable refresh-official
nextrecordable push-official
```

The first does the whole run and rewrites every committed document from the new results; the second commits them to a new branch and pushes it.

Before anything else it checks the machine: under about 10 GB of free disk (15 GB with `--refresh-dol`) it stops before the first download, and under 12 GB of memory it warns (training peaked near 11 GB). `--skip-checks` runs anyway.

It stops at the first failed check, and a rerun keeps finished downloads. In order, it:

1. Checks every 2016 to 2025 URL and stops before downloading anything if one is gone. The one exception is 2025: while its file answers 404 or 410 it is skipped with a warning and the other years refresh (see below). A 403 on every URL means the network is refusing osha.gov; try another connection. A 404 on one means OSHA renamed it: fix it in `nextrecordable/config.py` from the listing page.
2. Downloads the summary zips (nine, or ten once 2025 is posted) to `data/raw/ita_summary/`.
3. Checks each zip opens, holds a CSV, and has the columns the build needs. A saved error page fails here.
4. Compares each official year with the copy it replaces (rows, distinct establishments, death, case and hours totals) and writes `reports/official_vs_copy.json`. Counts only. 2023 will differ, because the copy stopped in March 2024; the opening paragraph of FINDINGS.md lists every year that differs.
5. Moves the copies to `data/raw/ita_summary/third_party_copies/`. Nothing is deleted.
6. Rewrites `data/raw/SOURCES.json` as official, keeping the DOL entries; the old file stays as `SOURCES.previous.json`. With no third-party file declared, the data notice drops out of every output by itself.
7. Runs `load`, `build` (about 11 minutes on 4 cores: it links 1.8 million inspections), `sanity`, `train` (about a minute) and `falsify` (about 2 minutes).
8. Rewrites every committed document from the new results: `validate`, `broker-docs` (the broker one-pager, validation evidence and sample report), each region summary in `reports/regions/`, and `findings` (FINDINGS.md and the README's status line and results; the verdicts, like "is it just size?", are computed from the numbers too).

Add `--refresh-dol` to download fresh enforcement files from data.dol.gov as well (adds the DOL downloads and a `load-enforcement` step), or `--no-train` to stop after step 6.

`nextrecordable push-official` then refuses unless `reports/metrics.json` says every input is official and `tests/test_docs.py`, `tests/test_findings.py` and `tests/test_broker.py` pass. If both hold, it creates `official-osha-data-<date>`, commits only `reports/`, `docs/broker/`, FINDINGS.md and README.md, and pushes. `data/` is gitignored and never staged. With 2016 to 2024 loaded the test year moves to 2023 (predicting 2024); with 2025 loaded too it moves to 2024 (predicting 2025, trained through 2022, early-stopped and calibrated on 2023), by the same rule. Expect every headline number to change. What is left after that is a read of the new FINDINGS.md before merging, and this file's status line.

## Calendar year 2025

CY 2025 Form 300A data (filed by March 2, 2026) is in `config.ITA_SUMMARY_URLS` so the home refresh picks it up with no code change once OSHA posts the full-year file.

- **The file name is a guess from the pattern and must be confirmed on the first download.** The 2023 and 2024 files are `ITA_300A_Summary_Data_<year>_through_12-31-<year+1>.zip`, so 2025 is configured as `ITA_300A_Summary_Data_2025_through_12-31-2026.zip`. Nobody has checked it against https://www.osha.gov/itadata (the cloud machines cannot reach osha.gov). On 2026-11-25 OSHA listed only the early CSV.
- **Until it is posted,** a default `refresh-official`, `download summary` or `run-all` prints a warning naming the address and goes on with 2016 to 2024. Only a 404 or 410 on 2025 is skipped this way; a 403 or a server error still stops the run. `--year 2025` stops on a missing file.
- **On the first run that downloads it:** check the warning is gone, that step 3 passed for 2025, and that the name matches the listing page. Then remove 2025 from `ITA_SUMMARY_PENDING_YEARS` in `config.py`, so a later 404 stops the run like any other year. If OSHA used another name, put the listing page's link in `ITA_SUMMARY_URLS[2025]` instead (a zip; the downloader expects zips).
- **What it changes:** 2025 filings become the newest features, so every scored site that filed for 2025 is scored on it (predicting 2026), 2024 filings gain an outcome, and the test year moves from 2023 to 2024 (`pipeline.default_split`: the latest year with a next-year outcome is the test year, the year before it is the validation year, and training runs through the year before that). The published metrics in `reports/` stay as they are until that run rewrites them.

## The same steps by hand

`nextrecordable download summary`, move `data/raw/ita_summary/ita_summary_20*.csv` aside, write `data/raw/SOURCES.json` with `"kind": "official"` and one entry per downloaded zip (format in `provenance.py`; the build hashes each file), then `nextrecordable load`, `build`, `sanity`, `train`, `falsify`, `validate`, `broker-docs` and `findings`.

## Enforcement files, if they need refreshing

```bash
curl -O https://data.dol.gov/data-catalog/OSHA/inspection/OSHA_inspection.zip
```

```bash
curl -O https://data.dol.gov/data-catalog/OSHA/violation/OSHA_violation.zip
```

Or run `nextrecordable refresh-official --refresh-dol`, which does all of this. By hand: unzip each into `data/raw/dol/inspection/` and `data/raw/dol/violation/` (one folder of `*_chunk_<n>.csv` files each), then:

```bash
nextrecordable load-enforcement --inspection data/raw/dol/inspection --violation data/raw/dol/violation
```

## Not used, on purpose

- **Form 300/301 case detail** (`ITA_CASE_DETAIL_URLS`). Not loaded and not needed for anything in the product. It holds incident narratives about individual workers; if it is ever loaded for injury-mix features, no field from it may reach a customer-facing report (`tests/test_sst.py::test_report_uses_only_summary_data`).
- **DOL `osha_accident`** was downloaded but is not used yet.
