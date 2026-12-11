"""Fill a disposable database with the prototype's fictional people and appraisals, for a demo.

Every appraisal state is reached through the real services, signed in as the person who would act, so the events,
notices, answer versions and reviews are exactly what the application produces. Only three things are written
directly, because no appraisal service makes them:

- the project, the two employee-type roles (Coder, QA analyst) with the starter Employee role's feature rows, and the
  people with their reporting lines, join dates and last working days (the portal's user screens do this);
- one person's deadline, moved to yesterday so they show as overdue (no service sets a deadline in the past).

No email leaves the machine while seeding: every mail the services queue is held back, and the offshore one-time code
is read from the held mail. Safety (`refusal`) is checked before anything is written.
"""
import datetime as dt
import re
from contextlib import contextmanager
from urllib.parse import urlsplit

from sqlalchemy import text
from werkzeug.exceptions import HTTPException

from app.appraisals import rules
from app.appraisals.admin_comments import services as admin_comments
from app.appraisals.admin_comments.schemas import AddAdminCommentSchema
from app.appraisals.assignments import services as assignments
from app.appraisals.assignments.models import AppraisalAssignment
from app.appraisals.assignments.schemas import SendSchema
from app.appraisals.changes import services as changes
from app.appraisals.changes.schemas import RequestChangesSchema
from app.appraisals.closing import services as closing
from app.appraisals.context import services as context
from app.appraisals.forms import services as forms
from app.appraisals.forms.models import AppraisalForm
from app.appraisals.forms.schemas import FormCreateSchema, FormDocumentSchema
from app.appraisals.leads import services as leads
from app.appraisals.mine import services as mine
from app.appraisals.offshore import public_services as offshore_public
from app.appraisals.offshore import services as offshore
from app.appraisals.offshore.schemas import CreateShareSchema
from app.appraisals.results import services as results
from app.appraisals.reviews import services as reviews
from app.appraisals.reviews.schemas import SaveReviewSchema
from app.appraisals.templates.models import AppraisalTemplate
from app.encryption.passwords import hash_password
from app.extensions import db
from app.mailing.tasks import send_email_task
from app.roles.models import Role, RoleType
from app.users.models import Project, User

PROJECT = "ORION CODING"
TEMPLATE = "Coder quarterly review"
DRAFT_TITLE = "QA analyst quarterly review"
# What the seed leaves behind: (title, status) of every form, all in the demo project.
SEEDED_FORMS = sorted([(TEMPLATE, "closed"), (TEMPLATE, "sent"), (DRAFT_TITLE, "draft")])
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
MIN_PASSWORD = 8

# key, first, last, employee ID, role, reports to, joined (days before today), last working day (days after today)
PEOPLE = [
    ("lakshmi.manager", "Lakshmi", "Prasad", "DEMO-0901", "Manager", None, 900, None),
    ("arjun.lead", "Arjun", "Das", "DEMO-1009", "Lead", "lakshmi.manager", 700, None),
    ("rahul.lead", "Rahul", "Varma", "DEMO-0988", "Lead", "lakshmi.manager", 720, None),
    ("ananya.coder", "Ananya", "Rao", "DEMO-1042", "Coder", "arjun.lead", 600, None),
    ("karthik.coder", "Karthik", "Reddy", "DEMO-1077", "Coder", "arjun.lead", 420, None),
    ("priya.coder", "Priya", "Nair", "DEMO-1101", "Coder", "arjun.lead", 180, None),
    ("neha.coder", "Neha", "Joshi", "DEMO-1108", "Coder", "arjun.lead", 300, None),
    ("farhan.qa", "Farhan", "Ali", "DEMO-1150", "QA analyst", "arjun.lead", 240, None),
    ("suresh.coder", "Suresh", "Kumar", "DEMO-1013", "Coder", "rahul.lead", 650, None),
    ("divya.coder", "Divya", "Menon", "DEMO-1120", "Coder", "rahul.lead", 100, None),
    ("meena.coder", "Meena", "Iyer", "DEMO-1135", "Coder", "rahul.lead", 70, 5),
    ("vikram.coder", "Vikram", "Singh", "DEMO-1066", "Coder", "rahul.lead", 500, None),
    ("nisha.admin", "Nisha", "Kapoor", "DEMO-0702", "Admin", None, 800, None),
    ("ravi.admin", "Ravi", "Shankar", "DEMO-0700", "Admin", None, 800, None),
    ("imran.admin", "Imran", "Sheikh", "DEMO-0705", "Admin", None, 800, None),
    ("pooja.admin", "Pooja", "Bhat", "DEMO-0709", "Admin", None, 800, None),
    ("demo.superadmin", "Demo", "Superadmin", "DEMO-0001", "Super Admin", None, 1000, None),
]
IN_PROJECT = ("manager", "lead", "employee")
GRANTS = {"nisha.admin": "read", "ravi.admin": "write", "imran.admin": "create"}  # pooja.admin has none
NEW_ROLES = ("Coder", "QA analyst")  # employee-type roles the portal does not start with
STARTER_ROLE = "Employee"

