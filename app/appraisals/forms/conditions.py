"""Checking the "Show only when" condition a draft gives a question against the question directly before it in its
section. The rule itself (which conditions exist, what fits, what shows) is in ``rules.py``."""
from app.appraisals import rules

UNKNOWN = 'Choose "Always", "Previous rating is 1 or 2" or "Previous answer is No".'
FIRST_IN_SECTION = "The first question in a section can't have a condition: it depends on the question before it."
NEEDS = {
    rules.PREVIOUS_RATING_LOW: '"Previous rating is 1 or 2" needs a rating question directly before this one.',
    rules.PREVIOUS_ANSWER_NO: '"Previous answer is No" needs a Yes / No question directly before this one.',
}
SAME_PERSON = "The question before this one must be answered by the same person."


def _rule_shape(question):
    return {"type": question.get("type"), "answeredBy": question.get("answered_by", "employee")}


def _problem(condition, previous, question):
    if set(condition) != {"when"} or condition["when"] not in rules.CONDITION_NEEDS:
        return UNKNOWN
    if previous is None:
        return FIRST_IN_SECTION
    if previous.get("type") != rules.CONDITION_NEEDS[condition["when"]]:
        return NEEDS[condition["when"]]
    if not rules.condition_fits(condition["when"], _rule_shape(previous), _rule_shape(question)):
        return SAME_PERSON
    return None


def condition_errors(sections):
    """Marshmallow-shaped errors ({section index: {"questions": {question index: {"condition": [message]}}}}) for every
    condition in the loaded draft `sections` that does not fit; empty when all fit."""
    errors = {}
    for section_index, section in enumerate(sections):
        previous = None
        for question_index, question in enumerate(section.get("questions", [])):
            condition = question.get("condition")
            problem = _problem(condition, previous, question) if condition is not None else None
            if problem:
                errors.setdefault(section_index, {"questions": {}})["questions"][question_index] = {"condition": [problem]}
            previous = question
    return errors
