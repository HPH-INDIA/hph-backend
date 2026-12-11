"""My appraisals: thin routes; every access decision is made in ``access.py`` through the services."""
from flask import g
from flask.views import MethodView

from app.appraisals import assignment_view, bp
from app.appraisals.access import APPRAISAL_ROLE_TYPES
from app.appraisals.common import DataEnvelopeSchema, ok
from app.appraisals.events import services as events
from app.appraisals.mine import services
from app.appraisals.mine.schemas import MyListQuerySchema, SaveAnswersSchema
from app.appraisals.notifications import services as notifications
from app.auth import require_feature, require_role_types


@bp.route("/my/assignments")
class MyAssignments(MethodView):
    @require_feature("appraisals", access="read")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.arguments(MyListQuerySchema, location="query")
    @bp.response(200, DataEnvelopeSchema)
    def get(self, args):
        return ok(services.list_mine(g.user, args), "Appraisals retrieved.")


@bp.route("/assignments/<int:assignment_id>")
class Assignment(MethodView):
    @require_feature("appraisals", access="read")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.response(200, DataEnvelopeSchema)
    def get(self, assignment_id):
        view = assignment_view.get_assignment(g.user, assignment_id)
        events.record_view(g.user, assignment_id)
        notifications.mark_read_for_assignment(g.user, assignment_id)
        return ok(view, "Appraisal retrieved.")


@bp.route("/assignments/<int:assignment_id>/answers")
class AssignmentAnswers(MethodView):
    @require_feature("appraisals", access="write")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.arguments(SaveAnswersSchema)
    @bp.response(200, DataEnvelopeSchema)
    def patch(self, data, assignment_id):
        # Autosave: no message, so the browser raises no toast.
        return ok(services.save_answers(g.user, assignment_id, data["answers"]), "")


@bp.route("/assignments/<int:assignment_id>/submit")
class AssignmentSubmit(MethodView):
    @require_feature("appraisals", access="write")
    @require_role_types(*APPRAISAL_ROLE_TYPES)
    @bp.response(200, DataEnvelopeSchema)
    def post(self, assignment_id):
        data, message = services.submit(g.user, assignment_id)
        return ok(data, message)
