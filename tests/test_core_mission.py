from copy import deepcopy
from dataclasses import replace
import json

import pytest

from ced_one.core.mission import (
    ANALYSIS_AUTHORITIES, DEFAULT_CONSTRAINTS, STAGES, SUCCESS_CRITERIA,
    MissionStep, MissionTemplate, build_plan, evaluate_mission, validate_intake,
)
from ced_one.mission_control.execution import MissionExecutionPlan
from ced_one.mission_control.tasks import MissionTaskGraph, TaskLifecycleState as State


@pytest.fixture
def template():
    return MissionTemplate(
        template_id="generic_analysis", version="1", division="example",
        supported_symbols=("EXAMPLE",),
        steps=tuple(MissionStep(stage, f"Perform {stage}", f"{stage}_specialist", f"example.{stage}")
                    for stage in STAGES),
    )


@pytest.fixture
def intake():
    return {
        "user_goal": "Explain the supplied evidence at the requested boundary",
        "context": {"reference_ids": ["historical-only"], "notes": "not execution permission"},
        "symbol": "EXAMPLE", "evaluation_time": "2025-01-07T09:00:00+01:00",
        "data_source": {"id": "snapshot-a", "sha256": "AB" * 32},
        "constraints": list(DEFAULT_CONSTRAINTS), "desired_output": "EXPLAINED_ANALYSIS",
        "success_criteria": list(SUCCESS_CRITERIA),
        "allowed_authorities": dict(ANALYSIS_AUTHORITIES),
    }


def prepared(intake, template):
    normalized = validate_intake(intake, template=template)["intake"]
    plan, graph = build_plan(normalized, template=template, mission_id="mission-example")
    return normalized, plan, graph


def complete_graph(graph):
    for task_id in graph.tasks:
        for state in (State.READY, State.ASSIGNED, State.IN_PROGRESS):
            graph.transition_task(task_id, state)
        graph.mark_task_result(task_id, result_payload={"verified": True})


def test_normalized_intake_preserves_goal_context_and_explicit_authorities(intake, template):
    original = deepcopy(intake)
    checked = validate_intake(json.dumps(intake), template=template)
    assert checked["status"] == "READY"
    normalized = checked["intake"]
    assert normalized["evaluation_time"] == "2025-01-07T08:00:00Z"
    assert normalized["data_source"]["sha256"] == "ab" * 32
    assert normalized["user_goal"] == intake["user_goal"]
    assert normalized["context"] == intake["context"]
    assert normalized["allowed_authorities"] == ANALYSIS_AUTHORITIES
    assert intake == original


def test_missing_material_requests_clarification_without_defaults(intake, template):
    del intake["evaluation_time"]
    del intake["data_source"]["sha256"]
    del intake["allowed_authorities"]["trade"]
    checked = validate_intake(intake, template=template)
    assert checked == {
        "status": "NEEDS_CLARIFICATION", "intake": None, "errors": [],
        "missing_fields": ["allowed_authorities.trade", "data_source.sha256", "evaluation_time"],
    }
    with pytest.raises(ValueError, match="not ready"):
        build_plan(intake, template=template)


@pytest.mark.parametrize("key,value", [
    ("execution", True), ("trade", True), ("broker_orders", True),
    ("risk_override", True), ("analysis", False), ("trade", 0), ("analysis", 1),
])
def test_authority_escalation_and_nonboolean_flags_are_rejected(intake, template, key, value):
    intake["allowed_authorities"][key] = value
    result = validate_intake(intake, template=template)
    assert result["status"] == "REJECTED"
    assert result["intake"] is None


@pytest.mark.parametrize("field,value", [
    ("evaluation_time", "2025-01-07T09:00:00"),
    ("symbol", "UNREGISTERED"),
    ("success_criteria", ["make money"]),
    ("constraints", ["ANALYSIS_ONLY", "permit_orders"]),
    ("desired_output", "EXECUTE_TRADE"),
    ("context", "not an object"),
])
def test_malformed_or_unsupported_requests_fail_closed(intake, template, field, value):
    intake[field] = value
    assert validate_intake(intake, template=template)["status"] == "REJECTED"


def test_extra_fields_are_not_silently_ignored_even_with_missing_material(intake, template):
    intake["capability"] = "unregistered.execute"
    del intake["evaluation_time"]
    result = validate_intake(intake, template=template)
    assert result["status"] == "REJECTED"
    assert result["missing_fields"] == ["evaluation_time"]
    assert any("Unexpected" in error for error in result["errors"])
    intake.pop("capability")
    intake["allowed_authorities"]["financial_authority"] = False
    assert validate_intake(intake, template=template)["status"] == "REJECTED"


def test_json_limits_duplicates_and_nonfinite_values_are_rejected(intake, template):
    assert validate_intake('{"user_goal":"a","user_goal":"b"}', template=template)["status"] == "REJECTED"
    intake["context"] = {"value": float("nan")}
    assert validate_intake(intake, template=template)["status"] == "REJECTED"
    intake["context"] = {"value": "x" * 70_000}
    assert validate_intake(intake, template=template)["status"] == "REJECTED"
    intake["context"] = {"a": {"b": {"c": {"d": {"e": {"f": {"g": {"h": {"i": 1}}}}}}}}}
    assert validate_intake(intake, template=template)["status"] == "REJECTED"


