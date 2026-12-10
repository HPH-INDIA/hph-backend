"""Lead review: who a first submission goes to, a lead's team, the lead's review (draft, send) and skipping it.

The lead is fixed on the assignment at the first submission. A lead's team is the assignments whose recorded lead they
are, plus the not-yet-submitted assignments of people who report to them now. A lead reads only what the spec's
visibility table allows: the employee's submitted answers and their own review, never the manager's review, admin
comments, offshore reviews or history about admins and offshore reviewers. Access is decided in ``access.py``.
"""
from flask_smorest import abort

from app.appraisals import access, rules
from app.appraisals.assignments.models import (LEAD_REVIEWED, NOT_SUBMITTED_STATUSES, SUBMITTED, WITH_LEAD, AppraisalAssignment,
                                               employee_change)
from app.appraisals.events import services as events
from app.appraisals.forms import services as form_services
from app.appraisals.forms.models import AppraisalForm
from app.appraisals.notifications import services as notifications
from app.appraisals.reviews import services as reviews
from app.appraisals.reviews.models import LEAD, AppraisalReview
from app.extensions import db
from app.roles.models import Role, RoleType
from app.users.models import User


def _active_lead_of(employee, project_id):
    """The active lead in `project_id` that `employee` reports to, or None."""
    lead = employee.reports_to
    if lead is None or not lead.is_active or lead.project_id != project_id or access.role_type(lead) != "lead":
        return None
    return lead


def first_reviewer(assignment):
    """The lead a first submission goes to: with lead review on, the active lead in the project the employee reports to,
    unless the employee is a lead themselves or has submitted before (a resubmission never returns to the lead)."""
    if not assignment.form.lead_review or assignment.first_submitted_at is not None:
        return None
    employee = assignment.employee
    if access.role_type(employee) == "lead":
        return None
    return _active_lead_of(employee, assignment.project_id)


def route_first_submission(assignment):
    """Record the lead on a first submission that goes to one; returns True when it does."""
    lead = first_reviewer(assignment)
    if lead is None:
        return False
    assignment.lead_id = lead.id
    return True


def waiting_on_lead(assignment):
    """True while the assignment is with its lead: the manager may save a draft but not request changes or finalise."""
    return assignment.status == WITH_LEAD




# ---- reading -------------------------------------------------------------------------------

def _india_iso(value):
    return value.astimezone(rules.INDIA).isoformat() if value is not None else None


def _name(user):
    return f"{user.first_name} {user.last_name}".strip() if user is not None else None


def lead_review(assignment):
    return AppraisalReview.query.filter_by(assignment_id=assignment.id, kind=LEAD).one_or_none()


def _review_fields(review):
    if review is None:
        return {"ratings": {}, "comments": {}, "summary": None}
    return {"ratings": dict(review.ratings or {}), "comments": dict(review.comments or {}), "summary": review.summary}


def send_checks(assignment, review, values):
    return rules.lead_send_checks(reviews.review_questions(assignment.form, values), values, _review_fields(review))


def manager_names(project_id):
    """The project's active managers by name ("Asha Rao and Vik Mehta"), or "the manager" when it has none."""
    managers = (User.query.join(Role, Role.id == User.role_id).join(RoleType, RoleType.id == Role.role_type_id)
                .filter(User.project_id == project_id, User.is_active.is_(True), RoleType.code == "manager")
                .order_by(User.first_name, User.last_name, User.id).all())
    names = [_name(manager) for manager in managers]
    if not names:
        return "the manager"
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def for_lead(assignment):
    """What the lead's read adds to the assignment: who it is, their own review, whether they may still change and send
    it, what still stops sending and who it goes to. Nothing of the manager's, admins' or offshore reviewers'."""
    values = reviews.submitted_answers(assignment)
    review = lead_review(assignment)
    employee = assignment.employee
    return {
        "employee": {"id": employee.id, "name": _name(employee), "empId": employee.emp_id, "role": assignment.role_title},
        "employeeChange": employee_change(assignment, rules.india_date(form_services.india_now())),
        "leadReview": {**_review_fields(review), "savedAt": _india_iso(review.saved_at) if review else None,
                       "sentAt": _india_iso(review.sent_at) if review else None},
        "canLeadReview": waiting_on_lead(assignment),
        "leadSendChecks": send_checks(assignment, review, values),
        "sendsTo": manager_names(assignment.project_id),
    }


# ---- the lead's draft and sending it ---------------------------------------------------------

