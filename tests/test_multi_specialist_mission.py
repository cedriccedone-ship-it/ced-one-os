"""Bounded synthetic specialists through the real governed execution pipeline."""
from copy import deepcopy
from dataclasses import replace
import json

import pytest

from ced_one.business_divisions.trading import analysis_mission as legacy
from ced_one.business_divisions.trading.specialist_contracts import SpecialistAdapter
from ced_one.business_divisions.trading.strategy_selection import StrategyRegistry, register_strategy_one
from ced_one.business_divisions.trading.specialist_mission import MultiSpecialistTradingWorkflow, create_specialist_service
from ced_one.business_divisions.trading.specialist_intelligence import LocalSpecialistSource, RegisteredSpecialistInputs
from ced_one.core.application import digest
from ced_one.core.intelligence import GoalRegistry, IntelligenceError
from ced_one.core.intelligence_application import IntelligenceSession, read_session
from ced_one.core.mission import MissionTemplate, MissionStep, STAGES
from ced_one.memory.mission_store import SQLiteMissionArchive
from ced_one.mission_control.policy import ExecutionPolicy, PolicyRule, PolicyDecision
from tests.test_market_regime_selection import payload, BOUNDARY, stamp
from tests.test_core_intelligence import OfflineAdapter, proposal

EVENTS = []


def normalize(p):
    if type(p) is not dict or set(p) != {"label", "history_start", "outcome"}:
        raise ValueError("Invalid fixture profile")
    if p["outcome"] not in {"COMPLETE", "UNKNOWN", "NO_TRADE", "EVAL_ERROR", "VERIFY_ERROR", "AUTHORITY_ERROR"}:
        raise ValueError("Invalid fixture outcome")
    return deepcopy(p)


def requirements(p):
    return dict(required_timeframes=["M5"], history_starts={"M5": p["history_start"]}, required_facts=[],
                assessment_conditions=["SYNTHETIC_SOURCE_BINDING_ONLY"])


def _observed(v):
    p = v["binding"]["profile"]
    return dict(contract="test.multi_specialist_probe.v1", status=p["outcome"] if p["outcome"] in
                {"COMPLETE", "UNKNOWN", "NO_TRADE"} else "COMPLETE", candidate=None,
                input_sha256=digest(v), profile_sha256=v["binding"]["profile_sha256"],
                authority=dict(trade_decision=False, financial_risk=False, execution=False), execution=False)


def evaluate(v):
    p = v["binding"]["profile"]
    EVENTS.append(("evaluate", p["label"]))
    assert set(v["sources"]) == {"M5"} and v["binding"]["requirements"]["assessment_conditions"] == ["SYNTHETIC_SOURCE_BINDING_ONLY"]
    if p["outcome"] == "EVAL_ERROR":
        raise RuntimeError("DO_NOT_ARCHIVE_RAW_EXCEPTION")
    result = _observed(v)
    if p["outcome"] == "AUTHORITY_ERROR":
        result["authority"]["financial_risk"] = True
    return result


def verify(result, v):
    p = v["binding"]["profile"]
    EVENTS.append(("verify", p["label"]))
    if p["outcome"] == "VERIFY_ERROR" or result != _observed(v):
        raise ValueError("DO_NOT_ARCHIVE_RAW_EXCEPTION")
    return True


PROBE = SpecialistAdapter(specialist_id="test.multi_probe", specialist_version="1", adapter_version="1",
    profile_contract="test.multi_profile.v1", evaluator_id="test.multi_evaluator.v1", verifier_id="test.multi_verifier.v1",
    normalize_profile=normalize, requirements=requirements, evaluate=evaluate, verify=verify)


@pytest.fixture(autouse=True)
def events():
    EVENTS.clear()


def fixture(outcomes=("UNKNOWN", "NO_TRADE")):
    registry = StrategyRegistry(); keys = []; sources = {}
    rows = payload()["timeframe_histories"]["M5"]
    for i, outcome in enumerate(outcomes):
        key = registry.register_specialist(adapter=PROBE,
            profile=dict(label=str(i), history_start=rows[0]["timestamp"], outcome=outcome))
        keys.append(key)
        histories = {"M5": deepcopy(rows)}
        sources[key] = dict(source_id="source_" + str(i), source_sha256=digest(histories), manifest_sha256=None, histories=histories)
    workflow = MultiSpecialistTradingWorkflow(registry, keys)
    prepared = workflow.prepare_request(user_goal="Beoordeel XAUUSD met deze specialisten.", evaluation_time=stamp(BOUNDARY), sources=sources)
    return workflow, prepared, sources


