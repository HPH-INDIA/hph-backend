"""Offshore (public): the reviewer's side of a share, reached with no portal session.

Four calls, each taking the link's token in the request body (never in a URL):

- ``open_link``   - the link's state; while the link works, emails a 6-digit code (at most one per minute);
- ``verify_code`` - checks the code and returns a short-lived access secret;
- ``read_review`` - the shared sections and the employee's answers, built from an allow-list;
- ``submit_review`` - stores the one review with a single conditional update.

Security rules (spec section 8), all enforced here:

- An unknown token, a token replaced by a resend, and any malformed request get one identical generic answer
  (``GENERIC``), so the answer never says whether a share exists.
- The code is 6 digits, stored as an HMAC keyed by the server secret and the share, valid for 10 minutes; a new
  code may be sent 60 seconds after the last. Five wrong codes lock the link for 15 minutes. Every counter lives on
  the share row, which is locked while a code is sent or checked so parallel guesses cannot exceed the limit.
- The access secret is 256 random bits, stored as a SHA-256 hash, valid for 60 minutes. Codes and secrets are
  compared in constant time.
- Every step records an event with the reviewer's email as the actor (``events.record`` adds the IP address) and
  ``reviewerName`` in its details for the history panel.

The clock is ``forms.services.india_now`` so tests can move it.
"""
import datetime as dt
import hashlib
import hmac
import re
import secrets

from flask import current_app, render_template
from flask_smorest import abort
from sqlalchemy import update

from app.appraisals import rules
from app.appraisals.answers import services as answers
from app.appraisals.events import services as events
from app.appraisals.forms import services as form_services
from app.appraisals.answers.shapes import AnswerError, check_answer
from app.appraisals.notifications import services as notifications
from app.appraisals.offshore.models import (EXPIRED, LIVE_STATUSES, RECOMMENDATIONS, REVOKED, SUBMITTED,
                                            AppraisalOffshoreAnswer, AppraisalOffshoreShare, share_status)
from app.appraisals.offshore.services import token_hash
from app.extensions import db
from app.mailing.tasks import send_email_task

CODE_TEMPLATE = "appraisal_offshore_code"
CODE_VALID = dt.timedelta(minutes=10)
CODE_SPACING = dt.timedelta(seconds=60)
MAX_WRONG_CODES = 5
LOCK_FOR = dt.timedelta(minutes=15)
ACCESS_VALID = dt.timedelta(minutes=60)
SECRET_BYTES = 32  # 256 bits
MAX_TOKEN_LENGTH = 128
MAX_TEXT = 5000
CODE_PATTERN = re.compile(r"^\d{6}$")

# What the page shows next.
VERIFY = "verify"
LOCKED = "locked"

GENERIC = "This link is not valid. Ask the person who shared it for a new link."
ENDED = {SUBMITTED: "This review has already been submitted.", REVOKED: "This link has been withdrawn.",
         EXPIRED: "This link has expired."}
CODE_FORMAT = "Enter the 6-digit code from the email."
CODE_EXPIRED = "This code has expired. Ask for a new code."
LOCKED_MESSAGE = "Too many wrong codes. This link is locked for 15 minutes."
ACCESS_ENDED = "Your access has timed out. Enter a new code to continue."
REVIEW_PROBLEMS = "Give an overall rating and the strengths you observed."
RATING_NEEDED = "Give an overall rating from 1 to 5."
STRENGTHS_NEEDED = "Write the strengths you observed."
TOO_LONG = f"Keep it to {MAX_TEXT} characters."
UNKNOWN_RECOMMENDATION = "Choose a recommendation from the list."
NOT_A_REVIEWER_QUESTION = "This is not a question for you on this form."


# ---- the generic answer and reading the share ------------------------------------------------

def _not_valid():
    abort(404, message=GENERIC)


def _token(body):
    """The token from a request body, or the generic answer for anything malformed."""
    token = body.get("token") if isinstance(body, dict) else None
    if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_LENGTH:
        _not_valid()
    return token


def _share(body, lock=False):
    """The share the body's token belongs to (locked for update when `lock`), or the generic answer."""
    query = AppraisalOffshoreShare.query.filter_by(token_hash=token_hash(_token(body)))
    if lock:
        query = query.with_for_update()
    share = query.one_or_none()
    if share is None:
        _not_valid()
    return share


