"""Appraisals: the lead review. With lead review on, a first submission goes to the lead the employee reports to; the
lead sees their team, rates and comments on each answer, writes a summary for the manager and sends it on. The manager
sees the lead's input once sent, can skip the step with a reason, and cannot request changes or finalise meanwhile."""
import datetime as dt
import json

import pytest

from app.appraisals.assignments.models import AppraisalAssignment
from app.appraisals.events.models import AppraisalEvent
from app.appraisals.forms import services as form_services
from app.appraisals.reviews.models import AppraisalReview
from app.encryption.passwords import hash_password
from app.extensions import db
from app.users.models import User
from tests.test_appraisals_assign_send import PASSWORD, create_form, login, send, world  # noqa: F401  (world is a fixture)
from tests.test_appraisals_review import ANSWERS, QUESTIONS

INDIA = dt.timezone(dt.timedelta(hours=5, minutes=30))
SENT = dt.datetime(2026, 12, 8, 10, 0, tzinfo=INDIA)
LEAD_COMPLETE = {
    "ratings": {"q_rate": 4, "q_best": 3, "q_grid:r_1": 4, "q_grid:r_2": 3, "q_grid:r_3": 4},
    "comments": {"q_best": "Owned the backlog end to end."},
    "summary": "Ready for more audit work.",
}
MANAGER_SECRET = "Manager-only remark"


class Clock:
    now = SENT


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    Clock.now = SENT
    monkeypatch.setattr(form_services, "india_now", lambda: Clock.now)
    return Clock


def _user(world, name, role, *, active=True, reports_to=None):
    token = world["project"].name.split("-")[-1]
    user = User(email=f"asn-{token}-{name}@example.com", first_name="Asn", last_name=f"{name}{token}", emp_id=f"ASN-{token}-{name}",
                role_id=world["roles"][role].id, project_id=world["project"].id, password_hash=hash_password(PASSWORD),
                first_login=False, is_active=active, reports_to_id=reports_to.id if reports_to else None)
    db.session.add(user)
    db.session.flush()
    world["users"][name] = user
    return user


@pytest.fixture
def team(app, world):  # noqa: F811
    """coder_a and coder_b report to `lead`; coder_late reports to an inactive lead; qc reports to nobody; `lead` reports
    to `lead_two`, so their own submission would go to a lead if leads were routed."""
    users = world["users"]
    lead_two = _user(world, "lead_two", "lead")
    gone_lead = _user(world, "gone_lead", "lead", active=False)
    users["coder_a"].reports_to_id = users["lead"].id
    users["coder_b"].reports_to_id = users["lead"].id
    users["coder_late"].reports_to_id = gone_lead.id
    users["lead"].reports_to_id = lead_two.id
    db.session.commit()
    return world


def url(assignment_id, tail=""):
    return f"/api/appraisals/assignments/{assignment_id}{tail}"


def sent_form(app, world, names, lead_review=True):
    """A form with the review questions and lead review on, sent to `names`; returns (manager client, form, {name: id})."""
    manager = login(app, world, "manager")
    form = create_form(manager, world["project"])
    status, body = manager._write("put", f"/api/appraisals/forms/{form['id']}", {
        "title": "Coder quarterly review", "description": None, "leadReview": lead_review,
        "sections": [{"key": form["sections"][0]["key"], "title": "Your quarter", "questions": QUESTIONS}]})
    assert status == 200, body
    users = world["users"]
    status, body = send(manager, form, [users[name] for name in names])
    assert status == 200, body
    rows = {row.employee_id: row.id for row in AppraisalAssignment.query.filter_by(form_id=form["id"])}
    return manager, form, {name: rows[users[name].id] for name in names}


def submit(app, world, name, assignment_id):
    client = login(app, world, name)
    assert client.patch(url(assignment_id, "/answers"), {"answers": ANSWERS})[0] == 200
    status, body = client.post(url(assignment_id, "/submit"), {})
    assert status == 200, body
    return client


def stored(assignment_id):
    db.session.expire_all()
    return db.session.get(AppraisalAssignment, assignment_id)


# ---- routing a first submission --------------------------------------------------------------

def test_a_submission_from_someone_who_reports_to_an_active_lead_goes_to_that_lead(app, team):
    _, _, ids = sent_form(app, team, ["coder_a"])
    employee = submit(app, team, "coder_a", ids["coder_a"])
    assignment = stored(ids["coder_a"])
    assert assignment.status == "with_lead"
    assert assignment.lead_id == team["users"]["lead"].id
    # The employee still sees "Submitted".
    assert employee.get(url(ids["coder_a"]))[1]["data"]["status"] == "submitted"


