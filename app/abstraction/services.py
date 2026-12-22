"""Quality measures abstraction: link the master sheet, scope patients to
their abstractor, save entries, and write only finished patients back.

Rules
- The sheet decides which patients exist and who they are assigned to. Rows
  that disappear from the sheet disappear here on the next read.
- The app holds entries in progress. A patient is written to the sheet only
  once every needed measure group is marked done.
- A measure group whose FILTER cell is 0 is not needed: it can't be edited
  and doesn't count toward the patient's total.
- Abstractors (employee / lead) see only patients assigned to their login;
  manager / admin / super_admin see everyone.
"""
import hashlib
import hmac
import json
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from flask import current_app
from flask_smorest import abort

from app.abstraction.models import AbstractionAbstractor, AbstractionPatient, AbstractionSheet, AbstractionSyncLog
from app.abstraction.sheet_client import SheetError, SheetFile, get_client
from app.abstraction.template import (
    ABSTRACTOR_KEY, BY_KEY, COMPLETED_KEY, EDITABLE_KEYS, GROUP_IDS, IDENTITY_KEYS, PRACTICE_KEY, ROW_KEY_FIELDS, STATUS_KEY,
    clean_value, needed, needed_groups,
)
from app.abstraction.workbook import apply_updates, parse_workbook
from app.auth import has_feature
from app.encryption.crypto import unwrap_key, wrap_key
from app.extensions import db
from app.users.models import User

FEATURE = "quality_abstraction"
OVERSIGHT_ROLE_TYPES = ("manager", "admin", "super_admin")
SHEET_ADMIN_ROLE_TYPES = ("admin", "super_admin")
STATUSES = ("todo", "in_progress", "done", "synced", "left")


def now():
    return datetime.now(timezone.utc)


# ---- who can do what -------------------------------------------------------

def role_type(user):
    return user.role.role_type.code if user is not None and user.role is not None else None


def is_oversight(user):
    return role_type(user) in OVERSIGHT_ROLE_TYPES


def can_manage_sheet(user):
    return role_type(user) in SHEET_ADMIN_ROLE_TYPES and has_feature(user, FEATURE, "write")


def full_name(user):
    return " ".join(part for part in ((user.first_name or "").strip(), (user.last_name or "").strip()) if part)


# ---- identity --------------------------------------------------------------

def name_key(name):
    return " ".join((name or "").split()).lower()


def row_key_of(identity):
    secret = current_app.config.get("ABSTRACTION_IDENTITY_KEY") or current_app.config["KAIRON_IDENTITY_KEY"]
    message = "|".join(name_key(identity.get(key)) for key in ROW_KEY_FIELDS)
    return hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()


def encrypt_identity(identity):
    return wrap_key(json.dumps(identity, sort_keys=True).encode())


def decrypt_identity(patient):
    return json.loads(unwrap_key(bytes(patient.identity_enc)))


# ---- sheet -----------------------------------------------------------------

def current_sheet(lock=False):
    """The linked sheet. Earlier sheets that were set aside are never returned."""
    query = db.select(AbstractionSheet).where(AbstractionSheet.is_active.is_(True))
    if lock:
        query = query.with_for_update()
    return db.session.execute(query).scalar_one_or_none()


def _file(sheet):
    return SheetFile(drive_id=sheet.drive_id, item_id=sheet.item_id, name=sheet.name, web_url=sheet.web_url,
                     etag=sheet.etag)


def _iso(value):
    return value.isoformat() if value else None


def serialize_sheet(user):
    client = get_client()
    sheet = current_sheet()
    manage = can_manage_sheet(user)
    base = {"connected": sheet is not None, "canManage": manage, "provider": client.provider,
            "configured": client.configured()}
    if manage:
        base["earlier"] = earlier_sheets()
    if sheet is None:
        return base
    base.update({
        "name": sheet.name, "worksheet": sheet.worksheet_name, "lastReadAt": _iso(sheet.last_read_at),
        "lastSyncedAt": _iso(sheet.last_synced_at),
    })
    if manage or is_oversight(user):
        base.update({
            "link": sheet.link, "webUrl": sheet.web_url,
            "connectedBy": full_name(sheet.connected_by) if sheet.connected_by else None,
            "connectedAt": _iso(sheet.created_at),
            "pendingCount": _pending_query(sheet).count(),
            "patientCount": AbstractionPatient.query.filter_by(sheet_id=sheet.id).count(),
        })
    return base


