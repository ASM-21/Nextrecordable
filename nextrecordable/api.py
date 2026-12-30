"""FastAPI service: injury-risk lookups for single establishments and CSV books.

Endpoints
  GET  /              lookup page (static HTML, no build step)
  GET  /book          book upload page: ranked CSV, summary PDF, changes since an export
  GET  /book/template.csv  an example upload with every recognized column
  GET  /health        liveness + model summary
  GET  /filing-check  "Do I have to file my 300A electronically?" page for employers
  POST /filing-check  the same answer as JSON (29 CFR 1904.41; no key, no data lookup)
  POST /score         one establishment by name + state + ZIP (+ street)
  POST /score-batch   CSV upload (a broker's book), ranked by expected case rate, with a
                      book summary; ?format=csv returns the ranked spreadsheet
  POST /book-report-pdf  the book summary as a PDF (concentration, visit list, rising, inspected)
  POST /renewal-prep      one account's renewal sheet: the number, why, peers, SST, topics to raise
  POST /renewal-pdf       the same as a PDF (paid tiers)
  POST /book-renewals-pdf renewal sheets for every account renewing within ?days= (default 120), one PDF
  POST /book-changes      what changed since an earlier CSV export: new filings, band moves, inspections
  POST /score-pdf         the /score report as a PDF (broker leave-behind)
  POST /sst-exposure      position against OSHA's Site-Specific Targeting criteria (JSON)
  POST /sst-exposure-pdf  the same report as a PDF
  POST /sst-batch         CSV upload of many establishments -> SST positions (JSON, or CSV with ?format=csv)

Accounts (when the app is built with an AccountStore, as in production):
  GET  /pricing           tiers from data/tiers.json, Stripe Payment Links from env
  GET  /terms, /privacy, /refunds  draft legal pages (static/legal), pending legal review
  GET  /account           tier and this month's usage for the X-API-Key
  POST /account/recover   email a one-hour link that replaces a lost key
  POST /stripe/webhook    creates accounts and emails keys (billing.py)
Lookups (/score, /sst-exposure) work without a key, limited per client IP per
day; with a key they count against the tier's monthly quota. /score-batch and
/sst-exposure-pdf need a key on a tier that includes them. A book (the rows of an
upload) counts once a month across /score-batch, /book-report-pdf and /book-renewals-pdf.

Every response carries `data_notice`: null when the loaded files are OSHA's
own, otherwise a sentence saying they are third-party copies, undeclared or
synthetic (see provenance.py).

Concurrency: every request runs on its own DuckDB cursor and keeps its
matching rows in TEMP tables, which are private to that cursor. The shipped
version shared one connection and one set of tables across requests; under
16 concurrent clients it answered with the wrong establishment 18 times in
120. tests/test_api.py now runs concurrent lookups and checks every answer.

Run it:
    nextrecordable serve            (or: make serve)
It reads NEXTRECORDABLE_DB_PATH, NEXTRECORDABLE_MODEL_DIR and
NEXTRECORDABLE_PANEL_TABLE; `create_app(con, model)` is the test seam.
"""

from __future__ import annotations

import csv
import io
import logging
import os
import threading
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb
from fastapi import FastAPI, File, Header, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel, Field

from . import billing, book, coverage, filing_check, provenance, renewal, spreadsheet, sst
from .accounts import Account, AccountStore, QuotaExceeded, load_tiers
from .clientip import client_address, parse_trusted_proxies
from .mailer import Mailer, key_email, mailer_from_env, recovery_email
from .match import build_directory, match_rows, suggestions
from .models.baseline import TrainResult, load_model
from .normalize import state_code, zip5
from .report import STANDARD_CAVEATS, _clean, _table_exists, ensure_scores, risk_report, score_keys
from .report import render_pdf as render_risk_pdf
from .settings import ConfigError, config_check, stripe_link_tiers

log = logging.getLogger("nextrecordable")

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_BATCH_ROWS = 5_000
# One renewal sheet is two pages; 25 keeps a month of renewals in a file a producer will actually read.
MAX_RENEWAL_SHEETS = 25
ANONYMOUS_DAILY_LOOKUPS = 20
RECOVERY_DAILY_REQUESTS = 5
PAYMENT_LINK_ENV = "NEXTRECORDABLE_PAYMENT_LINK_{}"   # e.g. NEXTRECORDABLE_PAYMENT_LINK_PRO

COLUMN_ALIASES: dict[str, str] = {
    "name": "name", "company": "name", "company_name": "name", "business_name": "name",
    "establishment_name": "name", "employer": "name", "insured": "name", "named_insured": "name",
    "state": "state", "st": "state",
    "zip_code": "zip_code", "zip": "zip_code", "zipcode": "zip_code", "postal_code": "zip_code",
    "street_address": "street_address", "address": "street_address", "street": "street_address",
    "address_1": "street_address", "address1": "street_address",
    "city": "city",
    "renewal_date": "renewal_date", "renewal": "renewal_date", "x_date": "renewal_date", "xdate": "renewal_date",
    "expiration_date": "renewal_date", "expiration": "renewal_date", "exp_date": "renewal_date",
    "policy_expiration": "renewal_date", "policy_expiration_date": "renewal_date",
    # Optional: say whether an unmatched site had to file at all (coverage.py).
    "employees": "account_employees", "employee_count": "account_employees", "headcount": "account_employees",
    "ees": "account_employees", "number_of_employees": "account_employees", "num_employees": "account_employees",
    "naics": "account_naics", "naics_code": "account_naics", "naics_2022": "account_naics",
    "naics_2017": "account_naics",
}
REQUIRED_COLUMNS = ("name", "state", "zip_code")
# Made-up rows that show the layout; replace them with your own accounts.
BOOK_TEMPLATE = (
    "name,street_address,city,state,zip_code,renewal_date,employees,naics\r\n"
    "Example Fabrication LLC,100 Main St,Springfield,IL,62701,2027-03-01,85,332710\r\n"
    "Sample Logistics Inc,,Columbus,OH,43215,2027-06-15,,\r\n"
)


