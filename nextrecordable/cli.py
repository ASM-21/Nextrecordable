"""Command-line interface.

    nextrecordable run-all              download -> load -> build -> sanity -> train
    nextrecordable refresh-official     swap third-party ITA copies for osha.gov files, then retrain
    nextrecordable download summary [--year 2024 ...]
    nextrecordable load
    nextrecordable load-enforcement --inspection osha_inspection.csv --violation osha_violation.csv
    nextrecordable build
    nextrecordable sanity
    nextrecordable train
    nextrecordable validate             buyer evidence: gains table, calibration by segment, rate level
    nextrecordable broker-docs          docs/broker/: one-pager, validation evidence, sample report
    nextrecordable demo-pack --state PA --zip3 180   real-site PDFs for a meeting (gitignored)
    nextrecordable serve
    nextrecordable filing-check --employees 85 --naics 332710   must this site file Form 300A?
    nextrecordable accounts list | issue EMAIL --tier pro | reissue ID | set-tier ID TIER | deactivate ID
    nextrecordable explore | query "SQL"

Global options: --db PATH (default data/nextrecordable.duckdb).
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from . import config
from .download import download_ita_case_detail, download_ita_summary
from .load import connect, load_all_summary

app = typer.Typer(no_args_is_help=True, add_completion=False, help="Establishment injury risk from OSHA data.")
download_app = typer.Typer(no_args_is_help=True)
app.add_typer(download_app, name="download", help="Download raw files from OSHA.")
accounts_app = typer.Typer(no_args_is_help=True)
app.add_typer(accounts_app, name="accounts", help="Customer accounts and API keys (data/accounts.sqlite).")
console = Console()
# The panel looks at most ten years back for "years since last inspection".
ENFORCEMENT_SINCE_YEAR = 2006
STATE: dict[str, Path] = {"db": config.DB_PATH}


@app.callback()
def main(db: Annotated[Path, typer.Option("--db", help="DuckDB file")] = config.DB_PATH) -> None:
    STATE["db"] = db


def _con(read_only: bool = False):
    return connect(STATE["db"], read_only=read_only)


@download_app.command("summary")
def download_summary(
    year: Annotated[list[int] | None, typer.Option("--year", "-y", help="Year(s); default all")] = None,
    force: Annotated[bool, typer.Option("--force")] = False,
):
    """ITA Form 300A summary files."""
    paths = download_ita_summary(years=year or None, force=force)  # no --year: a pending year may be skipped
    console.print(f"[green]{len(paths)} files in {config.RAW_DIR / 'ita_summary'}[/green]")


@download_app.command("case-detail")
def download_case_detail(
    year: Annotated[list[int] | None, typer.Option("--year", "-y")] = None,
    force: Annotated[bool, typer.Option("--force")] = False,
):
    """ITA Form 300/301 case detail files (2023+)."""
    paths = download_ita_case_detail(years=year or sorted(config.ITA_CASE_DETAIL_URLS), force=force)
    console.print(f"[green]{len(paths)} files[/green]")


@app.command()
def load():
    """Extract downloaded ITA zips and load them (all columns as text)."""
    with _con() as con:
        counts = load_all_summary(con)
    console.print(f"[green]{sum(counts.values()):,} rows across {len(counts)} years -> {STATE['db']}[/green]")


@app.command("load-enforcement")
def load_enforcement(
    inspection: Annotated[Path, typer.Option(help="DOL osha_inspection CSV, or a directory of chunk CSVs")],
    violation: Annotated[Path, typer.Option(help="DOL osha_violation CSV, or a directory of chunk CSVs")],
    since_year: Annotated[int, typer.Option(help="Keep inspections opened in this year or later")] = ENFORCEMENT_SINCE_YEAR,
):
    """Load DOL enforcement CSVs (bulk files from data.dol.gov; see DATA-GAPS.md)."""
    from .enforcement import load_inspection_csv, load_violation_csv

    with _con() as con:
        n_i = load_inspection_csv(con, inspection, since_year=since_year)
        n_v = load_violation_csv(con, violation, inspection_table="osha_inspection")
    console.print(f"[green]{n_i:,} inspections, {n_v:,} violations[/green]")


@app.command()
def build(
    no_enforcement: Annotated[bool, typer.Option("--no-enforcement")] = False,
    reuse_links: Annotated[bool, typer.Option("--reuse-links", help="Keep existing inspection links")] = False,
):
    """Canonical view, keys, panel, match directory (and enforcement if loaded)."""
    from . import provenance
    from .pipeline import build as run_build

    with _con() as con:
        prov = provenance.record(con, config.RAW_DIR)
        console.print(f"  data provenance: {prov['kind']}")
        out = run_build(con, enforcement=False if no_enforcement else None, reuse_links=reuse_links)
    for k, v in out.items():
        console.print(f"  {k}: {v}")


def _print_gates(gates) -> bool:
    t = Table("gate", "status", "value", "rule")
    colors = {"pass": "green", "warn": "yellow", "fail": "red", "skip": "dim"}
    for g in gates:
        val = "" if g.value is None else (f"{g.value:,.3f}" if isinstance(g.value, float) else f"{g.value:,}")
        t.add_row(g.name, f"[{colors[g.status]}]{g.status}[/]", val, g.rule)
    console.print(t)
    return not any(g.status == "fail" for g in gates)


@app.command()
def sanity(min_rows_per_year: Annotated[int, typer.Option()] = 1_000):
    """Data gates. Exits 1 if any gate fails."""
    from .sanity import run_gates

    with _con(read_only=True) as con:
        ok = _print_gates(run_gates(con, min_rows_per_year=min_rows_per_year))
    raise typer.Exit(0 if ok else 1)


@app.command()
def train(
    rounds: Annotated[int, typer.Option(help="Max boosting rounds")] = 500,
    panel: Annotated[str | None, typer.Option(help="Panel table (default: enforced if built)")] = None,
):
    """Train, save the model, score every establishment, write reports/."""
    from .pipeline import train as run_train

    with _con() as con:
        result = run_train(con, model_dir=config.MODEL_DIR, reports_dir=config.REPORTS_DIR,
                           panel_table=panel, num_boost_round=rounds)
    console.print(f"[green]Model -> {config.MODEL_DIR}; report -> {config.REPORTS_DIR / 'METRICS.md'}[/green]")
    tb = result.metrics.get("test_binary", {})
    console.print(f"  test year {result.test_year}: AUC {tb.get('auc', float('nan')):.3f} "
                  f"(size+NAICS baseline {tb.get('baseline_auc', float('nan')):.3f})")


@app.command("run-all")
def run_all(
    skip_download: Annotated[bool, typer.Option("--skip-download")] = False,
    rounds: Annotated[int, typer.Option()] = 500,
    force: Annotated[bool, typer.Option("--force", help="Train even if a sanity gate fails")] = False,
):
    """Everything: download, load, (DOL files in data/raw/dol/), build, sanity, train."""
    from .enforcement import find_dol_files, load_inspection_csv, load_violation_csv
    from .pipeline import build as run_build
    from .pipeline import train as run_train
    from .sanity import run_gates

    if not skip_download:
        download_ita_summary()  # every configured year; a pending year not yet posted is skipped
    with _con() as con:
        counts = load_all_summary(con)
        console.print(f"Loaded {sum(counts.values()):,} ITA rows across {len(counts)} years")
        dol = config.RAW_DIR / "dol"
        insp, viol = find_dol_files(dol)
        if insp and viol:
            load_inspection_csv(con, insp, since_year=ENFORCEMENT_SINCE_YEAR)
            load_violation_csv(con, viol, inspection_table="osha_inspection")
            console.print(f"Loaded DOL enforcement files from {dol}")
        else:
            console.print(f"[yellow]No DOL files in {dol}; training without enforcement features[/yellow]")
        from . import provenance

        console.print(f"Data provenance: {provenance.record(con, config.RAW_DIR)['kind']}")
        run_build(con)
        ok = _print_gates(run_gates(con))
        if not ok and not force:
            console.print("[red]A sanity gate failed; fix the data or rerun with --force.[/red]")
            raise typer.Exit(1)
        run_train(con, model_dir=config.MODEL_DIR, reports_dir=config.REPORTS_DIR, num_boost_round=rounds)
    console.print(f"[green]Done. Read {config.REPORTS_DIR / 'METRICS.md'}, then `nextrecordable serve`.[/green]")


@app.command("refresh-official")
def refresh_official(
    year: Annotated[list[int] | None, typer.Option("--year", "-y", help="Year(s); default all configured")] = None,
    refresh_dol: Annotated[bool, typer.Option("--refresh-dol", help="Also re-download the DOL enforcement files")] = False,
    no_train: Annotated[bool, typer.Option("--no-train", help="Download, check and declare only")] = False,
    skip_checks: Annotated[bool, typer.Option("--skip-checks", help="Skip the disk and memory check")] = False,
):
    """Replace third-party ITA copies with osha.gov's files, declare them official, retrain (DATA-GAPS.md)."""
    import subprocess

    from .refresh import RefreshError, preflight
    from .refresh import run as run_refresh

    try:
        if not skip_checks:
            for warning in preflight(STATE["db"].parent, refresh_dol=refresh_dol, train=not no_train):
                console.print(f"[yellow]{warning}[/yellow]")
        run_refresh(year, refresh_dol=refresh_dol, train=not no_train, db_path=STATE["db"], log=console.print)
    except RefreshError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc
    except subprocess.CalledProcessError as exc:
        console.print(f"[red]Step failed: {' '.join(exc.cmd[3:])}. Fix it, then rerun; downloads are kept.[/red]")
        raise typer.Exit(1) from exc


