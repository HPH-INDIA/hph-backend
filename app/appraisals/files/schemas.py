from marshmallow import Schema, fields, validate


class AttachFileSchema(Schema):
    """One file for one file-upload question, its bytes base64-encoded inside the encrypted JSON body."""
    question_key = fields.String(data_key="questionKey", required=True, validate=validate.Length(min=1, max=64))
    name = fields.String(required=True, validate=validate.Length(min=1, max=1000))
    # What the browser says the file is; the server decides the stored type from the extension and the content.
    content_type = fields.String(data_key="contentType", load_default=None, allow_none=True, validate=validate.Length(max=255))
    content = fields.String(required=True)