# The prototype's two sample answer sets, by template question (in form order).
ANSWERS = [
    {"achievements": "Cleared the cardiology backlog of 1,240 charts two weeks early. Took over E/M audits for two new "
                     "coders and cut their rework from 9% to 4%.",
     "charts": 118, "accuracy": {"value": 4}, "competencies": [4, 5, 4, 3, 4], "growth": 2,
     "support": "Shadow the QA team for two days a month."},
    {"achievements": "Kept accuracy above 96% every month and finished the new payer guideline training in the first "
                     "week.",
     "charts": 104, "accuracy": {"value": 3}, "competencies": [4, 3, 4, 4, 4], "growth": 0},
]
QUESTION_NAMES = ["achievements", "charts", "accuracy", "competencies", "growth", "support", "evidence"]


class Refused(Exception):
    """The seed will not run here; the message says why."""


class StepFailed(Exception):
    """A service refused a step of the seed; the message carries what it said."""


# ---- safety --------------------------------------------------------------------------------

def production_reason(app):
    """Why this configuration looks like production, or None."""
    url = db.engine.url
    if url.host not in LOCAL_HOSTS:
        return "the database is not on this machine"
    if "prod" in (url.database or "").lower():
        return "the database name mentions production"
    if app.config.get("MAIL_VALIDATE_CONFIG"):
        return "mail settings are validated at start-up, as in production"
    for setting in ("FRONTEND_LOGIN_URL", "PUBLIC_APP_ORIGIN"):
        host = urlsplit(app.config.get(setting) or "").hostname
        if host is not None and host not in LOCAL_HOSTS:
            return f"{setting} points at {host}"
    return None


def form_signature():
    """(title, status) of every appraisal form, with whether all of them are in the demo project."""
    project = Project.query.filter_by(name=PROJECT).first()
    rows = db.session.query(AppraisalForm.title, AppraisalForm.status, AppraisalForm.project_id).all()
    in_project = project is not None and all(project_id == project.id for _, _, project_id in rows)
    return sorted((title, status) for title, status, _ in rows), in_project


def refusal(app, confirmed, password):
    """Why the seed must not run, or None. Returns "seeded" when the database already holds exactly the seed."""
    if not confirmed:
        raise Refused("This command writes demo data. Run it only on a disposable database, and say so with "
                      "--confirm-disposable-database.")
    if not password or len(password) < MIN_PASSWORD:
        raise Refused(f"Give the demo accounts' password (at least {MIN_PASSWORD} characters) with --password or "
                      "APPRAISAL_DEMO_PASSWORD.")
    reason = production_reason(app)
    if reason:
        raise Refused(f"Refusing: this looks like production ({reason}).")
    signature, in_project = form_signature()
    if not signature:
        return None
    if in_project and signature == SEEDED_FORMS:
        return "seeded"
    if in_project and set(signature) < set(SEEDED_FORMS):
        raise Refused("An earlier run stopped part-way. Start again on an empty database.")
    raise Refused("Refusing: this database holds appraisal forms the seed did not create.")


