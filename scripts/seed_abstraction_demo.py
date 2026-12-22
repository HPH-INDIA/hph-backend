"""Local demo data for quality abstraction. Never run against a real database.

Creates a QUALITY project with a manager, a lead and four abstractor logins,
one admin, and a mock master workbook (41 made-up patients) in the local
sheet folder. Needs ABSTRACTION_SHEET_PROVIDER=local.

    venv/bin/python scripts/seed_abstraction_demo.py

The logins' shared password is taken from ABSTRACTION_DEMO_PASSWORD, or
generated and written to <local sheet folder>/demo-logins.txt.
"""
import datetime as dt
import random
import secrets
import sys
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import create_app  # noqa: E402
from app.abstraction import template  # noqa: E402
from app.encryption.passwords import hash_password  # noqa: E402
from app.extensions import db  # noqa: E402
from app.roles.models import Role, RoleType  # noqa: E402
from app.users.models import Project, User  # noqa: E402

WORKBOOK = "Quality abstraction master (mock).xlsx"
ASSIGNMENTS = {  # abstractor -> practice -> number of patients
    "Meena": {"Lakeside Family Practice": 5, "Northgate Medical": 4, "Riverbend Clinic": 3},
    "Priya": {"Cedar Hill Primary Care": 6, "Summit Internal Medicine": 4},
    "Arjun": {"Maple Street Health": 5, "Lakeside Family Practice": 4},
    "Kavita": {"Northgate Medical": 3, "Summit Internal Medicine": 4, "Cedar Hill Primary Care": 3},
}
FIRST = ("Jude", "Cade", "Ugo", "Ivy", "Noor", "Rex", "Lena", "Omar", "Tess", "Finn", "Maya", "Hugo", "Zara", "Eli",
         "Nina", "Otis", "Ruth", "Sami", "Vera", "Wes", "Anya")
LAST = ("Dryrun", "Specimen", "Demoski", "Sample", "Placeholder", "Fixture", "Mockley", "Testa", "Exampleton",
        "Dummett", "Fakely", "Stubbs", "Protoe", "Trialson")
PEOPLE = (  # key, first, last, role title, role type, reports to
    ("manager", "Quinn", "Manager", None, "manager", None),
    ("lead", "Lee", "Lead", None, "lead", "manager"),
    ("meena", "Meena", "Rao", "Quality Abstractor", "employee", "lead"),
    ("priya", "Priya", "Nair", "Quality Abstractor", "employee", "lead"),
    ("arjun", "Arjun", "Mehta", "Quality Abstractor", "employee", "lead"),
    ("kavita", "Kavita", "Iyer", "Quality Abstractor", "employee", "lead"),
    ("admin", "Asha", "Admin", None, "admin", None),
)


def build_workbook(path):
    rng = random.Random(41)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Abstraction"
    sheet.append([column.header for column in template.COLUMNS])
    for cell in sheet[1]:
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor="FFCAEDFB")
    names = [(first, last) for last in LAST for first in FIRST]
    rng.shuffle(names)
    count = 0
    for abstractor, practices in ASSIGNMENTS.items():
        for practice, total in practices.items():
            for _ in range(total):
                first, last = names[count]
                count += 1
                female = rng.random() < 0.5
                filters = {"DM_FILTER": int(rng.random() < 0.6), "BCS_FILTER": int(female and rng.random() < 0.8),
                           "CCS_FILTER": int(rng.random() < 0.7), "DEP_FILTER": int(rng.random() < 0.8),
                           "HTN_FILTER": int(rng.random() < 0.7)}
                if count == 3:  # one patient who needs nothing
                    filters = dict.fromkeys(filters, 0)
                values = {
                    "ASSOCIATED_PRACTICE": practice, "Assigned Abstractor": abstractor,
                    "BENE_MBI_ID": f"{rng.randint(1, 9)}MK{rng.randint(0, 9)}DM{rng.randint(0, 9)}MK{rng.randint(10, 99)}",
                    "BENE_1ST_NAME": first, "BENE_LAST_NAME": last, "BENE_SEX_CD": 2 if female else 1,
                    "BENE_BRTH_DT": dt.date(rng.randint(1938, 1958), rng.randint(1, 12), rng.randint(1, 28)), **filters,
                }
                if filters["DM_FILTER"]:
                    values.update({"Diabetes Dx Date": dt.date(2025, rng.randint(1, 12), rng.randint(1, 28)), "Diabetes Code": "E11.9"})
                if filters["HTN_FILTER"]:
                    values.update({"HTN Dx Date": dt.date(2025, rng.randint(1, 12), rng.randint(1, 28)), "HTN Dx Code": "I10"})
                sheet.append([values.get(column.key) for column in template.COLUMNS])
    for column in template.COLUMNS:
        if column.type == "date":
            for cell in sheet.iter_cols(min_col=column.index + 1, max_col=column.index + 1, min_row=2):
                for item in cell:
                    item.number_format = "mm-dd-yy"
    notes = workbook.create_sheet("Read me")
    notes["A1"] = "Mock data for demos. Every patient on the Abstraction tab is made up."
    workbook.save(path)
    return count


def main():
    app = create_app()
    with app.app_context():
        if app.config["ABSTRACTION_SHEET_PROVIDER"] != "local" or not app.config["ABSTRACTION_LOCAL_SHEET_DIR"]:
            sys.exit("Set ABSTRACTION_SHEET_PROVIDER=local and ABSTRACTION_LOCAL_SHEET_DIR first; this is local demo data only.")
        folder = Path(app.config["ABSTRACTION_LOCAL_SHEET_DIR"])
        folder.mkdir(parents=True, exist_ok=True)
        import os
        password = os.environ.get("ABSTRACTION_DEMO_PASSWORD")
        generated = password is None
        if generated:
            password = f"{secrets.choice(('grove', 'harbor', 'meadow', 'cedar'))}-{secrets.choice(('prairie', 'summit', 'river'))}-{secrets.randbelow(9000) + 1000}"
        project = Project.query.filter_by(name="QUALITY").first()
        if project is None:
            project = Project(name="QUALITY")
            db.session.add(project)
            db.session.flush()
        created = {}
        for key, first, last, title, role_type, parent in PEOPLE:
            email = f"{key}@quality-demo.local"
            user = User.query.filter_by(email=email).first()
            query = Role.query.join(RoleType).filter(RoleType.code == role_type)
            role = (query.filter(Role.title == title) if title else query.order_by(Role.id)).first()
            if user is None:
                user = User(email=email, emp_id=f"QDEMO-{key.upper()}", first_name=first, last_name=last, role_id=role.id)
                db.session.add(user)
            user.project_id = None if role_type == "admin" else project.id
            user.reports_to_id = created[parent].id if parent else None
            user.password_hash, user.first_login, user.is_active = hash_password(password), False, True
            db.session.flush()
            created[key] = user
        db.session.commit()
        total = build_workbook(folder / WORKBOOK)
        if generated:
            (folder / "demo-logins.txt").write_text(
                "Local demo logins (all share one password)\n"
                + "".join(f"  {user.email}\n" for user in created.values()) + f"Password: {password}\n")
        print(f"Wrote {total} mock patients to {folder / WORKBOOK}")
        print("Logins: " + ", ".join(user.email for user in created.values()))
        print(f"Password: {'see ' + str(folder / 'demo-logins.txt') if generated else 'from ABSTRACTION_DEMO_PASSWORD'}")
        print(f'As the admin, link the sheet by entering: {WORKBOOK}')


if __name__ == "__main__":
    main()
