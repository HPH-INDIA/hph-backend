"""Closing a form: thin routes; every access decision is made in ``access.py`` through the services."""
from flask import g
from flask.views import MethodView

from app.appraisals import bp
from app.appraisals.access import APPRAISAL_ROLE_TYPES
from app.appraisals.closing import services
from app.appraisals.common import DataEnvelopeSchema, ok
from app.auth import require_feature, require_role_types


@bp.route("/forms/<int:form_id>/close")
class FormClose(MethodView):
    @require_feature("appraisals", access="write")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.response(200, DataEnvelopeSchema)
    def post(self, form_id):
        summary, message = services.close_form(g.user, form_id)
        return ok(summary, message)
