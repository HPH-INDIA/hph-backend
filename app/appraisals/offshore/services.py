"""Offshore: the sender's side of sharing one submitted appraisal with an outside reviewer - creating a share and
emailing its link, listing shares with their status, resending (a new token on the same share), revoking, and the
automatic revoke when an appraisal is finalised or its form is closed.

The link's token is 256 random bits. Only its SHA-256 hash is stored (``token_hash``); the raw token exists only in
the emailed link and in the create and resend responses. ``share_for_token`` finds a share from a token for the
public review page. Access is decided in ``access.py``. The clock is ``forms.services.india_now`` so tests can move it.
"""
import datetime as dt
import hashlib
import re
import secrets
from urllib.parse import urlsplit

from flask import current_app, render_template
from flask_smorest import abort
from sqlalchemy import func

from app.appraisals import access, rules
from app.appraisals.answers import services as answers
from app.appraisals.assignments.models import FINALISED_STATUSES, NOT_SUBMITTED_STATUSES
from app.appraisals.events import services as events
from app.appraisals.forms import services as form_services
from app.appraisals.offshore.models import (EXPIRED, EXPIRY_DAYS, LIVE_STATUSES, REVOKED_BY_SENDER, REVOKED_ON_CLOSE,  # noqa: F401
                                            REVOKED_ON_FINALISE, SUBMITTED, AppraisalOffshoreAnswer,
                                            AppraisalOffshoreShare, share_status)
from app.extensions import db
from app.mailing.tasks import send_email_task

LINK_TEMPLATE = "appraisal_offshore_link"
TOKEN_BYTES = 32  # 256 bits
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

NAME_NEEDED = "Enter the reviewer’s name."
EMAIL_NEEDED = "Enter a valid email address, like name@company.com."
SECTION_NEEDED = "Share at least one section."
UNKNOWN_SECTION = "Share sections of this form only."
EXPIRY_CHOICES = "Choose 3, 7 or 14 days."
NOT_YET_SUBMITTED = "This appraisal can be shared once the employee has submitted it."
ALREADY_FINALISED = "This appraisal is finalised, so it can no longer be shared."
LINK_ENDED = {SUBMITTED: "This review has already been submitted.", EXPIRED: "This link has expired.",
              "revoked": "This link has been revoked."}


# ---- tokens ------------------------------------------------------------------------------

def token_hash(token):
    """The SHA-256 hex of a link token: what is stored, and what a token is looked up by."""
    return hashlib.sha256(token.encode()).hexdigest()


def new_token():
    return secrets.token_urlsafe(TOKEN_BYTES)


def share_for_token(token):
    """The share a link's token belongs to, or None (unknown, or replaced by a resend)."""
    if not token:
        return None
    return AppraisalOffshoreShare.query.filter_by(token_hash=token_hash(token)).one_or_none()


def review_link(token):
    """The public review page for a token, on the portal's own origin."""
    parts = urlsplit(current_app.config["FRONTEND_LOGIN_URL"])
    return f"{parts.scheme}://{parts.netloc}/review/{token}"


# ---- helpers -----------------------------------------------------------------------------

def _india_iso(moment):
    return moment.astimezone(rules.INDIA).isoformat() if moment is not None else None


def _name(user):
    return f"{user.first_name} {user.last_name}".strip() if user is not None else None


def _day(moment):
    day = rules.india_date(moment)
    return f"{day.day} {rules.MONTHS[day.month - 1]} {day.year}"


def shareable(assignment):
    """An assignment can be shared once the employee has submitted it and until the manager finalises it."""
    return (assignment.status not in NOT_SUBMITTED_STATUSES and assignment.status not in FINALISED_STATUSES
            and not access.form_closed(assignment))


def _shares(assignment_id):
    return (AppraisalOffshoreShare.query.filter_by(assignment_id=assignment_id)
            .order_by(AppraisalOffshoreShare.id).all())