def run(tmp_path, outcomes=("UNKNOWN", "NO_TRADE"), *, policy=True):
    workflow, prepared, sources = fixture(outcomes)
    service = create_specialist_service(workflow, archive=SQLiteMissionArchive(tmp_path / "multi.sqlite"),
        policy=workflow.policy() if policy else None)
    result = service.handle_mission(prepared["intake"], timeframe_histories=sources, approved_input_sha256=prepared["inputs_sha256"])
    return service, result, prepared, sources


@pytest.mark.parametrize("outcomes,expected,overall", [
    (("NO_TRADE",), ["NO_TRADE"], "COMPLETE"),
    (("COMPLETE", "NO_TRADE"), ["COMPLETE", "NO_TRADE"], "COMPLETE"),
    (("UNKNOWN", "NO_TRADE"), ["INCOMPLETE", "NO_TRADE"], "INCOMPLETE"),
    (("NO_TRADE", "UNKNOWN"), ["NO_TRADE", "INCOMPLETE"], "INCOMPLETE"),
])
def test_independent_results_with_sequential_governance_and_readback(tmp_path, outcomes, expected, overall):
    service, result, prepared, sources = run(tmp_path, outcomes)
    report = result.result_payload.get("report")
    assert report is not None, result.result_payload.get("errors")
    assert report["status"] == overall
    assert [r["status"] for r in report["specialists"]] == expected
    assert report["consensus"] is False and report["combined_trade"] is None
    assert result.result_payload["outcome"] == ("COMPLETED" if overall == "COMPLETE" else "INCOMPLETE")
    assert len(result.result_payload["child_missions"]) == 6 * len(outcomes) + 1
    assert EVENTS == [event for i in range(len(outcomes)) for event in [("evaluate", str(i)), ("verify", str(i))]]
    for child in result.result_payload["child_missions"]:
        record = service.archive.get(child["mission_id"])
        assert record.record_sha256 == child["record_sha256"]
        assert digest(record.result.result_payload) == child["output_sha256"]
        assert child["execution_performed"] is True and child["archive_status"] == "stored"
    for row, approved, ref in zip(report["specialists"], prepared["specialists"], report["references"]):
        assert row["binding"] == approved["binding"] and row["input_sha256"] == approved["input_sha256"]
        assert row["source_binding"] == approved["source_binding"]
        assert service.archive.get(ref["mission_id"]).result.result_payload == row
        assert all(v is False for v in row["authority"].values()) and row["execution"] is False
    assert service.read_mission(result.request_id).result.result_payload == result.result_payload


@pytest.mark.parametrize("bad", [[], ["unknown"], ["same", "same"], ["a", "b", "c"], "a"])
def test_selection_is_explicit_bounded_and_registered(bad):
    with pytest.raises(ValueError):
        MultiSpecialistTradingWorkflow(StrategyRegistry(), bad)


@pytest.mark.parametrize("mutation", ["missing", "wrong", "source", "profile", "order", "subset", "time"])
def test_exact_consent_binds_specialist_set_profiles_sources_and_time(tmp_path, mutation):
    workflow, prepared, sources = fixture()
    approval = prepared["inputs_sha256"]
    if mutation == "missing": approval = None
    elif mutation == "wrong": approval = "0" * 64
    elif mutation == "source": sources[workflow.selected[0]]["histories"]["M5"][0]["close"] += 0.1
    elif mutation == "profile":
        original = workflow.registry
        p = deepcopy(workflow.bindings[workflow.selected[0]]["profile"]); p["outcome"] = "COMPLETE"
        key = original.register_specialist(adapter=PROBE, profile=p)
        sources[key] = sources.pop(workflow.selected[0])
        workflow = MultiSpecialistTradingWorkflow(original, [key, workflow.selected[1]])
    elif mutation == "order": workflow = MultiSpecialistTradingWorkflow(workflow.registry, list(reversed(workflow.selected)))
    elif mutation == "subset":
        sources.pop(workflow.selected[1]); workflow = MultiSpecialistTradingWorkflow(workflow.registry, [workflow.selected[0]])
    else: prepared["intake"]["evaluation_time"] = "2025-06-03T00:05:00Z"
    service = create_specialist_service(workflow, archive=SQLiteMissionArchive(tmp_path / "denied.sqlite"), policy=workflow.policy())
    result = service.handle_mission(prepared["intake"], timeframe_histories=sources, approved_input_sha256=approval)
    assert not result.success and result.result_payload["child_missions"] == [] and EVENTS == []


