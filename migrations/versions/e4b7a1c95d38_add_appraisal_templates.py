"""Appraisals: templates, and the seeded shared "Coder quarterly review".

New table: appraisal_templates (name, description, owning project, shared flag
with its approver and time, and the definition snapshot as JSON). One shared
template is seeded from the prototype's sample form so the library is not
empty: three sections, seven questions and the rating meanings.

The new table follows the backend-only access model: RLS on, nothing granted
to PUBLIC / anon / authenticated, full access for hph_app when that role exists.

Revision ID: e4b7a1c95d38
Revises: b8d41f6a2c90
"""
import sqlalchemy as sa
from alembic import op

revision = "e4b7a1c95d38"
down_revision = "b8d41f6a2c90"
branch_labels = None
depends_on = None

_TABLE = "appraisal_templates"
_SEQUENCE = f"{_TABLE}_id_seq"
SEED_NAME = "Coder quarterly review"


def _question(key, type_, label, mandatory=True, settings=None):
    return {"key": key, "type": type_, "label": label, "helpText": None, "mandatory": mandatory,
            "answeredBy": "employee", "weight": 1, "settings": settings or {}, "condition": None}


def _labels(prefix, labels):
    return [{"key": f"{prefix}_{index}", "label": label} for index, label in enumerate(labels, start=1)]


SEED_DEFINITION = {
    "leadReview": True,
    "sections": [
        {"key": "s_achievements", "title": "Achievements", "description": None, "questions": [
            _question("q_achievements", "long", "What were your key achievements this quarter?"),
            _question("q_charts_per_day", "number", "Average charts coded per day", settings={"unit": "charts / day", "min": 0}),
            _question("q_accuracy", "rating", "Rate your coding accuracy this quarter", settings={"scale": 5, "anchors": {
                "1": "Audit score below 92%", "2": "Audit score 92–94.9%", "3": "Audit score 95–96.9%",
                "4": "Audit score 97–97.9%", "5": "Audit score 98% or above"}}),
        ]},
        {"key": "s_competencies", "title": "Competencies", "description": None, "questions": [
            _question("q_competencies", "grid", "Rate yourself on each competency", settings={
                "rows": _labels("r", ["Coding accuracy", "Productivity", "Guideline adherence", "Communication", "Teamwork"]),
                "scale": 5,
                "anchors": {
                    "1": "Well below what the role needs; needs close support",
                    "2": "Sometimes below what the role needs; needs some support",
                    "3": "Meets what the role needs",
                    "4": "Often goes beyond what the role needs",
                    "5": "Consistently a model for others"}}),
        ]},
        {"key": "s_growth", "title": "Growth", "description": None, "questions": [
            _question("q_growth_area", "single", "Which area do you want to grow in next quarter?", settings={
                "options": _labels("o", ["Specialty coding (E/M)", "Surgery coding", "Audit and QA", "Team lead skills"])}),
            _question("q_support", "long", "What support do you need from your lead or manager?", mandatory=False),
            _question("q_evidence", "file", "Certificates or evidence", mandatory=False,
                      settings={"kinds": ["pdf", "image", "excel"], "maxFiles": 3}),
        ]},
    ],
}


def upgrade():
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=True),
        sa.Column("shared", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("shared_by_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("shared_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("definition", sa.JSON(), nullable=False),
        sa.Column("created_by_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("shared OR project_id IS NOT NULL", name="ck_appraisal_templates_owner"),
    )
    op.create_index("ix_appraisal_templates_project_id", _TABLE, ["project_id"])

    templates = sa.table(
        _TABLE,
        sa.column("name", sa.String),
        sa.column("description", sa.Text),
        sa.column("shared", sa.Boolean),
        sa.column("shared_at", sa.DateTime(timezone=True)),
        sa.column("definition", sa.JSON),
    )
    op.execute(templates.insert().values(
        name=SEED_NAME,
        description="Quarterly self-review for coders: achievements, competencies and growth.",
        shared=True,
        shared_at=sa.func.now(),
        definition=SEED_DEFINITION,
    ))

    op.execute(f"ALTER TABLE public.{_TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"REVOKE ALL ON TABLE public.{_TABLE} FROM PUBLIC")
    op.execute(f"""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN REVOKE ALL ON TABLE public.{_TABLE} FROM anon; END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN REVOKE ALL ON TABLE public.{_TABLE} FROM authenticated; END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hph_app') THEN
            GRANT SELECT, INSERT, UPDATE, DELETE ON public.{_TABLE} TO hph_app;
            CREATE POLICY {_TABLE}_backend ON public.{_TABLE} TO hph_app USING (true) WITH CHECK (true);
        END IF;
    END $$""")
    op.execute(f"REVOKE ALL ON SEQUENCE public.{_SEQUENCE} FROM PUBLIC")
    op.execute(f"""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN REVOKE ALL ON SEQUENCE public.{_SEQUENCE} FROM anon; END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN REVOKE ALL ON SEQUENCE public.{_SEQUENCE} FROM authenticated; END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hph_app') THEN GRANT USAGE, SELECT ON SEQUENCE public.{_SEQUENCE} TO hph_app; END IF;
    END $$""")


def downgrade():
    op.drop_table(_TABLE)
