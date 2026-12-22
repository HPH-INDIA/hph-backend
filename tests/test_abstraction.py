"""Quality measures abstraction: one linked master sheet, per-abstractor
scope, filter-0 groups, and writing only finished patients back."""
import datetime as dt
from datetime import timedelta
from io import BytesIO
from uuid import uuid4

import pytest
from openpyxl import Workbook, load_workbook

from app.abstraction import services, template
from app.abstraction.models import AbstractionAbstractor, AbstractionPatient, AbstractionSheet
from app.abstraction.sheet_client import SheetError, SheetFile
from app.abstraction.workbook import SheetLayoutError, apply_updates, parse_workbook
from app.encryption.passwords import hash_password
from app.extensions import db
from app.roles.models import Role, RoleType
from app.users.models import Project, User

PASSWORD = "test-password"
HEADERS = [column.header for column in template.COLUMNS]
LINK = "https://contoso.sharepoint.com/sites/quality/Shared%20Documents/master.xlsx"


def row(practice, abstractor, mbi, first, last, **cells):
    values = {"ASSOCIATED_PRACTICE": practice, "Assigned Abstractor": abstractor, "BENE_MBI_ID": mbi,
              "BENE_1ST_NAME": first, "BENE_LAST_NAME": last, "BENE_SEX_CD": 1,
              "BENE_BRTH_DT": dt.date(1950, 1, 2), "DM_FILTER": 1, "BCS_FILTER": 1, "CCS_FILTER": 1,
              "DEP_FILTER": 1, "HTN_FILTER": 1}
    values.update(cells)
    return [values.get(column.key) for column in template.COLUMNS]


def workbook_bytes(rows, extra_tab=True, headers=HEADERS):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Abstraction"
    sheet.append(headers)
    for item in rows:
        sheet.append(item)
    if extra_tab:
        notes = workbook.create_sheet("Read me")
        notes["A1"] = "Keep this tab"
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def default_rows():
    return [
        row("Lakeside", "Meena", "1AA1AA1AA11", "Jude", "Dryrun"),
        row("Lakeside", "Meena", "2BB2BB2BB22", "Cade", "Specimen", BCS_FILTER=0, CCS_FILTER=0),
        row("Northgate", "Meena", "3CC3CC3CC33", "Ugo", "Demoski", DM_FILTER=0, BCS_FILTER=0, CCS_FILTER=0,
            DEP_FILTER=0, HTN_FILTER=0),
        row("Cedar Hill", "Priya", "4DD4DD4DD44", "Ivy", "Sample"),
    ]


class FakeSheets:
    """Stands in for SharePoint: files held in memory, with eTags."""

    provider = "graph"

    def __init__(self):
        self.files = {}
        self.uploads = 0
        self.conflict_once = False
        self.locked = False

    def put(self, link, data, name="master.xlsx"):
        self.files[link] = {"data": data, "etag": uuid4().hex, "name": name}

    def configured(self):
        return True

    def resolve(self, link):
        if link not in self.files:
            raise SheetError("That file wasn't found.", code="not_found", status=404)
        return SheetFile(drive_id="drive", item_id=link, name=self.files[link]["name"], web_url=link,
                         etag=self.files[link]["etag"])

    def download(self, file):
        if file.item_id not in self.files:
            raise SheetError("That file wasn't found.", code="not_found", status=404)
        entry = self.files[file.item_id]
        return entry["data"], entry["etag"]

    def upload(self, file, data, etag):
        entry = self.files[file.item_id]
        if self.locked:
            raise SheetError("The sheet is open or locked in Excel.", code="locked", status=423)
        if self.conflict_once:
            self.conflict_once = False
            entry["etag"] = uuid4().hex
            raise SheetError("The sheet changed while it was being saved.", code="conflict", status=409)
        assert etag == entry["etag"]
        self.uploads += 1
        entry["data"], entry["etag"] = data, uuid4().hex
        return entry["etag"]


class Client:
    def __init__(self, app, user):
        from tests.conftest import ApiClient
        self.api = ApiClient(app.test_client())
        status, _ = self.api.login(user.email, PASSWORD)
        assert status == 200

    def get(self, path):
        return self.api.get("/api/abstraction" + path)

    def post(self, path, body=None):
        return self.api.post("/api/abstraction" + path, body)

    def patch(self, path, body=None):
        return self.api.patch("/api/abstraction" + path, body)

    def put(self, path, body=None):
        return self.api._write("put", "/api/abstraction" + path, body)

    def delete(self, path, body=None):
        return self.api.delete("/api/abstraction" + path, body or {})


@pytest.fixture
def sheets(app):
    fake = FakeSheets()
    fake.put(LINK, workbook_bytes(default_rows()))
    app.extensions["abstraction_sheet_client"] = fake
    yield fake
    app.extensions.pop("abstraction_sheet_client", None)


@pytest.fixture
def world(app, sheets):
    token = uuid4().hex[:8]
    project = Project.query.filter_by(name="RCM").one()
    roles = {code: Role.query.join(RoleType).filter(RoleType.code == code).first()
             for code in ("employee", "manager", "admin")}
    roles["abstractor"] = Role.query.filter_by(title="Quality Abstractor").one()
    users = {}

    def make(name, role, first, last, with_project=True):
        user = User(email=f"qa-{token}-{name}@example.com", first_name=first, last_name=last,
                    emp_id=f"QA-{token}-{name}", role_id=roles[role].id,
                    project_id=project.id if with_project else None, password_hash=hash_password(PASSWORD),
                    first_login=False, is_active=True)
        db.session.add(user)
        db.session.flush()
        users[name] = user

    make("admin", "admin", "Ada", f"Admin{token}", with_project=False)
    make("manager", "manager", "Mo", f"Manager{token}")
    make("meena", "abstractor", f"Meena{token}", "Rao")
    make("priya", "abstractor", f"Priya{token}", "Nair")
    make("coder", "employee", "Cody", f"Coder{token}")
    db.session.commit()
    yield {"users": users, "token": token}
    # Users outlive a test here, so make sure these never match a sheet name in a later one.
    for user in users.values():
        user.is_active = False
    db.session.commit()


