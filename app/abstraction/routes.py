from functools import wraps

from flask import g
from flask.views import MethodView
from flask_smorest import abort

from app.abstraction import bp, services, template
from app.abstraction.schemas import (
    AbstractorUpdateSchema, DataEnvelopeSchema, PatientListQuerySchema, PatientUpdateSchema, ProgressQuerySchema,
    ScopeQuerySchema,
    SheetDisconnectSchema, SheetLinkSchema, SyncSchema,
)
from app.abstraction.sheet_client import SheetError
from app.abstraction.workbook import SheetLayoutError
from app.auth import require_feature
from app.extensions import db

FEATURE = services.FEATURE


def plural(count, noun):
    return f"{count} {noun}{'' if count == 1 else 's'}"


def ok(data, message="OK", status=200):
    return {"status": status, "message": message, "data": data}


def sheet_errors(view):
    """Turn sheet problems into a clear message instead of a 500."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        try:
            return view(*args, **kwargs)
        except SheetError as error:
            db.session.rollback()
            abort(error.status, message=error.message, code=error.code)
        except SheetLayoutError as error:
            db.session.rollback()
            abort(422, message=str(error), code="bad_layout")
    return wrapped


def require_sheet_admin(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not services.can_manage_sheet(g.user):
            abort(403, message="Only an admin can link, read or write the master sheet.")
        return view(*args, **kwargs)
    return wrapped


def require_oversight(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not services.is_oversight(g.user):
            abort(403, message="This action is for managers and admins.")
        return view(*args, **kwargs)
    return wrapped


@bp.route("/template")
class Template(MethodView):
    @require_feature(FEATURE)
    @bp.response(200, DataEnvelopeSchema)
    def get(self):
        return ok(template.describe(), "Template retrieved.")


@bp.route("/sheet")
class Sheet(MethodView):
    @require_feature(FEATURE)
    @bp.response(200, DataEnvelopeSchema)
    def get(self):
        return ok(services.serialize_sheet(g.user), "Sheet retrieved.")

    @require_feature(FEATURE, access="write")
    @require_sheet_admin
    @bp.arguments(SheetLinkSchema)
    @bp.response(200, DataEnvelopeSchema)
    @sheet_errors
    def put(self, data):
        counts = services.connect_sheet(g.user, data["link"], data["replace"])
        message = f"Sheet linked. {plural(counts['total'], 'patient')} loaded."
        if counts["resumed"]:
            message = f"Sheet linked again. {plural(counts['total'], 'patient')} resumed where they were left."
        return ok({"sheet": services.serialize_sheet(g.user), "counts": counts}, message)

    @require_feature(FEATURE, access="write")
    @require_sheet_admin
    @bp.arguments(SheetDisconnectSchema)
    @bp.response(200, DataEnvelopeSchema)
    def delete(self, data):
        result = services.disconnect_sheet(g.user, data["discard"])
        return ok(result, "Sheet disconnected. Its patients were removed from the app.")


@bp.route("/sheet/earlier/<int:sheet_id>")
class EarlierSheet(MethodView):
    @require_feature(FEATURE, access="write")
    @require_sheet_admin
    @bp.response(200, DataEnvelopeSchema)
    def delete(self, sheet_id):
        result = services.remove_earlier_sheet(g.user, sheet_id)
        return ok(result, f"Earlier sheet removed with its {plural(result['removed'], 'patient')}.")


@bp.route("/sheet/refresh")
class SheetRefresh(MethodView):
    @require_feature(FEATURE, access="write")
    @require_sheet_admin
    @bp.response(200, DataEnvelopeSchema)
    @sheet_errors
    def post(self):
        counts = services.refresh_sheet(g.user)
        return ok(counts, f"Sheet read. {counts['added']} added, {counts['removed']} removed.")


@bp.route("/dashboard")
class Dashboard(MethodView):
    @require_feature(FEATURE)
    @bp.arguments(ScopeQuerySchema, location="query")
    @bp.response(200, DataEnvelopeSchema)
    def get(self, args):
        return ok(services.dashboard(g.user, args["abstractor_id"]), "Dashboard retrieved.")


@bp.route("/progress")
class Progress(MethodView):
    @require_feature(FEATURE)
    @bp.arguments(ProgressQuerySchema, location="query")
    @bp.response(200, DataEnvelopeSchema)
    def get(self, args):
        return ok(services.daily_progress(g.user, args["start"], args["end"], args["abstractor_id"]),
                  "Progress retrieved.")


@bp.route("/patients")
class Patients(MethodView):
    @require_feature(FEATURE)
    @bp.arguments(PatientListQuerySchema, location="query")
    @bp.response(200, DataEnvelopeSchema)
    def get(self, args):
        return ok(services.list_patients(g.user, args), "Patients retrieved.")


@bp.route("/patients/<int:patient_id>")
class PatientDetail(MethodView):
    @require_feature(FEATURE)
    @bp.response(200, DataEnvelopeSchema)
    def get(self, patient_id):
        return ok(services.serialize_patient(g.user, services.get_patient(g.user, patient_id)), "Patient retrieved.")

    @require_feature(FEATURE, access="write")
    @bp.arguments(PatientUpdateSchema)
    @bp.response(200, DataEnvelopeSchema)
    def patch(self, data, patient_id):
        patient = services.update_patient(g.user, services.get_patient(g.user, patient_id), data)
        return ok(services.serialize_patient(g.user, patient), "Saved.")


@bp.route("/sync")
class Sync(MethodView):
    @require_feature(FEATURE, access="write")
    @require_sheet_admin  # abstractors work in the app; only an admin reads from or writes to the sheet
    @bp.arguments(SyncSchema)
    @bp.response(200, DataEnvelopeSchema)
    @sheet_errors
    def post(self, data):
        result = services.sync(g.user, data["abstractor_id"])
        if result["written"]:
            message = f"{plural(result['written'], 'finished patient')} written to the sheet."
        else:
            message = "Nothing to write: no finished patients are waiting."
        if result["notFound"]:
            message += f" {result['notFound']} could not be found in the sheet."
        if result["restored"]:
            message += f" {result['restored']} of them had been lost from the sheet and were written again."
        return ok(result, message)


@bp.route("/abstractors")
class Abstractors(MethodView):
    @require_feature(FEATURE)
    @require_oversight
    @bp.response(200, DataEnvelopeSchema)
    def get(self):
        return ok({"abstractors": services.list_abstractors(), "users": services.assignable_users()},
                  "Abstractors retrieved.")


@bp.route("/abstractors/<int:abstractor_id>")
class AbstractorDetail(MethodView):
    @require_feature(FEATURE, access="write")
    @require_sheet_admin
    @bp.arguments(AbstractorUpdateSchema)
    @bp.response(200, DataEnvelopeSchema)
    def patch(self, data, abstractor_id):
        return ok(services.set_abstractor_user(abstractor_id, data["user_id"]), "Login updated.")