@app.command("push-official")
def push_official_cmd(
    branch: Annotated[str | None, typer.Option(help="Branch name (default official-osha-data-<date>)")] = None,
):
    """After refresh-official: commit reports/, docs/broker/, FINDINGS.md and README.md to a new branch and push."""
    import subprocess

    from .refresh import RefreshError, push_official

    try:
        push_official(Path("."), branch=branch, log=console.print)
    except RefreshError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc
    except subprocess.CalledProcessError as exc:
        console.print(f"[red]git {' '.join(exc.cmd[1:])} failed: {(exc.stderr or '').strip()}[/red]")
        raise typer.Exit(1) from exc


@app.command()
def report():
    """Rewrite reports/metrics.json and METRICS.md from the saved model (no retraining)."""
    from .models.baseline import load_model
    from .pipeline import write_reports

    with _con() as con:
        write_reports(con, load_model(config.MODEL_DIR), config.REPORTS_DIR)
    console.print(f"[green]{config.REPORTS_DIR / 'METRICS.md'}[/green]")


@app.command()
def falsify(
    skip_retrain: Annotated[bool, typer.Option("--skip-retrain", help="Skip retraining on earlier test years")] = False,
):
    """Try to break the headline metrics; write reports/falsification.json."""
    from .falsify import run
    from .models.baseline import load_model

    with _con() as con:
        rep = run(con, load_model(config.MODEL_DIR), out_path=config.REPORTS_DIR / "falsification.json",
                  retrain_years=not skip_retrain)
    console.print(f"[green]{config.REPORTS_DIR / 'falsification.json'}[/green]: "
                  f"{len(rep['size_bands']['bands'])} size bands, {len(rep['other_years'])} extra test years")


