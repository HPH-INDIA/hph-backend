"""Appraisals: the offshore reviewer's public side - opening the emailed link with no session, confirming the
one-time code, reading the shared sections and submitting one review. Every call here is made with no session
cookie, through the same payload encryption as every other call, with the link's token in the request body."""
import datetime as dt
import json
import re
import threading
from uuid import uuid4

import pytest

from app.appraisals.answers.models import AppraisalAnswer
from app.appraisals.assignments.models import AppraisalAssignment
from app.appraisals.events.models import AppraisalEvent
from app.appraisals.forms.models import AppraisalFormQuestion
from app.appraisals.offshore import public_services
from app.appraisals.offshore.models import AppraisalOffshoreShare
from app.extensions import db, mail
from app.mailing.models import EmailLog
from app.sessions.hooks import EXEMPT_PATHS
from tests.conftest import ApiClient
from tests.test_appraisals_assign_send import create_form, login, send, world  # noqa: F401  (world is a fixture)
from tests.test_appraisals_offshore_share import SENT, clock, hashed, revoke, share, token_of  # noqa: F401  (clock is a fixture)

REVIEWER_EMAIL = "priya.menon@example.com"
MASKED = "p•••••@example.com"
TEST_CLIENT_IP = "127.0.0.1"
GENERIC = {"status": 404, "message": "This link is not valid. Ask the person who shared it for a new link.", "data": None}
PATHS = {name: f"/api/appraisals/offshore-review/{name}" for name in ("open", "verify", "view", "submit")}
REVIEW = {"rating": 4, "strengths": "Careful, well-reasoned audits", "improvements": "Turnaround on long charts",
          "recommendation": "continue_current_role"}


def q(key, type_, label, answered_by="employee", mandatory=True, settings=None):
    return {"key": key, "type": type_, "label": label, "helpText": None, "mandatory": mandatory,
            "answeredBy": answered_by, "weight": 1, "settings": settings or {}, "condition": None}


QUARTER = [q("q_best", "long", "Your best work this quarter")]
GROWTH = [q("q_next", "long", "What you want to learn next"),
          q("q_evidence", "file", "Certificates", mandatory=False, settings={"kinds": ["pdf"], "maxFiles": 2}),
          q("q_notes", "long", "Manager notes", answered_by="manager")]
ANSWERS = {"q_best": "A private answer about the audit backlog", "q_next": "Risk adjustment coding"}
FILE_REF = {"id": 987654, "name": "certificate.pdf", "contentType": "application/pdf", "size": 2048}
MANAGER_SECRETS = {"ratings": {"q_best": 4, "q_next": 3}, "comments": {"q_next": "Manager-only remark about speed"},
                   "summary": "Private manager summary", "feedback": [{"kind": "strength", "text": "Private strength"}]}


@pytest.fixture
def shared(app, world):  # noqa: F811
    """coder_a's submitted appraisal (two sections; the second has a file answer and a manager question), shared
    with one reviewer; coder_b has the same form and has submitted too."""
    manager = login(app, world, "manager")
    form = create_form(manager, world["project"])
    first = form["sections"][0]["key"]
    status, body = manager._write("put", f"/api/appraisals/forms/{form['id']}", {
        "title": "Coder quarterly review", "description": None,
        "sections": [{"key": first, "title": "Your quarter", "questions": QUARTER},
                     {"key": "s_growth", "title": "Growth", "questions": GROWTH}]})
    assert status == 200, body
    users = world["users"]
    assert send(manager, form, [users["coder_a"], users["coder_b"]])[0] == 200
    rows = {row.employee_id: row.id for row in AppraisalAssignment.query.filter_by(form_id=form["id"])}
    for name, answers in (("coder_a", ANSWERS), ("coder_b", {"q_best": "Another employee's answer", "q_next": "Other"})):
        employee = login(app, world, name)
        assignment_id = rows[users[name].id]
        assert employee.patch(f"/api/appraisals/assignments/{assignment_id}/answers", {"answers": answers})[0] == 200
        assert employee.post(f"/api/appraisals/assignments/{assignment_id}/submit", {})[0] == 200
    assignment_id = rows[users["coder_a"].id]
    question = AppraisalFormQuestion.query.filter_by(form_id=form["id"], key="q_evidence").one()
    assignment = db.session.get(AppraisalAssignment, assignment_id)
    db.session.add(AppraisalAnswer(assignment_id=assignment_id, question_id=question.id,
                                   version=assignment.answer_version, value=[FILE_REF]))
    db.session.commit()
    status, body = manager.patch(f"/api/appraisals/assignments/{assignment_id}/review", MANAGER_SECRETS)
    assert status == 200, body
    status, body = share(manager, assignment_id, [first, "s_growth"])
    assert status == 201, body
    return {"id": assignment_id, "manager": manager, "first": first, "share": body["data"]["share"]["id"],
            "token": token_of(body["data"]["link"]), "app": app, "world": world}


