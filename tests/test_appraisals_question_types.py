"""Appraisals: every question type with its settings - what the draft save accepts, stores and refuses."""
import pytest

from tests.test_appraisals_forms import create_form, form_url, login, question, save, world  # noqa: F401  (world is a fixture)


def options(*labels, other=False):
    items = [{"key": f"o_{index}", "label": label} for index, label in enumerate(labels, start=1)]
    if other:
        items.append({"key": "o_other", "label": "Other", "other": True})
    return items


# One question of each type with every setting it takes filled in.
FULL_SETTINGS = {
    "short": {"maxLength": 200},
    "long": {"minLength": 50, "maxLength": 2000},
    "single": {"options": options("Coding", "Auditing", other=True)},
    "multi": {"options": options("ICD", "CPT", "HCPCS"), "minPicks": 2, "maxPicks": 3},
    "dropdown": {"options": options("Day shift", "Night shift")},
    "rating": {"scale": 5, "anchors": {"1": "Misses most targets", "5": "Sets the standard"}, "allowComment": True},
    "grid": {"rows": [{"key": "r_1", "label": "Accuracy"}, {"key": "r_2", "label": "Speed"}], "scale": 3,
             "anchors": {"1": "Below", "2": "At", "3": "Above"}},
    "yesno": {"commentOnNo": True},
    "number": {"unit": "charts / day", "min": 0, "max": 400, "decimals": 1},
    "date": {"earliest": "2026-10-01", "latest": "2026-12-31"},
    "file": {"kinds": ["pdf", "image", "excel"], "maxFiles": 3},
    "goal": {},
}


def save_questions(client, form, *questions):
    return save(client, form, {"title": "Coder quarterly review", "description": None,
                               "sections": [{"key": form["sections"][0]["key"], "title": "One", "questions": list(questions)}]})


def settings_errors(body, index=0):
    return body["data"]["errors"]["sections"]["0"]["questions"][str(index)]["settings"]


@pytest.fixture
def draft(app, world):  # noqa: F811
    client = login(app, world, "manager")
    return client, create_form(client, world["coding"])


def test_every_question_type_saves_and_reloads_with_its_settings(draft):
    client, form = draft
    questions = [question(f"q_{type_}", f"A {type_} question", type_, settings=settings, weight=index)
                 for index, (type_, settings) in enumerate(FULL_SETTINGS.items())]
    status, body = save_questions(client, form, *questions)
    assert status == 200, body
    saved = client.get(form_url(form))[1]["data"]["sections"][0]["questions"]
    assert saved == questions


def test_settings_that_are_left_out_are_optional(draft):
    client, form = draft
    minimal = {"short": {}, "long": {}, "single": {"options": options("A", "B")}, "multi": {"options": options("A", "B")},
               "dropdown": {"options": options("A", "B")}, "rating": {"scale": 10}, "grid": {"rows": [{"key": "r_1", "label": "Row"}], "scale": 5},
               "yesno": {}, "number": {}, "date": {}, "file": {"kinds": ["pdf"], "maxFiles": 1}, "goal": {}}
    status, body = save_questions(client, form, *[question(f"q_{t}", "Q", t, settings=s) for t, s in minimal.items()])
    assert status == 200, body


def test_an_unknown_type_is_refused_at_its_field(draft):
    client, form = draft
    status, body = save_questions(client, form, question("q_1", "Q", "slider"))
    assert status == 422, body
    assert "type" in body["data"]["errors"]["sections"]["0"]["questions"]["0"]