@app.command()
def validate():
    """Gains table, calibration by size and sector, rate level check -> reports/validation.json."""
    from .models.baseline import load_model
    from .validation import run

    with _con(read_only=True) as con:
        rep = run(con, load_model(config.MODEL_DIR), out_path=config.REPORTS_DIR / "validation.json")
    top = rep["holdout"]["gains_by_expected_cases"][0]
    console.print(f"[green]{config.REPORTS_DIR / 'validation.json'}[/green]: top tenth by expected cases holds "
                  f"{100 * (top['share_of_cases'] or 0):.1f}% of next year's cases")


@app.command("broker-docs")
def broker_docs_cmd(
    out: Annotated[Path, typer.Option(help="Output folder")] = Path("docs/broker"),
):
    """Rewrite the broker one-pager, validation evidence and sample report from reports/*.json."""
    from .broker_docs import write_all

    for path in write_all(config.REPORTS_DIR, out):
        console.print(f"[green]{path}[/green]")


@app.command()
def findings(
    root: Annotated[Path, typer.Option(help="Repository root holding FINDINGS.md and README.md")] = Path("."),
):
    """Rewrite FINDINGS.md and the README's status line and results from reports/*.json."""
    from .findings import write_all

    for path in write_all(config.REPORTS_DIR, root):
        console.print(f"[green]{path}[/green]")


