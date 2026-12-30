"""Do I have to file my Form 300A electronically? One establishment, a plain answer.

`coverage.py` answers this for unmatched rows in a broker's book. This module
asks the employer's own questions and answers both parts of the rule, with
the reason and the date:

  29 CFR 1904.41(a)(1)  Form 300A every year, for an establishment that had
                        20 to 249 employees in an industry in Appendix A to
                        Subpart E, or 250 or more in any industry that must
                        keep OSHA injury records;
  29 CFR 1904.41(a)(2)  Forms 300 and 301 too, for an establishment that had
                        100 or more employees in an industry in Appendix B to
                        Subpart E (added by the July 21, 2023 final rule,
                        first due March 2, 2024);
  29 CFR 1904.41(a)(3)  whatever OSHA asks for in a written notice, whoever
                        gets it.

What it takes into account, because each one changes the answer:

  - Size is per establishment (the site), and counts each person employed
    there at any time in the year once: part-time, seasonal and temporary
    workers included (1904.41(b)(2)). That is a count of people, not peak
    headcount, so a 15-person shop with turnover can be a 20-employee site.
  - A company with no more than 10 employees at any one time in the year is
    partially exempt from keeping records (1904.1) and so does not submit
    unless OSHA asks (1904.41(b)(6)), whatever the site count above says.
  - Partially exempt industries (Appendix A to Subpart B, 1904.2) don't
    submit unless asked.
  - Federal OSHA's rule doesn't reach state and local government employers;
    a State Plan may. Federal agencies record under 29 CFR 1960 instead.
  - The appendices are written in older NAICS editions. Codes added later
    are mapped where the mapping is clean (coverage.LATER_EDITION_4) and
    otherwise come back as "check the NAICS code", never as a guess.

The answer is a screen, not a legal determination: OSHA's own ITA Coverage
Application and the regulation are the authority. Sources were read on
osha.gov and law.cornell.edu on Dec 29 and Dec 30, 2026; Appendix B below
was checked against both copies (104 codes, identical).
"""

from __future__ import annotations

from datetime import date
from typing import Any

from . import coverage

# Appendix B to Subpart E of Part 1904: Forms 300 and 301 for 100+ employees (88 FR 47346).
APPENDIX_B_4 = frozenset({
    "1111", "1112", "1113", "1114", "1119", "1121", "1122", "1123", "1129", "1133", "1141", "1142",
    "1151", "1152", "1153", "2213", "2381", "3111", "3113", "3114", "3115", "3116", "3117", "3118",
    "3119", "3121", "3161", "3162", "3211", "3212", "3219", "3261", "3262", "3271", "3272", "3273",
    "3279", "3312", "3314", "3315", "3321", "3323", "3324", "3325", "3326", "3327", "3328", "3331",
    "3335", "3361", "3362", "3363", "3366", "3371", "3372", "3379", "4231", "4233", "4235", "4239",
    "4244", "4248", "4413", "4422", "4441", "4442", "4451", "4522", "4523", "4533", "4543", "4811",
    "4841", "4842", "4851", "4852", "4853", "4854", "4859", "4871", "4881", "4883", "4889", "4911",
    "4921", "4931", "5322", "5621", "5622", "6219", "6221", "6222", "6223", "6231", "6232", "6233",
    "6239", "6243", "7111", "7112", "7131", "7211", "7212", "7223",
})

# 2022 retail codes the appendix doesn't name, against the codes they replaced.
# True: every industry it replaced is in Appendix B. None: it mixes listed and unlisted ones.
APPENDIX_B_LATER_4: dict[str, bool | None] = {
    "4491": None,   # furniture (4421, not listed) and home furnishings (4422, listed)
    "4551": True,   # department stores (4522)
    "4552": True,   # warehouse clubs, supercenters, other general merchandise (4523)
    "4572": True,   # fuel dealers (in direct selling, 4543)
    "4595": True,   # used merchandise (4533)
    "4599": None,   # other miscellaneous retailers (mixes 4539, 4542, 4543)
    "5171": None, "5173": None, "5162": None,
}

SIZE_300A_DESIGNATED = coverage.DESIGNATED_SIZE_FLOOR      # 20
SIZE_300A_ALL = coverage.ALL_INDUSTRY_SIZE_FLOOR           # 250
SIZE_300_301 = 100
SMALL_COMPANY_MAX = 10                                     # 1904.1(a)(1)

REQUIRED = "required"
NOT_REQUIRED = "not_required"
CHECK_NAICS = "check_naics_code"
NEED_INFO = "need_more_information"
STATE_PLAN = "depends_on_state_plan"
NOT_THIS_RULE = "not_under_this_rule"

EMPLOYERS = ("private", "state_local", "federal")