def _pending_query(sheet):
    """Patients with entries the sheet doesn't have yet."""
    return AbstractionPatient.query.filter_by(sheet_id=sheet.id, edited=True)


def _log(kind, sheet_name, actor, added=0, removed=0, written=0, message=None):
    db.session.add(AbstractionSyncLog(kind=kind, sheet_name=sheet_name, actor_id=actor.id if actor else None,
                                      added=added, removed=removed, written=written, message=message))


def _recount(patient):
    groups = needed_groups(patient.values)
    done = {group_id: True for group_id in groups if (patient.done or {}).get(group_id)}
    patient.done = done
    patient.needed_count = len(groups)
    patient.done_count = len(done)
    complete = patient.done_count == patient.needed_count
    if complete and not patient.is_complete:
        patient.completed_at = now()
        # The sheet's "Date Completed" is the business day the last needed group was marked done.
        if groups:
            patient.values = {**patient.values, COMPLETED_KEY: patient.completed_at.astimezone(BUSINESS_ZONE).date().isoformat()}
    if not complete:
        patient.completed_at = None
        if patient.values.get(COMPLETED_KEY):
            patient.values = {**patient.values, COMPLETED_KEY: ""}
    patient.is_complete = complete


def _match_user(name):
    """The login a sheet name most plausibly belongs to, or None."""
    key = name_key(name)
    people = [user for user in User.query.filter(User.is_active.is_(True)).all() if has_feature(user, FEATURE)]
    exact = [user for user in people if name_key(full_name(user)) == key]
    if len(exact) == 1:
        return exact[0]
    first = [user for user in people if name_key(user.first_name) == key]
    return first[0] if len(first) == 1 else None


def _abstractor_for(name, cache):
    key = name_key(name)
    if not key:
        return None
    if key not in cache:
        row = AbstractionAbstractor.query.filter_by(name_key=key).first()
        if row is None:
            matched = _match_user(name)
            row = AbstractionAbstractor(name=" ".join(name.split()), name_key=key,
                                        user_id=matched.id if matched else None)
            db.session.add(row)
            db.session.flush()
        cache[key] = row
    return cache[key]


def _drop_unused_abstractors():
    """Names that no longer appear in the sheet and aren't linked to a login."""
    in_use = db.select(AbstractionPatient.abstractor_id).where(AbstractionPatient.abstractor_id.isnot(None))
    AbstractionAbstractor.query.filter(
        AbstractionAbstractor.user_id.is_(None), AbstractionAbstractor.id.notin_(in_use)
    ).delete(synchronize_session=False)


