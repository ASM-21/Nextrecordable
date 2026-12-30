"""'Do I have to file my 300A electronically?' (filing_check.py): the rule, edge cases, the date."""

from __future__ import annotations

from datetime import date

import pytest

from nextrecordable import coverage
from nextrecordable import filing_check as fc

DEC_30 = date(2026, 12, 30)


def _check(employees, naics, **kw):
    kw.setdefault("today", DEC_30)
    return fc.check(employees, naics, **kw)


# ------------------------------------------------------------------ 300A and 300/301 together

@pytest.mark.parametrize(("employees", "naics", "a", "b"), [
    (85, "332710", fc.REQUIRED, fc.NOT_REQUIRED),       # machine shop under 100: 300A only
    (150, "332710", fc.REQUIRED, fc.REQUIRED),          # ... at 100+: 300 and 301 too (Appendix B)
    (150, "336411", fc.REQUIRED, fc.NOT_REQUIRED),      # aircraft: Appendix A sector, not Appendix B
    (19, "332710", fc.NOT_REQUIRED, fc.NOT_REQUIRED),   # under 20 anywhere
    (20, "332710", fc.REQUIRED, fc.NOT_REQUIRED),       # exactly 20
    (99, "623110", fc.REQUIRED, fc.NOT_REQUIRED),       # nursing care, one short of 100
    (100, "623110", fc.REQUIRED, fc.REQUIRED),          # exactly 100
    (249, "561320", fc.NOT_REQUIRED, fc.NOT_REQUIRED),  # temp help: neither list, under 250
    (250, "561320", fc.REQUIRED, fc.NOT_REQUIRED),      # ... at 250 in any recordkeeping industry
    (900, "541330", fc.NOT_REQUIRED, fc.NOT_REQUIRED),  # engineering services: partially exempt
    (900, "722511", fc.NOT_REQUIRED, fc.NOT_REQUIRED),  # restaurants (2012+ code 7225)
    (150, "722310", fc.REQUIRED, fc.REQUIRED),          # special food services (7223) is on both lists
    (150, "455110", fc.REQUIRED, fc.REQUIRED),          # 2022 department stores (was 4522)
    (150, "449110", fc.REQUIRED, fc.CHECK_NAICS),       # 2022 furniture code mixes 4421 and 4422
    (150, "459999", fc.CHECK_NAICS, fc.CHECK_NAICS),    # 2022 other misc retailers, mixed
    (150, "517311", fc.CHECK_NAICS, fc.CHECK_NAICS),    # 5173 means different things by edition
    (None, "332710", fc.NEED_INFO, fc.NEED_INFO),
    (150, None, fc.NEED_INFO, fc.NEED_INFO),
    (150, "33", fc.REQUIRED, fc.CHECK_NAICS),           # sector only: 300A settled, 300/301 not
    (150, "54", fc.CHECK_NAICS, fc.NOT_REQUIRED),       # no Appendix B code starts with 54
])
def test_rule(employees, naics, a, b):
    got = _check(employees, naics)
    assert (got["form_300a"], got["forms_300_301"]) == (a, b)
    assert got["must_file"] == (fc.REQUIRED in (a, b))


def test_appendix_b_is_inside_appendix_a():
    """Every 300/301 industry is also a 20-249 300A industry, so 300/301 never comes without 300A."""
    assert len(fc.APPENDIX_B_4) == 104
    assert {c for c in fc.APPENDIX_B_4 if coverage.industry_class(c) != "designated"} == set()


def test_messy_inputs_parse_like_the_book_upload():
    assert _check("1,200", "33-27.10")["form_300a"] == fc.REQUIRED
    assert _check("120 FTE", 332710)["forms_300_301"] == fc.REQUIRED


# ------------------------------------------------------------------ who the rule doesn't reach

def test_small_company_is_partially_exempt_even_with_turnover():
    """Never more than 10 at once, but 22 different people over the year: 1904.1 still exempts it."""
    got = _check(22, "332710", company_max_at_once=10)
    assert got["form_300a"] == got["forms_300_301"] == fc.NOT_REQUIRED
    assert "1904.1" in got["reasons"][0]
    assert _check(22, "332710", company_max_at_once=11)["form_300a"] == fc.REQUIRED


def test_public_employers():
    got = _check(500, "921110", employer="state_local")
    assert got["form_300a"] == fc.STATE_PLAN and not got["must_file"]
    assert "State Plan" in got["headline"]
    assert _check(500, "921110", employer="federal")["form_300a"] == fc.NOT_THIS_RULE
    with pytest.raises(ValueError):
        _check(50, "332710", employer="tribal")


def test_written_notice_overrides_size_and_industry():
    got = _check(8, "541330", osha_notified=True)
    assert got["form_300a"] == fc.REQUIRED and got["must_file"]
    assert got["reasons"][0].startswith("OSHA notified you in writing")


# ------------------------------------------------------------------ what and when

@pytest.mark.parametrize(("today", "year", "due"), [
    (date(2026, 12, 30), 2026, "2027-03-02"),
    (date(2027, 1, 15), 2026, "2027-03-02"),
    (date(2027, 3, 2), 2026, "2027-03-02"),   # due date itself
    (date(2027, 3, 3), 2027, "2028-03-02"),   # after it, the next year's forms
])
def test_reporting_year(today, year, due):
    got = _check(85, "332710", today=today)
    assert (got["calendar_year"], got["due"]) == (year, due)


def test_answer_says_what_to_submit_and_where():
    got = _check(150, "332710")
    assert got["headline"] == "Yes: Form 300A and Forms 300 and 301 for 2026, due March 2, 2027."
    assert any("EIN" in s and "legal company name" in s for s in got["submit"])
    assert any("without employee names" in s for s in got["submit"])
    assert got["where"] == fc.ITA_URL
    assert "part-time, seasonal and temporary" in got["how_to_count"]
    assert "not a legal determination" in got["disclaimer"]

    none = _check(12, "332710")
    assert none["submit"] == [] and none["where"] is None
    assert none["headline"].startswith("No:")


def test_sources_are_osha_pages():
    assert all(s["url"].startswith("https://www.osha.gov/") for s in fc.SOURCES)
