"""The history panel: one appraisal's events, read back and filtered for the person reading them.

Every action is classified once, in ``ACTION_CLASSES``:

- ``general``  - shown to everyone who sees the history (managers, admins with a grant, Super Admins, the lead);
- ``admin``    - about admin commentary; left out of a lead's history;
- ``offshore`` - about offshore reviews; left out of a lead's history;
- ``audit``    - recorded for the audit trail only and never shown (views, file reads and exports);
- ``outside``  - recorded on a form, template or project rather than on one appraisal, so never in an appraisal's history.

An action missing from the table is shown to full viewers and left out of a lead's history, so a new action
never reaches a lead until someone classifies it. Add an action here when you start recording it, list it with its class
in the shared cases group ``historyActions``, and give it a sentence in the frontend's ``features/appraisals/history.ts``
unless it is audit or outside; ``tests/test_appraisals_history_actions.py`` fails until all three are done.

The details an entry carries are an allow-list too: ``DETAIL_KEYS`` names, per action and per kind of viewer, the
detail keys that viewer receives. Anything not listed is dropped, and an action with no entry carries no details. A lead
never receives the manager's review (ratings, comments, feedback, overall rating, suggested score), admin comments or
offshore reviews, so their lists leave those out. List a new action's keys here when you classify it.
"""
from sqlalchemy import and_, or_

from app.appraisals import rules
from app.appraisals.events.models import AppraisalEvent

GENERAL = "general"
ADMIN = "admin"
OFFSHORE = "offshore"
AUDIT = "audit"
OUTSIDE = "outside"

ACTION_CLASSES = {
    "form_sent": GENERAL,
    "form_closed": GENERAL,
    "answers_started": GENERAL,
    "answers_submitted": GENERAL,
    "answers_resubmitted": GENERAL,
    "reminder_sent": GENERAL,
    "deadline_extended": GENERAL,
    "changes_requested": GENERAL,
    "lead_review_sent": GENERAL,
    "lead_review_skipped": GENERAL,
    "appraisal_finalised": GENERAL,
    "appraisal_acknowledged": GENERAL,
    "admin_comment_added": ADMIN,
    "offshore_shared": OFFSHORE,
    "offshore_link_resent": OFFSHORE,
    "offshore_revoked": OFFSHORE,
    "offshore_link_opened": OFFSHORE,
    "offshore_code_failed": OFFSHORE,
    "offshore_code_resent": OFFSHORE,
    "offshore_link_locked": OFFSHORE,
    "offshore_code_verified": OFFSHORE,
    "offshore_review_submitted": OFFSHORE,
    "offshore_reminder_sent": OFFSHORE,
    "response_viewed": AUDIT,
    "file_uploaded": AUDIT,
    "file_removed": AUDIT,
    "file_downloaded": AUDIT,
    "employee_sheet_exported": AUDIT,
    "project_sheet_exported": AUDIT,
    "form_created": OUTSIDE,
    "form_copied": OUTSIDE,
    "draft_deleted": OUTSIDE,
    "form_scheduled": OUTSIDE,
    "form_schedule_cancelled": OUTSIDE,
    "scheduled_send_failed": OUTSIDE,
    "missed_deadline_listed": OUTSIDE,
    "template_created": OUTSIDE,
    "template_shared": OUTSIDE,
    "template_unshared": OUTSIDE,
    "template_deleted": OUTSIDE,
    "grant_added": OUTSIDE,
    "grant_changed": OUTSIDE,
    "grant_removed": OUTSIDE,
}

FULL = "full"
LEAD = "lead"

_SHARE = ("shareId", "reviewerName")
_REMINDER = ("trigger", "daysBefore", "dueDate", "round")
_EXTENDED = ("oldDeadline", "newDeadline", "reason", "everyone")
_CHANGES = ("round", "questions", "questionKeys", "dueAt", "version")

