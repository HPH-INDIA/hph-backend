"""Appraisals: the shared worked cases (period dates and labels, deadlines, days left, answered rules) against the server's rules.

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
KNOWN_GROUPS = ("periodDates", "periodLabel", "deadline", "daysLeft", "answered", "mandatoryMessage")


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
