"""Deadlines: extending them (some people or everyone, with a reason) and reminding people who have not submitted.

The lock itself needs nothing here: ``assignments.models.is_overdue`` is checked on every request, so it holds
with no job running. An extension only moves the assignment's deadline, which reopens editing; its history is the
``deadline_extended`` event. ``send_reminder`` is the one reminder for one assignee, for the manager's buttons now
and for a scheduled job later. The clock is ``forms.services.india_now`` so tests can move it.
"""
from urllib.parse import urlsplit

from flask import current_app, render_template
from flask_smorest import abort

from app.appraisals import access, rules
from app.appraisals.assignments.models import (NOT_SUBMITTED_STATUSES, OVERDUE_ABLE_STATUSES, AppraisalAssignment,
                                               display_status, is_overdue)
from app.appraisals.events import services as events
from app.appraisals.forms import services as form_services
from app.extensions import db
from app.mailing.tasks import send_email_task
from app.users.models import User

# Who an extension can give more time to: anyone who still has to submit, or resubmit after a change request.
EXTENDABLE_STATUSES = OVERDUE_ABLE_STATUSES
# Who a reminder goes to: anyone who has not submitted yet.
REMINDABLE_STATUSES = NOT_SUBMITTED_STATUSES
REMINDER_TEMPLATE = "appraisal_reminder"


def _name(user):
    return f"{user.first_name} {user.last_name}".strip()


def _count(count):
    return f"{count} {'person' if count == 1 else 'people'}"


def _day(moment):
    day = rules.india_date(moment)
    return f"{day.day} {rules.MONTHS[day.month - 1]} {day.year}"


def _when(moment):
    """"22 Dec 2026 at 18:00", in India time."""
    return f"{_day(moment)} at {moment.astimezone(rules.INDIA):%H:%M}"


def _india_iso(moment):
    return moment.astimezone(rules.INDIA).isoformat()


def _names(assignments):
    return ", ".join(_name(assignment.employee) for assignment in assignments)


def can_remind(assignment, now):
    """True while the assignee has not submitted and their deadline has not passed."""
    return assignment.status in REMINDABLE_STATUSES and not is_overdue(assignment.status, assignment.deadline, now)


def _form(user, form_id, lock=False):
    form = form_services.form_for(user, form_id, access.DEADLINES_LEVEL)
    if lock:
        db.session.refresh(form, with_for_update=True)
    if form.status == "closed":
        abort(409, message="This form is closed.")
    if form.status != "sent":
        abort(409, message="This form has not been sent yet.")
    return form


def _assignments(form, statuses=None, ids=None, lock=False):
    query = (AppraisalAssignment.query.join(User, User.id == AppraisalAssignment.employee_id)
             .filter(AppraisalAssignment.form_id == form.id))
    if statuses is not None:
        query = query.filter(AppraisalAssignment.status.in_(statuses))
    if ids is not None:
        query = query.filter(AppraisalAssignment.id.in_(ids))
    query = query.order_by(User.first_name, User.last_name, User.id)
    return query.with_for_update(of=AppraisalAssignment).all() if lock else query.all()


# ---- extending -------------------------------------------------------------------

def extendable_people(user, form_id):
    """The people the Extend deadline dialog offers: everyone who still has to submit or resubmit."""
    form = _form(user, form_id)
    now = form_services.india_now()
    rows = _assignments(form, EXTENDABLE_STATUSES)
    return {"items": [{
        "id": row.id, "name": _name(row.employee), "empId": row.employee.emp_id, "role": row.role_title,
        "status": row.status, "displayStatus": display_status(row.status, row.deadline, now),
        "deadline": _india_iso(row.deadline),
    } for row in rows], "total": len(rows)}


def _targets(form, data):
    if data.get("everyone"):
        targets = _assignments(form, EXTENDABLE_STATUSES, lock=True)
        if not targets:
            abort(422, message="Everyone on this form has already submitted.")
        return targets
    ids = set(data.get("assignment_ids") or [])
    if not ids:
        abort(422, message="Choose who gets more time.")
    targets = _assignments(form, ids=ids, lock=True)
    if len(targets) != len(ids):
        abort(422, message="Some of the people chosen are not on this form.")
    done = [target for target in targets if target.status not in EXTENDABLE_STATUSES]
    if done:
        abort(422, message=f"{_names(done)} {'has' if len(done) == 1 else 'have'} already submitted.")
    return targets


