"""Was an account required to file Form 300A with OSHA? A note for unmatched book rows.

A broker's first question about a book result is why some accounts came back
unmatched. Most of the time the answer is that the site never had to file: the
electronic Form 300A rule (29 CFR 1904.41(a)(1)) covers

  - establishments with 250 or more employees in any industry that must keep
    OSHA injury records, that is, every industry except the partially exempt
    ones (non-mandatory Appendix A to Subpart B of Part 1904); and
  - establishments with 20 to 249 employees in the designated industries of
    Appendix A to Subpart E of Part 1904.

When the upload carries an employee count and a NAICS code, an unmatched row
can say which of those it is. "Appears required, no filing found" is worth
raising with the account: either the match failed (check the name and address
first) or the site has not been submitting, which OSHA can cite.

This is a screen for a conversation, not a legal determination. The size test
is per establishment (the site, not the company); state plans may add their
own rules; public employers file only where a state plan requires it.

Both appendices are written in NAICS 2007 codes. Uploads often carry 2012,
2017 or 2022 codes; the few four-digit codes those editions added or reused
are mapped below, and a code whose meaning changed between editions comes
back as "check the NAICS code" instead of a guess.

Sources, as published on osha.gov and law.cornell.edu (read Dec 29, 2026):
Appendix A to Subpart E (81 FR 29693, May 12 2016; 88 FR 47346, July 21 2023)
and Appendix A to Subpart B (NAICS update rule of Sept 18 2014).
"""

from __future__ import annotations

import re
from typing import Any

# Appendix A to Subpart E of Part 1904: designated industries for 20 to 249 employees.
DESIGNATED_SECTORS = frozenset({"11", "22", "23", "31", "32", "33", "42"})
DESIGNATED_4 = frozenset({
    "4413", "4421", "4422", "4441", "4442", "4451", "4452", "4522", "4523", "4533", "4542", "4543",
    "4811", "4841", "4842", "4851", "4852", "4853", "4854", "4855", "4859", "4871", "4881", "4882",
    "4883", "4884", "4889", "4911", "4921", "4922", "4931", "5152", "5311", "5321", "5322", "5323",
    "5617", "5621", "5622", "5629", "6219", "6221", "6222", "6223", "6231", "6232", "6233", "6239",
    "6242", "6243", "7111", "7112", "7121", "7131", "7132", "7211", "7212", "7223", "8113", "8123",
})

# Non-mandatory Appendix A to Subpart B of Part 1904: partially exempt from keeping records.
EXEMPT_4 = frozenset({
    "4412", "4431", "4461", "4471", "4481", "4482", "4483", "4511", "4512", "4531", "4532", "4812",
    "4861", "4862", "4869", "4879", "4885", "5111", "5112", "5121", "5122", "5151", "5172", "5173",
    "5179", "5181", "5182", "5191", "5211", "5221", "5222", "5223", "5231", "5232", "5239", "5241",
    "5242", "5251", "5259", "5312", "5331", "5411", "5412", "5413", "5414", "5415", "5416", "5417",
    "5418", "5511", "5611", "5614", "5615", "5616", "6111", "6112", "6113", "6114", "6115", "6116",
    "6117", "6211", "6212", "6213", "6214", "6215", "6244", "7114", "7115", "7213", "7221", "7222",
    "7224", "8112", "8114", "8121", "8122", "8131", "8132", "8133", "8134", "8139",
})

# Four-digit codes from NAICS 2012, 2017 and 2022 that the 2007-coded appendices don't name,
# with the class of the 2007 industries they replaced. "ambiguous": the code mixes classes
# or means different things in different editions, so the six-digit code decides.
LATER_EDITION_4: dict[str, str] = {
    # 2012: restaurants (7221 and 7222 merged)
    "7225": "exempt",
    # 2017 and 2022 reuse 5171 and 5173 for wired and wireless carriers
    "5171": "ambiguous", "5173": "ambiguous",
    # 2022 retail trade
    "4491": "designated",   # furniture and home furnishings (4421, 4422)
    "4492": "exempt",       # electronics and appliances (4431)
    "4551": "designated",   # department stores (4522)
    "4552": "designated",   # warehouse clubs, supercenters, other general merchandise (4523)
    "4561": "exempt",       # health and personal care (4461)
    "4571": "exempt",       # gasoline stations (4471)
    "4572": "designated",   # fuel dealers (in direct selling, 4543)
    "4581": "exempt",       # clothing and accessories (4481)
    "4582": "exempt",       # shoes (4482)
    "4583": "exempt",       # jewelry, luggage, leather goods (4483)
    "4591": "exempt",       # sporting goods, hobby, musical instruments (4511)
    "4592": "exempt",       # book retailers and news dealers (4512)
    "4593": "exempt",       # florists (4531)
    "4594": "exempt",       # office supplies, stationery, gifts (4532)
    "4595": "designated",   # used merchandise (4533)
    "4599": "ambiguous",    # other miscellaneous retailers (mixes 4539, 4542, 4543)
    # 2022 information sector
    "5131": "exempt",       # publishers (5111)
    "5132": "exempt",       # software publishers (5112)
    "5161": "exempt",       # radio and television broadcasting stations (5151)
    "5162": "ambiguous",    # media streaming and other networks (mixes 5152 and 5191)
    "5178": "exempt",       # all other telecommunications (5179)
    "5192": "exempt",       # web search portals, libraries, other information services (5191, 5181)
}

