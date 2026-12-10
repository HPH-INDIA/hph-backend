"""My appraisals: the assignee's list, one assignment shaped for the caller, saving answers and submitting.

Access is decided in ``access.py``. The clock is ``forms.services.india_now`` so tests can move it.
What the employee may see follows the spec's visibility table: the assignee always sees their own
answers; anyone else sees them only once submitted, and only the submitted version.
"""
from flask_smorest import abort

from app.appraisals import access, rules
from app.appraisals.admin_comments import services as admin_comments
from app.appraisals.answers import services as answers
from app.appraisals.answers.shapes import AnswerError, check_answer
from app.appraisals.assignments.models import (CHANGES_REQUESTED, IN_PROGRESS, LEAD_REVIEWED, NOT_STARTED, RESUBMITTED, SUBMITTED,
                                               WITH_LEAD, AppraisalAssignment, is_overdue)
from app.appraisals.changes import services as changes
from app.appraisals.events import services as events
from app.appraisals.files import services as file_services
from app.appraisals.forms import services as form_services
from app.appraisals.forms.models import AppraisalForm
from app.appraisals.notifications import services as notifications
from app.appraisals.offshore import services as offshore
from app.appraisals.results import services as results
from app.appraisals.reviews import services as reviews
from app.extensions import db
from app.users.models import User

# Statuses in which the assignee may save and submit (after a change request, only the reopened questions).
OPEN_STATUSES = (NOT_STARTED, IN_PROGRESS, CHANGES_REQUESTED)
# The employee sees every stage between submitting and finalisation as "Submitted".
EMPLOYEE_STATUS = {WITH_LEAD: SUBMITTED, LEAD_REVIEWED: SUBMITTED, RESUBMITTED: SUBMITTED}

NOT_ON_FORM = "This question is not on your form."
DEADLINE_PASSED = "The deadline has passed, so this appraisal can no longer be changed."
NOT_OPEN = "This appraisal has been submitted, so it can no longer be changed."


def status_after_submit(assignment):
    """The status a submission moves the assignment to: a first submission goes to the lead when lead review routes it
    there (and records the lead), otherwise to the manager."""
    from app.appraisals.leads import services as lead_reviews
    return WITH_LEAD if lead_reviews.route_first_submission(assignment) else SUBMITTED


def _india_iso(value):
    return value.astimezone(rules.INDIA).isoformat() if value is not None else None


def _name(user):
    return f"{user.first_name} {user.last_name}".strip() if user is not None else None


def _employee_status(assignment):
    return EMPLOYEE_STATUS.get(assignment.status, assignment.status)


def _timing(assignment, now):
    days = rules.days_left(assignment.deadline, now)
    return {"deadline": _india_iso(assignment.deadline), "daysLeft": days, "daysLeftLabel": rules.days_left_label(days),
            "overdue": is_overdue(assignment.status, assignment.deadline, now)}


def _summary(assignment, now):
    form = assignment.form
    return {
        "id": assignment.id,
        "formId": form.id,
        "title": form.title,
        "period": rules.period_label(form.period_type, form.period_start, form.period_end, form.fy_start_month),
        "sentBy": _sender(form),
        "sentAt": _india_iso(form.sent_at),
        **_timing(assignment, now),
        "status": _employee_status(assignment),
        "submittedAt": _india_iso(assignment.latest_submitted_at),
        **results.card_fields(assignment),
        # A closed form keeps each assignment's status; this flag says it is locked.
        "closed": access.form_closed(assignment),
    }


def _sender(form):
    return _name(db.session.get(User, form.sent_by_id)) if form.sent_by_id else None


def list_mine(user, args):
    now = form_services.india_now()
    query = (AppraisalAssignment.query.join(AppraisalForm, AppraisalForm.id == AppraisalAssignment.form_id)
             .filter(AppraisalAssignment.employee_id == user.id))
    total = query.count()
    page, page_size = args.get("page", 1), args.get("page_size", 50)
    rows = (query.order_by(AppraisalForm.sent_at.desc(), AppraisalAssignment.id.desc())
            .offset((page - 1) * page_size).limit(page_size).all())
    return {"items": [_summary(row, now) for row in rows], "total": total, "page": page, "pageSize": page_size}


def _can_edit(assignment, now):
    return assignment.status in OPEN_STATUSES and now <= assignment.deadline and not access.form_closed(assignment)


def _open_questions(assignment, questions):
    """The questions the assignee may answer now: all of them while the assignment is open, and only the reopened
    ones while changes are requested."""
    if assignment.status == CHANGES_REQUESTED:
        reopened = set(changes.reopened_keys(assignment))
        return [question for question in questions if question.key in reopened]
    return questions if assignment.status in OPEN_STATUSES else []


def serialize_assignment(assignment, is_assignee, now):
    form = assignment.form
    questions = answers.employee_questions(form)
    if is_assignee:
        values, saved_at = answers.answers_in_force(assignment)
    else:
        version = answers.submitted_version(assignment)
        values, saved_at = answers.answers_in_force(assignment, version) if version is not None else (None, None)
    can_edit = is_assignee and _can_edit(assignment, now)
    shown = {question.key for question in questions}
    return {
        **_summary(assignment, now),
        "status": _employee_status(assignment) if is_assignee else assignment.status,
        "form": {"id": form.id, "title": form.title, "description": form.description,
                 "period": rules.period_label(form.period_type, form.period_start, form.period_end, form.fy_start_month)},
        "sections": [{
            "key": section.key, "title": section.title, "description": section.description,
            "questions": [form_services.serialize_question(question) for question in section.questions if question.key in shown],
        } for section in form.sections],
        "answers": values,
        "savedAt": _india_iso(saved_at),
        "answerVersion": assignment.answer_version,
        "canEdit": can_edit,
        "openQuestions": [question.key for question in _open_questions(assignment, questions)] if can_edit else [],
    }


