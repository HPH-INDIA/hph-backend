"""Pure appraisal rules shared by every area: period dates and labels, deadlines and days left, when
a question counts as answered, and ratings and scoring (rating items, suggested score, gaps, finalise checks).

The browser mirrors these in ``src/features/appraisals/rules.ts``; both are tested from the
same worked cases (``tests/appraisal_rule_cases.json``). Dates are judged in India time.
"""
import calendar
import datetime as dt
import math
from collections import namedtuple
from fractions import Fraction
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


# ---- ratings and scoring (spec, section 7) -------------------------------------------
#
# These take questions as the form serialises them ({key, type, label, weight, answeredBy, settings}) and say nothing
# about who the reviewer is, so the lead's review and the manager's use the same rules. A rating item's key is the
# question key, or "<question key>:<row key>" for a grid row; ratings are {item key: 1..5}, comments {question key: text}.

REVIEW_SCALE = 5
EXTREME_RATINGS = (1, REVIEW_SCALE)
NOT_RATED_TYPES = ("file",)

RatingItem = namedtuple("RatingItem", "key question_key row_key weight")
Suggestion = namedtuple("Suggestion", "value shown rounded exact")


def item_key(question_key, row_key=None):
    return question_key if row_key is None else f"{question_key}:{row_key}"


def rating_items(questions):
    """Every employee-answered question except file uploads, in order; each grid row is its own item carrying its
    question's weight. The caller passes only the questions the employee can see."""
    items = []
    for question in questions:
        if question.get("answeredBy") != "employee" or question["type"] in NOT_RATED_TYPES:
            continue
        weight = question.get("weight", 1)
        if question["type"] == "grid":
            items += [RatingItem(item_key(question["key"], row["key"]), question["key"], row["key"], weight)
                      for row in (question.get("settings") or {}).get("rows") or []]
        else:
            items.append(RatingItem(question["key"], question["key"], None, weight))
    return items


def _rating(ratings, key):
    value = (ratings or {}).get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _half_up(fraction, places=0):
    """`fraction` rounded half up to `places` decimal places, as a Fraction (exact, so both sides agree)."""
    scale = 10 ** places
    return Fraction(math.floor(fraction * scale + Fraction(1, 2)), scale)


def _shown(fraction):
    """One decimal place, halves rounded up; a whole number keeps its ".0"."""
    return f"{float(_half_up(fraction, 1)):.1f}"


def suggested_score(items, ratings):
    """Σ (weight × rating) ÷ Σ weight over the rated items, or None when no rated item has a weight. `shown` is the
    value to one decimal place and `rounded` the nearest whole number (the default final rating)."""
    rated = [(item.weight, _rating(ratings, item.key)) for item in items if _rating(ratings, item.key) is not None]
    total_weight = sum(weight for weight, _ in rated)
    if not total_weight:
        return None
    exact = Fraction(sum(weight * rating for weight, rating in rated), total_weight)
    return Suggestion(float(exact), _shown(exact), int(_half_up(exact)), exact)


def reason_needed(final, suggested):
    """A reason is needed when the final rating is 1 or more away from the unrounded suggestion."""
    if final is None or suggested is None:
        return False
    return abs(Fraction(final) - Fraction(suggested)) >= 1


def gap(self_rating, scale, rating):
    """How far `rating` is from a self-rating on a 1..`scale` scale converted to 5 points (self × 5 ÷ scale), as
    shown ("2", "2.3"), when it is 2 or more away; None otherwise. Compared in whole numbers, so exactly 2 is flagged."""
    if not isinstance(self_rating, int) or not isinstance(rating, int) or not scale:
        return None
    difference = abs(self_rating * REVIEW_SCALE - rating * scale)
    if difference < 2 * scale:
        return None
    away = _half_up(Fraction(difference, scale), 1)
    return str(int(away)) if away.denominator == 1 else f"{float(away):.1f}"


def self_ratings(question, answer):
    """{item key: self-rating} for a rating question or each grid row; empty for other types."""
    if not isinstance(answer, dict):
        return {}
    if question["type"] == "rating":
        return {question["key"]: answer.get("value")}
    if question["type"] == "grid":
        return {item_key(question["key"], row["key"]): answer.get(row["key"]) for row in (question.get("settings") or {}).get("rows") or []}
    return {}


def _commented(comments, question_key):
    return _filled((comments or {}).get(question_key))


def gap_flags(questions, answers, ratings):
    """{item key: how far away} for every rating question and grid row whose rating is flagged against the self-rating."""
    flags = {}
    for question in questions:
        scale = (question.get("settings") or {}).get("scale") or REVIEW_SCALE
        for key, self_rating in self_ratings(question, (answers or {}).get(question["key"])).items():
            away = gap(self_rating, scale, _rating(ratings, key))
            if away is not None:
                flags[key] = away
    return flags


def gap_questions(questions, answers, ratings, comments):
    """Keys of the questions with a flagged gap and no comment, in order. One comment clears every flag on a question."""
    flagged = {item.question_key for item in rating_items(questions) if item.key in gap_flags(questions, answers, ratings)}
    return [question["key"] for question in questions if question["key"] in flagged and not _commented(comments, question["key"])]


def extreme_questions(items, ratings, comments):
    """Keys of the questions with a rating of 1 or 5 on any item and no comment, in order (the manager's rule)."""
    keys = []
    for item in items:
        if _rating(ratings, item.key) in EXTREME_RATINGS and item.question_key not in keys and not _commented(comments, item.question_key):
            keys.append(item.question_key)
    return keys


def unrated_items(items, ratings):
    return [item.key for item in items if _rating(ratings, item.key) is None]


def _quoted(questions, keys):
    labels = {question["key"]: question["label"] for question in questions}
    return ", ".join(f"“{labels[key]}”" for key in keys)