@app.command("demo-pack")
def demo_pack(
    state: Annotated[str | None, typer.Option(help="Two-letter state of the territory")] = None,
    zip3: Annotated[list[str] | None, typer.Option("--zip3", help="ZIP prefix of the territory (repeat)")] = None,
    naics2: Annotated[list[str], typer.Option("--naics2", help="NAICS sector (repeat)")] = ["31", "32", "33"],  # noqa: B006
    key: Annotated[list[str] | None, typer.Option("--key", help="Specific establishment keys instead (repeat)")] = None,
    employees_min: Annotated[int, typer.Option(help="Smallest site")] = 50,
    employees_max: Annotated[int, typer.Option(help="Largest site")] = 500,
    out: Annotated[Path | None, typer.Option(help="Folder (default reports/examples/demo-<date>)")] = None,
    book_size: Annotated[int, typer.Option(help="Accounts in the sample book from the territory (0 skips it)")] = 40,
):
    """Risk and SST PDFs for real establishments, one per risk band, plus a sample book of the territory scored
    the way an upload is (ranked spreadsheet, book summary, renewal sheets). For a meeting: gitignored, not for
    sending."""
    from datetime import date

    from . import sst
    from .demo import book_index_lines, pick_book, pick_sites, write_book, write_pack
    from .models.baseline import load_model
    from .report import ensure_scores

    if not key and not (state and zip3):
        raise typer.BadParameter("Give --state and at least one --zip3, or --key.")
    result = load_model(config.MODEL_DIR)
    out = out or config.REPORTS_DIR / "examples" / f"demo-{date.today().isoformat()}"
    with _con() as con:
        ensure_scores(con, result)
        if not con.execute("SELECT COUNT(*) FROM information_schema.tables WHERE table_name = 'sst_position'"
                           ).fetchone()[0]:
            sst.build_sst_table(con, panel_table=result.panel_table)
        if key:
            keys = list(key)
        else:
            sites = pick_sites(con, state=state, zip3=zip3, naics2=naics2, employees_min=employees_min,
                               employees_max=employees_max, panel_table=result.panel_table)
            if not sites:
                console.print("[yellow]No establishment in that territory meets the filters; widen them.[/yellow]")
                raise typer.Exit(1)
            keys = [s["estab_key"] for s in sites]
        index = write_pack(con, result, keys, out)
        book_keys = (pick_book(con, state=state, zip3=zip3, size=book_size, panel_table=result.panel_table)
                     if state and zip3 and book_size > 0 else [])
        if book_keys:
            book_out = write_book(con, result, book_keys, out)
            index.write_text(index.read_text() + "\n".join(book_index_lines(book_out)))
    console.print(f"[green]{index}[/green] ({len(keys)} establishments"
                  f"{f', sample book of {len(book_keys)}' if book_keys else ''}). Internal: names real establishments.")


@app.command("region-summary")
def region_summary_cmd(
    name: Annotated[str, typer.Option(help="Label, e.g. 'Lehigh Valley, PA'")],
    state: Annotated[str, typer.Option(help="Two-letter state")],
    zip3: Annotated[list[str], typer.Option("--zip3", help="ZIP prefix (repeat)")],
    naics2: Annotated[list[str], typer.Option("--naics2", help="NAICS sector (repeat)")] = ["31", "32", "33"],  # noqa: B006
):
    """Aggregate SST positions for a region (counts only) -> reports/regions/<name>.json and .md."""
    from .region import region_summary, write

    with _con(read_only=True) as con:
        summary = region_summary(con, name=name, state=state.upper(), zip3=zip3, naics2=naics2)
    _j, m = write(summary, config.REPORTS_DIR / "regions")
    console.print(f"[green]{m}[/green] ({summary['in_comparison']} establishments compared)")