@pytest.mark.parametrize("name", ["qc", "coder_late", "lead"])
def test_a_submission_with_no_active_lead_or_from_a_lead_goes_straight_to_the_manager(app, team, name):
    _, _, ids = sent_form(app, team, [name])
    submit(app, team, name, ids[name])
    assignment = stored(ids[name])
    assert (assignment.status, assignment.lead_id) == ("submitted", None)


def test_with_lead_review_off_a_submission_goes_straight_to_the_manager(app, team):
    _, _, ids = sent_form(app, team, ["coder_a"], lead_review=False)
    submit(app, team, "coder_a", ids["coder_a"])
    assert (stored(ids["coder_a"]).status, stored(ids["coder_a"]).lead_id) == ("submitted", None)


def test_a_lead_in_another_project_is_not_a_lead_for_this_form(app, team):
    users = team["users"]
    users["lead_two"].project_id = team["other"].id
    users["qc"].reports_to_id = users["lead_two"].id
    db.session.commit()
    _, _, ids = sent_form(app, team, ["qc"])
    submit(app, team, "qc", ids["qc"])
    assert stored(ids["qc"]).status == "submitted"


# ---- what the lead reads -----------------------------------------------------------------------

# Everything a lead's read of a team member's assignment may contain. A field added to the assignment view that is not
# listed here (for example the manager's review, admin comments, offshore reviews or unfiltered history) fails this test.
LEAD_VIEW_KEYS = {
    # the assignment and the form
    "id", "formId", "title", "period", "sentBy", "sentAt", "deadline", "daysLeft", "daysLeftLabel", "overdue", "status",
    "submittedAt", "form", "sections", "answers", "savedAt", "answerVersion", "canEdit", "openQuestions",
    # whether the form is closed
    "closed",
    # the lead's own review
    "employee", "leadReview", "canLeadReview", "leadSendChecks", "sendsTo",
    # whether the team member has since been deactivated, moved or left: people data a lead already has
    "employeeChange",
}
LEAD_REVIEW_KEYS = {"ratings", "comments", "summary", "savedAt", "sentAt"}


@pytest.fixture
def with_lead(app, team):
    """coder_a has submitted and is with `lead`; coder_b (also in the team) has not submitted; qc submitted straight to
    the manager."""
    manager, form, ids = sent_form(app, team, ["coder_a", "coder_b", "qc"])
    employee = submit(app, team, "coder_a", ids["coder_a"])
    submit(app, team, "qc", ids["qc"])
    return {**ids, "manager": manager, "form": form, "employee": employee, "lead": login(app, team, "lead")}


def view(client, assignment_id):
    status, body = client.get(url(assignment_id))
    assert status == 200, body
    return body["data"]


def test_the_lead_opens_a_submitted_form_of_their_team_with_only_what_a_lead_may_see(app, team, with_lead):
    data = view(with_lead["lead"], with_lead["coder_a"])
    assert set(data) <= LEAD_VIEW_KEYS, set(data) - LEAD_VIEW_KEYS
    assert set(data["leadReview"]) == LEAD_REVIEW_KEYS
    assert data["status"] == "with_lead" and data["answers"] == ANSWERS
    assert data["canLeadReview"] is True and data["canEdit"] is False
    assert data["employee"]["name"] == f"Asn {team['users']['coder_a'].last_name}"
    assert data["leadReview"] == {"ratings": {}, "comments": {}, "summary": None, "savedAt": None, "sentAt": None}
    assert [check["code"] for check in data["leadSendChecks"]] == ["unrated"]
    assert data["sendsTo"] == f"Asn {team['users']['manager'].last_name}"


def test_the_lead_never_sees_the_managers_draft_review(app, team, with_lead):
    status, _ = with_lead["manager"].patch(url(with_lead["coder_a"], "/review"), {
        "ratings": {"q_rate": 2}, "comments": {"q_rate": MANAGER_SECRET}, "summary": MANAGER_SECRET,
        "feedback": [{"kind": "strength", "text": MANAGER_SECRET}]})
    assert status == 200
    text = json.dumps(view(with_lead["lead"], with_lead["coder_a"]))
    assert MANAGER_SECRET not in text and "finaliseChecks" not in text and "suggestedScore" not in text


