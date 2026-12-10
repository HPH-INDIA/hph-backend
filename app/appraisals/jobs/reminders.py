"""Deadline reminders: an email and a notice to each assignee who can still act, on the form's reminder days.

The reminder days are the form's ``reminder_offsets`` (3, 1 and 0 days before by default), counted in India calendar
days from the assignee's own deadline: "1 day before" is due when the deadline's India date is tomorrow, at whatever
hour the job runs. The deadline is the assignee's own, so after an extension the days count from the new one, and
during a change request from its due time.

Who can still act: on a sent form (not a draft, not closed), not submitted (or reopened by a change request), and
before their deadline.

"Never twice" is kept in the database: each scheduled reminder records its ``reminder_sent`` event with the day it is
for (``daysBefore``, the deadline's India date ``dueDate`` and the change ``round``), and the job sends nothing for a
day that already has one. The assignment row is locked while that is checked, so two runs at once cannot both send.
"""
import logging

from app.appraisals import rules
from app.appraisals.assignments.models import OVERDUE_ABLE_STATUSES, AppraisalAssignment, is_overdue
from app.appraisals.deadlines import services as deadlines
from app.appraisals.events.models import AppraisalEvent
from app.appraisals.forms import services as form_services
from app.appraisals.forms.models import SENT, AppraisalForm
from app.appraisals.notifications import services as notifications
from app.extensions import db

log = logging.getLogger(__name__)

TRIGGER = "schedule"


def _due_day(assignment, now):
    """The reminder day `assignment` is due for at `now` as {daysBefore, dueDate, round}, or None."""
    if assignment.status not in OVERDUE_ABLE_STATUSES or is_overdue(assignment.status, assignment.deadline, now):
        return None
    days = rules.days_left(assignment.deadline, now)
    if days not in (assignment.form.reminder_offsets or []):
        return None
    return {"daysBefore": days, "dueDate": rules.india_date(assignment.deadline).isoformat(),
            "round": assignment.change_round}


def _already_sent(assignment, day):
    events = AppraisalEvent.query.filter_by(assignment_id=assignment.id, action="reminder_sent").all()
    return any(event.details.get("trigger") == TRIGGER
               and all(event.details.get(key) == value for key, value in day.items()) for event in events)


def _candidate_ids(now):
    return [row.id for row in (
        AppraisalAssignment.query.join(AppraisalForm, AppraisalForm.id == AppraisalAssignment.form_id)
        .filter(AppraisalForm.status == SENT, AppraisalAssignment.status.in_(OVERDUE_ABLE_STATUSES),
                AppraisalAssignment.deadline > now)
        .order_by(AppraisalAssignment.id).with_entities(AppraisalAssignment.id).all())]


def _remind(assignment_id, now):
    """Remind one assignee if a reminder is due today and not yet sent. True when one went."""
    assignment = (AppraisalAssignment.query.filter_by(id=assignment_id).with_for_update().one_or_none())
    if assignment is None or assignment.form.status != SENT:
        return False
    day = _due_day(assignment, now)
    if day is None or _already_sent(assignment, day):
        return False
    notifications.add_reminder_notice(assignment, now)
    deadlines.send_reminder(assignment, trigger=TRIGGER, details=day)
    db.session.commit()
    return True


def send_deadline_reminders(now=None):
    """Send today's deadline reminders. Returns {"reminded": n, "failed": n}. A reminder that cannot be sent is
    logged, rolled back and left for the next run; it never stops the others."""
    now = now or form_services.india_now()
    summary = {"reminded": 0, "failed": 0}
    for assignment_id in _candidate_ids(now):
        try:
            if _remind(assignment_id, now):
                summary["reminded"] += 1
            else:
                db.session.rollback()  # let go of the row lock
        except Exception:
            db.session.rollback()
            log.exception("Appraisal deadline reminder for assignment %s could not be sent", assignment_id)
            summary["failed"] += 1
    return summary


def _people(count):
    return f"{count} {'person' if count == 1 else 'people'}"


def describe(summary):
    if not summary["reminded"] and not summary["failed"]:
        return "No reminders are due."
    lines = []
    if summary["reminded"]:
        lines.append(f"Reminded {_people(summary['reminded'])}.")
    if summary["failed"]:
        lines.append(f"Could not remind {_people(summary['failed'])}; they will be tried on the next run.")
    return " ".join(lines)
