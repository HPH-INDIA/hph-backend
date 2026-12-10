"""Reviews: what is rated on a form, saving a review as a draft, what a viewer of an assignment sees of the
manager's review, and finalising.

The formulas (rating items, suggested score, gaps, finalise checks) are pure, in ``rules.py``, and know nothing
about who the reviewer is; this module feeds them the visible questions and the submitted answers. Access is
decided in ``access.py``. The clock is ``forms.services.india_now`` so tests can move it.
"""
from flask_smorest import abort

from app.appraisals import access, rules
from app.appraisals.answers import services as answers
from app.appraisals.answers.shapes import AnswerError, check_answer
from app.appraisals.assignments.models import FINALISED, WAITING_FOR_MANAGER_STATUSES, WITH_LEAD, employee_change
from app.appraisals.events import services as events
from app.appraisals.forms import services as form_services
from app.appraisals.notifications import services as notifications
from app.appraisals.offshore import services as offshore
from app.appraisals.reviews.models import MANAGER, AppraisalFeedbackPoint, AppraisalReview
from app.extensions import db
from app.users.models import User

# Statuses in which a reviewer may save a draft: the employee has submitted and nobody has finalised or reopened it.
DRAFT_STATUSES = (WITH_LEAD, *WAITING_FOR_MANAGER_STATUSES)

NOT_REVIEWABLE = "This appraisal is not waiting for a review, so the review can't be changed."
NOT_FINALISABLE = "This appraisal is not waiting for the manager, so it can't be finalised."
STILL_WITH_LEAD = "This appraisal is still with the lead."
CHECKS_UNMET = "Complete the review before finalising."
NOT_RATED = "This is not something you rate on this form."
RATING_RANGE = f"Give a whole number from 1 to {rules.REVIEW_SCALE}."
NOT_A_MANAGER_QUESTION = "This is not a question for the manager on this form."


def _india_iso(value):
    return value.astimezone(rules.INDIA).isoformat() if value is not None else None


def _name(user):
    return f"{user.first_name} {user.last_name}".strip() if user is not None else None


# ---- what is rated -----------------------------------------------------------------------

def review_questions(form, values):
    """The employee questions the reviewer sees, as the form serialises them: every visible one, in form order."""
    return [form_services.serialize_question(question)
            for question, _ in answers.visible_and_required(answers.employee_questions(form), values)]


def rating_items(form, values):
    """What a reviewer rates on `form` given the employee's answers: every visible employee-answered question
    except file uploads, each grid row its own item. The one place that decides it on the server."""
    return rules.rating_items(review_questions(form, values))


def submitted_answers(assignment):
    """The answers the reviewers read: the latest submitted version ({} before the first submission)."""
    version = answers.submitted_version(assignment)
    return answers.answers_in_force(assignment, version)[0] if version is not None else {}


# ---- the manager's own questions --------------------------------------------------------------

def manager_answers(assignment):
    """The manager's answers to manager-answered questions ({key: value}), as saved with the review; {} before the
    employee first submits."""
    version = answers.submitted_version(assignment)
    if version is None:
        return {}
    return answers.answers_in_force(assignment, version, answered_by=answers.MANAGER)[0]


def visible_manager_questions(form, values, manager_values):
    """The manager-answered questions that show given both sets of answers, as the form serialises them. Their
    conditions are about manager questions, so `manager_values` decide them."""
    return [form_services.serialize_question(question) for question, _ in
            answers.visible_and_required(answers.questions_answered_by(form, answers.MANAGER), {**values, **manager_values})]


def _manager_block(assignment, manager_values):
    """`managerAnswers` for the assignment view: every manager-answered question with its section key (the browser
    applies conditions as the manager types), and the answers; None when the form has none."""
    questions = answers.questions_answered_by(assignment.form, answers.MANAGER)
    if not questions:
        return None
    return {"questions": [{**form_services.serialize_question(question), "section": question.section.key}
                          for question in questions],
            "answers": manager_values}


def _with_manager_block(view, assignment, manager_values):
    block = _manager_block(assignment, manager_values)
    return {**view, "managerAnswers": block} if block is not None else view


def _checked_answers(assignment, incoming):
    """(accepted [(question, value)], errors {"answers.<key>": [message]}) for the manager's answers, each checked
    against its question by the same per-type check as an employee answer."""
    by_key = {question.key: question for question in answers.questions_answered_by(assignment.form, answers.MANAGER)}
    accepted, errors = [], {}
    for key, value in incoming.items():
        question = by_key.get(key)
        if question is None:
            errors[f"answers.{key}"] = [NOT_A_MANAGER_QUESTION]
            continue
        try:
            check_answer(question, value)
        except AnswerError as error:
            errors[f"answers.{key}"] = [str(error)]
            continue
        accepted.append((question, value))
    return accepted, errors


