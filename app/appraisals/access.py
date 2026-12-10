"""The one place that decides who may do what on appraisals.

How the server recognises each person (spec, access model):

- manager: manager role type; full control of their own project's appraisals.
- lead: reviews as a lead on their own project.
- employee and lead: may be assigned forms of their own.
- admin: a per-project grant (Read, Write or Create); without one, nothing.
- super admin: Read on every project, and manages admin grants.
- client: nothing (refused by the feature check and the client gate).

The ``appraisals`` feature only decides whether the section appears; every
project-scoped decision is made here.
"""
from flask_smorest import abort

from app.appraisals.admin_comments.models import COMMENT_LEVELS
from app.appraisals.forms.models import CLOSED
from app.extensions import db
from app.users.models import Project

APPRAISAL_ROLE_TYPES = ("super_admin", "admin", "manager", "lead", "employee")
ASSIGNABLE_ROLE_TYPES = ("employee", "lead")

LEVEL_MANAGER = "manager"
LEVEL_LEAD = "lead"
LEVEL_READ = "read"
LEVEL_WRITE = "write"
LEVEL_CREATE = "create"

# Each level includes everything below it. A lead's level stands apart: it
# satisfies only a check that asks for "lead".
_LEVEL_RANK = {LEVEL_READ: 1, LEVEL_WRITE: 2, LEVEL_CREATE: 3, LEVEL_MANAGER: 4}


def role_type(user):
    return user.role.role_type.code if user is not None and user.role is not None else None


def project_levels(user):
    """The projects `user` can act on, as (project, level) pairs ordered by project name."""
    code = role_type(user)
    if code == "super_admin":
        return [(project, LEVEL_READ) for project in Project.query.order_by(Project.name, Project.id).all()]
    if code in (LEVEL_MANAGER, LEVEL_LEAD) and user.project is not None:
        return [(user.project, code)]
    if code == "admin":
        # An admin acts only on projects a Super Admin has granted; with no grants, none.
        from app.appraisals.context.models import ProjectGrant
        grants = (ProjectGrant.query.join(Project, Project.id == ProjectGrant.project_id)
                  .filter(ProjectGrant.admin_id == user.id).order_by(Project.name, Project.id).all())
        return [(grant.project, grant.level) for grant in grants]
    return []


def project_level(user, project):
    """`user`'s level on `project` (manager, lead, create, write or read), or None for no access."""
    return next((level for granted, level in project_levels(user) if granted.id == project.id), None)


def level_satisfies(level, needed):
    if level is None:
        return False
    return level == needed or _LEVEL_RANK.get(level, 0) >= _LEVEL_RANK.get(needed, len(_LEVEL_RANK) + 1)


def require_project_level(user, project_id, needed):
    """The shared check for every project-scoped call: returns the project when `user` holds at
    least `needed` on it (read < write < create < manager; "lead" only for a lead), else aborts
    404 for an unknown project and 403 otherwise."""
    project = db.session.get(Project, project_id)
    if project is None:
        abort(404, message="Project not found.")
    if not level_satisfies(project_level(user, project), needed):
        abort(403, message="You do not have access to this project's appraisals.")
    return project


def reviews_as_lead(user):
    return role_type(user) == "lead" and user.project_id is not None


def may_have_own_assignments(user):
    return role_type(user) in ASSIGNABLE_ROLE_TYPES


def can_manage_grants(user):
    return role_type(user) == "super_admin"


# ---- forms -------------------------------------------------------------------

# Who sees a project's forms (any level from Read up, not a lead) and who may create, edit, delete,
# assign, send and schedule them and keep its templates (a manager of the project, or an admin with Create).
FORM_VIEW_LEVEL = LEVEL_READ
FORM_BUILD_LEVEL = LEVEL_CREATE


def can_build_forms(user, project):
    return level_satisfies(project_level(user, project), FORM_BUILD_LEVEL)


# ---- responses ---------------------------------------------------------------

# Who sees a sent form's responses list: a manager of the project, any admin grant, a Super Admin.
# (A lead's team list is a separate widening.)
RESPONSES_VIEW_LEVEL = LEVEL_READ


def reviews_as_manager(user, project):
    """True when `user` reviews, requests changes on and finalises `project`'s responses."""
    return project_level(user, project) == LEVEL_MANAGER


# Who extends deadlines and sends reminders on a sent form: a manager of the project only, whatever an
# admin's grant (the spec gives admins neither).
DEADLINES_LEVEL = LEVEL_MANAGER


def manages_deadlines(user, project):
    return level_satisfies(project_level(user, project), DEADLINES_LEVEL)


def manager_project_ids(user):
    """Ids of the projects whose responses wait on `user` as manager."""
    return [project.id for project, level in project_levels(user) if level == LEVEL_MANAGER]


# ---- templates ---------------------------------------------------------------