@pytest.mark.parametrize("type_,settings,field", [
    # every type refuses a setting it does not have
    ("short", {"options": []}, "options"),
    ("goal", {"scale": 5}, "scale"),
    ("yesno", {"commentOnNo": "sometimes"}, "commentOnNo"),
    # text lengths
    ("short", {"maxLength": 0}, "maxLength"),
    ("short", {"minLength": 5}, "minLength"),
    ("long", {"minLength": -1}, "minLength"),
    ("long", {"minLength": 300, "maxLength": 200}, "minLength"),
    # choices
    ("single", {}, "options"),
    ("single", {"options": options("Only one")}, "options"),
    ("single", {"options": [{"key": "o_1", "label": "A"}, {"key": "o_1", "label": "B"}]}, "options"),
    ("single", {"options": [{"key": "o_1", "label": "A"}, {"key": "o_2", "label": " "}]}, "options"),
    ("single", {"options": options("A", "B", other=True) + [{"key": "o_x", "label": "Other", "other": True}]}, "options"),
    ("dropdown", {"options": options("A", "B", other=True)}, "options"),
    ("multi", {"options": options("A", "B"), "minPicks": 3}, "minPicks"),
    ("multi", {"options": options("A", "B"), "minPicks": 0}, "minPicks"),
    ("multi", {"options": options("A", "B", "C"), "minPicks": 2, "maxPicks": 1}, "maxPicks"),
    # ratings
    ("rating", {}, "scale"),
    ("rating", {"scale": 4}, "scale"),
    ("rating", {"scale": 3, "anchors": {"4": "Too high"}}, "anchors"),
    ("rating", {"scale": 10, "anchors": {"1": "Low"}}, "anchors"),
    ("grid", {"scale": 5}, "rows"),
    ("grid", {"scale": 5, "rows": [{"key": "r_1", "label": "A"}, {"key": "r_1", "label": "B"}]}, "rows"),
    # number and date
    ("number", {"min": 10, "max": 5}, "max"),
    ("number", {"decimals": 7}, "decimals"),
    ("date", {"earliest": "not a date"}, "earliest"),
    ("date", {"earliest": "2026-12-31", "latest": "2026-01-01"}, "latest"),
    # files
    ("file", {"kinds": [], "maxFiles": 1}, "kinds"),
    ("file", {"kinds": ["exe"], "maxFiles": 1}, "kinds"),
    ("file", {"kinds": ["pdf"], "maxFiles": 0}, "maxFiles"),
])
def test_malformed_settings_come_back_as_field_errors(draft, type_, settings, field):
    client, form = draft
    status, body = save_questions(client, form, question("q_ok", "Fine"), question("q_1", "Q", type_, settings=settings))
    assert status == 422, body
    assert field in settings_errors(body, 1), settings_errors(body, 1)
    assert "0" not in body["data"]["errors"]["sections"]["0"]["questions"]


def test_a_weight_is_never_negative(draft):
    client, form = draft
    status, body = save_questions(client, form, question("q_1", "Q", weight=-1))
    assert status == 422, body
    assert "weight" in body["data"]["errors"]["sections"]["0"]["questions"]["0"]
    assert save_questions(client, form, question("q_1", "Q", weight=0))[0] == 200


def test_renaming_an_option_or_row_keeps_its_key(draft):
    client, form = draft
    grid = question("q_g", "Rate each skill", "grid", settings=FULL_SETTINGS["grid"])
    single = question("q_s", "Main work", "single", settings=FULL_SETTINGS["single"])
    assert save_questions(client, form, grid, single)[0] == 200
    renamed_grid = {**grid, "settings": {**grid["settings"], "rows": [{"key": "r_1", "label": "Coding accuracy"}, {"key": "r_2", "label": "Speed"}]}}
    renamed_single = {**single, "settings": {"options": [{"key": "o_1", "label": "Inpatient coding"}, *single["settings"]["options"][1:]]}}
    assert save_questions(client, form, renamed_grid, renamed_single)[0] == 200
    saved = client.get(form_url(form))[1]["data"]["sections"][0]["questions"]
    assert saved[0]["settings"]["rows"][0] == {"key": "r_1", "label": "Coding accuracy"}
    assert saved[1]["settings"]["options"][0] == {"key": "o_1", "label": "Inpatient coding"}
