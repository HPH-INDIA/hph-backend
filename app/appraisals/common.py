"""Pieces shared by every appraisals area."""
from marshmallow import fields

from app.responses import envelope_schema

DataEnvelopeSchema = envelope_schema("AppraisalsDataEnvelopeSchema", fields.Raw(allow_none=True))


def ok(data, message="OK", status=200):
    return {"status": status, "message": message, "data": data}