class FilingCheckRequest(BaseModel):
    employees: int | None = Field(None, ge=0, le=10_000_000, description=(
        "People employed at the establishment at any time in the calendar year, each counted once"))
    naics: str | None = Field(None, max_length=12, description="The establishment's NAICS code")
    employer: str = Field("private", description="private, state_local or federal")
    company_max_at_once: int | None = Field(None, ge=0, le=10_000_000, description=(
        "Most employees the whole company had at one time in the year (matters only at 10 or fewer)"))
    osha_notified: bool = Field(False, description="OSHA sent a written notice asking for this site's records")


class RecoverRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=254)


class ScoreRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=300, description="Establishment or company name")
    street_address: str | None = Field(None, max_length=300)
    city: str | None = Field(None, max_length=100)
    state: str = Field(..., min_length=2, max_length=30, description="Two-letter state code")
    zip_code: str = Field(..., min_length=3, max_length=12, description="ZIP or ZIP+4")


def book_digest(rows: list[dict[str, str]]) -> str:
    """The same book in any row order, with any renewal dates: name, state and ZIP of every row."""
    import hashlib

    def key(r: dict[str, str]) -> str:
        name = " ".join((r.get("name") or "").split()).lower()
        st, z = (r.get("state") or "").strip(), (r.get("zip_code") or "").strip()
        return f"{name}\t{state_code(st) or st.upper()}\t{zip5(z) or z}"

    keys = sorted(key(r) for r in rows)
    return hashlib.sha256("\n".join(keys).encode()).hexdigest()


