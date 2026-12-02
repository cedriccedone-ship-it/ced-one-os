"""Synthetic evidence probe, deliberately not a second trading strategy."""
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta

import pytest

from ced_one.business_divisions.trading import market_regime as market
from ced_one.business_divisions.trading import strategy_selection as selection
from ced_one.business_divisions.trading.specialist_contracts import SpecialistAdapter, bind_specialist
from ced_one.business_divisions.trading.strategy_one_adapter import STRATEGY_ONE_ADAPTER
from tests.test_market_regime_selection import BOUNDARY, stamp, produced, payload, definition
from tests.test_analysis_mission import inputs
from ced_one.business_divisions.trading.analysis_mission import TradingAnalysisWorkflow


def normalize(profile):
    if (type(profile) is not dict or set(profile) != {"profile_id", "history_start", "condition"} or
            profile["profile_id"] != "synthetic-evidence-only" or profile["condition"] != "SOURCE_BOUND"):
        raise ValueError("Unsupported test profile; no strategy parameters.")
    return deepcopy(profile)


def requirements(profile):
    return dict(required_timeframes=["M5"], history_starts={"M5": profile["history_start"]},
                required_facts=[["M5", "volatility_range"]], assessment_conditions=[profile["condition"]])


def evaluate(value):
    assert set(value["sources"]) == {"M5"}
    assert set(value["facts"]["M5"]) == {"volatility_range"}
    assert value["binding"]["requirements"]["assessment_conditions"] == ["SOURCE_BOUND"]
    return dict(contract="test.evidence_probe.v1", status="OBSERVED", candidate=None,
                profile_sha256=value["binding"]["profile_sha256"], input_sha256=market.digest(value),
                authority=dict(market.AUTHORITY), execution=False)


def verify(result, value):
    if result != evaluate(value):
        raise ValueError("Independent probe reconstruction differs.")
    return True


PROBE = SpecialistAdapter(
    specialist_id="test.evidence_probe", specialist_version="1", adapter_version="1",
    profile_contract="test.evidence_profile.v1", evaluator_id="test.evidence_evaluator.v1",
    verifier_id="test.evidence_verifier.v1", normalize_profile=normalize,
    requirements=requirements, evaluate=evaluate, verify=verify)


def profile():
    return dict(profile_id="synthetic-evidence-only", history_start=stamp(BOUNDARY-timedelta(hours=2)),
                condition="SOURCE_BOUND")


def registered(adapter=PROBE, supplied=None):
    registry = selection.StrategyRegistry()
    key = registry.register_specialist(adapter=adapter, profile=profile() if supplied is None else supplied)
    return registry, key, registry.specialist_bindings()[key]["profile_sha256"]


def test_own_m5_evidence_is_eligible_without_top_down_or_strategy_one_conditions(monkeypatch):
    # Both H4 and H1 are absent, all other histories except M5 absent as well.
    from types import SimpleNamespace
    from ced_one.business_divisions.trading.execution import execute_factual_market_context_composition
    from ced_one.business_divisions.trading import xauusd_causal_liquidity_reversal as native
    source = payload()
    source["timeframe_histories"] = {tf: rows if tf == "M5" else []
                                     for tf, rows in source["timeframe_histories"].items()}
    bundle = execute_factual_market_context_composition(SimpleNamespace(input_payload=source,
        metadata={"capability_contract": {"metadata": {}}}))
    before = market.digest(bundle)
    def forbidden(*args, **kwargs):
        raise AssertionError("Independent specialist must never call Strategy #1")
    monkeypatch.setattr(native, "normalize_strategy_definition", forbidden)
    monkeypatch.setattr(native.XAUUSD_CAUSAL_LIQUIDITY_REVERSAL, "analyze_with_diagnostics", forbidden)
    registry, key, bound = registered()
    interpretation = market.interpret_market(bundle)
    assert interpretation["regime"] == "UNKNOWN"
    selected = selection.select_strategies(interpretation, bundle, registry)
    assert selected["eligible_registration_ids"] == [key]
    assert {c["condition"] for c in selected["assessments"][0]["checks"]} == {"DECLARED_HISTORY", "DECLARED_FACT"}
    result = registry.evaluate_specialist(key, bundle, profile_sha256=bound)
    assert result["status"] == "OBSERVED" and result["candidate"] is None
    assert registry.verify_specialist(key, result, bundle, profile_sha256=bound) == result
    assert all(v is False for v in result["authority"].values()) and result["execution"] is False
    assert market.digest(bundle) == before


