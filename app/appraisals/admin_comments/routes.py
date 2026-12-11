"""Admin comments: thin routes; who may add or see them is decided in ``access.py`` through the services."""
from flask import g
from flask.views import MethodView

from app.appraisals import bp
from app.appraisals.access import APPRAISAL_ROLE_TYPES
from app.appraisals.admin_comments import services
from app.appraisals.admin_comments.schemas import AddAdminCommentSchema
from app.appraisals.common import DataEnvelopeSchema, ok
from app.auth import require_feature, require_role_types


@bp.route("/assignments/<int:assignment_id>/admin-comments")
class AdminComments(MethodView):
    @require_feature("appraisals", access="write")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.arguments(AddAdminCommentSchema)
    @bp.response(201, DataEnvelopeSchema)
    def post(self, data, assignment_id):
        return ok(services.add(g.user, assignment_id, data), "Comment added.", 201)
