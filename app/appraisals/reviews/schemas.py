from marshmallow import Schema, fields, validate

from app.appraisals.reviews.models import FEEDBACK_KINDS

MAX_TEXT = 5000
MAX_FEEDBACK_TEXT = 1000
MAX_FEEDBACK_POINTS = 100
MAX_KEYS = 500


class FeedbackPointSchema(Schema):
    kind = fields.String(required=True, validate=validate.OneOf(FEEDBACK_KINDS))
    text = fields.String(required=True, validate=[validate.Length(max=MAX_FEEDBACK_TEXT),
                                                  validate.Predicate("strip", error="Write the feedback point.")])
    due_date = fields.Date(data_key="dueDate", load_default=None, allow_none=True)


class SaveReviewSchema(Schema):
    """A partial review: ratings and comments merge per key (null clears one); the other fields replace when sent;
    feedback, when sent, replaces the whole list in its order; answers merge per key. Rating values and keys are checked against the form."""
    ratings = fields.Dict(keys=fields.String(validate=validate.Length(min=1, max=140)), values=fields.Raw(allow_none=True),
                          validate=validate.Length(max=MAX_KEYS))
    comments = fields.Dict(keys=fields.String(validate=validate.Length(min=1, max=64)),
                           values=fields.String(allow_none=True, validate=validate.Length(max=MAX_TEXT)),
                           validate=validate.Length(max=MAX_KEYS))
    summary = fields.String(allow_none=True, validate=validate.Length(max=MAX_TEXT))
    overall_rating = fields.Integer(data_key="overallRating", allow_none=True, strict=True, validate=validate.Range(min=1, max=5))
    overall_reason = fields.String(data_key="overallReason", allow_none=True, validate=validate.Length(max=MAX_TEXT))
    feedback = fields.List(fields.Nested(FeedbackPointSchema), validate=validate.Length(max=MAX_FEEDBACK_POINTS))
    # The manager's answers to manager-answered questions, by question key (null clears one); each is checked against
    # its question as an employee answer is.
    answers = fields.Dict(keys=fields.String(validate=validate.Length(min=1, max=64)), values=fields.Raw(allow_none=True),
                          validate=validate.Length(max=MAX_KEYS))