class Public(ApiClient):
    """A browser with no session. Each request runs in its own app context, as in production: the tests' shared
    context would otherwise carry `g.session` over from a signed-in request."""

    def __init__(self, app):
        super().__init__(app.test_client())
        self.app = app

    def get(self, path):
        with self.app.app_context():
            return super().get(path)

    def _write(self, method, path, body):
        with self.app.app_context():
            return super()._write(method, path, body)


def public(app):
    return Public(app)


def call(app, name, body):
    return public(app).post(PATHS[name], body)


def open_link(app, token):
    """Open the link; returns (status, body, code emailed or None)."""
    with mail.record_messages() as outbox:
        status, body = call(app, "open", {"token": token})
    codes = [message for message in outbox if message.subject == "Your review code"]
    assert len(codes) <= 1
    code = re.search(r"\b(\d{6})\b", codes[0].body).group(1) if codes else None
    return status, body, code


def verify(app, token, code):
    return call(app, "verify", {"token": token, "code": code})


def unlock(shared):
    """Open the link and confirm the code; returns the access secret."""
    _, _, code = open_link(shared["app"], shared["token"])
    status, body = verify(shared["app"], shared["token"], code)
    assert status == 200, body
    return body["data"]["secret"]


def view(shared, secret):
    return call(shared["app"], "view", {"token": shared["token"], "secret": secret})


def submit(shared, secret, **review):
    return call(shared["app"], "submit", {"token": shared["token"], "secret": secret, **REVIEW, **review})


def stored(share_id):
    db.session.expire_all()
    return db.session.get(AppraisalOffshoreShare, share_id)


def events(shared, action):
    db.session.expire_all()
    return AppraisalEvent.query.filter_by(assignment_id=shared["id"], action=action).order_by(AppraisalEvent.id).all()


def assert_reviewer_event(event, **details):
    assert event.actor_kind == "offshore" and event.actor_id is None
    assert event.actor_email == REVIEWER_EMAIL
    assert event.ip_address == TEST_CLIENT_IP
    assert event.details["reviewerName"] == "Priya Menon"
    for key, value in details.items():
        assert event.details[key] == value, key


def wrong(code):
    return f"{(int(code) + 1) % 1_000_000:06d}"


# ---- public, encrypted, token in the body ---------------------------------------------------

def test_the_four_calls_are_exempt_from_the_session_by_exact_path_and_post_only(app, shared):
    for path in PATHS.values():
        assert (path, "POST") in EXEMPT_PATHS
        assert (path, "GET") not in EXEMPT_PATHS
        status, _ = public(app).get(path)
        assert status == 401
    # The token never travels in a URL: no public rule has a path parameter.
    rules = [rule for rule in app.url_map.iter_rules() if rule.rule.startswith("/api/appraisals/offshore-review/")]
    assert sorted(rule.rule for rule in rules) == sorted(PATHS.values())
    assert all(not rule.arguments for rule in rules)


def test_the_page_works_with_no_session_and_keeps_payload_encryption(app, shared):
    client = app.test_client()
    response = client.post(PATHS["open"], data=json.dumps({"token": shared["token"]}),
                           headers={"Content-Type": "application/json", "Origin": "http://localhost:5173"})
    assert response.status_code == 400  # a plaintext body is refused, as everywhere
    status, body, code = open_link(app, shared["token"])
    assert status == 200, body
    assert code is not None


def test_a_foreign_origin_is_refused(app, shared):
    client = public(app)
    response = client.client.post(PATHS["open"], headers={"Origin": "https://evil.example.com"})
    assert response.status_code == 403


