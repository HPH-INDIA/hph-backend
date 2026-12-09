"""Assignments: the Assign step (who could get a form, and their flags) and sending a form.

Access is decided in ``access.py``: assigning and sending need the forms build level, so they
widen with it. The clock is ``forms.services.india_now`` so tests can move it.
"""
from flask_smorest import abort

from app.appraisals import access, rules
from app.appraisals.assignments.models import (CHANGES_REQUESTED, FINALISED_STATUSES, NOT_STARTED,
                                              NOT_SUBMITTED_STATUSES, WAITING_FOR_MANAGER_STATUSES,
                                              AppraisalAssignment, display_status)
from app.appraisals.events import services as events
from app.appraisals.forms import services as form_services
from app.appraisals.forms.models import AppraisalForm
from app.extensions import db
from app.roles.models import Role, RoleType
from app.users.models import User

NEEDS_EMPLOYEE_QUESTION = "Add at least one question for the employee to answer."
NEEDS_PERIOD = "Choose the period this form covers."
NEEDS_WINDOW = "Choose how long people have to answer."
WINDOW_PASSED = "The window's end has already passed. Choose a later end."


def _name(user):
    return f"{user.first_name} {user.last_name}".strip()


def _day(moment):
    day = rules.india_date(moment)
    return f"{day.day} {rules.MONTHS[day.month - 1]} {day.year}"


def blockers(form, now):
    """What the form still needs before it can be sent, in the order the Assign step lists it."""
    missing = []
    # Any question type counts, as long as the employee answers it.
    if not any(question.answered_by == "employee" for question in form.questions):
        missing.append(NEEDS_EMPLOYEE_QUESTION)
    if not (form.period_type and form.period_start and form.period_end):
        missing.append(NEEDS_PERIOD)
    closes = rules.deadline(now, form.window_mode, form.window_days, form.window_fixed_end)
    if closes is None:
        missing.append(NEEDS_WINDOW)
    elif closes <= now:
        missing.append(WINDOW_PASSED)
    return missing


def assignable_people(project_id):
    """The project's active people whose role type may be assigned a form (employee or lead)."""
    return (User.query.join(Role, Role.id == User.role_id).join(RoleType, RoleType.id == Role.role_type_id)
            .filter(User.project_id == project_id, User.is_active.is_(True),
                    RoleType.code.in_(access.ASSIGNABLE_ROLE_TYPES))
            .order_by(User.first_name, User.last_name, User.id).all())


def already_assigned(form):
    """Ids of people who already have a form of this form's family for the same period."""
    rows = (db.session.query(AppraisalAssignment.employee_id)
            .join(AppraisalForm, AppraisalForm.id == AppraisalAssignment.form_id)
            .filter(AppraisalForm.family_id == form.family_id, AppraisalForm.id != form.id,
                    AppraisalForm.period_start == form.period_start, AppraisalForm.period_end == form.period_end)
            .all())
    return {employee_id for (employee_id,) in rows}


def _deadline(form, now):
    return rules.deadline(now, form.window_mode, form.window_days, form.window_fixed_end)


def assign_step(user, form_id):
    form = form_services.form_for(user, form_id, access.FORM_BUILD_LEVEL)
    now = form_services.india_now()
    closes = _deadline(form, now)
    closes_on = rules.india_date(closes) if closes is not None else None
    people = assignable_people(form.project_id)
    taken = already_assigned(form)
    roles = {}
    for person in people:
        role = roles.setdefault(person.role_id, {"id": person.role_id, "title": person.role.title,
                                                 "roleType": person.role.role_type.code, "headCount": 0})
        role["headCount"] += 1
    return {
        "blockers": blockers(form, now),
        "deadline": closes.astimezone(rules.INDIA).isoformat() if closes is not None else None,
        "roles": sorted(roles.values(), key=lambda role: (role["title"], role["id"])),
        "people": [{
            "userId": person.id,
            "name": _name(person),
            "empId": person.emp_id,
            "roleId": person.role_id,
            "role": person.role.title,
            "joinDate": person.join_date.isoformat() if person.join_date else None,
            "lastWorkingDay": person.last_working_day.isoformat() if person.last_working_day else None,
            "leavesBeforeDeadline": bool(person.last_working_day and closes_on and person.last_working_day < closes_on),
            "alreadyAssigned": person.id in taken,
        } for person in people],
    }