def get_assignment(user, assignment_id):
    assignment, is_assignee = access.assignment_access(user, assignment_id, allow_lead=True)
    if access.reads_as_lead(user, assignment):
        # The lead's view is complete here; nothing added for other viewers below may reach a lead.
        # The result card's fields (finalisation, overall rating, acknowledgement) are not part of a lead's view.
        from app.appraisals.leads import services as lead_reviews
        view = serialize_assignment(assignment, False, form_services.india_now())
        for key in results.card_fields(assignment):
            view.pop(key, None)
        return {**view, **lead_reviews.for_lead(assignment)}
    from app.appraisals.leads import services as lead_reviews
    return {**serialize_assignment(assignment, is_assignee, form_services.india_now()),
            **reviews.for_viewer(user, assignment, is_assignee), **lead_reviews.for_manager(user, assignment, is_assignee),
            **changes.for_viewer(user, assignment, is_assignee),
            **offshore.for_viewer(user, assignment, is_assignee),
            **admin_comments.for_viewer(user, assignment, is_assignee),
            **results.for_caller(user, assignment, is_assignee)}


def _writable(user, assignment_id, now):
    assignment = access.require_assignee(user, assignment_id)
    db.session.refresh(assignment, with_for_update=True)
    access.refuse_if_closed(assignment)
    # The deadline is checked first, so an overdue change request reads as past its deadline.
    if is_overdue(assignment.status, assignment.deadline, now):
        abort(409, message=DEADLINE_PASSED)
    if assignment.status not in OPEN_STATUSES:
        abort(409, message=NOT_OPEN)
    return assignment


def mark_started(user, assignment):
    """The first saved answer moves the assignment from Not started to In progress, once."""
    if assignment.status == NOT_STARTED:
        assignment.status = IN_PROGRESS
        events.record("answers_started", user, project=assignment.project_id, form=assignment.form_id,
                      assignment=assignment, details={"version": assignment.answer_version})


def writable(user, assignment_id, now):
    """The assignment locked for writing, when `user` is its assignee and it is open before its deadline."""
    return _writable(user, assignment_id, now)


def open_questions(assignment):
    """{key: question} of the employee questions the assignee may answer now."""
    return {question.key: question for question in _open_questions(assignment, answers.employee_questions(assignment.form))}


def save_answers(user, assignment_id, incoming):
    """Save a partial set of answers keyed by question key; null clears one. The whole save is refused,
    with a message per question, when any answer is for a question not open to the employee or of the
    wrong shape."""
    now = form_services.india_now()
    assignment = _writable(user, assignment_id, now)
    open_by_key = open_questions(assignment)
    errors, accepted = {}, []
    for key, value in incoming.items():
        question = open_by_key.get(key)
        if question is None:
            errors[key] = [NOT_ON_FORM]
            continue
        try:
            check_answer(question, value)
            if question.type == "file":
                value = file_services.file_answer(assignment, question, value)
        except AnswerError as error:
            errors[key] = [str(error)]
            continue
        accepted.append((question, value))
    if errors:
        abort(422, message="Some answers could not be saved.", data={"errors": errors})
    if accepted:
        answers.save_draft(assignment, accepted, now)
        mark_started(user, assignment)
    db.session.commit()
    return {"savedAt": _india_iso(now), "status": _employee_status(assignment)}


def submit(user, assignment_id):
    """Submit the current version when every visible mandatory question the employee may answer now is answered (on a
    resubmission, the reopened ones); it is frozen from then on. Returns the employee's view and the message naming
    who was told: the lead when it went to the lead, otherwise the manager."""
    now = form_services.india_now()
    assignment = _writable(user, assignment_id, now)
    values, _ = answers.answers_in_force(assignment)
    open_keys = open_questions(assignment)
    missing = {key: messages for key, messages in answers.missing(answers.employee_questions(assignment.form), values).items()
               if key in open_keys}
    if missing:
        count = len(missing)
        abort(422, message=f"Answer {count} mandatory question{'' if count == 1 else 's'} to submit.", data={"errors": missing})
    resubmitting = assignment.status == CHANGES_REQUESTED
    assignment.status = changes.status_after_resubmit(assignment) if resubmitting else status_after_submit(assignment)
    assignment.first_submitted_at = assignment.first_submitted_at or now
    assignment.latest_submitted_at = now
    if resubmitting:
        changes.resolve(user, assignment, now)
    else:
        events.record("answers_submitted", user, project=assignment.project_id, form=assignment.form_id, assignment=assignment,
                      details={"version": assignment.answer_version, "status": assignment.status})
    db.session.commit()
    notifications.notify("answers_resubmitted" if resubmitting else "answers_submitted", actor=user, assignment=assignment)
    told = f"Your lead, {_name(assignment.lead)}," if assignment.status == WITH_LEAD and assignment.lead else "Your manager"
    return serialize_assignment(assignment, True, now), f"Submitted. {told} has been notified."