# action -> {viewer kind: the detail keys that viewer receives}. Admin and offshore actions never reach a lead.
DETAIL_KEYS = {
    "form_sent": {FULL: ("people", "window", "deadline", "scheduledFor", "skipped"),
                  # `skipped` names people outside the lead's team
                  LEAD: ("people", "window", "deadline", "scheduledFor")},
    # counts across the whole form, not the lead's team
    "form_closed": {FULL: ("finalised", "locked", "total"), LEAD: ()},
    "answers_started": {FULL: ("version",), LEAD: ("version",)},
    "answers_submitted": {FULL: ("version", "status"), LEAD: ("version", "status")},
    "answers_resubmitted": {FULL: ("version", "round", "status"), LEAD: ("version", "round", "status")},
    "reminder_sent": {FULL: _REMINDER, LEAD: _REMINDER},
    "deadline_extended": {FULL: _EXTENDED, LEAD: _EXTENDED},
    "changes_requested": {FULL: _CHANGES, LEAD: _CHANGES},
    "lead_review_sent": {FULL: ("leadId", "rated"), LEAD: ("leadId", "rated")},
    "lead_review_skipped": {FULL: ("leadId", "reason"), LEAD: ("leadId", "reason")},
    # the manager's overall rating and suggested score: never a lead's
    "appraisal_finalised": {FULL: ("overallRating", "suggestedScore"), LEAD: ()},
    # the employee's reply to the manager's review, which a lead never sees
    "appraisal_acknowledged": {FULL: ("comment",), LEAD: ()},
    "admin_comment_added": {FULL: ("commentId", "level")},
    "offshore_shared": {FULL: (*_SHARE, "reviewerEmail", "sections", "expiresAt")},
    "offshore_link_resent": {FULL: (*_SHARE, "reviewerEmail")},
    "offshore_revoked": {FULL: (*_SHARE, "reviewerEmail", "reason")},
    "offshore_reminder_sent": {FULL: (*_SHARE, "reviewerEmail", "expiresAt")},
    "offshore_link_opened": {FULL: _SHARE},
    "offshore_code_resent": {FULL: _SHARE},
    "offshore_code_failed": {FULL: (*_SHARE, "attempts")},
    "offshore_link_locked": {FULL: (*_SHARE, "lockedUntil")},
    "offshore_code_verified": {FULL: _SHARE},
    "offshore_review_submitted": {FULL: (*_SHARE, "rating")},
}

# Form-wide events (no assignment) that belong in every one of the form's appraisals.
FORM_WIDE_ACTIONS = ("form_sent", "form_closed")


def shown_to(viewer, action):
    """Whether a viewer of kind `viewer` (FULL or LEAD) sees `action` in the history panel."""
    kind = ACTION_CLASSES.get(action)
    if kind in (AUDIT, OUTSIDE):
        return False
    if viewer == FULL:
        return True
    return kind == GENERAL


def _actor(event):
    if event.actor_kind == "user":
        user = event.actor
        return {"kind": "user", "name": f"{user.first_name} {user.last_name}".strip() if user else None}
    if event.actor_kind == "offshore":
        return {"kind": "offshore", "name": (event.details or {}).get("reviewerName") or event.actor_email}
    return {"kind": "system", "name": None}


def details_for(viewer, action, details):
    """The stored `details` cut down to the keys `viewer` may receive for `action` (none when it has no entry)."""
    allowed = DETAIL_KEYS.get(action, {}).get(viewer, ())
    stored = details or {}
    return {key: stored[key] for key in allowed if key in stored}


def serialize(event, viewer):
    return {"id": event.id, "action": event.action, "at": event.created_at.astimezone(rules.INDIA).isoformat(),
            "actor": _actor(event), "details": details_for(viewer, event.action, event.details)}


def history(assignment, viewer):
    """The assignment's events newest first, as `viewer` (FULL or LEAD) may see them."""
    rows = (AppraisalEvent.query
            .filter(or_(AppraisalEvent.assignment_id == assignment.id,
                        and_(AppraisalEvent.assignment_id.is_(None), AppraisalEvent.form_id == assignment.form_id,
                             AppraisalEvent.action.in_(FORM_WIDE_ACTIONS))))
            .order_by(AppraisalEvent.created_at.desc(), AppraisalEvent.id.desc())
            .all())
    shown = [serialize(event, viewer) for event in rows if shown_to(viewer, event.action)]
    return {"items": shown, "total": len(shown)}
