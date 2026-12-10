from marshmallow import Schema, ValidationError, fields, validate, validates_schema

from app.appraisals.sheets.services import EMPLOYEE_SHEET, SHEETS


class ExportLogSchema(Schema):
    """Which sheet was exported: one employee's (by assignment) or a form's project sheet (by form)."""
    sheet = fields.String(required=True, validate=validate.OneOf(SHEETS))
    assignment_id = fields.Integer(data_key="assignmentId", load_default=None)
    form_id = fields.Integer(data_key="formId", load_default=None)

    @validates_schema
    def names_the_sheet(self, data, **kwargs):
        if data.get("sheet") == EMPLOYEE_SHEET and data.get("assignment_id") is None:
            raise ValidationError("Say which appraisal was exported.", field_name="assignmentId")
        if data.get("sheet") not in (None, EMPLOYEE_SHEET) and data.get("form_id") is None:
            raise ValidationError("Say which form was exported.", field_name="formId")
