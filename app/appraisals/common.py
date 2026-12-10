"""Pieces shared by every appraisals area."""
from marshmallow import fields

from app.appraisals import rules
from app.responses import envelope_schema

DataEnvelopeSchema = envelope_schema("AppraisalsDataEnvelopeSchema", fields.Raw(allow_none=True))


def ok(data, message="OK", status=200):
    return {"status": status, "message": message, "data": data}


def india_iso(moment):
    """A moment as an India-time ISO string, or None."""
    return moment.astimezone(rules.INDIA).isoformat() if moment is not None else None


def person_name(user):
    """A person's display name ("First Last"), or None when there is nobody."""
    return f"{user.first_name} {user.last_name}".strip() if user is not None else None


def sql_in(column, values):
    """A check constraint's "column IN (...)" text, built from the tuple that defines the values."""
    return f"{column} IN ({', '.join(repr(value) for value in values)})"
