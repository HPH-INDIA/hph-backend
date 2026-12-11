"""Results: thin routes; every access decision is made in ``access.py`` through the services."""
from flask import g
from flask.views import MethodView

from app.appraisals import bp
from app.appraisals.access import APPRAISAL_ROLE_TYPES
from app.appraisals.common import DataEnvelopeSchema, ok
from app.appraisals.results import services
from app.appraisals.results.schemas import AcknowledgeSchema
from app.auth import require_feature, require_role_types


@bp.route("/assignments/<int:assignment_id>/acknowledge")
class AssignmentAcknowledge(MethodView):
    @require_feature("appraisals", access="write")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.arguments(AcknowledgeSchema)
    @bp.response(200, DataEnvelopeSchema)
    def post(self, data, assignment_id):
        return ok(services.acknowledge(g.user, assignment_id, data.get("comment")), "Acknowledged. Your manager has been notified.")
