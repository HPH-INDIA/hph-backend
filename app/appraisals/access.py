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
from app.users.models import Project

APPRAISAL_ROLE_TYPES = ("super_admin", "admin", "manager", "lead", "employee")
ASSIGNABLE_ROLE_TYPES = ("employee", "lead")

LEVEL_MANAGER = "manager"
LEVEL_LEAD = "lead"
LEVEL_READ = "read"


def role_type(user):
    return user.role.role_type.code if user is not None and user.role is not None else None


def project_levels(user):
    """The projects `user` can act on, as (project, level) pairs ordered by project name."""
    code = role_type(user)
    if code == "super_admin":
        return [(project, LEVEL_READ) for project in Project.query.order_by(Project.name, Project.id).all()]
    if code in (LEVEL_MANAGER, LEVEL_LEAD) and user.project is not None:
        return [(user.project, code)]
    # An admin acts only on projects a Super Admin has granted; with no grants, none.
    return []


def reviews_as_lead(user):
    return role_type(user) == "lead" and user.project_id is not None


def may_have_own_assignments(user):
    return role_type(user) in ASSIGNABLE_ROLE_TYPES


def can_manage_grants(user):
    return role_type(user) == "super_admin"
