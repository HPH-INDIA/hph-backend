"""Notifications: thin routes. A notice belongs to its recipient; nobody else can list or mark it."""
from flask import g
from flask.views import MethodView

from app.appraisals import bp
from app.appraisals.access import APPRAISAL_ROLE_TYPES
from app.appraisals.common import DataEnvelopeSchema, ok
from app.appraisals.notifications import services
from app.appraisals.notifications.schemas import NoticeListQuerySchema
from app.auth import require_feature, require_role_types


@bp.route("/notifications")
class Notices(MethodView):
    @require_feature("appraisals", access="read")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.arguments(NoticeListQuerySchema, location="query")
    @bp.response(200, DataEnvelopeSchema)
    def get(self, args):
        return ok(services.list_unread(g.user, args), "Notices retrieved.")


@bp.route("/notifications/<int:notice_id>/read")
class NoticeRead(MethodView):
    @require_feature("appraisals", access="read")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.response(200, DataEnvelopeSchema)
    def post(self, notice_id):
        # Opening a notice is not news to the person: no message, so no toast.
        return ok(services.mark_read(g.user, notice_id), "")


@bp.route("/notifications/read-all")
class NoticesReadAll(MethodView):
    @require_feature("appraisals", access="read")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.response(200, DataEnvelopeSchema)
    def post(self):
        return ok(services.mark_all_read(g.user), "All notices marked as read.")
