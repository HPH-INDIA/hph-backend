"""Templates: save a form as one, list a project's library, share with every project, delete. Access is decided in ``access.py``."""
from datetime import datetime, timezone

from flask_smorest import abort
from sqlalchemy import or_

from app.appraisals import access
from app.appraisals.events import services as events
from app.appraisals.forms import services as forms
from app.appraisals.templates.models import AppraisalTemplate
from app.extensions import db

SHARED_NOT_DELETED = "A shared template can't be deleted."


def _iso(value):
    return value.isoformat() if value is not None else None


def _name(user):
    return f"{user.first_name} {user.last_name}".strip() if user is not None else None


def _offered(project):
    """Templates a project is offered: its own and every shared one."""
    return AppraisalTemplate.query.filter(or_(AppraisalTemplate.project_id == project.id,
                                              AppraisalTemplate.shared.is_(True)))


def offered_to(project, template_id):
    template = _offered(project).filter(AppraisalTemplate.id == template_id).one_or_none()
    if template is None:
        abort(404, message="Template not found.")
    return template


def _may_delete(user, template):
    """A manager or an admin with Create, for their own project's unshared template. A Super Admin shares and reads
    templates but deletes none."""
    if template.shared or template.project is None:
        return False
    return access.can_build_forms(user, template.project)


def serialize_template(template, user):
    sections = (template.definition or {}).get("sections", [])
    return {
        "id": template.id,
        "name": template.name,
        "description": template.description,
        "projectId": template.project_id,
        "shared": template.shared,
        "sharedAt": _iso(template.shared_at),
        "sharedBy": _name(template.shared_by),
        "sectionCount": len(sections),
        "questionCount": sum(len(section.get("questions", [])) for section in sections),
        "createdAt": _iso(template.created_at),
        "canDelete": _may_delete(user, template),
        # A template with no project of its own (the seeded one) stays shared.
        "canShare": access.can_share_templates(user) and template.project_id is not None,
    }


def list_templates(user, project_id):
    """The project's library: its own templates and the shared ones. For its builders, and for a Super Admin to share."""
    needed = access.LEVEL_READ if access.can_share_templates(user) else access.FORM_BUILD_LEVEL
    project = access.require_project_level(user, project_id, needed)
    templates = _offered(project).order_by(AppraisalTemplate.name, AppraisalTemplate.id).all()
    return {"items": [serialize_template(template, user) for template in templates], "total": len(templates)}


def save_as_template(user, form_id, data):
    form = forms.form_for(user, form_id, access.FORM_BUILD_LEVEL)
    template = AppraisalTemplate(name=data["name"].strip(), description=form.description, project_id=form.project_id,
                                 definition=forms.definition_of(form), created_by_id=user.id)
    db.session.add(template)
    db.session.flush()
    events.record("template_created", user, project=form.project_id, form=form,
                  details={"templateId": template.id, "name": template.name})
    db.session.commit()
    return template


def _template(template_id):
    template = db.session.get(AppraisalTemplate, template_id)
    if template is None:
        abort(404, message="Template not found.")
    return template


def set_shared(user, template_id, shared):
    if not access.can_share_templates(user):
        abort(403, message="Only a Super Admin can share a template.")
    template = _template(template_id)
    if not shared and template.project_id is None:
        abort(409, message="This template has no project of its own, so it stays shared.")
    if template.shared != shared:
        template.shared = shared
        template.shared_by_id = user.id if shared else None
        template.shared_at = datetime.now(timezone.utc) if shared else None
        events.record("template_shared" if shared else "template_unshared", user, project=template.project_id,
                      details={"templateId": template.id, "name": template.name})
        db.session.commit()
    return template


def delete_template(user, template_id):
    template = _template(template_id)
    if not _may_delete(user, template):
        abort(403, message=SHARED_NOT_DELETED if template.shared else "You can't delete this template.")
    events.record("template_deleted", user, project=template.project_id,
                  details={"templateId": template.id, "name": template.name})
    db.session.delete(template)
    db.session.commit()