def serialize_share(share, user, now, can_manage=None):
    """One share as the sender's card shows it: who, which sections, when sent and expiring, its status right now,
    what the caller may do with it, and the review once submitted."""
    status = share_status(share, now)
    if can_manage is None:
        can_manage = access.can_share_offshore(user, share.assignment.project)
    review = None
    if status == SUBMITTED:
        review = {"rating": share.rating, "strengths": share.strengths, "improvements": share.improvements,
                  "recommendation": share.recommendation}
        questions = answers.questions_answered_by(share.assignment.form, answers.OFFSHORE)
        if questions:
            given = {row.question.key: row.value for row in AppraisalOffshoreAnswer.query.filter_by(share_id=share.id)}
            # The questions the reviewer was shown (a condition they did not meet hides one), with their answers.
            review["answers"] = [{"question": form_services.serialize_question(question), "value": given.get(question.key)}
                                 for question, _ in answers.visible_and_required(questions, given)]
    return {
        "id": share.id, "name": share.reviewer_name, "email": share.reviewer_email, "sections": list(share.sections or []),
        "sentAt": _india_iso(share.sent_at), "expiresAt": _india_iso(share.expires_at), "status": status,
        "openedAt": _india_iso(share.opened_at), "submittedAt": _india_iso(share.submitted_at),
        "revokedAt": _india_iso(share.revoked_at), "sharedBy": _name(share.shared_by),
        "canResend": can_manage and status in LIVE_STATUSES, "canRevoke": can_manage and status in LIVE_STATUSES,
        "review": review,
    }


def _send_link(share, token, sender):
    """Email the reviewer their link: who asked, the link and when it expires. No appraisal content."""
    context = {"reviewer_name": share.reviewer_name, "sender_name": _name(sender) or "Your contact",
               "expires": _day(share.expires_at), "link": review_link(token)}
    send_email_task.delay(
        recipient=share.reviewer_email,
        subject="You have been asked to review an appraisal",
        html_body=render_template("mailing/appraisal_offshore_link.html", **context),
        text_body=render_template("mailing/appraisal_offshore_link.txt", **context),
        template_name=LINK_TEMPLATE,
    )


# ---- reading -----------------------------------------------------------------------------

def list_shares(user, assignment_id):
    assignment = access.require_offshore_viewer(user, assignment_id)
    now = form_services.india_now()
    can_manage = access.can_share_offshore(user, assignment.project)
    items = [serialize_share(share, user, now, can_manage) for share in _shares(assignment.id)]
    return {"items": items, "total": len(items), "canShare": can_manage and shareable(assignment),
            "canManage": can_manage}


def offshore_counts(assignment_ids):
    """{assignment id: {"in": submitted reviews, "sent": shares}} for the Responses column."""
    counts = {assignment_id: {"in": 0, "sent": 0} for assignment_id in assignment_ids}
    if not counts:
        return counts
    rows = (db.session.query(AppraisalOffshoreShare.assignment_id, func.count(AppraisalOffshoreShare.id),
                             func.count(AppraisalOffshoreShare.submitted_at))
            .filter(AppraisalOffshoreShare.assignment_id.in_(list(counts)))
            .group_by(AppraisalOffshoreShare.assignment_id).all())
    for assignment_id, sent, submitted in rows:
        counts[assignment_id] = {"in": submitted, "sent": sent}
    return counts


def add_response_counts(user, form, items):
    """Add the Offshore column (`offshore: {in, sent}`) to Responses rows, for callers who may see offshore reviews."""
    if not items or not access.can_see_offshore_reviews(user, form.project):
        return items
    counts = offshore_counts([item["id"] for item in items])
    for item in items:
        item["offshore"] = counts[item["id"]]
    return items


def for_viewer(user, assignment, is_assignee):
    """What the assignment view adds: whether the caller sees the Offshore reviews card (never the employee)."""
    if is_assignee:
        return {}
    return {"canSeeOffshoreReviews": access.offshore_reviews_visible(user, assignment, is_assignee)}


# ---- creating ----------------------------------------------------------------------------

def _checked(assignment, data):
    errors = {}
    name = (data.get("name") or "").strip()
    email = (data.get("email") or "").strip()
    if not name:
        errors["name"] = [NAME_NEEDED]
    if not EMAIL_PATTERN.match(email):
        errors["email"] = [EMAIL_NEEDED]
    chosen = set(data.get("sections") or [])
    form_keys = [section.key for section in assignment.form.sections]
    if not chosen:
        errors["sections"] = [SECTION_NEEDED]
    elif not chosen <= set(form_keys):
        errors["sections"] = [UNKNOWN_SECTION]
    days = data.get("expires_in_days")
    if days not in EXPIRY_DAYS:
        errors["expiresInDays"] = [EXPIRY_CHOICES]
    if errors:
        abort(422, message="Check the reviewer's details.", data={"errors": errors})
    return name, email, [key for key in form_keys if key in chosen], days


def _locked_assignment(assignment):
    db.session.refresh(assignment, with_for_update=True)
    return assignment