NOT_A_LEAD_FIELD = "A lead review has no {}."
ALREADY_SENT = "Your review has been sent to the manager, so it can no longer be changed."
NOT_WITH_LEAD = "This appraisal is no longer waiting for your review."
NOT_THE_LEAD = "Only the lead this appraisal was sent to can review it."
# The manager's fields a lead's save may not carry, by their names in the request.
_MANAGER_FIELDS = {"overall_rating": ("overallRating", "overall rating"), "overall_reason": ("overallReason", "overall reason"),
                   "feedback": ("feedback", "feedback points"), "answers": ("answers", "answers to manager questions")}


def is_lead_caller(user, assignment_id):
    """True when `user` is the recorded lead of the assignment and reads it as its lead (see `access.reads_as_lead`)."""
    assignment = db.session.get(AppraisalAssignment, assignment_id)
    return assignment is not None and access.reads_as_lead(user, assignment)


def _locked_for_lead(user, assignment_id):
    assignment, _ = access.assignment_access(user, assignment_id, allow_lead=True)
    if not access.reads_as_lead(user, assignment):
        abort(403, message=NOT_THE_LEAD)
    db.session.refresh(assignment, with_for_update=True)
    access.refuse_if_closed(assignment)
    if assignment.status != WITH_LEAD:
        abort(409, message=ALREADY_SENT if assignment.status == LEAD_REVIEWED else NOT_WITH_LEAD)
    return assignment


def save(user, assignment_id, data):
    """Save part of the lead's review as a draft: ratings and comments merge per key (null clears one); the summary
    replaces. Only the lead sees it until they send it."""
    now = form_services.india_now()
    assignment = _locked_for_lead(user, assignment_id)
    refused = {name: [NOT_A_LEAD_FIELD.format(words)] for field, (name, words) in _MANAGER_FIELDS.items() if field in data}
    if refused:
        abort(422, message="Some of the review could not be saved.", data={"errors": refused})
    reviews.check_review_keys(data, reviews.rating_items(assignment.form, reviews.submitted_answers(assignment)))
    review = lead_review(assignment)
    if review is None:
        review = AppraisalReview(assignment_id=assignment.id, kind=LEAD, ratings={}, comments={})
        db.session.add(review)
    if "ratings" in data:
        review.ratings = reviews.merged(review.ratings, data["ratings"])
    if "comments" in data:
        review.comments = reviews.merged(review.comments, data["comments"])
    if "summary" in data:
        review.summary = data["summary"]
    review.reviewer_id = user.id
    review.saved_at = now
    db.session.commit()
    return {"savedAt": _india_iso(now)}


def send(user, assignment_id):
    """Send the lead's review to the manager when every item is rated and every flagged gap has a comment: the
    assignment becomes Lead reviewed and the lead's inputs lock. Returns (the lead's view, the success message)."""
    from app.appraisals.mine import services as mine  # the assignment view lives there
    now = form_services.india_now()
    assignment = _locked_for_lead(user, assignment_id)
    review = lead_review(assignment)
    checks = send_checks(assignment, review, reviews.submitted_answers(assignment))
    if checks:
        abort(422, message=" ".join(check["message"] for check in checks), data={"checks": checks})
    review.sent_at = now
    assignment.status = LEAD_REVIEWED
    events.record("lead_review_sent", user, project=assignment.project_id, form=assignment.form_id, assignment=assignment,
                  details={"leadId": user.id, "rated": len(review.ratings or {})})
    db.session.commit()
    notifications.notify("lead_review_sent", actor=user, assignment=assignment)
    message = f"{_name(assignment.employee)}'s review is with {manager_names(assignment.project_id)} now."
    return mine.get_assignment(user, assignment.id), message


# ---- what the manager and admins see -----------------------------------------------------------

def _lead_step(assignment):
    review = lead_review(assignment)
    sent = assignment.status != WITH_LEAD and review is not None and review.sent_at is not None
    skipped = assignment.lead_skipped_at is not None
    step = {
        "name": _name(assignment.lead),
        "status": "skipped" if skipped else "sent" if sent else "with_lead",
        "sentAt": _india_iso(review.sent_at) if sent else None,
        "skippedAt": _india_iso(assignment.lead_skipped_at),
        "skippedBy": _name(db.session.get(User, assignment.lead_skipped_by_id)) if assignment.lead_skipped_by_id else None,
        "skipReason": assignment.lead_skip_reason,
    }
    if sent:
        # The lead's input only once they send it (spec, visibility table).
        step.update(_review_fields(review))
    return step


def for_manager(user, assignment, is_assignee):
    """What a viewer of the project (manager, admins, Super Admin) sees of the lead step: where it stands, and the lead's
    ratings, comments and summary once sent. The employee sees none of it."""
    if is_assignee:
        return {}
    data = {"canSkipLead": waiting_on_lead(assignment) and access.can_write_manager_review(user, assignment)
                           and not access.form_closed(assignment)}
    if assignment.lead_id is not None:
        data["lead"] = _lead_step(assignment)
    return data