def _refuse(message):
    abort(422, message=message)


def _names(users):
    return ", ".join(_name(user) for user in users)


def send_form(user, form_id, data):
    """Send a draft now to the people chosen. The recipient list is worked out again here."""
    form = form_services.form_for(user, form_id, access.FORM_BUILD_LEVEL)
    db.session.refresh(form, with_for_update=True)
    if form.status != "draft":
        abort(409, message="This form has already been sent.")
    now = form_services.india_now()
    missing = blockers(form, now)
    if missing:
        _refuse(" ".join(missing))

    user_ids, role_ids = data["user_ids"], data.get("role_ids") or []
    if not user_ids:
        _refuse("Choose at least one person to send the form to.")
    if len(set(user_ids)) != len(user_ids):
        _refuse("Each person can be sent the form only once.")
    roles = (Role.query.join(RoleType, RoleType.id == Role.role_type_id)
             .filter(Role.id.in_(role_ids), RoleType.code.in_(access.ASSIGNABLE_ROLE_TYPES)).all()) if role_ids else []
    if len(roles) != len(set(role_ids)):
        _refuse("Only employee and lead roles can be assigned a form.")

    eligible = {person.id: person for person in assignable_people(form.project_id)}
    outside = [person_id for person_id in user_ids if person_id not in eligible]
    if outside:
        known = User.query.filter(User.id.in_(outside)).order_by(User.first_name, User.last_name).all()
        who = _names(known) or "Some of the people chosen"
        _refuse(f"{who} can't be sent this form: only active employees and leads of this project can.")
    taken = already_assigned(form)
    duplicated = [eligible[person_id] for person_id in user_ids if person_id in taken]
    if duplicated:
        _refuse(f"{_names(duplicated)} already have this form for this period.")

    closes = _deadline(form, now)
    chosen = {role.id for role in roles}
    for person_id in user_ids:
        person = eligible[person_id]
        db.session.add(AppraisalAssignment(
            form_id=form.id, project_id=form.project_id, employee_id=person.id, role_id=person.role_id,
            role_title=person.role.title, status=NOT_STARTED, deadline=closes,
            added_individually=person.role_id not in chosen))
    form.status = "sent"
    form.sent_at = now
    form.sent_by_id = user.id
    form.deadline = closes
    form.chosen_roles = sorted(chosen)
    form.updated_by_id = user.id
    deadline_iso = closes.astimezone(rules.INDIA).isoformat()
    events.record("form_sent", user, project=form.project_id, form=form, details={
        "people": len(user_ids),
        "window": {"mode": form.window_mode, "days": form.window_days,
                   "fixedEnd": form.window_fixed_end.astimezone(rules.INDIA).isoformat() if form.window_fixed_end else None},
        "deadline": deadline_iso,
    })
    db.session.commit()
    db.session.refresh(form)
    count = len(user_ids)
    message = f"Sent to {count} {'person' if count == 1 else 'people'}. Window closes {_day(closes)}."
    return {**form_services.serialize_form(form, user), "sentTo": count}, message


# ---- the responses list ------------------------------------------------------

# Each filter tab's stored statuses (None: every status). Overdue is not a tab: overdue people
# stay in their stored status's tab.
TAB_STATUSES = {
    "all": None,
    "review": WAITING_FOR_MANAGER_STATUSES,
    "pending": NOT_SUBMITTED_STATUSES,
    "changes": (CHANGES_REQUESTED,),
    "finalised": FINALISED_STATUSES,
}
# Each stat tile counts the rows of one tab, so a tile always matches its tab. Add a tile here.
TILES = (("sent", "all"), ("notSubmitted", "pending"), ("waitingForReview", "review"),
         ("changesRequested", "changes"), ("finalised", "finalised"))