def link_sheet(app, world, map_logins=True):
    admin = Client(app, world["users"]["admin"])
    status, body = admin.put("/sheet", {"link": LINK})
    assert status == 200, body
    if map_logins:
        for name in ("Meena", "Priya"):
            abstractor = AbstractionAbstractor.query.filter_by(name_key=name.lower()).one()
            status, body = admin.patch(f"/abstractors/{abstractor.id}", {"userId": world["users"][name.lower()].id})
            assert status == 200, body
    return admin


def patients_of(client, query=""):
    status, body = client.get("/patients" + query)
    assert status == 200, body
    return body["data"]["items"]


# ---- pure helpers ------------------------------------------------------------

def test_filter_zero_means_not_needed():
    assert template.needed({"DM_FILTER": "1"}, "dm")
    assert template.needed({"DM_FILTER": ""}, "dm")
    assert not template.needed({"DM_FILTER": "0"}, "dm")
    assert not template.needed({"DM_FILTER": "0.0"}, "dm")
    assert template.needed_groups({"DM_FILTER": "0", "HTN_FILTER": "0"}) == ["bcs", "ccs", "dep"]


def test_clean_value_checks_each_type():
    by_key = template.BY_KEY
    assert template.clean_value(by_key["A1c Date"], "2026-03-04") == "2026-03-04"
    assert template.clean_value(by_key["DM Measure Status"], "≤9") == "≤9"
    assert template.clean_value(by_key["A1c Value"], " 7.2 ") == "7.2"
    for key, bad in (("A1c Date", "03/04/2026"), ("A1c Date", "2026-02-31"), ("Sys BP", "12.5"),
                     ("A1c Value", "high"), ("DM Measure Status", "Fine")):
        with pytest.raises(ValueError):
            template.clean_value(by_key[key], bad)


def test_parse_finds_columns_by_header_and_skips_blank_rows():
    reordered = list(reversed(HEADERS)) + ["Extra column"]
    index = {header.strip(): position for position, header in enumerate(reordered)}
    source = default_rows()[0]
    cells = [None] * len(reordered)
    for column in template.COLUMNS:
        cells[index[column.key]] = source[column.index]
    parsed = parse_workbook(workbook_bytes([cells, [None] * len(reordered)], headers=reordered))
    assert len(parsed.rows) == 1 and parsed.rows[0].row_number == 2
    values = parsed.rows[0].values
    assert values["BENE_1ST_NAME"] == "Jude" and values["BENE_BRTH_DT"] == "1950-01-02" and values["DM_FILTER"] == "1"


def test_parse_rejects_other_layouts():
    with pytest.raises(SheetLayoutError) as error:
        parse_workbook(workbook_bytes([], headers=HEADERS[:-2]))
    assert "IRR" in str(error.value)
    with pytest.raises(SheetLayoutError):
        parse_workbook(b"not a workbook")


def test_apply_updates_changes_only_the_named_rows():
    data = workbook_bytes(default_rows())
    key = lambda identity: identity["BENE_MBI_ID"]  # noqa: E731
    new_data, written = apply_updates(data, {
        "2BB2BB2BB22": {"A1c Value": "8.6", "A1c Date": "2026-05-06", "DM Measure Status": "≤9",
                        "BENE_1ST_NAME": "Hacked", "DM_FILTER": "0"},
        "missing": {"A1c Value": "1"},
    }, key)
    assert written == {"2BB2BB2BB22"}
    workbook = load_workbook(BytesIO(new_data))
    assert workbook.sheetnames == ["Abstraction", "Read me"] and workbook["Read me"]["A1"].value == "Keep this tab"
    rows = parse_workbook(new_data).rows
    assert rows[1].values["A1c Value"] == "8.6" and rows[1].values["A1c Date"] == "2026-05-06"
    # Identity and filter columns are never written.
    assert rows[1].values["BENE_1ST_NAME"] == "Cade" and rows[1].values["DM_FILTER"] == "1"
    assert rows[0].values == parse_workbook(data).rows[0].values
    sheet = workbook["Abstraction"]
    assert sheet.cell(row=3, column=HEADERS.index("A1c Value") + 1).value == 8.6
    assert sheet.cell(row=3, column=HEADERS.index("A1c Date") + 1).is_date


# ---- linking the sheet ---------------------------------------------------------

def test_nothing_is_shown_before_a_sheet_is_linked(app, world):
    admin = Client(app, world["users"]["admin"])
    status, body = admin.get("/sheet")
    assert status == 200 and body["data"]["connected"] is False and body["data"]["canManage"] is True
    assert patients_of(admin) == []
    status, body = admin.get("/dashboard")
    assert body["data"]["total"] == 0 and body["data"]["abstractors"] == []
    status, body = admin.post("/sync", {})
    assert status == 409 and body["code"] == "no_sheet"


