"""Bounded, deterministic goal intake and planning for registered divisions.

This module does not dispatch work, grant permission, interpret arbitrary prose,
or call a model. Divisions supply an explicit template; Mission Control remains
the owner of execution, verification and durable storage. Evaluation records
proposed improvements, never applies them.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import re
from typing import Any
from uuid import uuid4

from ced_one.mission_control.execution import ExecutionPlanStep, MissionExecutionPlan
from ced_one.mission_control.tasks import MissionTaskGraph


INTAKE_CONTRACT = "ced_one.core.mission_intake.v1"
PLANNER_RULE = "bounded_deterministic_template_v1"
STAGES = ("facts", "interpret", "select", "assess", "verify", "report")
ANALYSIS_AUTHORITIES = {
    "analysis": True,
    "execution": False,
    "trade": False,
    "broker_orders": False,
    "risk_override": False,
}
DEFAULT_CONSTRAINTS = (
    "ANALYSIS_ONLY", "NO_BROKER_ORDERS", "NO_STRATEGY_CHANGES",
)
SUCCESS_CRITERIA = (
    "causal_evidence_bound", "interpretation_verified", "selection_verified",
    "decision_verified", "result_archived",
)
_FIELDS = {
    "user_goal", "context", "symbol", "evaluation_time", "data_source",
    "constraints", "desired_output", "success_criteria", "allowed_authorities",
}
_MAX_JSON_BYTES = 65_536


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _text(value: Any, limit: int = 256) -> bool:
    return type(value) is str and bool(value.strip()) and len(value) <= limit


def _json_value(value: Any, depth: int = 0) -> None:
    if depth > 8:
        raise ValueError("JSON nesting exceeds eight levels")
    if value is None or type(value) in {str, bool, int}:
        return
    if type(value) is float and math.isfinite(value):
        return
    if type(value) is list:
        for item in value:
            _json_value(item, depth + 1)
        return
    if type(value) is dict and all(type(key) is str for key in value):
        for item in value.values():
            _json_value(item, depth + 1)
        return
    raise ValueError("Only finite JSON values with string object keys are accepted")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


@dataclass(frozen=True)
class MissionStep:
    name: str
    description: str
    specialist: str
    capability: str

    def as_dict(self) -> dict[str, str]:
        return {
            "name": self.name, "description": self.description,
            "specialist": self.specialist, "capability": self.capability,
            "implementation_kind": "DETERMINISTIC_SOFTWARE",
        }


@dataclass(frozen=True)
class MissionTemplate:
    """A trusted division's finite template, not user-supplied routing input."""

    template_id: str
    version: str
    division: str
    supported_symbols: tuple[str, ...]
    steps: tuple[MissionStep, ...]
    supported_success_criteria: tuple[str, ...] = SUCCESS_CRITERIA
    supported_constraints: tuple[str, ...] = DEFAULT_CONSTRAINTS
    desired_outputs: tuple[str, ...] = ("EXPLAINED_ANALYSIS",)
    stage_groups: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not all(_text(value) for value in (self.template_id, self.version, self.division)):
            raise ValueError("Template identity must contain nonempty strings")
        if type(self.steps) is not tuple or any(type(step) is not MissionStep for step in self.steps):
            raise ValueError("Template steps must be a tuple of MissionStep values")
        if (type(self.stage_groups) is not tuple or len(self.stage_groups) > 2 or
                any(type(name) is not str or re.fullmatch(r"[a-z][a-z0-9_]{0,31}", name) is None
                    for name in self.stage_groups) or len(set(self.stage_groups)) != len(self.stage_groups)):
            raise ValueError("A template may declare at most two explicit, unique stage groups")
        expected = (tuple(f"{group}.{stage}" for group in self.stage_groups for stage in STAGES) + ("report",)
                    if self.stage_groups else STAGES)
        if tuple(step.name for step in self.steps) != expected:
            raise ValueError("Template must declare facts, interpret, select, assess, verify, report in order")
        for step in self.steps:
            if not all(_text(value, 2048) for value in (step.description, step.specialist, step.capability)):
                raise ValueError("Every template step requires a description, specialist and capability")
        for values in (self.supported_symbols, self.supported_success_criteria,
                       self.supported_constraints, self.desired_outputs):
            if (type(values) is not tuple or not values
                    or not all(_text(value) for value in values)
                    or len(set(values)) != len(values)):
                raise ValueError("Template choices must be finite, nonempty, unique string tuples")
        if "ANALYSIS_ONLY" not in self.supported_constraints:
            raise ValueError("The template must support the ANALYSIS_ONLY constraint")

    def as_dict(self) -> dict[str, Any]:
        return {
            **({"stage_groups": list(self.stage_groups)} if self.stage_groups else {}),
            "template_id": self.template_id, "version": self.version,
            "division": self.division,
            "supported_symbols": list(self.supported_symbols),
            "steps": [step.as_dict() for step in self.steps],
            "supported_success_criteria": list(self.supported_success_criteria),
            "supported_constraints": list(self.supported_constraints),
            "desired_outputs": list(self.desired_outputs),
            "allowed_authorities": dict(ANALYSIS_AUTHORITIES),
            "planner_rule": PLANNER_RULE,
        }


