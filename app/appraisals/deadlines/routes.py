"""Deadlines: thin routes; every access decision is made in ``access.py`` through the services."""
from flask import g
from flask.views import MethodView

from app.appraisals import bp
from app.appraisals.access import APPRAISAL_ROLE_TYPES
from app.appraisals.common import DataEnvelopeSchema, ok
from app.appraisals.deadlines import services
from app.appraisals.deadlines.schemas import ExtendSchema, RemindSchema
from app.auth import require_feature, require_role_types


@bp.route("/forms/<int:form_id>/deadline-extensions")
class FormDeadlineExtensions(MethodView):
    @require_feature("appraisals", access="read")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.response(200, DataEnvelopeSchema)
    def get(self, form_id):
        return ok(services.extendable_people(g.user, form_id), "People retrieved.")

    @require_feature("appraisals", access="write")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.arguments(ExtendSchema)
    @bp.response(200, DataEnvelopeSchema)
    def post(self, data, form_id):
        result, message = services.extend(g.user, form_id, data)
        return ok(result, message)


@bp.route("/forms/<int:form_id>/reminders")
class FormReminders(MethodView):
    @require_feature("appraisals", access="write")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.arguments(RemindSchema)
    @bp.response(200, DataEnvelopeSchema)
    def post(self, data, form_id):
        result, message = services.remind(g.user, form_id, data)
        return ok(result, message)
