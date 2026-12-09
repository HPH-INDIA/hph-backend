"""Assignments: thin routes; every access decision is made in ``access.py`` through the services."""
from flask import g
from flask.views import MethodView

from app.appraisals import bp
from app.appraisals.access import APPRAISAL_ROLE_TYPES
from app.appraisals.assignments import services
from app.appraisals.assignments.schemas import ResponsesQuerySchema, ScheduleSchema, SendSchema
from app.appraisals.common import DataEnvelopeSchema, ok
from app.auth import require_feature, require_role_types


@bp.route("/forms/<int:form_id>/recipients")
class FormRecipients(MethodView):
    @require_feature("appraisals", access="read")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.response(200, DataEnvelopeSchema)
    def get(self, form_id):
        return ok(services.assign_step(g.user, form_id), "Recipients retrieved.")


@bp.route("/forms/<int:form_id>/send")
class FormSend(MethodView):
    @require_feature("appraisals", access="write")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.arguments(SendSchema)
    @bp.response(200, DataEnvelopeSchema)
    def post(self, data, form_id):
        result, message = services.send_form(g.user, form_id, data)
        return ok(result, message)


@bp.route("/forms/<int:form_id>/assignments")
class FormResponses(MethodView):
    @require_feature("appraisals", access="read")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.arguments(ResponsesQuerySchema, location="query")
    @bp.response(200, DataEnvelopeSchema)
    def get(self, args, form_id):
        return ok(services.list_responses(g.user, form_id, args), "Responses retrieved.")


@bp.route("/forms/<int:form_id>/schedule")
class FormSchedule(MethodView):
    @require_feature("appraisals", access="write")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.arguments(ScheduleSchema)
    @bp.response(200, DataEnvelopeSchema)
    def post(self, data, form_id):
        result, message = services.schedule_send(g.user, form_id, data)
        return ok(result, message)

    @require_feature("appraisals", access="write")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.response(200, DataEnvelopeSchema)
    def delete(self, form_id):
        result, message = services.cancel_schedule(g.user, form_id)
        return ok(result, message)
