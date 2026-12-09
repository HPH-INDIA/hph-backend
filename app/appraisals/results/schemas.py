from marshmallow import Schema, fields, validate

MAX_COMMENT = 5000


class AcknowledgeSchema(Schema):
    """An optional comment for the manager; blank is kept as none."""
    comment = fields.String(load_default=None, allow_none=True, validate=validate.Length(max=MAX_COMMENT))