def test_only_an_admin_can_link_the_sheet(app, world):
    for name in ("manager", "meena"):
        status, _ = Client(app, world["users"][name]).put("/sheet", {"link": LINK})
        assert status == 403
    status, _ = Client(app, world["users"]["coder"]).get("/sheet")
    assert status == 403  # no Quality abstraction feature at all
    assert AbstractionSheet.query.count() == 0


def test_link_loads_rows_and_encrypts_identity(app, world):
    admin = link_sheet(app, world, map_logins=False)
    status, body = admin.get("/sheet")
    assert body["data"]["connected"] and body["data"]["patientCount"] == 4 and body["data"]["name"] == "master.xlsx"
    stored = AbstractionPatient.query.order_by(AbstractionPatient.row_number).first()
    assert "BENE_MBI_ID" not in stored.values and "BENE_1ST_NAME" not in stored.values
    assert b"Jude" not in bytes(stored.identity_enc) and b"1AA1AA1AA11" not in bytes(stored.identity_enc)
    rows = patients_of(admin)
    assert [(item["firstName"], item["neededCount"], item["status"]) for item in rows] == [
        ("Jude", 5, "todo"), ("Cade", 3, "todo"), ("Ugo", 0, "synced"), ("Ivy", 5, "todo")]
    assert rows[1]["needed"] == {"dm": True, "bcs": False, "ccs": False, "dep": True, "bp": True}


def test_bad_link_or_layout_changes_nothing(app, world, sheets):
    admin = link_sheet(app, world)
    status, body = admin.put("/sheet", {"link": "https://contoso.sharepoint.com/nope.xlsx", "replace": True})
    assert status == 404
    sheets.put("bad", workbook_bytes([], headers=HEADERS[:5]))
    status, body = admin.put("/sheet", {"link": "bad", "replace": True})
    assert status == 422 and body["code"] == "bad_layout"
    assert AbstractionSheet.query.one().link == LINK and AbstractionPatient.query.count() == 4


def test_names_match_logins_automatically_when_unambiguous(app, world, sheets):
    token = world["token"]
    sheets.put(LINK, workbook_bytes([row("Lakeside", f"Meena{token}", "1AA1AA1AA11", "Jude", "Dryrun"),
                                     row("Lakeside", f"priya{token} NAIR", "2BB2BB2BB22", "Cade", "Specimen"),
                                     row("Lakeside", "Nobody Known", "3CC3CC3CC33", "Ugo", "Demoski")]))
    admin = link_sheet(app, world, map_logins=False)
    by_name = {item.name_key: item.user_id for item in AbstractionAbstractor.query.all()}
    assert by_name[f"meena{token}"] == world["users"]["meena"].id
    assert by_name[f"priya{token} nair"] == world["users"]["priya"].id
    assert by_name["nobody known"] is None


# ---- scope -------------------------------------------------------------------

def test_abstractor_sees_only_their_own_patients(app, world):
    admin = link_sheet(app, world)
    meena = Client(app, world["users"]["meena"])
    priya = Client(app, world["users"]["priya"])
    assert [item["firstName"] for item in patients_of(meena)] == ["Jude", "Cade", "Ugo"]
    assert [item["firstName"] for item in patients_of(priya)] == ["Ivy"]
    ivy = patients_of(priya)[0]["id"]
    assert meena.get(f"/patients/{ivy}")[0] == 404
    assert meena.patch(f"/patients/{ivy}", {"values": {"DM Notes": "x"}})[0] == 404
    priya_row = AbstractionAbstractor.query.filter_by(name_key="priya").one()
    assert meena.get(f"/patients?abstractorId={priya_row.id}")[0] == 403
    assert meena.get("/abstractors")[0] == 403

    status, body = meena.get("/dashboard")
    data = body["data"]
    # Ugo needs nothing (every filter is 0), so he already counts as finished.
    assert (data["total"], data["complete"], data["left"]) == (3, 1, 2) and "abstractors" not in data
    assert data["practices"] == [
        {"name": "Lakeside", "total": 2, "complete": 0, "left": 2, "toSync": 0},
        {"name": "Northgate", "total": 1, "complete": 1, "left": 0, "toSync": 0}]

    status, body = admin.get("/dashboard")
    assert body["data"]["total"] == 4
    assert [(item["name"], item["total"], item["left"]) for item in body["data"]["abstractors"]] == [
        ("Meena", 3, 2), ("Priya", 1, 1)]
    manager = Client(app, world["users"]["manager"])
    assert len(patients_of(manager)) == 4
    assert [item["firstName"] for item in patients_of(manager, f"?abstractorId={priya_row.id}")] == ["Ivy"]


def test_unmapped_login_sees_nothing(app, world):
    admin = link_sheet(app, world, map_logins=False)
    meena = Client(app, world["users"]["meena"])
    assert patients_of(meena) == []
    assert meena.get("/dashboard")[1]["data"]["linked"] is False


def test_search_and_filters(app, world):
    admin = link_sheet(app, world)
    assert [item["lastName"] for item in patients_of(admin, "?search=spec")] == ["Specimen"]
    assert [item["firstName"] for item in patients_of(admin, "?search=4DD4")] == ["Ivy"]
    assert [item["firstName"] for item in patients_of(admin, "?practice=Lakeside")] == ["Jude", "Cade"]
    assert [item["firstName"] for item in patients_of(admin, "?status=left")] == ["Jude", "Cade", "Ivy"]
    assert [item["firstName"] for item in patients_of(admin, "?status=synced")] == ["Ugo"]


# ---- entering data -----------------------------------------------------------