def reconcile(sheet, parsed):
    """Make the patient table match the sheet's rows. Returns counts."""
    # Lock the rows so an abstractor's save can't land between this read and the commit; it waits and
    # then sees the result. (Callers already hold the sheet lock, so two reads never run together.)
    locked = (db.select(AbstractionPatient).filter_by(sheet_id=sheet.id).order_by(AbstractionPatient.id)
              .with_for_update().execution_options(populate_existing=True))
    existing = {patient.row_key: patient for patient in db.session.execute(locked).scalars()}
    cache, seen = {}, set()
    added = duplicates = restored = 0
    for row in parsed.rows:
        identity = {key: row.values[key] for key in IDENTITY_KEYS}
        row_key = row_key_of(identity)
        if row_key in seen:
            duplicates += 1
            continue
        seen.add(row_key)
        plain = {key: value for key, value in row.values.items() if key not in IDENTITY_KEYS}
        abstractor = _abstractor_for(plain.get(ABSTRACTOR_KEY, ""), cache)
        patient = existing.get(row_key)
        if patient is None:
            # A measure the sheet already has a status for was finished before; don't ask for it again.
            done = {group_id: True for group_id in needed_groups(plain) if plain.get(STATUS_KEY[group_id])}
            patient = AbstractionPatient(
                sheet_id=sheet.id, row_key=row_key, row_number=row.row_number,
                practice_name=plain.get(PRACTICE_KEY, "")[:255], abstractor_id=abstractor.id if abstractor else None,
                identity_enc=encrypt_identity(identity), values=plain, done=done, edited=False)
            _recount(patient)
            db.session.add(patient)
            added += 1
            continue
        patient.row_number = row.row_number
        patient.practice_name = plain.get(PRACTICE_KEY, "")[:255]
        patient.abstractor_id = abstractor.id if abstractor else None
        if decrypt_identity(patient) != identity:
            patient.identity_enc = encrypt_identity(identity)
        # Entries made here win over the sheet's cells; the sheet still owns assignment and filters.
        kept = {**patient.values, **{key: value for key, value in plain.items() if key not in EDITABLE_KEYS}}
        if patient.edited:
            merged = kept
        elif patient.synced_at is not None and _sheet_lost_entries(kept, plain):
            # This patient was written to the sheet, but the sheet no longer has those entries (someone
            # saved an older copy over it). Keep ours and queue the row to be written again.
            merged = kept
            patient.edited = True
            restored += 1
        else:
            merged = plain
        if merged != patient.values:
            patient.values = merged
            _recount(patient)
    gone = [patient for row_key, patient in existing.items() if row_key not in seen]
    removed_with_entries = sum(1 for patient in gone if patient.edited)
    for patient in gone:
        db.session.delete(patient)
    db.session.flush()
    _drop_unused_abstractors()
    sheet.worksheet_name = parsed.worksheet
    sheet.last_read_at = now()
    return {"added": added, "removed": len(gone), "removedWithEntries": removed_with_entries,
            "duplicates": duplicates, "skippedBlank": parsed.skipped_blank_identity, "total": len(seen),
            "restored": restored}


def _sheet_lost_entries(kept, plain):
    """True when a cell this app wrote no longer holds that value in the sheet."""
    for key, value in _row_update_values(kept).items():
        try:
            in_sheet = clean_value(BY_KEY[key], plain.get(key, ""))
        except ValueError:
            return True
        if (in_sheet or "") != (value or ""):
            return True
    return False


def _delete_sheet(sheet):
    db.session.delete(sheet)  # patients go with it (ON DELETE CASCADE)
    db.session.flush()
    db.session.expire_all()
    _drop_unused_abstractors()


def _earlier_query():
    return AbstractionSheet.query.filter(AbstractionSheet.is_active.is_(False))


def earlier_sheets():
    """Sheets that were replaced and are kept so they can be resumed."""
    patient = AbstractionPatient
    counts = {row[0]: row[1:] for row in db.session.execute(
        db.select(patient.sheet_id, db.func.count(),
                  db.func.count().filter(patient.is_complete.is_(True)),
                  db.func.count().filter(patient.edited.is_(True))).group_by(patient.sheet_id)).all()}
    keep_days = current_app.config["ABSTRACTION_KEEP_EARLIER_SHEETS_DAYS"]
    result = []
    for sheet in _earlier_query().order_by(AbstractionSheet.set_aside_at.desc()):
        total, complete, pending = counts.get(sheet.id, (0, 0, 0))
        result.append({
            "id": sheet.id, "name": sheet.name, "link": sheet.link, "webUrl": sheet.web_url, "setAsideAt": _iso(sheet.set_aside_at),
            "keptUntil": _iso(sheet.set_aside_at + timedelta(days=keep_days)) if sheet.set_aside_at else None,
            "patientCount": total, "completeCount": complete, "pendingCount": pending})
    return result


def _purge_expired_sheets():
    cutoff = now() - timedelta(days=current_app.config["ABSTRACTION_KEEP_EARLIER_SHEETS_DAYS"])
    for sheet in _earlier_query().filter(AbstractionSheet.set_aside_at < cutoff).all():
        _log("remove", sheet.name, None, removed=AbstractionPatient.query.filter_by(sheet_id=sheet.id).count(),
             message="Kept long enough; removed automatically.")
        _delete_sheet(sheet)


