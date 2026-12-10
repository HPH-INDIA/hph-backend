"""The offshore reminder: an email to a reviewer who has not submitted, 2 days before their link expires.

"2 days before" is by India calendar day: the link's expiry falls on the India date two days from today. Only links
that still work are reminded (not submitted, not revoked, not expired). The reminder cannot carry the link (only a hash
of its token is kept), so it tells the reviewer who sent it and when it expires, and to use the link in that email.

"Never twice" is kept in the database: each reminder records an ``offshore_reminder_sent`` event on the appraisal with
the share and the expiry it is for, and a share that already has one for its expiry is skipped. The share row is locked
while that is checked.
"""
import logging

from flask import render_template

from app.appraisals import rules
from app.appraisals.events import services as events
from app.appraisals.events.models import AppraisalEvent
from app.appraisals.forms import services as form_services
from app.appraisals.offshore.models import LIVE_STATUSES, AppraisalOffshoreShare, share_status
from app.extensions import db
from app.mailing.tasks import send_email_task

log = logging.getLogger(__name__)

ACTION = "offshore_reminder_sent"
TEMPLATE = "appraisal_offshore_reminder"
DAYS_BEFORE = 2


def _name(user):
    return f"{user.first_name} {user.last_name}".strip() if user is not None else ""


def _day(moment):
    day = rules.india_date(moment)
    return f"{day.day} {rules.MONTHS[day.month - 1]} {day.year}"


def _expiry(share):
    return share.expires_at.astimezone(rules.INDIA).isoformat()


def _already_sent(share):
    rows = AppraisalEvent.query.filter_by(assignment_id=share.assignment_id, action=ACTION).all()
    return any(row.details.get("shareId") == share.id and row.details.get("expiresAt") == _expiry(share) for row in rows)


def _candidate_ids(now):
    rows = (AppraisalOffshoreShare.query
            .filter(AppraisalOffshoreShare.submitted_at.is_(None), AppraisalOffshoreShare.revoked_at.is_(None),
                    AppraisalOffshoreShare.expires_at > now)
            .order_by(AppraisalOffshoreShare.id).with_entities(AppraisalOffshoreShare.id, AppraisalOffshoreShare.expires_at)
            .all())
    return [row.id for row in rows if rules.days_left(row.expires_at, now) == DAYS_BEFORE]


def _email(share):
    context = {"reviewer_name": share.reviewer_name, "sender_name": _name(share.shared_by) or "Your contact",
               "expires": _day(share.expires_at)}
    send_email_task.delay(
        recipient=share.reviewer_email,
        subject="Reminder: your appraisal review link expires soon",
        html_body=render_template(f"mailing/{TEMPLATE}.html", **context),
        text_body=render_template(f"mailing/{TEMPLATE}.txt", **context),
        template_name=TEMPLATE,
    )


def _remind(share_id, now):
    share = AppraisalOffshoreShare.query.filter_by(id=share_id).with_for_update().one_or_none()
    if (share is None or share_status(share, now) not in LIVE_STATUSES
            or rules.days_left(share.expires_at, now) != DAYS_BEFORE or _already_sent(share)):
        return False
    assignment = share.assignment
    events.record("offshore_reminder_sent", project=assignment.project_id, form=assignment.form_id,
                  assignment=assignment, details={"shareId": share.id, "reviewerName": share.reviewer_name,
                                                  "reviewerEmail": share.reviewer_email, "expiresAt": _expiry(share)})
    _email(share)
    db.session.commit()
    return True


def send_offshore_reminders(now=None):
    """Remind each reviewer whose live link expires in 2 days. Returns {"reminded": n, "failed": n}; a reminder that
    cannot be sent is rolled back and left for the next run."""
    now = now or form_services.india_now()
    summary = {"reminded": 0, "failed": 0}
    for share_id in _candidate_ids(now):
        try:
            if _remind(share_id, now):
                summary["reminded"] += 1
            else:
                db.session.rollback()
        except Exception:
            db.session.rollback()
            log.exception("Offshore reminder for share %s could not be sent", share_id)
            summary["failed"] += 1
    return summary


def _reviewers(count):
    return f"{count} reviewer{'' if count == 1 else 's'}"


def describe(summary):
    if not summary["reminded"] and not summary["failed"]:
        return "No offshore links expire in 2 days."
    lines = []
    if summary["reminded"]:
        lines.append(f"Reminded {_reviewers(summary['reminded'])}.")
    if summary["failed"]:
        lines.append(f"Could not remind {_reviewers(summary['failed'])}; they will be tried on the next run.")
    return " ".join(lines)
