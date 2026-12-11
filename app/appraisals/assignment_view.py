"""The assignment view: one assignment shaped for whoever reads it, per the spec's visibility table. Each area adds what
its part of the view shows for the caller; a lead's view is built apart and takes nothing meant for other viewers.

Every workflow action that answers with the updated appraisal (submit aside, which answers with the employee's own
view) returns this view. Access is decided in ``access.py``. The clock is ``forms.services.india_now``.
"""
from app.appraisals import access
from app.appraisals.admin_comments import services as admin_comments
from app.appraisals.changes import services as changes
from app.appraisals.forms import services as form_services
from app.appraisals.leads import services as lead_reviews
from app.appraisals.mine import services as mine
from app.appraisals.offshore import services as offshore
from app.appraisals.results import services as results
from app.appraisals.reviews import services as reviews


def get_assignment(user, assignment_id):
    assignment, is_assignee = access.assignment_access(user, assignment_id, allow_lead=True)
    if access.reads_as_lead(user, assignment):
        # The lead's view is complete here; nothing added for other viewers below may reach a lead.
        # The result card's fields (finalisation, overall rating, acknowledgement) are not part of a lead's view.
        view = mine.serialize_assignment(assignment, False, form_services.india_now())
        for key in results.card_fields(assignment):
            view.pop(key, None)
        return {**view, **lead_reviews.for_lead(assignment)}
    return {**mine.serialize_assignment(assignment, is_assignee, form_services.india_now()),
            **reviews.for_viewer(user, assignment, is_assignee), **lead_reviews.for_manager(user, assignment, is_assignee),
            **changes.for_viewer(user, assignment, is_assignee),
            **offshore.for_viewer(user, assignment, is_assignee),
            **admin_comments.for_viewer(user, assignment, is_assignee),
            **results.for_caller(user, assignment, is_assignee)}
