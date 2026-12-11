"""Answers: reading the answers in force, saving a draft at the current version, and what is still missing.

Everything that reads answers (the fill page, reviews, results, change requests, sheets) goes through
here, so versions are handled in one place.
"""
from app.appraisals import rules
from app.appraisals.answers.models import AppraisalAnswer
from app.appraisals.assignments.models import CHANGES_REQUESTED
from app.appraisals.forms.models import AppraisalFormQuestion
from app.extensions import db

EMPLOYEE, MANAGER, OFFSHORE = "employee", "manager", "offshore"


def questions_answered_by(form, answered_by):
    """The form's questions answered by `answered_by` (employee, manager or offshore), in section order then question
    order."""
    return [question for section in form.sections for question in section.questions if question.answered_by == answered_by]


def employee_questions(form):
    """The form's employee-answered questions, in section order then question order."""
    return questions_answered_by(form, EMPLOYEE)


def _rule_shape(question):
    return {"key": question.key, "type": question.type, "answeredBy": question.answered_by, "condition": question.condition}


def visible_and_required(questions, values):
    """Which of `questions` are visible, and whether each is required, given the answers in `values`
    (by question key). A question with a condition shows only when the question directly before it in its section
    meets it (``rules.visible_keys``); a hidden question is never required, a shown one is when it is mandatory.
    Returns [(question, required)] of the visible ones, in order."""
    sections = list(dict.fromkeys(question.section for question in questions))
    shown = set(rules.visible_keys([[_rule_shape(question) for question in section.questions] for section in sections],
                                   values or {}))
    return [(question, question.mandatory) for question in questions if question.key in shown]


def submitted_version(assignment):
    """The latest version the employee has submitted, or None before the first submission. While
    changes are requested the new version is still a draft, so the one before it is in force."""
    if assignment.first_submitted_at is None:
        return None
    return assignment.answer_version - 1 if assignment.status == CHANGES_REQUESTED else assignment.answer_version


def answers_in_force(assignment, up_to=None, answered_by=EMPLOYEE):
    """({question key: value}, last saved time) of each question's highest-version row up to version
    `up_to` (default: the current version). A cleared answer is left out. Only questions answered by `answered_by` are
    read: the employee's by default, so the manager's answers (stored here too) never reach a reader of the employee's."""
    up_to = assignment.answer_version if up_to is None else up_to
    rows = (AppraisalAnswer.query.join(AppraisalFormQuestion, AppraisalFormQuestion.id == AppraisalAnswer.question_id)
            .filter(AppraisalAnswer.assignment_id == assignment.id, AppraisalAnswer.version <= up_to,
                    AppraisalFormQuestion.answered_by == answered_by)
            .order_by(AppraisalAnswer.version).all())
    latest = {}
    for row in rows:
        latest[row.question_id] = row
    values = {row.question.key: row.value for row in latest.values() if row.value is not None}
    saved_at = max((row.updated_at for row in latest.values()), default=None)
    return values, saved_at


def save_draft(assignment, values_by_question, now):
    """Write each (question, value) at the assignment's current version; the last write wins."""
    version = assignment.answer_version
    existing = {row.question_id: row for row in AppraisalAnswer.query.filter(
        AppraisalAnswer.assignment_id == assignment.id, AppraisalAnswer.version == version,
        AppraisalAnswer.question_id.in_([question.id for question, _ in values_by_question]))}
    for question, value in values_by_question:
        row = existing.get(question.id)
        if row is None:
            row = AppraisalAnswer(assignment_id=assignment.id, question_id=question.id, version=version, created_at=now)
            db.session.add(row)
        row.value = value
        row.updated_at = now


def missing(questions, values):
    """{question key: [message]} for each visible, required question that is not answered."""
    return {
        question.key: [rules.mandatory_message(question.type, question.settings)]
        for question, required in visible_and_required(questions, values)
        if required and not rules.answered(question.type, question.settings, values.get(question.key))
    }