def _find_earlier(file, parsed):
    """The set-aside sheet this file is: the same SharePoint file, or a re-uploaded copy of it
    (same file name and exactly the same patients)."""
    same_file = _earlier_query().filter_by(drive_id=file.drive_id, item_id=file.item_id).first()
    if same_file is not None:
        return same_file
    keys = {row_key_of({key: row.values[key] for key in IDENTITY_KEYS}) for row in parsed.rows}
    for candidate in _earlier_query().filter_by(name=file.name).order_by(AbstractionSheet.set_aside_at.desc()):
        stored = set(db.session.execute(
            db.select(AbstractionPatient.row_key).filter_by(sheet_id=candidate.id)).scalars())
        if stored and stored == keys:
            return candidate
    return None


def connect_sheet(user, link, replace=False):
    client = get_client()
    file = client.resolve(link)
    sheet = current_sheet(lock=True)
    same = sheet is not None and (sheet.drive_id, sheet.item_id) == (file.drive_id, file.item_id)
    if sheet is not None and not same and not replace:
        pending = _pending_query(sheet).count()
        abort(409, message="Another sheet is already linked.", code="replace_required",
              data={"currentName": sheet.name, "pendingCount": pending})
    # Read and check the new workbook before the current one is touched.
    data, etag = client.download(file)
    parsed = parse_workbook(data)
    resumed = False
    if not same:
        if sheet is not None:
            # Set the current sheet aside with everything in it; linking it again resumes it.
            sheet.is_active = False
            sheet.set_aside_at = now()
            _log("set_aside", sheet.name, user, message="Another sheet was linked; this one is kept to resume.")
            db.session.flush()
        _purge_expired_sheets()
        sheet = _find_earlier(file, parsed)
        if sheet is not None:
            resumed = True
            sheet.is_active, sheet.set_aside_at = True, None
            sheet.drive_id, sheet.item_id = file.drive_id, file.item_id
        else:
            sheet = AbstractionSheet(link=link.strip(), drive_id=file.drive_id, item_id=file.item_id, name=file.name,
                                     web_url=file.web_url, connected_by_id=user.id)
            db.session.add(sheet)
        db.session.flush()
    sheet.link, sheet.name, sheet.web_url, sheet.etag = link.strip(), file.name, file.web_url, etag
    counts = reconcile(sheet, parsed)
    counts["resumed"] = resumed
    counts["pending"] = _pending_query(sheet).count()
    _log("resume" if resumed else "connect", sheet.name, user, added=counts["added"], removed=counts["removed"])
    db.session.commit()
    return counts


def remove_earlier_sheet(user, sheet_id):
    sheet = _earlier_query().filter_by(id=sheet_id).with_for_update().first()
    if sheet is None:
        abort(404, message="That earlier sheet is no longer kept.")
    removed = AbstractionPatient.query.filter_by(sheet_id=sheet.id).count()
    _log("remove", sheet.name, user, removed=removed)
    _delete_sheet(sheet)
    db.session.commit()
    return {"removed": removed}


def refresh_sheet(user):
    sheet = current_sheet(lock=True)
    if sheet is None:
        abort(409, message="No sheet is linked yet.", code="no_sheet")
    data, etag = get_client().download(_file(sheet))
    counts = reconcile(sheet, parse_workbook(data))
    sheet.etag = etag
    _log("refresh", sheet.name, user, added=counts["added"], removed=counts["removed"])
    db.session.commit()
    return counts


def disconnect_sheet(user, discard=False):
    sheet = current_sheet(lock=True)
    if sheet is None:
        return {"removed": 0}
    pending = _pending_query(sheet).count()
    if pending and not discard:
        abort(409, message=f"{pending} patient{' has' if pending == 1 else 's have'} entries that haven't been written to the sheet.",
              code="pending_entries", data={"pendingCount": pending})
    removed = AbstractionPatient.query.filter_by(sheet_id=sheet.id).count()
    _log("disconnect", sheet.name, user, removed=removed)
    _delete_sheet(sheet)
    db.session.commit()
    return {"removed": removed}


