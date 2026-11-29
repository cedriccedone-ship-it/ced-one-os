"""Small synthetic capabilities exercise the real Mission Control/SQLite path."""
from copy import deepcopy

import pytest

from ced_one.core.application import CONTRACT, CoreMissionControlService, digest
from ced_one.core.mission import (
    ANALYSIS_AUTHORITIES, DEFAULT_CONSTRAINTS, STAGES, SUCCESS_CRITERIA,
    MissionStep, MissionTemplate,
)
from ced_one.memory.mission_store import SQLiteMissionArchive
from ced_one.mission_control.policy import ExecutionPolicy, PolicyDecision, PolicyRule
from ced_one.mission_control.runtime import CapabilityExecutionContract, LocalExecutionRuntime
from ced_one.mission_control.types import ApprovalState, RequestStatus


class TinyDivision:
    name = "example"

    def supports_request(self, request, classification=None):
        return request.request_type in {f"example_{stage}" for stage in STAGES}

    def resolve_specialist(self, request):
        stage = request.request_type.removeprefix("example_")
        return dict(name=f"{stage}_specialist", division_name=self.name, permission_scope="read_only")

    def resolve_capability(self, request):
        return dict(name=request.request_type, division_name=self.name,
                    contract=f"{request.request_type}.v1", permission_scope="read_only")


class TinyWorkflow:
    template = MissionTemplate(
        template_id="tiny_analysis", version="1", division="example", supported_symbols=("EXAMPLE",),
        steps=tuple(MissionStep(stage, f"Perform {stage}", f"{stage}_specialist", f"example_{stage}")
                    for stage in STAGES),
    )

    def __init__(self):
        self.assembly_failure = None
        self.validation_failure = None
        self.criteria_failure = False
        self.validations = []

    def prepare_input(self, intake, histories):
        if digest(histories) != intake["data_source"]["sha256"]:
            raise ValueError("SOURCE_HASH_MISMATCH")
        return histories

    def input_for(self, stage, intake, raw, outputs):
        if self.assembly_failure == stage:
            raise ValueError("INPUT_ASSEMBLY_FAILED")
        return dict(stage=stage, source_sha256=digest(raw), prior_stages=list(outputs))

    def validate_output(self, stage, output, inputs):
        self.validations.append(stage)
        if stage == self.validation_failure:
            raise ValueError("OUTPUT_AUTHORITY_OR_HASH_MISMATCH")
        if (output["stage"] != stage or output["source_sha256"] != inputs["source_sha256"]
                or output["authority"] != {"financial": False, "execution": False}):
            raise ValueError("OUTPUT_BINDING_MISMATCH")
        # Validation receives a copy and cannot silently rewrite archived evidence.
        output["validator_mutation"] = True

    def criteria(self, outputs):
        if self.criteria_failure:
            raise ValueError("CRITERIA_LOOKUP_FAILED")
        return dict(causal_evidence_bound="facts" in outputs,
                    interpretation_verified="interpret" in outputs,
                    selection_verified="select" in outputs,
                    decision_verified="verify" in outputs and "report" in outputs)


def allow_policy(decision=PolicyDecision.ALLOW):
    return ExecutionPolicy("explicit_analysis_only", 1, rules=[PolicyRule(
        "local_analysis", 1, 1, decision, division_name="example", permission_scope="read_only",
        execution_mode="local", risk_level="low", impact_level="limited")])


def make_service(tmp_path, *, policy=True, fail_stage=None):
    calls = []
    runtime = LocalExecutionRuntime()
    for stage in STAGES:
        contract = CapabilityExecutionContract(
            name=f"example_{stage}", division_name="example", contract_id=f"example_{stage}.v1",
            permission_scope="read_only", retryable=False,
            input_schema={"required_fields": ["stage", "source_sha256"]},
            output_schema={"required_fields": ["stage", "source_sha256", "authority", "summary"]},
            metadata={"risk_level": "low", "impact_level": "limited"},
        )

        def execute(assignment, expected=stage):
            calls.append(expected)
            if expected == fail_stage:
                raise ValueError("NATIVE_EXECUTOR_FAILED")
            return dict(stage=expected, source_sha256=assignment.input_payload["source_sha256"],
                        authority={"financial": False, "execution": False}, summary="Explained synthetic result")

        runtime.register(contract, execute)
    workflow = TinyWorkflow()
    archive = SQLiteMissionArchive(tmp_path / "missions.sqlite3")
    service = CoreMissionControlService(
        {"example": TinyDivision()}, workflow=workflow, runtime=runtime,
        policy=allow_policy() if policy else None, archive=archive,
    )
    data = {"observations": [1, 2, 3]}
    intake = dict(user_goal="Explain supplied observations", context={}, symbol="EXAMPLE",
                  evaluation_time="2025-01-07T08:00:00Z",
                  data_source={"id": "tiny-source", "sha256": digest(data)},
                  constraints=list(DEFAULT_CONSTRAINTS), desired_output="EXPLAINED_ANALYSIS",
                  success_criteria=list(SUCCESS_CRITERIA), allowed_authorities=dict(ANALYSIS_AUTHORITIES))
    return service, workflow, calls, data, intake


