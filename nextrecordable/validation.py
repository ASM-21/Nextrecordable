"""Evidence a buyer asks for before trusting a score. Writes reports/validation.json.

METRICS.md answers "is the model better than the baseline?". A broker or a
carrier's analyst asks narrower questions, each answered on the holdout year
(filings the model never trained or calibrated on, predicting the next year):

  gains            Rank a book by the score. What share of next year's cases
                   sits in each tenth, from the riskiest down?
  segments         Is the chance of a case calibrated for my kind of
                   account: this size band, this industry sector?
  rate_level       Do expected cases add up to realized cases, decile by
                   decile? If the whole level is off (injury rates fall year
                   to year), would one scale factor fitted on the
                   validation year fix it on the holdout year?

The functions that do arithmetic take arrays and import nothing heavy, so
they are tested directly; `run()` wires them to a trained model.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

RATE_DENOMINATOR = 200_000.0

EMPLOYEE_BANDS: tuple[tuple[int, int | None], ...] = (
    (1, 19), (20, 49), (50, 99), (100, 249), (250, 999), (1000, None))

# NAICS sectors a workers' comp book is usually cut by. Anything else is "other".
SECTORS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Manufacturing (31-33)", ("31", "32", "33")),
    ("Construction (23)", ("23",)),
    ("Wholesale trade (42)", ("42",)),
    ("Retail trade (44-45)", ("44", "45")),
    ("Transportation and warehousing (48-49)", ("48", "49")),
    ("Health care and social assistance (62)", ("62",)),
    ("Accommodation and food services (72)", ("72",)),
)
OTHER_SECTOR = "All other sectors"
MIN_SEGMENT = 200  # smaller segments are reported as counts only


def _f(x: Any) -> float | None:
    if x is None:
        return None
    x = float(x)
    return x if np.isfinite(x) else None


def band_label(lo: int, hi: int | None) -> str:
    return f"{lo:,}+" if hi is None else f"{lo:,}-{hi:,}"


def sector_of(naics_2: pd.Series) -> np.ndarray:
    codes = naics_2.fillna("").astype(str).to_numpy()
    out = np.full(len(codes), OTHER_SECTOR, dtype=object)
    for label, prefixes in SECTORS:
        out[np.isin(codes, prefixes)] = label
    return out


def gains_table(score: np.ndarray, any_case: np.ndarray, cases: np.ndarray, dart: np.ndarray,
                p: np.ndarray | None = None, n_groups: int = 10) -> list[dict[str, Any]]:
    """Equal-count groups from the highest score down: who holds next year's cases.

    `p` (the calibrated chance of any case) is reported per group when given,
    so a reader sees predicted and observed side by side.
    """
    score = np.asarray(score, dtype=float)
    order = np.argsort(-score, kind="stable")
    y = np.asarray(any_case, dtype=float)[order]
    c = np.asarray(cases, dtype=float)[order]
    d = np.asarray(dart, dtype=float)[order]
    pp = None if p is None else np.asarray(p, dtype=float)[order]
    total_c, total_d = c.sum(), d.sum()
    edges = np.linspace(0, len(order), n_groups + 1, dtype=int)
    out, cum_c = [], 0.0
    for g in range(n_groups):
        lo, hi = edges[g], edges[g + 1]
        if hi <= lo:
            continue
        cum_c += c[lo:hi].sum()
        row = {
            "group": g + 1,
            "n": int(hi - lo),
            "observed_any_case": _f(y[lo:hi].mean()),
            "share_of_cases": _f(c[lo:hi].sum() / total_c) if total_c > 0 else None,
            "cumulative_share_of_cases": _f(cum_c / total_c) if total_c > 0 else None,
            "share_of_dart_cases": _f(d[lo:hi].sum() / total_d) if total_d > 0 else None,
        }
        if pp is not None:
            row["mean_predicted_any_case"] = _f(pp[lo:hi].mean())
        out.append(row)
    return out


def rate_level_table(rate_per_hour: np.ndarray, cases_next: np.ndarray, hours_next: np.ndarray,
                     n_groups: int = 10) -> list[dict[str, Any]]:
    """Expected vs realized cases by decile of expected rate (lowest first), on next year's hours."""
    r = np.asarray(rate_per_hour, dtype=float)
    y = np.asarray(cases_next, dtype=float)
    h = np.asarray(hours_next, dtype=float)
    order = np.argsort(r, kind="stable")
    r, y, h = r[order], y[order], h[order]
    edges = np.linspace(0, len(r), n_groups + 1, dtype=int)
    out = []
    for g in range(n_groups):
        lo, hi = edges[g], edges[g + 1]
        if hi <= lo:
            continue
        mu, yy, hh = (r[lo:hi] * h[lo:hi]).sum(), y[lo:hi].sum(), h[lo:hi].sum()
        out.append({
            "group": g + 1,
            "n": int(hi - lo),
            "expected_tcr": _f(mu * RATE_DENOMINATOR / hh) if hh > 0 else None,
            "realized_tcr": _f(yy * RATE_DENOMINATOR / hh) if hh > 0 else None,
            "expected_over_realized": _f(mu / yy) if yy > 0 else None,
        })
    return out