def test_native_plan_has_deterministic_identity_and_per_submission_mission_id(intake, template):
    normalized, first, graph = prepared(intake, template)
    second, _ = build_plan(dict(reversed(list(normalized.items()))), template=template, mission_id="second")
    assert isinstance(first, MissionExecutionPlan)
    assert isinstance(graph, MissionTaskGraph)
    assert first.plan_id == second.plan_id
    assert first.request_id != second.request_id
    assert [step.name for step in first.steps] == list(STAGES)
    assert first.approved is False
    assert [task.capability_name for task in graph.tasks.values()] == [step.capability for step in template.steps]
    assert all(task.permission_scope == "read_only" and not task.retryable for task in graph.tasks.values())
    assert all(task.task_state == State.PENDING for task in graph.tasks.values())
    with pytest.raises(ValueError, match="dependencies"):
        graph.transition_task(list(graph.tasks)[1], State.READY)


def test_plan_identity_changes_with_source_context_or_capability(intake, template):
    original, _ = build_plan(intake, template=template)
    changed = deepcopy(intake)
    changed["data_source"]["sha256"] = "01" * 32
    source_plan, _ = build_plan(changed, template=template)
    changed = deepcopy(intake)
    changed["context"]["reference_ids"].append("another")
    context_plan, _ = build_plan(changed, template=template)
    new_steps = (replace(template.steps[0], capability="example.facts.v2"), *template.steps[1:])
    capability_plan, _ = build_plan(intake, template=replace(template, steps=new_steps))
    assert len({original.plan_id, source_plan.plan_id, context_plan.plan_id, capability_plan.plan_id}) == 4


def test_explicit_true_criteria_never_hide_incomplete_task_graph(intake, template):
    normalized, plan, graph = prepared(intake, template)
    result = evaluate_mission(normalized, plan, graph, criterion_results=dict.fromkeys(SUCCESS_CRITERIA, True))
    assert result["status"] == "INCOMPLETE"
    assert result["shortcomings"]
    assert all(item["status"] == "PROPOSED_ONLY" and item["changes_applied"] is False
               for item in result["improvement_proposals"])
    assert result["model_driven"] is False


def test_complete_requires_observed_archiving_and_every_declared_criterion(intake, template):
    normalized, plan, graph = prepared(intake, template)
    complete_graph(graph)
    evidence = dict.fromkeys(SUCCESS_CRITERIA, True)
    evidence.pop("result_archived")
    incomplete = evaluate_mission(normalized, plan, graph, criterion_results=evidence)
    assert incomplete["status"] == "INCOMPLETE"
    assert incomplete["success_criteria"]["result_archived"] == "UNKNOWN"
    evidence["result_archived"] = True
    complete = evaluate_mission(normalized, plan, graph, criterion_results=evidence)
    assert complete["status"] == "COMPLETED"
    assert complete["shortcomings"] == []
    assert complete["improvement_proposals"] == []
    assert complete["changes_applied"] is False
    evidence["decision_verified"] = False
    assert evaluate_mission(normalized, plan, graph, criterion_results=evidence)["status"] == "INCOMPLETE"


def test_failed_native_task_is_failed_mission_with_recorded_shortcoming(intake, template):
    normalized, plan, graph = prepared(intake, template)
    first = next(iter(graph.tasks))
    for state in (State.READY, State.ASSIGNED, State.IN_PROGRESS):
        graph.transition_task(first, state)
    graph.mark_task_result(first, validation_errors=["source hash mismatch"])
    evidence = dict.fromkeys(SUCCESS_CRITERIA, True)
    result = evaluate_mission(normalized, plan, graph, criterion_results=evidence)
    assert result["status"] == "FAILED"
    assert result["outcomes"][0]["failure_reason"] == "source hash mismatch"
    assert all(task.terminally_prevented for task in list(graph.tasks.values())[1:])
    assert result == evaluate_mission(normalized, plan, graph, criterion_results=evidence)


def test_evaluation_rejects_mutated_bindings_and_undeclared_success(intake, template):
    normalized, plan, graph = prepared(intake, template)
    with pytest.raises(ValueError, match="Criterion results"):
        evaluate_mission(normalized, plan, graph, criterion_results={"unregistered": True})
    with pytest.raises(ValueError, match="Criterion results"):
        evaluate_mission(normalized, plan, graph, criterion_results={"decision_verified": 1})
    normalized["user_goal"] = "A different goal"
    with pytest.raises(ValueError, match="binding mismatch"):
        evaluate_mission(normalized, plan, graph, criterion_results={})


def test_templates_cannot_skip_verification_or_silently_add_stages(template):
    with pytest.raises(ValueError, match="in order"):
        replace(template, steps=template.steps[:-1])