def test_unknown_resent_and_malformed_requests_all_get_one_generic_answer(app, shared):
    old = shared["token"]
    status, body = shared["manager"].post(f"/api/appraisals/offshore-shares/{shared['share']}/resend", {})
    assert status == 200, body
    bodies = [{"token": old}, {"token": uuid4().hex + uuid4().hex}, {}, {"token": 12345}, {"token": None},
              {"token": ""}, {"token": ["x"]}, {"token": "x" * 5000}, ["not", "an", "object"], {"token": {"a": 1}}]
    before = EmailLog.query.filter_by(template_name="appraisal_offshore_code").count()
    for name in PATHS:
        for body_ in bodies:
            extra = {} if not isinstance(body_, dict) else {"code": "123456", "secret": "s" * 43, **REVIEW}
            payload = body_ if not isinstance(body_, dict) else {**extra, **body_}
            assert public(app).post(PATHS[name], payload) == (404, GENERIC), (name, body_)
        assert public(app).post(PATHS[name], None) == (404, GENERIC), name
    assert EmailLog.query.filter_by(template_name="appraisal_offshore_code").count() == before


# ---- opening the link and the code ---------------------------------------------------------

def test_opening_emails_a_code_and_shows_the_masked_address_and_expiry(app, shared):
    logged_before = EmailLog.query.filter_by(template_name="appraisal_offshore_code").count()
    status, body, code = open_link(app, shared["token"])
    assert status == 200, body
    data = body["data"]
    assert data == {"state": "verify", "email": MASKED, "expiresAt": "2026-12-15T10:00:00+05:30", "codeSent": True,
                    "nextCodeAt": "2026-12-08T10:01:00+05:30", "lockedUntil": None}
    assert re.fullmatch(r"\d{6}", code)
    row = stored(shared["share"])
    assert row.opened_at is not None and row.code_hash and code not in row.code_hash
    assert row.code_expires_at == SENT + dt.timedelta(minutes=10)
    logged = EmailLog.query.filter_by(template_name="appraisal_offshore_code").order_by(EmailLog.id).all()
    assert len(logged) == logged_before + 1 and logged[-1].recipient == REVIEWER_EMAIL
    [event] = events(shared, "offshore_link_opened")
    assert_reviewer_event(event, shareId=shared["share"])
    # The share now reads as opened on the manager's card.
    status, body = shared["manager"].get(f"/api/appraisals/assignments/{shared['id']}/offshore-shares")
    assert body["data"]["items"][0]["status"] == "opened"


def test_the_code_email_carries_the_code_and_nothing_about_the_appraisal(app, shared, world):
    with mail.record_messages() as outbox:
        call(app, "open", {"token": shared["token"]})
    [message] = outbox
    assert message.recipients == [REVIEWER_EMAIL]
    code = re.search(r"\b(\d{6})\b", message.body).group(1)
    for text in (message.body, message.html):
        assert code in text and "10 minutes" in text
        for private in (ANSWERS["q_best"], "Coder quarterly review", "Your quarter", "Growth", shared["token"],
                        world["users"]["coder_a"].last_name, world["users"]["manager"].last_name, world["project"].name):
            assert private not in text


def test_a_new_code_can_be_requested_after_60_seconds_and_replaces_the_old_one(app, shared, clock):
    _, _, first = open_link(app, shared["token"])
    clock.now = SENT + dt.timedelta(seconds=59)
    status, body, again = open_link(app, shared["token"])
    assert status == 200 and again is None
    assert body["data"]["codeSent"] is False and body["data"]["nextCodeAt"] == "2026-12-08T10:01:00+05:30"
    clock.now = SENT + dt.timedelta(seconds=60)
    status, body, second = open_link(app, shared["token"])
    assert status == 200 and second is not None and body["data"]["codeSent"] is True
    if second != first:
        assert verify(app, shared["token"], first)[0] == 422
    assert verify(app, shared["token"], second)[0] == 200
    assert len(events(shared, "offshore_link_opened")) == 1
    [resent] = events(shared, "offshore_code_resent")
    assert_reviewer_event(resent, shareId=shared["share"])


def test_a_correct_code_gives_an_access_secret_stored_only_as_a_hash(app, shared, clock):
    _, _, code = open_link(app, shared["token"])
    clock.now = SENT + dt.timedelta(minutes=2)
    status, body = verify(app, shared["token"], code)
    assert status == 200, body
    secret = body["data"]["secret"]
    assert len(secret) >= 43 and body["data"]["accessExpiresAt"] == "2026-12-08T11:02:00+05:30"
    row = stored(shared["share"])
    assert row.access_secret_hash == hashed(secret) and row.verified_at is not None
    assert row.code_hash is None  # a code works once
    [event] = events(shared, "offshore_code_verified")
    assert_reviewer_event(event, shareId=shared["share"])
    assert verify(app, shared["token"], code)[0] == 422