@app.command("synthetic-baseline")
def synthetic_baseline(
    n: Annotated[int, typer.Option(help="Synthetic establishments")] = 3000,
):
    """Run the whole pipeline on synthetic fixtures; write reports/synthetic_baseline.json.

    METRICS.md compares the real run with this file. Everything it writes is
    marked synthetic.
    """
    import json
    import tempfile

    import duckdb

    from . import provenance
    from .enforcement import load_inspection_csv, load_violation_csv
    from .load import load_summary_csv
    from .pipeline import build as run_build
    from .pipeline import train as run_train

    try:
        from tests.synthetic import build_synthetic_dataset
        from tests.synthetic_enforcement import build_synthetic_enforcement
    except ImportError as exc:
        raise typer.BadParameter("Run from a source checkout: the generators live in tests/.") from exc
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        con = duckdb.connect(str(root / "synthetic.duckdb"))
        for year, path in build_synthetic_dataset(root / "ita", n_establishments=n).items():
            load_summary_csv(path, year, con)
        insp, viol = build_synthetic_enforcement(root / "dol", n_establishments=n)
        load_inspection_csv(con, insp)
        load_violation_csv(con, viol)
        provenance.declare(con, "synthetic", "tests/synthetic.py and tests/synthetic_enforcement.py")
        run_build(con)
        run_train(con, model_dir=root / "model", reports_dir=root / "reports", num_boost_round=300,
                  gate_kwargs={"min_rows_per_year": 100})
        payload = json.loads((root / "reports" / "metrics.json").read_text())
        con.close()
    config.REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    out = config.REPORTS_DIR / "synthetic_baseline.json"
    out.write_text(json.dumps(payload, indent=2))
    console.print(f"[yellow]SYNTHETIC[/yellow] baseline -> {out}")


@app.command()
def serve(
    host: Annotated[str, typer.Option()] = "127.0.0.1",
    port: Annotated[int, typer.Option()] = 8000,
):
    """Run the API (one process per database file)."""
    import os

    import uvicorn

    os.environ.setdefault("NEXTRECORDABLE_DB_PATH", str(STATE["db"]))
    uvicorn.run(f"{__package__}.api:build_app_from_env", host=host, port=port, factory=True, workers=1)


@app.command("filing-check")
def filing_check_cmd(
    employees: Annotated[int | None, typer.Option(help="People employed at the site at any time this year")] = None,
    naics: Annotated[str | None, typer.Option(help="The site's NAICS code")] = None,
    employer: Annotated[str, typer.Option(help="private, state_local or federal")] = "private",
    company_max: Annotated[int | None, typer.Option(
        "--company-max", help="Most employees the whole company had at one time")] = None,
    notified: Annotated[bool, typer.Option("--notified", help="OSHA asked in writing")] = False,
):
    """Must this establishment submit Form 300A (and 300/301) to OSHA? 29 CFR 1904.41."""
    from . import filing_check

    try:
        a = filing_check.check(employees, naics, employer=employer, company_max_at_once=company_max,
                               osha_notified=notified)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    console.print(f"[bold]{a['headline']}[/bold]")
    for line in a["reasons"]:
        console.print(f"- {line}")
    if a["submit"]:
        console.print("Submit: " + "; ".join(a["submit"]) + f". Where: {a['where']}")
    console.print(f"[dim]{a['disclaimer']}[/dim]")


@app.command()
def explore():
    """Row counts by year and the largest NAICS groups in the latest year."""
    with _con(read_only=True) as con:
        t = Table("year", "rows", "establishments")
        for y, n, k in con.execute(
            "SELECT year, COUNT(*), COUNT(DISTINCT estab_key) FROM ita_panel GROUP BY 1 ORDER BY 1"
        ).fetchall():
            t.add_row(str(y), f"{n:,}", f"{k:,}")
        console.print(t)
        t2 = Table("naics_4", "establishments", "median TCR")
        for code, n, med in con.execute(
            """SELECT naics_4, COUNT(*), median(tcr) FROM ita_panel
               WHERE year = (SELECT max(year) FROM ita_panel) AND naics_4 <> ''
               GROUP BY 1 ORDER BY 2 DESC LIMIT 15"""
        ).fetchall():
            t2.add_row(code, f"{n:,}", "" if med is None else f"{med:.2f}")
        console.print(t2)


@app.command()
def query(sql: Annotated[str, typer.Argument(help="SQL to run (read-only)")]):
    """Run an ad-hoc read-only query."""
    with _con(read_only=True) as con:
        res = con.execute(sql)
        rows = res.fetchall()
        t = Table(*[d[0] for d in res.description])
        for row in rows[:200]:
            t.add_row(*[str(x) for x in row])
        console.print(t)
        if len(rows) > 200:
            console.print(f"[dim](first 200 of {len(rows):,} rows)[/dim]")


# ---------------------------------------------------------------- accounts

