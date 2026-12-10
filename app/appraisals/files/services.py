"""Files: attaching evidence to a file-upload question, removing it, and opening it.

Files travel inside the normal encrypted JSON body as base64, both ways. Their bytes are kept in the existing
private storage bucket under ``APPRAISAL_PREFIX`` through the storage adapter's server-side upload; nothing has a
public address. Attaching and removing also save the question's answer (the list of file references) at the
assignment's current version, so the file list and the answer never disagree.

Who may open a file is decided in ``access.require_file_viewer``.
"""
import base64
import binascii
import posixpath
from uuid import uuid4

from flask_smorest import abort

from app.appraisals import access
from app.appraisals.common import india_iso
from app.appraisals.answers import services as answers
from app.appraisals.answers.models import AppraisalAnswer
from app.appraisals.answers.shapes import AnswerError
from app.appraisals.events import services as events
from app.appraisals.files.models import AppraisalFile
from app.appraisals.forms import services as form_services
from app.extensions import db
from app.storage_imports import storage

MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_FILE_MB = MAX_FILE_BYTES // (1024 * 1024)
APPRAISAL_PREFIX = "appraisal-files"
MAX_NAME_LENGTH = 255

# What each kind takes: extension -> (content type, signatures the content starts with).
KINDS = {
    "pdf": {".pdf": ("application/pdf", (b"%PDF-",))},
    "image": {
        ".png": ("image/png", (b"\x89PNG\r\n\x1a\n",)),
        ".jpg": ("image/jpeg", (b"\xff\xd8\xff",)),
        ".jpeg": ("image/jpeg", (b"\xff\xd8\xff",)),
        ".gif": ("image/gif", (b"GIF87a", b"GIF89a")),
        ".webp": ("image/webp", (b"RIFF",)),
    },
    "excel": {
        ".xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", (b"PK\x03\x04",)),
        ".xls": ("application/vnd.ms-excel", (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",)),
    },
}
KIND_NAMES = {"pdf": "PDF", "image": "image", "excel": "Excel"}

NOT_CONFIGURED = "File storage is not set up on this server, so files can't be attached yet. Your other answers still save."
UNAVAILABLE = "File storage is unavailable right now. Try again shortly."


def _kinds_text(kinds):
    names = [KIND_NAMES[kind] for kind in KINDS if kind in kinds]
    listed = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} or {names[-1]}"
    return f"{'an' if listed[0].lower() in 'aeiou' else 'a'} {listed} file"


def _refuse(message):
    abort(422, message=message, data={"errors": {"file": [message]}})


def _clean_name(name):
    name = posixpath.basename(name.replace("\\", "/")).strip()
    if not name:
        _refuse("Give the file a name.")
    return name[-MAX_NAME_LENGTH:]


