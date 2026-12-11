"""Per-type question settings: one schema per question type, keyed by type in ``SETTINGS_SCHEMAS``.

Settings are stored as the camel-case JSON the browser sends. Choice options and grid
rows carry a stable key made in the browser, so renaming a label never breaks a
rating, condition or answer that refers to it. A setting a type does not take is
refused as an unknown field.
"""
from marshmallow import Schema, ValidationError, fields, validate, validates_schema

KEY = validate.Length(min=1, max=64)
RATING_SCALES = (3, 5, 10)
# Meanings can be written for each point only on scales of this size or smaller.
MAX_SCALE_WITH_MEANINGS = 5
FILE_KINDS = ("pdf", "image", "excel")
MAX_FILES = 10
MAX_DECIMALS = 4
MAX_TEXT_LENGTH = 20000


def _not_blank(message):
    def check(value):
        if not value or not value.strip():
            raise ValidationError(message)
    return check


def _unique_keys(items, field, noun):
    keys = [item["key"] for item in items]
    if len(set(keys)) != len(keys):
        raise ValidationError(f"Each {noun} needs its own key.", field)


class OptionSchema(Schema):
    key = fields.String(required=True, validate=KEY)
    label = fields.String(required=True, validate=[_not_blank("Enter the option."), validate.Length(max=500)])
    other = fields.Boolean()


class RowSchema(Schema):
    key = fields.String(required=True, validate=KEY)
    label = fields.String(required=True, validate=[_not_blank("Enter the row."), validate.Length(max=500)])


def _length(data_key):
    return fields.Integer(data_key=data_key, validate=validate.Range(min=1, max=MAX_TEXT_LENGTH))


class ShortTextSettings(Schema):
    max_length = _length("maxLength")


class LongTextSettings(Schema):
    min_length = fields.Integer(data_key="minLength", validate=validate.Range(min=0, max=MAX_TEXT_LENGTH))
    max_length = _length("maxLength")

    @validates_schema(skip_on_field_errors=True)
    def min_fits_max(self, data, **_kwargs):
        if data.get("min_length") is not None and data.get("max_length") is not None and data["min_length"] > data["max_length"]:
            raise ValidationError("The minimum can't be more than the maximum.", "minLength")


class _ChoiceSettings(Schema):
    allows_other = True
    options = fields.List(fields.Nested(OptionSchema), required=True,
                          validate=validate.Length(min=2, max=50, error="Give at least two options."))

    @validates_schema(skip_on_field_errors=True)
    def options_are_sound(self, data, **_kwargs):
        options = data["options"]
        _unique_keys(options, "options", "option")
        others = sum(1 for option in options if option.get("other"))
        if others and not self.allows_other:
            raise ValidationError("This type has no “Other” option.", "options")
        if others > 1:
            raise ValidationError("Add “Other” only once.", "options")


class SingleChoiceSettings(_ChoiceSettings):
    pass


class DropdownSettings(_ChoiceSettings):
    allows_other = False


class MultipleChoiceSettings(_ChoiceSettings):
    min_picks = fields.Integer(data_key="minPicks", validate=validate.Range(min=1))
    max_picks = fields.Integer(data_key="maxPicks", validate=validate.Range(min=1))

    @validates_schema(skip_on_field_errors=True)
    def picks_fit_the_options(self, data, **_kwargs):
        count, low, high = len(data["options"]), data.get("min_picks"), data.get("max_picks")
        if low is not None and low > count:
            raise ValidationError("The minimum can't be more than the number of options.", "minPicks")
        if high is not None and high > count:
            raise ValidationError("The maximum can't be more than the number of options.", "maxPicks")
        if low is not None and high is not None and high < low:
            raise ValidationError("The maximum can't be less than the minimum.", "maxPicks")


class _ScaleSettings(Schema):
    scale = fields.Integer(required=True, validate=validate.OneOf(RATING_SCALES, error="Choose a scale of 3, 5 or 10."))
    anchors = fields.Dict(keys=fields.String(), values=fields.String(validate=validate.Length(max=500)))

    @validates_schema(skip_on_field_errors=True)
    def anchors_fit_the_scale(self, data, **_kwargs):
        anchors, scale = data.get("anchors") or {}, data["scale"]
        if anchors and scale > MAX_SCALE_WITH_MEANINGS:
            raise ValidationError(f"Meanings can be written only for scales of {MAX_SCALE_WITH_MEANINGS} or fewer.", "anchors")
        if any(point not in {str(value) for value in range(1, scale + 1)} for point in anchors):
            raise ValidationError(f"Meanings are for points 1 to {scale}.", "anchors")


class RatingSettings(_ScaleSettings):
    allow_comment = fields.Boolean(data_key="allowComment")


class GridSettings(_ScaleSettings):
    rows = fields.List(fields.Nested(RowSchema), required=True, validate=validate.Length(min=1, max=50, error="Give at least one row."))

    @validates_schema(skip_on_field_errors=True)
    def rows_have_their_own_keys(self, data, **_kwargs):
        _unique_keys(data["rows"], "rows", "row")


class YesNoSettings(Schema):
    comment_on_no = fields.Boolean(data_key="commentOnNo")


class NumberSettings(Schema):
    unit = fields.String(validate=validate.Length(max=50))
    min = fields.Float(allow_nan=False)
    max = fields.Float(allow_nan=False)
    decimals = fields.Integer(validate=validate.Range(min=0, max=MAX_DECIMALS))

    @validates_schema(skip_on_field_errors=True)
    def min_fits_max(self, data, **_kwargs):
        if data.get("min") is not None and data.get("max") is not None and data["max"] < data["min"]:
            raise ValidationError("The maximum can't be less than the minimum.", "max")


class DateSettings(Schema):
    earliest = fields.Date()
    latest = fields.Date()

    @validates_schema(skip_on_field_errors=True)
    def earliest_before_latest(self, data, **_kwargs):
        if data.get("earliest") and data.get("latest") and data["latest"] < data["earliest"]:
            raise ValidationError("The latest date can't be before the earliest.", "latest")


class FileSettings(Schema):
    kinds = fields.List(fields.String(validate=validate.OneOf(FILE_KINDS)), required=True,
                        validate=validate.Length(min=1, error="Allow at least one kind of file."))
    max_files = fields.Integer(data_key="maxFiles", required=True, validate=validate.Range(min=1, max=MAX_FILES))

    @validates_schema(skip_on_field_errors=True)
    def kinds_once_each(self, data, **_kwargs):
        if len(set(data["kinds"])) != len(data["kinds"]):
            raise ValidationError("List each kind once.", "kinds")


class GoalSettings(Schema):
    pass


SETTINGS_SCHEMAS = {
    "short": ShortTextSettings(),
    "long": LongTextSettings(),
    "single": SingleChoiceSettings(),
    "multi": MultipleChoiceSettings(),
    "dropdown": DropdownSettings(),
    "rating": RatingSettings(),
    "grid": GridSettings(),
    "yesno": YesNoSettings(),
    "number": NumberSettings(),
    "date": DateSettings(),
    "file": FileSettings(),
    "goal": GoalSettings(),
}


def clean_settings(question_type, settings):
    """Validate `settings` for `question_type` and return them as stored. Raises ValidationError keyed by setting."""
    schema = SETTINGS_SCHEMAS[question_type]
    return schema.dump(schema.load(settings))