AccountsDb = Annotated[
    Path | None,
    typer.Option("--accounts-db", help="Accounts file (default: NEXTRECORDABLE_ACCOUNTS_DB, else accounts.sqlite "
                 "beside the DuckDB file, the same file the server uses)"),
]
Send = Annotated[bool, typer.Option("--send/--print", help="Email the key with the configured mailer, "
                                    "or print it here once")]


def _accounts_path(path: Path | None) -> Path:
    import os

    if path is None:
        path = Path(os.environ.get("NEXTRECORDABLE_ACCOUNTS_DB") or STATE["db"].parent / "accounts.sqlite")
    return path


def _store(path: Path | None):
    from .accounts import AccountStore

    return AccountStore(_accounts_path(path))


def _account(store, account_id: int):
    acct = store.find(account_id)
    if acct is None:
        console.print(f"[red]No account {account_id}.[/red] `nextrecordable accounts list` shows the ids.")
        raise typer.Exit(1)
    return acct


def _deliver(acct, key: str, send: bool) -> None:
    """Email the key (the same message a Stripe checkout sends) or print it once."""
    import os

    from .mailer import key_email, mailer_from_env

    if send:
        portal = (os.environ.get("NEXTRECORDABLE_STRIPE_PORTAL_URL") or "").strip() or None
        subject, body = key_email(acct.limits["name"], key,
                                  os.environ.get("NEXTRECORDABLE_BASE_URL", "http://127.0.0.1:8000"),
                                  portal if acct.stripe_customer else None)
        where = mailer_from_env().send(acct.email, subject, body)
        console.print(f"Key emailed to {acct.email} ({where}). Prefix {acct.key_prefix}.")
    else:
        console.print("API key (shown once; only its hash is stored):")
        print(key)


@accounts_app.command("list")
def accounts_list(accounts_db: AccountsDb = None):
    """Every account: tier, key prefix, active, Stripe customer, this month's usage."""
    store = _store(accounts_db)
    rows = store.list_accounts()
    t = Table("id", "email", "tier", "key", "active", "stripe customer", "used this month", "created")
    for r in rows:
        limit = store.get(r["id"]).limits.get("monthly_lookups")
        used = f"{r['lookups_this_month']:,}" + ("" if limit is None else f" / {limit:,}")
        t.add_row(str(r["id"]), r["email"], r["tier"], r["key_prefix"] + "...", "yes" if r["active"] else "no",
                  r["stripe_customer"] or "", used, r["created_at"][:10])
    # Piped or redirected output gets full-width rows instead of cells cut to 80 columns.
    out = console if console.is_terminal else Console(width=200)
    out.print(t)
    out.print(f"{len(rows)} account(s)")


@accounts_app.command("issue")
def accounts_issue(
    email: Annotated[str, typer.Argument(help="Customer email")],
    tier: Annotated[str, typer.Option(help="free, pro, team or enterprise (data/tiers.json)")] = "pro",
    send: Send = False,
    accounts_db: AccountsDb = None,
):
    """New account outside Stripe (a pilot, an invoice customer). Prints or emails the key."""
    from .accounts import load_tiers

    if tier not in load_tiers():
        console.print(f"[red]Unknown tier {tier!r}.[/red] Tiers: {', '.join(load_tiers())}")
        raise typer.Exit(1)
    if "@" not in email:
        console.print(f"[red]{email!r} is not an email address.[/red]")
        raise typer.Exit(1)
    store = _store(accounts_db)
    others = [r for r in store.list_accounts() if r["email"] == email.strip().lower() and r["active"]]
    if others:
        console.print(f"[yellow]Note:[/yellow] {email} already has active account(s) "
                      f"{', '.join(str(r['id']) for r in others)}. Use `reissue` to replace a lost key instead.")
    acct, key = store.create(email, tier)
    console.print(f"Account {acct.id}: {acct.email}, {acct.limits['name']}.")
    _deliver(acct, key, send)


@accounts_app.command("reissue")
def accounts_reissue(
    account_id: Annotated[int, typer.Argument(help="Account id from `accounts list`")],
    send: Send = False,
    accounts_db: AccountsDb = None,
):
    """Replace a lost or leaked key. Tier, usage and Stripe link stay; the old key stops working now."""
    store = _store(accounts_db)
    old = _account(store, account_id)
    if not old.active:
        console.print(f"[yellow]Account {account_id} is deactivated;[/yellow] the new key will not work until "
                      f"`nextrecordable accounts reactivate {account_id}`.")
    acct, key = store.rotate_key(account_id)
    console.print(f"Account {acct.id}: old key {old.key_prefix}... no longer works.")
    _deliver(acct, key, send)


