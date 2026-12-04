"""Why a score is what it is, in words a broker can show the client.

Two pieces, both computed from the filings themselves:

  explain_estimate  the experience-rated estimate taken apart: this site's own
                    last two years, the industry's pooled rate, and how much
                    weight each gets. The arithmetic is the same as
                    models.baseline.baseline_rates, and a test checks that the
                    numbers shown reproduce the served estimate.
  peer_benchmark    where the site's filed case and DART rates sit among filers
                    of the same industry and size in the same year. These are
                    filed rates, looking back; the risk band compares forecasts.

Nothing here is a model output a client cannot check against their own
Form 300A.
"""

from __future__ import annotations

from typing import Any

from .models.baseline import CREDIBILITY_HOURS, RATE_DENOMINATOR, fetch_frame
from .report import _clean

MIN_BENCHMARK_PEERS = 20
# (lower bound, upper bound exclusive, label). Annual average employment can be
# fractional, so bands are half-open: 49.5 employees is in the 20 to 49 band.
SIZE_BANDS: tuple[tuple[int, int | None, str], ...] = (
    (1, 20, "1 to 19 employees"),
    (20, 50, "20 to 49 employees"),
    (50, 100, "50 to 99 employees"),
    (100, 250, "100 to 249 employees"),
    (250, 500, "250 to 499 employees"),
    (500, 1000, "500 to 999 employees"),
    (1000, None, "1,000 or more employees"),
)


def size_band(employees: float | None) -> tuple[int, int | None, str] | None:
    if employees is None or employees != employees or employees < 1:
        return None
    for lo, hi, label in SIZE_BANDS:
        if employees >= lo and (hi is None or employees < hi):
            return lo, hi, label
    return None


def _f(v: Any) -> float | None:
    v = _clean(v)
    return None if v is None else float(v)


def _r(v: float | None, d: int = 1) -> str:
    return "n/a" if v is None else f"{v:,.{d}f}"


def explain_estimate(con, estab_key: str, result, *, panel_table: str | None = None,
                     served_tcr: float | None = None) -> dict[str, Any] | None:
    """The experience-rated estimate as weights and inputs, with plain sentences."""
    panel = panel_table or result.panel_table
    frame = fetch_frame(con, panel, f"estab_key = '{estab_key}' "
                        "QUALIFY ROW_NUMBER() OVER (PARTITION BY estab_key ORDER BY year DESC) = 1")
    if frame.empty:
        return None
    row = frame.iloc[0]
    year = int(row["year"])
    years, cases, hours = [], 0.0, 0.0
    if (_f(row.get("hours_worked")) or 0) > 0:
        years.append(year)
        cases += _f(row.get("n_recordable")) or 0.0
        hours += _f(row["hours_worked"])
    if _f(row.get("n_recordable_lag1")) is not None and (_f(row.get("hours_lag1")) or 0) > 0:
        years.insert(0, year - 1)
        cases += _f(row["n_recordable_lag1"])
        hours += _f(row["hours_lag1"])

    ind = _f(row.get("naics4_pooled_tcr"))
    naics4 = str(row.get("naics_4") or "")
    if ind is not None and ind > 0:
        ind_label = f"NAICS {naics4}" if naics4 else "its industry"
    else:
        ind = result.fallback_rate_per_hour * RATE_DENOMINATOR
        ind_label = "all filers (no industry rate was available)"
    w = hours / (hours + CREDIBILITY_HOURS)
    own_rate = cases / hours * RATE_DENOMINATOR if hours > 0 else None
    blended = (cases + CREDIBILITY_HOURS * ind / RATE_DENOMINATOR) / (hours + CREDIBILITY_HOURS) * RATE_DENOMINATOR

    sentences = []
    if years:
        span = " and ".join(str(y) for y in years)
        sentences.append(
            f"It starts from this site's own record: {cases:,.0f} recordable case{'s' if cases != 1 else ''} in "
            f"{hours:,.0f} hours worked in {span}, a rate of {_r(own_rate)} per 100 full-time workers.")
        sentences.append(
            f"That record gets {round(100 * w)}% of the weight because it covers {hours:,.0f} hours; the other "
            f"{100 - round(100 * w)}% goes to the pooled rate of {ind_label}, {_r(ind)}. A site's own record "
            f"earns more weight the more hours it covers: {CREDIBILITY_HOURS:,.0f} hours (about 100 full-time "
            "workers for a year) earns half.")
        sentences.append(
            f"So {w:.2f} x {_r(own_rate)} + {1 - w:.2f} x {_r(ind)} = {_r(blended)} expected recordable cases per "
            f"100 full-time workers in {year + 1}.")
    else:
        sentences.append(
            f"This site has no usable hours on file, so the estimate is the pooled rate of {ind_label}, {_r(ind)}.")

    adjustment = None
    if result.rate_served == "model" and served_tcr is not None and blended > 0:
        adjustment = served_tcr / blended
        sentences.append(f"The rate model then adjusts this by x{adjustment:.2f} to {_r(served_tcr)}; the drivers "
                         "say which features moved it.")
    return {
        "method": "model_adjusted" if adjustment is not None else "experience_rated",
        "own_years": years,
        "own_cases": cases,
        "own_hours": hours,
        "own_tcr": own_rate,
        "industry_group": ind_label,
        "industry_tcr": ind,
        "credibility_hours": CREDIBILITY_HOURS,
        "weight_on_own_record": w,
        "experience_rated_tcr_next": blended,
        "model_adjustment": adjustment,
        "sentences": sentences,
    }


