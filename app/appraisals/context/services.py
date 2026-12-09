from app.appraisals import access
from app.appraisals.context.schemas import ContextSchema


def badge_counts(user):
    """Reviews waiting for `user` and their unread appraisal notices; nothing produces either yet."""
    return {"reviews_waiting": 0, "unread_notices": 0}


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