def test_filter_zero_groups_cannot_be_filled_or_marked(app, world):
    admin = link_sheet(app, world)
    meena = Client(app, world["users"]["meena"])
    cade = patients_of(meena)[1]["id"]
    status, body = meena.patch(f"/patients/{cade}", {"values": {"BCS Notes": "x"}})
    assert status == 422 and "isn't needed" in body["message"]
    status, body = meena.patch(f"/patients/{cade}", {"done": {"bcs": True}})
    assert status == 422
    status, body = meena.patch(f"/patients/{cade}", {"values": {"BENE_1ST_NAME": "x"}})
    assert status == 422
    status, body = meena.patch(f"/patients/{cade}", {"values": {"DM_FILTER": "0"}})
    assert status == 422
    status, body = meena.patch(f"/patients/{cade}", {"values": {"A1c Value": "abc"}})
    assert status == 422


def test_save_mark_done_and_complete(app, world):
    admin = link_sheet(app, world)
    meena = Client(app, world["users"]["meena"])
    cade = patients_of(meena)[1]["id"]
    status, body = meena.get(f"/patients/{cade}")
    assert body["data"]["values"]["BENE_MBI_ID"] == "2BB2BB2BB22" and body["data"]["version"] == 1
    status, body = meena.patch(f"/patients/{cade}", {
        "values": {"A1c Value": "8.6", "DM Measure Status": "≤9", "DM Notes": "ok"}, "done": {"dm": True}, "version": 1})
    assert status == 200, body
    data = body["data"]
    assert (data["doneCount"], data["neededCount"], data["status"], data["version"]) == (1, 3, "in_progress", 2)
    # A finished group is locked until it is reopened.
    assert meena.patch(f"/patients/{cade}", {"values": {"DM Notes": "changed"}})[0] == 422
    assert meena.patch(f"/patients/{cade}", {"values": {"DM Notes": "changed"}, "done": {"dm": False}})[0] == 200
    assert meena.patch(f"/patients/{cade}", {"done": {"dm": True}, "version": 1})[0] == 409  # stale copy
    status, body = meena.patch(f"/patients/{cade}", {"done": {"dm": True, "dep": True, "bp": True}})
    assert body["data"]["status"] == "done" and body["data"]["doneCount"] == 3
    assert body["data"]["nextTodoId"] == patients_of(meena)[0]["id"]
    assert meena.get("/dashboard")[1]["data"]["toSync"] == 1
    # The completion date is set by the app, can't be typed, and is cleared when the patient is reopened.
    assert body["data"]["values"]["Date Completed"] == services.business_today().isoformat()
    assert meena.patch(f"/patients/{cade}", {"values": {"Date Completed": "2026-01-01"}})[0] == 422
    assert meena.patch(f"/patients/{cade}", {"done": {"bp": False}})[1]["data"]["values"]["Date Completed"] == ""


def test_progress_by_day(app, world):
    admin = link_sheet(app, world)
    meena = Client(app, world["users"]["meena"])
    priya = Client(app, world["users"]["priya"])
    today = services.business_today()
    yesterday = today - timedelta(days=1)
    jude, cade = (item["id"] for item in patients_of(meena)[:2])
    ivy = patients_of(priya)[0]["id"]

    def finish_all(client, patient_id):
        needed = client.get(f"/patients/{patient_id}")[1]["data"]["needed"]
        assert client.patch(f"/patients/{patient_id}", {"done": {group: True for group, need in needed.items() if need}})[0] == 200

    for client, patient_id in ((meena, jude), (meena, cade), (priya, ivy)):
        finish_all(client, patient_id)
    # Cade was finished yesterday.
    AbstractionPatient.query.filter_by(id=cade).update({"completed_at": AbstractionPatient.completed_at - timedelta(days=1)})
    db.session.commit()

    data = meena.get("/progress")[1]["data"]
    # Ugo needs nothing, so he is never counted as work done.
    assert data["oversight"] is False and data["patients"] == 2
    assert [(item["date"], item["patients"]) for item in data["items"]] == [(today.isoformat(), 1), (yesterday.isoformat(), 1)]
    assert "abstractorName" not in data["items"][0]

    data = admin.get("/progress")[1]["data"]
    assert [(item["date"], item["abstractorName"], item["patients"]) for item in data["items"]] == [
        (today.isoformat(), "Meena", 1), (today.isoformat(), "Priya", 1), (yesterday.isoformat(), "Meena", 1)]
    assert data["days"][0] == today.isoformat() and len(data["days"]) == 7
    assert [(person["name"], person["patients"], person["activeDays"]) for person in data["abstractors"]] == [
        ("Meena", 2, 2), ("Priya", 1, 1)]
    # Someone who finished nothing in the dates is still listed, with zero.
    earlier = admin.get(f"/progress?from={yesterday.isoformat()}&to={yesterday.isoformat()}")[1]["data"]
    assert [(person["name"], person["patients"]) for person in earlier["abstractors"]] == [("Meena", 1), ("Priya", 0)]
    assert "abstractors" not in meena.get("/progress")[1]["data"]
    priya_row = AbstractionAbstractor.query.filter_by(name_key="priya").one()
    assert admin.get(f"/progress?abstractorId={priya_row.id}")[1]["data"]["patients"] == 1
    assert admin.get(f"/progress?from={today.isoformat()}&to={today.isoformat()}")[1]["data"]["patients"] == 2
    # An abstractor can't ask for someone else's, and a reopened patient no longer counts.
    assert meena.get(f"/progress?abstractorId={priya_row.id}")[0] == 403
    group = next(group for group, done in meena.get(f"/patients/{jude}")[1]["data"]["done"].items() if done)
    assert meena.patch(f"/patients/{jude}", {"done": {group: False}})[0] == 200
    assert [(item["date"], item["patients"]) for item in meena.get("/progress")[1]["data"]["items"]] == [(yesterday.isoformat(), 1)]
    assert admin.get(f"/progress?from={(today + timedelta(days=1)).isoformat()}&to={today.isoformat()}")[0] == 422