def test_registry_and_profile_are_detached_deterministic_and_versioned():
    supplied = profile()
    registry, key, bound = registered(supplied=supplied)
    before = registry.entries()
    supplied["condition"] = "FORGED"
    snapshot = registry.specialist_bindings()
    snapshot[key]["profile"]["condition"] = "FORGED"
    assert registry.entries() == before
    assert registered()[0].entries() == before
    with pytest.raises(ValueError, match="Duplicate"):
        registry.register_specialist(adapter=PROBE, profile=profile())
    newer = registry.register_specialist(adapter=replace(PROBE, specialist_version="2"), profile=profile())
    assert newer != key
    changed = profile(); changed["history_start"] = stamp(BOUNDARY-timedelta(hours=1))
    changed_key = registry.register_specialist(adapter=PROBE, profile=changed)
    assert changed_key != key
    assert registry.specialist_bindings()[changed_key]["profile_sha256"] != bound
    assert registry.specialist_bindings()[changed_key]["configuration_sha256"] != before[0]["specialist_binding"]["configuration_sha256"]


@pytest.mark.parametrize("field,value", [
    ("specialist_id", ""), ("specialist_version", ""), ("adapter_version", ""),
    ("profile_contract", ""), ("evaluator_id", ""), ("verifier_id", ""),
    ("evaluate", None), ("verify", None), ("requirements", None), ("normalize_profile", None),
    ("verify", evaluate), ("verifier_id", PROBE.evaluator_id),
])
def test_invalid_owner_contracts_rejected_without_partial_registration(field, value):
    registry = selection.StrategyRegistry()
    with pytest.raises(ValueError):
        registry.register_specialist(adapter=replace(PROBE, **{field: value}), profile=profile())
    assert registry.entries() == [] and registry.specialist_bindings() == {}


@pytest.mark.parametrize("change", [
    {"required_timeframes": []}, {"required_timeframes": ["M5", "M5"]},
    {"required_timeframes": ["H2"]}, {"history_starts": {}},
    {"history_starts": {"M5": "invalid"}}, {"required_facts": [["H4", "market_structure"]]},
    {"required_facts": [["M5", "unknown_detector"]]},
    {"required_facts": [["M5", "volatility_range"], ["M5", "volatility_range"]]},
    {"assessment_conditions": []}, {"assessment_conditions": ["A", "A"]},
    {"assessment_conditions": [False]}, {"authority": {"execution": True}},
])
def test_invalid_requirements_are_not_silently_normalized(change):
    adapter = replace(PROBE, requirements=lambda p: {**requirements(p), **change})
    registry = selection.StrategyRegistry()
    with pytest.raises(ValueError):
        registry.register_specialist(adapter=adapter, profile=profile())
    assert registry.entries() == []


def test_same_version_cannot_change_native_owners():
    registry, *_ = registered()
    with pytest.raises(ValueError, match="conflicting"):
        registry.register_specialist(adapter=replace(PROBE, verifier_id="test.other.v1"), profile=profile())


@pytest.mark.parametrize("variant", ["missing", "too_long", "future_start", "profile_mismatch", "tampered_source"])
def test_evidence_and_profile_gates_fail_closed_before_evaluator(variant):
    calls = []
    adapter = replace(PROBE, evaluate=lambda value: calls.append(value))
    p = profile(); bundle = produced()
    if variant == "missing":
        bundle = produced(missing="M5")
    elif variant == "too_long":
        p["history_start"] = stamp(BOUNDARY-timedelta(days=365))
    elif variant == "future_start":
        p["history_start"] = stamp(BOUNDARY+timedelta(minutes=5))
    elif variant == "tampered_source":
        bundle = deepcopy(bundle)
        bundle["evidence"]["sources"]["M5"]["approved_candle_history"][-1]["close"] += 1
    registry, key, bound = registered(adapter, p)
    with pytest.raises(ValueError):
        registry.evaluate_specialist(key, bundle, profile_sha256="0"*64 if variant == "profile_mismatch" else bound)
    assert calls == []