def validate_intake(payload: Any, *, template: MissionTemplate) -> dict[str, Any]:
    """Validate a strict JSON intake; never infer missing material or permissions.

    ``context`` is bounded evidence annotation only. It cannot select capabilities,
    change the template, alter policy, or grant authority. ``user_goal`` is retained
    verbatim; accepting a template does not claim general language understanding.
    """
    missing: list[str] = []
    errors: list[str] = []
    normalized: dict[str, Any] | None = None
    try:
        if type(payload) is str:
            if len(payload.encode("utf-8")) > _MAX_JSON_BYTES:
                raise ValueError("Intake exceeds 64 KiB")
            payload = json.loads(payload, object_pairs_hook=_unique_object)
        _json_value(payload)
        encoded = _canonical(payload)
        if len(encoded.encode("utf-8")) > _MAX_JSON_BYTES:
            raise ValueError("Intake exceeds 64 KiB")
        if type(payload) is not dict:
            raise ValueError("Intake must be a JSON object")
        normalized = json.loads(encoded)
    except (TypeError, ValueError, OverflowError, RecursionError) as exc:
        return {"status": "REJECTED", "missing_fields": [], "errors": [str(exc)], "intake": None}

    missing.extend(sorted(_FIELDS - payload.keys()))
    extras = sorted(payload.keys() - _FIELDS)
    if extras:
        errors.append("Unexpected intake fields: " + ", ".join(extras))

    for key, limit in (("user_goal", 4096), ("symbol", 32), ("desired_output", 128)):
        if key in payload and not _text(payload[key], limit):
            errors.append(f"{key} must be a nonempty string of at most {limit} characters")
    if "symbol" in payload and payload["symbol"] not in template.supported_symbols:
        errors.append("symbol is unsupported by this template")
    if "desired_output" in payload and payload["desired_output"] not in template.desired_outputs:
        errors.append("desired_output is unsupported by this template")
    if "context" in payload and type(payload["context"]) is not dict:
        errors.append("context must be a JSON object")

    if "evaluation_time" in payload:
        value = payload["evaluation_time"]
        try:
            if not _text(value, 64) or "T" not in value:
                raise ValueError("ISO timestamp required")
            instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if instant.utcoffset() is None:
                raise ValueError("Timezone required")
            normalized["evaluation_time"] = instant.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        except (ValueError, OverflowError):
            errors.append("evaluation_time must be an explicit timezone-aware ISO timestamp")

    if "data_source" in payload:
        source = payload["data_source"]
        if type(source) is not dict:
            errors.append("data_source must be an object containing id and sha256")
        else:
            missing.extend(f"data_source.{key}" for key in sorted({"id", "sha256"} - source.keys()))
            if source.keys() - {"id", "sha256"}:
                errors.append("Unexpected data_source fields")
            if "id" in source and not _text(source["id"]):
                errors.append("data_source.id must be a nonempty string")
            if "sha256" in source:
                if type(source["sha256"]) is not str or re.fullmatch(r"[0-9a-fA-F]{64}", source["sha256"]) is None:
                    errors.append("data_source.sha256 must be a 64-character SHA256 hexadecimal digest")
                else:
                    normalized["data_source"]["sha256"] = source["sha256"].lower()

    for key, supported in (("constraints", template.supported_constraints),
                           ("success_criteria", template.supported_success_criteria)):
        if key not in payload:
            continue
        values = payload[key]
        if (type(values) is not list or not values
                or not all(_text(value) for value in values)):
            errors.append(f"{key} must be a nonempty list of declared identifiers")
        elif len(set(values)) != len(values) or any(value not in supported for value in values):
            errors.append(f"{key} contains duplicate or unsupported identifiers")
        else:
            normalized[key] = sorted(values)
            if key == "constraints" and "ANALYSIS_ONLY" not in values:
                errors.append("constraints must explicitly contain ANALYSIS_ONLY")

    if "allowed_authorities" in payload:
        authorities = payload["allowed_authorities"]
        if type(authorities) is not dict:
            errors.append("allowed_authorities must be an object")
        else:
            missing.extend(f"allowed_authorities.{key}" for key in sorted(ANALYSIS_AUTHORITIES.keys() - authorities.keys()))
            if authorities.keys() - ANALYSIS_AUTHORITIES.keys():
                errors.append("Unexpected allowed_authorities fields")
            for key, expected in ANALYSIS_AUTHORITIES.items():
                if key in authorities and authorities[key] is not expected:
                    errors.append(f"allowed_authorities.{key} must be exactly {expected}")

    status = "REJECTED" if errors else "NEEDS_CLARIFICATION" if missing else "READY"
    return {
        "status": status, "missing_fields": sorted(missing), "errors": errors,
        "intake": normalized if status == "READY" else None,
    }


