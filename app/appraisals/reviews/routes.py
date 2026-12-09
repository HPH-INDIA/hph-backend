"""Reviews: thin routes; every access decision is made in ``access.py`` through the services."""
from flask import g
from flask.views import MethodView

from app.appraisals import bp
from app.appraisals.access import APPRAISAL_ROLE_TYPES
from app.appraisals.common import DataEnvelopeSchema, ok
from app.appraisals.reviews import services
from app.appraisals.reviews.schemas import SaveReviewSchema
from app.auth import require_feature, require_role_types


@bp.route("/assignments/<int:assignment_id>/review")
class AssignmentReview(MethodView):
    @require_feature("appraisals", access="write")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.arguments(SaveReviewSchema)
    @bp.response(200, DataEnvelopeSchema)
    def patch(self, data, assignment_id):
        # Autosave: no message, so the browser raises no toast.
        return ok(services.save_review(g.user, assignment_id, data), "")


@bp.route("/assignments/<int:assignment_id>/finalise")
class AssignmentFinalise(MethodView):
    @require_feature("appraisals", access="write")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.response(200, DataEnvelopeSchema)
    def post(self, assignment_id):
        view, employee_name = services.finalise(g.user, assignment_id)
        return ok(view, f"Finalised. {employee_name} can now see the result.")
