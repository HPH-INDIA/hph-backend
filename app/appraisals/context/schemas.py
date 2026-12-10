from marshmallow import Schema, fields, validate

from app.appraisals.context.models import GRANT_LEVELS


class ContextProjectSchema(Schema):
    id = fields.Integer()
    name = fields.String()
    level = fields.String()


class ContextBadgesSchema(Schema):
    reviews_waiting = fields.Integer(data_key="reviewsWaiting")
    forms_to_fill = fields.Integer(data_key="formsToFill")
    unread_notices = fields.Integer(data_key="unreadNotices")


class ContextSchema(Schema):
    role_type = fields.String(data_key="roleType")
    projects = fields.List(fields.Nested(ContextProjectSchema))
    reviews_as_lead = fields.Boolean(data_key="reviewsAsLead")
    may_have_own_assignments = fields.Boolean(data_key="mayHaveOwnAssignments")
    can_manage_grants = fields.Boolean(data_key="canManageGrants")
    badges = fields.Nested(ContextBadgesSchema)


class GrantQuerySchema(Schema):
    project_id = fields.Integer(required=True, data_key="projectId")


class GrantSetSchema(Schema):
    project_id = fields.Integer(required=True, data_key="projectId")
    user_id = fields.Integer(required=True, data_key="userId")
    level = fields.String(required=True, validate=validate.OneOf(("none",) + GRANT_LEVELS))


class GrantRowSchema(Schema):
    user_id = fields.Integer(data_key="userId")
    name = fields.String()
    email = fields.String()
    emp_id = fields.String(data_key="empId")
    level = fields.String()
