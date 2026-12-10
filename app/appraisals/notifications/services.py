"""Notifications: who is told what when an appraisal moves on, and the "needs your action" list.

``notify`` is the one call every workflow action makes, after it has committed. It works out the recipients for the
event (never the person who acted), writes one in-portal notice each, and queues the emails the spec's notifications
table lists. Nothing it does can undo or block the action: the notices are committed on their own, each email is
queued separately, and any failure is logged and swallowed.

Emails carry a greeting, a link to the portal and at most a due date or a person's name. Never an answer, a rating, a
comment, feedback, or a question; not even the form's title.

A notice that asks its recipient to act is settled by ``notify`` when the action it asks for happens (``SETTLED_BY``),
whoever does it and from whichever screen. Settling sets ``read_at``, the one marker the list and the unread count
read; notices are never deleted.

A submission notice is not emailed at once: its ``emailed_at`` stays empty until the daily digest tells its recipient
about it, so the digest's query is "submission notices per recipient with no ``emailed_at``".
"""
import logging
from urllib.parse import urlsplit

from flask import current_app, render_template
from flask_smorest import abort

from app.appraisals import rules
from app.appraisals.assignments.models import OVERDUE_ABLE_STATUSES, WITH_LEAD, AppraisalAssignment
from app.appraisals.forms.models import AppraisalForm
from app.appraisals.forms import services as form_services
from app.appraisals.notifications.models import (ACKNOWLEDGED, ADMIN_COMMENT_ADDED, CHANGES_REQUESTED, FINALISED, FORM_SENT,
                                                 LEAD_REVIEW_SENT, OFFSHORE_REVIEW_SUBMITTED, REMINDER,
                                                 NOTICE_KINDS, RESUBMITTED as RESUBMITTED_KIND, SETTLED_BY, SUBMITTED,
                                                 AppraisalNotification)
from app.extensions import db
from app.mailing.tasks import send_email_task
from app.roles.models import Role, RoleType
from app.users.models import User

log = logging.getLogger(__name__)

# The only kinds an assignee can ever be sent: none of them reveals what a reviewer has done before finalisation.
ASSIGNEE_KINDS = (FORM_SENT, CHANGES_REQUESTED, FINALISED, REMINDER)

# kind -> (email template, subject) for the kinds emailed at once.
EMAILS = {
    FORM_SENT: ("appraisal_form_sent", "You have an appraisal to complete"),
    CHANGES_REQUESTED: ("appraisal_changes_requested", "Your manager has asked you to update your appraisal"),
    FINALISED: ("appraisal_finalised", "Your appraisal has been finalised"),
    OFFSHORE_REVIEW_SUBMITTED: ("appraisal_offshore_review_submitted", "An offshore review has been submitted"),
}


def _name(user):
    return f"{user.first_name} {user.last_name}".strip() if user is not None else ""


def _day(moment):
    day = rules.india_date(moment)
    return f"{day.day} {rules.MONTHS[day.month - 1]} {day.year}"


def _when(moment):
    return f"{_day(moment)} at {moment.astimezone(rules.INDIA):%H:%M}"


def portal_link(path):
    parts = urlsplit(current_app.config["FRONTEND_LOGIN_URL"])
    return f"{parts.scheme}://{parts.netloc}{path}"


def fill_path(assignment):
    return f"/appraisals/my/{assignment.id}"


def result_path(assignment):
    return f"/appraisals/my/{assignment.id}/result"


def review_path(assignment):
    return f"/appraisals/forms/{assignment.form_id}/responses/{assignment.id}"


def project_managers(project_id):
    """The active users with a manager-type role in the project."""
    return (User.query.join(Role, Role.id == User.role_id).join(RoleType, RoleType.id == Role.role_type_id)
            .filter(User.project_id == project_id, User.is_active.is_(True), RoleType.code == "manager")
            .order_by(User.id).all())


# ---- what each event tells whom ---------------------------------------------------------------------------------------

