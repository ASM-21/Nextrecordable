"""Excel uploads: a broker's book often leaves the agency system as .xlsx, not .csv.

`xlsx_to_csv` turns the first sheet of a workbook into the same CSV bytes an
upload would have carried, so every book endpoint reads one format. Cells come
through as a spreadsheet shows them: dates as YYYY-MM-DD, whole numbers without
".0" (ZIPs and NAICS codes are often stored as numbers), blank rows dropped.
Formulas are read as their last saved value, never evaluated.
"""

from __future__ import annotations

import csv
import io
from datetime import date, datetime

XLSX_MAGIC = b"PK\x03\x04"   # an .xlsx file is a zip archive


class SpreadsheetError(ValueError):
    """The upload says it is a workbook but can't be read as one."""


def is_xlsx(data: bytes) -> bool:
    return data[:4] == XLSX_MAGIC


def _cell(v: object) -> str:
    if v is None:
        return ""
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


def xlsx_to_csv(data: bytes, *, max_rows: int) -> bytes:
    """First sheet of an .xlsx as UTF-8 CSV bytes, reading at most `max_rows` non-blank rows plus one."""
    import openpyxl

    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:  # zipfile, XML and openpyxl errors all mean the same thing to the broker
        raise SpreadsheetError("The file could not be read as an Excel workbook (.xlsx).") from exc
    try:
        if not wb.worksheets:
            raise SpreadsheetError("The workbook has no sheets.")
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        kept = 0
        for row in wb.worksheets[0].iter_rows(values_only=True):
            cells = [_cell(v) for v in row]
            while cells and not cells[-1]:
                cells.pop()
            if not any(cells):
                continue
            w.writerow(cells)
            kept += 1
            if kept > max_rows:      # header plus one row past the limit, so the caller's check fires
                break
        return buf.getvalue().encode("utf-8")
    finally:
        wb.close()