@pytest.mark.parametrize("who, target", [
    ("lead", "coder_b"),       # in the team but not submitted yet
    ("lead", "qc"),            # submitted, but not in the team
    ("lead_two", "coder_a"),   # another lead
])
def test_a_lead_cannot_open_an_assignment_outside_their_team_or_before_it_is_submitted(app, team, with_lead, who, target):
    status, body = login(app, team, who).get(url(with_lead[target]))
    assert status == 403, body


def test_a_lead_cannot_change_answers_request_changes_or_finalise(app, team, with_lead):
    lead = with_lead["lead"]
    assert lead.patch(url(with_lead["coder_a"], "/answers"), {"answers": {"q_best": "Edited"}})[0] == 403
    assert lead.post(url(with_lead["coder_a"], "/submit"), {})[0] == 403
    assert lead.post(url(with_lead["coder_a"], "/finalise"), {})[0] == 403
    assert lead.post(url(with_lead["coder_a"], "/request-changes"), {"questionKeys": ["q_best"], "message": "Redo"})[0] in (403, 404, 405)


# ---- the lead's draft and sending it -------------------------------------------------------------

def save_lead(client, assignment_id, review):
    return client.patch(url(assignment_id, "/review"), review)


def send_lead(client, assignment_id):
    return client.post(url(assignment_id, "/lead-review/send"), {})


def test_the_lead_saves_ratings_comments_and_a_summary_as_a_draft(app, team, with_lead, clock):
    clock.now = SENT + dt.timedelta(hours=1)
    status, body = save_lead(with_lead["lead"], with_lead["coder_a"], LEAD_COMPLETE)
    assert status == 200, body
    assert body["message"] == "" and body["data"]["savedAt"] == "2026-12-08T11:00:00+05:30"
    review = view(with_lead["lead"], with_lead["coder_a"])["leadReview"]
    assert (review["ratings"], review["comments"], review["summary"]) == (
        LEAD_COMPLETE["ratings"], LEAD_COMPLETE["comments"], LEAD_COMPLETE["summary"])
    # Partial per key; null clears one.
    save_lead(with_lead["lead"], with_lead["coder_a"], {"ratings": {"q_best": None}, "comments": {"q_best": None}})
    review = view(with_lead["lead"], with_lead["coder_a"])["leadReview"]
    assert "q_best" not in review["ratings"] and review["comments"] == {}
    # The lead's draft is the lead's review, not the manager's.
    stored_review = AppraisalReview.query.filter_by(assignment_id=with_lead["coder_a"]).one()
    assert (stored_review.kind, stored_review.reviewer_id) == ("lead", team["users"]["lead"].id)


@pytest.mark.parametrize("review, field", [
    ({"ratings": {"q_rate": 6}}, "ratings.q_rate"),
    ({"ratings": {"q_file": 3}}, "ratings.q_file"),
    ({"comments": {"q_unknown": "Hi"}}, "comments.q_unknown"),
    ({"overallRating": 4}, "overallRating"),
    ({"overallReason": "Because"}, "overallReason"),
    ({"feedback": [{"kind": "strength", "text": "Hi"}]}, "feedback"),
])
def test_a_lead_review_of_the_wrong_shape_is_refused_at_its_field(app, team, with_lead, review, field):
    status, body = save_lead(with_lead["lead"], with_lead["coder_a"], review)
    assert status == 422, body
    assert field in json.dumps(body)


def test_another_lead_cannot_save_or_send_this_review(app, team, with_lead):
    other = login(app, team, "lead_two")
    assert save_lead(other, with_lead["coder_a"], {"ratings": {"q_rate": 4}})[0] == 403
    assert send_lead(other, with_lead["coder_a"])[0] == 403


def test_send_is_refused_until_every_item_is_rated_and_says_how_many_are_left(app, team, with_lead):
    status, body = send_lead(with_lead["lead"], with_lead["coder_a"])
    assert status == 422, body
    assert body["message"] == "Rate 5 more items before sending."
    assert [check["code"] for check in body["data"]["checks"]] == ["unrated"]
    assert stored(with_lead["coder_a"]).status == "with_lead"


