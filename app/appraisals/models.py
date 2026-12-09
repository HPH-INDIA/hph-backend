"""Every appraisal table, imported here so the app factory (and Alembic) sees it.

Each area keeps its tables in its own ``<area>/models.py``; add one import line
per area below when the area gains its first table.
"""
from app.appraisals.forms import models as forms_models  # noqa: F401