def _check(code, message, keys=()):
    return {"code": code, "keys": list(keys), "message": message}


def finalise_checks(questions, answers, review, feedback_count, status, manager_questions=()):
    """What still stops the manager finalising (spec, section 7, checks 1-9), as [{code, keys, message}] in the
    spec's order; empty when nothing does. `questions` are the visible employee ones; `manager_questions` the visible
    manager-answered ones; `review` is {ratings, comments, summary, overallRating, overallReason, answers}, where
    `answers` holds the manager's answers by question key."""
    ratings, comments = review.get("ratings") or {}, review.get("comments") or {}
    items = rating_items(questions)
    suggestion = suggested_score(items, ratings)
    overall = review.get("overallRating")
    checks = []
    unrated = unrated_items(items, ratings)
    if unrated:
        checks.append(_check("unrated", f"Rate {len(unrated)} more item{'' if len(unrated) == 1 else 's'}.", unrated))
    if overall is None and suggestion is None:
        checks.append(_check("overall_rating", "Give an overall rating."))
    if not _filled(review.get("summary")):
        checks.append(_check("overall_comment", "Write an overall comment."))
    if feedback_count < 1:
        checks.append(_check("feedback", "Add at least one feedback point."))
    if reason_needed(overall, suggestion.exact if suggestion else None) and not _filled(review.get("overallReason")):
        checks.append(_check("overall_reason", "Give a reason for the overall rating differing from the suggested score."))
    gaps = gap_questions(questions, answers, ratings, comments)
    if gaps:
        checks.append(_check("gap_comment", f"Add a comment on {_quoted(questions, gaps)}: your rating is 2 or more away from the employee’s self-rating.", gaps))
    extremes = extreme_questions(items, ratings, comments)
    if extremes:
        checks.append(_check("extreme_comment", f"Add a comment on {_quoted(questions, extremes)}: a rating of 1 or 5 needs a comment.", extremes))
    unanswered = unanswered_manager_questions(manager_questions, review.get("answers") or {})
    if unanswered:
        noun = "question" if len(unanswered) == 1 else "questions"
        checks.append(_check("manager_questions", f"Answer the mandatory manager {noun} {_quoted(manager_questions, unanswered)}.",
                             unanswered))
    if status == "with_lead":
        checks.append(_check("with_lead", "This appraisal is still with the lead. You can finalise once they send their review."))
    return checks


def unanswered_manager_questions(questions, answers):
    """Keys of the mandatory questions among `questions` (the visible manager-answered ones) not answered in `answers`."""
    return [question["key"] for question in questions
            if question.get("mandatory") and not answered(question["type"], question.get("settings"), answers.get(question["key"]))]


def _plural(count, word):
    return f"{count} {word}{'' if count == 1 else 's'}"


def lead_send_checks(questions, answers, review):
    """What still stops a lead sending their review to the manager (spec, section 7, "Lead can send when"): every
    rating item rated and every flagged gap commented on. The summary is optional and extreme ratings need no comment.
    Same shape as `finalise_checks`."""
    ratings, comments = review.get("ratings") or {}, review.get("comments") or {}
    checks = []
    unrated = unrated_items(rating_items(questions), ratings)
    if unrated:
        checks.append(_check("unrated", f"Rate {_plural(len(unrated), 'more item')} before sending.", unrated))
    gaps = gap_questions(questions, answers, ratings, comments)
    if gaps:
        checks.append(_check("gap_comment", f"Add a comment on {_plural(len(gaps), 'question')} where your rating is 2 or more away "
                                            "from the self-rating.", gaps))
    return checks


# ---- conditional questions -----------------------------------------------------------------

# The two conditions a question may carry, each about the question directly before it in its section, and the type
# that question must be. Stored on the question as {"when": <name>}.
PREVIOUS_RATING_LOW = "previousRatingLow"
PREVIOUS_ANSWER_NO = "previousAnswerNo"
CONDITION_NEEDS = {PREVIOUS_RATING_LOW: "rating", PREVIOUS_ANSWER_NO: "yesno"}
LOW_RATINGS = (1, 2)


def condition_of(question):
    """The question's condition name, or None when it always shows."""
    condition = question.get("condition")
    return condition.get("when") if isinstance(condition, dict) else None


def condition_fits(condition, previous, question):
    """Whether `condition` may sit on `question` given the question directly before it in its section (None for the
    first): that one must be of the condition's type and answered by the same person."""
    needed = CONDITION_NEEDS.get(condition)
    return (needed is not None and previous is not None and previous.get("type") == needed
            and previous.get("answeredBy", "employee") == question.get("answeredBy", "employee"))


def condition_met(condition, previous, value):
    """Whether the answer `value` to the question before (`previous`) meets `condition`: a raw rating of 1 or 2 on
    that question's own scale, or the answer No."""
    if previous is None or previous.get("type") != CONDITION_NEEDS.get(condition) or not isinstance(value, dict):
        return False
    if condition == PREVIOUS_RATING_LOW:
        return value.get("value") in LOW_RATINGS and not isinstance(value.get("value"), bool)
    return value.get("value") == "no"


def visible_keys(sections, answers):
    """The keys of the questions that show, in form order, given the answers by key. `sections` is a list of each
    section's questions in order. A question with a condition shows only when the question directly before it in its
    section shows and its answer meets the condition; a hidden question counts as unanswered."""
    shown = []
    for questions in sections:
        previous, previous_shown = None, False
        for question in questions:
            condition = condition_of(question)
            visible = condition is None or (previous_shown and condition_met(condition, previous, answers.get(previous["key"])))
            if visible:
                shown.append(question["key"])
            previous, previous_shown = question, visible
    return shown
