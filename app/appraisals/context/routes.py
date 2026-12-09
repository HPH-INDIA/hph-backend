from flask import g
from flask.views import MethodView

from app.appraisals import bp
from app.appraisals.access import APPRAISAL_ROLE_TYPES
from app.appraisals.common import DataEnvelopeSchema, ok
from app.appraisals.context import services
from app.appraisals.context.schemas import GrantQuerySchema, GrantSetSchema
from app.auth import require_feature, require_role_types


@bp.route("/context")
class Context(MethodView):
    @require_feature("appraisals", access="read")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.response(200, DataEnvelopeSchema)
    def get(self):
        return ok(services.context_for(g.user), "Appraisal access loaded.")


@bp.route("/grants")
class Grants(MethodView):
    @require_feature("appraisals", access="read")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.arguments(GrantQuerySchema, location="query")
    @bp.response(200, DataEnvelopeSchema)
    def get(self, args):
        return ok(services.list_grants(g.user, args["project_id"]), "Appraisal access loaded.")

    @require_feature("appraisals", access="write")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.arguments(GrantSetSchema)
    @bp.response(200, DataEnvelopeSchema)
    def patch(self, data):
        row, message = services.set_grant(g.user, data["project_id"], data["user_id"], data["level"])
        return ok(row, message)