def test_send_is_refused_while_a_flagged_gap_has_no_comment(app, team, with_lead):
    # Self-rating 8 of 10 is 4.0; a lead rating of 2 is 2 away.
    save_lead(with_lead["lead"], with_lead["coder_a"], {**LEAD_COMPLETE, "ratings": {**LEAD_COMPLETE["ratings"], "q_rate": 2}})
    status, body = send_lead(with_lead["lead"], with_lead["coder_a"])
    assert status == 422, body
    assert body["message"] == "Add a comment on 1 question where your rating is 2 or more away from the self-rating."
    save_lead(with_lead["lead"], with_lead["coder_a"], {"comments": {"q_rate": "Two reworks in November."}})
    assert send_lead(with_lead["lead"], with_lead["coder_a"])[0] == 200


def test_sending_moves_it_to_lead_reviewed_locks_the_lead_and_records_an_event(app, team, with_lead, clock):
    save_lead(with_lead["lead"], with_lead["coder_a"], {k: v for k, v in LEAD_COMPLETE.items() if k != "summary"})
    clock.now = SENT + dt.timedelta(days=1)
    status, body = send_lead(with_lead["lead"], with_lead["coder_a"])
    assert status == 200, body
    coder = team["users"]["coder_a"]
    assert body["message"] == f"Asn {coder.last_name}'s review is with Asn {team['users']['manager'].last_name} now."
    data = body["data"]
    assert set(data) <= LEAD_VIEW_KEYS
    assert data["status"] == "lead_reviewed" and data["canLeadReview"] is False
    assert data["leadReview"]["sentAt"] == "2026-12-09T10:00:00+05:30"
    assert stored(with_lead["coder_a"]).status == "lead_reviewed"
    event = AppraisalEvent.query.filter_by(assignment_id=with_lead["coder_a"], action="lead_review_sent").one()
    assert event.actor_id == team["users"]["lead"].id
    assert event.details == {"leadId": team["users"]["lead"].id, "rated": 5}
    # Locked: no more saves or sends.
    assert save_lead(with_lead["lead"], with_lead["coder_a"], {"ratings": {"q_rate": 1}})[0] == 409
    assert send_lead(with_lead["lead"], with_lead["coder_a"])[0] == 409
    # The lead can still read what they sent.
    assert view(with_lead["lead"], with_lead["coder_a"])["leadReview"]["ratings"] == LEAD_COMPLETE["ratings"]


def test_the_manager_cannot_send_the_lead_review(app, team, with_lead):
    assert send_lead(with_lead["manager"], with_lead["coder_a"])[0] == 403


# ---- the manager while it is with the lead, and skipping -----------------------------------------

def skip_lead(client, assignment_id, reason="Lead on leave until January."):
    return client.post(url(assignment_id, "/lead-review/skip"), {"reason": reason})


def test_while_with_the_lead_the_manager_sees_where_it_is_and_may_draft_but_not_finalise(app, team, with_lead):
    save_lead(with_lead["lead"], with_lead["coder_a"], LEAD_COMPLETE)
    manager = with_lead["manager"]
    data = view(manager, with_lead["coder_a"])
    assert data["lead"] == {"name": f"Asn {team['users']['lead'].last_name}", "status": "with_lead", "sentAt": None,
                            "skippedAt": None, "skippedBy": None, "skipReason": None}
    assert data["canSkipLead"] is True and data["canReview"] is True
    assert "with_lead" in [check["code"] for check in data["finaliseChecks"]]
    assert save_lead(manager, with_lead["coder_a"], {"ratings": {"q_rate": 4}})[0] == 200
    assert manager.post(url(with_lead["coder_a"], "/finalise"), {})[0] == 409
    # The manager's draft is the manager's review; the lead's draft is untouched.
    assert view(with_lead["lead"], with_lead["coder_a"])["leadReview"]["ratings"] == LEAD_COMPLETE["ratings"]


def test_once_the_lead_sends_the_manager_sees_their_ratings_comments_and_summary_which_do_not_count(app, team, with_lead, clock):
    save_lead(with_lead["lead"], with_lead["coder_a"], LEAD_COMPLETE)
    clock.now = SENT + dt.timedelta(hours=3)
    assert send_lead(with_lead["lead"], with_lead["coder_a"])[0] == 200
    data = view(with_lead["manager"], with_lead["coder_a"])
    assert data["status"] == "lead_reviewed" and data["canSkipLead"] is False
    assert data["lead"]["status"] == "sent" and data["lead"]["sentAt"] == "2026-12-08T13:00:00+05:30"
    assert (data["lead"]["ratings"], data["lead"]["comments"], data["lead"]["summary"]) == (
        LEAD_COMPLETE["ratings"], LEAD_COMPLETE["comments"], LEAD_COMPLETE["summary"])
    # Only the manager's ratings make the score.
    assert data["review"]["suggestedScore"] is None and data["review"]["ratings"] == {}
    assert "with_lead" not in [check["code"] for check in data["finaliseChecks"]]


