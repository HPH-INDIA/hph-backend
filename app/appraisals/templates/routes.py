"""Templates: thin routes; every access decision is made in ``access.py`` through the services."""
from flask import g
from flask.views import MethodView

from app.appraisals import bp
from app.appraisals.access import APPRAISAL_ROLE_TYPES
from app.appraisals.common import DataEnvelopeSchema, ok
from app.appraisals.templates import services
from app.appraisals.templates.schemas import TemplateCreateSchema, TemplateShareSchema
from app.auth import require_feature, require_role_types


@bp.route("/projects/<int:project_id>/templates")
class ProjectTemplates(MethodView):
    @require_feature("appraisals", access="read")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.response(200, DataEnvelopeSchema)
    def get(self, project_id):
        return ok(services.list_templates(g.user, project_id), "Templates retrieved.")


@bp.route("/forms/<int:form_id>/template")
class FormTemplate(MethodView):
    @require_feature("appraisals", access="write")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.arguments(TemplateCreateSchema)
    @bp.response(201, DataEnvelopeSchema)
    def post(self, data, form_id):
        template = services.save_as_template(g.user, form_id, data)
        return ok(services.serialize_template(template, g.user),
                  f"Saved to the {template.project.name} template library.", 201)


@bp.route("/templates/<int:template_id>")
class Template(MethodView):
    @require_feature("appraisals", access="write")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.arguments(TemplateShareSchema)
    @bp.response(200, DataEnvelopeSchema)
    def patch(self, data, template_id):
        template = services.set_shared(g.user, template_id, data["shared"])
        message = "Template shared with every project." if template.shared else "Template no longer shared."
        return ok(services.serialize_template(template, g.user), message)

    @require_feature("appraisals", access="write")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.response(200, DataEnvelopeSchema)
    def delete(self, template_id):
        services.delete_template(g.user, template_id)
        return ok(None, "Template deleted.")