# ---- scope -----------------------------------------------------------------

def own_abstractor_ids(user):
    return [row.id for row in AbstractionAbstractor.query.filter_by(user_id=user.id)]


def scoped_patients(user, abstractor_id=None):
    sheet = current_sheet()
    query = AbstractionPatient.query
    if sheet is None:
        return query.filter(db.false())
    query = query.filter(AbstractionPatient.sheet_id == sheet.id)
    if is_oversight(user):
        if abstractor_id == 0:
            return query.filter(AbstractionPatient.abstractor_id.is_(None))
        return query.filter(AbstractionPatient.abstractor_id == abstractor_id) if abstractor_id else query
    own = own_abstractor_ids(user)
    if abstractor_id and abstractor_id not in own:
        abort(403, message="You can only see patients assigned to you.")
    return query.filter(AbstractionPatient.abstractor_id.in_(own or [-1]))


def get_patient(user, patient_id):
    patient = scoped_patients(user).filter(AbstractionPatient.id == patient_id).first()
    if patient is None:
        abort(404, message="Patient not found.")
    return patient


# ---- reading ---------------------------------------------------------------

def patient_status(patient):
    if patient.is_complete:
        return "done" if patient.edited else "synced"
    return "in_progress" if patient.done_count or patient.edited else "todo"


def _status_filter(query, status):
    patient = AbstractionPatient
    if status == "left":
        return query.filter(patient.is_complete.is_(False))
    if status == "todo":
        return query.filter(patient.is_complete.is_(False), patient.done_count == 0, patient.edited.is_(False))
    if status == "in_progress":
        return query.filter(patient.is_complete.is_(False), db.or_(patient.done_count > 0, patient.edited.is_(True)))
    if status == "done":
        return query.filter(patient.is_complete.is_(True), patient.edited.is_(True))
    if status == "synced":
        return query.filter(patient.is_complete.is_(True), patient.edited.is_(False))
    return query


def serialize_row(patient, identity=None):
    identity = identity or decrypt_identity(patient)
    return {
        "id": patient.id, "rowNumber": patient.row_number,
        "firstName": identity.get("BENE_1ST_NAME", ""), "lastName": identity.get("BENE_LAST_NAME", ""),
        "practice": patient.practice_name, "abstractorId": patient.abstractor_id,
        "abstractorName": patient.abstractor.name if patient.abstractor else None,
        "neededCount": patient.needed_count, "doneCount": patient.done_count,
        "needed": {group_id: needed(patient.values, group_id) for group_id in GROUP_IDS},
        "done": {group_id: bool(patient.done.get(group_id)) for group_id in GROUP_IDS},
        "status": patient_status(patient), "syncedAt": _iso(patient.synced_at),
    }


def list_patients(user, args):
    query = scoped_patients(user, args.get("abstractor_id"))
    if args.get("practice"):
        query = query.filter(AbstractionPatient.practice_name == args["practice"])
    query = _status_filter(query, args.get("status")).order_by(AbstractionPatient.row_number, AbstractionPatient.id)
    page, page_size = args["page"], args["page_size"]
    search = name_key(args.get("search"))
    if search:
        # Names are stored encrypted, so a name search is matched after decrypting the scoped rows.
        matches = []
        for patient in query:
            identity = decrypt_identity(patient)
            haystack = name_key(" ".join((identity.get("BENE_1ST_NAME", ""), identity.get("BENE_LAST_NAME", ""),
                                          identity.get("BENE_MBI_ID", ""), patient.practice_name)))
            if search in haystack:
                matches.append((patient, identity))
        total = len(matches)
        items = [serialize_row(patient, identity) for patient, identity in matches[(page - 1) * page_size:page * page_size]]
    else:
        total = query.count()
        items = [serialize_row(patient) for patient in query.offset((page - 1) * page_size).limit(page_size)]
    return {"items": items, "total": total, "page": page, "pageSize": page_size}


