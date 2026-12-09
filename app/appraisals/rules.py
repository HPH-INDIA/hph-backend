"""Pure appraisal rules shared by every area: period dates and labels, deadlines and days left, and when
a question counts as answered.

The browser mirrors these in ``src/features/appraisals/rules.ts``; both are tested from the
same worked cases (``tests/appraisal_rule_cases.json``). Dates are judged in India time.
"""
import calendar
import datetime as dt
from zoneinfo import ZoneInfo

INDIA = ZoneInfo("Asia/Kolkata")
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
DEADLINE_TIME = dt.time(23, 59)


def _month_start(year, month):
    """The first day of `month` counted from January of `year` (month may run past 12)."""
    year, month = year + (month - 1) // 12, (month - 1) % 12 + 1
    return dt.date(year, month, 1)


def _month_end(first_day):
    return first_day.replace(day=calendar.monthrange(first_day.year, first_day.month)[1])


def _span(fy_start_year, fy_start_month, first_offset, months):
    start = _month_start(fy_start_year, fy_start_month + first_offset)
    return start, _month_end(_month_start(start.year, start.month + months - 1))


def period_dates(period_type, fy_start_month, *, quarter=None, half=None, fy_start_year=None, start=None, end=None):
    """(start, end) of a period. A financial year starts on the 1st of `fy_start_month` of `fy_start_year`;
    quarters and halves follow it. A custom period keeps its own dates."""
    if period_type == "quarterly":
        return _span(fy_start_year, fy_start_month, (quarter - 1) * 3, 3)
    if period_type == "half":
        return _span(fy_start_year, fy_start_month, (half - 1) * 6, 6)
    if period_type == "annual":
        return _span(fy_start_year, fy_start_month, 0, 12)
    return start, end


def fy_start_year_of(day, fy_start_month):
    """The calendar year in which the financial year holding `day` starts."""
    return day.year if day.month >= fy_start_month else day.year - 1


def months_into_fy(day, fy_start_month):
    return (day.month - fy_start_month) % 12


def fy_label(fy_start_year, fy_start_month):
    if fy_start_month == 1:
        return f"FY{fy_start_year}"
    return f"FY{fy_start_year}-{(fy_start_year + 1) % 100:02d}"


def _month_range(start, end):
    if start.year == end.year:
        return f"{MONTHS[start.month - 1]}–{MONTHS[end.month - 1]} {end.year}"
    return f"{MONTHS[start.month - 1]} {start.year}–{MONTHS[end.month - 1]} {end.year}"


def _day(value):
    return f"{value.day} {MONTHS[value.month - 1]} {value.year}"


def period_label(period_type, start, end, fy_start_month):
    """For example "Q3 FY2026-27 (Oct–Dec 2026)" or "Custom (1 Sep 2026 – 30 Nov 2026)"; None when unset."""
    if period_type is None or start is None or end is None:
        return None
    if period_type == "custom":
        return f"Custom ({_day(start)} – {_day(end)})"
    fy = fy_label(fy_start_year_of(start, fy_start_month), fy_start_month)
    if period_type == "quarterly":
        name = f"Q{months_into_fy(start, fy_start_month) // 3 + 1}"
    elif period_type == "half":
        name = f"H{months_into_fy(start, fy_start_month) // 6 + 1}"
    else:
        name = "Annual"
    return f"{name} {fy} ({_month_range(start, end)})"


def india_now():
    return dt.datetime.now(INDIA)


def india_date(moment):
    return moment.astimezone(INDIA).date()


def deadline(sent_at, window_mode, window_days=None, fixed_end=None):
    """When a form sent at `sent_at` closes: 23:59 India time on the send date plus the window's days,
    or the fixed end. None when the window is not set."""
    if window_mode == "fixed":
        return fixed_end
    if window_mode == "days" and window_days:
        return dt.datetime.combine(india_date(sent_at) + dt.timedelta(days=window_days), DEADLINE_TIME, tzinfo=INDIA)
    return None


def days_left(deadline_at, now):
    """Calendar days from `now` to the deadline's day, in India time (0 on the day, negative after)."""
    return (india_date(deadline_at) - india_date(now)).days


def days_left_label(days):
    if days < 0:
        return "Overdue"
    if days == 0:
        return "Due today"
    return "1 day left" if days == 1 else f"{days} days left"


# ---- answered rules ------------------------------------------------------------

MANDATORY = "This question is mandatory."
GOAL_PARTS = ("goal", "target", "achieved")


def _filled(text):
    return isinstance(text, str) and text.strip() != ""


def answered(question_type, settings, value):
    """Whether `value` counts as an answer to a question of `question_type` with `settings` (spec, section 4).

    Text is not blank (a long text also meets its minimum length); multiple choice has at least the
    minimum picks (1 when unset); a grid has every row rated; a goal has goal, target and achieved;
    a file question has at least one file; every other type has a value.
    """
    settings = settings or {}
    if value is None:
        return False
    if question_type in ("short", "long"):
        minimum = max(1, settings.get("minLength") or 0) if question_type == "long" else 1
        return isinstance(value, str) and len(value.strip()) >= minimum
    if question_type == "single":
        return isinstance(value, dict) and _filled(value.get("key"))
    if question_type == "multi":
        keys = value.get("keys") if isinstance(value, dict) else None
        return isinstance(keys, list) and len(keys) >= max(1, settings.get("minPicks") or 1)
    if question_type == "rating":
        return isinstance(value, dict) and isinstance(value.get("value"), int)
    if question_type == "yesno":
        return isinstance(value, dict) and value.get("value") in ("yes", "no")
    if question_type == "grid":
        rows = settings.get("rows") or []
        return isinstance(value, dict) and bool(rows) and all(isinstance(value.get(row["key"]), int) for row in rows)
    if question_type == "goal":
        return isinstance(value, dict) and all(_filled(value.get(part)) for part in GOAL_PARTS)
    if question_type == "file":
        return isinstance(value, list) and len(value) >= 1
    if question_type in ("dropdown", "date"):
        return _filled(value)
    if question_type == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return False


def mandatory_message(question_type, settings):
    """What an unanswered mandatory question says: the minimum picks or length when the question has one."""
    settings = settings or {}
    if question_type == "multi" and (settings.get("minPicks") or 1) > 1:
        return f"{MANDATORY} Pick at least {settings['minPicks']}."
    if question_type == "long" and settings.get("minLength"):
        return f"{MANDATORY} Write at least {settings['minLength']} characters."
    return MANDATORY
