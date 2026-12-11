"""Appraisals: no action is recorded without a place in the history. The action names are read from the code (every
call to the events recorder in ``app/appraisals``), so a new action fails here until it is classified on the server and
listed, with its class, in the shared cases group ``historyActions``; the browser's tests then require a sentence for
every listed action the history can show.
"""
import ast
import json
from pathlib import Path

from app.appraisals.events import history

APPRAISALS = Path(history.__file__).resolve().parents[1]
CASES = json.loads(Path(__file__).with_name("appraisal_rule_cases.json").read_text(encoding="utf-8"))
RECORDERS = ("record", "_record")


def _called_name(call):
    func = call.func
    return func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else None


def _strings(node):
    return {each.value for each in ast.walk(node) if isinstance(each, ast.Constant) and isinstance(each.value, str)}


def _parameters(function):
    arguments = function.args
    return {arg.arg for arg in arguments.posonlyargs + arguments.args + arguments.kwonlyargs}


def _action_names(path):
    """The action names one file records: string literals in a recorder call's first argument, or in the assignments
    to the variable passed there. A variable that is the enclosing function's own parameter is a pass-through recorder
    (its callers are read instead); any other first argument the scan cannot resolve fails the test."""
    names, unresolved = set(), []
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for function in [node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]:
        for call in [node for node in ast.walk(function) if isinstance(node, ast.Call)]:
            if _called_name(call) not in RECORDERS or not call.args:
                continue
            first = call.args[0]
            if isinstance(first, ast.Name):
                if first.id in _parameters(function):
                    continue
                assigned = [node.value for node in ast.walk(function) if isinstance(node, ast.Assign)
                            and any(isinstance(target, ast.Name) and target.id == first.id for target in node.targets)]
                found = set().union(*map(_strings, assigned)) if assigned else set()
            else:
                found = _strings(first)
            if found:
                names |= found
            else:
                unresolved.append(f"{path.relative_to(APPRAISALS)}:{call.lineno}")
    return names, unresolved


def recorded_actions():
    names, unresolved = set(), []
    for path in sorted(APPRAISALS.rglob("*.py")):
        found, missed = _action_names(path)
        names |= found
        unresolved += missed
    assert not unresolved, f"cannot tell which action these calls record: {unresolved}"
    return names


def test_the_scan_finds_actions_from_every_kind_of_recorder_call():
    names = recorded_actions()
    # a literal, a literal through a module-local wrapper, a conditional and a variable chosen in the function
    assert {"form_sent", "offshore_link_opened", "template_shared", "template_unshared", "grant_changed"} <= names


def test_every_recorded_action_is_classified_for_the_history():
    missing = sorted(recorded_actions() - set(history.ACTION_CLASSES))
    assert not missing, f"classify these in app/appraisals/events/history.py ACTION_CLASSES: {missing}"


def test_the_shared_history_actions_list_every_recorded_action_with_its_class():
    shared = {case["input"]["action"]: case["expected"] for case in CASES["historyActions"]}
    assert set(shared) == recorded_actions(), "historyActions in the shared cases must list exactly the recorded actions"
    assert shared == {action: history.ACTION_CLASSES[action] for action in shared}


def test_every_action_the_history_shows_lists_the_detail_keys_each_viewer_receives():
    shown = {action for action, kind in history.ACTION_CLASSES.items() if kind not in (history.AUDIT, history.OUTSIDE)}
    missing_full = sorted(action for action in shown if history.FULL not in history.DETAIL_KEYS.get(action, {}))
    missing_lead = sorted(action for action in shown if history.shown_to(history.LEAD, action)
                          and history.LEAD not in history.DETAIL_KEYS[action])
    assert not missing_full and not missing_lead, \
        f"list the detail keys in app/appraisals/events/history.py DETAIL_KEYS: full {missing_full}, lead {missing_lead}"
    # Admin and offshore entries never reach a lead, so they carry no lead list.
    assert not [action for action, keys in history.DETAIL_KEYS.items()
                if history.LEAD in keys and not history.shown_to(history.LEAD, action)]