# ---- running the services ------------------------------------------------------------------

@contextmanager
def held_mail():
    """Hold back every email the services queue; yields the list of held mails."""
    held = []
    own = vars(send_email_task).get("delay")  # set on the task itself, rather than its class's method
    send_email_task.delay = lambda **mail: held.append(mail)
    try:
        yield held
    finally:
        if own is None:
            del send_email_task.delay
        else:
            send_email_task.delay = own


def step(what, call, *args):
    """Run one service call; a refusal becomes StepFailed with the service's own message."""
    try:
        return call(*args)
    except HTTPException as error:
        db.session.rollback()
        data = getattr(error, "data", None) or {}
        raise StepFailed(f"{what}: {data.get('message') or error} {data.get('errors') or ''}".strip()) from error


def load(schema, payload):
    return schema().load(payload)


# ---- people --------------------------------------------------------------------------------

def _role(title, type_code):
    role = Role.query.join(RoleType).filter(Role.title == title, RoleType.code == type_code).first()
    if role is None:
        role = Role(title=title, role_type_id=RoleType.query.filter_by(code=type_code).one().id, is_active=True)
        db.session.add(role)
        db.session.flush()
    return role


def _roles():
    starter = Role.query.filter_by(title=STARTER_ROLE).one()
    roles = {title: Role.query.filter_by(title=title).one()
             for title in ("Manager", "Lead", "Admin", "Super Admin")}
    for title in NEW_ROLES:
        roles[title] = _role(title, "employee")
        # A new role has no features until someone ticks them; give it the starter role's, as the portal's
        # administrators would.
        db.session.execute(text(
            "INSERT INTO role_features (role_id, feature_id, can_read, can_write) "
            "SELECT :new, feature_id, can_read, can_write FROM role_features WHERE role_id = :old "
            "ON CONFLICT DO NOTHING"), {"new": roles[title].id, "old": starter.id})
    roles[STARTER_ROLE] = starter
    return roles


def seed_people(password, today):
    project = Project.query.filter_by(name=PROJECT).first()
    if project is None:
        project = Project(name=PROJECT)
        db.session.add(project)
        db.session.flush()
    roles = _roles()
    password_hash = hash_password(password)
    people = {}
    for key, first, last, emp_id, role_title, reports_to, joined, leaves in PEOPLE:
        email = f"{key}@example.com"
        person = User.query.filter_by(email=email).first()
        if person is None:
            person = User(email=email, emp_id=emp_id)
            db.session.add(person)
        role = roles[role_title]
        person.first_name, person.last_name, person.role_id = first, last, role.id
        person.project_id = project.id if role.role_type.code in IN_PROJECT else None
        person.reports_to_id = people[reports_to].id if reports_to else None
        person.password_hash, person.first_login, person.is_active = password_hash, False, True
        person.join_date = today - dt.timedelta(days=joined)
        person.last_working_day = today + dt.timedelta(days=leaves) if leaves is not None else None
        db.session.flush()
        people[key] = person
    db.session.commit()
    return project, roles, people


# ---- forms ---------------------------------------------------------------------------------

def _template():
    return AppraisalTemplate.query.filter_by(name=TEMPLATE, created_by_id=None).one()


def new_form_from_template(user, project):
    data = load(FormCreateSchema, {"source": "template", "templateId": _template().id})
    return step("create a form from the template", forms.create_form, user, project.id, data)


def save_document(user, form, **changes):
    """Save the draft as the builder does: the whole document, as the server last sent it, with `changes`."""
    document = {"title": form.title, "description": form.description, "leadReview": form.lead_review,
                "sections": forms.serialize_sections(form), **changes}
    return step("save the draft", forms.save_draft, user, form.id, load(FormDocumentSchema, document))


def quarter_before(today, month):
    """The quarter before the one holding `today`: (quarter, financial-year start year)."""
    quarter = rules.months_into_fy(today, month) // 3 + 1
    year = rules.fy_start_year_of(today, month)
    return (quarter - 1, year) if quarter > 1 else (4, year - 1)