def _next_todo_id(user, patient):
    query = scoped_patients(user, patient.abstractor_id if is_oversight(user) and patient.abstractor_id else None).filter(
        AbstractionPatient.is_complete.is_(False), AbstractionPatient.id != patient.id)
    after = query.filter(AbstractionPatient.row_number > patient.row_number).order_by(
        AbstractionPatient.row_number, AbstractionPatient.id).first()
    first = after or query.order_by(AbstractionPatient.row_number, AbstractionPatient.id).first()
    return first.id if first else None


def serialize_patient(user, patient):
    identity = decrypt_identity(patient)
    data = serialize_row(patient, identity)
    data.update({
        "values": {**patient.values, **identity}, "version": patient.version,
        "completedAt": _iso(patient.completed_at), "nextTodoId": _next_todo_id(user, patient),
        "canEdit": has_feature(user, FEATURE, "write"),
    })
    return data


def _tally(rows):
    total = len(rows)
    complete = sum(1 for row in rows if row.is_complete)
    return {"total": total, "complete": complete, "left": total - complete,
            "toSync": sum(1 for row in rows if row.is_complete and row.edited)}


def _by_practice(rows):
    groups = {}
    for row in rows:
        groups.setdefault(row.practice_name or "(no practice)", []).append(row)
    return [{"name": name, **_tally(items)} for name, items in sorted(groups.items())]


def dashboard(user, abstractor_id=None):
    patient = AbstractionPatient
    oversight = is_oversight(user)
    rows = scoped_patients(user, abstractor_id).with_entities(
        patient.abstractor_id, patient.practice_name, patient.is_complete, patient.edited).all()
    result = {**_tally(rows), "practices": _by_practice(rows), "oversight": oversight,
              "linked": bool(own_abstractor_ids(user))}
    if oversight and not abstractor_id and abstractor_id != 0:
        by_abstractor = {}
        for row in rows:
            by_abstractor.setdefault(row.abstractor_id, []).append(row)
        names = {row.id: row for row in AbstractionAbstractor.query.all()}
        people = []
        for key, items in by_abstractor.items():
            abstractor = names.get(key)
            people.append({
                "id": key or 0, "name": abstractor.name if abstractor else "Not assigned",
                "userId": abstractor.user_id if abstractor else None,
                "userName": full_name(abstractor.user) if abstractor and abstractor.user else None,
                "userEmail": abstractor.user.email if abstractor and abstractor.user else None,
                **_tally(items), "practices": _by_practice(items),
            })
        result["abstractors"] = sorted(people, key=lambda person: (person["id"] == 0, person["name"].lower()))
    elif oversight and abstractor_id:
        abstractor = db.session.get(AbstractionAbstractor, abstractor_id)
        result["abstractor"] = {"id": abstractor.id, "name": abstractor.name} if abstractor else None
    return result


# ---- progress by day -------------------------------------------------------

# Days are counted in the team's working time zone, the same one the rest of the app uses.
BUSINESS_ZONE = ZoneInfo("Asia/Kolkata")
MAX_PROGRESS_DAYS = 92


def business_today():
    return datetime.now(BUSINESS_ZONE).date()