def test_unselected_specialist_never_executes(tmp_path):
    workflow, _, sources = fixture(("NO_TRADE", "EVAL_ERROR"))
    selected = workflow.selected[0]
    workflow = MultiSpecialistTradingWorkflow(workflow.registry, [selected])
    sources = {selected: sources[selected]}
    p = workflow.prepare_request(user_goal="Alleen de gekozen specialist", evaluation_time=stamp(BOUNDARY), sources=sources)
    service = create_specialist_service(workflow, archive=SQLiteMissionArchive(tmp_path / "one.sqlite"), policy=workflow.policy())
    result = service.handle_mission(p["intake"], timeframe_histories=sources, approved_input_sha256=p["inputs_sha256"])
    assert result.success and EVENTS == [("evaluate", "0"), ("verify", "0")]


@pytest.mark.parametrize("where", ["default", "specialist_1.verify", "specialist_2.facts"])
def test_governance_refusal_stops_remaining_execution(tmp_path, where):
    workflow, prepared, sources = fixture(("NO_TRADE", "NO_TRADE"))
    policy = None
    if where != "default":
        cap = "trading_specialists." + where
        policy = workflow.policy()
        policy.rules.insert(0, PolicyRule("deny_one", 1, 100, PolicyDecision.DENY, capability_name=cap))
    service = create_specialist_service(workflow, archive=SQLiteMissionArchive(tmp_path / "policy.sqlite"), policy=policy)
    result = service.handle_mission(prepared["intake"], timeframe_histories=sources, approved_input_sha256=prepared["inputs_sha256"])
    assert not result.success and result.result_payload["report"] is None
    assert ("evaluate", "1") not in EVENTS
    assert result.result_payload["child_missions"][-1]["execution_performed"] is False


@pytest.mark.parametrize("error", ["EVAL_ERROR", "VERIFY_ERROR", "AUTHORITY_ERROR"])
def test_native_error_isolated_without_raw_exceptions_or_financial_permission(tmp_path, error):
    service, result, *_ = run(tmp_path, (error, "NO_TRADE"))
    report = result.result_payload.get("report")
    assert report is not None, result.result_payload.get("errors")
    first, second = report["specialists"]
    assert first["status"] == "INCOMPLETE" and first["verification"]["status"] == "NOT_VERIFIED"
    assert first["native_result"] is None
    assert second["status"] == "NO_TRADE" and second["verification"]["status"] == "VERIFIED"
    assert result.result_payload["outcome"] == "INCOMPLETE" and not result.success
    assert b"DO_NOT_ARCHIVE_RAW_EXCEPTION" not in service.archive.path.read_bytes()
    assert ("evaluate", "1") in EVENTS and ("verify", "1") in EVENTS


def test_missing_a_history_does_not_block_b(tmp_path):
    workflow, _, sources = fixture(("NO_TRADE", "NO_TRADE"))
    sources[workflow.selected[0]]["histories"] = {}
    p = workflow.prepare_request(user_goal="Controleer afzonderlijk", evaluation_time=stamp(BOUNDARY), sources=sources)
    service = create_specialist_service(workflow, archive=SQLiteMissionArchive(tmp_path / "missing.sqlite"), policy=workflow.policy())
    result = service.handle_mission(p["intake"], timeframe_histories=sources, approved_input_sha256=p["inputs_sha256"])
    assert [r["status"] for r in result.result_payload["report"]["specialists"]] == ["INCOMPLETE", "NO_TRADE"]
    assert EVENTS == [("evaluate", "1"), ("verify", "1")]


def test_archive_failure_stops_before_second_specialist(tmp_path, monkeypatch):
    workflow, p, sources = fixture(("NO_TRADE", "NO_TRADE"))
    archive = SQLiteMissionArchive(tmp_path / "archive-failure.sqlite")
    original = archive.save
    def save(request, result, *args, **kwargs):
        if request.request_type == "trading_specialists.specialist_1.report":
            raise OSError("synthetic storage failure")
        return original(request, result, *args, **kwargs)
    monkeypatch.setattr(archive, "save", save)
    service = create_specialist_service(workflow, archive=archive, policy=workflow.policy())
    result = service.handle_mission(p["intake"], timeframe_histories=sources, approved_input_sha256=p["inputs_sha256"])
    assert not result.success and result.result_payload["report"] is None
    assert ("evaluate", "1") not in EVENTS