# ---- reading -----------------------------------------------------------------------------

def _review(assignment, kind):
    return AppraisalReview.query.filter_by(assignment_id=assignment.id, kind=kind).one_or_none()


def _feedback(assignment):
    return (AppraisalFeedbackPoint.query.filter_by(assignment_id=assignment.id)
            .order_by(AppraisalFeedbackPoint.position, AppraisalFeedbackPoint.id).all())


def _review_fields(review):
    """The review as the finalise checks read it."""
    if review is None:
        return {"ratings": {}, "comments": {}, "summary": None, "overallRating": None, "overallReason": None}
    return {"ratings": dict(review.ratings or {}), "comments": dict(review.comments or {}), "summary": review.summary,
            "overallRating": review.overall_rating, "overallReason": review.overall_reason}


def finalise_checks(assignment, review, feedback_count, values, manager_values=None):
    manager_values = manager_answers(assignment) if manager_values is None else manager_values
    return rules.finalise_checks(review_questions(assignment.form, values), values,
                                 {**_review_fields(review), "answers": manager_values}, feedback_count, assignment.status,
                                 visible_manager_questions(assignment.form, values, manager_values))


def _serialize_manager_review(assignment, review, feedback, values, for_employee):
    fields = _review_fields(review)
    data = {
        **fields,
        "feedback": [{"kind": point.kind, "text": point.text, "dueDate": point.due_date.isoformat() if point.due_date else None}
                     for point in feedback],
        "savedAt": _india_iso(review.saved_at) if review else None,
        "finalisedAt": _india_iso(assignment.finalised_at),
        "finalisedBy": _name(db.session.get(User, assignment.finalised_by_id)) if assignment.finalised_by_id else None,
    }
    if for_employee:
        # The employee sees ratings, comments, feedback and the overall rating; the score and the reason are not theirs.
        del data["overallReason"]
        return data
    if review is not None and review.suggested_score is not None:
        data["suggestedScore"] = float(review.suggested_score)  # stored at finalisation
    else:
        suggestion = rules.suggested_score(rating_items(assignment.form, values), fields["ratings"])
        data["suggestedScore"] = suggestion.value if suggestion else None
    return data


def for_viewer(user, assignment, is_assignee):
    """What the assignment view adds for its caller: for a viewer, who the employee is, whether they may review,
    the manager's review and what still stops finalising; for the employee, the manager's review once finalised."""
    if not access.manager_review_visible(assignment, is_assignee):
        return {}
    values, manager_values = submitted_answers(assignment), manager_answers(assignment)
    review, feedback = _review(assignment, MANAGER), _feedback(assignment)
    if is_assignee:
        return _with_manager_block(
            {"review": _serialize_manager_review(assignment, review, feedback, values, for_employee=True)},
            assignment, manager_values)
    employee = assignment.employee
    return _with_manager_block({
        "employee": {"id": employee.id, "name": _name(employee), "empId": employee.emp_id, "role": assignment.role_title},
        "employeeChange": employee_change(assignment, rules.india_date(form_services.india_now())),
        "canReview": (access.can_write_manager_review(user, assignment) and assignment.status in DRAFT_STATUSES
                      and not access.form_closed(assignment)),
        "review": _serialize_manager_review(assignment, review, feedback, values, for_employee=False),
        "finaliseChecks": finalise_checks(assignment, review, len(feedback), values, manager_values),
    }, assignment, manager_values)


# ---- saving a draft ------------------------------------------------------------------------

def _locked_for_manager(user, assignment_id):
    assignment = access.require_manager_reviewer(user, assignment_id)
    db.session.refresh(assignment, with_for_update=True)
    access.refuse_if_closed(assignment)
    return assignment


def _valid_rating(value):
    return isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= rules.REVIEW_SCALE


