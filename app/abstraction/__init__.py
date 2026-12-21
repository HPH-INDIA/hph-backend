from flask_smorest import Blueprint

bp = Blueprint(
    "abstraction", __name__, url_prefix="/api/abstraction",
    description="Quality measures chart abstraction backed by one SharePoint master sheet",
)

from app.abstraction import routes  # noqa: E402,F401
