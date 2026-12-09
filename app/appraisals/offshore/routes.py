"""Offshore (signed in): thin routes; every access decision is made in ``access.py`` through the services."""
from flask import g
from flask.views import MethodView

from app.appraisals import bp
from app.appraisals.access import APPRAISAL_ROLE_TYPES
from app.appraisals.common import DataEnvelopeSchema, ok
from app.appraisals.offshore import services
from app.appraisals.offshore.schemas import CreateShareSchema
from app.auth import require_feature, require_role_types


@bp.route("/assignments/<int:assignment_id>/offshore-shares")
class AssignmentOffshoreShares(MethodView):
    @require_feature("appraisals", access="read")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.response(200, DataEnvelopeSchema)
    def get(self, assignment_id):
        return ok(services.list_shares(g.user, assignment_id), "Offshore reviews retrieved.")

    @require_feature("appraisals", access="write")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.arguments(CreateShareSchema)
    @bp.response(201, DataEnvelopeSchema)
    def post(self, data, assignment_id):
        result, message = services.create_share(g.user, assignment_id, data)
        return ok(result, message, 201)


@bp.route("/offshore-shares/<int:share_id>/resend")
class OffshoreShareResend(MethodView):
    @require_feature("appraisals", access="write")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.response(200, DataEnvelopeSchema)
    def post(self, share_id):
        result, message = services.resend(g.user, share_id)
        return ok(result, message)


@bp.route("/offshore-shares/<int:share_id>/revoke")
class OffshoreShareRevoke(MethodView):
    @require_feature("appraisals", access="write")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.response(200, DataEnvelopeSchema)
    def post(self, share_id):
        result, message = services.revoke(g.user, share_id)
        return ok(result, message)