def _decoded(content):
    # A base64 text longer than any 10 MB file can encode to is refused before decoding it.
    if len(content) > (MAX_FILE_BYTES // 3 + 1) * 4:
        _refuse(f"This file is larger than {MAX_FILE_MB} MB.")
    try:
        return base64.b64decode(content, validate=True)
    except (binascii.Error, ValueError):
        _refuse("This file could not be read. Try attaching it again.")


def _content_type(name, data, kinds):
    """The stored content type, from the extension, when the question allows its kind and the content matches it."""
    allowed = f"Attach {_kinds_text(kinds)}."
    extension = posixpath.splitext(name)[1].lower()
    for kind in kinds:
        if extension in KINDS.get(kind, {}):
            content_type, signatures = KINDS[kind][extension]
            if not data.startswith(signatures):
                _refuse(f"This file's contents don't match its type. {allowed}")
            return content_type
    _refuse(allowed)


def _storage_failed():
    abort(503, message=UNAVAILABLE if storage.configured() else NOT_CONFIGURED)


def _current_refs(assignment, question):
    values, _ = answers.answers_in_force(assignment)
    return list(values.get(question.key) or [])


def _saved(assignment, question, refs, now):
    answers.save_draft(assignment, [(question, refs or None)], now)


def attach(user, assignment_id, data):
    from app.appraisals.mine import services as mine
    now = form_services.india_now()
    assignment = mine.writable(user, assignment_id, now)
    question = mine.open_questions(assignment).get(data["question_key"])
    if question is None or question.type != "file":
        _refuse("This question does not take files.")
    settings = question.settings or {}
    name = _clean_name(data["name"])
    content = _decoded(data["content"])
    if not content:
        _refuse("This file is empty.")
    if len(content) > MAX_FILE_BYTES:
        _refuse(f"This file is larger than {MAX_FILE_MB} MB.")
    content_type = _content_type(name, content, settings.get("kinds") or [])
    refs = _current_refs(assignment, question)
    limit = settings.get("maxFiles")
    if limit and len(refs) >= limit:
        _refuse(f"This question takes up to {limit} {'file' if limit == 1 else 'files'}. Remove one to attach another.")

    path = f"{APPRAISAL_PREFIX}/assignment-{assignment.id}/{uuid4().hex}"
    try:
        storage.upload(path, content)
    except storage.StorageUnavailable:
        _storage_failed()
    try:
        row = AppraisalFile(assignment_id=assignment.id, question_id=question.id, storage_path=path, original_name=name,
                            content_type=content_type, size_bytes=len(content), uploaded_by_id=user.id)
        db.session.add(row)
        db.session.flush()
        refs.append(row.reference())
        _saved(assignment, question, refs, now)
        mine.mark_started(user, assignment)
        events.record("file_uploaded", user, project=assignment.project_id, form=assignment.form_id, assignment=assignment,
                      details={"fileId": row.id, "name": name, "questionKey": question.key, "size": len(content),
                               "contentType": content_type, "version": assignment.answer_version})
        db.session.commit()
    except Exception:
        db.session.rollback()
        try:
            storage.delete(path)
        except storage.StorageUnavailable:
            pass
        raise
    return {"file": row.reference(), "answer": refs, "savedAt": india_iso(now), "status": mine.employee_status(assignment)}


def _file(file_id):
    row = db.session.get(AppraisalFile, file_id)
    if row is None:
        abort(404, message="File not found.")
    return row


def _in_submitted_version(row, assignment):
    """True when a version the employee has submitted refers to the file."""
    frozen = AppraisalAnswer.query.filter(AppraisalAnswer.assignment_id == assignment.id,
                                          AppraisalAnswer.question_id == row.question_id,
                                          AppraisalAnswer.version < assignment.answer_version)
    return any(isinstance(answer.value, list) and any(ref.get("id") == row.id for ref in answer.value) for answer in frozen)


def remove(user, file_id):
    from app.appraisals.mine import services as mine
    now = form_services.india_now()
    row = _file(file_id)
    assignment = mine.writable(user, row.assignment_id, now)
    question = mine.open_questions(assignment).get(row.question.key)
    if question is None:
        abort(409, message=mine.NOT_OPEN)
    refs = [ref for ref in _current_refs(assignment, question) if ref.get("id") != row.id]
    _saved(assignment, question, refs, now)
    kept = _in_submitted_version(row, assignment)
    events.record("file_removed", user, project=assignment.project_id, form=assignment.form_id, assignment=assignment,
                  details={"fileId": row.id, "name": row.original_name, "questionKey": question.key,
                           "version": assignment.answer_version, "kept": kept})
    if not kept:
        try:
            storage.delete(row.storage_path)
        except storage.StorageUnavailable:
            db.session.rollback()
            _storage_failed()
        db.session.delete(row)
    db.session.commit()
    return {"answer": refs, "savedAt": india_iso(now), "status": mine.employee_status(assignment)}


def download(user, file_id):
    row = _file(file_id)
    assignment = access.require_file_viewer(user, row)
    try:
        content = storage.download(row.storage_path)
    except storage.StorageUnavailable:
        _storage_failed()
    events.record("file_downloaded", user, project=assignment.project_id, form=assignment.form_id, assignment=assignment,
                  details={"fileId": row.id, "name": row.original_name, "questionKey": row.question.key})
    db.session.commit()
    return {**row.reference(), "content": base64.b64encode(content).decode()}


def file_answer(assignment, question, value):
    """A saved file answer as full references, when every file in it is attached to this assignment and question."""
    if value is None:
        return None
    ids = [ref["id"] for ref in value]
    rows = {row.id: row for row in AppraisalFile.query.filter(
        AppraisalFile.id.in_(ids), AppraisalFile.assignment_id == assignment.id, AppraisalFile.question_id == question.id)}
    if set(ids) - set(rows):
        raise AnswerError("Attach files with Attach file.")
    return [rows[file_id].reference() for file_id in ids] or None


def is_referenced(row, values):
    """True when `values` (answers by question key) refer to the file."""
    refs = (values or {}).get(row.question.key)
    return isinstance(refs, list) and any(isinstance(ref, dict) and ref.get("id") == row.id for ref in refs)
