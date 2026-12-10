"""The day after a deadline: one email to each of the project's managers listing who did not submit.

Each assignee has their own deadline (extensions, change requests), so the list is per form and per day: everyone on
a sent form who still had to submit (or resubmit) and whose deadline fell on yesterday's India date. Someone given an
extension is listed the day after their own deadline instead.

"Never twice" is kept in the database: each email sent records a form-level ``missed_deadline_listed`` event for that
manager and day, and a manager who already has one for the day is skipped. The form row is locked while that is
checked. A manager whose email cannot be queued gets no event, so the next run that day tries them again.
"""
import datetime as dt
import logging

from flask import render_template

from app.appraisals import rules
from app.appraisals.assignments.models import OVERDUE_ABLE_STATUSES, AppraisalAssignment
from app.appraisals.events import services as events
from app.appraisals.events.models import AppraisalEvent
from app.appraisals.forms import services as form_services
from app.appraisals.forms.models import AppraisalForm
from app.appraisals.notifications import services as notifications
from app.extensions import db
from app.mailing.tasks import send_email_task
from app.users.models import User

log = logging.getLogger(__name__)

ACTION = "missed_deadline_listed"
TEMPLATE = "appraisal_deadline_passed"


def _name(user):
    return f"{user.first_name} {user.last_name}".strip()


def _day_text(day):
    return f"{day.day} {rules.MONTHS[day.month - 1]} {day.year}"


def _window(day):
    """The UTC-aware span of India calendar day `day`."""
    start = dt.datetime.combine(day, dt.time(0, 0), tzinfo=rules.INDIA)
    return start, start + dt.timedelta(days=1)


def _missed(form_id, day):
    start, end = _window(day)
    return (AppraisalAssignment.query.join(User, User.id == AppraisalAssignment.employee_id)
            .filter(AppraisalAssignment.form_id == form_id, AppraisalAssignment.status.in_(OVERDUE_ABLE_STATUSES),
                    AppraisalAssignment.deadline >= start, AppraisalAssignment.deadline < end)
            .order_by(User.first_name, User.last_name, User.id).all())


def _form_ids(day):
    start, end = _window(day)
    rows = (AppraisalAssignment.query.join(AppraisalForm, AppraisalForm.id == AppraisalAssignment.form_id)
            .filter(AppraisalForm.status == "sent", AppraisalAssignment.status.in_(OVERDUE_ABLE_STATUSES),
                    AppraisalAssignment.deadline >= start, AppraisalAssignment.deadline < end)
            .with_entities(AppraisalAssignment.form_id).distinct().all())
    return sorted(row.form_id for row in rows)


def _listed_managers(form, day):
    rows = AppraisalEvent.query.filter_by(form_id=form.id, action=ACTION).all()
    return {row.details.get("managerId") for row in rows if row.details.get("date") == day.isoformat()}


def _email(manager, form, people, day):
    context = {
        "first_name": manager.first_name, "form_title": form.title, "day": _day_text(day),
        "people": [{"name": _name(a.employee), "emp_id": a.employee.emp_id} for a in people],
        "link": notifications.portal_link(f"/appraisals/forms/{form.id}/responses?filter=pending"),
    }
    send_email_task.delay(
        recipient=manager.email, subject=f"{len(people)} {'person' if len(people) == 1 else 'people'} missed an "
                                         f"appraisal deadline",
        html_body=render_template(f"mailing/{TEMPLATE}.html", **context),
        text_body=render_template(f"mailing/{TEMPLATE}.txt", **context),
        template_name=TEMPLATE,
    )


def _list_form(form_id, day, summary):
    form = AppraisalForm.query.filter_by(id=form_id).with_for_update().one()
    people = _missed(form.id, day)
    if form.status != "sent" or not people:
        db.session.rollback()
        return
    done = _listed_managers(form, day)
    managers = [manager for manager in notifications.project_managers(form.project_id) if manager.id not in done]
    db.session.rollback()  # the lock is taken again for each manager below
    for manager in managers:
        try:
            form = AppraisalForm.query.filter_by(id=form_id).with_for_update().one()
            if manager.id in _listed_managers(form, day):
                db.session.rollback()
                continue
            events.record("missed_deadline_listed", project=form.project_id, form=form, details={
                "date": day.isoformat(), "managerId": manager.id, "assignmentIds": [a.id for a in people]})
            _email(manager, form, people, day)
            db.session.commit()
            summary["emails"] += 1
            summary["people"] |= {a.id for a in people}
        except Exception:
            db.session.rollback()
            log.exception("Missed-deadline list for form %s could not be sent to user %s", form_id, manager.id)
            summary["failed"] += 1


def send_missed_deadline_lists(now=None):
    """For every sent form with people whose deadline was yesterday (India date) and who did not submit, email the
    project's managers the list. Returns {"emails": n, "people": n, "failed": n}."""
    now = now or form_services.india_now()
    yesterday = rules.india_date(now) - dt.timedelta(days=1)
    summary = {"emails": 0, "people": set(), "failed": 0}
    for form_id in _form_ids(yesterday):
        try:
            _list_form(form_id, yesterday, summary)
        except Exception:
            db.session.rollback()
            log.exception("Missed-deadline list for form %s could not be worked out", form_id)
            summary["failed"] += 1
    return {**summary, "people": len(summary["people"])}


def _count(count, word, plural):
    return f"{count} {word if count == 1 else plural}"


def describe(summary):
    if not summary["emails"] and not summary["failed"]:
        return "No missed-deadline lists to send."
    lines = []
    if summary["emails"]:
        lines.append(f"Listed {_count(summary['people'], 'person', 'people')} in "
                     f"{_count(summary['emails'], 'email', 'emails')} to managers.")
    if summary["failed"]:
        lines.append(f"Could not send {_count(summary['failed'], 'email', 'emails')}; they will be tried on the next run.")
    return " ".join(lines)