# ---- writing back ------------------------------------------------------------

def finish(client, patient_id, groups=("dm", "dep", "bp"), **values):
    status, body = client.patch(f"/patients/{patient_id}", {"values": values, "done": {group: True for group in groups}})
    assert status == 200, body


def test_sync_writes_only_finished_patients(app, world, sheets):
    admin = link_sheet(app, world)
    meena = Client(app, world["users"]["meena"])
    jude, cade = (item["id"] for item in patients_of(meena)[:2])
    finish(meena, cade, **{"A1c Value": "8.6", "A1c Date": "2026-05-06", "DM Measure Status": "≤9"})
    status, body = meena.patch(f"/patients/{jude}", {"values": {"DM Notes": "half way"}, "done": {"dm": True}})
    assert status == 200

    status, body = admin.post("/sync", {})
    assert status == 200, body
    assert body["data"]["written"] == 1 and body["data"]["left"] == 2 and sheets.uploads == 1  # Jude and Ivy
    rows = {item.values["BENE_1ST_NAME"]: item.values for item in parse_workbook(sheets.files[LINK]["data"]).rows}
    assert rows["Cade"]["A1c Value"] == "8.6" and rows["Cade"]["DM Measure Status"] == "≤9"
    assert rows["Cade"]["Date Completed"] == services.business_today().isoformat()  # set by the app
    assert rows["Jude"]["Date Completed"] == ""
    assert rows["Jude"]["DM Notes"] == ""  # not finished, so not written
    assert load_workbook(BytesIO(sheets.files[LINK]["data"])).sheetnames == ["Abstraction", "Read me"]
    assert [item["status"] for item in patients_of(meena)] == ["in_progress", "synced", "synced"]

    # Nothing new to write: the file is not touched again.
    status, body = admin.post("/sync", {})
    assert body["data"]["written"] == 0 and sheets.uploads == 1

    # Editing a written patient sends them again.
    assert meena.patch(f"/patients/{cade}", {"values": {"Patient Notes": "late note"}})[0] == 200
    assert admin.post("/sync", {})[1]["data"]["written"] == 1
    assert parse_workbook(sheets.files[LINK]["data"]).rows[1].values["Patient Notes"] == "late note"


def test_only_an_admin_reads_or_writes_the_sheet(app, world, sheets):
    admin = link_sheet(app, world)
    meena, priya = Client(app, world["users"]["meena"]), Client(app, world["users"]["priya"])
    manager = Client(app, world["users"]["manager"])
    finish(meena, patients_of(meena)[1]["id"], **{"DM Notes": "meena"})
    finish(priya, patients_of(priya)[0]["id"], groups=template.GROUP_IDS, **{"DM Notes": "priya"})
    for client in (meena, priya, manager):
        assert client.post("/sync", {})[0] == 403
        assert client.post("/sheet/refresh")[0] == 403
    assert sheets.uploads == 0
    # The entries are safe in the database in the meantime.
    assert admin.get("/dashboard")[1]["data"]["toSync"] == 2

    # The admin can write one abstractor's finished patients, or everyone's.
    priya_id = AbstractionAbstractor.query.filter_by(name_key="priya").one().id
    assert admin.post("/sync", {"abstractorId": priya_id})[1]["data"]["written"] == 1
    rows = parse_workbook(sheets.files[LINK]["data"]).rows
    assert rows[3].values["DM Notes"] == "priya" and rows[1].values["DM Notes"] == ""
    assert admin.post("/sync", {})[1]["data"]["written"] == 1
    assert parse_workbook(sheets.files[LINK]["data"]).rows[1].values["DM Notes"] == "meena"


def test_sync_retries_once_when_the_sheet_changed_and_reports_a_lock(app, world, sheets):
    admin = link_sheet(app, world)
    meena = Client(app, world["users"]["meena"])
    cade = patients_of(meena)[1]["id"]
    finish(meena, cade)
    sheets.locked = True
    status, body = admin.post("/sync", {})
    assert status == 423 and "locked" in body["message"]
    assert patients_of(meena)[1]["status"] == "done"  # still waiting
    sheets.locked, sheets.conflict_once = False, True
    status, body = admin.post("/sync", {})
    assert status == 200 and body["data"]["written"] == 1 and sheets.uploads == 1


def test_sync_finds_rows_after_the_sheet_was_reordered(app, world, sheets):
    admin = link_sheet(app, world)
    meena = Client(app, world["users"]["meena"])
    finish(meena, patients_of(meena)[1]["id"], **{"DM Notes": "moved"})
    sheets.put(LINK, workbook_bytes(list(reversed(default_rows()))))
    assert admin.post("/sync", {})[1]["data"]["written"] == 1
    rows = {item.values["BENE_1ST_NAME"]: item for item in parse_workbook(sheets.files[LINK]["data"]).rows}
    assert rows["Cade"].values["DM Notes"] == "moved" and rows["Cade"].row_number == 4


# ---- no data left behind -------------------------------------------------------

