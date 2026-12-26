"""Print the HTTP status of every configured OSHA download URL.

Exits 1 if a URL looks stale (a 404, a 5xx, a network error, or a 403 on some
URLs while others work), so the scheduled CI job shows a warning. Run it
locally before `run-all` if downloads start failing.

A 403 on every URL is different: it means osha.gov refused this machine's
network (GitHub's runners are refused this way), so nothing can be learned
about the files. That prints a warning and exits 0 rather than reporting every
link as stale.

A year in ITA_SUMMARY_PENDING_YEARS (CY 2025, whose address follows the
earlier pattern but is unconfirmed) that answers 404 or 410 is "not posted
yet": a warning, not a stale link.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from typing import Any

from nextrecordable.config import ITA_CASE_DETAIL_URLS, ITA_SUMMARY_PENDING_YEARS, ITA_SUMMARY_URLS
from nextrecordable.download import NOT_POSTED_STATUSES
from nextrecordable.refresh import check_urls


def classify(status: dict[str, Any]) -> tuple[str, list[str]]:
    """("ok" | "blocked" | "stale", labels that failed) for {label: status}."""
    failed = [k for k, s in status.items() if not (isinstance(s, int) and s < 400)]
    if not failed:
        return "ok", []
    if len(failed) == len(status) and all(s == 403 for s in status.values()):
        return "blocked", failed
    return "stale", failed


def main(head: Callable[[str], int] | None = None) -> int:
    urls = {f"summary {y}": u for y, u in ITA_SUMMARY_URLS.items()}
    urls |= {f"case-detail {y}": u for y, u in ITA_CASE_DETAIL_URLS.items()}
    status = check_urls(urls, head=head)
    for label, s in status.items():
        print(f"{label:18s} {s}  {urls[label]}")
    pending = {f"summary {y}" for y in ITA_SUMMARY_PENDING_YEARS}
    not_posted = [k for k in status if k in pending and status[k] in NOT_POSTED_STATUSES]
    for k in not_posted:
        print(f"::warning::{k} is not posted yet at its expected address ({status[k]}); "
              "the address is unconfirmed (DATA-GAPS.md).")
    status = {k: v for k, v in status.items() if k not in not_posted}
    verdict, failed = classify(status)
    if verdict == "blocked":
        print(
            "::warning::osha.gov returned 403 for every URL, so it is refusing this network; "
            "no file can be checked from here. Run this script from a home or office connection."
        )
        return 0
    if verdict == "stale":
        print(f"Stale or unreachable: {', '.join(failed)}. Update nextrecordable/config.py.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
