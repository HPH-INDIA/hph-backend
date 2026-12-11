"""Change requests: thin routes; every access decision is made in ``access.py`` through the services."""
from flask import g
from flask.views import MethodView

from app.appraisals import bp
from app.appraisals.access import APPRAISAL_ROLE_TYPES
from app.appraisals.changes import services
from app.appraisals.changes.schemas import RequestChangesSchema
from app.appraisals.common import DataEnvelopeSchema, ok
from app.auth import require_feature, require_role_types


@bp.route("/assignments/<int:assignment_id>/changes")
class AssignmentChanges(MethodView):
    @require_feature("appraisals", access="write")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.arguments(RequestChangesSchema)
    @bp.response(200, DataEnvelopeSchema)
    def post(self, data, assignment_id):
        view, employee_name, count = services.request_changes(g.user, assignment_id, data)
        return ok(view, f"{employee_name} has been asked to update {count} question{'' if count == 1 else 's'}.")
