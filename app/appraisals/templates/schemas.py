from marshmallow import Schema, fields, validate

from app.appraisals.forms.schemas import not_blank


class TemplateCreateSchema(Schema):
    name = fields.String(required=True, validate=[not_blank("Enter a name for the template."), validate.Length(max=255)])


class TemplateShareSchema(Schema):
    shared = fields.Boolean(required=True)