@accounts_app.command("set-tier")
def accounts_set_tier(
    account_id: Annotated[int, typer.Argument()],
    tier: Annotated[str, typer.Argument(help="free, pro, team or enterprise")],
    accounts_db: AccountsDb = None,
):
    """Move an account to another tier (the key does not change)."""
    from .accounts import load_tiers

    if tier not in load_tiers():
        console.print(f"[red]Unknown tier {tier!r}.[/red] Tiers: {', '.join(load_tiers())}")
        raise typer.Exit(1)
    store = _store(accounts_db)
    before = _account(store, account_id)
    store.set_tier(account_id, tier)
    console.print(f"Account {account_id}: {before.tier} -> {tier}.")


@accounts_app.command("deactivate")
def accounts_deactivate(account_id: Annotated[int, typer.Argument()], accounts_db: AccountsDb = None):
    """Stop an account's key from working (kept on file; `reactivate` undoes it)."""
    store = _store(accounts_db)
    _account(store, account_id)
    store.deactivate(account_id)
    console.print(f"Account {account_id} deactivated.")


@accounts_app.command("reactivate")
def accounts_reactivate(account_id: Annotated[int, typer.Argument()], accounts_db: AccountsDb = None):
    """Let a deactivated account's key work again."""
    store = _store(accounts_db)
    _account(store, account_id)
    store.reactivate(account_id)
    console.print(f"Account {account_id} active.")


@accounts_app.command("backup")
def accounts_backup(
    dest: Annotated[Path | None, typer.Argument(help="Folder for backups (default: backups/ beside the "
                                                "accounts file)")] = None,
    keep: Annotated[int, typer.Option(help="Keep this many newest backups in the folder; 0 keeps all")] = 14,
    accounts_db: AccountsDb = None,
):
    """Copy the accounts file safely while the server runs, check the copy, prune old copies.

    The accounts file is the one file a data refresh cannot rebuild. Copy the folder off the
    host too: a backup on the same disk does not survive the disk.
    """
    from .accounts import backup

    source = _accounts_path(accounts_db)
    try:
        done = backup(source, dest or source.parent / "backups", keep=keep)
    except (FileNotFoundError, RuntimeError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc
    console.print(f"Backed up {done.accounts} account(s) to {done.path}.", soft_wrap=True)
    if done.removed:
        console.print(f"Removed {len(done.removed)} older backup(s); kept the newest {keep}.")


@app.command("check-config")
def check_config(
    env_file: Annotated[Path | None, typer.Option("--env-file", help="Check this file (e.g. deploy/.env) "
                                                   "instead of the current environment")] = None,
    strict: Annotated[bool, typer.Option("--strict", help="Also exit 1 on any warning: the gate before "
                                         "taking real money (test-mode links, dry-run mail, placeholders)")]
    = False,
):
    """Check the account, Stripe and mail settings; exit 1 if the server would refuse to start.

    Run before a restart: `nextrecordable check-config --env-file deploy/.env`, or inside the
    container with `docker compose run --rm app nextrecordable check-config`. Before switching
    Stripe to live mode, run it with `--strict`: it passes only when nothing is left in test mode.
    """
    import os

    from .settings import config_check, read_env_file

    env = read_env_file(env_file) if env_file else dict(os.environ)
    errors, warnings = config_check(env)
    for e in errors:
        console.print(f"[red]error[/red]  {e}", soft_wrap=True)
    for w in warnings:
        console.print(f"[yellow]warn[/yellow]   {w}", soft_wrap=True)
    if errors:
        console.print(f"{len(errors)} error(s): the server will not start with these settings.")
        raise typer.Exit(1)
    if warnings and strict:
        console.print(f"{len(warnings)} warning(s) with --strict: not ready for real customers.")
        raise typer.Exit(1)
    console.print("Settings OK." if not warnings else
                  f"No errors, {len(warnings)} warning(s). Fine for testing; fix before real customers.")


if __name__ == "__main__":
    app()
