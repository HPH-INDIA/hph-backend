"""Answer shapes: what a saved value must look like for its question's type and settings.

The shapes (camel-case JSON, option and row keys rather than labels):

- short, long: text, no longer than the question's maximum length
- single: {"key": option key, "otherText"?: text, only when the option is "Other"}
- multi: {"keys": [option keys, each once, no more than maxPicks], "otherText"?: text, only with "Other"}
- dropdown: option key
- rating: {"value"?: whole number 1..scale, "comment"?: text, only when the question allows a comment}
- grid: {row key: whole number 1..scale}
- yesno: {"value": "yes" | "no", "comment"?: text, only on "no" when the question asks for one}
- number: a number within min and max, with no more decimal places than allowed
- date: "YYYY-MM-DD" within the earliest and latest dates
- goal: {"goal"?, "target"?, "achieved"?: text, "selfRating"?: whole number 1..5 or null}
- file: [{"id": file id, "name"?, "contentType"?, "size"?}], each file once, no more than maxFiles. The files are
  attached through their own endpoint; a saved list must refer to files already attached to that question, and is
  stored as the full references (files/services.file_answer)

A draft may be partial (a grid with some rows rated, a goal with some parts); whether a value counts
as answered is ``rules.answered``. ``None`` clears an answer and is always accepted.
"""
import datetime as dt
from decimal import Decimal

from app.appraisals.forms.question_settings import MAX_TEXT_LENGTH

MAX_COMMENT_LENGTH = 2000
GOAL_SELF_RATING_SCALE = 5
GOAL_PARTS = ("goal", "target", "achieved")


class AnswerError(ValueError):
    """The value does not fit its question; the message says what to fix."""


def _number_text(value):
    return f"{value:g}"