@pytest.mark.parametrize("mutation", ["profile", "status", "execution", "risk", "extra_authority", "input"])
def test_verifier_rejects_substituted_results(mutation):
    registry, key, bound = registered()
    bundle = produced()
    result = registry.evaluate_specialist(key, bundle, profile_sha256=bound)
    if mutation == "profile": result["profile_sha256"] = "0" * 64
    elif mutation == "status": result["status"] = "TRADE"
    elif mutation == "execution": result["execution"] = True
    elif mutation == "risk": result["authority"]["financial_risk"] = True
    elif mutation == "extra_authority": result["authority"]["broker_orders"] = False
    else: result["input_sha256"] = "0" * 64
    with pytest.raises(ValueError):
        registry.verify_specialist(key, result, bundle, profile_sha256=bound)


def test_failed_or_nonboolean_verification_never_passes():
    for rejected in (False, None, 1, "PASS"):
        registry, key, bound = registered(replace(PROBE, verify=lambda r, v: rejected))
        result = registry.evaluate_specialist(key, produced(), profile_sha256=bound)
        with pytest.raises(ValueError, match="explicitly pass"):
            registry.verify_specialist(key, result, produced(), profile_sha256=bound)


def test_required_facts_are_not_strategy_one_usable_projection():
    # M1 facts are deliberately omitted by the old top-down interpretation; an
    # independent specialist can explicitly require their native envelopes.
    adapter = replace(PROBE, requirements=lambda p: dict(required_timeframes=["M1"],
        history_starts={"M1": stamp(BOUNDARY-timedelta(minutes=24))},
        required_facts=[["M1", "volatility_range"]], assessment_conditions=["SOURCE_BOUND"]))
    registry, key, _ = registered(adapter)
    bundle = produced(); interpretation = market.interpret_market(bundle)
    assert interpretation["timeframes"]["M1"]["facts"] == {}
    assert selection.select_strategies(interpretation, bundle, registry)["eligible_registration_ids"] == [key]


def test_mixed_registry_preserves_each_specialists_own_eligibility():
    registry, probe, _ = registered()
    native = selection.register_strategy_one(registry, definition("SHORT"))
    bundle = produced()
    selected = selection.select_strategies(market.interpret_market(bundle), bundle, registry)
    by_id = {r["registration_id"]: r for r in selected["assessments"]}
    assert by_id[probe]["eligibility"] == "ELIGIBLE"
    assert by_id[native]["eligibility"] == "INELIGIBLE"
    assert selected["eligible_registration_ids"] == [probe]
    selected["assessments"][0]["eligibility"] = "FORGED"
    with pytest.raises(ValueError):
        selection.validate_strategy_selection(selected, market.interpret_market(bundle), bundle, registry)


def test_strategy_one_adapter_is_explicit_and_cannot_bypass_legacy_gates():
    _, _, profiles = inputs()
    workflow = TradingAnalysisWorkflow(profiles)
    key = next(iter(workflow.profiles))
    binding = workflow.registry.specialist_bindings()[key]
    assert binding == bind_specialist(STRATEGY_ONE_ADAPTER, profiles[0])
    assert set(binding["requirements"]["required_timeframes"]) == {"H4", "H1", "M15", "M5", "M1"}
    assert "T1" in binding["requirements"]["assessment_conditions"]
    assert workflow.binding["specialists"][key] == binding
    with pytest.raises(ValueError, match="compatibility"):
        selection.StrategyRegistry().register_specialist(adapter=STRATEGY_ONE_ADAPTER, profile=profiles[0])
    bad = deepcopy(profiles[0]); bad["strategy_definition"]["direction"] = "SHORT"
    registry = selection.StrategyRegistry()
    with pytest.raises(ValueError, match="mismatch"):
        selection.register_strategy_one(registry, profiles[0]["strategy_definition"], profile=bad)
    assert registry.entries() == []


def test_unbound_legacy_descriptors_cannot_evaluate():
    registry = selection.StrategyRegistry()
    key = selection.register_strategy_one(registry, definition())
    with pytest.raises(ValueError, match="no bound"):
        registry.evaluate_specialist(key, produced(), profile_sha256="0"*64)