def peer_benchmark(con, estab_key: str, *, panel_table: str) -> dict[str, Any] | None:
    """Filed case and DART rates against same-industry, same-size filers in the same year."""
    me = con.execute(
        f"""SELECT year, naics_4, naics_2, employees, tcr, dart_rate FROM {panel_table}
            WHERE estab_key = ? ORDER BY year DESC LIMIT 1""", [estab_key]).fetchone()
    if me is None:
        return None
    year, n4, n2, emp, tcr, dart = me
    band = size_band(_f(emp))
    if band is None or tcr is None:
        return {"available": False, "reason": "no usable case rate or headcount in the latest filing",
                "year": year, "sentences": []}
    lo, hi, band_label = band
    size_sql = f"employees >= {lo}" + (f" AND employees < {hi}" if hi is not None else "")
    tries = [("naics_4", n4, f"NAICS {n4} filers with {band_label}", size_sql),
             ("naics_2", n2, f"NAICS {n2} filers with {band_label}", size_sql),
             ("naics_4", n4, f"NAICS {n4} filers of any size", "TRUE")]
    for col, code, label, size in tries:
        if not code:
            continue
        stats = con.execute(
            f"""SELECT COUNT(*) AS n,
                       median(tcr), median(dart_rate),
                       AVG(CASE WHEN tcr < ? THEN 1.0 ELSE 0.0 END),
                       AVG(CASE WHEN dart_rate < ? THEN 1.0 ELSE 0.0 END) FILTER (WHERE dart_rate IS NOT NULL)
                FROM {panel_table}
                WHERE year = ? AND {col} = ? AND {size} AND tcr IS NOT NULL AND estab_key <> ?""",
            [tcr, dart if dart is not None else -1.0, year, code, estab_key]).fetchone()
        n = int(stats[0])
        if n >= MIN_BENCHMARK_PEERS:
            med_tcr, med_dart, lower_tcr, lower_dart = (_f(x) for x in stats[1:])
            out = {"available": True, "year": int(year), "group": label, "size_band": band_label, "n_peers": n,
                   "tcr": _f(tcr), "dart_rate": _f(dart), "peer_median_tcr": med_tcr, "peer_median_dart_rate": med_dart,
                   "share_peers_lower_tcr": lower_tcr,
                   "share_peers_lower_dart_rate": lower_dart if dart is not None else None}
            s = [f"Among {n:,} {label} in {year}, {round(100 * lower_tcr)}% filed a lower case rate than this "
                 f"site's {_r(_f(tcr))} (median {_r(med_tcr)})"]
            if dart is not None and lower_dart is not None:
                s[0] += f" and {round(100 * lower_dart)}% a lower DART rate than its {_r(_f(dart))} (median {_r(med_dart)})"
            s[0] += "."
            s.append("These are rates as filed, looking back; the risk band compares next year's estimates.")
            out["sentences"] = s
            return out
    return {"available": False, "reason": f"fewer than {MIN_BENCHMARK_PEERS} comparable filers", "year": int(year),
            "sentences": []}
