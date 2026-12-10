from marshmallow import Schema, fields, validate

MAX_COMMENT = 4000


class AddAdminCommentSchema(Schema):
    text = fields.String(required=True, validate=[validate.Length(max=MAX_COMMENT),
                                                  validate.Predicate("strip", error="Write your comment.")])
