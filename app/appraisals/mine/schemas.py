from marshmallow import Schema, fields, validate

MAX_ANSWERS_PER_SAVE = 500


class MyListQuerySchema(Schema):
    page = fields.Integer(load_default=1, validate=validate.Range(min=1))
    page_size = fields.Integer(data_key="pageSize", load_default=50, validate=validate.Range(min=1, max=100))


class SaveAnswersSchema(Schema):
    """A partial set of answers keyed by question key; null clears one. Shapes are checked per question."""
    answers = fields.Dict(keys=fields.String(validate=validate.Length(min=1, max=64)), values=fields.Raw(allow_none=True),
                          required=True, validate=validate.Length(max=MAX_ANSWERS_PER_SAVE))