def can_share_templates(user):
    """Marking a template shared with every project (the approval), or no longer shared: Super Admin only."""
    return role_type(user) == "super_admin"


# ---- assignments ---------------------------------------------------------------

def assignment_access(user, assignment_id, allow_lead=False):
    """(assignment, is_assignee) for someone who may open the assignment: the assignee, or anyone who may
    view the project's forms (manager, any grant, Super Admin), or, only when `allow_lead`, its lead once it is
    submitted (see `reads_as_lead`). Aborts 404 for an unknown assignment and 403 for anyone else. What a viewer
    is shown is decided by the visibility rules, not here."""
    from app.appraisals.assignments.models import AppraisalAssignment
    assignment = db.session.get(AppraisalAssignment, assignment_id)
    if assignment is None:
        abort(404, message="Appraisal not found.")
    if assignment.employee_id == user.id:
        return assignment, True
    if level_satisfies(project_level(user, assignment.project), FORM_VIEW_LEVEL):
        return assignment, False
    if allow_lead and reads_as_lead(user, assignment):
        return assignment, False
    abort(403, message="You don't have access to this appraisal.")


def reads_as_lead(user, assignment):
    """True when `user` opens the assignment as its lead: the lead recorded at its first submission, not its assignee
    and not a viewer of the project. A lead sees only the lead's view (never the manager's review, admin comments or
    offshore reviews), so callers that admit a lead must shape what they return with this."""
    from app.appraisals.assignments.models import NOT_SUBMITTED_STATUSES
    return (assignment.lead_id is not None and assignment.lead_id == user.id and assignment.employee_id != user.id
            and assignment.status not in NOT_SUBMITTED_STATUSES
            and not level_satisfies(project_level(user, assignment.project), FORM_VIEW_LEVEL))


def require_assignee(user, assignment_id):
    """The assignment, when `user` is its assignee: only they may save or submit its answers."""
    assignment, is_assignee = assignment_access(user, assignment_id)
    if not is_assignee:
        abort(403, message="Only the person this appraisal was sent to can answer it.")
    return assignment


# ---- files ---------------------------------------------------------------------

def require_file_viewer(user, file):
    """The file's assignment, when `user` may open the file: the assignee always; anyone else who may open the
    assignment only when the submitted answers they see refer to the file (the spec's visibility table: answers
    are seen after submission). Aborts 403 otherwise, and 403 for anyone who may not open the assignment."""
    from app.appraisals.answers import services as answers
    from app.appraisals.files.services import is_referenced
    assignment, is_assignee = assignment_access(user, file.assignment_id, allow_lead=True)
    if is_assignee:
        return assignment
    # Any submitted version counts, so a file an earlier version referred to can be opened from "previous answer".
    version = answers.submitted_version(assignment)
    if version is None or not any(is_referenced(file, answers.answers_in_force(assignment, submitted)[0])
                                  for submitted in range(1, version + 1)):
        abort(403, message="You don't have access to this file.")
    return assignment


# ---- reviews -------------------------------------------------------------------

def manager_review_visible(assignment, is_assignee):
    """The manager's ratings, comments, feedback points and overall rating: always for anyone who may open the
    assignment as a viewer (manager, any grant, Super Admin), and for the employee only once it is finalised."""
    from app.appraisals.assignments.models import FINALISED_STATUSES
    return not is_assignee or assignment.status in FINALISED_STATUSES


def can_write_manager_review(user, assignment):
    """Saving the manager's review and finalising: a manager of the assignment's project only."""
    return reviews_as_manager(user, assignment.project)


def may_acknowledge(user, assignment):
    """The one rule for "may this person acknowledge this appraisal now": its assignee, once it is finalised and not
    yet acknowledged. Closing the form does not stop it, so keep any closed-form check out of here."""
    from app.appraisals.assignments.models import FINALISED
    return assignment.employee_id == user.id and assignment.status == FINALISED


def require_manager_reviewer(user, assignment_id):
    """The assignment, when `user` may save its manager review and finalise it; 404 / 403 otherwise."""
    assignment, _ = assignment_access(user, assignment_id)
    if not can_write_manager_review(user, assignment):
        abort(403, message="Only a manager of this project can review and finalise appraisals.")
    return assignment


# ---- offshore ------------------------------------------------------------------

def can_see_offshore_reviews(user, project):
    """Offshore reviews of `project` (the card, its shares and the Responses column): a viewer of the project
    (manager, any grant, Super Admin); never a lead."""
    return level_satisfies(project_level(user, project), FORM_VIEW_LEVEL)


def offshore_reviews_visible(user, assignment, is_assignee):
    """Offshore reviews of one assignment: `can_see_offshore_reviews`, and never for the employee it belongs to."""
    return not is_assignee and can_see_offshore_reviews(user, assignment.project)