def poisson_deviance(y: np.ndarray, mu: np.ndarray) -> float:
    y = np.asarray(y, dtype=float)
    mu = np.clip(np.asarray(mu, dtype=float), 1e-12, None)
    with np.errstate(divide="ignore", invalid="ignore"):
        term = np.where(y > 0, y * np.log(y / mu), 0.0)
    return float(np.mean(2.0 * (term - (y - mu))))


def level_factor(rate_per_hour: np.ndarray, cases_next: np.ndarray, hours_next: np.ndarray) -> float | None:
    """Realized over expected cases: the single scale that makes the totals agree."""
    mu = float((np.asarray(rate_per_hour, float) * np.asarray(hours_next, float)).sum())
    y = float(np.asarray(cases_next, float).sum())
    return y / mu if mu > 0 else None


def level_check(val: dict[str, np.ndarray], test: dict[str, np.ndarray]) -> dict[str, Any]:
    """Fit one scale factor on the validation year; does it help on the holdout year?

    Each argument holds `rate` (per hour), `cases` and `hours` (next year). The
    factor is never fitted on the year it is judged on.
    """
    k = level_factor(val["rate"], val["cases"], val["hours"])
    mu = test["rate"] * test["hours"]
    out: dict[str, Any] = {
        "validation_factor": _f(k),
        "holdout_expected_over_realized": _f(mu.sum() / test["cases"].sum()) if test["cases"].sum() > 0 else None,
        "holdout_deviance": poisson_deviance(test["cases"], mu),
    }
    if k is not None:
        out["holdout_expected_over_realized_scaled"] = (
            _f(k * mu.sum() / test["cases"].sum()) if test["cases"].sum() > 0 else None)
        out["holdout_deviance_scaled"] = poisson_deviance(test["cases"], k * mu)
        out["scaling_helps"] = bool(out["holdout_deviance_scaled"] < out["holdout_deviance"])
    return out


def segment_rows(labels: np.ndarray, order: list[str], any_case: np.ndarray, p: np.ndarray,
                 rate: np.ndarray, cases: np.ndarray, hours: np.ndarray, rate_ok: np.ndarray) -> list[dict]:
    """Per segment: predicted vs observed chance of a case, expected vs realized cases."""
    out = []
    for label in order:
        m = labels == label
        n = int(m.sum())
        if n == 0:
            continue
        row: dict[str, Any] = {"segment": label, "n": n}
        if n >= MIN_SEGMENT:
            row["mean_predicted_any_case"] = _f(p[m].mean())
            row["observed_any_case"] = _f(any_case[m].mean())
            mr = m & rate_ok
            if mr.sum() >= MIN_SEGMENT and cases[mr].sum() > 0:
                row["expected_over_realized_cases"] = _f((rate[mr] * hours[mr]).sum() / cases[mr].sum())
                row["realized_tcr"] = _f(cases[mr].sum() * RATE_DENOMINATOR / hours[mr].sum())
        out.append(row)
    return out