ITA_URL = "https://www.osha.gov/injuryreporting"
RULE_URL = "https://www.osha.gov/laws-regs/regulations/standardnumber/1904/1904.41"
SOURCES = (
    {"what": "29 CFR 1904.41, electronic submission", "url": RULE_URL},
    {"what": "Appendix A to Subpart E (300A, 20 to 249 employees)",
     "url": "https://www.osha.gov/laws-regs/regulations/standardnumber/1904/1904SubpartEAppA"},
    {"what": "Appendix B to Subpart E (300 and 301, 100 or more employees)",
     "url": "https://www.osha.gov/laws-regs/regulations/standardnumber/1904/1904SubpartEAppB"},
    {"what": "Appendix A to Subpart B (partially exempt industries)",
     "url": "https://www.osha.gov/laws-regs/regulations/standardnumber/1904/1904subpartbappa"},
    {"what": "OSHA Injury Tracking Application, where submissions go", "url": ITA_URL},
)
HOW_TO_COUNT = ("Count each person employed at the establishment at any time during the calendar "
                "year once, including part-time, seasonal and temporary workers. The count is per "
                "site, not for the whole company.")
DISCLAIMER = ("A screen from 29 CFR 1904.41 and its appendices, not a legal determination. "
              "OSHA's ITA Coverage Application and the regulation itself decide.")


def appendix_b_class(naics: str | None) -> str | None:
    """'listed', 'not_listed', 'ambiguous', or None without a code."""
    if not naics:
        return None
    if len(naics) < 4:
        listed = any(c.startswith(naics) for c in APPENDIX_B_4)
        return "ambiguous" if listed else "not_listed"
    four = naics[:4]
    if four in APPENDIX_B_LATER_4:
        v = APPENDIX_B_LATER_4[four]
        return "ambiguous" if v is None else ("listed" if v else "not_listed")
    return "listed" if four in APPENDIX_B_4 else "not_listed"


def reporting_year(today: date | None = None) -> tuple[int, date]:
    """The calendar year whose forms are due next, and the due date (March 2 of the year after).

    Until March 2 the pending year is last year's; after it, this year's (due next March).
    A late submission is still accepted, so a missed deadline is reported, not hidden.
    """
    today = today or date.today()
    due_this_year = date(today.year, 3, 2)
    if today <= due_this_year:
        return today.year - 1, due_this_year
    return today.year, date(today.year + 1, 3, 2)


def _300a(employees: int | None, cls: str | None) -> tuple[str, str]:
    """(status, reason) for Form 300A under 1904.41(a)(1)."""
    if employees is not None and employees < SIZE_300A_DESIGNATED:
        return NOT_REQUIRED, (f"Fewer than {SIZE_300A_DESIGNATED} employees at this establishment: "
                              "Form 300A is not required.")
    if cls == "exempt":
        return NOT_REQUIRED, ("This industry is partially exempt from OSHA recordkeeping "
                              "(Appendix A to Subpart B), "
                              "so Form 300A is not required unless OSHA asks.")
    if cls is None:
        return NEED_INFO, ("Add the establishment's NAICS code: the industry decides whether 20 or 250 "
                           "is the threshold.")
    if cls == "ambiguous":
        return CHECK_NAICS, coverage.NOTES[coverage.CHECK_NAICS]
    if employees is None:
        if cls == "designated":
            return NEED_INFO, (f"Required if the establishment had {SIZE_300A_DESIGNATED} or more employees "
                               "(its industry is in Appendix A to Subpart E). Add the employee count.")
        return NEED_INFO, (f"Required only if the establishment had {SIZE_300A_ALL} or more employees. "
                           "Add the employee count.")
    if employees >= SIZE_300A_ALL:
        return REQUIRED, (f"{SIZE_300A_ALL} or more employees in an industry that keeps OSHA records: "
                          "Form 300A is required (1904.41(a)(1)(ii)).")
    if cls == "designated":
        return REQUIRED, (f"{SIZE_300A_DESIGNATED} to {SIZE_300A_ALL - 1} employees in an industry listed in "
                          "Appendix A to Subpart E: Form 300A is required (1904.41(a)(1)(i)).")
    return NOT_REQUIRED, (f"{SIZE_300A_DESIGNATED} to {SIZE_300A_ALL - 1} employees, and this industry "
                          "is not in Appendix A to Subpart E: Form 300A is required only at "
                          f"{SIZE_300A_ALL} or more.")


def _300_301(employees: int | None, cls: str | None, bcls: str | None) -> tuple[str, str]:
    """(status, reason) for Forms 300 and 301 under 1904.41(a)(2)."""
    if employees is not None and employees < SIZE_300_301:
        return NOT_REQUIRED, f"Fewer than {SIZE_300_301} employees: Forms 300 and 301 are not required."
    if cls == "exempt":
        return NOT_REQUIRED, "Partially exempt industry: Forms 300 and 301 are not required unless OSHA asks."
    if bcls is None:
        return NEED_INFO, "Add the NAICS code to check Appendix B to Subpart E."
    if bcls == "not_listed":
        return NOT_REQUIRED, ("This industry is not in Appendix B to Subpart E: "
                              "Forms 300 and 301 are not required.")
    if bcls == "ambiguous":
        return CHECK_NAICS, coverage.NOTES[coverage.CHECK_NAICS]
    if employees is None:
        return NEED_INFO, (f"Required if the establishment had {SIZE_300_301} or more employees "
                           "(its industry is in Appendix B to Subpart E). Add the employee count.")
    return REQUIRED, (f"{SIZE_300_301} or more employees in an industry listed in Appendix B to Subpart E: "
                      "Forms 300 and 301 are required too (1904.41(a)(2)).")