def daily_progress(user, start=None, end=None, abstractor_id=None):
    """Patients finished on each day, by abstractor. An abstractor only ever gets their own.

    A patient counts on the day its last needed measure group was marked done. Reopening one
    takes it off that day; finishing it again counts it on the new day. Patients that need
    nothing were never worked, so they are left out.
    """
    end = end or business_today()
    start = start or end - timedelta(days=6)
    if start > end:
        abort(422, message="The start date is after the end date.")
    if (end - start).days >= MAX_PROGRESS_DAYS:
        abort(422, message=f"Choose a range of {MAX_PROGRESS_DAYS} days or fewer.")
    oversight = is_oversight(user)
    patient = AbstractionPatient
    lower = datetime.combine(start, time.min, BUSINESS_ZONE)
    upper = datetime.combine(end + timedelta(days=1), time.min, BUSINESS_ZONE)
    rows = scoped_patients(user, abstractor_id).filter(
        patient.is_complete.is_(True), patient.needed_count > 0,
        patient.completed_at >= lower, patient.completed_at < upper,
    ).with_entities(patient.abstractor_id, patient.completed_at, patient.done_count).all()
    names = {row.id: row.name for row in AbstractionAbstractor.query.all()} if oversight else {}
    counts = {}
    for row in rows:
        key = (row.completed_at.astimezone(BUSINESS_ZONE).date(), (row.abstractor_id or 0) if oversight else 0)
        entry = counts.setdefault(key, {"patients": 0, "groups": 0})
        entry["patients"] += 1
        entry["groups"] += row.done_count
    items = []
    for (day, key), entry in counts.items():
        item = {"date": day.isoformat(), **entry}
        if oversight:
            item.update({"abstractorId": key, "abstractorName": names.get(key, "Not assigned")})
        items.append(item)
    # Newest day first; within a day, by name.
    items.sort(key=lambda item: (item.get("abstractorName") or "").lower())
    items.sort(key=lambda item: item["date"], reverse=True)
    day_count = (end - start).days + 1
    result = {"from": start.isoformat(), "to": end.isoformat(), "oversight": oversight, "items": items,
              "days": [(end - timedelta(days=offset)).isoformat() for offset in range(day_count)],
              "patients": sum(item["patients"] for item in items), "groups": sum(item["groups"] for item in items)}
    if oversight:
        # Everyone with patients in scope, including those who finished nothing in these dates.
        assigned = {key or 0 for (key,) in scoped_patients(user, abstractor_id).with_entities(patient.abstractor_id).distinct()}
        people = []
        for key in assigned:
            mine = [item for item in items if item["abstractorId"] == key]
            people.append({"id": key, "name": names.get(key, "Not assigned"),
                           "patients": sum(item["patients"] for item in mine), "groups": sum(item["groups"] for item in mine),
                           "activeDays": len(mine)})
        result["abstractors"] = sorted(people, key=lambda person: (person["id"] == 0, person["name"].lower()))
    return result


# ---- abstractor logins -----------------------------------------------------

def serialize_abstractor(row, count=0):
    return {"id": row.id, "name": row.name, "userId": row.user_id,
            "userName": full_name(row.user) if row.user else None,
            "userEmail": row.user.email if row.user else None, "patientCount": count}


def list_abstractors():
    sheet = current_sheet()
    counts = dict(db.session.execute(
        db.select(AbstractionPatient.abstractor_id, db.func.count())
        .where(AbstractionPatient.sheet_id == (sheet.id if sheet else None))
        .group_by(AbstractionPatient.abstractor_id)).all())
    rows = AbstractionAbstractor.query.order_by(AbstractionAbstractor.name).all()
    # Names that only appear in an earlier, set-aside sheet are not shown.
    return [serialize_abstractor(row, counts.get(row.id, 0)) for row in rows
            if counts.get(row.id) or row.user_id is not None]


def assignable_users():
    people = [user for user in User.query.filter(User.is_active.is_(True)).order_by(User.first_name, User.last_name)
              if has_feature(user, FEATURE)]
    return [{"id": user.id, "name": full_name(user), "email": user.email, "roleType": role_type(user)}
            for user in people]


def set_abstractor_user(abstractor_id, user_id):
    row = db.session.get(AbstractionAbstractor, abstractor_id)
    if row is None:
        abort(404, message="Abstractor not found.")
    if user_id is not None:
        user = db.session.get(User, user_id)
        if user is None or not user.is_active or not has_feature(user, FEATURE):
            abort(422, message="Choose an active user whose role has the Quality abstraction feature.")
    row.user_id = user_id
    db.session.commit()
    sheet = current_sheet()
    return serialize_abstractor(row, AbstractionPatient.query.filter_by(
        abstractor_id=row.id, sheet_id=sheet.id if sheet else None).count())


# ---- saving entries --------------------------------------------------------