def _refuse_if_ended(share, now):
    status = share_status(share, now)
    if status not in LIVE_STATUSES:
        abort(409, message=ENDED[status], data={"state": status})


def _india_iso(moment):
    return moment.astimezone(rules.INDIA).isoformat() if moment is not None else None


def _name(user):
    return f"{user.first_name} {user.last_name}".strip() if user is not None else None


def mask_email(email):
    """The first character, five dots, then the domain: p•••••@example.com."""
    local, _, domain = email.partition("@")
    return f"{local[:1]}•••••@{domain}"


def _record(action, share, **details):
    assignment = share.assignment
    events.record(action, project=assignment.project_id, form=assignment.form_id, assignment=assignment,
                  actor_email=share.reviewer_email,
                  details={"shareId": share.id, "reviewerName": share.reviewer_name, **details})


def _locked(share, now):
    return share.locked_until is not None and now < share.locked_until


# ---- the one-time code -------------------------------------------------------------------

def _code_hash(share, code):
    key = current_app.config["SECRET_KEY"].encode()
    return hmac.new(key, f"offshore-code:{share.id}:{code}".encode(), hashlib.sha256).hexdigest()


def _send_code(share, code):
    """Email the code alone: nothing about the appraisal, who shared it or whose it is."""
    context = {"code": code, "minutes": int(CODE_VALID.total_seconds() // 60)}
    send_email_task.delay(
        recipient=share.reviewer_email,
        subject="Your review code",
        html_body=render_template("mailing/appraisal_offshore_code.html", **context),
        text_body=render_template("mailing/appraisal_offshore_code.txt", **context),
        template_name=CODE_TEMPLATE,
    )


def _gate(share, now, code_sent):
    next_code = share.code_sent_at + CODE_SPACING if share.code_sent_at is not None else now
    return {"state": LOCKED if _locked(share, now) else VERIFY, "email": mask_email(share.reviewer_email),
            "expiresAt": _india_iso(share.expires_at), "codeSent": code_sent, "nextCodeAt": _india_iso(next_code),
            "lockedUntil": _india_iso(share.locked_until) if _locked(share, now) else None}


def open_link(body):
    """The link's state. While it works and is not locked, email a new code unless one went out in the last
    minute. The first open marks the share opened; later codes record a resend."""
    share = _share(body, lock=True)
    now = form_services.india_now()
    status = share_status(share, now)
    if status not in LIVE_STATUSES:
        db.session.rollback()
        return {"state": status}, ENDED[status]
    if _locked(share, now):
        result = _gate(share, now, False)
        db.session.rollback()
        return result, LOCKED_MESSAGE
    if share.code_sent_at is not None and now < share.code_sent_at + CODE_SPACING:
        result = _gate(share, now, False)
        db.session.rollback()
        return result, "A code was sent less than a minute ago. Check your email."
    code = f"{secrets.randbelow(1_000_000):06d}"
    share.code_hash = _code_hash(share, code)
    share.code_expires_at = now + CODE_VALID
    share.code_sent_at = now
    if share.opened_at is None:
        share.opened_at = now
        _record("offshore_link_opened", share)
    else:
        _record("offshore_code_resent", share)
    db.session.commit()
    _send_code(share, code)
    return _gate(share, now, True), f"We sent a 6-digit code to {mask_email(share.reviewer_email)}."


def verify_code(body):
    """Check the code. A wrong one counts; the fifth wrong one locks the link. A right one returns the access
    secret and is used up."""
    share = _share(body, lock=True)
    now = form_services.india_now()
    _refuse_if_ended(share, now)
    if _locked(share, now):
        abort(403, message=LOCKED_MESSAGE, data={"state": LOCKED, "lockedUntil": _india_iso(share.locked_until)})
    code = body.get("code")
    if not isinstance(code, str) or not CODE_PATTERN.match(code):
        abort(422, message=CODE_FORMAT, data={"errors": {"code": [CODE_FORMAT]}})
    if share.code_hash is None or share.code_expires_at is None or now >= share.code_expires_at:
        abort(422, message=CODE_EXPIRED, data={"errors": {"code": [CODE_EXPIRED]}})
    if not hmac.compare_digest(_code_hash(share, code), share.code_hash):
        share.wrong_attempts += 1
        _record("offshore_code_failed", share, attempts=share.wrong_attempts)
        if share.wrong_attempts >= MAX_WRONG_CODES:
            share.locked_until = now + LOCK_FOR
            share.wrong_attempts = 0
            share.code_hash = share.code_expires_at = None
            _record("offshore_link_locked", share, lockedUntil=_india_iso(share.locked_until))
            db.session.commit()
            abort(403, message=LOCKED_MESSAGE, data={"state": LOCKED, "lockedUntil": _india_iso(share.locked_until)})
        left = MAX_WRONG_CODES - share.wrong_attempts
        db.session.commit()
        message = f"That code is not right. You have {left} more {'try' if left == 1 else 'tries'}."
        abort(422, message=message, data={"errors": {"code": [message]}, "attemptsLeft": left})
    secret = secrets.token_urlsafe(SECRET_BYTES)
    share.access_secret_hash = token_hash(secret)
    share.access_expires_at = now + ACCESS_VALID
    share.verified_at = now
    share.code_hash = share.code_expires_at = None
    share.wrong_attempts = 0
    share.locked_until = None
    _record("offshore_code_verified", share)
    db.session.commit()
    return {"secret": secret, "accessExpiresAt": _india_iso(share.access_expires_at)}, "Code confirmed."


# ---- the access secret ---------------------------------------------------------------------

def _require_access(share, body, now):
    secret = body.get("secret")
    stored = share.access_secret_hash
    valid = (isinstance(secret, str) and stored is not None and share.access_expires_at is not None
             and now < share.access_expires_at)
    # Compare even when something above is missing, so a refusal takes the same time either way.
    matches = hmac.compare_digest(token_hash(secret if isinstance(secret, str) else ""), stored or "")
    if not (valid and matches):
        abort(403, message=ACCESS_ENDED, data={"state": VERIFY})


def _authorised(body):
    share = _share(body)
    now = form_services.india_now()
    _refuse_if_ended(share, now)
    _require_access(share, body, now)
    return share, now


# ---- reading -------------------------------------------------------------------------------

def _question(question):
    return {"key": question.key, "type": question.type, "label": question.label, "helpText": question.help_text,
            "settings": question.settings or {}}


def _answer(question, value):
    """An answer as the reviewer may see it: files by name only, never their id, type or size."""
    if question.type == "file":
        return [{"name": ref.get("name")} for ref in value if isinstance(ref, dict)]
    return value


def _reviewer_question(question):
    """A question addressed to the reviewer: what the page needs to ask it, check it and apply its condition. Its
    section is given by key only, so the titles of sections not shared stay private."""
    return {**_question(question), "mandatory": question.mandatory, "condition": question.condition,
            "section": question.section.key}


def shared_content(share):
    """The allow-list of what the reviewer reads: who shared it, the project, the employee, the form's title and
    period, the employee's submitted answers in the shared sections only, and the questions addressed to the reviewer
    (from every section, when the form has any). Nothing else is ever added here."""
    assignment = share.assignment
    form = assignment.form
    version = answers.submitted_version(assignment)
    values = answers.answers_in_force(assignment, version)[0] if version is not None else {}
    shown = {question.key for question, _ in answers.visible_and_required(answers.employee_questions(form), values)}
    chosen = set(share.sections or [])
    sections, given = [], {}
    for section in form.sections:
        if section.key not in chosen:
            continue
        questions = [question for question in section.questions if question.key in shown]
        sections.append({"key": section.key, "title": section.title, "description": section.description,
                         "questions": [_question(question) for question in questions]})
        for question in questions:
            if question.key in values:
                given[question.key] = _answer(question, values[question.key])
    content = {
        "sharedBy": _name(share.shared_by),
        "project": assignment.project.name,
        "employee": _name(assignment.employee),
        "form": {"title": form.title,
                 "period": rules.period_label(form.period_type, form.period_start, form.period_end, form.fy_start_month)},
        "sections": sections,
        "answers": given,
        "expiresAt": _india_iso(share.expires_at),
    }
    reviewer_questions = answers.questions_answered_by(form, answers.OFFSHORE)
    if reviewer_questions:
        content["reviewerQuestions"] = [_reviewer_question(question) for question in reviewer_questions]
    return content


def read_review(body):
    share, _ = _authorised(body)
    return shared_content(share), "Review retrieved."


# ---- submitting ----------------------------------------------------------------------------

def _text(value):
    return value.strip() if isinstance(value, str) else ""


def review_fields(data):
    """The four review fields, checked; each problem has its own message."""
    fields, errors = _review_fields_and_errors(data)
    if errors:
        abort(422, message=REVIEW_PROBLEMS, data={"errors": errors})
    return fields


def _review_fields_and_errors(data):
    errors = {}
    rating = data.get("rating")
    if not isinstance(rating, int) or isinstance(rating, bool) or not 1 <= rating <= 5:
        errors["rating"] = [RATING_NEEDED]
    strengths, improvements = _text(data.get("strengths")), _text(data.get("improvements"))
    if not strengths:
        errors["strengths"] = [STRENGTHS_NEEDED]
    elif len(strengths) > MAX_TEXT:
        errors["strengths"] = [TOO_LONG]
    if len(improvements) > MAX_TEXT:
        errors["improvements"] = [TOO_LONG]
    recommendation = data.get("recommendation") or None
    if recommendation is not None and recommendation not in RECOMMENDATIONS:
        errors["recommendation"] = [UNKNOWN_RECOMMENDATION]
    return {"rating": rating, "strengths": strengths, "improvements": improvements or None,
            "recommendation": recommendation}, errors


def reviewer_answers(share, data):
    """[(question, value)] of the reviewer's answers to the questions addressed to them, each checked against its
    question by the same per-type check as an employee answer; every visible mandatory one must be answered. 422 at
    ``answers.<key>`` (with any problem in the four fields) otherwise."""
    questions = answers.questions_answered_by(share.assignment.form, answers.OFFSHORE)
    incoming = data.get("answers")
    incoming = incoming if isinstance(incoming, dict) else {}
    by_key = {question.key: question for question in questions}
    accepted, errors, values = [], {}, {}
    for key, value in incoming.items():
        question = by_key.get(key)
        if question is None:
            errors[f"answers.{key}"] = [NOT_A_REVIEWER_QUESTION]
            continue
        try:
            check_answer(question, value)
        except AnswerError as error:
            errors[f"answers.{key}"] = [str(error)]
            continue
        if value is not None:
            accepted.append((question, value))
            values[key] = value
    for key, messages in answers.missing(questions, values).items():
        errors.setdefault(f"answers.{key}", messages)
    shown = {question.key for question, _ in answers.visible_and_required(questions, values)}
    return [(question, value) for question, value in accepted if question.key in shown], errors


def submit_review(body):
    """Store the review, with the reviewer's answers to the questions addressed to them. The submitted time is set by
    one conditional update that succeeds only while it is still empty and the share is neither revoked nor expired, so
    of two submits only one is stored; the answers are written in the same transaction."""
    share, now = _authorised(body)
    accepted, answer_errors = reviewer_answers(share, body)
    if answer_errors:
        abort(422, message=REVIEW_PROBLEMS, data={"errors": {**_review_fields_and_errors(body)[1], **answer_errors}})
    fields = review_fields(body)
    share_id = share.id
    stored = db.session.execute(
        update(AppraisalOffshoreShare)
        .where(AppraisalOffshoreShare.id == share_id, AppraisalOffshoreShare.submitted_at.is_(None),
               AppraisalOffshoreShare.revoked_at.is_(None), AppraisalOffshoreShare.expires_at > now)
        .values(submitted_at=now, access_secret_hash=None, access_expires_at=None, **fields)
        .execution_options(synchronize_session=False))
    if stored.rowcount != 1:
        db.session.rollback()
        share = db.session.get(AppraisalOffshoreShare, share_id)
        db.session.refresh(share)
        status = share_status(share, now)
        abort(409, message=ENDED.get(status, ENDED[SUBMITTED]), data={"state": status if status in ENDED else SUBMITTED})
    db.session.add_all(AppraisalOffshoreAnswer(share_id=share_id, question_id=question.id, value=value)
                       for question, value in accepted)
    _record("offshore_review_submitted", share, rating=fields["rating"])
    db.session.commit()
    notifications.notify("offshore_review_submitted", share=share)
    return None, "Thank you. Your review was sent."