def test_refresh_follows_the_sheet(app, world, sheets):
    admin = link_sheet(app, world)
    meena = Client(app, world["users"]["meena"])
    jude = patients_of(meena)[0]["id"]
    assert meena.patch(f"/patients/{jude}", {"values": {"DM Notes": "mine"}})[0] == 200
    rows = default_rows()
    rows[0][HEADERS.index("DM Notes")] = "from excel"          # Jude has unsaved entries: the app's win
    rows[0][HEADERS.index("BCS_FILTER")] = 0                    # ...but the filter still follows the sheet
    rows[3][HEADERS.index("Assigned Abstractor")] = "Meena"     # Ivy is reassigned
    del rows[1]                                                 # Cade is removed
    rows.append(row("Summit", "Meena", "5EE5EE5EE55", "Noor", "Placeholder"))
    sheets.put(LINK, workbook_bytes(rows))
    status, body = admin.post("/sheet/refresh")
    assert status == 200 and (body["data"]["added"], body["data"]["removed"]) == (1, 1)
    assert [item["firstName"] for item in patients_of(meena)] == ["Jude", "Ugo", "Ivy", "Noor"]
    status, body = meena.get(f"/patients/{jude}")
    assert body["data"]["values"]["DM Notes"] == "mine" and body["data"]["neededCount"] == 4
    assert patients_of(Client(app, world["users"]["priya"])) == []
    # Priya's name is no longer in the sheet but stays linked to her login for next time.
    assert AbstractionAbstractor.query.filter_by(name_key="priya").one().user_id == world["users"]["priya"].id


def test_empty_sheet_leaves_no_patients(app, world, sheets):
    admin = link_sheet(app, world)
    sheets.put(LINK, workbook_bytes([]))
    status, body = admin.post("/sheet/refresh")
    assert status == 200 and body["data"]["removed"] == 4
    assert AbstractionPatient.query.count() == 0
    assert admin.get("/dashboard")[1]["data"]["abstractors"] == []


def test_linking_another_sheet_sets_the_old_one_aside_and_shows_none_of_it(app, world, sheets):
    admin = link_sheet(app, world, map_logins=False)
    sheets.put("second", workbook_bytes([row("Maple Street", "Arjun", "9ZZ9ZZ9ZZ99", "Rex", "Fixture")]), "second.xlsx")
    status, body = admin.put("/sheet", {"link": "second"})
    assert status == 409 and body["code"] == "replace_required" and body["data"]["currentName"] == "master.xlsx"
    status, body = admin.put("/sheet", {"link": "second", "replace": True})
    assert status == 200 and body["data"]["counts"]["resumed"] is False, body
    # Only the new sheet's patients, practices and abstractors are visible anywhere.
    assert [item["firstName"] for item in patients_of(admin)] == ["Rex"]
    board = admin.get("/dashboard")[1]["data"]
    assert board["total"] == 1 and [item["name"] for item in board["practices"]] == ["Maple Street"]
    assert [item["name"] for item in admin.get("/abstractors")[1]["data"]["abstractors"]] == ["Arjun"]
    sheet = admin.get("/sheet")[1]["data"]
    assert sheet["name"] == "second.xlsx" and sheet["patientCount"] == 1
    assert [(item["name"], item["patientCount"]) for item in sheet["earlier"]] == [("master.xlsx", 4)]
    # A non-admin is told nothing about earlier sheets.
    assert "earlier" not in Client(app, world["users"]["manager"]).get("/sheet")[1]["data"]


def test_linking_an_earlier_sheet_again_resumes_its_progress(app, world, sheets):
    admin = link_sheet(app, world)
    meena = Client(app, world["users"]["meena"])
    jude, cade = (item["id"] for item in patients_of(meena)[:2])
    finish(meena, cade, **{"A1c Value": "8.6", "DM Measure Status": "≤9"})  # finished, never synced
    assert meena.patch(f"/patients/{jude}", {"values": {"DM Notes": "half way"}, "done": {"dm": True}})[0] == 200

    sheets.put("second", workbook_bytes([row("Maple Street", "Meena", "9ZZ9ZZ9ZZ99", "Rex", "Fixture")]), "second.xlsx")
    assert admin.put("/sheet", {"link": "second", "replace": True})[0] == 200
    assert [item["firstName"] for item in patients_of(meena)] == ["Rex"]
    assert meena.get(f"/patients/{cade}")[0] == 404  # the set-aside sheet's patients can't be opened
    assert admin.post("/sync", {})[1]["data"]["written"] == 0 and sheets.uploads == 0

    status, body = admin.put("/sheet", {"link": LINK, "replace": True})
    assert status == 200 and body["data"]["counts"]["resumed"] is True, body
    assert "resumed" in body["message"] and body["data"]["counts"]["pending"] == 2
    assert [item["status"] for item in patients_of(meena)] == ["in_progress", "done", "synced"]
    assert meena.get(f"/patients/{jude}")[1]["data"]["values"]["DM Notes"] == "half way"
    assert meena.get(f"/patients/{cade}")[1]["data"]["id"] == cade
    assert [item["name"] for item in admin.get("/sheet")[1]["data"]["earlier"]] == ["second.xlsx"]
    # The finished patient goes to the right file.
    assert admin.post("/sync", {})[1]["data"]["written"] == 1
    rows = {item.values["BENE_1ST_NAME"]: item.values for item in parse_workbook(sheets.files[LINK]["data"]).rows}
    assert rows["Cade"]["A1c Value"] == "8.6"
    assert "Rex" not in rows and len(parse_workbook(sheets.files["second"]["data"]).rows) == 1