def test_the_employee_never_sees_anything_of_the_lead_review(app, team, with_lead):
    save_lead(with_lead["lead"], with_lead["coder_a"], LEAD_COMPLETE)
    send_lead(with_lead["lead"], with_lead["coder_a"])
    data = view(with_lead["employee"], with_lead["coder_a"])
    assert "lead" not in data and "leadReview" not in data and "canSkipLead" not in data
    assert LEAD_COMPLETE["summary"] not in json.dumps(data)


def test_skipping_asks_for_a_reason_moves_it_to_submitted_and_records_an_event(app, team, with_lead, clock):
    save_lead(with_lead["lead"], with_lead["coder_a"], LEAD_COMPLETE)
    manager = with_lead["manager"]
    status, body = skip_lead(manager, with_lead["coder_a"], reason="  ")
    assert status == 422 and "reason" in json.dumps(body), body
    clock.now = SENT + dt.timedelta(days=2)
    status, body = skip_lead(manager, with_lead["coder_a"])
    assert status == 200, body
    assert body["message"] == "Lead review skipped. You can now review and finalise."
    data = body["data"]
    assert data["status"] == "submitted" and data["canSkipLead"] is False
    assert data["lead"] == {"name": f"Asn {team['users']['lead'].last_name}", "status": "skipped", "sentAt": None,
                            "skippedAt": "2026-12-10T10:00:00+05:30", "skippedBy": f"Asn {team['users']['manager'].last_name}",
                            "skipReason": "Lead on leave until January."}
    event = AppraisalEvent.query.filter_by(assignment_id=with_lead["coder_a"], action="lead_review_skipped").one()
    assert event.details == {"leadId": team["users"]["lead"].id, "reason": "Lead on leave until January."}
    # The lead's unsent draft stays unseen and locked; skipping twice is refused.
    assert save_lead(with_lead["lead"], with_lead["coder_a"], {"ratings": {"q_rate": 1}})[0] == 409
    assert skip_lead(manager, with_lead["coder_a"])[0] == 409


@pytest.mark.parametrize("name", ["lead", "coder_a", "other_manager"])
def test_only_a_manager_of_the_project_may_skip_the_lead_review(app, team, with_lead, name):
    assert skip_lead(login(app, team, name), with_lead["coder_a"])[0] == 403
    assert stored(with_lead["coder_a"]).status == "with_lead"


def test_a_later_submission_never_goes_back_to_the_lead(app, team, with_lead):
    # As if the employee had been given the form back after their first submission.
    assignment = stored(with_lead["coder_a"])
    assignment.status = "in_progress"
    db.session.commit()
    assert with_lead["employee"].post(url(with_lead["coder_a"], "/submit"), {})[0] == 200
    assert stored(with_lead["coder_a"]).status == "submitted"


# ---- the lists -------------------------------------------------------------------------------------

def responses(client, form_id, **params):
    query = "&".join(f"{key}={value}" for key, value in params.items())
    return client.get(f"/api/appraisals/forms/{form_id}/assignments?{query}")


def test_the_managers_responses_show_each_persons_lead_and_a_with_lead_count(app, team, with_lead):
    status, body = responses(with_lead["manager"], with_lead["form"]["id"])
    assert status == 200, body
    leads = {row["name"].split(" ")[1][:-8]: row["lead"] for row in body["data"]["items"]}
    lead_name = f"Asn {team['users']['lead'].last_name}"
    # coder_b has not submitted yet; their lead is who they report to now. qc goes to the manager directly.
    assert leads == {"coder_a": lead_name, "coder_b": lead_name, "qc": None}
    assert body["data"]["counts"]["withLead"] == 1 and body["data"]["counts"]["sentToManager"] == 1
    assert body["data"]["counts"]["waitingForReview"] == 1
    status, body = responses(with_lead["manager"], with_lead["form"]["id"], filter="lead")
    assert [row["id"] for row in body["data"]["items"]] == [with_lead["coder_a"]]
    # Not reviewable by the manager while it is with the lead.
    assert body["data"]["items"][0]["canReview"] is False and body["data"]["items"][0]["canOpen"] is True


