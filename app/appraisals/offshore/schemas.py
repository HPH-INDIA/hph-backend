from marshmallow import Schema, fields, validate


class CreateShareSchema(Schema):
    """The reviewer's name and email, the section keys they may read and the days until the link expires. Each is
    checked in the service so every problem has its own message."""
    name = fields.String(load_default="", allow_none=True, validate=validate.Length(max=255))
    email = fields.String(load_default="", allow_none=True, validate=validate.Length(max=255))
    sections = fields.List(fields.String(validate=validate.Length(max=64)), load_default=list,
                           validate=validate.Length(max=200))
    expires_in_days = fields.Integer(data_key="expiresInDays", load_default=7, allow_none=True)