def parse_upload(data: bytes) -> list[dict[str, str]]:
    """Parse a CSV upload into row dicts keyed by canonical column names."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise HTTPException(status_code=400, detail="CSV has no header row.")
    header = {}
    for raw in reader.fieldnames:
        key = (raw or "").strip().lower().replace(" ", "_").replace("-", "_")
        if key in COLUMN_ALIASES and COLUMN_ALIASES[key] not in header.values():
            header[raw] = COLUMN_ALIASES[key]
    missing = [c for c in REQUIRED_COLUMNS if c not in header.values()]
    if missing:
        raise HTTPException(
            status_code=400,
            detail=(f"CSV missing required column(s): {missing}. Required: name, state, "
                    "zip_code (zip and company also work). Optional: street_address, city, renewal_date, "
                    "employees, naics."),
        )
    rows = []
    for i, rec in enumerate(reader, start=1):
        if i > MAX_BATCH_ROWS:
            raise HTTPException(status_code=413, detail=f"Too many rows: the limit is {MAX_BATCH_ROWS:,} per upload.")
        rows.append({canon: (rec.get(raw) or "").strip() for raw, canon in header.items()})
    return rows


def create_app(
    con: duckdb.DuckDBPyConnection,
    model: TrainResult,
    *,
    panel_table: str | None = None,
    scores_table: str = "estab_scores",
    directory: str = "estab_directory",
    accounts: AccountStore | None = None,
    mailer: Mailer | None = None,
    env: dict[str, str] | None = None,
) -> FastAPI:
    """App bound to an open DuckDB connection and a trained model.

    Without `accounts` every endpoint is open (tests, local use). With it,
    keys, quotas and the Stripe webhook are enforced.
    """
    env = dict(os.environ if env is None else env)
    link_tiers: dict[str, str] = {}
    if accounts is not None:
        # Fail at startup, not at the first paid webhook (see settings.py).
        errors, warnings = config_check(env)
        for w in warnings:
            log.warning("config: %s", w)
        if errors:
            raise ConfigError("Fix these settings before starting the server:\n- " + "\n- ".join(errors))
        link_tiers = stripe_link_tiers(env)
    panel = panel_table or model.panel_table
    if not _table_exists(con, directory):
        build_directory(con, panel_table=panel, output=directory)
    ensure_scores(con, model, panel_table=panel, scores_table=scores_table)
    if not _table_exists(con, "sst_position"):
        sst.build_sst_table(con, panel_table=panel)
    data_notice = provenance.notice(con)

    app = FastAPI(
        title="nextrecordable",
        description="Establishment-level injury risk from OSHA's public injury and enforcement data.",
        version="0.2.0",
    )
    app.state.con = con
    app.state.model = model
    cursor_lock = threading.Lock()
    anon_lock = threading.Lock()
    anon_counts: dict[tuple[str, str], int] = defaultdict(int)
    mailer = mailer or (mailer_from_env(env) if accounts is not None else None)
    base_url = env.get("NEXTRECORDABLE_BASE_URL", "http://127.0.0.1:8000")
    portal_url = (env.get("NEXTRECORDABLE_STRIPE_PORTAL_URL") or "").strip() or None

    trusted_proxies = parse_trusted_proxies(env.get("NEXTRECORDABLE_TRUSTED_PROXIES"))

    def client_ip(request: Request) -> str:
        return client_address(request.client.host if request.client else None,
                              request.headers.get("x-forwarded-for", ""), trusted_proxies)

    def authorize(request: Request, key: str | None, *, units: int = 1, need: str | None = None,
                  book_rows: list[dict[str, str]] | None = None) -> Account | None:
        """Check the key and quota for a request. Returns the account, or None when anonymous."""
        if accounts is None:
            return None
        account = accounts.verify(key) if key else None
        if key and account is None:
            raise HTTPException(status_code=401, detail="Unknown or inactive API key.")
        if account is None:
            if need is not None:
                raise HTTPException(status_code=401, detail=f"An API key is required for {need}. See /pricing.")
            day = datetime.now(UTC).strftime("%Y-%m-%d")
            with anon_lock:
                prune(anon_counts, day)
                k = (client_ip(request), day)
                if anon_counts[k] + units > ANONYMOUS_DAILY_LOOKUPS:
                    raise HTTPException(status_code=429, detail=(
                        f"Free lookups without a key are limited to {ANONYMOUS_DAILY_LOOKUPS} a day. See /pricing."))
                anon_counts[k] += units
            return None
        limits = account.limits
        if need == "batch uploads" and units > (limits.get("batch_rows") or 0):
            raise HTTPException(status_code=403, detail=(
                f"The {limits['name']} tier allows batch uploads of up to {limits.get('batch_rows') or 0:,} rows."))
        if need == "PDF reports" and not limits.get("pdf_reports"):
            raise HTTPException(status_code=403, detail=f"The {limits['name']} tier does not include PDFs.")
        try:
            if book_rows is not None:
                accounts.meter_book(account, units, book_digest(book_rows))
            else:
                accounts.meter(account, units)
        except QuotaExceeded as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc
        return account

    def cursor():
        with cursor_lock:
            return con.cursor()

    @app.get("/book", response_class=HTMLResponse, include_in_schema=False)
    def book_page() -> HTMLResponse:
        # Browser front end for the three book endpoints, for producers who don't use the API docs.
        return HTMLResponse((Path(__file__).parent / "static" / "book.html").read_text())

    @app.get("/book/template.csv", include_in_schema=False)
    def book_template() -> Response:
        return Response(BOOK_TEMPLATE, media_type="text/csv",
                        headers={"Content-Disposition": 'attachment; filename="book-template.csv"'})

    @app.get("/filing-check", response_class=HTMLResponse, include_in_schema=False)
    def filing_check_page() -> HTMLResponse:
        return HTMLResponse((Path(__file__).parent / "static" / "filing-check.html").read_text())

    @app.post("/filing-check")
    def filing_check_answer(req: FilingCheckRequest) -> dict[str, Any]:
        # Pure rule logic: no lookup, no quota. The book upload uses the same tables (coverage.py).
        try:
            return filing_check.check(req.employees, req.naics, employer=req.employer,
                                      company_max_at_once=req.company_max_at_once,
                                      osha_notified=req.osha_notified)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def index() -> HTMLResponse:
        page = Path(__file__).parent / "static" / "index.html"
        if not page.exists():
            raise HTTPException(status_code=404, detail="UI not bundled")
        return HTMLResponse(page.read_text())

    @app.get("/health")
    def health() -> dict[str, Any]:
        tb = model.metrics.get("test_binary", {})
        tr = model.metrics.get("test_rate", {})
        return {
            "status": "ok",
            "panel_table": panel,
            "model_trained_through": model.train_through,
            "model_test_year": model.test_year,
            "test_auc": _clean(tb.get("auc")),
            "test_capture_cases_top10": _clean(tb.get("capture_cases_top10")),
            "test_rate_deviance_skill_vs_credibility": _clean(tr.get("deviance_skill_vs_credibility")),
            "model_test_auc": _clean(tb.get("auc")),  # older clients
            "rate_served": model.rate_served,
            "data_provenance": provenance.summary(con)["kind"],
            "data_notice": data_notice,
            "sst_directive": sst.load_directive()["directive"],
        }

    def resolve(cur, req: ScoreRequest):
        """Matched directory row for a lookup, or a 404 with suggestions."""
        m = match_rows(cur, [req.model_dump()], directory=directory).iloc[0]
        if m["status"] != "matched":
            raise HTTPException(
                status_code=404,
                detail={
                    "error": "ambiguous" if m["status"] == "ambiguous" else "no_match",
                    "message": (
                        "More than one establishment matches closely; add a street address."
                        if m["status"] == "ambiguous" else
                        f"No confident match for '{req.name}' in {state_code(req.state)} "
                        f"{zip5(req.zip_code) or req.zip_code}. It may "
                        "not file with OSHA (most workplaces under 20 employees don't), or the "
                        "name on file may differ."
                    ),
                    "candidates": suggestions(cur, int(m["rec_id"]), directory=directory),
                    "data_notice": data_notice,
                },
            )
        return m

    def match_info(m, req: ScoreRequest) -> dict[str, Any]:
        return {"match_status": m["status"], "match_probability": _clean(m["match_probability"]),
                "query": req.model_dump()}

    def clean_tree(value: Any) -> Any:
        if isinstance(value, dict):
            return {k: clean_tree(v) for k, v in value.items()}
        if isinstance(value, list | tuple):
            return [clean_tree(v) for v in value]
        return _clean(value)

    def add_freshness(report: dict[str, Any]) -> dict[str, Any]:
        """Data notice, database staleness and per-site filing age on a single-establishment report."""
        cur = cursor()
        try:
            fresh = book.freshness(cur, panel)
        finally:
            cur.close()
        report["data_notice"] = data_notice
        report["freshness"] = fresh
        report["stale_notice"] = fresh["note"]
        report["filing_note"] = book.filing_note(report.get("latest_year"), fresh["newest_filing_year"])
        return report

    @app.post("/score-pdf")
    def score_pdf(req: ScoreRequest, request: Request, x_api_key: str | None = Header(None)) -> Response:
        authorize(request, x_api_key, need="PDF reports")
        cur = cursor()
        try:
            m = resolve(cur, req)
            report = risk_report(cur, m["estab_key"], model, panel_table=panel, scores_table=scores_table)
        finally:
            cur.close()
        add_freshness(report)
        return Response(content=render_risk_pdf(report), media_type="application/pdf",
                        headers={"Content-Disposition": 'attachment; filename="injury-risk.pdf"'})

    @app.post("/sst-exposure")
    def sst_exposure(req: ScoreRequest, request: Request,
                     x_api_key: str | None = Header(None)) -> dict[str, Any]:
        """Position against OSHA's SST selection criteria. Describes; never predicts an inspection."""
        authorize(request, x_api_key)
        cur = cursor()
        try:
            m = resolve(cur, req)
            report = clean_tree(sst.sst_exposure(cur, m["estab_key"], panel_table=panel))
            report["match_info"] = match_info(m, req)
            return report
        finally:
            cur.close()

    @app.post("/sst-exposure-pdf")
    def sst_exposure_pdf(req: ScoreRequest, request: Request,
                         x_api_key: str | None = Header(None)) -> Response:
        authorize(request, x_api_key, need="PDF reports")
        cur = cursor()
        try:
            m = resolve(cur, req)
            report = clean_tree(sst.sst_exposure(cur, m["estab_key"], panel_table=panel))
        finally:
            cur.close()
        return Response(
            content=sst.render_pdf(report), media_type="application/pdf",
            headers={"Content-Disposition": 'attachment; filename="sst-exposure.pdf"'},
        )

    @app.post("/score")
    def score(req: ScoreRequest, request: Request,
              x_api_key: str | None = Header(None)) -> dict[str, Any]:
        authorize(request, x_api_key)
        cur = cursor()
        try:
            m = resolve(cur, req)
            report = risk_report(cur, m["estab_key"], model, panel_table=panel, scores_table=scores_table)
            report["match_info"] = match_info(m, req)
            return add_freshness(report)
        finally:
            cur.close()

    def renewal_for_key(cur, estab_key: str, fresh: dict[str, Any]) -> dict[str, Any]:
        """Renewal sheet data for one matched establishment, with the data notice and filing age on it."""
        risk = clean_tree(risk_report(cur, estab_key, model, panel_table=panel, scores_table=scores_table))
        sst_report = clean_tree(sst.sst_exposure(cur, estab_key, panel_table=panel))
        newest = fresh["newest_filing_year"]
        risk.update(data_notice=data_notice, freshness=fresh, stale_notice=fresh["note"],
                    filing_note=book.filing_note(risk.get("latest_year"), newest))
        prep = renewal.renewal_prep(risk, sst_report, newest_year=newest)
        prep["data_notice"] = data_notice
        return prep

    def renewal_for(req: ScoreRequest) -> dict[str, Any]:
        cur = cursor()
        try:
            m = resolve(cur, req)
            prep = renewal_for_key(cur, m["estab_key"], book.freshness(cur, panel))
        finally:
            cur.close()
        prep["match_info"] = match_info(m, req)
        return prep

    @app.post("/renewal-prep")
    def renewal_prep(req: ScoreRequest, request: Request, x_api_key: str | None = Header(None)) -> dict[str, Any]:
        """Renewal sheet as JSON: risk report, SST summary and discussion topics drawn from the filings."""
        authorize(request, x_api_key, need="PDF reports")
        return renewal_for(req)

    @app.post("/renewal-pdf")
    def renewal_pdf(req: ScoreRequest, request: Request, x_api_key: str | None = Header(None)) -> Response:
        authorize(request, x_api_key, need="PDF reports")
        return Response(content=renewal.render_pdf(renewal_for(req)), media_type="application/pdf",
                        headers={"Content-Disposition": 'attachment; filename="renewal-prep.pdf"'})

    def read_csv_upload(file: UploadFile) -> bytes:
        """The upload as CSV bytes. An Excel workbook (.xlsx) is read from its first sheet."""
        fname = (file.filename or "").lower()
        if not fname.endswith((".csv", ".xlsx")):
            raise HTTPException(status_code=400, detail="File must be a .csv or an Excel .xlsx")
        data = file.file.read(MAX_UPLOAD_BYTES + 1)
        if len(data) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail=f"File too large: the limit is {MAX_UPLOAD_BYTES // 1_048_576} MB.")
        if fname.endswith(".xlsx") or spreadsheet.is_xlsx(data):
            try:
                return spreadsheet.xlsx_to_csv(data, max_rows=MAX_BATCH_ROWS + 1)
            except spreadsheet.SpreadsheetError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        return data

    def book_context() -> tuple[dict[str, Any], list[str], dict[str, Any]]:
        """Freshness, the warnings every book output leads with, and the data stamp for exports."""
        cur = cursor()
        try:
            fresh = book.freshness(cur, panel)
            stamp = book.data_stamp(cur, panel, model, provenance.summary(cur)["kind"])
        finally:
            cur.close()
        return fresh, book.warnings_for(data_notice, fresh), stamp

    def score_book(rows: list[dict[str, str]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, int]]:
        """Match and score uploaded rows: (ranked results, unmatched, status counts)."""
        cur = cursor()
        try:
            matches = match_rows(cur, rows, directory=directory)
            matched = matches[matches["status"] == "matched"]
            scored = score_keys(cur, matched["estab_key"].tolist(), panel_table=panel, scores_table=scores_table)
        finally:
            cur.close()
        by_key = {r["estab_key"]: r for r in scored.to_dict("records")}
        results = []
        for m in matched.to_dict("records"):
            s = by_key.get(m["estab_key"])
            if s is None:
                continue
            results.append({
                "input_row": int(m["rec_id"]),
                "input_name": m["original_name"],
                "match_probability": _clean(m["match_probability"]),
                **{k: _clean(v) for k, v in s.items()},
                "risk_score_next_year": _clean(s.get("p_any_next")),  # older clients
            })
        results.sort(key=lambda r: (r["expected_tcr_next"] is None, -(r["expected_tcr_next"] or 0.0),
                                    -(r["p_any_next"] or 0.0)))
        unmatched = [
            {"input_row": int(m["rec_id"]), "input_name": m["original_name"], "reason": m["status"]}
            for m in matches[matches["status"] != "matched"].to_dict("records")
        ]
        counts = {k: int(v) for k, v in matches["status"].value_counts().to_dict().items()}
        unreadable = book.attach_renewals(results, unmatched, rows)
        coverage.annotate(unmatched, rows)
        if unreadable:
            counts["unreadable_renewal_date"] = unreadable
        return results, unmatched, counts

    @app.post("/score-batch")
    def score_batch(request: Request, file: UploadFile = File(...), format: str = "json",
                    x_api_key: str | None = Header(None)) -> Any:
        """Score a book of business. `?format=csv` returns the ranked spreadsheet."""
        # Sync on purpose: FastAPI runs it in a worker thread, so a large book
        # doesn't block the event loop while DuckDB works.
        if format not in ("json", "csv"):
            raise HTTPException(status_code=400, detail="format must be json or csv")
        rows = parse_upload(read_csv_upload(file))
        if not rows:
            raise HTTPException(status_code=400, detail="CSV has no data rows.")
        authorize(request, x_api_key, units=len(rows), need="batch uploads", book_rows=rows)
        results, unmatched, counts = score_book(rows)
        fresh, warnings, stamp = book_context()
        newest = fresh["newest_filing_year"]
        if format == "csv":
            return Response(content=book.to_csv(results, unmatched, warnings=warnings, stamp=stamp, newest_year=newest),
                            media_type="text/csv",
                            headers={"Content-Disposition": 'attachment; filename="book-scored.csv"'})
        for r in results:
            r["filing_note"] = book.filing_note(r.get("latest_year"), newest)
        return {
            "summary": {
                "n_input_rows": len(rows),
                "n_matched": len(results),
                "n_unmatched": len(unmatched),
                "status_counts": counts,
                "filing_requirement_counts": coverage.tally(unmatched),
                "ranked_by": "expected_tcr_next (size-adjusted expected case rate), then p_any_next",
                "data_notice": data_notice,
                "freshness": fresh,
                "warnings": warnings,
            },
            "book": book.summarize(results, unmatched, n_input_rows=len(rows), newest_year=newest),
            "data_stamp": stamp,
            "results": results,
            "unmatched": unmatched,
        }

    @app.post("/book-report-pdf")
    def book_report_pdf(request: Request, file: UploadFile = File(...),
                        x_api_key: str | None = Header(None)) -> Response:
        """Portfolio summary of a book as a PDF: concentration, visit list, rising rates, inspections."""
        rows = parse_upload(read_csv_upload(file))
        if not rows:
            raise HTTPException(status_code=400, detail="CSV has no data rows.")
        account = authorize(request, x_api_key, units=len(rows), need="batch uploads", book_rows=rows)
        if account is not None and not account.limits.get("pdf_reports"):
            raise HTTPException(status_code=403, detail=f"The {account.limits['name']} tier does not include PDFs.")
        results, unmatched, _ = score_book(rows)
        fresh, warnings, stamp = book_context()
        summary = book.summarize(results, unmatched, n_input_rows=len(rows), newest_year=fresh["newest_filing_year"])
        pdf = book.render_pdf(summary, warnings=warnings, stamp=stamp, caveats=STANDARD_CAVEATS)
        return Response(content=pdf, media_type="application/pdf",
                        headers={"Content-Disposition": 'attachment; filename="book-summary.pdf"'})

    @app.post("/book-renewals-pdf")
    def book_renewals_pdf(request: Request, file: UploadFile = File(...), days: int = book.RENEWAL_WINDOW_DAYS,
                          x_api_key: str | None = Header(None)) -> Response:
        """Renewal sheets for every account in a book renewing within `days`, soonest first, in one PDF."""
        if not 1 <= days <= 366:
            raise HTTPException(status_code=400, detail="days must be between 1 and 366.")
        rows = parse_upload(read_csv_upload(file))
        if not rows:
            raise HTTPException(status_code=400, detail="CSV has no data rows.")
        if not any("renewal_date" in row for row in rows):
            raise HTTPException(status_code=400, detail=(
                "Renewal sheets need a renewal_date column (x-date or expiration date also work)."))
        account = authorize(request, x_api_key, units=len(rows), need="batch uploads", book_rows=rows)
        if account is not None and not account.limits.get("pdf_reports"):
            raise HTTPException(status_code=403, detail=f"The {account.limits['name']} tier does not include PDFs.")
        results, _, _ = score_book(rows)
        dated = [r for r in results if r.get("days_to_renewal") is not None]
        soon = book.renewing_within(results, days)
        fresh, warnings, _ = book_context()
        cur = cursor()
        try:
            sheets = [(r, renewal_for_key(cur, r["estab_key"], fresh)) for r in soon[:MAX_RENEWAL_SHEETS]]
        finally:
            cur.close()
        sheets = [(r, prep) for r, prep in sheets if not prep["risk"].get("error")]
        pdf = renewal.render_book_pdf(sheets, window_days=days, warnings=warnings, n_with_date=len(dated),
                                      n_skipped=max(len(soon) - MAX_RENEWAL_SHEETS, 0))
        return Response(content=pdf, media_type="application/pdf",
                        headers={"Content-Disposition": 'attachment; filename="renewal-sheets.pdf"'})

    @app.post("/book-changes")
    def book_changes(request: Request, file: UploadFile = File(...), format: str = "json",
                     x_api_key: str | None = Header(None)) -> Any:
        """What changed since an earlier `/score-batch?format=csv` export. Books are never stored,
        so the export is the memory: it is re-scored by establishment key, no re-matching."""
        if format not in ("json", "csv"):
            raise HTTPException(status_code=400, detail="format must be json or csv")
        try:
            prev_stamp, previous = book.read_export(read_csv_upload(file))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        if not previous:
            raise HTTPException(status_code=400, detail="The export has no matched accounts to compare.")
        authorize(request, x_api_key, units=len(previous), need="batch uploads")
        keys = [r["estab_key"].strip() for r in previous]
        cur = cursor()
        try:
            scored = score_keys(cur, keys, panel_table=panel, scores_table=scores_table)
        finally:
            cur.close()
        current = {r["estab_key"]: {k: _clean(v) for k, v in r.items()} for r in scored.to_dict("records")}
        fresh, warnings, stamp = book_context()
        report = book.compare(previous, current, prev_stamp=prev_stamp, stamp=stamp,
                              newest_year=fresh["newest_filing_year"])
        if format == "csv":
            return Response(content=book.changes_csv(report, warnings=warnings), media_type="text/csv",
                            headers={"Content-Disposition": 'attachment; filename="book-changes.csv"'})
        report["data_notice"] = data_notice
        report["freshness"] = fresh
        report["warnings"] = warnings
        return clean_tree(report)

    @app.post("/sst-batch")
    def sst_batch(request: Request, file: UploadFile = File(...), format: str = "json",
                  x_api_key: str | None = Header(None)) -> Any:
        """SST positions for a client list (an extension center's plants, a broker's book)."""
        rows = parse_upload(read_csv_upload(file))
        if not rows:
            raise HTTPException(status_code=400, detail="CSV has no data rows.")
        authorize(request, x_api_key, units=len(rows), need="batch uploads")
        cur = cursor()
        try:
            matches = match_rows(cur, rows, directory=directory)
            matched = matches[matches["status"] == "matched"]
            positions = {p["estab_key"]: p for p in sst.sst_batch(cur, matched["estab_key"].tolist(), panel_table=panel)}
        finally:
            cur.close()
        results = []
        for m in matched.to_dict("records"):
            pos = positions.get(m["estab_key"])
            if pos is not None:
                results.append({"input_row": int(m["rec_id"]), "input_name": m["original_name"],
                                "match_probability": _clean(m["match_probability"]),
                                **{k: _clean(v) for k, v in pos.items()}})
        unmatched = [{"input_row": int(m["rec_id"]), "input_name": m["original_name"], "reason": m["status"]}
                     for m in matches[matches["status"] != "matched"].to_dict("records")]
        if format == "csv":
            buf = io.StringIO()
            buf.write(f"# {sst.STATEMENT}\n")
            if data_notice:
                buf.write(f"# {data_notice}\n")
            cols = ["input_row", "input_name", "match_probability", *sst.BATCH_COLUMNS]
            w = csv.DictWriter(buf, fieldnames=[*cols, "match_status"], extrasaction="ignore")
            w.writeheader()
            for r in results:
                w.writerow({**r, "match_status": "matched"})
            for u in unmatched:
                w.writerow({"input_row": u["input_row"], "input_name": u["input_name"], "match_status": u["reason"]})
            return Response(content=buf.getvalue(), media_type="text/csv",
                            headers={"Content-Disposition": 'attachment; filename="sst-positions.csv"'})
        return {
            "statement": sst.STATEMENT,
            "data_notice": data_notice,
            "directive": sst.load_directive()["directive"],
            "summary": {"n_input_rows": len(rows), "n_matched": len(results), "n_unmatched": len(unmatched)},
            "results": results,
            "unmatched": unmatched,
        }

    @app.get("/pricing", response_class=HTMLResponse, include_in_schema=False)
    def pricing() -> HTMLResponse:
        return HTMLResponse(render_pricing(env))

    @app.get("/terms", response_class=HTMLResponse, include_in_schema=False)
    def terms() -> HTMLResponse:
        return HTMLResponse(render_legal("terms", env))

    @app.get("/privacy", response_class=HTMLResponse, include_in_schema=False)
    def privacy() -> HTMLResponse:
        return HTMLResponse(render_legal("privacy", env))

    @app.get("/refunds", response_class=HTMLResponse, include_in_schema=False)
    def refunds() -> HTMLResponse:
        return HTMLResponse(render_legal("refunds", env))

    @app.get("/account")
    def account(x_api_key: str | None = Header(None)) -> dict[str, Any]:
        if accounts is None:
            raise HTTPException(status_code=404, detail="Accounts are not enabled on this server.")
        acct = accounts.verify(x_api_key)
        if acct is None:
            raise HTTPException(status_code=401, detail="Unknown or inactive API key.")
        info = {"tier": acct.tier, "key_prefix": acct.key_prefix, "lookups_this_month": accounts.usage(acct.id),
                "monthly_lookups": acct.limits.get("monthly_lookups"), "batch_rows": acct.limits.get("batch_rows"),
                "pdf_reports": acct.limits.get("pdf_reports")}
        if portal_url and acct.stripe_customer:
            # Stripe's portal signs the customer in by emailed code; the link itself grants nothing.
            info["manage_billing_url"] = portal_url
        return info

    recover_lock = threading.Lock()
    recover_counts: dict[tuple[str, str], int] = defaultdict(int)

    @app.post("/account/recover")
    def account_recover(req: RecoverRequest, request: Request) -> dict[str, str]:
        """Same answer whether or not the address has an account, so it cannot be used to find customers."""
        if accounts is None or mailer is None:
            raise HTTPException(status_code=404, detail="Accounts are not enabled on this server.")
        with recover_lock:
            day = datetime.now(UTC).strftime("%Y-%m-%d")
            prune(recover_counts, day)
            k = (client_ip(request), day)
            recover_counts[k] += 1
            if recover_counts[k] > RECOVERY_DAILY_REQUESTS:
                raise HTTPException(status_code=429, detail="Too many recovery requests today.")
        for _acct, token in accounts.start_recovery(req.email):
            subject, body = recovery_email(f"{base_url}/account/recover/confirm?token={token}")
            mailer.send(req.email.strip().lower(), subject, body)
        return {"status": "sent_if_registered",
                "message": "If this address has an account, a link to replace its key is on its way."}

    @app.get("/account/recover/confirm", response_class=HTMLResponse, include_in_schema=False)
    def account_recover_confirm(token: str = "") -> HTMLResponse:
        if accounts is None or mailer is None:
            raise HTTPException(status_code=404, detail="Accounts are not enabled on this server.")
        done = accounts.finish_recovery(token)
        if done is None:
            return HTMLResponse("<!doctype html><title>Link expired</title><p>This link has expired or was "
                                "already used. Ask for a new one.</p>", status_code=400)
        acct, key = done
        subject, body = key_email(acct.limits["name"], key, base_url,
                                  portal_url if acct.stripe_customer else None)
        mailer.send(acct.email, subject, body)
        return HTMLResponse("<!doctype html><title>New key sent</title><p>Your old key no longer works. "
                            "A new key has been emailed to the address on the account.</p>")

    @app.post("/stripe/webhook", include_in_schema=False)
    async def stripe_webhook(request: Request) -> dict[str, Any]:
        if accounts is None or mailer is None:
            raise HTTPException(status_code=404, detail="Billing is not enabled on this server.")
        payload = await request.body()
        try:
            event = billing.verify(payload, request.headers.get("stripe-signature"),
                                   env.get("NEXTRECORDABLE_STRIPE_WEBHOOK_SECRET", ""))
        except billing.SignatureError as exc:
            raise HTTPException(status_code=400, detail=f"Bad signature: {exc}") from exc
        return billing.handle_event(event, accounts, mailer, link_tiers=link_tiers, base_url=base_url,
                                    portal_url=portal_url)

    return app


