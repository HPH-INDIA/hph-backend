"""Appraisals: the shared worked cases (period dates and labels, deadlines, days left, answered rules, rating items,
suggested score, overall reason, gap flags and finalise checks) against the server's rules.

The same file is read by the browser's tests, so the two sides cannot drift apart.
"""
import datetime as dt
import json
from pathlib import Path

import pytest

from app.appraisals import rules

CASES_PATH = Path(__file__).with_name("appraisal_rule_cases.json")
# The frontend repo's copy, when both repos are checked out side by side.
FRONTEND_COPY = Path(__file__).resolve().parents[2] / "hph" / "src" / "features" / "appraisals" / "ruleCases.json"
CASES = json.loads(CASES_PATH.read_text(encoding="utf-8"))
KNOWN_GROUPS = ("periodDates", "periodLabel", "deadline", "daysLeft", "answered", "mandatoryMessage", "ratingItems",
                "suggestedScore", "overallReason", "gap", "finaliseChecks", "leadSendChecks", "visibility")


def cases(group):
    return pytest.mark.parametrize("case", CASES.get(group, []), ids=lambda case: case["name"])


def test_the_file_has_every_group_these_tests_know():
    for group in KNOWN_GROUPS:
        assert CASES.get(group), f"group {group} is missing or empty"


def test_the_frontend_copy_is_identical_when_it_is_beside_this_repo():
    if not FRONTEND_COPY.exists():
        pytest.skip("frontend repo is not checked out beside this one")
    assert FRONTEND_COPY.read_bytes() == CASES_PATH.read_bytes(), "copy tests/appraisal_rule_cases.json over the frontend's ruleCases.json"


@cases("periodDates")
def test_period_dates(case):
    given = case["input"]
    start, end = rules.period_dates(given["type"], given["fyStartMonth"], quarter=given.get("quarter"),
                                    half=given.get("half"), fy_start_year=given.get("fyStartYear"),
                                    start=dt.date.fromisoformat(given["start"]) if given.get("start") else None,
                                    end=dt.date.fromisoformat(given["end"]) if given.get("end") else None)
    assert (start.isoformat(), end.isoformat()) == (case["expected"]["start"], case["expected"]["end"])


@cases("periodLabel")
def test_period_label(case):
    given = case["input"]
    label = rules.period_label(given["type"], dt.date.fromisoformat(given["start"]), dt.date.fromisoformat(given["end"]),
                               given["fyStartMonth"])
    assert label == case["expected"]


@cases("deadline")
def test_deadline(case):
    given = case["input"]
    window = given["window"]
    fixed_end = dt.datetime.fromisoformat(window["fixedEnd"]) if window.get("fixedEnd") else None
    deadline = rules.deadline(dt.datetime.fromisoformat(given["sentAt"]), window["mode"], window.get("days"), fixed_end)
    assert deadline == dt.datetime.fromisoformat(case["expected"])


@cases("daysLeft")
def test_days_left(case):
    given = case["input"]
    days = rules.days_left(dt.datetime.fromisoformat(given["deadline"]), dt.datetime.fromisoformat(given["now"]))
    assert days == case["expected"]["days"]
    assert rules.days_left_label(days) == case["expected"]["label"]


@cases("answered")
def test_answered(case):
    given = case["input"]
    assert rules.answered(given["type"], given["settings"], given["value"]) is case["expected"]


@cases("mandatoryMessage")
def test_mandatory_message(case):
    given = case["input"]
    assert rules.mandatory_message(given["type"], given["settings"]) == case["expected"]


@cases("ratingItems")
def test_rating_items(case):
    assert [item.key for item in rules.rating_items(case["input"]["questions"])] == case["expected"]


@cases("suggestedScore")
def test_suggested_score(case):
    given, expected = case["input"], case["expected"]
    suggestion = rules.suggested_score(rules.rating_items(given["questions"]), given["ratings"])
    if expected["score"] is None:
        assert suggestion is None
        return
    assert suggestion.value == pytest.approx(expected["score"])
    assert (suggestion.shown, suggestion.rounded) == (expected["shown"], expected["rounded"])


@cases("overallReason")
def test_overall_reason(case):
    given = case["input"]
    assert rules.reason_needed(given["final"], given["suggested"]) is case["expected"]


@cases("gap")
def test_gap(case):
    given = case["input"]
    away = rules.gap(given["self"], given["scale"], given["rating"])
    assert {"flagged": away is not None, "away": away} == case["expected"]


@cases("finaliseChecks")
def test_finalise_checks(case):
    given = case["input"]
    checks = rules.finalise_checks(given["questions"], given["answers"], given["review"], given["feedbackCount"], given["status"],
                                   given.get("managerQuestions", []))
    assert checks == case["expected"]


@cases("leadSendChecks")
def test_lead_send_checks(case):
    given = case["input"]
    assert rules.lead_send_checks(given["questions"], given["answers"], given["review"]) == case["expected"]


@cases("visibility")
def test_visibility(case):
    given = case["input"]
    assert rules.visible_keys(given["sections"], given["answers"]) == case["expected"]