def _for_assignee(kind, assignment):
    title = assignment.form.title
    if kind == FORM_SENT:
        return [(assignment.employee, f"{title} is ready for you to fill in. Due {_when(assignment.deadline)}.",
                 fill_path(assignment))]
    if kind == CHANGES_REQUESTED:
        return [(assignment.employee, f"Your manager asked you to update {title}. Due {_when(assignment.deadline)}.",
                 fill_path(assignment))]
    return [(assignment.employee, f"Your appraisal for {title} is finalised. See your result.", result_path(assignment))]


def _for_reviewers(kind, assignment, share):
    employee, title = _name(assignment.employee), assignment.form.title
    if kind == SUBMITTED:
        people = [assignment.lead] if assignment.status == WITH_LEAD and assignment.lead else project_managers(
            assignment.project_id)
        text = f"{employee} submitted {title}."
    elif kind == RESUBMITTED_KIND:
        people, text = project_managers(assignment.project_id), f"{employee} resubmitted {title} with the changes asked for."
    elif kind == LEAD_REVIEW_SENT:
        people = project_managers(assignment.project_id)
        text = f"{_name(assignment.lead) or 'The lead'} sent their review of {employee}'s {title}."
    elif kind == ADMIN_COMMENT_ADDED:
        people, text = project_managers(assignment.project_id), f"An admin commented on {employee}'s {title}."
    elif kind == ACKNOWLEDGED:
        people, text = project_managers(assignment.project_id), f"{employee} acknowledged their finalised {title}."
    else:
        people = ([share.shared_by] if share is not None and share.shared_by else []) + project_managers(assignment.project_id)
        reviewer = share.reviewer_name if share is not None else "An offshore reviewer"
        text = f"{reviewer} submitted an offshore review of {employee}'s {title}."
    return [(person, text, review_path(assignment)) for person in people]


def _recipients(kind, assignment, share):
    if kind in ASSIGNEE_KINDS:
        return _for_assignee(kind, assignment)
    return _for_reviewers(kind, assignment, share)


def _write(kind, assignment, actor, share, now):
    seen, notices = {getattr(actor, "id", None)}, []
    for person, text, link in _recipients(kind, assignment, share):
        if person is None or person.id in seen:
            continue
        seen.add(person.id)
        notice = AppraisalNotification(recipient_id=person.id, kind=kind, text=text, link=link,
                                       form_id=assignment.form_id, assignment_id=assignment.id, created_at=now)
        db.session.add(notice)
        notices.append((notice, person))
    return notices


def _email(kind, notice, person, assignment, share):
    template, subject = EMAILS[kind]
    context = {"first_name": person.first_name, "link": portal_link(notice.link), "due": _when(assignment.deadline),
               "employee": _name(assignment.employee), "reviewer": share.reviewer_name if share is not None else None}
    send_email_task.delay(
        recipient=person.email, subject=subject,
        html_body=render_template(f"mailing/{template}.html", **context),
        text_body=render_template(f"mailing/{template}.txt", **context),
        template_name=template,
    )


def _settle(kind, assignment, now):
    settled = SETTLED_BY.get(kind)
    if settled:
        AppraisalNotification.query.filter(
            AppraisalNotification.assignment_id == assignment.id, AppraisalNotification.kind.in_(settled),
            AppraisalNotification.read_at.is_(None)).update({"read_at": now}, synchronize_session=False)


