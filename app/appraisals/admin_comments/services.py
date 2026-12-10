"""Admin comments: add one, and list them for whoever may see them. Who may is decided in ``access.py``.
The clock is ``forms.services.india_now`` so tests can move it."""
from app.appraisals import access, rules
from app.appraisals.admin_comments.models import AppraisalAdminComment
from app.appraisals.events import services as events
from app.appraisals.forms import services as form_services
from app.appraisals.notifications import services as notifications
from app.extensions import db


def _name(user):
    return f"{user.first_name} {user.last_name}".strip() if user is not None else None


def serialize(comment):
    return {"id": comment.id, "author": _name(comment.author), "level": comment.author_level, "text": comment.text,
            "createdAt": comment.created_at.astimezone(rules.INDIA).isoformat()}


def for_viewer(user, assignment, is_assignee):
    """What the assignment view adds: the comments and whether the caller may add one, only for those who may see them."""
    if not access.admin_comments_visible(user, assignment, is_assignee):
        return {}
    comments = (AppraisalAdminComment.query.filter_by(assignment_id=assignment.id)
                .order_by(AppraisalAdminComment.created_at, AppraisalAdminComment.id).all())
    return {"adminComments": {"items": [serialize(comment) for comment in comments],
                              "canComment": access.can_add_admin_comment(user, assignment.project)
                              and not access.form_closed(assignment)}}


def add(user, assignment_id, data):
    assignment, level = access.require_admin_commenter(user, assignment_id)
    access.refuse_if_closed(assignment)
    comment = AppraisalAdminComment(assignment_id=assignment.id, author_id=user.id, author_level=level,
                                    text=data["text"].strip(), created_at=form_services.india_now())
    db.session.add(comment)
    db.session.flush()
    events.record("admin_comment_added", user, project=assignment.project_id, form=assignment.form_id,
                  assignment=assignment, details={"commentId": comment.id, "level": level})
    db.session.commit()
    notifications.notify("admin_comment_added", actor=user, assignment=assignment)
    return serialize(comment)