def send(user, form, people, roles):
    data = load(SendSchema, {"roleIds": [role.id for role in roles], "userIds": [person.id for person in people]})
    step("send the form", assignments.send_form, user, form.id, data)


def keys(form):
    """Template question name → its question on this form (keys are fresh on every form)."""
    questions = [question for section in form.sections for question in section.questions]
    return dict(zip(QUESTION_NAMES, questions))


def answer_payload(form, sample):
    questions = keys(form)
    payload = {}
    for name, value in sample.items():
        question = questions[name]
        if name == "competencies":
            value = {row["key"]: score for row, score in zip(question.settings["rows"], value)}
        elif name == "growth":
            value = {"key": question.settings["options"][value]["key"]}
        payload[question.key] = value
    return payload


def assignment_of(form, person):
    return AppraisalAssignment.query.filter_by(form_id=form.id, employee_id=person.id).one()


def fill(person, assignment, sample):
    step(f"save {person.first_name}'s answers", mine.save_answers, person, assignment.id,
         answer_payload(assignment.form, sample))


def submit(person, assignment, sample):
    fill(person, assignment, sample)
    step(f"submit {person.first_name}'s form", mine.submit, person, assignment.id)


# ---- reviews -------------------------------------------------------------------------------

def item_keys(assignment):
    return [item.key for item in reviews.rating_items(assignment.form, reviews.submitted_answers(assignment))]


def rated(assignment, scores):
    """{item key: score} with `scores` in the form's item order."""
    return dict(zip(item_keys(assignment), scores))


def commented(assignment, comments):
    questions = keys(assignment.form)
    return {questions[name].key: comment for name, comment in comments.items()}


def save_review(reviewer, assignment, payload):
    step(f"save {reviewer.first_name}'s review", reviews.save_review, reviewer, assignment.id,
         load(SaveReviewSchema, payload))


def lead_sends(lead, assignment, scores, comments, summary):
    save_review(lead, assignment, {"ratings": rated(assignment, scores), "comments": commented(assignment, comments),
                                   "summary": summary})
    step(f"send {lead.first_name}'s lead review", leads.send, lead, assignment.id)


def manager_finalises(manager, assignment, scores, comments, summary, feedback):
    save_review(manager, assignment, {"ratings": rated(assignment, scores), "comments": commented(assignment, comments),
                                      "summary": summary, "feedback": feedback})
    step("finalise", reviews.finalise, manager, assignment.id)


def request_changes(manager, assignment, names, message, due):
    questions = keys(assignment.form)
    data = load(RequestChangesSchema, {"questions": [questions[name].key for name in names], "message": message,
                                       "dueDate": due.isoformat()})
    step("request changes", changes.request_changes, manager, assignment.id, data)


def share(sharer, assignment, name, email, section_count):
    sections = [section.key for section in assignment.form.sections][:section_count]
    data = load(CreateShareSchema, {"name": name, "email": email, "sections": sections, "expiresInDays": 7})
    result, _ = step(f"share with {name}", offshore.create_share, sharer, assignment.id, data)
    return result["link"].rsplit("/", 1)[1], result["link"]


def offshore_review(token, held, review):
    """The reviewer opens the link, types the code from the email, and submits."""
    step("open the offshore link", offshore_public.open_link, {"token": token})
    code = re.search(r"\b(\d{6})\b", held[-1]["text_body"]).group(1)
    access, _ = step("enter the code", offshore_public.verify_code, {"token": token, "code": code})
    step("submit the offshore review", offshore_public.submit_review,
         {"token": token, "secret": access["secret"], **review})


# ---- the story -----------------------------------------------------------------------------

FEEDBACK_RAHUL = [
    {"kind": "strength", "text": "Clear daily planning for the team"},
    {"kind": "improvement", "text": "Delegate audit sampling instead of doing it alone"},
    {"kind": "action", "text": "Train one coder as backup auditor"},
]
FEEDBACK_KARTHIK = [
    {"kind": "strength", "text": "Took ownership of the cardiology backlog without being asked"},
    {"kind": "improvement", "text": "Raise blockers in the daily huddle earlier"},
    {"kind": "action", "text": "Pair with QA for two audit days a month"},
]