def _escape_like(text):
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _people(form, args):
    """The form's assignments narrowed by role and search (not by tab), joined to the employee."""
    query = (AppraisalAssignment.query.join(User, User.id == AppraisalAssignment.employee_id)
             .filter(AppraisalAssignment.form_id == form.id))
    if args.get("role_id") is not None:
        query = query.filter(AppraisalAssignment.role_id == args["role_id"])
    search = (args.get("search") or "").strip()
    if search:
        pattern = f"%{_escape_like(search)}%"
        full_name = db.func.concat(User.first_name, " ", User.last_name)
        query = query.filter(db.or_(full_name.ilike(pattern, escape="\\"),
                                    User.emp_id.ilike(pattern, escape="\\")))
    return query


def _in_tab(query, tab):
    statuses = TAB_STATUSES[tab]
    return query if statuses is None else query.filter(AppraisalAssignment.status.in_(statuses))


def _counts(query):
    by_status = dict(query.with_entities(AppraisalAssignment.status, db.func.count())
                     .group_by(AppraisalAssignment.status).order_by(None).all())
    return {tile: sum(number for status, number in by_status.items()
                      if TAB_STATUSES[tab] is None or status in TAB_STATUSES[tab])
            for tile, tab in TILES}


def _form_roles(form):
    rows = (db.session.query(AppraisalAssignment.role_id, AppraisalAssignment.role_title)
            .filter(AppraisalAssignment.form_id == form.id, AppraisalAssignment.role_id.isnot(None))
            .distinct().all())
    return sorted(({"id": role_id, "title": title} for role_id, title in rows),
                  key=lambda role: (role["title"] or "", role["id"]))


def _india_iso(moment):
    return moment.astimezone(rules.INDIA).isoformat() if moment is not None else None


def serialize_response_row(assignment, user, now):
    """One person's row: who, role at send, stored and shown status, submission, and what the caller may do."""
    submitted = assignment.status not in NOT_SUBMITTED_STATUSES
    return {
        "id": assignment.id,
        "employeeId": assignment.employee_id,
        "name": _name(assignment.employee),
        "empId": assignment.employee.emp_id,
        "roleId": assignment.role_id,
        "role": assignment.role_title,
        "status": assignment.status,
        "displayStatus": display_status(assignment.status, assignment.deadline, now),
        "submittedAt": _india_iso(assignment.latest_submitted_at),
        "deadline": _india_iso(assignment.deadline),
        "canOpen": submitted,
        "canReview": (assignment.status in WAITING_FOR_MANAGER_STATUSES
                      and access.reviews_as_manager(user, assignment.project)),
    }


def list_responses(user, form_id, args):
    """A form's responses: one page of rows for the chosen tab, role and search, and the tile counts
    over the same role and search, so each tile equals its tab's total."""
    form = form_services.form_for(user, form_id, access.RESPONSES_VIEW_LEVEL)
    people = _people(form, args)
    rows = _in_tab(people, args.get("filter", "all"))
    total = rows.count()
    page, page_size = args.get("page", 1), args.get("page_size", 25)
    assignments = (rows.order_by(User.first_name, User.last_name, User.id)
                   .offset((page - 1) * page_size).limit(page_size).all())
    now = form_services.india_now()
    return {"items": [serialize_response_row(assignment, user, now) for assignment in assignments],
            "total": total, "page": page, "pageSize": page_size,
            "counts": _counts(people), "roles": _form_roles(form)}


def waiting_for_manager_count(user):
    """Responses waiting on `user` as manager across their projects' sent forms."""
    project_ids = access.manager_project_ids(user)
    if not project_ids:
        return 0
    return (AppraisalAssignment.query.join(AppraisalForm, AppraisalForm.id == AppraisalAssignment.form_id)
            .filter(AppraisalForm.project_id.in_(project_ids), AppraisalForm.status == "sent",
                    AppraisalAssignment.status.in_(WAITING_FOR_MANAGER_STATUSES)).count())
