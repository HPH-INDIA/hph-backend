"""The one place that decides who may do what on appraisals.

How the server recognises each person (spec, access model):

- manager: manager role type; full control of their own project's appraisals.
- lead: reviews as a lead on their own project.
- employee and lead: may be assigned forms of their own.
- admin: a per-project grant (Read, Write or Create); without one, nothing.
- super admin: Read on every project, and manages admin grants.
- client: nothing (refused by the feature check and the client gate).

The ``appraisals`` feature only decides whether the section appears; every
project-scoped decision is made here.
"""
from flask_smorest import abort

from app.extensions import db
from app.users.models import Project

APPRAISAL_ROLE_TYPES = ("super_admin", "admin", "manager", "lead", "employee")
ASSIGNABLE_ROLE_TYPES = ("employee", "lead")

LEVEL_MANAGER = "manager"
LEVEL_LEAD = "lead"
LEVEL_READ = "read"
LEVEL_WRITE = "write"
LEVEL_CREATE = "create"

# Each level includes everything below it. A lead's level stands apart: it
# satisfies only a check that asks for "lead".
_LEVEL_RANK = {LEVEL_READ: 1, LEVEL_WRITE: 2, LEVEL_CREATE: 3, LEVEL_MANAGER: 4}


def role_type(user):
    return user.role.role_type.code if user is not None and user.role is not None else None


def project_levels(user):
    """The projects `user` can act on, as (project, level) pairs ordered by project name."""
    code = role_type(user)
    if code == "super_admin":
        return [(project, LEVEL_READ) for project in Project.query.order_by(Project.name, Project.id).all()]
    if code in (LEVEL_MANAGER, LEVEL_LEAD) and user.project is not None:
        return [(user.project, code)]
    if code == "admin":
        # An admin acts only on projects a Super Admin has granted; with no grants, none.
        from app.appraisals.context.models import ProjectGrant
        grants = (ProjectGrant.query.join(Project, Project.id == ProjectGrant.project_id)
                  .filter(ProjectGrant.admin_id == user.id).order_by(Project.name, Project.id).all())
        return [(grant.project, grant.level) for grant in grants]
    return []


def project_level(user, project):
    """`user`'s level on `project` (manager, lead, create, write or read), or None for no access."""
    return next((level for granted, level in project_levels(user) if granted.id == project.id), None)


def level_satisfies(level, needed):
    if level is None:
        return False
    return level == needed or _LEVEL_RANK.get(level, 0) >= _LEVEL_RANK.get(needed, len(_LEVEL_RANK) + 1)


def require_project_level(user, project_id, needed):
    """The shared check for every project-scoped call: returns the project when `user` holds at
    least `needed` on it (read < write < create < manager; "lead" only for a lead), else aborts
    404 for an unknown project and 403 otherwise."""
    project = db.session.get(Project, project_id)
    if project is None:
        abort(404, message="Project not found.")
    if not level_satisfies(project_level(user, project), needed):
        abort(403, message="You do not have access to this project's appraisals.")
    return project


def reviews_as_lead(user):
    return role_type(user) == "lead" and user.project_id is not None


def may_have_own_assignments(user):
    return role_type(user) in ASSIGNABLE_ROLE_TYPES


def can_manage_grants(user):
    return role_type(user) == "super_admin"


# ---- forms -------------------------------------------------------------------

# Levels that see a project's forms, and levels that may create, edit and delete them.
# Admins with Create join FORM_BUILD_LEVELS when admin building is switched on.
FORM_VIEW_LEVELS = (LEVEL_MANAGER, LEVEL_READ, LEVEL_WRITE, LEVEL_CREATE)
FORM_BUILD_LEVELS = (LEVEL_MANAGER,)


def project_level(user, project_id):
    """`user`'s level on the project with `project_id`, or None when they cannot act on it."""
    return next((level for project, level in project_levels(user) if project.id == project_id), None)


def can_view_forms(user, project_id):
    return project_level(user, project_id) in FORM_VIEW_LEVELS


def can_build_forms(user, project_id):
    return project_level(user, project_id) in FORM_BUILD_LEVELS