def test_strategy_one_preserves_its_native_assessment_and_report(tmp_path):
    from tests.test_analysis_mission import inputs
    intake, histories, profiles = inputs()
    registry = StrategyRegistry()
    key = register_strategy_one(registry, profiles[0]["strategy_definition"], profile=profiles[0])
    workflow = MultiSpecialistTradingWorkflow(registry, [key])
    sources = {key: dict(source_id="synthetic", source_sha256=digest(histories), manifest_sha256=None, histories=histories)}
    p = workflow.prepare_request(user_goal=intake["user_goal"], evaluation_time=intake["evaluation_time"], sources=sources)
    archive = SQLiteMissionArchive(tmp_path / "native.sqlite")
    service = create_specialist_service(workflow, archive=archive, policy=workflow.policy())
    result = service.handle_mission(p["intake"], timeframe_histories=sources, approved_input_sha256=p["inputs_sha256"])
    assert result.result_payload.get("report") is not None, result.result_payload.get("errors")
    row = result.result_payload["report"]["specialists"][0]
    raw = workflow._snapshot(intake["evaluation_time"], sources)[key]["raw"]
    old_intake = deepcopy(p["intake"]); old_intake["data_source"] = dict(id="synthetic", sha256=digest(raw))
    old = legacy.create_analysis_service(profiles=profiles, archive=archive, policy=legacy.analysis_policy())
    reference = old.handle_mission(old_intake, timeframe_histories={tf: raw["timeframe_histories"][tf] for tf in legacy.PRIMARY_TIMEFRAMES})
    assert row["native_report"] == reference.result_payload["report"]
    assert row["status"] == "COMPLETE" and row["native_report"]["decision"] == "STRATEGY_WITH_VALID_SETUP"


def test_template_extension_is_bounded_and_keeps_old_schema():
    for groups in (("a", "b", "c"), ("a", "a"), ("bad.name",)):
        with pytest.raises(ValueError):
            MissionTemplate("invalid", "1", "trading", ("XAUUSD",), (), stage_groups=groups)
    assert "stage_groups" not in legacy.TEMPLATE.as_dict()


def host_inputs(tmp_path, outcomes=("UNKNOWN", "NO_TRADE")):
    workflow, _, sources = fixture(outcomes)
    local = {}
    for i, (key, value) in enumerate(sources.items()):
        path = tmp_path / (str(i) + ".json"); path.write_text(json.dumps(value["histories"]))
        local[key] = LocalSpecialistSource(source_id=value["source_id"], histories_path=path)
    host = RegisteredSpecialistInputs(registry=workflow.registry, sources=local)
    slots = dict(subject="XAUUSD", local_time=stamp(BOUNDARY).removesuffix("Z"), timezone="UTC", specialist_ids=",".join(workflow.selected))
    return host, slots


def test_core_intelligence_exact_approval_and_archive_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "offline-fixture")
    host, slots = host_inputs(tmp_path)
    archive = SQLiteMissionArchive(tmp_path / "intelligence.sqlite")
    cap = host.capability(archive)
    adapter = OfflineAdapter(proposal(cap.capability_id, {**slots, "specialist_ids": None}))
    session = IntelligenceSession(registry=GoalRegistry([cap]), adapter=adapter, archive=archive)
    preview = session.start("Analyseer XAUUSD met beide afzonderlijke specialisten.")
    session.interpret(preview["request_sha256"])
    assert session.state["status"] == "NEEDS_CLARIFICATION" and EVENTS == []
    session.clarify("specialist_ids", slots["specialist_ids"])
    plan = session.state["proposal"]
    assert len(plan["plan"]["arguments"]["specialists"]) == 2
    with pytest.raises(IntelligenceError, match="EXACT_PLAN_APPROVAL_REQUIRED"):
        session.execute("0"*64)
    assert EVENTS == []
    state = session.execute(plan["plan_sha256"])
    assert state["status"] == "INCOMPLETE"
    assert state["report"]["evidence"]["outcome"] == "UNKNOWN"
    assert len(state["report"]["evidence"]["references"]) == 3
    assert read_session(archive, **session.last_reference).result.result_payload == state
    assert len(adapter.sent) == 1