def create_share(user, assignment_id, data):
    """Share a submitted, not-yet-finalised appraisal with one reviewer: a new share with its own token, the link
    emailed to them, and an ``offshore_shared`` event. Returns ({share, link}, message)."""
    assignment = _locked_assignment(access.require_offshore_sharer(user, assignment_id))
    access.refuse_if_closed(assignment)
    if assignment.status in NOT_SUBMITTED_STATUSES:
        abort(409, message=NOT_YET_SUBMITTED)
    if assignment.status in FINALISED_STATUSES:
        abort(409, message=ALREADY_FINALISED)
    name, email, sections, days = _checked(assignment, data)
    now = form_services.india_now()
    token = new_token()
    share = AppraisalOffshoreShare(assignment_id=assignment.id, reviewer_name=name, reviewer_email=email,
                                   token_hash=token_hash(token), sections=sections, sent_at=now,
                                   expires_at=now + dt.timedelta(days=days), shared_by_id=user.id, wrong_attempts=0)
    db.session.add(share)
    db.session.flush()
    events.record("offshore_shared", user, project=assignment.project_id, form=assignment.form_id, assignment=assignment,
                  details={"shareId": share.id, "reviewerName": name, "reviewerEmail": email, "sections": sections,
                           "expiresAt": _india_iso(share.expires_at)})
    db.session.commit()
    _send_link(share, token, user)
    return ({"share": serialize_share(share, user, now, True), "link": review_link(token)}, f"Link sent to {name}.")


# ---- resending and revoking ------------------------------------------------------------------

def _managed_share(user, share_id):
    """The share locked for change, when `user` may manage its assignment's links and the link still works."""
    share = db.session.get(AppraisalOffshoreShare, share_id)
    if share is None:
        abort(404, message="Share not found.")
    access.refuse_if_closed(access.require_offshore_sharer(user, share.assignment_id))
    db.session.refresh(share, with_for_update=True)
    status = share_status(share, form_services.india_now())
    if status not in LIVE_STATUSES:
        abort(409, message=LINK_ENDED[status])
    return share


def resend(user, share_id):
    """A new token on the same share, emailed to the reviewer; the old link stops working at once. The new link
    starts over (not opened, no code, no access) and keeps the share's expiry."""
    share = _managed_share(user, share_id)
    now = form_services.india_now()
    token = new_token()
    share.token_hash = token_hash(token)
    share.sent_at = now
    share.opened_at = share.verified_at = None
    share.code_hash = share.code_expires_at = share.code_sent_at = None
    share.access_secret_hash = share.access_expires_at = share.locked_until = None
    share.wrong_attempts = 0
    assignment = share.assignment
    events.record("offshore_link_resent", user, project=assignment.project_id, form=assignment.form_id,
                  assignment=assignment, details={"shareId": share.id, "reviewerName": share.reviewer_name,
                                                  "reviewerEmail": share.reviewer_email})
    db.session.commit()
    _send_link(share, token, user)
    return ({"share": serialize_share(share, user, now, True), "link": review_link(token)},
            f"New link sent to {share.reviewer_email}. The old link no longer works.")


def _revoke(share, now, reason, actor):
    share.revoked_at = now
    share.revoked_reason = reason
    share.access_secret_hash = share.access_expires_at = None
    assignment = share.assignment
    events.record("offshore_revoked", actor, project=assignment.project_id, form=assignment.form_id,
                  assignment=assignment, details={"shareId": share.id, "reviewerName": share.reviewer_name,
                                                  "reviewerEmail": share.reviewer_email, "reason": reason})


def revoke(user, share_id):
    share = _managed_share(user, share_id)
    now = form_services.india_now()
    _revoke(share, now, REVOKED_BY_SENDER, user)
    db.session.commit()
    return {"share": serialize_share(share, user, now, True)}, "Link revoked."


def revoke_unsubmitted(assignment, reason=REVOKED_ON_FINALISE, actor=None):
    """Revoke every live share of `assignment` (not submitted, revoked or expired), recording an
    ``offshore_revoked`` event for each with `reason` (the system as actor unless one is given). For finalising
    and for closing a form; the caller commits. Returns the number revoked."""
    now = form_services.india_now()
    pending = (AppraisalOffshoreShare.query
               .filter(AppraisalOffshoreShare.assignment_id == assignment.id,
                       AppraisalOffshoreShare.submitted_at.is_(None), AppraisalOffshoreShare.revoked_at.is_(None),
                       AppraisalOffshoreShare.expires_at > now)
               .order_by(AppraisalOffshoreShare.id).with_for_update().all())
    for share in pending:
        _revoke(share, now, reason, actor)
    return len(pending)
