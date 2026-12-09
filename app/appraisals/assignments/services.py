"""Assignments: the Assign step (who could get a form, and their flags) and sending a form.

Access is decided in ``access.py``: assigning and sending need the forms build level, so they
widen with it. The clock is ``forms.services.india_now`` so tests can move it.
"""
from flask_smorest import abort

from app.appraisals import access, rules
from app.appraisals.assignments.models import NOT_STARTED, AppraisalAssignment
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
