"""Forms: create a draft, save its whole definition, list, read and delete. Access is decided in ``access.py``."""
from uuid import uuid4

from flask_smorest import abort

from app.appraisals import access
from app.appraisals.forms.models import AppraisalForm, AppraisalFormQuestion, AppraisalFormSection
from app.extensions import db
from app.roles.models import Role
from app.users.models import Project

BLANK_TITLE = "Untitled appraisal form"
FIRST_SECTION_TITLE = "Section 1"


def new_key(prefix):
    return f"{prefix}_{uuid4().hex[:12]}"


def _iso(value):
    return value.isoformat() if value is not None else None


# ---- reading -----------------------------------------------------------------

def project_for(user, project_id, may=access.can_view_forms):
    project = db.session.get(Project, project_id)
    if project is None:
        abort(404, message="Project not found.")
    if not may(user, project.id):
        abort(403, message="You don't have access to this project's appraisal forms.")
    return project


def form_for(user, form_id, may=access.can_view_forms):
    form = db.session.get(AppraisalForm, form_id)
    if form is None:
        abort(404, message="Form not found.")
    if not may(user, form.project_id):
        abort(403, message="You don't have access to this form.")
    return form


def _role_titles(role_ids):
    if not role_ids:
        return []
    roles = Role.query.filter(Role.id.in_(role_ids)).order_by(Role.title).all()
    return [role.title for role in roles]


def serialize_summary(form, user):
    can_build = access.can_build_forms(user, form.project_id)
    return {
        "id": form.id,
        "projectId": form.project_id,
        "familyId": form.family_id,
        "version": form.version,
        "title": form.title,
        "status": form.status,
        "source": form.source,
        "period": {"type": form.period_type, "start": _iso(form.period_start), "end": _iso(form.period_end)},
        "roles": _role_titles(form.chosen_roles),
        "deadline": _iso(form.deadline),
        "sentAt": _iso(form.sent_at),
        "closedAt": _iso(form.closed_at),
        # Filled in once forms can be sent.
        "progress": None,
        "createdAt": _iso(form.created_at),
        "updatedAt": _iso(form.updated_at),
        "canEdit": can_build and form.status == "draft",
        "canDelete": can_build and form.status == "draft",
    }


def serialize_question(question):
    return {
        "key": question.key,
        "type": question.type,
        "label": question.label,
        "helpText": question.help_text,
        "mandatory": question.mandatory,
        "answeredBy": question.answered_by,
        "weight": question.weight,
        "settings": question.settings or {},
        "condition": question.condition,
    }


def serialize_form(form, user):
    return {
        **serialize_summary(form, user),
        "description": form.description,
        "leadReview": form.lead_review,
        "fyStartMonth": form.fy_start_month,
        "window": {"mode": form.window_mode, "days": form.window_days, "fixedEnd": _iso(form.window_fixed_end)},
        "scheduledSendAt": _iso(form.scheduled_send_at),
        "changeRoundLimit": form.change_round_limit,
        "reminderOffsets": form.reminder_offsets,
        "sections": [{
            "key": section.key,
            "title": section.title,
            "description": section.description,
            "questions": [serialize_question(question) for question in section.questions],
        } for section in form.sections],
    }


def list_forms(user, project_id, args):
    project = project_for(user, project_id)
    query = AppraisalForm.query.filter(AppraisalForm.project_id == project.id)
    if args.get("status"):
        query = query.filter(AppraisalForm.status.in_(args["status"]))
    total = query.count()
    page, page_size = args.get("page", 1), args.get("page_size", 25)
    forms = (query.order_by(AppraisalForm.updated_at.desc(), AppraisalForm.id.desc())
             .offset((page - 1) * page_size).limit(page_size).all())
    return {"items": [serialize_summary(form, user) for form in forms], "total": total, "page": page,
            "pageSize": page_size, "canCreate": access.can_build_forms(user, project.id)}


# ---- writing -----------------------------------------------------------------

def create_form(user, project_id, data):
    project = project_for(user, project_id, access.can_build_forms)
    form = AppraisalForm(project_id=project.id, title=BLANK_TITLE, source=data.get("source", "blank"),
                         created_by_id=user.id, updated_by_id=user.id)
    form.sections.append(AppraisalFormSection(key=new_key("s"), title=FIRST_SECTION_TITLE, position=0))
    db.session.add(form)
    db.session.flush()
    form.family_id = form.id
    db.session.commit()
    return form


def _editable(user, form_id):
    form = form_for(user, form_id, access.can_build_forms)
    if form.status != "draft":
        abort(409, message="Only a draft form can be changed.")
    return form


def save_draft(user, form_id, document):
    """Replace the draft's definition with `document`, matching sections and questions by key."""
    form = _editable(user, form_id)
    form.title = document["title"].strip()
    form.description = document.get("description")
    form.updated_by_id = user.id

    sections_by_key = {section.key: section for section in form.sections}
    questions_by_key = {question.key: question for question in form.questions}
    kept_sections = []
    for position, incoming in enumerate(document["sections"]):
        section = sections_by_key.pop(incoming["key"], None) or AppraisalFormSection(key=incoming["key"], form=form)
        section.title, section.description, section.position = incoming["title"], incoming.get("description"), position
        kept_questions = []
        for question_position, fields in enumerate(incoming["questions"]):
            question = questions_by_key.pop(fields["key"], None) or AppraisalFormQuestion(key=fields["key"], form=form)
            question.type = fields["type"]
            question.label = fields["label"].strip()
            question.help_text = fields.get("help_text")
            question.mandatory = fields["mandatory"]
            question.answered_by = fields["answered_by"]
            question.weight = fields["weight"]
            question.settings = fields["settings"]
            question.condition = fields.get("condition")
            question.position = question_position
            kept_questions.append(question)
        section.questions = kept_questions
        kept_sections.append(section)
    # Questions that moved out of a removed section are kept by their new section; the rest go with it.
    for question in questions_by_key.values():
        db.session.delete(question)
    form.sections = kept_sections
    db.session.flush()
    db.session.commit()
    db.session.refresh(form)
    return form


def delete_draft(user, form_id):
    form = _editable(user, form_id)
    db.session.delete(form)
    db.session.commit()