DESIGNATED_SIZE_FLOOR = 20
ALL_INDUSTRY_SIZE_FLOOR = 250

# Short codes for the spreadsheet column; NOTES give the sentence a broker reads.
REQUIRED = "required_no_filing_found"
REQUIRED_IF_20 = "required_if_20_plus"
REQUIRED_IF_250 = "required_if_250_plus"
NOT_REQUIRED_SIZE = "not_required_under_20"
NOT_REQUIRED_INDUSTRY_SIZE = "not_required_under_250_in_industry"
NOT_REQUIRED_EXEMPT = "not_required_exempt_industry"
CHECK_NAICS = "check_naics_code"
UNKNOWN = "unknown_add_employees_and_naics"

NOTES = {
    REQUIRED: ("Appears required to file Form 300A and no filing was found. Check the name and address "
               "first; if they are right, the site may not be submitting, which is worth raising."),
    REQUIRED_IF_20: "Required to file if the site has 20 or more employees (its industry is on OSHA's list).",
    REQUIRED_IF_250: "Required to file only if the site has 250 or more employees.",
    NOT_REQUIRED_SIZE: "Not required to file: under 20 employees at the site.",
    NOT_REQUIRED_INDUSTRY_SIZE: ("Not required to file: under 250 employees and its industry is not on "
                                 "OSHA's list for 20 to 249."),
    NOT_REQUIRED_EXEMPT: "Not required to file: its industry is partially exempt from OSHA recordkeeping.",
    CHECK_NAICS: ("Can't tell from this NAICS code: it is missing digits, mixes industries, or means "
                  "different things in different NAICS editions. A six-digit code settles it."),
    UNKNOWN: "Can't tell: add the site's employee count and NAICS code to the upload.",
}

EXPORT_COLUMNS = ("filing_requirement", "filing_requirement_note")


def parse_employees(text: Any) -> int | None:
    """Employee count from a cell: '85', '1,200', '85.0', '120 FTE'. None when unreadable."""
    if text is None:
        return None
    m = re.search(r"\d[\d,]*(?:\.\d+)?", str(text))
    if not m:
        return None
    try:
        n = float(m.group(0).replace(",", ""))
    except ValueError:
        return None
    return round(n) if n >= 0 else None


def parse_naics(text: Any) -> str | None:
    """Digits of a NAICS code from a cell: '332710', '3327', '33-27', '332710.0'. None when empty."""
    if text is None:
        return None
    s = str(text).strip()
    if s.endswith(".0"):
        s = s[:-2]
    digits = re.sub(r"\D", "", s)
    return digits[:6] or None


def industry_class(naics: str | None) -> str | None:
    """'designated', 'exempt', 'neither' (records kept, 250+ only), 'ambiguous', or None if no code."""
    if not naics:
        return None
    sector = naics[:2]
    if sector in DESIGNATED_SECTORS:
        return "designated"
    if len(naics) < 4:
        return "ambiguous"
    four = naics[:4]
    if four in LATER_EDITION_4:
        return LATER_EDITION_4[four]
    if four in DESIGNATED_4:
        return "designated"
    if four in EXEMPT_4:
        return "exempt"
    if sector == "92":   # public administration: state plans decide
        return "ambiguous"
    return "neither"


def requirement(employees: int | None, naics: str | None) -> str:
    """Filing requirement code for one establishment (see NOTES)."""
    cls = industry_class(naics)
    if employees is not None and employees < DESIGNATED_SIZE_FLOOR:
        return NOT_REQUIRED_SIZE
    if cls == "exempt":
        return NOT_REQUIRED_EXEMPT
    if cls is None:
        return UNKNOWN
    if cls == "ambiguous":
        return CHECK_NAICS
    if cls == "designated":
        return REQUIRED_IF_20 if employees is None else REQUIRED
    # neither designated nor exempt: 250+ only
    if employees is None:
        return REQUIRED_IF_250
    return REQUIRED if employees >= ALL_INDUSTRY_SIZE_FLOOR else NOT_REQUIRED_INDUSTRY_SIZE


def annotate(unmatched: list[dict[str, Any]], rows: list[dict[str, str]]) -> None:
    """Add filing_requirement and its note to each unmatched row, in place.

    `rows` are the parsed upload rows (1-based `input_row`). Rows without an
    employee count or NAICS code still get a note, so the column is never blank.
    """
    for u in unmatched:
        i = int(u.get("input_row") or 0) - 1
        src = rows[i] if 0 <= i < len(rows) else {}
        code = requirement(parse_employees(src.get("account_employees")), parse_naics(src.get("account_naics")))
        u["filing_requirement"] = code
        u["filing_requirement_note"] = NOTES[code]


def tally(unmatched: list[dict[str, Any]]) -> dict[str, int]:
    """Unmatched rows by filing requirement, most common first."""
    counts: dict[str, int] = {}
    for u in unmatched:
        code = u.get("filing_requirement")
        if code:
            counts[code] = counts.get(code, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))
