"""Forms: thin routes; every access decision is made in ``access.py`` through the services."""
from flask import g
from flask.views import MethodView

from app.appraisals import bp
from app.appraisals.access import APPRAISAL_ROLE_TYPES
from app.appraisals.common import DataEnvelopeSchema, ok
from app.appraisals.forms import services
from app.appraisals.forms.schemas import FormCreateSchema, FormDocumentSchema, FormListQuerySchema
from app.auth import require_feature, require_role_types

CREATED_MESSAGES = {
    "blank": "Draft form created.",
    "template": "Form created from the template. Edit anything before sending.",
    "copy": "Form copied. Edit anything before sending.",
}


@bp.route("/projects/<int:project_id>/forms")
class ProjectForms(MethodView):
    @require_feature("appraisals", access="read")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.arguments(FormListQuerySchema, location="query")
    @bp.response(200, DataEnvelopeSchema)
    def get(self, args, project_id):
        return ok(services.list_forms(g.user, project_id, args), "Forms retrieved.")

    @require_feature("appraisals", access="write")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.arguments(FormCreateSchema)
    @bp.response(201, DataEnvelopeSchema)
    def post(self, data, project_id):
        form = services.create_form(g.user, project_id, data)
        return ok(services.serialize_form(form, g.user), CREATED_MESSAGES[form.source], 201)


@bp.route("/forms/<int:form_id>")
class Form(MethodView):
    @require_feature("appraisals", access="read")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.response(200, DataEnvelopeSchema)
    def get(self, form_id):
        return ok(services.serialize_form(services.form_for(g.user, form_id), g.user), "Form retrieved.")

    @require_feature("appraisals", access="write")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.arguments(FormDocumentSchema)
    @bp.response(200, DataEnvelopeSchema)
    def put(self, document, form_id):
        form = services.save_draft(g.user, form_id, document)
        return ok(services.serialize_form(form, g.user), "Draft saved.")

    @require_feature("appraisals", access="write")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.response(200, DataEnvelopeSchema)
    def delete(self, form_id):
        services.delete_draft(g.user, form_id)
        return ok(None, "Draft deleted.")