def _checked(data, items, errors=None):
    """422 with a message per field when a rating or comment is for something not rated on this form, or a rating
    is not a whole number from 1 to 5 (plus any `errors` already found)."""
    item_keys = {item.key for item in items}
    question_keys = {item.question_key for item in items}
    errors = dict(errors or {})
    for key, value in (data.get("ratings") or {}).items():
        if key not in item_keys:
            errors[f"ratings.{key}"] = [NOT_RATED]
        elif value is not None and not _valid_rating(value):
            errors[f"ratings.{key}"] = [RATING_RANGE]
    for key in data.get("comments") or {}:
        if key not in question_keys:
            errors[f"comments.{key}"] = [NOT_RATED]
    if errors:
        abort(422, message="Some of the review could not be saved.", data={"errors": errors})


def check_review_keys(data, items):
    """422 when a rating or comment is for something not rated on this form, or a rating is not 1 to 5 (any reviewer)."""
    _checked(data, items)


def merged(current, changes):
    """`current` ratings or comments with `changes` applied per key (null or blank clears one)."""
    return _merged(current, changes)


def _merged(current, changes):
    merged = dict(current or {})
    for key, value in changes.items():
        if value is None or isinstance(value, str) and not value.strip():
            merged.pop(key, None)
        else:
            merged[key] = value
    return merged


def save_review(user, assignment_id, data):
    """Save part of the manager's review as a draft; nobody but viewers of the project sees it until finalised. The
    assignment's lead saves their own review through the same call."""
    from app.appraisals.leads import services as lead_reviews
    if lead_reviews.is_lead_caller(user, assignment_id):
        return lead_reviews.save(user, assignment_id, data)
    now = form_services.india_now()
    assignment = _locked_for_manager(user, assignment_id)
    if assignment.status not in DRAFT_STATUSES:
        abort(409, message=NOT_REVIEWABLE)
    accepted, answer_errors = _checked_answers(assignment, data.get("answers") or {})
    _checked(data, rating_items(assignment.form, submitted_answers(assignment)), answer_errors)
    if accepted:
        answers.save_draft(assignment, accepted, now)
    review = _review(assignment, MANAGER)
    if review is None:
        review = AppraisalReview(assignment_id=assignment.id, kind=MANAGER, ratings={}, comments={})
        db.session.add(review)
    if "ratings" in data:
        review.ratings = _merged(review.ratings, data["ratings"])
    if "comments" in data:
        review.comments = _merged(review.comments, data["comments"])
    for field in ("summary", "overall_rating", "overall_reason"):
        if field in data:
            setattr(review, field, data[field])
    if "feedback" in data:
        AppraisalFeedbackPoint.query.filter_by(assignment_id=assignment.id).delete()
        db.session.add_all(AppraisalFeedbackPoint(assignment_id=assignment.id, kind=point["kind"], text=point["text"].strip(),
                                                  due_date=point.get("due_date"), position=position)
                           for position, point in enumerate(data["feedback"]))
    review.reviewer_id = user.id
    review.saved_at = now
    db.session.commit()
    return {"savedAt": _india_iso(now)}


# ---- finalising ----------------------------------------------------------------------------

def finalise(user, assignment_id):
    """Finalise when every check passes: the assignment locks, the finaliser, time and suggested score are stored,
    and an event records the overall rating. Returns (the manager's view, the employee's name)."""
    from app.appraisals.mine import services as mine  # the assignment view lives there
    now = form_services.india_now()
    assignment = _locked_for_manager(user, assignment_id)
    if assignment.status not in DRAFT_STATUSES:
        abort(409, message=NOT_FINALISABLE)
    values = submitted_answers(assignment)
    review, feedback = _review(assignment, MANAGER), _feedback(assignment)
    checks = finalise_checks(assignment, review, len(feedback), values)
    if assignment.status == WITH_LEAD:
        abort(409, message=STILL_WITH_LEAD, data={"checks": checks})
    if checks:
        abort(422, message=CHECKS_UNMET, data={"checks": checks})
    suggestion = rules.suggested_score(rating_items(assignment.form, values), review.ratings)
    review.suggested_score = suggestion.value if suggestion else None
    if review.overall_rating is None:
        review.overall_rating = suggestion.rounded
    assignment.status = FINALISED
    assignment.finalised_at = now
    assignment.finalised_by_id = user.id
    events.record("appraisal_finalised", user, project=assignment.project_id, form=assignment.form_id, assignment=assignment,
                  details={"overallRating": review.overall_rating, "suggestedScore": review.suggested_score})
    offshore.revoke_unsubmitted(assignment, offshore.REVOKED_ON_FINALISE)
    db.session.commit()
    notifications.notify("appraisal_finalised", actor=user, assignment=assignment)
    return mine.get_assignment(user, assignment.id), _name(assignment.employee)