def build_plan(
    intake: dict[str, Any], *, template: MissionTemplate, mission_id: str | None = None,
) -> tuple[MissionExecutionPlan, MissionTaskGraph]:
    """Create native planning objects only; registration and policy still govern dispatch."""
    checked = validate_intake(intake, template=template)
    if checked["status"] != "READY":
        raise ValueError("Mission intake is not ready: " + _canonical(checked))
    if mission_id is not None and not _text(mission_id):
        raise ValueError("mission_id must be a nonempty string")
    normalized = checked["intake"]
    identity = {
        "intake_sha256": _digest(normalized),
        "template_sha256": _digest(template.as_dict()),
        "planner_rule": PLANNER_RULE,
    }
    plan = MissionExecutionPlan(
        plan_id="plan_" + _digest(identity), request_id=mission_id or uuid4().hex,
        division=template.division, execution_mode="controlled", provider="local_native",
        approved=False,
        steps=[
            ExecutionPlanStep(
                name=step.name, description=step.description, order=index,
                division=template.division, specialist=step.specialist,
                capability=step.capability, approval_required=False,
                metadata={
                    **identity, "template_id": template.template_id,
                    "template_version": template.version,
                    "implementation_kind": "DETERMINISTIC_SOFTWARE",
                    "execution_authority_granted": False,
                },
            ) for index, step in enumerate(template.steps, 1)
        ],
    )
    graph = MissionTaskGraph.from_execution_plan(
        plan, division_name=template.division, specialist_name=None, capability_name=None,
    )
    for task, step in zip(graph.tasks.values(), plan.steps):
        task.specialist_name = step.specialist
        task.capability_name = step.capability
        task.permission_scope = "read_only"
        task.retryable = False
        task.max_retries = 0
    return plan, graph


