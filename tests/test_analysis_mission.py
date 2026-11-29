"""Small synthetic end-to-end missions; no annual data or live adapters."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from ced_one.core.application import digest
from ced_one.memory.mission_store import SQLiteMissionArchive
from ced_one.mission_control.types import RequestStatus
from ced_one.business_divisions.trading import analysis_mission as product
from ced_one.business_divisions.trading import xauusd_technical_trade_candidate as candidates
from tests.test_xauusd_causal_liquidity_reversal import scenario, ts


def inputs(at=31, *, missing=None, opposite=False):
    definition, histories = scenario()
    # Synthetic aligned H1 structure; leave the existing native fixture untouched.
    histories["H1"][2]["low"] = 103.0
    histories = {tf: [r for r in rows if r["timestamp"] <= ts(at)] for tf, rows in histories.items()}
    if missing:
        histories[missing] = []
    if opposite:
        definition["direction"] = "SHORT"
    profile = dict(strategy_definition=definition, setup_ordinal=0, entry_validity_duration_seconds=60)
    intake = dict(user_goal="Analyseer XAUUSD en verklaar het besluit.", context={"purpose": "synthetic research"},
                  symbol="XAUUSD", evaluation_time=ts(at), data_source={"id": "synthetic", "sha256": "0" * 64},
                  constraints=["ANALYSIS_ONLY", "NO_BROKER_ORDERS", "NO_STRATEGY_CHANGES"],
                  desired_output="EXPLAINED_ANALYSIS", success_criteria=list(product.CRITERIA),
                  allowed_authorities=dict(analysis=True, execution=False, trade=False, broker_orders=False, risk_override=False))
    intake["data_source"]["sha256"] = digest(product.factual_input(intake, histories))
    return intake, histories, [profile]


@pytest.fixture(scope="module")
def completed(tmp_path_factory):
    intake, histories, profiles = inputs()
    service = product.create_analysis_service(profiles=profiles,
        archive=SQLiteMissionArchive(tmp_path_factory.mktemp("analysis-product") / "missions.sqlite3"),
        policy=product.analysis_policy())
    before = digest([intake, histories, profiles])
    result = service.handle_mission(intake, timeframe_histories=histories)
    assert digest([intake, histories, profiles]) == before
    assert result.status is RequestStatus.COMPLETED, (result.errors, result.result_payload)
    return service, result, intake, histories, profiles


def test_real_governed_complete_chain_with_candidate_and_durable_history(completed):
    service, result, intake, histories, profiles = completed
    payload = result.result_payload
    assert payload["report"]["decision"] == "STRATEGY_WITH_VALID_SETUP", payload["report"]
    assert payload["report"]["native_outcomes"][0]["status"] == "COMPLETE"
    assert payload["report"]["native_outcomes"][0]["candidate"] is not None
    assert payload["outcome"] == "COMPLETED" and result.success is True
    assert [c["step"] for c in payload["child_missions"]] == list(product.ROUTES)
    for child in payload["child_missions"]:
        assert child["success"] and child["archive_status"] == "stored"
        record = service.archive.get(child["mission_id"])
        assert record.record_sha256 == child["record_sha256"]
        assert digest(record.result.result_payload) == child["output_sha256"]
    assert payload["execution_kind"] == "DETERMINISTIC_SOFTWARE" and not payload["model_driven"]
    assert all(v is False for v in payload["report"]["authority"].values())
    record = service.read_mission(result.request_id)
    assert record.result.result_payload == payload
    history = service.find_missions(source_id="synthetic")
    assert len(history) == 1 and history[0]["selection"]["mission_id"] == result.request_id
    assert history[0]["current_validity"] == "NOT_ESTABLISHED"


@pytest.mark.parametrize("variant,decision,native_status,complete", [
    ("missing", "UNKNOWN", None, False),
    ("opposite", "NO_TRADE", None, True),
    ("waiting", "ELIGIBLE_NO_ENTRY", "WAITING", True),
])
def test_explained_abstention_and_missing_evidence_are_never_trade_approval(tmp_path, variant, decision, native_status, complete):
    intake, histories, profiles = inputs(30 if variant == "waiting" else 31,
                                        missing="H4" if variant == "missing" else None,
                                        opposite=variant == "opposite")
    service = product.create_analysis_service(profiles=profiles, archive=SQLiteMissionArchive(tmp_path / "missions.sqlite3"),
                                              policy=product.analysis_policy())
    result = service.handle_mission(intake, timeframe_histories=histories)
    report = result.result_payload.get("report")
    assert report is not None, (result.errors, result.result_payload)
    assert report["decision"] == decision, report
    assert result.success is complete
    assert report["verification"]["status"] == "VERIFIED"
    assert all(value is False for value in report["authority"].values())
    if native_status:
        assert report["native_outcomes"][0]["status"] == native_status
    else:
        assert report["native_outcomes"] == []
    if not complete:
        assert result.result_payload["outcome"] == "INCOMPLETE"
        assert result.result_payload["evaluation"]["improvement_proposals"]


def test_default_deny_and_new_mission_continuation_do_not_reuse_prior_permissions(completed):
    service, first, intake, histories, profiles = completed
    prior = service.read_mission(first.request_id)
    denied = product.create_analysis_service(profiles=profiles, archive=service.archive)
    second = denied.handle_mission(intake, timeframe_histories=histories,
        previous=dict(mission_id=first.request_id, record_sha256=prior.record_sha256))
    assert second.request_id != first.request_id and not second.success
    assert len(second.result_payload["child_missions"]) == 1
    assert second.result_payload["child_missions"][0]["execution_performed"] is False
    assert second.result_payload["historical_context"]["current_validity"] == "NOT_ESTABLISHED"


def child_input(completed, name):
    service, result, *_ = completed
    child = next(c for c in result.result_payload["child_missions"] if c["step"] == name)
    return deepcopy(service.archive.get(child["mission_id"]).request.context)


@pytest.mark.parametrize("mutation", ["policy", "diagnostics", "decision", "source"])
def test_separate_verifier_rejects_mutation_even_internally_valid_candidate(completed, mutation):
    service, *_ = completed
    value = child_input(completed, "verify")
    if mutation == "policy":
        row = value["assessment"]["evaluations"][0]
        row["candidate_input"]["candidate_policy_definition"]["configuration"]["entry_validity_duration_seconds"] = 120
        row["candidate_formulation"] = candidates.XAUUSD_TECHNICAL_TRADE_CANDIDATE.analyze(row["candidate_input"]).to_dict()
        row["candidate"] = row["candidate_formulation"]["candidate"]
    elif mutation == "diagnostics":
        value["assessment"]["evaluations"][0]["diagnostics"]["forged"] = True
    elif mutation == "decision":
        value["assessment"]["decision"] = "NO_TRADE"
    else:
        value["raw_input"]["timeframe_histories"]["M1"][0]["close"] += 0.1
    with pytest.raises(ValueError):
        service.workflow._verify(value, SimpleNamespace(metadata={"capability_contract": {"metadata": {}}}))


@pytest.mark.parametrize("mutation", ["authority", "outcome", "source"])
def test_final_user_report_must_equal_independently_verified_projection(completed, mutation):
    service, result, *_ = completed
    payload = child_input(completed, "report")
    report = deepcopy(result.result_payload["report"])
    if mutation == "authority":
        report["authority"]["execution"] = True
    elif mutation == "outcome":
        report["native_outcomes"] = []
    else:
        payload["intake"]["data_source"]["id"] = "substituted"
    with pytest.raises(ValueError):
        service.workflow.validate_output("report", report, payload)


@pytest.mark.parametrize("mutation", ["hash", "size", "span", "supplemental", "authority"])
def test_invalid_or_unbounded_intake_never_dispatches_native_analysis(tmp_path, mutation):
    intake, histories, profiles = inputs()
    if mutation == "hash":
        intake["data_source"]["sha256"] = "0" * 64
    elif mutation == "size":
        histories["M1"] *= 30
    elif mutation == "span":
        intake["evaluation_time"] = ts(201)
        intake["data_source"]["sha256"] = digest(product.factual_input(intake, histories))
    elif mutation == "supplemental":
        histories["D1"] = []
    else:
        intake["allowed_authorities"]["trade"] = True
    service = product.create_analysis_service(profiles=profiles, archive=SQLiteMissionArchive(tmp_path / "missions.sqlite3"),
                                              policy=product.analysis_policy())
    result = service.handle_mission(intake, timeframe_histories=histories)
    assert not result.success and result.result_payload["child_missions"] == []
    assert service.read_mission(result.request_id).result.success is False
