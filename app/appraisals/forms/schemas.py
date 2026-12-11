from marshmallow import Schema, ValidationError, fields, post_load, validate, validates_schema

from app.appraisals.forms.conditions import condition_errors
from app.appraisals.forms.models import ANSWERED_BY, FORM_SOURCES, FORM_STATUSES, PERIOD_TYPES, QUESTION_TYPES, WINDOW_MODES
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
    """Blank, from a template (templateId) or a copy of one of the project's forms (formId)."""
    source = fields.String(load_default="blank", validate=validate.OneOf(FORM_SOURCES))
    template_id = fields.Integer(data_key="templateId", load_default=None, allow_none=True)
    form_id = fields.Integer(data_key="formId", load_default=None, allow_none=True)

    @validates_schema
    def what_its_source_needs(self, data, **_kwargs):
        if data["source"] == "template" and data.get("template_id") is None:
            raise ValidationError("Choose a template.", "templateId")
        if data["source"] == "copy" and data.get("form_id") is None:
            raise ValidationError("Choose a form to copy.", "formId")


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

    @validates_schema
    def only_the_employee_uploads_files(self, data, **_kwargs):
        # Files are attached by the assignee only, so nobody else could ever answer a file question.
        if data.get("type") == "file" and data.get("answered_by", "employee") != "employee":
            raise ValidationError("Only the employee can answer a file upload question.", "answeredBy")

    @post_load
    def store_clean_settings(self, data, **_kwargs):
        data["settings"] = clean_settings(data["type"], data["settings"])
        return data


class SectionDocumentSchema(Schema):
    key = fields.String(required=True, validate=KEY)
    title = fields.String(load_default="", validate=validate.Length(max=255))
    description = fields.String(load_default=None, allow_none=True, validate=validate.Length(max=5000))
    questions = fields.List(fields.Nested(QuestionDocumentSchema), load_default=list)


class PeriodDocumentSchema(Schema):
    """The period chosen in the builder. The server works out a quarter's, half's or year's dates itself."""
    type = fields.String(required=True, validate=validate.OneOf(PERIOD_TYPES))
    quarter = fields.Integer(load_default=None, allow_none=True, validate=validate.Range(min=1, max=4))
    half = fields.Integer(load_default=None, allow_none=True, validate=validate.Range(min=1, max=2))
    fy_start_year = fields.Integer(data_key="fyStartYear", load_default=None, allow_none=True,
                                   validate=validate.Range(min=2000, max=2100))
    start = fields.Date(load_default=None, allow_none=True)
    end = fields.Date(load_default=None, allow_none=True)

    REQUIRED = {"quarterly": (("quarter", "quarter", "Choose a quarter."),),
                "half": (("half", "half", "Choose a half."),),
                "custom": (("start", "start", "Choose the start date."), ("end", "end", "Choose the end date."))}

    @validates_schema
    def fields_for_its_type(self, data, **_kwargs):
        period_type = data["type"]
        needed = list(self.REQUIRED.get(period_type, ()))
        if period_type != "custom":
            needed.append(("fy_start_year", "fyStartYear", "Choose a financial year."))
        errors = {key: [message] for field, key, message in needed if data.get(field) is None}
        if errors:
            raise ValidationError(errors)
        if period_type == "custom" and data["end"] < data["start"]:
            raise ValidationError("The end date can't be before the start date.", "end")


class WindowDocumentSchema(Schema):
    """How long employees have: a number of days from sending, or a fixed end (India time when no zone is given)."""
    mode = fields.String(required=True, validate=validate.OneOf(WINDOW_MODES))
    days = fields.Integer(load_default=None, allow_none=True,
                          validate=validate.Range(min=1, max=365, error="Enter at least 1 day."))
    fixed_end = fields.DateTime(data_key="fixedEnd", load_default=None, allow_none=True)

    @validates_schema
    def what_its_mode_needs(self, data, **_kwargs):
        if data["mode"] == "days" and data.get("days") is None:
            raise ValidationError("Enter at least 1 day.", "days")
        if data["mode"] == "fixed" and data.get("fixed_end") is None:
            raise ValidationError("Choose the end date and time.", "fixedEnd")


class FormDocumentSchema(Schema):
    """The whole draft, saved at once. Sections and questions keep their browser-made keys.
    Period, window and lead review are left as they were when the document leaves them out."""
    title = fields.String(required=True, validate=[not_blank("Enter a form title."), validate.Length(max=255)])
    description = fields.String(load_default=None, allow_none=True, validate=validate.Length(max=5000))
    sections = fields.List(fields.Nested(SectionDocumentSchema), required=True, validate=validate.Length(min=1))
    lead_review = fields.Boolean(data_key="leadReview", load_default=None)
    period = fields.Nested(PeriodDocumentSchema, load_default=None)
    window = fields.Nested(WindowDocumentSchema, load_default=None)

    @validates_schema
    def keys_are_unique(self, data, **_kwargs):
        section_keys = [section["key"] for section in data.get("sections", [])]
        question_keys = [question["key"] for section in data.get("sections", []) for question in section["questions"]]
        if len(set(section_keys)) != len(section_keys):
            raise ValidationError("Each section needs its own key.", "sections")
        if len(set(question_keys)) != len(question_keys):
            raise ValidationError("Each question needs its own key.", "sections")

    @validates_schema
    def conditions_fit(self, data, **_kwargs):
        errors = condition_errors(data.get("sections", []))
        if errors:
            raise ValidationError({"sections": errors})