def evidence(frame: pd.DataFrame, p: np.ndarray, rate: np.ndarray) -> dict[str, Any]:
    """Gains, segment calibration and rate level for one year's frame and its predictions.

    `frame` needs the panel columns target_any_recordable_next,
    target_n_recordable_next, n_dart_next, hours_next, hours_worked,
    employees and naics_2; `p` is the calibrated chance of any case and
    `rate` the served rate per hour.
    """
    y = frame["target_any_recordable_next"].to_numpy(dtype=float)
    cases = frame["target_n_recordable_next"].fillna(0).to_numpy(dtype=float)
    dart = frame["n_dart_next"].fillna(0).to_numpy(dtype=float)
    hours_next = frame["hours_next"].fillna(0).to_numpy(dtype=float)
    hours_now = frame["hours_worked"].fillna(0).to_numpy(dtype=float)
    p = np.asarray(p, dtype=float)
    rate = np.asarray(rate, dtype=float)
    rate_ok = (hours_next > 0) & (hours_now > 0) & np.isfinite(rate) & frame["target_n_recordable_next"].notna().to_numpy()

    emp = frame["employees"].to_numpy(dtype=float)
    size = np.full(len(frame), "unknown", dtype=object)
    for lo, hi in EMPLOYEE_BANDS:
        m = (emp >= lo) & (emp <= hi) if hi is not None else emp >= lo
        size[m] = band_label(lo, hi)
    sector = sector_of(frame["naics_2"])

    expected_cases = np.where(rate_ok, rate * hours_now, 0.0)
    return {
        "n": len(frame),
        "base_rate_any_case": _f(y.mean()) if len(y) else None,
        "gains_by_chance_of_any_case": gains_table(p, y, cases, dart, p=p),
        "gains_by_expected_cases": gains_table(expected_cases, y, cases, dart),
        "gains_by_hours_worked": gains_table(hours_now, y, cases, dart),
        "segments_by_size": segment_rows(size, [band_label(lo, hi) for lo, hi in EMPLOYEE_BANDS],
                                         y, p, rate, cases, hours_next, rate_ok),
        "segments_by_sector": segment_rows(sector, [*(s for s, _ in SECTORS), OTHER_SECTOR],
                                           y, p, rate, cases, hours_next, rate_ok),
        "rate_level_by_decile": rate_level_table(rate[rate_ok], cases[rate_ok], hours_next[rate_ok]),
    }


def run(con, result, *, out_path: Path | None = None) -> dict[str, Any]:
    """Compute the evidence for a trained model on its holdout year (and the level check)."""
    from .models.baseline import TARGET, fetch_frame

    panel = result.panel_table
    test = fetch_frame(con, panel, f"{TARGET} IS NOT NULL AND year = {result.test_year}")
    val = fetch_frame(con, panel, f"{TARGET} IS NOT NULL AND year = {result.val_year}")
    pt, pv = result.predict(test), result.predict(val)

    def level_input(frame: pd.DataFrame, rate: np.ndarray) -> dict[str, np.ndarray]:
        ok = ((frame["hours_next"].fillna(0) > 0) & (frame["hours_worked"].fillna(0) > 0)
              & frame["target_n_recordable_next"].notna()).to_numpy() & np.isfinite(rate)
        return {"rate": np.asarray(rate)[ok],
                "cases": frame["target_n_recordable_next"].to_numpy(float)[ok],
                "hours": frame["hours_next"].to_numpy(float)[ok]}

    report = {
        "split": {"train_through": result.train_through, "val_year": result.val_year, "test_year": result.test_year},
        "rate_served": result.rate_served,
        "holdout": evidence(test, pt["p"], pt["rate_per_hour"]),
        "rate_level_check": level_check(level_input(val, pv["rate_per_hour"]), level_input(test, pt["rate_per_hour"])),
    }
    if out_path is not None:
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_text(json.dumps(report, indent=2, default=float))
    return report
