from marshmallow import Schema, fields, validate


class ExtendSchema(Schema):
    """A new deadline (read as India time when it has no offset) and a reason, for the people picked by
    assignment id, or for everyone on the form who has not submitted when `everyone` is true."""
    assignment_ids = fields.List(fields.Integer(), data_key="assignmentIds", load_default=list,
                                 validate=validate.Length(max=2000))
    everyone = fields.Boolean(load_default=False)
    deadline = fields.DateTime(required=True)
    reason = fields.String(required=True, validate=validate.Length(max=500))


class RemindSchema(Schema):
    """One person's assignment id, or none for everyone on the form who has not submitted."""
    assignment_id = fields.Integer(data_key="assignmentId", load_default=None)
