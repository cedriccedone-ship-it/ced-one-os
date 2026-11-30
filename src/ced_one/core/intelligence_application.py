"""Conversation coordinator over the existing Mission Control and mission archive.

No alternative dispatcher: model interpretation, selected goal and explanation all
enter MissionControlService. Parent conversation snapshots are immutable records.
"""
from copy import deepcopy
from uuid import uuid4

from ced_one.core.intelligence import (
    GoalCapability, GoalRegistry, IntelligenceError, canonical, digest, safe_text,
    validate_intent, propose_plan, validate_evidence, explain_evidence,
    safe_provider_diagnostic,
)
from ced_one.memory.mission_store import SQLiteMissionArchive
from ced_one.mission_control.adapters import StructuredProviderRequest, StructuredProviderResult
from ced_one.mission_control.execution import ExecutionPlanStep, MissionExecutionPlan
from ced_one.mission_control.policy import ExecutionPolicy, PolicyDecision, PolicyRule
from ced_one.mission_control.runtime import CapabilityExecutionContract, LocalExecutionRuntime
from ced_one.mission_control.service import MissionControlService
from ced_one.mission_control.tasks import MissionTaskGraph, TaskLifecycleState as S
from ced_one.mission_control.types import MissionRequest, MissionResult, RequestStatus


CONTRACT = "ced_one.core.intelligence_session.v1"


class ReadOnlyMissionArchive(SQLiteMissionArchive):
    def _connect(self, mode):
        if mode != "ro":
            raise IntelligenceError("ARCHIVE_RECOVERY_REQUIRES_SEPARATE_ACTION")
        return super()._connect(mode)

    def save(self, *args, **kwargs):
        raise IntelligenceError("READ_ONLY_ARCHIVE")


def read_session(archive, mission_id, record_sha256):
    record = archive.get(mission_id)
    if (record.record_sha256 != record_sha256
            or record.result.result_payload.get("contract") != CONTRACT):
        raise IntelligenceError("HISTORICAL_SESSION_BINDING_MISMATCH")
    return record


def history_capability(archive):
    def prepare(slots):
        record = read_session(archive, slots["mission_id"], slots["record_sha256"])
        report = record.result.result_payload.get("report")
        if report is None:
            raise IntelligenceError("HISTORICAL_REPORT_UNAVAILABLE")
        return deepcopy(slots)

    def execute(args):
        record = read_session(archive, **args)
        evidence = validate_evidence(record.result.result_payload["report"]["evidence"])
        evidence["sections"].insert(0, dict(label="Historische context", text=
            "Dit is een eerder resultaat. Huidige geldigheid en toestemming zijn niet vastgesteld.",
            locator="temporal_scope"))
        evidence["references"] = [dict(mission_id=record.mission_id, record_sha256=record.record_sha256)]
        return validate_evidence(evidence)

    return GoalCapability("core.read_result", "core", "historical_reader",
                          "Lees een eerder resultaat; geen nieuwe analyse of toestemming.",
                          (("mission_id", "Welke eerdere missie-ID?"),
                           ("record_sha256", "Welke bijbehorende record-SHA256?")),
                          prepare, execute, "hashed_mission_archive_v1")


class _ExactResolver:
    def __init__(self, division, capability, specialist, scope):
        self.division, self.capability, self.specialist, self.scope = division, capability, specialist, scope

    def supports_request(self, request, classification=None):
        return request.request_type == self.capability

    def resolve_specialist(self, request):
        return dict(name=self.specialist, division_name=self.division, permission_scope=self.scope)

    def resolve_capability(self, request):
        return dict(name=self.capability, division_name=self.division, permission_scope=self.scope,
                    contract=self.capability + ".v1")


