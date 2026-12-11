"""Files: thin routes; who may attach, remove or open a file is decided in ``access.py`` through the services."""
from flask import g
from flask.views import MethodView

from app.appraisals import bp
from app.appraisals.access import APPRAISAL_ROLE_TYPES
from app.appraisals.common import DataEnvelopeSchema, ok
from app.appraisals.files import services
from app.appraisals.files.schemas import AttachFileSchema
from app.auth import require_feature, require_role_types


@bp.route("/assignments/<int:assignment_id>/files")
class AssignmentFiles(MethodView):
    @require_feature("appraisals", access="write")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.arguments(AttachFileSchema)
    @bp.response(201, DataEnvelopeSchema)
    def post(self, data, assignment_id):
        # Shown beside the question, not as a toast.
        return ok(services.attach(g.user, assignment_id, data), "", 201)


@bp.route("/files/<int:file_id>")
class AppraisalFileItem(MethodView):
    @require_feature("appraisals", access="read")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.response(200, DataEnvelopeSchema)
    def get(self, file_id):
        return ok(services.download(g.user, file_id), "")

    @require_feature("appraisals", access="write")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.response(200, DataEnvelopeSchema)
    def delete(self, file_id):
        return ok(services.remove(g.user, file_id), "")
