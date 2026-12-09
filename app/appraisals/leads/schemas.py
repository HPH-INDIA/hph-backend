from marshmallow import Schema, fields, validate


class SkipLeadSchema(Schema):
    """Why the manager skips the lead review; a blank reason is refused by the service with a message at `reason`."""
    reason = fields.String(load_default="", validate=validate.Length(max=2000))
