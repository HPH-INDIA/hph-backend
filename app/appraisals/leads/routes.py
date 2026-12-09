"""Lead review: thin routes; every access decision is made in ``access.py`` through the services."""
from flask import g
from flask.views import MethodView

from app.appraisals import bp
from app.appraisals.access import APPRAISAL_ROLE_TYPES
from app.appraisals.common import DataEnvelopeSchema, ok
from app.appraisals.leads import services
from app.appraisals.leads.schemas import SkipLeadSchema
from app.auth import require_feature, require_role_types


@bp.route("/assignments/<int:assignment_id>/lead-review/send")
class LeadReviewSend(MethodView):
    @require_feature("appraisals", access="write")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.response(200, DataEnvelopeSchema)
    def post(self, assignment_id):
        view, message = services.send(g.user, assignment_id)
        return ok(view, message)


@bp.route("/assignments/<int:assignment_id>/lead-review/skip")
class LeadReviewSkip(MethodView):
    @require_feature("appraisals", access="write")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.arguments(SkipLeadSchema)
    @bp.response(200, DataEnvelopeSchema)
    def post(self, data, assignment_id):
        return ok(services.skip(g.user, assignment_id, data["reason"]), "Lead review skipped. You can now review and finalise.")


@bp.route("/team/forms")
class TeamForms(MethodView):
    @require_feature("appraisals", access="read")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.response(200, DataEnvelopeSchema)
    def get(self):
        return ok(services.team_forms(g.user), "Team forms retrieved.")
