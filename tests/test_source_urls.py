"""scripts/check_source_urls.py: a network that refuses osha.gov is not a stale link."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from nextrecordable.config import ITA_CASE_DETAIL_URLS, ITA_SUMMARY_URLS

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "check_source_urls.py"
spec = importlib.util.spec_from_file_location("check_source_urls", SCRIPT)
check_source_urls = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_source_urls)

ALL_URLS = list(ITA_SUMMARY_URLS.values()) + list(ITA_CASE_DETAIL_URLS.values())


def _head(default: int, overrides: dict[str, int] | None = None):
    overrides = overrides or {}
    return lambda url: overrides.get(url, default)


def test_403_on_every_url_is_a_blocked_network_not_stale_links(capsys):
    """GitHub's runners get 403 from osha.gov on every file; that used to fail the job as 11 stale links."""
    assert check_source_urls.main(head=_head(403)) == 0
    out = capsys.readouterr().out
    assert "::warning::" in out and "refusing this network" in out
    assert "Stale" not in out


def test_all_reachable_passes():
    assert check_source_urls.main(head=_head(200)) == 0


@pytest.mark.parametrize("bad", [404, 410, 500])
def test_one_missing_file_still_fails(bad, capsys):
    assert check_source_urls.main(head=_head(200, {ALL_URLS[0]: bad})) == 1
    assert "Stale or unreachable" in capsys.readouterr().out


def test_403_on_some_urls_while_others_work_still_fails():
    """A single 403 next to working links is a file problem, not the network."""
    assert check_source_urls.main(head=_head(200, {ALL_URLS[-1]: 403})) == 1


def test_404_among_403s_still_fails():
    assert check_source_urls.main(head=_head(403, {ALL_URLS[0]: 404})) == 1


def test_classify_treats_network_errors_as_stale():
    verdict, failed = check_source_urls.classify({"a": "error: ConnectError", "b": 403})
    assert verdict == "stale" and failed == ["a", "b"]