def tasks(result):
    return list(result.result_payload["task_graph"]["tasks"].values())


def test_complete_product_uses_all_native_governed_children_and_archive(tmp_path):
    service, workflow, calls, data, intake = make_service(tmp_path)
    original = deepcopy((data, intake))
    result = service.handle_mission(intake, timeframe_histories=data)
    assert result.status is RequestStatus.COMPLETED and result.success
    assert calls == list(STAGES) == workflow.validations
    assert all(task["task_state"] == "completed" for task in tasks(result))
    assert result.result_payload["evaluation"]["success_criteria"]["result_archived"] == "SATISFIED"
    assert (data, intake) == original
    assert result.result_payload["report"].get("validator_mutation") is None
    assert result.result_payload["authority"] == {"trade_decision": False, "financial_risk": False, "execution": False}
    archived = service.read_mission(result.request_id)
    assert archived.result == result
    assert archived.request.user_goal == intake["user_goal"]
    assert archived.request.context["intake"]["allowed_authorities"] == ANALYSIS_AUTHORITIES
    for child in result.result_payload["child_missions"]:
        evidence = service.get_archived_mission(child["mission_id"])
        assert child["record_sha256"] == evidence.record_sha256
        assert evidence.result.metadata["policy_decision"]["decision"] is PolicyDecision.ALLOW
        assert evidence.result.metadata["execution_performed"] is True
        assert evidence.result.result_payload.get("validator_mutation") is None


def test_default_deny_prevents_all_execution_and_blocks_dependents(tmp_path):
    service, workflow, calls, data, intake = make_service(tmp_path, policy=False)
    result = service.handle_mission(intake, timeframe_histories=data)
    assert result.status is RequestStatus.REJECTED and not result.success
    assert calls == workflow.validations == []
    assert result.metadata["execution_performed"] is False
    assert tasks(result)[0]["task_state"] == "rejected"
    assert all(task["task_state"] == "blocked" and task["terminally_prevented"] for task in tasks(result)[1:])


def test_executed_child_failure_remains_failed_and_stops_following_stages(tmp_path):
    service, workflow, calls, data, intake = make_service(tmp_path, fail_stage="interpret")
    result = service.handle_mission(intake, timeframe_histories=data)
    assert result.status is RequestStatus.FAILED and not result.success
    assert calls == ["facts", "interpret"]
    assert workflow.validations == ["facts"]
    assert tasks(result)[1]["task_state"] == "failed"
    assert result.result_payload["child_missions"][-1]["execution_performed"] is True
    assert all(task["terminally_prevented"] for task in tasks(result)[2:])


def test_input_assembly_error_is_rejected_without_illegal_transition(tmp_path):
    service, workflow, calls, data, intake = make_service(tmp_path)
    workflow.assembly_failure = "facts"
    result = service.handle_mission(intake, timeframe_histories=data)
    assert not result.success and result.status is RequestStatus.REJECTED
    assert calls == []
    assert tasks(result)[0]["task_state"] == "rejected"
    assert "INPUT_ASSEMBLY_FAILED" in result.errors[0]
    assert "Invalid task transition" not in result.errors[0]


def test_output_validator_rejection_stops_at_executed_stage(tmp_path):
    service, workflow, calls, data, intake = make_service(tmp_path)
    workflow.validation_failure = "select"
    result = service.handle_mission(intake, timeframe_histories=data)
    assert result.status is RequestStatus.FAILED
    assert calls == ["facts", "interpret", "select"]
    assert tasks(result)[2]["task_state"] == "failed"
    assert "OUTPUT_AUTHORITY_OR_HASH_MISMATCH" in result.errors[0]


@pytest.mark.parametrize("failed_kind", ["child", "root"])
def test_archive_failures_never_return_success(tmp_path, monkeypatch, failed_kind):
    service, workflow, calls, data, intake = make_service(tmp_path)
    save = service.archive.save

    def failing_save(request, result, policy):
        if request.request_type == (CONTRACT if failed_kind == "root" else "example_interpret"):
            raise OSError("simulated disk failure")
        return save(request, result, policy)

    monkeypatch.setattr(service.archive, "save", failing_save)
    result = service.handle_mission(intake, timeframe_histories=data)
    assert result.status is RequestStatus.FAILED and not result.success
    if failed_kind == "child":
        assert calls == ["facts", "interpret"]
        assert tasks(result)[1]["task_state"] == "failed"
        assert result.result_payload["child_missions"][-1]["archive_status"] == "failed"
    else:
        assert calls == list(STAGES)
        assert result.metadata["archive"]["status"] == "failed"
        assert result.result_payload["evaluation"]["success_criteria"]["result_archived"] == "UNSATISFIED"
        assert "ROOT_ARCHIVE_FAILED" in result.errors
        assert result.result_payload["evaluation"]["status"] == "INCOMPLETE"