def update_patient(user, patient, data):
    # Take the row lock and re-read: a sync or another save running right now finishes first.
    patient = db.session.execute(
        db.select(AbstractionPatient).filter_by(id=patient.id).with_for_update()
        .execution_options(populate_existing=True)).scalar_one_or_none()
    if patient is None:
        abort(404, message="Patient not found.")
    if data.get("version") is not None and data["version"] != patient.version:
        abort(409, message="This patient was changed by someone else. Reload to see the latest entries.",
              code="stale")
    values = dict(patient.values)
    done = dict(patient.done or {})
    changed = False
    for group_id, flag in (data.get("done") or {}).items():
        if group_id not in GROUP_IDS:
            abort(422, message=f"Unknown measure group '{group_id}'.")
        if not needed(values, group_id):
            abort(422, message="That measure group isn't needed for this patient (its filter is 0).")
        if bool(done.get(group_id)) != bool(flag):
            changed = True
        if flag:
            done[group_id] = True
        else:
            done.pop(group_id, None)
    for key, raw in (data.get("values") or {}).items():
        column = BY_KEY.get(key)
        if column is None or not column.editable:
            abort(422, message=f"'{key}' can't be edited.")
        try:
            value = clean_value(column, raw)
        except ValueError as error:
            abort(422, message=str(error))
        if value == (values.get(key) or ""):
            continue
        if column.group in GROUP_IDS:
            if not needed(values, column.group):
                abort(422, message=f"{key} belongs to a measure group that isn't needed for this patient.")
            if (patient.done or {}).get(column.group) and done.get(column.group):
                abort(422, message="Reopen the measure group before changing its entries.")
        values[key] = value
        changed = True
    if changed:
        patient.values = values
        patient.done = done
        _recount(patient)
        patient.edited = True
        patient.updated_by_id = user.id
        patient.version += 1
        db.session.commit()
    return patient


# ---- writing finished patients to the sheet --------------------------------

def _row_update_values(values):
    return {key: values.get(key, "") for key in EDITABLE_KEYS
            if BY_KEY[key].group not in GROUP_IDS or needed(values, BY_KEY[key].group)}


def _row_update(patient):
    values = patient.values
    # Patients finished before the app kept the date in their values still get it written.
    if not values.get(COMPLETED_KEY) and patient.completed_at and patient.needed_count:
        values = {**values, COMPLETED_KEY: patient.completed_at.astimezone(BUSINESS_ZONE).date().isoformat()}
    return _row_update_values(values)


def sync(user, abstractor_id=None):
    """Read the sheet, then write every finished patient in the caller's scope."""
    if not can_manage_sheet(user):
        abort(403, message="Only an admin can link, read or write the master sheet.")
    sheet = current_sheet(lock=True)
    if sheet is None:
        abort(409, message="No sheet is linked yet.", code="no_sheet")
    client = get_client()
    file = _file(sheet)
    for attempt in (1, 2):
        data, etag = client.download(file)
        counts = reconcile(sheet, parse_workbook(data))
        ready = scoped_patients(user, abstractor_id).filter(
            AbstractionPatient.is_complete.is_(True), AbstractionPatient.edited.is_(True)).all()
        written = set()
        if ready:
            new_data, written = apply_updates(data, {patient.row_key: _row_update(patient) for patient in ready},
                                              row_key_of)
            if written:
                try:
                    etag = client.upload(file, new_data, etag)
                except SheetError as error:
                    if error.code == "conflict" and attempt == 1:
                        continue  # someone saved the sheet in between: read it again and retry once
                    raise
        break
    stamp = now()
    for patient in ready:
        if patient.row_key in written:
            patient.edited = False
            patient.synced_at = stamp
    sheet.etag = etag
    sheet.last_synced_at = stamp
    _log("sync", sheet.name, user, added=counts["added"], removed=counts["removed"], written=len(written),
         message=f"{counts['restored']} written again because the sheet had lost them." if counts["restored"] else None)
    db.session.commit()
    waiting = scoped_patients(user, abstractor_id).filter(AbstractionPatient.is_complete.is_(False)).count()
    return {"written": len(written), "notFound": len(ready) - len(written), "added": counts["added"],
            "removed": counts["removed"], "removedWithEntries": counts["removedWithEntries"], "left": waiting,
            "restored": counts["restored"]}
