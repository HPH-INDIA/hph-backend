"""Change requests: asking for changes, what is reopened, resubmitting, and what each viewer sees of it.

A request reopens the picked employee questions, sets the assignment's deadline to the request's due time and raises
its answer version by one, so the employee's updates are new rows and the submitted version is never overwritten.
Only the reopened questions may be saved at the new version (``open_questions`` in ``mine/services.py`` asks
``reopened_keys``). Resubmitting resolves the round and returns the response to the manager.

Access is decided in ``access.py``. The clock is ``forms.services.india_now`` so tests can move it.
"""
import datetime as dt

from flask_smorest import abort

from app.appraisals import access, rules
from app.appraisals.answers import services as answers
from app.appraisals.assignments.models import CHANGES_REQUESTED, RESUBMITTED, WAITING_FOR_MANAGER_STATUSES, WITH_LEAD
from app.appraisals.changes.models import AppraisalChangeRequest
from app.appraisals.events import services as events
from app.appraisals.forms import services as form_services
from app.appraisals.notifications import services as notifications
from app.appraisals.reviews import services as reviews
from app.extensions import db

FORM_CLOSED = "This form is closed, so changes can't be requested."
STILL_WITH_LEAD = "You can request changes once the lead sends their review."
NOT_WAITING = "This appraisal is not waiting for the manager, so changes can't be requested."
PICK_QUESTION = "Pick at least one question to reopen."
NOT_ON_FORM = "This question is not one the employee answers on this form."
WRITE_MESSAGE = "Tell the employee what to change."
DUE_IN_PAST = "Pick today or a later date."


def _times(count):
    return {1: "once", 2: "twice"}.get(count, f"{count} times")


def rounds_used_message(limit):
    return f"Changes have been requested {_times(limit)}, the most allowed. Finalise the appraisal instead."


def _india_iso(value):
    return value.astimezone(rules.INDIA).isoformat() if value is not None else None


def _name(user):
    return f"{user.first_name} {user.last_name}".strip() if user is not None else None


def latest(assignment):
    """The latest round's change request, or None when changes were never requested."""
    return (AppraisalChangeRequest.query.filter_by(assignment_id=assignment.id)
            .order_by(AppraisalChangeRequest.round.desc()).first())


def reopened_keys(assignment):
    """Keys of the questions the employee may update now: the open round's, and none otherwise."""
    if assignment.status != CHANGES_REQUESTED:
        return []
    request = latest(assignment)
    return list(request.question_keys) if request is not None else []


def status_after_resubmit(assignment):
    """The status a resubmission moves the assignment to: back to the manager, never through the lead again."""
    del assignment
    return RESUBMITTED


def blocked_reason(assignment):
    """Why changes cannot be requested on `assignment` now, or None when they can. The form's status is checked
    with the assignment's."""
    if assignment.form.status == "closed":
        return FORM_CLOSED
    if assignment.status == WITH_LEAD:
        return STILL_WITH_LEAD
    if assignment.status not in WAITING_FOR_MANAGER_STATUSES:
        return NOT_WAITING
    if assignment.change_round >= assignment.form.change_round_limit:
        return rounds_used_message(assignment.form.change_round_limit)
    return None


def serialize(request):
    if request is None:
        return None
    return {"round": request.round, "questions": list(request.question_keys), "message": request.message,
            "dueAt": _india_iso(request.due_at), "requestedAt": _india_iso(request.requested_at),
            "requestedBy": _name(request.requested_by), "resolvedAt": _india_iso(request.resolved_at)}


def previous_answers(assignment):
    """The answers in force one version before the submitted one, once a round has been resubmitted; else None."""
    version = answers.submitted_version(assignment)
    if version is None or version < 2:
        return None
    return answers.answers_in_force(assignment, version - 1)[0]


def for_viewer(user, assignment, is_assignee):
    """What the assignment view adds: for the employee, the open request; for a viewer, the latest request, the
    rounds used, whether they may request changes (or why not) and the answers before the latest resubmission."""
    if is_assignee:
        return {"changeRequest": serialize(latest(assignment))} if assignment.status == CHANGES_REQUESTED else {}
    reason = blocked_reason(assignment)
    return {
        "changeRequest": serialize(latest(assignment)),
        "changeRounds": {"used": assignment.change_round, "limit": assignment.form.change_round_limit},
        "canRequestChanges": access.can_write_manager_review(user, assignment) and reason is None,
        "requestChangesBlocked": reason,
        "previousAnswers": previous_answers(assignment),
    }


def _checked_keys(assignment, picked):
    """The picked keys in form order; 422 at `questions` when none is picked or one is not an employee question."""
    values = reviews.submitted_answers(assignment)
    on_form = [question["key"] for question in reviews.review_questions(assignment.form, values)]
    errors = {}
    if not picked:
        errors["questions"] = [PICK_QUESTION]
    elif set(picked) - set(on_form):
        errors["questions"] = [NOT_ON_FORM]
    return [key for key in on_form if key in set(picked)], errors


def request_changes(user, assignment_id, data):
    """Reopen the picked questions with a message and due date. Returns (the manager's view, the employee's name,
    the number of questions reopened)."""
    from app.appraisals.mine import services as mine  # the assignment view lives there
    now = form_services.india_now()
    assignment = access.require_manager_reviewer(user, assignment_id)
    db.session.refresh(assignment, with_for_update=True)
    reason = blocked_reason(assignment)
    if reason:
        abort(409, message=reason)
    keys, errors = _checked_keys(assignment, data["questions"])
    message = data["message"].strip()
    if not message:
        errors["message"] = [WRITE_MESSAGE]
    if data["due_date"] < rules.india_date(now):
        errors["dueDate"] = [DUE_IN_PAST]
    if errors:
        abort(422, message="The request could not be sent.", data={"errors": errors})

    due_at = dt.datetime.combine(data["due_date"], rules.DEADLINE_TIME, tzinfo=rules.INDIA)
    round_ = assignment.change_round + 1
    db.session.add(AppraisalChangeRequest(assignment_id=assignment.id, round=round_, question_keys=keys, message=message,
                                          due_at=due_at, requested_by_id=user.id, requested_at=now))
    assignment.change_round = round_
    assignment.answer_version += 1
    assignment.status = CHANGES_REQUESTED
    assignment.deadline = due_at
    events.record("changes_requested", user, project=assignment.project_id, form=assignment.form_id, assignment=assignment,
                  details={"round": round_, "questions": len(keys), "questionKeys": keys, "dueAt": _india_iso(due_at),
                           "version": assignment.answer_version})
    db.session.commit()
    notifications.notify("changes_requested", actor=user, assignment=assignment)
    return mine.get_assignment(user, assignment.id), _name(assignment.employee), len(keys)


def resolve(user, assignment, now):
    """Mark the open round resolved by the resubmission and record it; the caller sets the status and commits."""
    request = latest(assignment)
    if request is not None and request.resolved_at is None:
        request.resolved_at = now
    events.record("answers_resubmitted", user, project=assignment.project_id, form=assignment.form_id,
                  assignment=assignment, details={"version": assignment.answer_version,
                                                  "round": request.round if request else None, "status": assignment.status})
