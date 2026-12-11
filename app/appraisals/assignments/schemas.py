from marshmallow import Schema, fields, validate


class SendSchema(Schema):
    """Who gets the form: the roles chosen on the Assign step and the people ticked (by user id).
    The server works the list out again and refuses anyone who may not get it."""
    role_ids = fields.List(fields.Integer(), data_key="roleIds", load_default=list)
    user_ids = fields.List(fields.Integer(), data_key="userIds", required=True, validate=validate.Length(max=2000))


# The filter tabs on the responses list, in the order they are shown.
RESPONSE_TABS = ("all", "review", "lead", "pending", "changes", "finalised")


class ResponsesQuerySchema(Schema):
    filter = fields.String(load_default="all", validate=validate.OneOf(RESPONSE_TABS))
    role_id = fields.Integer(data_key="roleId", load_default=None)
    search = fields.String(load_default=None, validate=validate.Length(max=120))
    page = fields.Integer(load_default=1, validate=validate.Range(min=1))
    page_size = fields.Integer(load_default=25, data_key="pageSize", validate=validate.Range(min=1, max=100))


class ScheduleSchema(SendSchema):
    """Send to the people chosen later, at `sendAt` (read as India time when it has no offset)."""
    send_at = fields.DateTime(data_key="sendAt", required=True)