# ---- skipping ------------------------------------------------------------------------------------

NOT_SKIPPABLE = "This appraisal is not with the lead, so there is no lead review to skip."
REASON_NEEDED = "Give a reason for skipping the lead review."


def skip(user, assignment_id, reason):
    """The manager skips the lead review with a reason: the assignment moves to Submitted, the lead keeps no say, and
    an event records it. Returns the manager's view."""
    from app.appraisals.mine import services as mine  # the assignment view lives there
    now = form_services.india_now()
    assignment = access.require_manager_reviewer(user, assignment_id)
    db.session.refresh(assignment, with_for_update=True)
    access.refuse_if_closed(assignment)
    if not waiting_on_lead(assignment):
        abort(409, message=NOT_SKIPPABLE)
    reason = (reason or "").strip()
    if not reason:
        abort(422, message=REASON_NEEDED, data={"errors": {"reason": [REASON_NEEDED]}})
    assignment.status = SUBMITTED
    assignment.lead_skipped_at = now
    assignment.lead_skipped_by_id = user.id
    assignment.lead_skip_reason = reason
    events.record("lead_review_skipped", user, project=assignment.project_id, form=assignment.form_id, assignment=assignment,
                  details={"leadId": assignment.lead_id, "reason": reason})
    db.session.commit()
    notifications.notify("lead_review_skipped", actor=user, assignment=assignment)
    return mine.get_assignment(user, assignment.id)


# ---- a lead's team ---------------------------------------------------------------------------------

def leads_project(user, project):
    """True when `user` is a lead in `project` (their team's lists and reviews)."""
    return access.project_level(user, project) == access.LEVEL_LEAD


def team_filter(user):
    """The SQL condition for `user`'s team: the assignments whose recorded lead they are, and the not-yet-submitted
    assignments of the people who report to them now. Join `User` on the employee before using it."""
    return db.or_(AppraisalAssignment.lead_id == user.id,
                  db.and_(AppraisalAssignment.status.in_(NOT_SUBMITTED_STATUSES), User.reports_to_id == user.id))


def expected_lead(assignment):
    """Who reviews first, for the Lead column: the recorded lead; before submission, the active lead the person reports
    to when the form has lead review on; else None (the manager directly)."""
    if assignment.lead_id is not None:
        return assignment.lead
    if assignment.status in NOT_SUBMITTED_STATUSES and assignment.form.lead_review \
            and access.role_type(assignment.employee) != "lead":
        return _active_lead_of(assignment.employee, assignment.project_id)
    return None


def row_fields(assignment, user, as_lead):
    """What the lead step adds to a responses row; for a lead, what they may do on it replaces the manager's flags."""
    fields = {"lead": _name(expected_lead(assignment))}
    if as_lead:
        fields["canOpen"] = access.reads_as_lead(user, assignment)
        fields["canReview"] = fields["canOpen"] and waiting_on_lead(assignment)
    return fields


def team_forms(user):
    """The lead's project's sent or closed forms with lead review on that have someone of their team, newest first,
    each with how many wait for the lead."""
    if not access.reviews_as_lead(user):
        abort(403, message="Only a lead has a team's reviews.")
    waiting = db.func.count(AppraisalAssignment.id).filter(
        AppraisalAssignment.status == WITH_LEAD, AppraisalAssignment.lead_id == user.id)
    rows = (db.session.query(AppraisalForm, waiting)
            .join(AppraisalAssignment, AppraisalAssignment.form_id == AppraisalForm.id)
            .join(User, User.id == AppraisalAssignment.employee_id)
            .filter(AppraisalForm.project_id == user.project_id, AppraisalForm.lead_review.is_(True),
                    AppraisalForm.status.in_(("sent", "closed")), team_filter(user))
            .group_by(AppraisalForm.id).order_by(AppraisalForm.sent_at.desc(), AppraisalForm.id.desc()).all())
    items = [{"id": form.id, "title": form.title,
              "period": rules.period_label(form.period_type, form.period_start, form.period_end, form.fy_start_month),
              "deadline": _india_iso(form.deadline), "status": form.status, "waiting": count} for form, count in rows]
    return {"items": items, "total": len(items)}


def waiting_for_lead_count(user):
    """Responses on sent forms waiting for `user` as lead (the sidebar badge)."""
    if not access.reviews_as_lead(user):
        return 0
    return (AppraisalAssignment.query.join(AppraisalForm, AppraisalForm.id == AppraisalAssignment.form_id)
            .filter(AppraisalForm.status == "sent", AppraisalAssignment.lead_id == user.id,
                    AppraisalAssignment.status == WITH_LEAD).count())