def notify(kind, *, actor=None, form=None, assignment=None, share=None):
    """Settle the notices `kind` (an audit action name) answers on `assignment`, then tell whoever acts next about it,
    on `assignment` or on every assignment of `form` for a send. `actor` is the user who acted (never told), or None
    for the system or an offshore reviewer; `share` is the offshore share for a submitted offshore review. Call it
    after the action has committed."""
    try:
        now = form_services.india_now()
        if share is not None:
            assignment = share.assignment
        assignments = ([assignment] if assignment is not None else
                       AppraisalAssignment.query.filter_by(form_id=form.id).order_by(AppraisalAssignment.id).all())
        for item in assignments:
            _settle(kind, item, now)
        written = ([] if kind not in NOTICE_KINDS else
                   [(notice, person, item) for item in assignments for notice, person in _write(kind, item, actor, share, now)])
        db.session.commit()
    except Exception:  # a notice must never undo or block the action
        db.session.rollback()
        log.exception("Appraisal notices for %s could not be written", kind)
        return
    if kind not in EMAILS:
        return
    for notice, person, item in written:
        try:
            _email(kind, notice, person, item, share)
            notice.emailed_at = form_services.india_now()
            db.session.commit()
        except Exception:  # nor may an email
            db.session.rollback()
            log.exception("Appraisal email %s to user %s could not be queued", kind, person.id)


def add_reminder_notice(assignment, now):
    """The in-portal side of a scheduled deadline reminder (its email is ``deadlines.services.send_reminder``). Added
    to the session for the reminder job to commit with the reminder itself."""
    label = rules.days_left_label(rules.days_left(assignment.deadline, now))
    notice = AppraisalNotification(
        recipient_id=assignment.employee_id, kind=REMINDER, link=fill_path(assignment), form_id=assignment.form_id,
        assignment_id=assignment.id, created_at=now, emailed_at=now,
        text=f"Reminder: {assignment.form.title} is due {_when(assignment.deadline)}. {label}.")
    db.session.add(notice)
    return notice


# ---- the list ---------------------------------------------------------------------------------------------------------

def _unread(user):
    return AppraisalNotification.query.filter(AppraisalNotification.recipient_id == user.id,
                                              AppraisalNotification.read_at.is_(None))


def unread_count(user):
    return _unread(user).count()


def serialize(notice):
    return {"id": notice.id, "kind": notice.kind, "text": notice.text, "link": notice.link, "formId": notice.form_id,
            "assignmentId": notice.assignment_id, "createdAt": notice.created_at.astimezone(rules.INDIA).isoformat()}


def list_unread(user, args):
    page, size = args["page"], args["page_size"]
    query = _unread(user)
    total = query.count()
    rows = (query.order_by(AppraisalNotification.created_at.desc(), AppraisalNotification.id.desc())
            .offset((page - 1) * size).limit(size).all())
    return {"items": [serialize(row) for row in rows], "total": total, "page": page, "pageSize": size}


def mark_read(user, notice_id):
    notice = AppraisalNotification.query.filter_by(id=notice_id, recipient_id=user.id).one_or_none()
    if notice is None:
        abort(404, message="Notice not found.")
    if notice.read_at is None:
        notice.read_at = form_services.india_now()
        db.session.commit()
    return {"id": notice.id, "readAt": notice.read_at.astimezone(rules.INDIA).isoformat()}


def mark_all_read(user):
    count = _unread(user).update({"read_at": form_services.india_now()}, synchronize_session=False)
    db.session.commit()
    return {"read": count}


def mark_read_for_assignment(user, assignment_id):
    """Opening an appraisal's screen marks the caller's notices about it read. Called once access has been allowed."""
    if _unread(user).filter(AppraisalNotification.assignment_id == assignment_id).update(
            {"read_at": form_services.india_now()}, synchronize_session=False):
        db.session.commit()


# ---- the badge --------------------------------------------------------------------------------------------------------

def forms_to_fill_count(user):
    """The caller's own appraisals waiting on them: not yet submitted, or reopened by a change request, on a sent form,
    before their deadline (past it they are locked, not waiting)."""
    return (AppraisalAssignment.query.join(AppraisalForm, AppraisalForm.id == AppraisalAssignment.form_id)
            .filter(AppraisalAssignment.employee_id == user.id, AppraisalAssignment.status.in_(OVERDUE_ABLE_STATUSES),
                    AppraisalAssignment.deadline > form_services.india_now(), AppraisalForm.status == "sent")
            .count())
