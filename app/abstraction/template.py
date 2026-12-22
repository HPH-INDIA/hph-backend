"""The quality measures abstraction template: the 46 sheet columns in sheet
order, the five measure groups and each group's allowed measure statuses.

The sheet is matched by header text (trimmed), never by column position, so
columns may be reordered or extra columns added without breaking the link.
"""
import re
from dataclasses import dataclass

STATUS_OPTIONS = {
    "dm": ("≤9", ">9", "Exclusion", "Not Done", "No DM Diagnosis", "No 2026 Encounter"),
    "bcs": ("Mammo 10/1/2024- 12/31/2026", "Mammo out of date", "None Found", "Exclusion", "No 2026 Encounter"),
    "ccs": ("Provider Code Meets", "Colonoscopy 2017-2026", "Flex Sig/CT Colonography 2022-2026",
            "Cologuard 2024-2026", "FOBT 2026", "Out of Date", "None Found", "Exclusion", "No 2026 Encounter"),
    "dep": ("Neg", "Pos w/ FU Plan", "Pos NO PLAN", "Not Done", "Bipolar Exclusion", "Exception or Refusal",
            "No 2026 Encounter"),
    "bp": ("SBP<140 AND DBP<90", "BP out of range", "Not Done", "No HTN Dx", "Exclusion", "No 2026 Encounter"),
}

GROUPS = (
    {"id": "dm", "name": "Diabetes"},
    {"id": "bcs", "name": "Breast cancer screening"},
    {"id": "ccs", "name": "Colorectal cancer screening"},
    {"id": "dep", "name": "Depression screening"},
    {"id": "bp", "name": "Blood pressure"},
)
GROUP_IDS = tuple(group["id"] for group in GROUPS)

# (header exactly as in the sheet, type, group). Types: text, int, num, date,
# notes, status, filter. Groups: id (who the patient is), details, or a measure.
_RAW = (
    ("ASSOCIATED_PRACTICE", "text", "id"), ("Assigned Abstractor", "text", "id"), ("BENE_MBI_ID", "text", "id"),
    ("BENE_1ST_NAME", "text", "id"), ("BENE_LAST_NAME", "text", "id"), ("BENE_SEX_CD", "int", "id"),
    ("BENE_BRTH_DT", "date", "id"),
    ("BENE_DEATH_DT", "date", "details"), ("Patient Notes", "notes", "details"),
    ("DM_FILTER", "filter", "dm"), ("Diabetes Dx Date", "date", "dm"), ("Diabetes Code", "text", "dm"),
    ("A1c Date", "date", "dm"), ("A1c Code", "text", "dm"), ("A1c Value", "num", "dm"),
    ("DM Measure Status", "status", "dm"), ("DM Notes", "notes", "dm"),
    ("BCS_FILTER", "filter", "bcs"), ("BCS Date", "date", "bcs"), ("BCS Code", "text", "bcs"),
    ("BCS Measure Status", "status", "bcs"), ("BCS Notes", "notes", "bcs"),
    ("CCS_FILTER", "filter", "ccs"), ("CCS Code", "text", "ccs"), ("CCS Date", "date", "ccs"),
    ("CCS Measure Status", "status", "ccs"), ("CCS Notes", "notes", "ccs"),
    ("DEP_FILTER", "filter", "dep"), ("DEP Encounter Date", "date", "dep"), ("DEP Encounter Code", "text", "dep"),
    ("DEP Code", "text", "dep"), ("DEP Screening Date", "date", "dep"), ("DEP Measure Status", "status", "dep"),
    ("DEP Notes", "notes", "dep"),
    ("HTN_FILTER", "filter", "bp"), ("HTN Dx Date", "date", "bp"), ("HTN Dx Code", "text", "bp"),
    ("BP Date", "date", "bp"), ("Sys BP", "int", "bp"), ("Dia BP", "int", "bp"), ("Sys Code", "text", "bp"),
    ("Dia Code", "text", "bp"), ("BP Measure Status", "status", "bp"), ("BP Notes ", "notes", "bp"),
    ("Date Completed ", "date", "details"), ("IRR", "text", "details"),
)


COMPLETED_KEY = "Date Completed"


@dataclass(frozen=True)
class Column:
    index: int
    header: str
    key: str
    type: str
    group: str

    @property
    def written(self):
        """Columns the app writes back to the sheet."""
        return self.group != "id" and self.type != "filter"

    @property
    def editable(self):
        """Columns a person fills in. The completion date is written but set by the app."""
        return self.written and self.key != COMPLETED_KEY

    @property
    def options(self):
        return STATUS_OPTIONS[self.group] if self.type == "status" else None


COLUMNS = tuple(Column(i, header, header.strip(), kind, group) for i, (header, kind, group) in enumerate(_RAW))
BY_KEY = {column.key: column for column in COLUMNS}
PRACTICE_KEY = "ASSOCIATED_PRACTICE"
ABSTRACTOR_KEY = "Assigned Abstractor"
# Stored encrypted, never in the plain JSON column.
IDENTITY_KEYS = ("BENE_MBI_ID", "BENE_1ST_NAME", "BENE_LAST_NAME", "BENE_SEX_CD", "BENE_BRTH_DT")
ROW_KEY_FIELDS = ("BENE_MBI_ID", "BENE_1ST_NAME", "BENE_LAST_NAME")
FILTER_KEY = {column.group: column.key for column in COLUMNS if column.type == "filter"}
STATUS_KEY = {column.group: column.key for column in COLUMNS if column.type == "status"}
# Every column sync writes: what people enter, plus the completion date the app sets.
EDITABLE_KEYS = frozenset(column.key for column in COLUMNS if column.written)

_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MAX_TEXT = 2000


def needed(values, group_id):
    """A measure group is not needed when its FILTER cell is the number 0."""
    raw = str(values.get(FILTER_KEY[group_id]) or "").strip()
    if raw == "":
        return True
    try:
        return float(raw) != 0
    except ValueError:
        return True


def needed_groups(values):
    return [group_id for group_id in GROUP_IDS if needed(values, group_id)]


def clean_value(column, raw):
    """Validate one edited value; returns the stored string or raises ValueError."""
    value = "" if raw is None else str(raw).strip()
    if value == "":
        return ""
    if len(value) > MAX_TEXT:
        raise ValueError(f"{column.key} is longer than {MAX_TEXT} characters.")
    if column.type == "date":
        if not _ISO_DATE.match(value):
            raise ValueError(f"{column.key} must be a date (YYYY-MM-DD).")
        from datetime import date
        date.fromisoformat(value)
    elif column.type == "int":
        if not re.fullmatch(r"-?\d+", value):
            raise ValueError(f"{column.key} must be a whole number.")
    elif column.type == "num":
        try:
            float(value)
        except ValueError:
            raise ValueError(f"{column.key} must be a number.") from None
    elif column.type == "status" and value not in column.options:
        raise ValueError(f"{column.key} must be one of the listed statuses.")
    return value


def describe():
    """The template as the web app needs it."""
    return {
        "groups": list(GROUPS),
        "columns": [{
            "key": column.key, "type": column.type, "group": column.group, "editable": column.editable,
            "options": list(column.options) if column.options else None,
        } for column in COLUMNS],
    }