def prune(counts: dict[tuple[str, str], int], today: str) -> None:
    """Drop per-client counters from earlier days (they only ever matter for today)."""
    for k in [k for k in counts if k[1] != today]:
        del counts[k]


def render_pricing(env: dict[str, str]) -> str:
    """Pricing page from data/tiers.json. Buttons use Payment Links from env; none set means no button."""
    def esc(t: Any) -> str:
        return str(t).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")

    cards = []
    for t in load_tiers().values():
        price = ("Free" if t["price_usd_month"] == 0 else
                 "Contact us" if t["price_usd_month"] is None else f"${t['price_usd_month']:,}/mo")
        quota = ("Custom volume" if t["monthly_lookups"] is None else f"{t['monthly_lookups']:,} lookups a month")
        batch = f"Batch uploads up to {t['batch_rows']:,} rows" if t["batch_rows"] else "No batch uploads"
        pdf = "PDF reports: injury risk and SST exposure" if t["pdf_reports"] else "Reports on screen only"
        link = env.get(PAYMENT_LINK_ENV.format(t["id"].upper()))
        if t["id"] == "free":
            cta = '<a class="btn" href="/">Look up an establishment</a>'
        elif link:
            cta = f'<a class="btn" href="{esc(link)}">Subscribe</a>'
        elif t["id"] == "enterprise" and env.get("NEXTRECORDABLE_CONTACT_EMAIL"):
            cta = f'<a class="btn" href="mailto:{esc(env["NEXTRECORDABLE_CONTACT_EMAIL"])}">Contact</a>'
        else:
            cta = '<span class="btn off">Not yet available</span>'
        cards.append(f"""<section class="tier" id="tier-{esc(t['id'])}"><h2>{esc(t['name'])}</h2>
<p class="price">{esc(price)}</p><p>{esc(t['summary'])}</p>
<ul><li>{esc(quota)}</li><li>{esc(batch)}</li><li>{esc(pdf)}</li></ul>{cta}</section>""")
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Pricing · nextrecordable</title>
<style>
body{{font-family:system-ui,sans-serif;margin:0;padding:24px 16px;background:#fafaf7;color:#1a1a1a}}
main{{max-width:1040px;margin:0 auto}} h1{{margin:0 0 4px}} .lede{{color:#444;max-width:62ch}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:16px;margin:24px 0}}
.tier{{background:#fff;border:1px solid #ddd;border-radius:10px;padding:18px}}
.price{{font-size:1.6rem;font-weight:700;margin:4px 0}} ul{{padding-left:18px}}
.btn{{display:inline-block;padding:9px 14px;border-radius:8px;background:#1a1a1a;color:#fff;text-decoration:none}}
.btn.off{{background:#bbb}} .fine{{font-size:.85rem;color:#555;max-width:70ch}}
</style></head><body><main>
<h1>Pricing</h1>
<p class="lede">Establishment injury history, peer position and OSHA Site-Specific Targeting position from
OSHA's public injury logs and DOL enforcement records.</p>
<div class="grid">{''.join(cards)}</div>
<p>With a key on a plan that includes book uploads, <a href="/book">upload your account list</a> to get it back
ranked, with a one-page summary PDF.</p>
<p class="fine">{esc(sst.STATEMENT)} Independent analysis of public data; not affiliated with, endorsed by, or
produced on behalf of OSHA or the U.S. Department of Labor. Not legal advice.</p>
<p class="fine"><a href="/terms">Terms</a> | <a href="/privacy">Privacy</a> |
<a href="/refunds">Refunds and cancellation</a></p>
</main></body></html>"""


LEGAL_PAGES = ("terms", "privacy", "refunds")


def render_legal(name: str, env: dict[str, str]) -> str:
    """A draft legal page from static/legal, with the contact address from env filled in."""
    if name not in LEGAL_PAGES:
        raise ValueError(name)
    page = (Path(__file__).parent / "static" / "legal" / f"{name}.html").read_text()
    contact = env.get("NEXTRECORDABLE_CONTACT_EMAIL") or "[contact email]"
    contact = contact.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    portal = (env.get("NEXTRECORDABLE_STRIPE_PORTAL_URL") or "").strip()
    if portal.startswith("https://"):
        portal = portal.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
        cancel = (f'You can also cancel or update your card yourself in the <a href="{portal}">billing '
                  "portal</a>: enter your account's email and Stripe sends a sign-in code.")
    else:
        cancel = ('<span class="open">[Decide whether to turn on Stripe\'s customer portal so customers can '
                  "cancel themselves, and link it here.]</span>")
    return page.replace("{contact}", contact).replace("{portal}", cancel)


def build_app_from_env() -> FastAPI:
    """Production factory: open the DB read-write, load the saved model."""
    from .config import DB_PATH, MODEL_DIR

    db_path = Path(os.environ.get("NEXTRECORDABLE_DB_PATH", str(DB_PATH)))
    model_dir = Path(os.environ.get("NEXTRECORDABLE_MODEL_DIR", str(MODEL_DIR)))
    if not db_path.exists():
        raise FileNotFoundError(f"No database at {db_path}. Run `nextrecordable run-all` first.")
    con = duckdb.connect(str(db_path))
    model = load_model(model_dir)
    panel = os.environ.get("NEXTRECORDABLE_PANEL_TABLE") or model.panel_table
    accounts_path = os.environ.get("NEXTRECORDABLE_ACCOUNTS_DB", str(db_path.parent / "accounts.sqlite"))
    return create_app(con, model, panel_table=panel, accounts=AccountStore(accounts_path))