def test_changed_local_source_requires_new_core_plan(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "offline-fixture")
    host, slots = host_inputs(tmp_path)
    archive = SQLiteMissionArchive(tmp_path / "changed.sqlite")
    cap = host.capability(archive)
    session = IntelligenceSession(registry=GoalRegistry([cap]), adapter=OfflineAdapter(proposal(cap.capability_id, slots)), archive=archive)
    preview = session.start("Analyseer beide geselecteerde bronnen."); session.interpret(preview["request_sha256"])
    old = session.state["proposal"]["plan_sha256"]
    source = next(iter(host.sources.values())).histories_path
    source.write_text(source.read_text() + "\n")
    with pytest.raises(IntelligenceError, match="EXACT_PLAN_APPROVAL_REQUIRED"):
        session.execute(old)
    assert EVENTS == []


def test_preflight_is_read_only_without_mission_or_model(tmp_path):
    host, slots = host_inputs(tmp_path)
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    result = host.preflight(slots)
    assert result["status"] == "READY" and len(result["specialists"]) == 2
    assert before == {p.name: p.read_bytes() for p in tmp_path.iterdir()} and EVENTS == []


def test_strategy_one_unknown_does_not_apply_its_requirements_to_probe(tmp_path):
    from tests.test_analysis_mission import inputs
    intake, histories, profiles = inputs(missing="H4")
    registry = StrategyRegistry()
    native = register_strategy_one(registry, profiles[0]["strategy_definition"], profile=profiles[0])
    probe = registry.register_specialist(adapter=PROBE,
        profile=dict(label="probe", history_start=histories["M5"][0]["timestamp"], outcome="NO_TRADE"))
    sources = {key: dict(source_id=label, source_sha256=digest(rows), manifest_sha256=None, histories=rows)
               for key, label, rows in [(native, "native-source", histories), (probe, "probe-source", {"M5": histories["M5"]})]}
    workflow = MultiSpecialistTradingWorkflow(registry, [native, probe])
    p = workflow.prepare_request(user_goal=intake["user_goal"], evaluation_time=intake["evaluation_time"], sources=sources)
    service = create_specialist_service(workflow, archive=SQLiteMissionArchive(tmp_path / "mixed.sqlite"), policy=workflow.policy())
    result = service.handle_mission(p["intake"], timeframe_histories=sources, approved_input_sha256=p["inputs_sha256"])
    assert result.result_payload.get("report") is not None, result.result_payload.get("errors")
    first, second = result.result_payload["report"]["specialists"]
    assert first["native_report"]["decision"] == "UNKNOWN" and first["status"] == "INCOMPLETE"
    assert second["status"] == "NO_TRADE" and second["binding"]["requirements"]["required_timeframes"] == ["M5"]
    assert EVENTS == [("evaluate", "probe"), ("verify", "probe")]


@pytest.fixture(scope="module")
def distinct(tmp_path_factory):
    workflow, _, sources = fixture(("NO_TRADE", "COMPLETE"))
    second = sources[workflow.selected[1]]
    for row in second["histories"]["M5"]:
        for field in ("open", "high", "low", "close"): row[field] += 10
    second["source_sha256"] = digest(second["histories"])
    p = workflow.prepare_request(user_goal="Afzonderlijke bronnen", evaluation_time=stamp(BOUNDARY), sources=sources)
    service = create_specialist_service(workflow, archive=SQLiteMissionArchive(tmp_path_factory.mktemp("distinct") / "multi.sqlite"), policy=workflow.policy())
    result = service.handle_mission(p["intake"], timeframe_histories=sources, approved_input_sha256=p["inputs_sha256"])
    assert result.success, result.result_payload.get("errors")
    return service, result


def child_context(service, result, step):
    child = next(c for c in result.result_payload["child_missions"] if c["step"] == step)
    return deepcopy(service.archive.get(child["mission_id"]).request.context)


def test_individual_source_profile_and_result_bindings_are_distinct(distinct):
    _, result = distinct
    a, b = result.result_payload["report"]["specialists"]
    assert a["source_binding"]["source_sha256"] != b["source_binding"]["source_sha256"]
    assert a["input_sha256"] != b["input_sha256"]
    assert a["binding"]["profile_sha256"] != b["binding"]["profile_sha256"]
    assert a["binding"]["configuration_sha256"] != b["binding"]["configuration_sha256"]
    assert a["native_result"]["input_sha256"] != b["native_result"]["input_sha256"]


