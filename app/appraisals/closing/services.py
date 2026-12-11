"""Closing a form: a manager ends a sent form's cycle. The form becomes Closed; every assignment that is not
finalised keeps its stored status and is locked, because every write check asks ``access.refuse_if_closed``, and every
offshore link not yet submitted is revoked in the same commit. Afterwards the notices asking anyone to act on the form are
settled.
Access is decided in ``access.py``. The clock is ``forms.services.india_now`` so tests can move it.
"""
from flask_smorest import abort

from app.appraisals import access
from app.appraisals.assignments.models import FINALISED_STATUSES, AppraisalAssignment
from app.appraisals.events import services as events
from app.appraisals.forms import services as form_services
from app.appraisals.forms.models import CLOSED, SENT
from app.appraisals.notifications import services as notifications
from app.appraisals.notifications.models import FORM_CLOSED
from app.appraisals.offshore import services as offshore
from app.extensions import db

ALREADY_CLOSED = "This form is already closed."
NOT_SENT = "Only a sent form can be closed."


def _plural(count, word):
    return f"{count} {word}{'' if count == 1 else 's'}"


def close_form(user, form_id):
    """Close a sent form. Returns (the form's summary, the message)."""
    form = form_services.form_for(user, form_id, access.FORM_CLOSE_LEVEL)
    db.session.refresh(form, with_for_update=True)
    if form.status == CLOSED:
        abort(409, message=ALREADY_CLOSED)
    if form.status != SENT:
        abort(409, message=NOT_SENT)
    rows = AppraisalAssignment.query.filter(AppraisalAssignment.form_id == form.id)
    total = rows.count()
    finalised = rows.filter(AppraisalAssignment.status.in_(FINALISED_STATUSES)).count()
    form.status = CLOSED
    form.closed_at = form_services.india_now()
    form.closed_by_id = user.id
    events.record("form_closed", user, project=form.project_id, form=form,
                  details={"finalised": finalised, "locked": total - finalised, "total": total})
    for assignment in rows.filter(AppraisalAssignment.status.notin_(FINALISED_STATUSES)).order_by(AppraisalAssignment.id):
        offshore.revoke_unsubmitted(assignment, offshore.REVOKED_ON_CLOSE)  # the system revokes, in the same commit
    db.session.commit()
    # Settles every notice asking someone to act on the form's appraisals. A finalised appraisal has none left (finalising
    # settled them), so settling across the whole form settles exactly the ones the close locks.
    notifications.notify(FORM_CLOSED, actor=user, form=form)
    message = f"Form closed. {finalised} of {_plural(total, 'appraisal')} finalised; the other {total - finalised} " \
              f"{'is' if total - finalised == 1 else 'are'} locked."
    return form_services.serialize_summary(form, user), message