def test_a_reuploaded_copy_of_an_earlier_sheet_resumes_too(app, world, sheets):
    admin = link_sheet(app, world)
    meena = Client(app, world["users"]["meena"])
    assert meena.patch(f"/patients/{patients_of(meena)[0]['id']}", {"values": {"DM Notes": "kept"}})[0] == 200
    sheets.put("second", workbook_bytes([row("Maple Street", "Meena", "9ZZ9ZZ9ZZ99", "Rex", "Fixture")]), "second.xlsx")
    assert admin.put("/sheet", {"link": "second", "replace": True})[0] == 200

    # The same workbook uploaded again as a new file: same name, same patients, new location.
    sheets.put("copy", workbook_bytes(default_rows()), "master.xlsx")
    status, body = admin.put("/sheet", {"link": "copy", "replace": True})
    assert status == 200 and body["data"]["counts"]["resumed"] is True, body
    assert meena.get(f"/patients/{patients_of(meena)[0]['id']}")[1]["data"]["values"]["DM Notes"] == "kept"

    # Same name but different patients is a different sheet: nothing is carried into it.
    sheets.put("other", workbook_bytes(default_rows()[:2]), "second.xlsx")
    status, body = admin.put("/sheet", {"link": "other", "replace": True})
    assert status == 200 and body["data"]["counts"]["resumed"] is False
    assert all(item["status"] == "todo" for item in patients_of(admin))


def test_earlier_sheets_can_be_removed_and_expire(app, world, sheets):
    from datetime import timedelta

    admin = link_sheet(app, world)
    sheets.put("second", workbook_bytes([row("Maple Street", "Arjun", "9ZZ9ZZ9ZZ99", "Rex", "Fixture")]), "second.xlsx")
    assert admin.put("/sheet", {"link": "second", "replace": True})[0] == 200
    earlier = admin.get("/sheet")[1]["data"]["earlier"][0]
    assert Client(app, world["users"]["manager"]).delete(f"/sheet/earlier/{earlier['id']}")[0] == 403
    status, body = admin.delete(f"/sheet/earlier/{earlier['id']}")
    assert status == 200 and body["data"]["removed"] == 4
    assert AbstractionPatient.query.count() == 1 and admin.get("/sheet")[1]["data"]["earlier"] == []
    assert admin.delete(f"/sheet/earlier/{earlier['id']}")[0] == 404
    # The linked sheet can't be removed through this route.
    assert admin.delete(f"/sheet/earlier/{AbstractionSheet.query.one().id}")[0] == 404

    # A set-aside sheet older than the retention period is deleted the next time a sheet is linked.
    assert admin.put("/sheet", {"link": LINK, "replace": True})[0] == 200
    old = AbstractionSheet.query.filter_by(is_active=False).one()
    old.set_aside_at -= timedelta(days=app.config["ABSTRACTION_KEEP_EARLIER_SHEETS_DAYS"] + 1)
    db.session.commit()
    sheets.put("third", workbook_bytes(default_rows()[:1]), "third.xlsx")
    assert admin.put("/sheet", {"link": "third", "replace": True})[0] == 200
    assert sorted(item.name for item in AbstractionSheet.query.all()) == ["master.xlsx", "third.xlsx"]
    assert AbstractionPatient.query.count() == 5


def test_disconnect_clears_everything_and_warns_about_unwritten_entries(app, world, sheets):
    admin = link_sheet(app, world)
    meena = Client(app, world["users"]["meena"])
    assert meena.patch(f"/patients/{patients_of(meena)[0]['id']}", {"values": {"DM Notes": "x"}})[0] == 200
    status, body = admin.delete("/sheet")
    assert status == 409 and body["code"] == "pending_entries" and body["data"]["pendingCount"] == 1
    assert Client(app, world["users"]["manager"]).delete("/sheet", {"discard": True})[0] == 403
    status, body = admin.delete("/sheet", {"discard": True})
    assert status == 200 and body["data"]["removed"] == 4
    assert AbstractionSheet.query.count() == 0 and AbstractionPatient.query.count() == 0
    assert patients_of(meena) == []
    assert meena.get("/sheet")[1]["data"]["connected"] is False
    # Linking again starts clean; rows the sheet already has a status for stay finished.
    assert admin.put("/sheet", {"link": LINK})[0] == 200
    assert meena.get("/dashboard")[1]["data"]["toSync"] == 0


def test_relinking_keeps_finished_rows_finished(app, world, sheets):
    admin = link_sheet(app, world)
    meena = Client(app, world["users"]["meena"])
    finish(meena, patients_of(meena)[1]["id"], **{"DM Measure Status": "≤9", "DEP Measure Status": "Neg",
                                                 "BP Measure Status": "Not Done"})
    assert admin.post("/sync", {})[1]["data"]["written"] == 1
    assert admin.delete("/sheet")[0] == 200
    assert admin.put("/sheet", {"link": LINK})[0] == 200
    assert [item["status"] for item in patients_of(meena)] == ["todo", "synced", "synced"]