def can_share_offshore(user, project):
    """Sharing with an offshore reviewer, resending and revoking: whoever may build the project's forms (a manager,
    and an admin with Create once the build level allows it)."""
    return can_build_forms(user, project)


def require_offshore_viewer(user, assignment_id):
    """The assignment, when `user` may see its offshore reviews; 404 / 403 otherwise."""
    assignment, is_assignee = assignment_access(user, assignment_id)
    if not offshore_reviews_visible(user, assignment, is_assignee):
        abort(403, message="You don't have access to this appraisal's offshore reviews.")
    return assignment


def require_offshore_sharer(user, assignment_id):
    """The assignment, when `user` may share it with offshore reviewers and manage their links; 404 / 403 otherwise."""
    assignment = require_offshore_viewer(user, assignment_id)
    if not can_share_offshore(user, assignment.project):
        abort(403, message="Only the manager or an admin with Create access can share with offshore reviewers.")
    return assignment


# ---- history -------------------------------------------------------------------

def leads_assignment(user, assignment):
    """True when `user` is the assignment's lead: the lead fixed on it at submission, or the active lead in the same
    project the employee reports to."""
    if role_type(user) != LEVEL_LEAD or user.project_id != assignment.project_id:
        return False
    return assignment.lead_id == user.id or assignment.employee.reports_to_id == user.id


def history_viewer(user, assignment_id):
    """(assignment, viewer kind) for someone who may read its history: "full" for anyone who may view the project's
    forms (manager, any grant, Super Admin), "lead" for its lead (no admin or offshore entries). The employee has no
    history. Aborts 404 for an unknown assignment and 403 for anyone else."""
    from app.appraisals.assignments.models import AppraisalAssignment
    assignment = db.session.get(AppraisalAssignment, assignment_id)
    if assignment is None:
        abort(404, message="Appraisal not found.")
    if assignment.employee_id != user.id:
        if level_satisfies(project_level(user, assignment.project), FORM_VIEW_LEVEL):
            return assignment, "full"
        if leads_assignment(user, assignment):
            return assignment, "lead"
    abort(403, message="You don't have access to this appraisal's history.")


# ---- admin comments --------------------------------------------------------------

# Who may add an admin comment: an admin with Write or Create on the project. Not a manager, not a Super Admin
# (whose level everywhere is Read), never a lead. COMMENT_LEVELS (Write and Create) is what the comments table accepts.


def admin_comments_visible(user, assignment, is_assignee):
    """The one decision on who sees admin comments: a manager of the project, any admin with a grant on it and a
    Super Admin. Never the employee, never a lead (a lead's level satisfies only "lead")."""
    return not is_assignee and level_satisfies(project_level(user, assignment.project), LEVEL_READ)


def can_add_admin_comment(user, project):
    return project_level(user, project) in COMMENT_LEVELS


def require_admin_commenter(user, assignment_id):
    """(assignment, level) when `user` may add an admin comment to it; 404 / 403 otherwise."""
    assignment, is_assignee = assignment_access(user, assignment_id)
    level = project_level(user, assignment.project)
    if is_assignee or level not in COMMENT_LEVELS:
        abort(403, message="Only an admin with Write or Create on this project can add a comment.")
    return assignment, level


# ---- sheets and exports --------------------------------------------------------

# Who opens an employee's appraisal sheet, exports the project sheet and logs either export: a manager of the project,
# an admin with any grant and a Super Admin. Never a lead (whose level satisfies only "lead") and never the employee.
SHEET_LEVEL = LEVEL_READ


def can_export_sheets(user, project):
    return level_satisfies(project_level(user, project), SHEET_LEVEL)


def require_sheet_exporter(user, assignment_id):
    """The assignment, when `user` may print its appraisal sheet; 404 for an unknown one and 403 otherwise."""
    assignment, is_assignee = assignment_access(user, assignment_id)
    if is_assignee or not can_export_sheets(user, assignment.project):
        abort(403, message="Only a manager or an admin of this project can export appraisal sheets.")
    return assignment


# ---- closing a form ------------------------------------------------------------

# Closing a sent form: a manager of the project only, whatever an admin's grant.
FORM_CLOSE_LEVEL = LEVEL_MANAGER
FORM_CLOSED = "This form is closed, so this appraisal can no longer be changed."


def can_close_forms(user, project):
    return level_satisfies(project_level(user, project), FORM_CLOSE_LEVEL)


def form_closed(assignment):
    """True once the assignment's form is closed: every write on it (answers, files, reviews, change requests,
    admin comments, shares) is refused. Acknowledging a finalised result is the one thing that still works."""
    return assignment.form.status == CLOSED


def refuse_if_closed(assignment):
    """409 when the assignment's form is closed. Call it from every write check on an assignment."""
    if form_closed(assignment):
        abort(409, message=FORM_CLOSED)
