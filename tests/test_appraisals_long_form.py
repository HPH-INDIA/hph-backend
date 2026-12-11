"""Appraisals: a long form reads in a fixed number of queries. The form read, the employee's read of their appraisal and
the manager's read of the same appraisal take as many queries for a hundred questions as for ten, so a long form opens
as fast as a short one. Run with -s to print how long each read took (nothing here asserts a time)."""
import time

import pytest
from sqlalchemy import event as sa_event

from app.appraisals.assignments.models import AppraisalAssignment
from app.extensions import db
from tests.test_appraisals_assign_send import create_form, login, send, world  # noqa: F401  (world is a fixture)
from tests.test_appraisals_review import clock, q, url  # noqa: F401  (clock is a fixture)

ROWS = [{"key": "r_1", "label": "Accuracy"}, {"key": "r_2", "label": "Speed"}, {"key": "r_3", "label": "Teamwork"}]
OPTIONS = [{"key": "o_1", "label": "Often"}, {"key": "o_2", "label": "Sometimes"}]
# One of each answerable kind in turn, with an answer of the right shape and a manager rating for each.
KINDS = [
    ("short", {}, "A short answer"),
    ("long", {}, "A longer answer about the quarter."),
    ("rating", {"scale": 5}, {"value": 4}),
    ("grid", {"rows": ROWS, "scale": 5}, {"r_1": 4, "r_2": 3, "r_3": 5}),
    ("single", {"options": OPTIONS}, {"key": "o_1"}),
    ("yesno", {}, {"value": "yes"}),
    ("number", {}, 12),
]


def long_form(count, sections=5):
    """`count` employee questions spread over `sections` sections, with their answers and the manager's ratings."""
    questions, answers, ratings = [], {}, {}
    for index in range(count):
        kind, settings, answer = KINDS[index % len(KINDS)]
        key = f"q_{index}"
        questions.append(q(key, kind, f"Question {index + 1}", 1, settings))
        answers[key] = answer
        if kind == "grid":
            ratings.update({f"{key}:{row['key']}": 3 for row in ROWS})
        else:
            ratings[key] = 3
    per = -(-count // sections)
    return [questions[start:start + per] for start in range(0, count, per)], answers, ratings


def build(app, world, count):
    """A sent form of `count` questions that coder_a has answered and submitted and the manager has half reviewed."""
    manager = login(app, world, "manager")
    form = create_form(manager, world["project"])
    blocks, answers, ratings = long_form(count)
    sections = [{"key": form["sections"][0]["key"] if number == 0 else f"s_{number}", "title": f"Part {number + 1}", "questions": block}
                for number, block in enumerate(blocks)]
    status, body = manager._write("put", f"/api/appraisals/forms/{form['id']}",
                                  {"title": f"Long review ({count})", "description": None, "sections": sections})
    assert status == 200, body
    coder = world["users"]["coder_a"]
    assert send(manager, form, [coder])[0] == 200
    assignment_id = AppraisalAssignment.query.filter_by(form_id=form["id"], employee_id=coder.id).one().id
    employee = login(app, world, "coder_a")
    status, body = employee.patch(url(assignment_id, "/answers"), {"answers": answers})
    assert status == 200, body
    assert employee.post(url(assignment_id, "/submit"), {})[0] == 200
    half = dict(list(ratings.items())[: len(ratings) // 2])
    assert manager.patch(url(assignment_id, "/review"), {"ratings": half, "comments": {"q_0": "Clear and specific."}})[0] == 200
    return {"form": form["id"], "assignment": assignment_id, "manager": manager, "employee": employee}


def measured(client, path):
    """(queries, seconds, body) for one read."""
    statements = []
    listener = lambda *args: statements.append(args[2])  # noqa: E731
    sa_event.listen(db.engine, "before_cursor_execute", listener)
    started = time.perf_counter()
    try:
        status, body = client.get(path)
    finally:
        elapsed = time.perf_counter() - started
        sa_event.remove(db.engine, "before_cursor_execute", listener)
    assert status == 200, body
    return len(statements), elapsed, body["data"]


def reads(scene):
    return {
        "form (builder)": measured(scene["manager"], f"/api/appraisals/forms/{scene['form']}"),
        "assignment (employee)": measured(scene["employee"], url(scene["assignment"])),
        "assignment (manager)": measured(scene["manager"], url(scene["assignment"])),
    }


@pytest.mark.usefixtures("clock")
def test_a_hundred_question_form_reads_in_as_many_queries_as_a_ten_question_one(app, world):
    small = reads(build(app, world, 10))
    large = reads(build(app, world, 100))
    for name, (queries, seconds, data) in large.items():
        print(f"\n{name}: 100 questions in {queries} queries, {seconds * 1000:.0f} ms "
              f"(10 questions: {small[name][0]} queries, {small[name][1] * 1000:.0f} ms)")
    shown = sum(len(section["questions"]) for section in large["form (builder)"][2]["sections"])
    assert shown == 100
    assert len(large["assignment (employee)"][2]["answers"]) == 100
    assert len(large["assignment (manager)"][2]["review"]["ratings"]) > 50
    assert {name: queries for name, (queries, _, _) in large.items()} == {name: queries for name, (queries, _, _) in small.items()}