def test_a_save_waits_while_a_sync_is_writing_the_sheet(app, world, sheets):
    """An entry saved mid-sync must not be lost: the row stays locked until the sync has committed."""
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError

    admin = link_sheet(app, world)
    meena = Client(app, world["users"]["meena"])
    cade = patients_of(meena)[1]["id"]
    finish(meena, cade, **{"DM Notes": "first"})
    blocked = []
    real_upload = sheets.upload

    def upload(file, data, etag):
        with db.engine.connect() as other:  # what a second request would do at this moment
            other.execute(text("SET lock_timeout = '300ms'"))
            try:
                other.execute(text("SELECT id FROM abstraction_patients WHERE id = :id FOR UPDATE"), {"id": cade})
            except OperationalError:
                blocked.append(True)
            other.rollback()
        return real_upload(file, data, etag)

    sheets.upload = upload
    status, body = admin.post("/sync", {})
    assert status == 200 and body["data"]["written"] == 1, body
    assert blocked == [True]

    # Once the sync is done the row is free again, and a later edit is picked up by the next sync.
    sheets.upload = real_upload
    assert meena.patch(f"/patients/{cade}", {"values": {"Patient Notes": "after"}})[0] == 200
    assert admin.post("/sync", {})[1]["data"]["written"] == 1


def test_entries_the_sheet_lost_are_kept_and_written_again(app, world, sheets):
    """Someone saves an older copy of the workbook over ours: the entries stay here and go back."""
    admin = link_sheet(app, world)
    meena = Client(app, world["users"]["meena"])
    cade = patients_of(meena)[1]["id"]
    before = sheets.files[LINK]["data"]
    finish(meena, cade, **{"A1c Value": "8.6", "A1c Date": "2026-05-06", "DM Measure Status": "≤9"})
    assert admin.post("/sync", {})[1]["data"]["written"] == 1

    # Unchanged sheet: nothing is considered lost, nothing is rewritten.
    body = admin.post("/sync", {})[1]
    assert body["data"]["restored"] == 0 and body["data"]["written"] == 0 and sheets.uploads == 1

    sheets.put(LINK, before)  # the older copy, without Cade's entries
    status, body = admin.post("/sync", {})
    assert status == 200, body
    assert body["data"]["restored"] == 1 and body["data"]["written"] == 1
    rows = {item.values["BENE_1ST_NAME"]: item.values for item in parse_workbook(sheets.files[LINK]["data"]).rows}
    assert rows["Cade"]["A1c Value"] == "8.6" and rows["Cade"]["DM Measure Status"] == "≤9"
    assert rows["Cade"]["Date Completed"] == services.business_today().isoformat()  # set by the app
    assert rows["Jude"]["Date Completed"] == ""
    status, body = meena.get(f"/patients/{cade}")
    assert body["data"]["values"]["A1c Value"] == "8.6" and body["data"]["status"] == "synced"


def test_simultaneous_syncs_and_saves_lose_nothing(app, world, sheets):
    """Two syncs start at the same moment while another entry is being saved."""
    import threading
    import time

    admin = link_sheet(app, world)
    meena, priya = Client(app, world["users"]["meena"]), Client(app, world["users"]["priya"])
    mine, other = patients_of(meena)[1]["id"], patients_of(priya)[0]["id"]
    late = patients_of(meena)[2]["id"]
    finish(meena, mine, **{"DM Notes": "from meena"})
    groups = template.needed_groups(priya.get(f"/patients/{other}")[1]["data"]["values"])
    finish(priya, other, groups=groups, **{"Patient Notes": "from priya"})

    real_upload = sheets.upload

    def slow_upload(file, data, etag):
        time.sleep(0.4)  # keep the first sync in flight while the others arrive
        return real_upload(file, data, etag)

    sheets.upload = slow_upload
    results, errors = {}, []

    def run(name, call):
        try:
            with app.app_context():
                results[name] = call()
        except Exception as error:  # noqa: BLE001 - surfaced through the assertion below
            errors.append((name, repr(error)))

    late_groups = template.needed_groups(meena.get(f"/patients/{late}")[1]["data"]["values"])
    # Each thread needs its own signed-in client: a test client is not safe to share.
    meena_saver = Client(app, world["users"]["meena"])
    second_admin = Client(app, world["users"]["admin"])
    threads = [
        threading.Thread(target=run, args=("meena", lambda: admin.post("/sync", {}))),
        threading.Thread(target=run, args=("priya", lambda: second_admin.post("/sync", {}))),
        threading.Thread(target=run, args=("save", lambda: meena_saver.patch(
            f"/patients/{late}", {"values": {"Patient Notes": "saved mid-sync"},
                                  "done": {group: True for group in late_groups}}))),
    ]
    threads[0].start()
    time.sleep(0.1)
    threads[1].start()
    threads[2].start()
    for thread in threads:
        thread.join(timeout=20)
    assert not errors, errors
    assert all(results[name][0] == 200 for name in ("meena", "priya", "save")), results

    sheets.upload = real_upload
    rows = {item.values["BENE_1ST_NAME"] + item.values["BENE_LAST_NAME"]: item.values
            for item in parse_workbook(sheets.files[LINK]["data"]).rows}
    notes = [values["DM Notes"] for values in rows.values()] + [values["Patient Notes"] for values in rows.values()]
    assert "from meena" in notes and "from priya" in notes  # neither sync overwrote the other

    # The entry saved while the syncs ran was not marked written by mistake; the next sync sends it.
    db.session.expire_all()
    assert meena.get(f"/patients/{late}")[1]["data"]["values"]["Patient Notes"] == "saved mid-sync"
    if "saved mid-sync" not in notes:
        assert admin.post("/sync", {})[1]["data"]["written"] == 1
    final = [item.values["Patient Notes"] for item in parse_workbook(sheets.files[LINK]["data"]).rows]
    assert "saved mid-sync" in final and "from priya" in final