@pytest.mark.parametrize("tf", ["D1", "M30", "M1"])
def test_non_strategy_one_timeframes_can_define_the_entire_domain(tf):
    from ced_one.business_divisions.trading.causal_snapshot_availability import VALID_TIMEFRAME_DURATIONS
    adapter = replace(PROBE, requirements=lambda p: dict(required_timeframes=[tf],
        history_starts={tf: stamp(BOUNDARY-24*VALID_TIMEFRAME_DURATIONS[tf])},
        required_facts=[], assessment_conditions=["SOURCE_BOUND"]))
    registry, key, _ = registered(adapter)
    bundle = produced(missing="H4")
    selected = selection.select_strategies(market.interpret_market(bundle), bundle, registry)
    assert selected["eligible_registration_ids"] == [key]
    assert len(selected["assessments"][0]["checks"]) == 1


def test_missing_declared_fact_prevents_dispatch_but_not_unrelated_facts():
    adapter = replace(PROBE, requirements=lambda p: dict(required_timeframes=["H1"],
        history_starts={"H1": stamp(BOUNDARY-timedelta(hours=24))},
        required_facts=[["H1", "market_structure"]], assessment_conditions=["SOURCE_BOUND"]))
    registry, key, bound = registered(adapter)
    bundle = produced("unresolved")
    selected = selection.select_strategies(market.interpret_market(bundle), bundle, registry)
    checks = selected["assessments"][0]["checks"]
    assert checks[0]["status"] == "PASS" and checks[1]["status"] == "UNKNOWN"
    assert selected["decision"] == "UNKNOWN"
    with pytest.raises(ValueError, match="insufficient"):
        registry.evaluate_specialist(key, bundle, profile_sha256=bound)


def test_causal_input_ignores_unclosed_future_price_changes():
    registry, key, bound = registered()
    results = [registry.evaluate_specialist(key, produced(incomplete_close=price), profile_sha256=bound)
               for price in (100.0, 100000.0)]
    # Native snapshots retain rejected-input diagnostics, so full input hashes
    # may differ. The approved candle history and usable factual values may not.
    from ced_one.business_divisions.trading.specialist_contracts import specialist_input
    views = [specialist_input(registry.specialist_bindings()[key], produced(incomplete_close=price))
             for price in (100.0, 100000.0)]
    assert views[0]["sources"]["M5"]["approved_candle_history"] == views[1]["sources"]["M5"]["approved_candle_history"]
    assert views[0]["facts"]["M5"]["volatility_range"]["authoritative_result"] == views[1]["facts"]["M5"]["volatility_range"]["authoritative_result"]
    assert [r["status"] for r in results] == ["OBSERVED", "OBSERVED"]


def test_normalized_native_version_and_profile_mutations_rejected():
    _, _, profiles = inputs()
    workflow = TradingAnalysisWorkflow(profiles)
    normalized = deepcopy(next(iter(workflow.profiles.values())))
    normalized["native_versions"]["forged"] = "1"
    with pytest.raises(ValueError, match="version binding"):
        bind_specialist(STRATEGY_ONE_ADAPTER, normalized)
    # External workflow input retains the original strict three-field interface.
    with pytest.raises(ValueError):
        TradingAnalysisWorkflow(list(workflow.profiles.values()))


def test_registry_copy_retains_bound_host_owners_and_detached_profiles():
    original, key, bound = registered()
    copied = deepcopy(original)
    bundle = produced()
    assert copied.entries() == original.entries()
    assert copied.evaluate_specialist(key, bundle, profile_sha256=bound) == original.evaluate_specialist(key, bundle, profile_sha256=bound)


def test_non_idempotent_profile_owner_is_rejected_at_registration():
    adapter = replace(PROBE, normalize_profile=lambda p: {**p, "counter": p.get("counter", 0) + 1})
    registry = selection.StrategyRegistry()
    with pytest.raises(ValueError, match="stable on rebinding"):
        registry.register_specialist(adapter=adapter, profile=profile())
    assert registry.entries() == []


def test_verifier_cannot_mutate_the_result_returned_to_the_caller():
    def mutating_verifier(result, value):
        verify(result, value)
        result["authority"]["execution"] = True
        return True
    registry, key, bound = registered(replace(PROBE, verify=mutating_verifier))
    result = registry.evaluate_specialist(key, produced(), profile_sha256=bound)
    checked = registry.verify_specialist(key, result, produced(), profile_sha256=bound)
    assert checked == result and checked["authority"]["execution"] is False
