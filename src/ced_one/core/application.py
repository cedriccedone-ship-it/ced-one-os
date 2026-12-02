"""Bounded product missions composed of existing governed Mission Control calls.

The outer graph records orchestration; each child service result is the actual
execution and policy evidence. Continuation always creates a new mission.
"""
from copy import deepcopy
from hashlib import sha256
import json
import sqlite3
from uuid import uuid4

from ced_one.core.mission import validate_intake, build_plan, evaluate_mission
from ced_one.mission_control.service import MissionControlService
from ced_one.mission_control.tasks import TaskLifecycleState as S
from ced_one.mission_control.types import ApprovalState, MissionRequest, MissionResult, RequestStatus


CONTRACT = "ced_one.core.analysis_mission.v1"


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                             allow_nan=False).encode()).hexdigest()


class CoreMissionControlService(MissionControlService):
    """An additive official entrypoint; all capability calls use the base service.

    workflow is host-supplied, deterministic input assembly and a finite template.
    It grants no permission. The inherited service still defaults to deny.
    """

    def __init__(self, *args, workflow, **kwargs):
        super().__init__(*args, **kwargs)
        if workflow is not None and "result_archived" not in workflow.template.supported_success_criteria:
            raise ValueError("A product workflow must declare the result_archived success criterion.")
        self.workflow = workflow

    def handle_mission(self, intake, *, timeframe_histories, previous=None, approved_input_sha256=None):
        if self.workflow is None:
            raise ValueError("WORKFLOW_NOT_CONFIGURED")
        received = deepcopy(intake)
        checked = validate_intake(received, template=self.workflow.template)
        mission_id = "mission_" + uuid4().hex
        request = MissionRequest(
            user_goal=received.get("user_goal", "Unspecified mission") if isinstance(received, dict) else "Invalid mission",
            request_id=mission_id, request_type=CONTRACT,
            business_division=self.workflow.template.division,
            context={"intake": received},
        )
        root = dict(contract=CONTRACT, mission_id=mission_id, intake_check=checked,
                    outcome=checked["status"], execution_kind="DETERMINISTIC_SOFTWARE",
                    model_driven=False, child_missions=[], historical_context=None,
                    authority=dict(trade_decision=False, financial_risk=False, execution=False),
                    execution=False)
        if checked["status"] != "READY":
            return self._finish_product(request, root, RequestStatus.REJECTED,
                                        "Mission intake needs clarification or was rejected.")
        normalized = checked["intake"]
        request.user_goal = normalized["user_goal"]
        request.constraints = normalized["constraints"][:]
        request.context = {"intake": normalized, "requested_evaluation_timestamp": normalized["evaluation_time"]}
        root["intake"] = normalized
        required = set(self.workflow.template.supported_success_criteria)
        if required - set(normalized["success_criteria"]):
            root.update(outcome="REJECTED", errors=["MISSING_REQUIRED_SUCCESS_CRITERIA"],
                        missing_success_criteria=sorted(required - set(normalized["success_criteria"])))
            return self._finish_product(request, root, RequestStatus.REJECTED,
                                        "The bounded workflow requires all declared verification criteria.")
        if self.archive is None:
            root.update(outcome="BLOCKED", errors=["DURABLE_ARCHIVE_REQUIRED"])
            return self._finish_product(request, root, RequestStatus.REJECTED, "A durable archive is required.")
        try:
            if previous is not None:
                root["historical_context"] = self.select_mission_history(previous)
                request.context["historical_context"] = deepcopy(root["historical_context"])
            approval = ({"approved_input_sha256": approved_input_sha256}
                        if self.workflow.template.stage_groups else {})
            raw = self.workflow.prepare_input(deepcopy(normalized), deepcopy(timeframe_histories), **approval)
            if approval:
                root["approved_input_sha256"] = approved_input_sha256
        except Exception as exc:
            root.update(outcome="REJECTED", errors=[f"{type(exc).__name__}: {str(exc)[:400]}"])
            return self._finish_product(request, root, RequestStatus.REJECTED, "Input or historical context binding failed.")
        plan, graph = build_plan(normalized, template=self.workflow.template, mission_id=mission_id)
        outputs = {}
        failure = None
        for step, task in zip(plan.steps, graph.tasks.values()):
            try:
                # Native graph transitions enforce dependencies before any call.
                graph.transition_task(task.task_id, S.READY)
                graph.transition_task(task.task_id, S.ASSIGNED)
                references = ({"references": deepcopy(root["child_missions"])}
                              if self.workflow.template.stage_groups else {})
                payload = self.workflow.input_for(step.name, deepcopy(normalized), deepcopy(raw), deepcopy(outputs), **references)
                input_sha256 = digest(payload)
                child = super().handle_request(
                    normalized["user_goal"], business_division=plan.division,
                    request_type=step.capability, context=payload,
                    constraints=normalized["constraints"],
                    metadata={"parent_mission_id": mission_id, "plan_id": plan.plan_id,
                              "mission_step": step.name, "intake_sha256": digest(normalized)},
                )
                performed = child.metadata.get("execution_performed") is True
                if performed:
                    graph.transition_task(task.task_id, S.IN_PROGRESS)
                reference = dict(step=step.name, mission_id=child.request_id,
                                 capability=step.capability, specialist=step.specialist,
                                 status=child.status.value, success=child.success,
                                 approval_state=child.approval_state.value,
                                 input_sha256=input_sha256, output_sha256=None,
                                 contract=child.metadata.get("capability_contract"),
                                 execution_performed=performed,
                                 archive_status=child.metadata.get("archive", {}).get("status"),
                                 errors=child.errors[:])
                root["child_missions"].append(reference)
                reference["output_sha256"] = digest(child.result_payload)
                if reference["archive_status"] == "stored":
                    reference["record_sha256"] = self.archive.get(child.request_id).record_sha256
                task.metadata["child_mission"] = deepcopy(reference)
                graph.audit_log.record("GOVERNED_CHILD_RESULT", task_id=task.task_id,
                                       mission_id=mission_id, child=reference)
                if child.status is not RequestStatus.COMPLETED or child.success is not True:
                    failure = "CHILD_MISSION_" + child.status.value.upper()
                    if child.status is RequestStatus.CANCELLED:
                        graph.transition_task(task.task_id, S.CANCELLED, reason=failure)
                    elif performed:
                        graph.mark_task_result(task.task_id, validation_errors=[failure, *child.errors])
                    elif child.status is RequestStatus.AWAITING_APPROVAL:
                        pending = child.approval_state if child.approval_state in {
                            ApprovalState.PENDING, ApprovalState.ESCALATED} else ApprovalState.PENDING
                        graph.transition_task(task.task_id, S.BLOCKED, approval_state=pending, reason=failure)
                    else:
                        graph.transition_task(task.task_id, S.REJECTED, reason=failure)
                    graph.propagate_failure(task.task_id, reason=failure)
                    step.status = task.task_state.value
                    break
                if not performed:
                    raise ValueError("COMPLETED_CHILD_WITHOUT_EXECUTION_EVIDENCE")
                if (child.division != plan.division or child.specialist != step.specialist
                        or child.capability != step.capability
                        or not isinstance(reference["contract"], dict)
                        or reference["contract"].get("permission_scope") != "read_only"):
                    raise ValueError("CHILD_PLAN_BINDING_MISMATCH")
                if reference["archive_status"] != "stored":
                    failure = "CHILD_ARCHIVE_FAILED"
                    graph.mark_task_result(task.task_id, validation_errors=[failure])
                    step.status = "failed"
                    break
                validator = getattr(self.workflow, "validate_output", None)
                if validator is not None:
                    validator(step.name, deepcopy(child.result_payload), deepcopy(payload))
                outputs[step.name] = deepcopy(child.result_payload)
                # Do not copy large native evidence into every graph audit event.
                graph.mark_task_result(task.task_id, result_payload={
                    "child_mission_id": child.request_id, "output_sha256": reference["output_sha256"]})
                step.status = "completed"
            except Exception as exc:
                failure = f"{type(exc).__name__}: {str(exc)[:400]}"
                if task.task_state is S.IN_PROGRESS:
                    graph.mark_task_result(task.task_id, validation_errors=[failure])
                elif task.task_state in (S.PENDING, S.READY, S.ASSIGNED, S.BLOCKED):
                    # Input assembly/dispatch rejection is not an executed task.
                    graph.transition_task(task.task_id, S.REJECTED, reason=failure)
                graph.propagate_failure(task.task_id, reason=failure)
                step.status = task.task_state.value
                break
        try:
            criteria = self.workflow.criteria(deepcopy(outputs))
            if (type(criteria) is not dict or set(criteria) - set(normalized["success_criteria"])
                    or any(value is not None and type(value) is not bool for value in criteria.values())):
                raise ValueError("INVALID_WORKFLOW_CRITERIA")
        except Exception as exc:
            failure = failure or f"CRITERIA_EVALUATION_FAILED: {type(exc).__name__}: {str(exc)[:400]}"
            criteria = dict.fromkeys(normalized["success_criteria"])
        # This criterion is a publication condition: a returned success is only
        # possible after _finish_product has atomically stored this exact result.
        criteria["result_archived"] = True
        try:
            evaluation = evaluate_mission(normalized, plan, graph, criterion_results=criteria,
                                          shortcomings=(() if failure is None else (failure,)),
                                          template=self.workflow.template)
        except Exception as exc:
            failure = failure or f"MISSION_EVALUATION_FAILED: {type(exc).__name__}: {str(exc)[:400]}"
            evaluation = dict(contract="ced_one.core.mission_evaluation.v1", status="FAILED",
                              mission_id=mission_id, plan_id=plan.plan_id,
                              task_state=graph.resolve_mission_state().value,
                              success_criteria={key: "UNKNOWN" for key in normalized["success_criteria"]},
                              shortcomings=[failure], improvement_proposals=[],
                              changes_applied=False, model_driven=False)
        root.update(plan=plan.as_dict(), task_graph=graph.as_dict(), evaluation=evaluation,
                    report=outputs.get("report"), outcome=evaluation["status"],
                    evidence_references=deepcopy(root["child_missions"]))
        if failure:
            outcome = evaluation["status"] if evaluation["status"] in {"REJECTED", "CANCELLED"} else "FAILED"
            if root["child_missions"] and root["child_missions"][-1]["status"] == RequestStatus.AWAITING_APPROVAL.value:
                outcome = "AWAITING_APPROVAL"
            root.update(outcome=outcome, errors=[failure])
        status = {
            "COMPLETED": RequestStatus.COMPLETED, "REJECTED": RequestStatus.REJECTED,
            "CANCELLED": RequestStatus.CANCELLED, "AWAITING_APPROVAL": RequestStatus.AWAITING_APPROVAL,
        }.get(root["outcome"], RequestStatus.FAILED)
        summary = outputs.get("report", {}).get("summary", "Analysis mission did not meet all success criteria.")
        return self._finish_product(request, root, status, summary)

    def _finish_product(self, request, payload, status, summary):
        result = MissionResult(
            request_id=request.request_id, status=status, division=request.business_division,
            capability=CONTRACT, summary=summary, result_payload=payload,
            errors=payload.get("errors", []), success=status is RequestStatus.COMPLETED,
            approval_state=(ApprovalState(payload["child_missions"][-1]["approval_state"])
                            if status is RequestStatus.AWAITING_APPROVAL and payload["child_missions"]
                            else ApprovalState.NOT_REQUIRED),
            metadata={"core_mission_contract": CONTRACT, "execution_performed":
                      any(c["execution_performed"] for c in payload["child_missions"]),
                      "archive": {"status": "pending"}},
        )
        if self.archive is not None:
            try:
                result.metadata["archive"] = {"status": "stored"}
                self.archive.save(request, result, {
                    "policy_id": self.policy.policy_id, "policy_version": self.policy.policy_version,
                    "default_decision": self.policy.default_decision})
            except Exception as exc:
                result.status, result.success = RequestStatus.FAILED, False
                result.metadata["archive"] = {"status": "failed", "error_code": getattr(exc, "code", "ARCHIVE_ERROR")}
                payload["outcome"] = "FAILED"
                result.errors = [*result.errors, "ROOT_ARCHIVE_FAILED"]
                payload["errors"] = result.errors[:]
                if "evaluation" in payload:
                    payload["evaluation"]["status"] = "INCOMPLETE"
                    payload["evaluation"]["archive_failure"] = "ROOT_ARCHIVE_FAILED"
                    payload["evaluation"]["success_criteria"]["result_archived"] = "UNSATISFIED"
                    payload["evaluation"].setdefault("shortcomings", []).append("ROOT_ARCHIVE_FAILED")
        else:
            result.metadata["archive"] = {"status": "not_configured"}
        self.execution_history.append(result)
        return result

    def read_mission(self, mission_id):
        record = self.get_archived_mission(mission_id)
        if record.result.metadata.get("core_mission_contract") != CONTRACT:
            raise ValueError("NOT_A_CORE_ANALYSIS_MISSION")
        return record

    def select_mission_history(self, selection):
        if (type(selection) is not dict or set(selection) != {"mission_id", "record_sha256"}
                or type(selection.get("mission_id")) is not str or not selection["mission_id"].strip()
                or type(selection.get("record_sha256")) is not str
                or len(selection["record_sha256"]) != 64
                or any(c not in "0123456789abcdef" for c in selection["record_sha256"])):
            raise ValueError("History requires an explicit mission ID and record SHA256.")
        record = self.read_mission(selection["mission_id"])
        if record.record_sha256 != selection["record_sha256"]:
            raise ValueError("HISTORICAL_RECORD_HASH_MISMATCH")
        intake = record.request.context.get("intake", {})
        return dict(selection=deepcopy(selection), temporal_scope="HISTORICAL_RECORD_ONLY",
                    current_validity="NOT_ESTABLISHED", user_goal=record.request.user_goal,
                    evaluation_time=intake.get("evaluation_time"), data_source=intake.get("data_source"),
                    created_at=record.request.created_at.isoformat(),
                    outcome=record.result.result_payload["outcome"],
                    summary=record.result.summary,
                    improvement_proposals=record.result.result_payload.get("evaluation", {}).get("improvement_proposals", []))

    def find_missions(self, *, source_id=None, limit=10):
        """Bounded, explicit historical lookup; no automatic context admission."""
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError("History limit must be 1..50.")
        if self.archive is None or not hasattr(self.archive, "path"):
            raise ValueError("A local SQLite mission archive is required.")
        if not self.archive.path.exists():
            return []
        with sqlite3.connect(self.archive.path.as_uri() + "?mode=ro", uri=True) as connection:
            ids = connection.execute("SELECT mission_id FROM missions WHERE mission_id LIKE 'mission_%' ORDER BY rowid DESC LIMIT 200").fetchall()
        matches = []
        for (mission_id,) in ids:
            record = self.read_mission(mission_id)  # Native archive integrity validation.
            source = record.request.context.get("intake", {}).get("data_source", {})
            if source_id is not None and source.get("id") != source_id:
                continue
            matches.append(self.select_mission_history({"mission_id": mission_id, "record_sha256": record.record_sha256}))
            if len(matches) == limit:
                break
        return matches
