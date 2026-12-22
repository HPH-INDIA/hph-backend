"""Read the abstraction template out of an .xlsx file and write finished rows
back into it. Only the cells of the rows being written change; every other
row, sheet tab and cell format is left as it was.
"""
import datetime as dt
from dataclasses import dataclass, field
from io import BytesIO
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from app.abstraction.template import BY_KEY, COLUMNS, EDITABLE_KEYS, ROW_KEY_FIELDS

HEADER_SEARCH_ROWS = 15
DATE_FORMAT = "mm-dd-yy"


class SheetLayoutError(Exception):
    """The workbook isn't in the abstraction template layout."""


@dataclass
class ParsedRow:
    row_number: int
    values: dict


@dataclass
class ParsedSheet:
    worksheet: str
    header_row: int
    columns: dict  # template key -> 1-based column number
    rows: list = field(default_factory=list)
    skipped_blank_identity: int = 0


def cell_text(value, kind):
    """A cell value as the text the app stores."""
    if value is None:
        return ""
    if isinstance(value, dt.datetime):
        return value.date().isoformat()
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value).strip()
    if kind == "date" and text:
        return _date_text(text)
    return text


def _date_text(text):
    for pattern in ("%Y-%m-%d", "%m/%d/%Y", "%m-%d-%Y", "%m/%d/%y"):
        try:
            return dt.datetime.strptime(text[:10] if pattern == "%Y-%m-%d" else text, pattern).date().isoformat()
        except ValueError:
            continue
    return text


def _open(data, data_only):
    try:
        return load_workbook(BytesIO(data), data_only=data_only)
    except (BadZipFile, InvalidFileException, KeyError, ValueError) as error:
        raise SheetLayoutError("That file isn't an Excel workbook (.xlsx).") from error


def _locate(workbook):
    """Find the tab and header row that hold every template column."""
    best_missing = None
    for worksheet in workbook.worksheets:
        for row_number in range(1, min(worksheet.max_row, HEADER_SEARCH_ROWS) + 1):
            found = {}
            for cell in worksheet[row_number]:
                key = str(cell.value).strip() if cell.value is not None else ""
                if key in BY_KEY and key not in found:
                    found[key] = cell.column
            missing = [column.key for column in COLUMNS if column.key not in found]
            if not missing:
                return worksheet, row_number, found
            if found and (best_missing is None or len(missing) < len(best_missing)):
                best_missing = missing
    if best_missing is not None and len(best_missing) < len(COLUMNS):
        raise SheetLayoutError(
            "That workbook isn't in the abstraction template layout. Missing columns: " + ", ".join(best_missing))
    raise SheetLayoutError("That workbook isn't in the abstraction template layout.")


def _row_values(worksheet, row_number, columns):
    return {key: cell_text(worksheet.cell(row=row_number, column=column).value, BY_KEY[key].type)
            for key, column in columns.items()}


def parse_workbook(data):
    workbook = _open(data, data_only=True)
    worksheet, header_row, columns = _locate(workbook)
    parsed = ParsedSheet(worksheet=worksheet.title, header_row=header_row, columns=columns)
    for row_number in range(header_row + 1, worksheet.max_row + 1):
        values = _row_values(worksheet, row_number, columns)
        if not any(values.values()):
            continue
        if not any(values[key] for key in ROW_KEY_FIELDS):
            parsed.skipped_blank_identity += 1
            continue
        parsed.rows.append(ParsedRow(row_number=row_number, values=values))
    return parsed


def _typed(column, text):
    if text == "":
        return None
    try:
        if column.type == "date":
            return dt.date.fromisoformat(text)
        if column.type == "int":
            return int(text)
        if column.type == "num":
            number = float(text)
            return int(number) if number.is_integer() else number
    except ValueError:
        return text
    return text


def apply_updates(data, updates, row_key_of):
    """Write `updates` ({row_key: values}) into the workbook.

    Rows are found by their keyed identity, not by a remembered row number, so
    rows that were sorted, inserted or deleted in Excel are still matched.
    Returns (new file bytes, set of row keys written).
    """
    workbook = _open(data, data_only=False)
    worksheet, header_row, columns = _locate(workbook)
    written = set()
    for row_number in range(header_row + 1, worksheet.max_row + 1):
        identity = {key: cell_text(worksheet.cell(row=row_number, column=columns[key]).value, BY_KEY[key].type)
                    for key in ROW_KEY_FIELDS}
        if not any(identity.values()):
            continue
        row_key = row_key_of(identity)
        if row_key not in updates or row_key in written:
            continue
        for key, text in updates[row_key].items():
            if key not in EDITABLE_KEYS:
                continue
            column = BY_KEY[key]
            cell = worksheet.cell(row=row_number, column=columns[key])
            cell.value = _typed(column, text or "")
            if column.type == "date" and cell.value is not None and cell.number_format == "General":
                cell.number_format = DATE_FORMAT
        written.add(row_key)
    output = BytesIO()
    workbook.save(output)
    return output.getvalue(), written
