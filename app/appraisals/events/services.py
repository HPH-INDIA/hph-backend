"""The one events recorder. Every audited appraisal action is written through `record`."""
from flask import has_request_context, request

from app.appraisals.events.models import AppraisalEvent
from app.extensions import db


def _id(value):
    return getattr(value, "id", value)


def record(action, actor=None, *, project=None, form=None, assignment=None, details=None, ip_address=None,
           actor_email=None):
    """Add one event to the session; the caller's commit saves it with the change it describes.

    `actor` is the acting user; pass `actor_email` instead for an offshore reviewer, and neither
    for the system. `project`, `form` and `assignment` take a model or an id. The IP address
    defaults to the current request's.
    """
    if actor is not None:
        actor_kind = "user"
    elif actor_email is not None:
        actor_kind = "offshore"
    else:
        actor_kind = "system"
    if ip_address is None and has_request_context():
        ip_address = request.remote_addr
    event = AppraisalEvent(action=action, actor_kind=actor_kind, actor_id=_id(actor), actor_email=actor_email,
                           project_id=_id(project), form_id=_id(form), assignment_id=_id(assignment),
                           details=details or {}, ip_address=ip_address)
    db.session.add(event)
    return event


def record_view(user, assignment_id):
    """Record that `user` opened a response, for the audit trail only (never shown in the history). The assignee
    reading their own appraisal is not a view. Call it after the read has passed its access check."""
    from app.appraisals.assignments.models import AppraisalAssignment
    assignment = db.session.get(AppraisalAssignment, assignment_id)
    if assignment is None or assignment.employee_id == user.id:
        return
    record("response_viewed", user, project=assignment.project_id, form=assignment.form_id, assignment=assignment,
           details={"status": assignment.status})
    db.session.commit()
