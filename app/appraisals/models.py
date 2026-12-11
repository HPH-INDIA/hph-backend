"""Every appraisal table, imported here so the app factory (and Alembic) sees it.

Each area keeps its tables in its own ``<area>/models.py``; add one import line
per area below when the area gains its first table.
"""
from app.appraisals.context import models as context_models  # noqa: E402,F401
from app.appraisals.events import models as events_models  # noqa: E402,F401
from app.appraisals.forms import models as forms_models  # noqa: E402,F401
from app.appraisals.templates import models as templates_models  # noqa: E402,F401
from app.appraisals.assignments import models as assignments_models  # noqa: E402,F401
from app.appraisals.answers import models as answers_models  # noqa: E402,F401
from app.appraisals.files import models as files_models  # noqa: E402,F401
from app.appraisals.reviews import models as reviews_models  # noqa: E402,F401
from app.appraisals.offshore import models as offshore_models  # noqa: E402,F401
from app.appraisals.changes import models as changes_models  # noqa: E402,F401
from app.appraisals.admin_comments import models as admin_comments_models  # noqa: E402,F401
from app.appraisals.notifications import models as notifications_models  # noqa: E402,F401
