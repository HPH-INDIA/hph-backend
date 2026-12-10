"""Results: the finalised date and overall rating on the employee's card, the acknowledgement on the assignment read,
and acknowledging.

Who may acknowledge now is decided by ``access.may_acknowledge`` only. The clock is ``forms.services.india_now``.
Nothing here is shown before finalisation: the overall rating is the manager's draft until then.
"""
from flask_smorest import abort

from app.appraisals import access, rules
from app.appraisals.assignments.models import ACKNOWLEDGED, FINALISED_STATUSES
from app.appraisals.events import services as events
from app.appraisals.forms import services as form_services
from app.appraisals.notifications import services as notifications
from app.appraisals.reviews.models import MANAGER, AppraisalReview
from app.extensions import db

NOT_ACKNOWLEDGEABLE = "This appraisal is not waiting for your acknowledgement."
NOT_ASSIGNEE = "Only the person this appraisal was sent to can acknowledge it."


def _india_iso(value):
    return value.astimezone(rules.INDIA).isoformat() if value is not None else None


def _overall_rating(assignment):
    review = AppraisalReview.query.filter_by(assignment_id=assignment.id, kind=MANAGER).one_or_none()
    return review.overall_rating if review is not None else None


def card_fields(assignment):
    """What a My appraisals card adds: when it was finalised and the overall rating (both null before finalisation),
    and when it was acknowledged."""
    finalised = assignment.status in FINALISED_STATUSES
    return {
        "finalisedAt": _india_iso(assignment.finalised_at) if finalised else None,
        "overallRating": _overall_rating(assignment) if finalised else None,
        "acknowledgedAt": _india_iso(assignment.acknowledged_at),
    }


def _acknowledgement(assignment):
    if assignment.acknowledged_at is None:
        return None
    return {"at": _india_iso(assignment.acknowledged_at), "comment": assignment.acknowledgement_comment}


def for_caller(user, assignment, is_assignee):
    """What the assignment read adds: the acknowledgement (when and the comment) for the employee and every viewer,
    and for the employee whether they may acknowledge now."""
    data = {"acknowledgement": _acknowledgement(assignment)}
    if is_assignee:
        data["canAcknowledge"] = access.may_acknowledge(user, assignment)
    return data


def acknowledge(user, assignment_id, comment):
    """The employee confirms they have read the finalised appraisal, with an optional comment. From then on it is
    read-only for everyone (every write checks its own status list, none of which includes acknowledged)."""
    from app.appraisals.mine import services as mine  # the assignment view lives there
    assignment, is_assignee = access.assignment_access(user, assignment_id)
    if not is_assignee:
        abort(403, message=NOT_ASSIGNEE)
    db.session.refresh(assignment, with_for_update=True)
    if not access.may_acknowledge(user, assignment):
        abort(409, message=NOT_ACKNOWLEDGEABLE)
    comment = comment.strip() if comment and comment.strip() else None
    assignment.status = ACKNOWLEDGED
    assignment.acknowledged_at = form_services.india_now()
    assignment.acknowledgement_comment = comment
    events.record("appraisal_acknowledged", user, project=assignment.project_id, form=assignment.form_id,
                  assignment=assignment, details={"comment": comment})
    db.session.commit()
    notifications.notify("appraisal_acknowledged", actor=user, assignment=assignment)
    return mine.get_assignment(user, assignment.id)
