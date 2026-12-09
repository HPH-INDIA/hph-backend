from marshmallow import Schema, fields, validate

MAX_MESSAGE = 2000
MAX_QUESTIONS = 500


class RequestChangesSchema(Schema):
    """The employee questions to reopen (by key), what should change, and the date the update is due (closing at
    23:59 India time that day). Which keys are on the form, and that the date is not past, are checked in the service."""
    questions = fields.List(fields.String(validate=validate.Length(min=1, max=64)), required=True,
                            validate=validate.Length(max=MAX_QUESTIONS))
    message = fields.String(required=True, validate=validate.Length(max=MAX_MESSAGE))
    due_date = fields.Date(data_key="dueDate", required=True)