def _is_whole(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _object(value, allowed, message):
    if not isinstance(value, dict) or not set(value) <= set(allowed):
        raise AnswerError(message)
    return value


def _text(value, limit, message="Enter text."):
    if not isinstance(value, str):
        raise AnswerError(message)
    if len(value) > limit:
        raise AnswerError(f"Keep it to {limit} characters.")


def _option_keys(settings):
    return {option["key"] for option in settings.get("options") or []}


def _other_keys(settings):
    return {option["key"] for option in settings.get("options") or [] if option.get("other")}


def _other_text(answer, picked, settings):
    if "otherText" in answer:
        if not picked & _other_keys(settings):
            raise AnswerError("Text is taken only with “Other”.")
        _text(answer["otherText"], MAX_COMMENT_LENGTH)


def _comment(answer, allowed, message):
    if "comment" in answer:
        if not allowed:
            raise AnswerError(message)
        _text(answer["comment"], MAX_COMMENT_LENGTH)


def _point(value, scale, message):
    if not _is_whole(value) or not 1 <= value <= scale:
        raise AnswerError(message)


def _short_long(value, settings):
    _text(value, settings.get("maxLength") or MAX_TEXT_LENGTH)


def _single(value, settings):
    answer = _object(value, ("key", "otherText"), "Choose one of the options.")
    if answer.get("key") not in _option_keys(settings):
        raise AnswerError("Choose one of the options.")
    _other_text(answer, {answer["key"]}, settings)


def _multi(value, settings):
    answer = _object(value, ("keys", "otherText"), "Choose from the options.")
    keys = answer.get("keys")
    if not isinstance(keys, list) or not all(isinstance(key, str) and key in _option_keys(settings) for key in keys):
        raise AnswerError("Choose from the options.")
    if len(set(keys)) != len(keys):
        raise AnswerError("Choose each option once.")
    if settings.get("maxPicks") and len(keys) > settings["maxPicks"]:
        raise AnswerError(f"Pick no more than {settings['maxPicks']}.")
    _other_text(answer, set(keys), settings)


def _dropdown(value, settings):
    if not isinstance(value, str) or value not in _option_keys(settings):
        raise AnswerError("Choose one of the options.")


def _rating(value, settings):
    scale = settings.get("scale") or 5
    answer = _object(value, ("value", "comment"), f"Choose a whole number from 1 to {scale}.")
    if "value" in answer:
        _point(answer["value"], scale, f"Choose a whole number from 1 to {scale}.")
    _comment(answer, settings.get("allowComment"), "This question takes no comment.")


def _grid(value, settings):
    scale = settings.get("scale") or 5
    rows = {row["key"] for row in settings.get("rows") or []}
    if not isinstance(value, dict):
        raise AnswerError(f"Rate each row with a whole number from 1 to {scale}.")
    if not set(value) <= rows:
        raise AnswerError("Rate only the rows on this question.")
    for point in value.values():
        _point(point, scale, f"Rate each row with a whole number from 1 to {scale}.")


def _yesno(value, settings):
    answer = _object(value, ("value", "comment"), "Answer Yes or No.")
    if answer.get("value") not in ("yes", "no"):
        raise AnswerError("Answer Yes or No.")
    _comment(answer, settings.get("commentOnNo") and answer["value"] == "no", "A comment is taken only on No.")


def _number(value, settings):
    if not _is_number(value):
        raise AnswerError("Enter a number.")
    if settings.get("min") is not None and value < settings["min"]:
        raise AnswerError(f"Enter at least {_number_text(settings['min'])}.")
    if settings.get("max") is not None and value > settings["max"]:
        raise AnswerError(f"Enter at most {_number_text(settings['max'])}.")
    decimals = settings.get("decimals")
    if decimals is not None and -Decimal(str(value)).normalize().as_tuple().exponent > decimals:
        raise AnswerError("Use whole numbers only." if decimals == 0 else f"Use up to {decimals} decimal places.")


def _date(value, settings):
    try:
        day = dt.date.fromisoformat(value) if isinstance(value, str) and len(value) == 10 else None
    except ValueError:
        day = None
    if day is None:
        raise AnswerError("Enter a date as YYYY-MM-DD.")
    if settings.get("earliest") and day < dt.date.fromisoformat(settings["earliest"]):
        raise AnswerError(f"Choose a date on or after {settings['earliest']}.")
    if settings.get("latest") and day > dt.date.fromisoformat(settings["latest"]):
        raise AnswerError(f"Choose a date on or before {settings['latest']}.")


def _goal(value, _settings):
    answer = _object(value, (*GOAL_PARTS, "selfRating"), "Fill in the goal, target and what was achieved.")
    for part in GOAL_PARTS:
        if part in answer:
            _text(answer[part], MAX_COMMENT_LENGTH)
    if answer.get("selfRating") is not None:
        _point(answer["selfRating"], GOAL_SELF_RATING_SCALE, f"Rate yourself with a whole number from 1 to {GOAL_SELF_RATING_SCALE}.")


FILE_REFERENCE_KEYS = ("id", "name", "contentType", "size")


def _file(value, settings):
    if not isinstance(value, list) or not all(isinstance(ref, dict) and set(ref) <= set(FILE_REFERENCE_KEYS)
                                              and _is_whole(ref.get("id")) for ref in value):
        raise AnswerError("Attach files with Attach file.")
    if len({ref["id"] for ref in value}) != len(value):
        raise AnswerError("Attach each file once.")
    if settings.get("maxFiles") and len(value) > settings["maxFiles"]:
        raise AnswerError(f"Attach no more than {settings['maxFiles']} {'file' if settings['maxFiles'] == 1 else 'files'}.")


CHECKS = {
    "short": _short_long, "long": _short_long, "single": _single, "multi": _multi, "dropdown": _dropdown,
    "rating": _rating, "grid": _grid, "yesno": _yesno, "number": _number, "date": _date, "goal": _goal, "file": _file,
}


def check_answer(question, value):
    """Raise AnswerError when `value` is not a valid answer to `question`; None (clearing it) always is."""
    if value is not None:
        CHECKS[question.type](value, question.settings or {})