def test_a_wrong_code_shows_a_message_and_records_an_event(app, shared):
    _, _, code = open_link(app, shared["token"])
    status, body = verify(app, shared["token"], wrong(code))
    assert status == 422, body
    assert body["data"]["errors"] == {"code": ["That code is not right. You have 4 more tries."]}
    assert stored(shared["share"]).wrong_attempts == 1
    [event] = events(shared, "offshore_code_failed")
    assert_reviewer_event(event, shareId=shared["share"], attempts=1)


@pytest.mark.parametrize("code", ["12345", "1234567", "abcdef", "", 123456])
def test_a_code_that_is_not_six_digits_is_refused_without_counting(app, shared, code):
    open_link(app, shared["token"])
    status, body = verify(app, shared["token"], code)
    assert status == 422, body
    assert body["data"]["errors"] == {"code": ["Enter the 6-digit code from the email."]}
    assert stored(shared["share"]).wrong_attempts == 0


def test_five_wrong_codes_lock_the_link_for_15_minutes(app, shared, clock):
    _, _, code = open_link(app, shared["token"])
    for attempt in range(4):
        assert verify(app, shared["token"], wrong(code))[0] == 422
    status, body = verify(app, shared["token"], wrong(code))
    assert status == 403, body
    assert body["message"] == "Too many wrong codes. This link is locked for 15 minutes."
    assert body["data"] == {"state": "locked", "lockedUntil": "2026-12-08T10:15:00+05:30"}
    # Even the right code is refused while locked, and opening sends no code.
    clock.now = SENT + dt.timedelta(minutes=14, seconds=59)
    assert verify(app, shared["token"], code)[0] == 403
    status, body, again = open_link(app, shared["token"])
    assert status == 200 and again is None
    assert body["data"]["state"] == "locked" and body["data"]["lockedUntil"] == "2026-12-08T10:15:00+05:30"
    assert len(events(shared, "offshore_code_failed")) == 5
    [locked] = events(shared, "offshore_link_locked")
    assert_reviewer_event(locked, shareId=shared["share"], lockedUntil="2026-12-08T10:15:00+05:30")
    # After 15 minutes a new code is sent and works.
    clock.now = SENT + dt.timedelta(minutes=15)
    status, body, fresh = open_link(app, shared["token"])
    assert body["data"]["state"] == "verify" and fresh is not None
    assert verify(app, shared["token"], fresh)[0] == 200


def test_requesting_new_codes_does_not_reset_the_wrong_code_count(app, shared, clock):
    _, _, code = open_link(app, shared["token"])
    for attempt in range(4):
        verify(app, shared["token"], wrong(code))
    clock.now = SENT + dt.timedelta(minutes=2)
    _, _, code = open_link(app, shared["token"])
    assert verify(app, shared["token"], wrong(code))[0] == 403


def test_a_code_expires_after_10_minutes(app, shared, clock):
    _, _, code = open_link(app, shared["token"])
    clock.now = SENT + dt.timedelta(minutes=10)
    status, body = verify(app, shared["token"], code)
    assert status == 422, body
    assert body["data"]["errors"] == {"code": ["This code has expired. Ask for a new code."]}
    assert stored(shared["share"]).wrong_attempts == 0


def test_verifying_before_any_code_was_sent_asks_for_a_new_code(app, shared):
    status, body = verify(app, shared["token"], "123456")
    assert status == 422 and body["data"]["errors"] == {"code": ["This code has expired. Ask for a new code."]}


# ---- what the reviewer reads ---------------------------------------------------------------

VIEW_KEYS = {"sharedBy", "project", "employee", "form", "sections", "answers", "expiresAt"}
FORM_KEYS = {"title", "period"}
SECTION_KEYS = {"key", "title", "description", "questions"}
QUESTION_KEYS = {"key", "type", "label", "helpText", "settings"}
FILE_KEYS = {"name"}
# Added only when the form has questions answered by the offshore reviewer: those questions, from every section, each
# with what the page needs to ask and check it (see tests/test_appraisals_answered_by.py).
REVIEWER_VIEW_KEYS = VIEW_KEYS | {"reviewerQuestions"}
REVIEWER_QUESTION_KEYS = QUESTION_KEYS | {"mandatory", "condition", "section"}


