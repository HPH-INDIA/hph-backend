from marshmallow import Schema, ValidationError, fields, post_load, validate, validates_schema

from app.appraisals.forms.models import ANSWERED_BY, FORM_SOURCES, FORM_STATUSES, QUESTION_TYPES
from app.appraisals.forms.question_settings import clean_settings

# Question types the builder can save: every type, each with its own settings schema.
BUILDER_QUESTION_TYPES = QUESTION_TYPES
KEY = validate.Length(min=1, max=64)


def not_blank(message):
    def check(value):
        if not value or not value.strip():
            raise ValidationError(message)
    return check


class FormListQuerySchema(Schema):
    status = fields.List(fields.String(validate=validate.OneOf(FORM_STATUSES)), load_default=None)
    page = fields.Integer(load_default=1, validate=validate.Range(min=1))
    page_size = fields.Integer(load_default=25, data_key="pageSize", validate=validate.Range(min=1, max=100))


class FormCreateSchema(Schema):
    source = fields.String(load_default="blank", validate=validate.OneOf(FORM_SOURCES[:1]))


class QuestionDocumentSchema(Schema):
    key = fields.String(required=True, validate=KEY)
    type = fields.String(required=True, validate=validate.OneOf(BUILDER_QUESTION_TYPES))
    label = fields.String(required=True, validate=[not_blank("Enter the question."), validate.Length(max=2000)])
    help_text = fields.String(data_key="helpText", load_default=None, allow_none=True, validate=validate.Length(max=2000))
    mandatory = fields.Boolean(load_default=True)
    answered_by = fields.String(data_key="answeredBy", load_default="employee", validate=validate.OneOf(ANSWERED_BY))
    weight = fields.Integer(load_default=1, validate=validate.Range(min=0, max=100))
    settings = fields.Dict(keys=fields.String(), load_default=dict)
    condition = fields.Dict(keys=fields.String(), load_default=None, allow_none=True)

    @validates_schema(skip_on_field_errors=False)
    def settings_fit_the_type(self, data, **_kwargs):
        if data.get("type") in BUILDER_QUESTION_TYPES and "settings" in data:
            try:
                clean_settings(data["type"], data["settings"])
            except ValidationError as error:
                raise ValidationError({"settings": error.messages}) from error

    @post_load
    def store_clean_settings(self, data, **_kwargs):
        data["settings"] = clean_settings(data["type"], data["settings"])
        return data


class SectionDocumentSchema(Schema):
    key = fields.String(required=True, validate=KEY)
    title = fields.String(load_default="", validate=validate.Length(max=255))
    description = fields.String(load_default=None, allow_none=True, validate=validate.Length(max=5000))
    questions = fields.List(fields.Nested(QuestionDocumentSchema), load_default=list)


class FormDocumentSchema(Schema):
    """The whole draft, saved at once. Sections and questions keep their browser-made keys."""
    title = fields.String(required=True, validate=[not_blank("Enter a form title."), validate.Length(max=255)])
    description = fields.String(load_default=None, allow_none=True, validate=validate.Length(max=5000))
    sections = fields.List(fields.Nested(SectionDocumentSchema), required=True, validate=validate.Length(min=1))

    @validates_schema
    def keys_are_unique(self, data, **_kwargs):
        section_keys = [section["key"] for section in data.get("sections", [])]
        question_keys = [question["key"] for section in data.get("sections", []) for question in section["questions"]]
        if len(set(section_keys)) != len(section_keys):
            raise ValidationError("Each section needs its own key.", "sections")
        if len(set(question_keys)) != len(question_keys):
            raise ValidationError("Each question needs its own key.", "sections")