def test_the_leads_list_is_only_their_team_with_what_waits_for_them(app, team, with_lead):
    status, body = responses(with_lead["lead"], with_lead["form"]["id"])
    assert status == 200, body
    data = body["data"]
    assert data["asLead"] is True and data["canManageDeadlines"] is False
    rows = {row["id"]: row for row in data["items"]}
    assert set(rows) == {with_lead["coder_a"], with_lead["coder_b"]}
    assert (rows[with_lead["coder_a"]]["canReview"], rows[with_lead["coder_a"]]["canOpen"]) == (True, True)
    assert (rows[with_lead["coder_b"]]["canReview"], rows[with_lead["coder_b"]]["canOpen"]) == (False, False)
    assert not any(row.get("canRemind") for row in data["items"])
    assert data["counts"]["sent"] == 2 and data["counts"]["withLead"] == 1 and data["counts"]["notSubmitted"] == 1
    save_lead(with_lead["lead"], with_lead["coder_a"], LEAD_COMPLETE)
    send_lead(with_lead["lead"], with_lead["coder_a"])
    data = responses(with_lead["lead"], with_lead["form"]["id"])[1]["data"]
    assert data["counts"]["withLead"] == 0 and data["counts"]["sentToManager"] == 1
    # After sending, the lead can still open what they sent but no longer review it.
    row = next(row for row in data["items"] if row["id"] == with_lead["coder_a"])
    assert (row["canReview"], row["canOpen"]) == (False, True)


def test_another_lead_sees_none_of_this_team_and_a_lead_elsewhere_is_refused(app, team, with_lead):
    status, body = responses(login(app, team, "lead_two"), with_lead["form"]["id"])
    assert status == 200 and body["data"]["items"] == [] and body["data"]["counts"]["sent"] == 0
    users = team["users"]
    users["lead_two"].project_id = team["other"].id
    db.session.commit()
    assert responses(login(app, team, "lead_two"), with_lead["form"]["id"])[0] == 403


def test_the_lead_lists_the_forms_with_lead_review_that_have_their_team(app, team, with_lead):
    sent_form(app, team, ["coder_b"], lead_review=False)  # not listed: no lead review
    status, body = login(app, team, "lead").get("/api/appraisals/team/forms")
    assert status == 200, body
    assert body["data"]["items"] == [{"id": with_lead["form"]["id"], "title": "Coder quarterly review",
                                      "period": with_lead["form"]["period"]["label"], "deadline": body["data"]["items"][0]["deadline"],
                                      "status": "sent", "waiting": 1}]
    assert body["data"]["total"] == 1
    assert with_lead["manager"].get("/api/appraisals/team/forms")[0] == 403


def test_the_leads_badge_counts_forms_waiting_for_them(app, team, with_lead):
    def badge(client):
        return client.get("/api/appraisals/context")[1]["data"]["badges"]["reviewsWaiting"]
    assert badge(with_lead["lead"]) == 1
    # The manager's count leaves out what is with the lead.
    assert badge(with_lead["manager"]) == 1
    save_lead(with_lead["lead"], with_lead["coder_a"], LEAD_COMPLETE)
    send_lead(with_lead["lead"], with_lead["coder_a"])
    assert badge(with_lead["lead"]) == 0 and badge(with_lead["manager"]) == 2


# ---- files -----------------------------------------------------------------------------------------

def test_the_lead_downloads_a_file_of_a_team_members_submitted_answers(app, team, monkeypatch):
    from app.storage_imports import storage
    from tests.test_appraisals_files import PDF
    import base64
    objects = {}
    monkeypatch.setattr(storage, "upload", lambda path, data: objects.__setitem__(path, bytes(data)))
    monkeypatch.setattr(storage, "download", lambda path: objects[path])
    _, _, ids = sent_form(app, team, ["coder_a"])
    employee = login(app, team, "coder_a")
    status, body = employee.post(url(ids["coder_a"], "/files"), {
        "questionKey": "q_file", "name": "audit.pdf", "contentType": "application/pdf", "content": base64.b64encode(PDF).decode()})
    assert status == 201, body
    file_id = body["data"]["file"]["id"]
    submit(app, team, "coder_a", ids["coder_a"])
    status, body = login(app, team, "lead").get(f"/api/appraisals/files/{file_id}")
    assert status == 200, body
    assert login(app, team, "lead_two").get(f"/api/appraisals/files/{file_id}")[0] == 403