def earlier_closed_form(people, roles, project, today):
    """Last quarter's review: lead review off, three coders; Priya finalised, Ananya submitted, Karthik never
    started; then closed."""
    manager = people["lakshmi.manager"]
    form = new_form_from_template(manager, project)
    quarter, year = quarter_before(today, form.fy_start_month)
    form = save_document(manager, form, leadReview=False,
                         period={"type": "quarterly", "quarter": quarter, "fyStartYear": year})
    trio = [people["priya.coder"], people["ananya.coder"], people["karthik.coder"]]
    send(manager, form, trio, [roles["Coder"]])
    priya = assignment_of(form, people["priya.coder"])
    submit(people["priya.coder"], priya, ANSWERS[1])
    manager_finalises(manager, priya, [3, 3, 3, 3, 3, 3, 3, 3, 3, 3], {},
                      "A steady first full quarter at M2 targets.",
                      [{"kind": "strength", "text": "Accuracy held steady while volume grew"},
                       {"kind": "improvement", "text": "Ask for help on surgery charts sooner"}])
    submit(people["ananya.coder"], assignment_of(form, people["ananya.coder"]), ANSWERS[0])
    step("close last quarter's form", closing.close_form, manager, form.id)


def current_form(people, roles, project, today, held):
    manager, arjun, rahul = people["lakshmi.manager"], people["arjun.lead"], people["rahul.lead"]
    form = new_form_from_template(manager, project)
    form = save_document(manager, form, leadReview=True)
    cast = ["ananya.coder", "karthik.coder", "priya.coder", "neha.coder", "farhan.qa", "suresh.coder",
            "divya.coder", "meena.coder", "vikram.coder", "arjun.lead", "rahul.lead"]
    send(manager, form, [people[key] for key in cast], [roles["Coder"], roles["QA analyst"], roles["Lead"]])
    a = {key: assignment_of(form, people[key]) for key in cast}
    due = today + dt.timedelta(days=3)

    # In progress: a saved draft.
    fill(people["priya.coder"], a["priya.coder"],
         {"achievements": "Moved from M1 to M2 targets in October.", "charts": 92})

    # With the lead.
    submit(people["ananya.coder"], a["ananya.coder"], ANSWERS[1])

    # Submitted and waiting for the manager (a lead's own form skips the lead step), shared with a reviewer who has
    # not opened the link yet.
    submit(arjun, a["arjun.lead"], ANSWERS[0])
    _, pending_link = share(manager, a["arjun.lead"], "Sam Carter", "sam.carter@example.com", 3)

    # Lead reviewed, with an admin comment, an offshore review in, and the manager's review half done.
    karthik = a["karthik.coder"]
    submit(people["karthik.coder"], karthik, ANSWERS[0])
    lead_sends(arjun, karthik, [4, 4, 4, 4, 5, 4, 2, 4, 4, 3],
               {"achievements": "Backlog work was excellent, and he coached two new coders without being asked.",
                "competencies": "Communication: he goes quiet when blocked. Raised this with him twice."},
               "Strong quarter. Ready to take on audit sampling next quarter.")
    step("add an admin comment", admin_comments.add, people["ravi.admin"], karthik.id,
         load(AddAdminCommentSchema, {"text": "Karthik's backlog numbers match the production report. "
                                              "Agree with a strong rating."}))
    token, _ = share(manager, karthik, "J. Miller", "j.miller@example.com", 2)
    offshore_review(token, held, {"rating": 4, "strengths": "Consistent accuracy on complex cardiology encounters.",
                                  "improvements": "Document query rationale more fully for auditors.",
                                  "recommendation": "ready_for_audit"})
    questions = keys(karthik.form)
    communication = f"{questions['competencies'].key}:{questions['competencies'].settings['rows'][3]['key']}"
    save_review(manager, karthik, {
        "ratings": {questions["achievements"].key: 5, questions["charts"].key: 4, communication: 1},
        "comments": {questions["achievements"].key: "Backlog clearance was the biggest win for the project this quarter."},
        "feedback": FEEDBACK_KARTHIK})

    # Changes requested, after the lead's review.
    suresh = a["suresh.coder"]
    submit(people["suresh.coder"], suresh, ANSWERS[1])
    lead_sends(rahul, suresh, [3, 3, 3, 4, 3, 4, 4, 4, 3, 3], {}, "Solid, but the achievements answer needs numbers.")
    request_changes(manager, suresh, ["achievements", "support"],
                    "Please add numbers for your achievements and say what support you need for the audit move.", due)

    # Resubmitted: changes requested on two answers, then updated.
    neha = a["neha.coder"]
    submit(people["neha.coder"], neha, ANSWERS[1])
    lead_sends(arjun, neha, [3, 4, 3, 4, 3, 4, 4, 4, 3, 3], {}, "Good month-on-month consistency.")
    request_changes(manager, neha, ["achievements", "charts"], "Please add this quarter's numbers.", due)
    fill(people["neha.coder"], neha, {"achievements": "Coded 6,400 charts at 96.8% accuracy and closed every audit query "
                                                      "within two days.", "charts": 110})
    step("resubmit Neha's form", mine.submit, people["neha.coder"], neha.id)

    # Finalised: a lead's own form.
    manager_finalises(manager, _submitted(rahul, a["rahul.lead"]), [4, 4, 4, 4, 4, 5, 4, 5, 4, 3],
                      {"achievements": "Strong quarter for the team you lead.",
                       "competencies": "Guideline adherence and teamwork set the standard for the floor."},
                      "Rahul kept the team above target for all three months and handled two new joiners well.",
                      FEEDBACK_RAHUL)

    # Acknowledged: the manager skipped the lead review, finalised, and the coder acknowledged.
    vikram = a["vikram.coder"]
    submit(people["vikram.coder"], vikram, ANSWERS[0])
    step("skip the lead review", leads.skip, manager, vikram.id, "Rahul is on leave this week; reviewing directly.")
    manager_finalises(manager, vikram, [4, 4, 4, 4, 4, 4, 3, 4, 4, 4],
                      {"achievements": "The backlog clearance was a team-wide win."},
                      "A dependable quarter with a clear step up in ownership.",
                      [{"kind": "strength", "text": "Owns the backlog without being asked"}])
    step("acknowledge", results.acknowledge, people["vikram.coder"], vikram.id, "Thanks, agreed on the action item.")

    # Overdue: never started, and the deadline has passed. No service sets a past deadline, so it is written here.
    a["farhan.qa"].deadline = dt.datetime.combine(today - dt.timedelta(days=1), rules.DEADLINE_TIME, tzinfo=rules.INDIA)
    db.session.commit()
    return pending_link