def governed_call(*, archive, division, capability, specialist, scope, payload, execute,
                  allowed=False, binding=None):
    """Register a host-owned executor then use the unchanged official pipeline."""
    runtime = LocalExecutionRuntime()
    expected = digest(payload)

    def guarded(request):
        if digest(request.input_payload) != expected:
            raise IntelligenceError("EXECUTION_INPUT_CHANGED")
        try:
            return execute(request)
        except IntelligenceError:
            raise
        except Exception:
            raise IntelligenceError("CAPABILITY_FAILED") from None

    runtime.register(CapabilityExecutionContract(
        name=capability, division_name=division, contract_id=capability + ".v1",
        permission_scope=scope, retryable=False,
        metadata=dict(risk_level="low", impact_level="limited", input_sha256=expected,
                      host_binding=binding)), guarded)
    policy = ExecutionPolicy("core_intelligence_explicit_consent", 1, rules=([] if not allowed else [
        PolicyRule("exact_host_consent", 1, 1, PolicyDecision.ALLOW,
                   division_name=division, specialist_name=specialist, capability_name=capability,
                   permission_scope=scope, adapter_name="local", execution_mode="local",
                   risk_level="low", impact_level="limited")]))
    service = MissionControlService(
        {division: _ExactResolver(division, capability, specialist, scope)},
        runtime=runtime, policy=policy, archive=archive)
    result = service.handle_request("Execute explicitly selected capability", business_division=division,
                                    request_type=capability, context=deepcopy(payload))
    if result.metadata.get("archive", {}).get("status") != "stored":
        raise IntelligenceError("CHILD_ARCHIVE_FAILED")
    record = archive.get(result.request_id)
    if record.result.result_payload != result.result_payload:
        raise IntelligenceError("CHILD_ARCHIVE_MISMATCH")
    return result, dict(mission_id=result.request_id, record_sha256=record.record_sha256)