def test_post_execution_criteria_failure_is_archived_as_failed(tmp_path):
    service, workflow, calls, data, intake = make_service(tmp_path)
    workflow.criteria_failure = True
    result = service.handle_mission(intake, timeframe_histories=data)
    assert calls == list(STAGES)
    assert result.status is RequestStatus.FAILED and not result.success
    assert "CRITERIA_EVALUATION_FAILED" in result.errors[0]
    assert service.read_mission(result.request_id).result.success is False


def test_missing_required_success_criteria_rejects_before_native_execution(tmp_path):
    service, workflow, calls, data, intake = make_service(tmp_path)
    intake["success_criteria"].remove("decision_verified")
    result = service.handle_mission(intake, timeframe_histories=data)
    assert result.status is RequestStatus.REJECTED and not result.success
    assert calls == []
    assert result.errors == ["MISSING_REQUIRED_SUCCESS_CRITERIA"]


def test_history_requires_exact_binding_and_cannot_reuse_past_authorization(tmp_path):
    service, workflow, calls, data, intake = make_service(tmp_path)
    result = service.handle_mission(intake, timeframe_histories=data)
    record = service.read_mission(result.request_id)
    selection = {"mission_id": result.request_id, "record_sha256": record.record_sha256}
    history = service.select_mission_history(selection)
    assert history["temporal_scope"] == "HISTORICAL_RECORD_ONLY"
    assert history["current_validity"] == "NOT_ESTABLISHED"
    assert history["evaluation_time"] == intake["evaluation_time"]
    assert service.find_missions(source_id="tiny-source")[0] == history
    with pytest.raises(ValueError, match="HASH_MISMATCH"):
        service.select_mission_history({**selection, "record_sha256": "0" * 64})
    service.policy = allow_policy(PolicyDecision.REQUIRE_APPROVAL)
    second = service.handle_mission(intake, timeframe_histories=data, previous=selection)
    assert second.request_id != result.request_id
    assert second.status is RequestStatus.AWAITING_APPROVAL and not second.success
    assert second.approval_state is ApprovalState.PENDING
    assert len(calls) == len(STAGES)
    assert second.result_payload["historical_context"] == history
    assert tasks(second)[0]["task_state"] == "blocked"
    assert second.result_payload["child_missions"][0]["execution_performed"] is False


def test_source_binding_failure_and_unknown_history_never_dispatch(tmp_path):
    service, workflow, calls, data, intake = make_service(tmp_path)
    changed = deepcopy(data)
    changed["observations"].append(4)
    result = service.handle_mission(intake, timeframe_histories=changed)
    assert result.status is RequestStatus.REJECTED and calls == []
    assert "SOURCE_HASH_MISMATCH" in result.errors[0]
    result = service.handle_mission(intake, timeframe_histories=data,
                                    previous={"mission_id": "absent", "record_sha256": "1" * 64})
    assert result.status is RequestStatus.REJECTED and calls == []


def test_read_only_service_requires_no_workflow_and_cannot_submit(tmp_path):
    service, workflow, calls, data, intake = make_service(tmp_path)
    original = service.handle_mission(intake, timeframe_histories=data)
    reader = CoreMissionControlService(workflow=None, archive=service.archive)
    record = reader.read_mission(original.request_id)
    assert record.result == original
    assert reader.find_missions(source_id="tiny-source")[0]["outcome"] == "COMPLETED"
    assert reader.execution_history == []
    with pytest.raises(ValueError, match="WORKFLOW_NOT_CONFIGURED"):
        reader.handle_mission(intake, timeframe_histories=data)
    assert len(calls) == len(STAGES)


def test_unexpected_evaluation_failure_cannot_escape_as_completed(tmp_path, monkeypatch):
    from ced_one.core import application

    service, workflow, calls, data, intake = make_service(tmp_path)

    def fail_evaluation(*args, **kwargs):
        raise ValueError("PLAN_EVIDENCE_MISMATCH")

    monkeypatch.setattr(application, "evaluate_mission", fail_evaluation)
    result = service.handle_mission(intake, timeframe_histories=data)
    assert result.status is RequestStatus.FAILED and not result.success
    assert result.result_payload["evaluation"]["status"] == "FAILED"
    assert "MISSION_EVALUATION_FAILED" in result.errors[0]
    assert service.read_mission(result.request_id).result.success is False
