"""Sheets: thin routes; who may export is decided in ``access.py`` through the services."""
from flask import g
from flask.views import MethodView

from app.appraisals import bp
from app.appraisals.access import APPRAISAL_ROLE_TYPES
from app.appraisals.common import DataEnvelopeSchema, ok
from app.appraisals.sheets import services
from app.appraisals.sheets.schemas import ExportLogSchema
from app.auth import require_feature, require_role_types


@bp.route("/forms/<int:form_id>/sheet")
class ProjectSheet(MethodView):
    @require_feature("appraisals", access="read")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.response(200, DataEnvelopeSchema)
    def get(self, form_id):
        return ok(services.project_sheet(g.user, form_id), "Sheet retrieved.")


@bp.route("/exports")
class ExportLog(MethodView):
    # Logging an export only reads the appraisal, so read access to the feature is enough. No message, so no toast.
    @require_feature("appraisals", access="read")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.arguments(ExportLogSchema)
    @bp.response(201, DataEnvelopeSchema)
    def post(self, data):
        return ok(services.log_export(g.user, data), "", 201)
