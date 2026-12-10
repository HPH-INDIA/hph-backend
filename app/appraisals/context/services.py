from flask_smorest import abort

from app.appraisals import access
from app.appraisals.assignments import services as assignment_services
from app.appraisals.context.models import ProjectGrant
from app.appraisals.context.schemas import ContextSchema, GrantRowSchema
from app.appraisals.events import services as events
from app.extensions import db
from app.roles.models import Role, RoleType
from app.users.models import Project, User

NO_LEVEL = "none"


def badge_counts(user):
    """Responses waiting for `user`'s review as manager or as lead, their own appraisals waiting to be filled or
    updated, and their unread appraisal notices."""
    from app.appraisals.leads import services as lead_reviews
    from app.appraisals.notifications import services as notifications
    return {"reviews_waiting": assignment_services.waiting_for_manager_count(user) + lead_reviews.waiting_for_lead_count(user),
            "forms_to_fill": notifications.forms_to_fill_count(user),
            "unread_notices": notifications.unread_count(user)}


def context_for(user):
    return ContextSchema().dump({
        "role_type": access.role_type(user),
        "projects": [{"id": project.id, "name": project.name, "level": level}
                     for project, level in access.project_levels(user)],
        "reviews_as_lead": access.reviews_as_lead(user),
        "may_have_own_assignments": access.may_have_own_assignments(user),
        "can_manage_grants": access.can_manage_grants(user),
        "badges": badge_counts(user),
    })


# ---- grants ------------------------------------------------------------------

def _require_grant_manager(user):
    if not access.can_manage_grants(user):
        abort(403, message="Only a Super Admin can manage appraisal access.")


def _project_or_404(project_id):
    project = db.session.get(Project, project_id)
    if project is None:
        abort(404, message="Project not found.")
    return project


def _full_name(user):
    return f"{user.first_name} {user.last_name}".strip()


def _admins():
    return (User.query.join(Role, Role.id == User.role_id).join(RoleType, RoleType.id == Role.role_type_id)
            .filter(RoleType.code == "admin", User.is_active.is_(True)))


def list_grants(user, project_id):
    """Every active admin with their level on `project_id` ("none" when they hold no grant)."""
    _require_grant_manager(user)
    project = _project_or_404(project_id)
    admins = _admins().order_by(User.first_name, User.last_name, User.id).all()
    levels = dict(db.session.query(ProjectGrant.admin_id, ProjectGrant.level)
                  .filter(ProjectGrant.project_id == project.id).all())
    rows = [{"user_id": admin.id, "name": _full_name(admin), "email": admin.email, "emp_id": admin.emp_id,
             "level": levels.get(admin.id, NO_LEVEL)} for admin in admins]
    return {"items": GrantRowSchema(many=True).dump(rows), "total": len(rows)}


def _grant_row(admin, level):
    return GrantRowSchema().dump({"user_id": admin.id, "name": _full_name(admin), "email": admin.email,
                                  "emp_id": admin.emp_id, "level": level})


def set_grant(user, project_id, admin_id, level):
    """Give `admin_id` `level` on `project_id`; "none" removes the grant. Returns (row, message)."""
    _require_grant_manager(user)
    project = _project_or_404(project_id)
    admin = _admins().filter(User.id == admin_id).one_or_none()
    if admin is None:
        abort(422, message="Only an active admin can hold appraisal access.")
    grant = ProjectGrant.query.filter_by(project_id=project.id, admin_id=admin.id).one_or_none()
    before = grant.level if grant is not None else NO_LEVEL
    if level == NO_LEVEL:
        if grant is not None:
            db.session.delete(grant)
        message = f"{_full_name(admin)} no longer has access to {project.name}."
    else:
        if grant is None:
            grant = ProjectGrant(project_id=project.id, admin_id=admin.id)
            db.session.add(grant)
        grant.level = level
        grant.granted_by_id = user.id
        message = f"{_full_name(admin)} now has {level.capitalize()} on {project.name}."
    if level != before:
        action = "grant_added" if before == NO_LEVEL else "grant_removed" if level == NO_LEVEL else "grant_changed"
        events.record(action, user, project=project,
                      details={"adminId": admin.id, "adminName": _full_name(admin), "before": before, "after": level})
    db.session.commit()
    return _grant_row(admin, level), message
