"""The 09:00 digest: one email to each lead and manager listing the people and forms submitted since their last one.

A submission notice (kind ``answers_submitted``) is written for the lead or the managers at once, with no email; its
``emailed_at`` stays empty until a digest tells its recipient about it. The digest collects, per recipient, those
notices made before the most recent 09:00 India time, sends one email listing them, and sets their ``emailed_at``.

That cut-off is what keeps it to one email a day however often the job runs: a run at 15:00 looks only at notices
from before 09:00 today, which the 09:00 run has already sent; a submission at 11:00 waits for tomorrow's 09:00.
The recipient's notices are locked while they are read, so two runs at once cannot both send them.

The email lists people and forms only, with a link to each review screen: never an answer, rating, comment or question.
"""
import datetime as dt
import logging

from flask import render_template

from app.appraisals import rules
from app.appraisals.assignments.models import AppraisalAssignment
from app.appraisals.forms import services as form_services
from app.appraisals.notifications import services as notifications
from app.appraisals.notifications.models import SUBMITTED, AppraisalNotification
from app.extensions import db
from app.mailing.tasks import send_email_task
from app.users.models import User

log = logging.getLogger(__name__)

TEMPLATE = "appraisal_submission_digest"
DIGEST_TIME = dt.time(9, 0)


def cut_off(now):
    """The most recent 09:00 India time at or before `now`."""
    today = dt.datetime.combine(rules.india_date(now), DIGEST_TIME, tzinfo=rules.INDIA)
    return today if now >= today else today - dt.timedelta(days=1)


def _waiting(cut):
    return AppraisalNotification.query.filter(AppraisalNotification.kind == SUBMITTED,
                                              AppraisalNotification.emailed_at.is_(None),
                                              AppraisalNotification.created_at < cut)


def _name(user):
    return f"{user.first_name} {user.last_name}".strip()


def _email(person, rows):
    context = {"first_name": person.first_name, "rows": rows, "link": notifications.portal_link("/appraisals")}
    count = len(rows)
    send_email_task.delay(
        recipient=person.email,
        subject=f"{count} new appraisal submission{'' if count == 1 else 's'} to review",
        html_body=render_template(f"mailing/{TEMPLATE}.html", **context),
        text_body=render_template(f"mailing/{TEMPLATE}.txt", **context),
        template_name=TEMPLATE,
    )


def _digest_for(recipient_id, cut, now):
    """Send one recipient their digest. True when one went."""
    person = db.session.get(User, recipient_id)
    notices = (_waiting(cut).filter(AppraisalNotification.recipient_id == recipient_id)
               .order_by(AppraisalNotification.created_at, AppraisalNotification.id)
               .with_for_update(skip_locked=True).all())
    if person is None or not person.is_active or not notices:
        return False
    assignments = {a.id: a for a in AppraisalAssignment.query.filter(
        AppraisalAssignment.id.in_([notice.assignment_id for notice in notices])).all()}
    rows = []
    for notice in notices:
        assignment = assignments.get(notice.assignment_id)
        if assignment is not None:
            rows.append({"name": _name(assignment.employee), "emp_id": assignment.employee.emp_id,
                         "form_title": assignment.form.title, "link": notifications.portal_link(notice.link)})
        notice.emailed_at = now
    if rows:
        _email(person, rows)
    db.session.commit()
    return bool(rows)


def send_submission_digests(now=None):
    """Send each lead and manager their digest of submissions made before the latest 09:00 India time. Returns
    {"sent": n, "failed": n}. A digest that cannot be sent is rolled back and left for the next run."""
    now = now or form_services.india_now()
    cut = cut_off(now)
    recipient_ids = sorted({row.recipient_id for row in _waiting(cut).with_entities(
        AppraisalNotification.recipient_id).distinct().all()})
    summary = {"sent": 0, "failed": 0}
    for recipient_id in recipient_ids:
        try:
            if _digest_for(recipient_id, cut, now):
                summary["sent"] += 1
            else:
                db.session.rollback()
        except Exception:
            db.session.rollback()
            log.exception("Appraisal submission digest for user %s could not be sent", recipient_id)
            summary["failed"] += 1
    return summary


def describe(summary):
    if not summary["sent"] and not summary["failed"]:
        return "No new submissions to summarise."
    lines = []
    for key, verb in (("sent", "Sent"), ("failed", "Could not send")):
        if summary[key]:
            lines.append(f"{verb} {summary[key]} digest{'' if summary[key] == 1 else 's'}.")
    if summary["failed"]:
        lines.append("They will be tried on the next run.")
    return " ".join(lines)
