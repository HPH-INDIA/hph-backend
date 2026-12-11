"""Offshore (public): the four calls the review page makes with no portal session. Each path is fixed and listed,
with POST only, in the session hook's exemption list; payload encryption and the origin check still apply. The body
is read here rather than through a schema so that any malformed request gets the same generic answer as an unknown
link (see ``public_services``)."""
from flask import request
from flask.views import MethodView

from app.appraisals import bp
from app.appraisals.common import DataEnvelopeSchema, ok
from app.appraisals.offshore import public_services as services

def _body():
    return request.get_json(silent=True)


@bp.route("/offshore-review/open")
class OffshoreReviewOpen(MethodView):
    @bp.response(200, DataEnvelopeSchema)
    def post(self):
        result, message = services.open_link(_body())
        return ok(result, message)


@bp.route("/offshore-review/verify")
class OffshoreReviewVerify(MethodView):
    @bp.response(200, DataEnvelopeSchema)
    def post(self):
        result, message = services.verify_code(_body())
        return ok(result, message)


@bp.route("/offshore-review/view")
class OffshoreReviewView(MethodView):
    @bp.response(200, DataEnvelopeSchema)
    def post(self):
        result, message = services.read_review(_body())
        return ok(result, message)


@bp.route("/offshore-review/submit")
class OffshoreReviewSubmit(MethodView):
    @bp.response(200, DataEnvelopeSchema)
    def post(self):
        result, message = services.submit_review(_body())
        return ok(result, message)