def check(
    employees: Any = None,
    naics: Any = None,
    *,
    employer: str = "private",
    company_max_at_once: Any = None,
    osha_notified: bool = False,
    today: date | None = None,
) -> dict[str, Any]:
    """Answer for one establishment.

    employees            people employed at the establishment at any time during the year, each once
    naics                the establishment's NAICS code (any edition, 2 to 6 digits)
    employer             'private', 'state_local' or 'federal'
    company_max_at_once  most employees the whole company had at one time in the year, if 10 or fewer
    osha_notified        OSHA sent a written notice asking for this establishment's records
    """
    if employer not in EMPLOYERS:
        raise ValueError(f"employer must be one of {', '.join(EMPLOYERS)}")
    n = coverage.parse_employees(employees)
    code = coverage.parse_naics(naics)
    company_max = coverage.parse_employees(company_max_at_once)
    year, due = reporting_year(today)
    cls = coverage.industry_class(code)
    bcls = appendix_b_class(code)

    reasons: list[str] = []
    if employer == "federal":
        a, b = (NOT_THIS_RULE, "Federal agencies keep injury records under 29 CFR 1960, not 1904.41."), None
    elif employer == "state_local":
        a, b = (STATE_PLAN, ("Federal OSHA does not cover state and local government employers. "
                             "If your state runs an OSHA-approved State Plan that covers public "
                             "employees, that plan decides; ask it.")), None
    elif company_max is not None and company_max <= SMALL_COMPANY_MAX:
        a, b = (NOT_REQUIRED, (f"The company had no more than {SMALL_COMPANY_MAX} employees at any one "
                               "time, so it is partially exempt from keeping OSHA records (1904.1) "
                               "and submits only if OSHA asks.")), None
    else:
        a, b = _300a(n, cls), _300_301(n, cls, bcls)

    if b is None:
        b = (a[0], "Same as Form 300A: Forms 300 and 301 follow the same coverage.")
    status_a, reason_a = a
    status_b, reason_b = b
    if osha_notified:
        status_a = REQUIRED
        reason_a = ("OSHA notified you in writing: submit what the notice asks for, whatever the "
                    "size and industry (1904.41(a)(3)). " + reason_a)
    reasons.append(reason_a)
    if status_b != status_a or employer == "private":
        reasons.append(reason_b)

    must_file = REQUIRED in (status_a, status_b)
    submit: list[str] = []
    if status_a == REQUIRED:
        submit.append("Form 300A (the annual summary)")
    if status_b == REQUIRED:
        submit.append("Forms 300 and 301 (the log and the incident reports), "
                      "without employee names or addresses")
    if must_file:
        submit.append("the establishment's Employer Identification Number (EIN) and the legal company name")

    return {
        "establishment": {"employees": n, "naics": code, "employer": employer,
                          "company_max_at_once": company_max, "osha_notified": bool(osha_notified)},
        "form_300a": status_a,
        "forms_300_301": status_b,
        "must_file": must_file,
        "headline": headline(status_a, status_b, year, due),
        "reasons": reasons,
        "submit": submit,
        "calendar_year": year,
        "due": due.isoformat(),
        "where": ITA_URL if must_file else None,
        "how_to_count": HOW_TO_COUNT,
        "rule": "29 CFR 1904.41",
        "sources": [dict(s) for s in SOURCES],
        "disclaimer": DISCLAIMER,
    }


def headline(status_a: str, status_b: str, year: int, due: date) -> str:
    when = f"{due:%B} {due.day}, {due.year}"
    if status_b == REQUIRED:
        return f"Yes: Form 300A and Forms 300 and 301 for {year}, due {when}."
    if status_a == REQUIRED:
        return f"Yes: Form 300A for {year}, due {when}."
    if status_a == NOT_REQUIRED and status_b == NOT_REQUIRED:
        return "No: this establishment does not have to submit unless OSHA asks in writing."
    if status_a == STATE_PLAN:
        return ("It depends on your state: federal OSHA's rule does not cover state and local "
                "government, so a State Plan decides.")
    if status_a == NOT_THIS_RULE:
        return "No: federal agencies report under a different rule (29 CFR 1960)."
    if CHECK_NAICS in (status_a, status_b):
        return "Can't tell from this NAICS code yet: a six-digit code settles it."
    return "Can't tell yet: add the employee count and NAICS code."
