"""History: thin routes; every access decision is made in ``access.py``."""
from flask import g
from flask.views import MethodView

from app.appraisals import access, bp
from app.appraisals.access import APPRAISAL_ROLE_TYPES
from app.appraisals.common import DataEnvelopeSchema, ok
from app.appraisals.events import history
from app.auth import require_feature, require_role_types


@bp.route("/assignments/<int:assignment_id>/history")
class AssignmentHistory(MethodView):
    @require_feature("appraisals", access="read")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.response(200, DataEnvelopeSchema)
    def get(self, assignment_id):
        assignment, viewer = access.history_viewer(g.user, assignment_id)
        return ok(history.history(assignment, viewer), "History retrieved.")