class IntelligenceSession:
    def __init__(self, *, registry, adapter, archive, previous=None):
        self.registry, self.adapter, self.archive = registry, adapter, archive
        self.session_id = "intelligence_" + uuid4().hex
        self.state = dict(contract=CONTRACT, session_id=self.session_id, status="NEW", original_question=None,
                          intent=None, clarifications=[], proposal=None, model=None, children=[],
                          report=None, previous=None, financial_authority=False)
        self.last_reference = None
        if previous is not None:
            if type(previous) is not dict or set(previous) != {"mission_id", "record_sha256"}:
                raise IntelligenceError("INVALID_HISTORY_SELECTION")
            record = read_session(archive, **previous)
            self.state["previous"] = dict(**previous, temporal_scope="HISTORICAL_RECORD_ONLY",
                                          current_permission=False, prior_status=record.result.result_payload["status"])

    def _save(self):
        mission_id = self.session_id + "_" + uuid4().hex
        request = MissionRequest(user_goal=self.state["original_question"] or "Core intelligence session",
                                 request_id=mission_id, request_type=CONTRACT, business_division="core",
                                 context={"session_id": self.session_id})
        result = MissionResult(request_id=mission_id, status=RequestStatus.COMPLETED
            if self.state["status"] == "COMPLETED" else RequestStatus.FAILED,
            division="core", capability=CONTRACT, summary=self.state["status"],
            result_payload=deepcopy(self.state), success=self.state["status"] == "COMPLETED")
        try:
            fingerprint = self.archive.save(request, result, dict(policy_id="conversation_record_only",
                policy_version=1, default_decision=PolicyDecision.DENY))
        except Exception:
            self.state["status"] = "ARCHIVE_FAILED"
            raise IntelligenceError("SESSION_ARCHIVE_FAILED") from None
        self.last_reference = dict(mission_id=mission_id, record_sha256=fingerprint)
        return self.last_reference

    def start(self, question):
        if self.state["status"] != "NEW":
            raise IntelligenceError("SESSION_ALREADY_STARTED")
        self.state.update(original_question=safe_text(question), status="AWAITING_NETWORK_CONSENT")
        self._save()
        return self.network_preview()

    def network_preview(self):
        if self.state["status"] != "AWAITING_NETWORK_CONSENT":
            raise IntelligenceError("NO_PENDING_MODEL_REQUEST")
        return self.adapter.preview(dict(question=self.state["original_question"],
                                         capabilities=self.registry.describe()))

    def interpret(self, approved_request_sha256=None):
        preview = self.network_preview()
        allowed = approved_request_sha256 == preview["request_sha256"]
        self.state["network_consent"] = dict(granted=allowed, request_sha256=preview["request_sha256"],
                                            configuration=preview["configuration"],
                                            reserved_cost_usd=preview["reserved_cost_usd"])
        self.state["status"] = "INTERPRETING"
        self._save()  # Storage failure prevents the external call.

        def execute(request):
            structured = StructuredProviderRequest(
                request_id=request.mission_id, task_id=request.task_id, mission_id=request.mission_id,
                division_name="core", specialist_name="intent_interpreter", capability_name="core.interpret_intent",
                adapter_name=self.adapter.adapter_name, permission_scope="model_inference",
                input_payload=request.input_payload,
                execution_context=dict(network_permission=allowed,
                                       approved_request_sha256=approved_request_sha256))
            try:
                reply = self.adapter.execute(structured)
            except IntelligenceError as exc:
                if exc.provider_diagnostic is not None:
                    self.state["provider_diagnostic"] = safe_provider_diagnostic(exc.provider_diagnostic)
                raise
            if (type(reply) is not StructuredProviderResult or reply.outcome != "succeeded"
                    or reply.normalized is not True or any(getattr(reply, key) != getattr(structured, key)
                        for key in ("request_id", "task_id", "mission_id", "division_name", "specialist_name",
                                    "capability_name", "adapter_name"))):
                raise IntelligenceError("MODEL_CALL_FAILED")
            # Raw, invalid model output is never returned to the Mission Control audit/archive.
            try:
                intent = validate_intent(reply.payload["intent"], self.registry)
            except (IntelligenceError, KeyError, TypeError) as exc:
                self.state["provider_diagnostic"] = safe_provider_diagnostic(dict(
                    category="SCHEMA_VALIDATION_ERROR", exception_type=(
                        "IntelligenceError" if isinstance(exc, IntelligenceError) else
                        "KeyError" if isinstance(exc, KeyError) else "TypeError"), http_status=None))
                raise
            for key in ("provider", "model", "adapter_version"):
                safe_text(reply.payload[key], 128)
            if reply.payload["request_sha256"] != preview["request_sha256"]:
                raise IntelligenceError("MODEL_REQUEST_BINDING_MISMATCH")
            return dict(intent=intent, model={k: reply.payload[k] for k in
                        ("provider", "model", "adapter_version", "request_sha256")},
                        implementation_kind="AI_MODEL", financial_authority=False)

        try:
            result, ref = governed_call(archive=self.archive, division="core", capability="core.interpret_intent",
                specialist="intent_interpreter", scope="model_inference", payload=preview["packet"],
                execute=execute, allowed=allowed, binding=self.state["network_consent"])
            self.state["children"].append(ref)
            if not result.success:
                raise IntelligenceError("INTERPRETATION_DENIED_OR_FAILED")
            self.state.update(intent=result.result_payload["intent"], model=result.result_payload["model"])
            self._plan()
        except IntelligenceError as exc:
            self.state.update(status="FAILED", error=str(exc))
            self._save()
            raise
        return deepcopy(self.state)

    def _plan(self):
        try:
            proposal = propose_plan(self.state["intent"], self.registry)
        except (ValueError, TypeError, KeyError, OSError) as exc:
            # Values can be corrected explicitly; no guessed default or silent rewrite.
            self.state.update(status="NEEDS_CORRECTION", proposal=None,
                              error=(str(exc) if isinstance(exc, IntelligenceError) else
                                     "HOST_SOURCE_UNAVAILABLE" if isinstance(exc, OSError) else "DOMAIN_ARGUMENTS_INVALID"))
        else:
            self.state.update(status=proposal["status"], proposal=proposal)
            self.state.pop("error", None)
        self._save()

    def clarify(self, field, answer):
        if self.state["status"] not in {"NEEDS_CLARIFICATION", "NEEDS_CORRECTION", "AWAITING_APPROVAL"}:
            raise IntelligenceError("CLARIFICATION_NOT_ALLOWED")
        fields = dict(self.registry.get(self.state["intent"]["capability_id"]).fields)
        if field not in fields or len(self.state["clarifications"]) >= 20:
            raise IntelligenceError("INVALID_CLARIFICATION")
        safe_text(answer, 256)
        old = self.state["intent"]["slots"][field]
        self.state["intent"]["slots"][field] = answer
        self.state["clarifications"].append(dict(field=field, previous=old, answer=answer))
        self._plan()
        return deepcopy(self.state)

    def execute(self, approved_plan_sha256=None, *, progress=None):
        if self.state["status"] != "AWAITING_APPROVAL":
            raise IntelligenceError("PLAN_NOT_READY")
        try:
            proposed = propose_plan(self.state["intent"], self.registry)
        except (ValueError, TypeError, KeyError, OSError):
            self.state.update(status="NEEDS_CORRECTION", proposal=None, error="APPROVED_INPUT_NO_LONGER_VALID")
            self._save()
            raise IntelligenceError("APPROVED_INPUT_NO_LONGER_VALID") from None
        if (proposed != self.state["proposal"] or proposed["plan_sha256"] != approved_plan_sha256):
            self.state["last_approval_error"] = "EXACT_PLAN_APPROVAL_REQUIRED"
            self._save()
            raise IntelligenceError("EXACT_PLAN_APPROVAL_REQUIRED")
        self.state.update(status="EXECUTING", approved_plan_sha256=approved_plan_sha256)
        self._save()  # Approval is single-use within the session; old snapshots never resume execution.
        spec = proposed["plan"]
        plan = MissionExecutionPlan(plan_id=approved_plan_sha256, request_id=self.session_id,
            division=None, approved=True, steps=[ExecutionPlanStep(
                name=s["name"], description=s["capability"], order=i, division=s["division"],
                specialist=s["specialist"], capability=s["capability"])
                for i, s in enumerate(spec["steps"], 1)])
        graph = MissionTaskGraph.from_execution_plan(plan, division_name="core", specialist_name=None, capability_name=None)
        for step, task in zip(spec["steps"], graph.tasks.values()):
            task.division_name = step["division"]
            task.specialist_name = step["specialist"]
            task.capability_name = step["capability"]
            task.permission_scope = "read_only"
        evidence = None
        try:
            for step, task in zip(spec["steps"], graph.tasks.values()):
                graph.transition_task(task.task_id, S.READY)
                graph.transition_task(task.task_id, S.ASSIGNED)
                if progress:
                    progress(step["name"])
                if step["name"] == "perform":
                    cap = self.registry.get(step["capability"])
                    payload = dict(arguments=spec["arguments"], plan_sha256=approved_plan_sha256)
                    action = lambda request: validate_evidence(cap.execute(deepcopy(request.input_payload["arguments"])))
                else:
                    payload = deepcopy(evidence)
                    action = lambda request: explain_evidence(request.input_payload)
                result, ref = governed_call(archive=self.archive, division=step["division"],
                    capability=step["capability"], specialist=step["specialist"], scope="read_only",
                    payload=payload, execute=action, allowed=True, binding=spec)
                self.state["children"].append(ref)
                if result.metadata.get("execution_performed"):
                    graph.transition_task(task.task_id, S.IN_PROGRESS)
                if not result.success:
                    if task.task_state is S.IN_PROGRESS:
                        graph.mark_task_result(task.task_id, validation_errors=["CAPABILITY_FAILED"])
                    else:
                        graph.transition_task(task.task_id, S.REJECTED)
                    graph.propagate_failure(task.task_id, reason="CAPABILITY_FAILED")
                    raise IntelligenceError("GOAL_EXECUTION_FAILED")
                if task.task_state is not S.IN_PROGRESS:
                    raise IntelligenceError("MISSING_EXECUTION_EVIDENCE")
                if step["name"] == "perform":
                    evidence = validate_evidence(result.result_payload)
                else:
                    if result.result_payload != explain_evidence(evidence):
                        raise IntelligenceError("EXPLANATION_EVIDENCE_MISMATCH")
                    self.state["report"] = result.result_payload
                graph.mark_task_result(task.task_id, result_payload=ref)
                self.state["task_graph"] = graph.as_dict()
                self._save()
            self.state["status"] = "COMPLETED" if evidence["outcome"] != "UNKNOWN" else "INCOMPLETE"
        except KeyboardInterrupt:
            self.state.update(status="INTERRUPTED", error="USER_INTERRUPTED")
            self._save()
            raise
        except Exception:
            self.state.update(status="FAILED", error="GOAL_EXECUTION_FAILED", task_graph=graph.as_dict())
            self._save()
            raise IntelligenceError("GOAL_EXECUTION_FAILED") from None
        self._save()
        return deepcopy(self.state)

    def cancel(self):
        self.state["status"] = "CANCELLED"
        return self._save()
