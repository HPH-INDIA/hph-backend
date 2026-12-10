"""Appraisals: per-project appraisal forms, responses, reviews and results.

Layout, split by area so work on one area rarely touches another's files:

- ``access.py``  - the one access layer: every "may this user do this on this
  project or assignment" decision lives there. Routes and services ask it;
  they never decide access themselves.
- ``common.py``  - the response envelope helper and schema shared by every area.
- ``models.py``  - imports every area's models so the app factory sees them.
- ``events/``    - the one events recorder that writes every audit event.
- one subpackage per area (``context`` first; forms, assignments, reviews,
  offshore and notifications follow), each with ``routes.py`` (thin
  MethodViews), ``services.py`` (logic) and ``schemas.py``; an area with tables
  adds its own ``models.py``.

Every route is registered on the single blueprint below, under /api/appraisals.
"""
from flask_smorest import Blueprint

bp = Blueprint("appraisals", __name__, url_prefix="/api/appraisals", description="Project appraisals")

from app.appraisals.context import routes as context_routes  # noqa: E402,F401
from app.appraisals.forms import routes as forms_routes  # noqa: E402,F401
from app.appraisals.templates import routes as templates_routes  # noqa: E402,F401
from app.appraisals.assignments import routes as assignments_routes  # noqa: E402,F401
from app.appraisals.mine import routes as mine_routes  # noqa: E402,F401
from app.appraisals.deadlines import routes as deadlines_routes  # noqa: E402,F401
from app.appraisals.files import routes as files_routes  # noqa: E402,F401
from app.appraisals.reviews import routes as reviews_routes  # noqa: E402,F401
from app.appraisals.leads import routes as leads_routes  # noqa: E402,F401
from app.appraisals.offshore import routes as offshore_routes  # noqa: E402,F401
from app.appraisals.offshore import public_routes as offshore_public_routes  # noqa: E402,F401
from app.appraisals.events import routes as events_routes  # noqa: E402,F401
from app.appraisals.results import routes as results_routes  # noqa: E402,F401
from app.appraisals.changes import routes as changes_routes  # noqa: E402,F401
from app.appraisals.admin_comments import routes as admin_comments_routes  # noqa: E402,F401
from app.appraisals.closing import routes as closing_routes  # noqa: E402,F401
from app.appraisals.sheets import routes as sheets_routes  # noqa: E402,F401
from app.appraisals.notifications import routes as notifications_routes  # noqa: E402,F401
