"""Replace the third-party ITA copies with OSHA's own files and rerun the model.

    nextrecordable refresh-official                # 2016-2025 summary files, then load -> train -> falsify
    nextrecordable refresh-official --refresh-dol  # also re-download the DOL enforcement files
    nextrecordable refresh-official --no-train     # download, check and declare only

Run it on a machine that can reach osha.gov (the cloud build machines cannot;
see DATA-GAPS.md). Every step is safe to rerun: finished downloads are kept,
and nothing in data/ is deleted. What it does, in order:

1. HEAD every configured URL and stop if any is gone, before downloading anything.
   The one exception: a year in config.ITA_SUMMARY_PENDING_YEARS (CY 2025)
   whose file is not posted yet (404 or 410) is skipped with a warning on a
   default run, so the other years still refresh.
2. Download each year's zip to data/raw/ita_summary/ita_summary_<year>.zip.
3. Check each zip: it opens, it holds a CSV, and the CSV has the columns the
   pipeline needs. A saved error page (OSHA's CDN sometimes answers 200 with
   HTML) fails here, not halfway through the build.
4. Compare each official year with the third-party copy it replaces (rows,
   distinct establishments, case and death totals) and write
   reports/official_vs_copy.json. Counts only; no establishment is named.
5. Move the copies to data/raw/ita_summary/third_party_copies/, where the
   loader no longer sees them.
6. Optionally refresh the DOL enforcement files from data.dol.gov.
7. Rewrite data/raw/SOURCES.json as "official" (the old one is kept as
   SOURCES.previous.json). Once no file is a third-party copy, the data
   notice drops out of every output by itself.
8. Run load, build, sanity, train and falsify, then validate, broker-docs,
   every committed region summary, and findings (FINDINGS.md and the
   README's status and results), so every committed document carries the
   new numbers.

After it finishes, `make push-official` commits reports/, docs/broker/,
FINDINGS.md and README.md to a new branch and pushes it.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import duckdb
import httpx

from . import config
from .download import HEADERS, NOT_POSTED_STATUSES, download_file
from .load import extract_zip, find_csv

# data.dol.gov bulk files (DATA-GAPS.md, "Enforcement files").
DOL_URLS: dict[str, str] = {
    "inspection": "https://data.dol.gov/data-catalog/OSHA/inspection/OSHA_inspection.zip",
    "violation": "https://data.dol.gov/data-catalog/OSHA/violation/OSHA_violation.zip",
}

# One column from each group must be in every summary file, or the build cannot use it.
REQUIRED_COLUMN_GROUPS: dict[str, tuple[str, ...]] = {
    "name": config.NAME_COLUMN_CANDIDATES,
    "state": config.STATE_COLUMN_CANDIDATES,
    "zip": config.ZIP_COLUMN_CANDIDATES,
    "naics": config.NAICS_COLUMN_CANDIDATES,
    "employees": config.ANNUAL_EMPLOYEES_CANDIDATES,
    "hours": config.HOURS_CANDIDATES,
    "deaths": ("total_deaths",),
    "dafw": ("total_dafw_cases", "total_dafw_count"),
    "djtr": ("total_djtr_cases", "total_djtr_count"),
    "other": ("total_other_cases", "total_other_count"),
}

# Totals compared between an official file and the copy it replaces.
COMPARE_SUMS: dict[str, tuple[str, ...]] = {
    "total_deaths": ("total_deaths",),
    "total_dafw_cases": ("total_dafw_cases", "total_dafw_count"),
    "total_djtr_cases": ("total_djtr_cases", "total_djtr_count"),
    "total_other_cases": ("total_other_cases", "total_other_count"),
    "total_hours_worked": config.HOURS_CANDIDATES,
}

COPIES_DIRNAME = "third_party_copies"


class RefreshError(RuntimeError):
    """A check failed; nothing after it was changed."""


# ----------------------------------------------------------------- helpers


def snapshot_label(url: str, downloaded: dt.date) -> str:
    """'through 2024-12-31' when the file name says so, else the download date."""
    m = re.search(r"through[_ -](\d{1,2})-(\d{1,2})-(\d{4})", url)
    if m:
        month, day, year = (int(g) for g in m.groups())
        return f"through {year:04d}-{month:02d}-{day:02d}"
    return f"as published; downloaded {downloaded.isoformat()}"


# What a full refresh needs on the machine it runs on (build peaked near 11 GB of
# memory; the database is 2.3 GB, the ITA zips and their extracts a few GB more,
# the DOL enforcement files 3.7 GB more when --refresh-dol is given).
MIN_FREE_DISK_GB = 10.0
MIN_FREE_DISK_GB_WITH_DOL = 15.0
MIN_MEMORY_GB = 12.0


def total_memory_gb() -> float | None:
    """Installed memory in GB, or None where it cannot be read without extra packages."""
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1e9
    except (AttributeError, ValueError, OSError):
        pass
    if sys.platform == "win32":
        import ctypes

        class MemoryStatus(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

        stat = MemoryStatus()
        stat.dwLength = ctypes.sizeof(MemoryStatus)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):  # type: ignore[attr-defined]
            return stat.ullTotalPhys / 1e9
    return None


def preflight(
    data_dir: Path,
    *,
    refresh_dol: bool = False,
    train: bool = True,
    free_disk_gb: Callable[[Path], float] | None = None,
    memory_gb: Callable[[], float | None] | None = None,
) -> list[str]:
    """Check the machine before an hour-long run. Returns warnings; raises RefreshError when disk is short.

    Running out of disk halfway through the build costs the hour and can leave a
    half-written database, so too little free space stops the run before the
    first download. Too little memory only warns: training may still finish, slowly.
    """
    data_dir = Path(data_dir)
    probe = data_dir
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    free = (free_disk_gb or (lambda d: shutil.disk_usage(d).free / 1e9))(probe)
    need = MIN_FREE_DISK_GB_WITH_DOL if refresh_dol else MIN_FREE_DISK_GB
    if free < need:
        raise RefreshError(
            f"Only {free:.1f} GB free on the disk holding {data_dir}; the refresh needs about {need:.0f} GB. "
            "Free some space (old files in data/raw/ita_summary/third_party_copies/ can go once a refresh "
            "has finished), or pass --skip-checks to run anyway."
        )
    warnings = []
    mem = (memory_gb or total_memory_gb)()
    if train and mem is not None and mem < MIN_MEMORY_GB:
        warnings.append(
            f"This machine has {mem:.1f} GB of memory; training peaked near 11 GB. Close other programs, "
            "or run with --no-train first and train on a larger machine."
        )
    return warnings


def check_urls(urls: dict[str, str], *, head: Callable[[str], int] | None = None) -> dict[str, Any]:
    """{label: status} for every URL. head(url) -> status code; httpx by default."""
    def _head(url: str) -> int:
        return httpx.head(url, follow_redirects=True, timeout=30.0, headers=HEADERS).status_code

    head = head or _head
    out: dict[str, Any] = {}
    for label, url in urls.items():
        try:
            out[label] = head(url)
        except httpx.HTTPError as exc:
            out[label] = f"error: {exc.__class__.__name__}"
    return out


def _header(csv_bytes_head: bytes) -> list[str]:
    first = csv_bytes_head.decode("utf-8-sig", errors="replace").splitlines()[0]
    return [c.strip().strip('"').lower() for c in first.split(",")]


def verify_zip(path: Path) -> dict[str, Any]:
    """Raise RefreshError unless `path` is a readable zip holding a usable summary CSV."""
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile as exc:
        start = path.read_bytes()[:200].lower() if path.exists() else b""
        hint = " It looks like a web page, not a zip: delete it and retry." if b"<html" in start else ""
        raise RefreshError(f"{path.name} is not a zip file.{hint}") from exc
    with z:
        bad = z.testzip()
        if bad is not None:
            raise RefreshError(f"{path.name}: member {bad!r} is corrupt; delete the file and retry")
        csvs = [i for i in z.infolist() if i.filename.lower().endswith(".csv") and not i.is_dir()]
        if not csvs:
            raise RefreshError(f"{path.name} holds no CSV")
        biggest = max(csvs, key=lambda i: i.file_size)
        with z.open(biggest) as f:
            cols = set(_header(f.read(64 * 1024)))
    missing = [g for g, cands in REQUIRED_COLUMN_GROUPS.items() if not cols & set(cands)]
    if missing:
        raise RefreshError(f"{path.name} ({biggest.filename}) lacks columns for: {', '.join(missing)}")
    return {"csv": biggest.filename, "csv_bytes": biggest.file_size, "columns": len(cols)}


def profile_csv(csv_path: Path) -> dict[str, Any]:
    """Row count, distinct establishments and case totals of one summary CSV (counts only)."""
    con = duckdb.connect()
    try:
        con.execute(
            "CREATE TABLE t AS SELECT * FROM read_csv(?, header = true, all_varchar = true, "
            "null_padding = true, ignore_errors = true, parallel = false)",
            [str(csv_path)],
        )
        cols = {r[1].lower(): r[1] for r in con.execute("PRAGMA table_info('t')").fetchall()}

        def pick(cands: tuple[str, ...]) -> str | None:
            return next((cols[c] for c in cands if c in cols), None)

        out: dict[str, Any] = {"rows": con.execute("SELECT COUNT(*) FROM t").fetchone()[0]}
        key = [pick(c) for c in (config.NAME_COLUMN_CANDIDATES, config.STATE_COLUMN_CANDIDATES,
                                 config.ZIP_COLUMN_CANDIDATES)]
        if all(key):
            expr = " || '|' || ".join(f"coalesce(upper(trim(\"{k}\")), '')" for k in key)
            out["distinct_name_state_zip"] = con.execute(f"SELECT COUNT(DISTINCT {expr}) FROM t").fetchone()[0]
        for name, cands in COMPARE_SUMS.items():
            col = pick(cands)
            if col:
                v = con.execute(f'SELECT SUM(TRY_CAST("{col}" AS DOUBLE)) FROM t').fetchone()[0]
                out[name] = None if v is None else round(float(v), 2)
        return out
    finally:
        con.close()


def compare(official: dict[str, Any], copy: dict[str, Any]) -> dict[str, Any]:
    """Field-by-field difference, official minus copy, and whether they agree exactly."""
    diff = {}
    for k, v in official.items():
        c = copy.get(k)
        if isinstance(v, int | float) and isinstance(c, int | float):
            diff[k] = round(v - c, 2)
    return {"official": official, "copy": copy, "official_minus_copy": diff,
            "identical_counts": all(d == 0 for d in diff.values())}


def stash_copies(summary_dir: Path, years: list[int]) -> list[Path]:
    """Move the ita_summary_<year>.csv copies of `years` out of the loader's sight. Returns new paths.

    Only the refreshed years: a copy for any other year stays loaded and stays
    declared as a copy, so a partial refresh never passes for an official run.
    """
    dest = summary_dir / COPIES_DIRNAME
    moved = []
    for p in [summary_dir / f"ita_summary_{y}.csv" for y in sorted(years)]:
        if not p.exists():
            continue
        dest.mkdir(parents=True, exist_ok=True)
        target = dest / p.name
        shutil.move(str(p), str(target))
        moved.append(target)
    return moved


def region_commands(regions_dir: Path) -> list[list[str]]:
    """`region-summary` arguments that rebuild every committed region report from its own definition."""
    out = []
    for p in sorted(Path(regions_dir).glob("*.json")):
        r = json.loads(p.read_text())
        d = r.get("definition") or {}
        if not (r.get("region") and d.get("state") and d.get("zip3")):
            continue
        args = ["region-summary", "--name", r["region"], "--state", d["state"]]
        args += [a for z in d["zip3"] for a in ("--zip3", str(z))]
        args += [a for n in d.get("naics2", []) for a in ("--naics2", str(n))]
        out.append(args)
    return out


def official_sources(raw_dir: Path, years: dict[int, str], downloaded: dt.date,
                     dol: dict[str, str] | None = None) -> dict[str, Any]:
    """The new SOURCES.json. Keeps declared DOL entries unless `dol` replaces them."""
    old_path = raw_dir / "SOURCES.json"
    old = json.loads(old_path.read_text()) if old_path.exists() else {}
    old_kind = old.get("kind", "undeclared")
    files: dict[str, Any] = {}
    # ITA files for years not being refreshed keep their declaration (and their kind).
    for rel, meta in old.get("files", {}).items():
        m = re.fullmatch(r"ita_summary/ita_summary_(\d{4})\.(csv|zip)", rel)
        if m and int(m.group(1)) not in years:
            files[rel] = {**meta, "kind": meta.get("kind", old_kind)}
    # A copy still in place for an untouched year is loaded, so it must be declared.
    for p in sorted((raw_dir / "ita_summary").glob("ita_summary_*.csv")):
        rel = f"ita_summary/{p.name}"
        if rel not in files and int(p.stem.rsplit("_", 1)[-1]) not in years:
            files[rel] = {"kind": "third_party_copy", "note": "found in data/raw, not declared before"}
    for year, url in sorted(years.items()):
        files[f"ita_summary/ita_summary_{year}.zip"] = {
            "origin": url, "snapshot": snapshot_label(url, downloaded), "kind": "official",
            "note": f"downloaded from osha.gov on {downloaded.isoformat()}",
        }
    if dol is not None:
        for stem, url in dol.items():
            files[f"dol/OSHA_{stem}.zip"] = {"origin": url, "snapshot": downloaded.isoformat(), "kind": "official"}
    else:
        for rel, meta in old.get("files", {}).items():
            if rel.startswith("dol/") and meta.get("kind", old_kind) != "third_party_copy":
                files[rel] = {**meta, "kind": "official"}
    note = f"ITA Form 300A summary files downloaded from osha.gov ({downloaded.isoformat()})"
    if any(rel.startswith("dol/") for rel in files):
        note += "; DOL enforcement files from data.dol.gov"
    kinds = {f.get("kind") for f in files.values()}
    kind = "official" if kinds <= {"official"} else "third_party_copy"
    if kind != "official":
        note += "; some years are still third-party copies (see per-file kind)"
    return {"kind": kind, "note": note + ".", "files": files}


def _dol_has_table(db_path: Path) -> bool:
    if not db_path.exists():
        return False
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        return bool(con.execute(
            "SELECT COUNT(*) FROM information_schema.tables WHERE table_name = 'osha_inspection'"
        ).fetchone()[0])
    finally:
        con.close()


def _refresh_dol(raw_dir: Path, log: Callable[[str], None]) -> None:
    dol = raw_dir / "dol"
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    for stem, url in DOL_URLS.items():
        zpath = download_file(url, dol / f"OSHA_{stem}.zip", force=True)
        with tempfile.TemporaryDirectory(dir=dol) as tmp:
            extract_zip(zpath, Path(tmp))
            chunks = sorted(Path(tmp).rglob("*.csv"))
            if not chunks:
                raise RefreshError(f"{zpath.name} holds no CSV")
            target = dol / stem
            if target.exists():
                (dol / "previous").mkdir(exist_ok=True)
                shutil.move(str(target), str(dol / "previous" / f"{stem}-{stamp}"))
            target.mkdir(parents=True)
            for c in chunks:
                shutil.move(str(c), str(target / c.name))
        log(f"  DOL {stem}: {len(chunks)} CSV chunks -> {target}")


# ------------------------------------------------------------------ driver


def run(
    years: list[int] | None = None,
    *,
    refresh_dol: bool = False,
    train: bool = True,
    raw_dir: Path | None = None,
    processed_dir: Path | None = None,
    reports_dir: Path | None = None,
    db_path: Path | None = None,
    log: Callable[[str], None] = print,
    head: Callable[[str], int] | None = None,
    fetch: Callable[[str, Path], Path] | None = None,
    run_cli: Callable[[list[str]], None] | None = None,
) -> dict[str, Any]:
    """Everything in the module docstring. Returns what it found; raises RefreshError on a failed check."""
    raw_dir = Path(raw_dir or config.RAW_DIR)
    processed_dir = Path(processed_dir or config.PROCESSED_DIR)
    reports_dir = Path(reports_dir or config.REPORTS_DIR)
    db_path = Path(db_path or config.DB_PATH)
    explicit = bool(years)
    years = sorted(years or config.ITA_SUMMARY_URLS)
    unknown = [y for y in years if y not in config.ITA_SUMMARY_URLS]
    if unknown:
        raise RefreshError(f"No URL configured for {unknown}; add it to ITA_SUMMARY_URLS in config.py")
    urls = {y: config.ITA_SUMMARY_URLS[y] for y in years}
    fetch = fetch or (lambda url, dest: download_file(url, dest))
    today = dt.date.today()
    t0 = time.monotonic()

    def _cli(args: list[str]) -> None:
        cmd = [sys.executable, "-m", "nextrecordable.cli", "--db", str(db_path), *args]
        log(f"$ nextrecordable {' '.join(args)}")
        subprocess.run(cmd, check=True)

    run_cli = run_cli or _cli

    # 1. URLs
    labels = {f"ITA {y}": u for y, u in urls.items()}
    if refresh_dol:
        labels |= {f"DOL {k}": u for k, u in DOL_URLS.items()}
    status = check_urls(labels, head=head)
    for label, s in status.items():
        log(f"  {label:16s} {s}  {labels[label]}")
    # A pending year (config.ITA_SUMMARY_PENDING_YEARS) whose file is not posted yet is skipped on a
    # default run, so the other years still refresh. Named with --year, it stops the run like any other.
    not_posted = [] if explicit else [
        y for y in years
        if y in config.ITA_SUMMARY_PENDING_YEARS and status.get(f"ITA {y}") in NOT_POSTED_STATUSES
    ]
    for y in not_posted:
        log(f"  WARNING: CY {y} is not posted yet at {urls[y]} (HTTP {status[f'ITA {y}']}); skipping it. "
            "The address is unconfirmed: see DATA-GAPS.md.")
        del urls[y]
    years = [y for y in years if y not in not_posted]
    skipped = {f"ITA {y}" for y in not_posted}
    dead = [k for k, s in status.items() if k not in skipped and not (isinstance(s, int) and s < 400)]
    if dead:
        raise RefreshError(
            f"Unreachable: {', '.join(dead)}. A 403 on every URL means osha.gov is refusing this network; "
            "otherwise fix the URL from https://www.osha.gov/itadata in nextrecordable/config.py."
        )

    # 2-3. download and check
    summary_dir = raw_dir / "ita_summary"
    checked: dict[int, dict[str, Any]] = {}
    for y, url in urls.items():
        dest = summary_dir / f"ita_summary_{y}.zip"
        log(f"Downloading {y} ...")
        fetch(url, dest)
        checked[y] = verify_zip(dest) | {"bytes": dest.stat().st_size}
        year_dir = processed_dir / "ita_summary" / str(y)
        if year_dir.exists():
            shutil.rmtree(year_dir)          # `load` reuses this extract, so it must be this zip's
        extract_zip(dest, year_dir)
        log(f"  ok: {checked[y]['csv']} ({checked[y]['csv_bytes']:,} bytes uncompressed)")

    # 4. compare with the copies they replace
    comparison: dict[str, Any] = {"generated": today.isoformat(), "years": {}}
    for y in years:
        copy_csv = summary_dir / f"ita_summary_{y}.csv"
        if not copy_csv.exists():
            continue
        off_csv = find_csv(processed_dir / "ita_summary" / str(y))
        comparison["years"][str(y)] = compare(profile_csv(off_csv), profile_csv(copy_csv))
        comparison["years"][str(y)]["official_snapshot"] = snapshot_label(urls[y], today)
        c = comparison["years"][str(y)]
        log(f"  {y}: official {c['official']['rows']:,} rows vs copy {c['copy']['rows']:,}"
            f"{'' if c['identical_counts'] else '  (differs)'}")
    if comparison["years"]:
        reports_dir.mkdir(parents=True, exist_ok=True)
        (reports_dir / "official_vs_copy.json").write_text(json.dumps(comparison, indent=2) + "\n")

    # 5. move the copies aside
    moved = stash_copies(summary_dir, years)
    for p in moved:
        log(f"  moved copy aside: {p}")

    # 6. DOL
    if refresh_dol:
        _refresh_dol(raw_dir, log)

    # 7. declare
    manifest = raw_dir / "SOURCES.json"
    if manifest.exists():
        shutil.copy2(manifest, raw_dir / "SOURCES.previous.json")
    sources = official_sources(raw_dir, urls, today, DOL_URLS if refresh_dol else None)
    manifest.write_text(json.dumps(sources, indent=2) + "\n")
    log(f"  wrote {manifest} ({len(sources['files'])} files, kind {sources['kind']})")

    # 8. rebuild
    if train:
        run_cli(["load"])
        dol_dir = raw_dir / "dol"
        if refresh_dol or not _dol_has_table(db_path):
            from .enforcement import find_dol_files

            insp, viol = find_dol_files(dol_dir)
            if insp and viol:
                run_cli(["load-enforcement", "--inspection", str(dol_dir / "inspection"),
                         "--violation", str(dol_dir / "violation")])
            else:
                log("  WARNING: no DOL files; rerun with --refresh-dol for enforcement features")
        run_cli(["build"])
        run_cli(["sanity"])
        run_cli(["train"])
        run_cli(["falsify"])
        run_cli(["validate"])
        run_cli(["broker-docs"])
        for args in region_commands(reports_dir / "regions"):
            run_cli(args)
        run_cli(["findings"])

    minutes = (time.monotonic() - t0) / 60
    if train:
        log(f"Done in {minutes:.0f} min. Reports, broker docs, FINDINGS.md and the README now carry the new "
            "numbers. Next: `make push-official` commits them (never data/) to a new branch and pushes it.")
    else:
        log(f"Done in {minutes:.0f} min. Files are downloaded, checked and declared; rerun without --no-train "
            "to rebuild.")
    return {"status": status, "checked": checked, "comparison": comparison,
            "moved_copies": [str(p) for p in moved], "sources": sources, "skipped_not_posted": not_posted}


# ------------------------------------------------------------------ publishing the results

PUBLISH_PATHS = ("reports", "docs/broker", "FINDINGS.md", "README.md")


def push_official(root: Path = Path("."), *, branch: str | None = None, check: bool = True,
                  git: Callable[[list[str]], str] | None = None,
                  run_tests: Callable[[], int] | None = None, log: Callable[[str], None] = print) -> str:
    """Commit the regenerated results to a new branch and push it. Returns the branch name.

    Refuses unless reports/metrics.json says every input file is official and the
    document tests pass, so a half-finished run never leaves the machine. Commits
    only PUBLISH_PATHS; data/ is gitignored and never staged.
    """
    root = Path(root)

    def _git(args: list[str]) -> str:
        return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout

    git = git or _git
    kind = (json.loads((root / "reports" / "metrics.json").read_text()).get("data_provenance") or {}).get("kind")
    if kind != "official":
        raise RefreshError(f"reports/metrics.json says the inputs are '{kind}', not official; "
                           "run `nextrecordable refresh-official` first.")
    if check:
        def _tests() -> int:
            return subprocess.run([sys.executable, "-m", "pytest", "-q", "tests/test_docs.py",
                                   "tests/test_findings.py", "tests/test_broker.py"], cwd=root).returncode

        if (run_tests or _tests)() != 0:
            raise RefreshError("The document tests failed; nothing was committed. Their output says which file "
                               "disagrees with reports/.")
    branch = branch or f"official-osha-data-{dt.date.today():%Y%m%d}"
    git(["checkout", "-b", branch])
    git(["add", "--", *PUBLISH_PATHS])
    if not git(["diff", "--cached", "--name-only"]).strip():
        raise RefreshError("Nothing changed in reports/, docs/broker/, FINDINGS.md or README.md.")
    git(["commit", "-m", "Rerun on official OSHA ITA files\n\nreports/, docs/broker/, FINDINGS.md and the "
         "README regenerated by `nextrecordable refresh-official`."])
    git(["push", "-u", "origin", branch])
    log(f"Pushed {branch}. Open a pull request from it, or tell Claude it is pushed.")
    return branch