def extend(user, form_id, data):
    """Give the people chosen (or everyone who has not submitted) until `deadline`. Anyone who already has
    that long keeps their own deadline. Each person moved gets a ``deadline_extended`` event."""
    form = _form(user, form_id, lock=True)
    now = form_services.india_now()
    reason = data["reason"].strip()
    if not reason:
        abort(422, messages={"reason": ["Give a reason for the extension."]})
    new = data["deadline"]
    if new.tzinfo is None:
        new = new.replace(tzinfo=rules.INDIA)
    if new <= now:
        abort(422, messages={"deadline": ["Choose a date and time in the future."]})
    everyone = bool(data.get("everyone"))
    moved = [target for target in _targets(form, data) if target.deadline < new]
    if not moved:
        abort(422, message=f"Everyone chosen already has until {_when(new)} or later.")
    for assignment in moved:
        events.record("deadline_extended", user, project=form.project_id, form=form, assignment=assignment, details={
            "oldDeadline": _india_iso(assignment.deadline), "newDeadline": _india_iso(new), "reason": reason,
            "everyone": everyone})
        assignment.deadline = new
    if everyone and form.deadline is not None and form.deadline < new:
        form.deadline = new
    db.session.commit()
    return ({"extended": len(moved), "deadline": _india_iso(new)},
            f"Deadline extended for {_count(len(moved))} to {_when(new)}.")


# ---- reminding -------------------------------------------------------------------

def _portal_link(assignment):
    parts = urlsplit(current_app.config["FRONTEND_LOGIN_URL"])
    return f"{parts.scheme}://{parts.netloc}/appraisals/my/{assignment.id}"


def send_reminder(assignment, *, actor=None, trigger="manager", details=None):
    """Email one assignee a reminder (a link to the portal and the due date, no appraisal content) through the
    mail task and record a ``reminder_sent`` event. `actor` is the user who asked, or None for a scheduled job, which
    adds what it needs to tell its reminders apart in `details`. The caller checks the assignee may still act
    (``can_remind``) and commits."""
    employee = assignment.employee
    context = {"first_name": employee.first_name, "due": _when(assignment.deadline), "link": _portal_link(assignment)}
    events.record("reminder_sent", actor, project=assignment.project_id, form=assignment.form_id,
                  assignment=assignment, details={"trigger": trigger, **(details or {})})
    send_email_task.delay(
        recipient=employee.email,
        subject=f"Reminder: your appraisal is due {_day(assignment.deadline)}",
        html_body=render_template("mailing/appraisal_reminder.html", **context),
        text_body=render_template("mailing/appraisal_reminder.txt", **context),
        template_name=REMINDER_TEMPLATE,
    )


def _remind_one(user, form, assignment_id, now):
    [assignment] = _assignments(form, ids=[assignment_id]) or [None]
    if assignment is None:
        abort(422, message="That person is not on this form.")
    name = _name(assignment.employee)
    if assignment.status not in REMINDABLE_STATUSES:
        abort(409, message=f"{name} has already submitted.")
    if not can_remind(assignment, now):
        abort(409, message=f"{name}'s deadline has passed. Extend it before sending a reminder.")
    send_reminder(assignment, actor=user)
    db.session.commit()
    return {"reminded": 1, "skipped": 0}, f"Reminder sent to {name}."


def remind(user, form_id, data):
    """Remind one person, or everyone on the form who has not submitted and whose deadline has not passed."""
    form = _form(user, form_id)
    now = form_services.india_now()
    if data.get("assignment_id") is not None:
        return _remind_one(user, form, data["assignment_id"], now)
    pending = _assignments(form, REMINDABLE_STATUSES)
    if not pending:
        abort(409, message="Nobody on this form is waiting to submit.")
    due = [assignment for assignment in pending if can_remind(assignment, now)]
    skipped = len(pending) - len(due)
    if not due:
        abort(409, message="Everyone who has not submitted is past their deadline. Extend it before sending a reminder.")
    for assignment in due:
        send_reminder(assignment, actor=user)
    db.session.commit()
    message = f"Reminder sent to {_count(len(due))}."
    if skipped:
        message += f" {_count(skipped)} past their deadline {'was' if skipped == 1 else 'were'} not reminded."
    return {"reminded": len(due), "skipped": skipped}, message