@pytest.mark.parametrize("mutation", ["swap", "status", "profile", "authority"])
def test_own_verifier_rejects_cross_specialist_or_tampered_assessment(distinct, mutation):
    from types import SimpleNamespace
    service, result = distinct
    p = child_context(service, result, "specialist_1.verify")
    if mutation == "swap": p["assess"]["native"] = child_context(service, result, "specialist_2.verify")["assess"]["native"]
    elif mutation == "status": p["assess"]["status"] = "COMPLETE"
    elif mutation == "profile": p["assess"]["native"]["profile_sha256"] = "0" * 64
    else: p["assess"]["native"]["authority"]["execution"] = True
    checked = service.workflow._verify(p, SimpleNamespace(metadata={"capability_contract": {"metadata": {}}}))
    assert checked["status"] == "NOT_VERIFIED" and checked["error"]["category"] == "SPECIALIST_VERIFICATION_FAILED"


@pytest.mark.parametrize("mutation", ["hash", "status", "error"])
def test_verification_envelope_cannot_be_forged_into_success(distinct, mutation):
    service, result = distinct
    p = child_context(service, result, "specialist_1.report")
    if mutation == "hash": p["verify"]["input_sha256"] = "0" * 64
    elif mutation == "status": p["verify"]["status"] = "NOT_VERIFIED"
    else: p["verify"]["error"] = dict(category="SPECIALIST_VERIFICATION_FAILED", exception_type="ValueError")
    with pytest.raises(ValueError):
        service.workflow._report(p)


@pytest.mark.parametrize("mutation", ["reference", "order", "profile", "authority"])
def test_combined_report_does_not_merge_or_substitute_evidence(distinct, mutation):
    service, result = distinct
    p = child_context(service, result, "report")
    if mutation == "reference": p["references"][0] = p["references"][1]
    elif mutation == "order": p["reports"].reverse()
    elif mutation == "profile": p["reports"][0]["binding"] = p["reports"][1]["binding"]
    else: p["reports"][0]["authority"]["trade_decision"] = True
    with pytest.raises(ValueError):
        service.workflow._combined_report(p)


def test_core_existing_cli_confirms_the_exact_multi_specialist_plan(tmp_path, monkeypatch):
    from ced_one.communication.intelligence_cli import interact
    monkeypatch.setenv("OPENAI_API_KEY", "offline-fixture")
    host, slots = host_inputs(tmp_path, ("NO_TRADE",))
    archive = SQLiteMissionArchive(tmp_path / "cli.sqlite")
    cap = host.capability(archive)
    session = IntelligenceSession(registry=GoalRegistry([cap]), adapter=OfflineAdapter(proposal(cap.capability_id, slots)), archive=archive)
    answers = iter(["VERSTUUR", "UITVOEREN"]); shown = []
    assert interact(session, allow_network=True, question="Beoordeel XAUUSD met de gekozen specialist.",
                    ask=lambda _: next(answers), show=shown.append) == 0
    printed = "\n".join(shown)
    assert slots["specialist_ids"] in printed and '"profile_sha256"' in printed and '"source_sha256"' in printed
    assert session.state["status"] == "COMPLETED" and EVENTS == [("evaluate", "0"), ("verify", "0")]


@pytest.mark.parametrize("source_format", ["json", "csv"])
def test_local_source_formats_preserve_files_and_bind_the_original_bytes(tmp_path, source_format):
    import hashlib
    from tests.test_analysis_mission import inputs
    from tests.test_trading_intelligence import write_source
    _, histories, _ = inputs()
    path, options = write_source(tmp_path, histories, source_format)
    before = {p: p.read_bytes() for p in tmp_path.iterdir()}
    result = LocalSpecialistSource(source_id="source", **options).read()
    assert result["source_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert (result["manifest_sha256"] is None) is (source_format == "json")
    assert set(histories) <= set(result["histories"])
    assert before == {p: p.read_bytes() for p in tmp_path.iterdir()}


@pytest.mark.parametrize("mutation", ["unregistered", "duplicate", "three", "future", "invalid_ohlc"])
def test_invalid_preflight_cannot_execute_or_silently_select_other_specialists(tmp_path, mutation):
    host, slots = host_inputs(tmp_path)
    if mutation == "unregistered": slots["specialist_ids"] = "unregistered"
    elif mutation == "duplicate": slots["specialist_ids"] = ",".join([slots["specialist_ids"].split(",")[0]]*2)
    elif mutation == "three": slots["specialist_ids"] += "," + slots["specialist_ids"].split(",")[0]
    elif mutation == "future": slots["local_time"] = "2099-01-01T00:00:00"
    else:
        path = next(iter(host.sources.values())).histories_path
        data = json.loads(path.read_text()); data["M5"][0]["high"] = 0
        path.write_text(json.dumps(data))
    with pytest.raises(IntelligenceError): host.preflight(slots)
    assert EVENTS == []