def test_the_view_holds_only_the_allowed_keys_and_the_shared_sections(app, shared, world):
    manager = shared["manager"]
    status, body = manager.post(f"/api/appraisals/offshore-shares/{shared['share']}/revoke", {})
    assert status == 200
    status, body = share(manager, shared["id"], ["s_growth"])
    shared = {**shared, "token": token_of(body["data"]["link"])}
    status, body = view(shared, unlock(shared))
    assert status == 200, body
    data = body["data"]
    assert set(data) == VIEW_KEYS
    assert set(data["form"]) == FORM_KEYS
    users = world["users"]
    assert data["sharedBy"] == f"{users['manager'].first_name} {users['manager'].last_name}"
    assert data["project"] == world["project"].name
    assert data["employee"] == f"{users['coder_a'].first_name} {users['coder_a'].last_name}"
    assert data["form"]["title"] == "Coder quarterly review" and data["form"]["period"]
    assert data["expiresAt"] == "2026-12-15T10:00:00+05:30"
    [section] = data["sections"]
    assert set(section) == SECTION_KEYS and section["key"] == "s_growth"
    # Employee questions only; the manager's question is not on the page.
    assert [question["key"] for question in section["questions"]] == ["q_next", "q_evidence"]
    for question in section["questions"]:
        assert set(question) == QUESTION_KEYS
    assert set(data["answers"]) == {"q_next", "q_evidence"}
    assert data["answers"]["q_next"] == ANSWERS["q_next"]
    assert data["answers"]["q_evidence"] == [{"name": "certificate.pdf"}]
    assert all(set(ref) == FILE_KEYS for ref in data["answers"]["q_evidence"])
    text = json.dumps(data)
    for private in (ANSWERS["q_best"], "Your quarter", "Manager notes", "Manager-only remark about speed",
                    "Private manager summary", "Private strength", "Another employee's answer", str(FILE_REF["id"]),
                    users["coder_b"].last_name, REVIEWER_EMAIL):
        assert private not in text, private


def test_reading_needs_the_access_secret_from_the_code(app, shared, clock):
    secret = unlock(shared)
    for bad in (None, "", "x" * 43, secret[:-1], 42):
        status, body = view(shared, bad)
        assert status == 403, (bad, body)
        assert body["data"] == {"state": "verify"}
    assert view(shared, secret)[0] == 200
    clock.now = SENT + dt.timedelta(minutes=60)
    status, body = view(shared, secret)
    assert status == 403 and body["message"] == "Your access has timed out. Enter a new code to continue."


# ---- submitting ----------------------------------------------------------------------------

def test_the_review_is_stored_once_and_the_manager_sees_it(app, shared, clock):
    secret = unlock(shared)
    clock.now = SENT + dt.timedelta(minutes=5)
    status, body = submit(shared, secret)
    assert status == 200, body
    assert body["message"] == "Thank you. Your review was sent."
    row = stored(shared["share"])
    assert row.submitted_at == SENT + dt.timedelta(minutes=5)
    assert (row.rating, row.strengths, row.improvements, row.recommendation) == tuple(REVIEW.values())
    assert row.access_secret_hash is None
    [event] = events(shared, "offshore_review_submitted")
    assert_reviewer_event(event, shareId=shared["share"], rating=4)
    status, body = shared["manager"].get(f"/api/appraisals/assignments/{shared['id']}/offshore-shares")
    [item] = body["data"]["items"]
    assert item["status"] == "submitted" and item["review"] == REVIEW
    # The link is now closed.
    assert submit(shared, secret) == (409, {"status": 409, "message": "This review has already been submitted.",
                                             "data": {"state": "submitted"}})
    status, body, code = open_link(app, shared["token"])
    assert status == 200 and body["data"] == {"state": "submitted"} and code is None
    assert view(shared, secret)[0] == 409
    assert verify(app, shared["token"], "123456")[0] == 409


def test_improvements_and_recommendation_are_optional(app, shared):
    status, body = submit(shared, unlock(shared), improvements="  ", recommendation=None)
    assert status == 200, body
    row = stored(shared["share"])
    assert row.improvements is None and row.recommendation is None


