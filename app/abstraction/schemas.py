from marshmallow import Schema, fields, validate

from app.abstraction.services import STATUSES
from app.responses import envelope_schema


class SheetLinkSchema(Schema):
    link = fields.String(required=True, validate=validate.Length(min=1, max=2000))
    # Set when the admin has confirmed switching away from the sheet that is linked now.
    replace = fields.Boolean(load_default=False)


class SheetDisconnectSchema(Schema):
    # Set when the admin has confirmed discarding entries not yet written to the sheet.
    discard = fields.Boolean(load_default=False)


class ScopeQuerySchema(Schema):
    abstractor_id = fields.Integer(load_default=None, data_key="abstractorId", validate=validate.Range(min=0))


class ProgressQuerySchema(ScopeQuerySchema):
    start = fields.Date(load_default=None, data_key="from")
    end = fields.Date(load_default=None, data_key="to")


class PatientListQuerySchema(ScopeQuerySchema):
    practice = fields.String(load_default=None)
    status = fields.String(load_default=None, validate=validate.OneOf(STATUSES))
    search = fields.String(load_default=None, validate=validate.Length(max=100))
    page = fields.Integer(load_default=1, validate=validate.Range(min=1))
    page_size = fields.Integer(load_default=50, data_key="pageSize", validate=validate.Range(min=1, max=500))


class PatientUpdateSchema(Schema):
    values = fields.Dict(keys=fields.String(), values=fields.String(allow_none=True), load_default=dict)
    done = fields.Dict(keys=fields.String(), values=fields.Boolean(), load_default=dict)
    version = fields.Integer(load_default=None, allow_none=True)


class AbstractorUpdateSchema(Schema):
    user_id = fields.Integer(required=True, allow_none=True, data_key="userId")


class SyncSchema(Schema):
    abstractor_id = fields.Integer(load_default=None, allow_none=True, data_key="abstractorId",
                                   validate=validate.Range(min=0))


DataEnvelopeSchema = envelope_schema("AbstractionDataEnvelopeSchema", fields.Raw(allow_none=True))
