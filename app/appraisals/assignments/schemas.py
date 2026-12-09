from marshmallow import Schema, fields, validate


class SendSchema(Schema):
    """Who gets the form: the roles chosen on the Assign step and the people ticked (by user id).
    The server works the list out again and refuses anyone who may not get it."""
    role_ids = fields.List(fields.Integer(), data_key="roleIds", load_default=list)
    user_ids = fields.List(fields.Integer(), data_key="userIds", required=True, validate=validate.Length(max=2000))