@pytest.mark.parametrize("change, field, message", [
    ({"rating": None}, "rating", "Give an overall rating from 1 to 5."),
    ({"rating": 6}, "rating", "Give an overall rating from 1 to 5."),
    ({"rating": "4"}, "rating", "Give an overall rating from 1 to 5."),
    ({"strengths": "   "}, "strengths", "Write the strengths you observed."),
    ({"strengths": None}, "strengths", "Write the strengths you observed."),
    ({"strengths": "x" * 5001}, "strengths", "Keep it to 5000 characters."),
    ({"improvements": "x" * 5001}, "improvements", "Keep it to 5000 characters."),
    ({"recommendation": "promote"}, "recommendation", "Choose a recommendation from the list."),
])
def test_a_missing_or_wrong_field_is_refused_with_its_message(app, shared, change, field, message):
    status, body = submit(shared, unlock(shared), **change)
    assert status == 422, body
    assert body["message"] == "Give an overall rating and the strengths you observed."
    assert body["data"]["errors"][field] == [message]
    assert stored(shared["share"]).submitted_at is None


def test_submitting_needs_the_access_secret(app, shared):
    unlock(shared)
    status, body = submit(shared, "x" * 43)
    assert status == 403 and body["data"] == {"state": "verify"}
    assert stored(shared["share"]).submitted_at is None


def test_two_submits_at_the_same_moment_store_exactly_one_review(app, shared, monkeypatch):
    """Both requests pass every check on their own reads, then wait for each other at a barrier placed just before
    the conditional update, so both race to write a share whose submitted time each saw empty."""
    secret = unlock(shared)
    barrier = threading.Barrier(2, timeout=15)
    checked = public_services.review_fields

    def both_checked(data):
        fields = checked(data)
        barrier.wait()
        return fields

    monkeypatch.setattr(public_services, "review_fields", both_checked)
    results = []

    def reviewer(strengths):
        with app.app_context():
            results.append(submit(shared, secret, strengths=strengths))

    threads = [threading.Thread(target=reviewer, args=(text,)) for text in ("First reviewer text", "Second reviewer text")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    statuses = sorted(status for status, _ in results)
    assert statuses == [200, 409], results
    row = stored(shared["share"])
    winner = next(body for status, body in results if status == 200)
    assert winner["message"] == "Thank you. Your review was sent."
    assert row.strengths in ("First reviewer text", "Second reviewer text")
    assert len(events(shared, "offshore_review_submitted")) == 1


# ---- withdrawn and expired links -----------------------------------------------------------

def test_a_revoked_link_says_it_was_withdrawn(app, shared):
    secret = unlock(shared)
    assert revoke(shared["manager"], shared["share"])[0] == 200
    status, body, code = open_link(app, shared["token"])
    assert status == 200 and body["data"] == {"state": "revoked"} and code is None
    for name, payload in (("verify", {"code": "123456"}), ("view", {"secret": secret}), ("submit", {"secret": secret, **REVIEW})):
        status, body = call(app, name, {"token": shared["token"], **payload})
        assert status == 409 and body["data"] == {"state": "revoked"}, name
        assert body["message"] == "This link has been withdrawn."
    assert stored(shared["share"]).submitted_at is None


def test_an_expired_link_says_it_has_expired(app, shared, clock):
    secret = unlock(shared)
    clock.now = SENT + dt.timedelta(days=7)
    status, body, code = open_link(app, shared["token"])
    assert status == 200 and body["data"] == {"state": "expired"} and code is None
    status, body = submit(shared, secret)
    assert status == 409 and body["data"] == {"state": "expired"} and body["message"] == "This link has expired."
    assert stored(shared["share"]).submitted_at is None


def test_a_resent_link_is_unknown_and_the_new_one_starts_over(app, shared):
    unlock(shared)
    status, body = shared["manager"].post(f"/api/appraisals/offshore-shares/{shared['share']}/resend", {})
    assert open_link(app, shared["token"])[:2] == (404, GENERIC)
    status, body, code = open_link(app, token_of(body["data"]["link"]))
    assert status == 200 and body["data"]["state"] == "verify" and code is not None


def test_every_reviewer_action_is_an_offshore_entry_in_the_history(app):
    from app.appraisals.events.history import ACTION_CLASSES, OFFSHORE
    for action in ("offshore_link_opened", "offshore_code_resent", "offshore_code_failed", "offshore_link_locked",
                   "offshore_code_verified", "offshore_review_submitted"):
        assert ACTION_CLASSES[action] == OFFSHORE, action
