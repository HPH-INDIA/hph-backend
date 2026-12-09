from marshmallow import Schema, fields


class ContextProjectSchema(Schema):
    id = fields.Integer()
    name = fields.String()
    level = fields.String()


class ContextBadgesSchema(Schema):
    reviews_waiting = fields.Integer(data_key="reviewsWaiting")
    unread_notices = fields.Integer(data_key="unreadNotices")


class ContextSchema(Schema):
    role_type = fields.String(data_key="roleType")
    projects = fields.List(fields.Nested(ContextProjectSchema))
    reviews_as_lead = fields.Boolean(data_key="reviewsAsLead")
    may_have_own_assignments = fields.Boolean(data_key="mayHaveOwnAssignments")
    can_manage_grants = fields.Boolean(data_key="canManageGrants")
    badges = fields.Nested(ContextBadgesSchema)