def _submitted(person, assignment):
    submit(person, assignment, ANSWERS[1])
    return assignment


def draft_form(people, project):
    creator = people["imran.admin"]  # an admin with Create builds forms too
    form = new_form_from_template(creator, project)
    save_document(creator, form, title=DRAFT_TITLE, leadReview=False,
                  description="Draft for the QA team, adapted from the coder review.")


def grant_admins(people, project):
    for key, level in GRANTS.items():
        step("grant access", context.set_grant, people["demo.superadmin"], project.id, people[key].id, level)


def run(password):
    """Seed everything. Returns the offshore link nobody has opened yet (only its hash is stored)."""
    today = rules.india_date(forms.india_now())
    with held_mail() as held:
        project, roles, people = seed_people(password, today)
        grant_admins(people, project)
        earlier_closed_form(people, roles, project, today)
        pending_link = current_form(people, roles, project, today, held)
        draft_form(people, project)
    return pending_link


def sign_in_lines():
    """One line per demo account: email, name and what they are in the demo."""
    lines = []
    for key, first, last, _, role, *_ in PEOPLE:
        level = GRANTS.get(key, "no grant") if role == "Admin" else None
        what = f"{role}, {level}" if level else role
        lines.append(f"{key}@example.com".ljust(30) + f"{first} {last} ({what})")
    return lines