def evaluate_mission(
    intake: dict[str, Any], plan: MissionExecutionPlan, graph: MissionTaskGraph, *,
    criterion_results: dict[str, bool | None], shortcomings: tuple[str, ...] = (),
    template: MissionTemplate | None = None,
) -> dict[str, Any]:
    """Record observed outcomes; missing verification/archive evidence stays incomplete.

    The orchestrator must derive criterion evidence from validated execution and
    successful persistence, not from the user's assertions. No criterion defaults
    to True, and failed/incomplete task graphs can never be reported completed.
    """
    criteria = intake.get("success_criteria")
    if (type(criteria) is not list or not criteria or not all(_text(item) for item in criteria)
            or len(set(criteria)) != len(criteria)):
        raise ValueError("Evaluation requires normalized declared success criteria")
    authorities = intake.get("allowed_authorities")
    if (type(authorities) is not dict or authorities.keys() != ANALYSIS_AUTHORITIES.keys()
            or any(authorities[key] is not expected for key, expected in ANALYSIS_AUTHORITIES.items())):
        raise ValueError("Evaluation authority boundary mismatch")
    if (type(criterion_results) is not dict or criterion_results.keys() - set(criteria)
            or any(value is not None and type(value) is not bool for value in criterion_results.values())):
        raise ValueError("Criterion results must use only declared criteria and exact booleans or null")
    if (type(shortcomings) not in {tuple, list} or len(shortcomings) > 32
            or not all(_text(item, 2048) for item in shortcomings)):
        raise ValueError("Shortcomings must contain at most 32 bounded descriptions")
    expected_stages = tuple(step.name for step in template.steps) if template is not None else STAGES
    if (graph.mission_id != plan.request_id or graph.plan_id != plan.plan_id
            or len(graph.tasks) != len(expected_stages) or tuple(step.name for step in plan.steps) != expected_stages):
        raise ValueError("Evaluation plan/task graph binding mismatch")
    identity = {
        key: plan.steps[0].metadata.get(key)
        for key in ("intake_sha256", "template_sha256", "planner_rule")
    }
    if identity["planner_rule"] != PLANNER_RULE or plan.plan_id != "plan_" + _digest(identity):
        raise ValueError("Evaluation deterministic plan identity mismatch")
    if template is not None and identity["template_sha256"] != _digest(template.as_dict()):
        raise ValueError("Evaluation template binding mismatch")
    for index, (task_id, task) in enumerate(graph.tasks.items()):
        step = plan.steps[index]
        expected_dependencies = [] if index == 0 else [list(graph.tasks)[index - 1]]
        if (task_id != f"task_{plan.request_id}_{index + 1}"
                or task.mission_id != plan.request_id or task.plan_id != plan.plan_id
                or task.task_name != step.name or task.capability_name != step.capability
                or task.specialist_name != step.specialist or task.division_name != step.division
                or task.dependencies != expected_dependencies
                or any(step.metadata.get(key) != value for key, value in identity.items())
                or step.metadata.get("intake_sha256") != _digest(intake)):
            raise ValueError("Evaluation task, dependency or intake binding mismatch")
    task_state = graph.resolve_mission_state().value
    states = {
        key: "SATISFIED" if criterion_results.get(key) is True else
        "UNSATISFIED" if criterion_results.get(key) is False else "UNKNOWN"
        for key in criteria
    }
    complete = task_state == "completed" and all(value == "SATISFIED" for value in states.values())
    status = "COMPLETED" if complete else (
        task_state.upper() if task_state in {"failed", "rejected", "cancelled"} else "INCOMPLETE"
    )
    gaps = list(dict.fromkeys(shortcomings))
    if task_state != "completed":
        gaps.append(f"Task graph is {task_state}; not all planned work completed")
    gaps.extend(f"Success criterion {key}: {state}" for key, state in states.items() if state != "SATISFIED")
    return {
        "contract": "ced_one.core.mission_evaluation.v1",
        "mission_id": plan.request_id, "plan_id": plan.plan_id,
        "status": status, "task_state": task_state, "success_criteria": states,
        "outcomes": [
            {"task_id": task.task_id, "stage": task.task_name,
             "state": task.task_state.value, "failure_reason": task.failure_reason}
            for task in graph.tasks.values()
        ],
        "shortcomings": gaps,
        "improvement_proposals": [
            {"proposal_id": _digest({"plan_id": plan.plan_id, "shortcoming": gap}),
             "evidence": gap, "action": "Review the recorded evidence before proposing a separately authorized change",
             "status": "PROPOSED_ONLY", "changes_applied": False}
            for gap in gaps
        ],
        "allowed_authorities": dict(ANALYSIS_AUTHORITIES),
        "changes_applied": False, "model_driven": False,
    }
