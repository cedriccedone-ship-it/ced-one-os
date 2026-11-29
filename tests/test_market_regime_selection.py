"""Small native factual producers; no strategy replay or historical datasets."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from types import SimpleNamespace

import pytest

from ced_one.business_divisions.trading.execution import execute_factual_market_context_composition
from ced_one.business_divisions.trading import market_regime as market
from ced_one.business_divisions.trading import strategy_selection as selection
from ced_one.business_divisions.trading import xauusd_causal_liquidity_reversal as native
from ced_one.business_divisions.trading.causal_snapshot_availability import VALID_TIMEFRAME_DURATIONS

BOUNDARY = datetime(2025, 6, 3, tzinfo=timezone.utc)
TREND = [(110, 104), (115, 106), (112, 102), (118, 108),
         (114, 105), (120, 110), (116, 108), (119, 112)]
CONTRACTION = [(110, 100), (120, 105), (112, 95), (118, 104),
               (111, 98), (116, 106), (112, 101), (113, 109)]


def stamp(value):
    return value.isoformat().replace("+00:00", "Z")


def payload(kind="trend", *, missing=None, incomplete_close=None):
    histories = {}
    for tf, duration in VALID_TIMEFRAME_DURATIONS.items():
        pattern = CONTRACTION if kind == "range" and tf in {"H4", "H1"} else TREND
        values = [(120, 90)] * 16 + pattern
        if kind == "unresolved" and tf in {"H4", "H1"}:
            values = [(110, 100)] * 24
        rows = []
        for i, (high, low) in enumerate(values):
            close = (high + low) / 2
            rows.append({"timestamp": stamp(BOUNDARY - (24-i)*duration),
                         "open": close, "high": float(high), "low": float(low), "close": close})
        if kind == "short" or kind == "correction" and tf == "H1":
            for row in rows:
                row.update(open=230-row["open"], high=230-row["low"],
                           low=230-row["high"], close=230-row["close"])
        if kind == "breakout" and tf == "H4":
            rows[-1].update(open=118.0, high=123.0, low=114.0, close=122.0)
        if kind == "stale" and tf == "M1":
            rows.pop()
        if kind == "gap" and tf == "M1":
            rows.pop(10)
        if incomplete_close is not None:
            rows.append({"timestamp": stamp(BOUNDARY), "open": incomplete_close,
                         "high": incomplete_close+1, "low": incomplete_close-1, "close": incomplete_close})
        histories[tf] = [] if tf == missing else rows
    return {"symbol": "XAUUSD", "requested_evaluation_timestamp": stamp(BOUNDARY),
            "timeframe_histories": histories}


@lru_cache(maxsize=16)
def produced(kind="trend", missing=None, incomplete_close=None):
    return execute_factual_market_context_composition(SimpleNamespace(
        input_payload=payload(kind, missing=missing, incomplete_close=incomplete_close),
        metadata={"capability_contract": {"metadata": {}}}))


def definition(direction="LONG"):
    return {"contract": native.DEFINITION_CONTRACT, "strategy_id": native.STRATEGY_ID,
            "strategy_version": native.STRATEGY_VERSION, "rule_version": native.RULE_VERSION,
            "instrument": "XAUUSD", "direction": direction,
            "configuration": {
                "history_starts": {tf: stamp(BOUNDARY - 24 * VALID_TIMEFRAME_DURATIONS[tf])
                                   for tf in native.TIMEFRAMES},
                "founding_start": stamp(BOUNDARY), "founding_end": stamp(BOUNDARY+timedelta(hours=1)),
                "windows_seconds": {"E1": 1800, "R1": 900, "K1": 900, "RT1": 900, "T1": 300},
                "order_block": {}, "liquidity": {}, "displacement": {}, "fvg": {}}}


@pytest.mark.parametrize("kind,regime,direction", [
    ("trend", "TREND", "LONG"), ("short", "TREND", "SHORT"),
    ("correction", "CORRECTION", "LONG"), ("breakout", "POSSIBLE_BREAKOUT", "LONG"),
    ("range", "RANGE", None), ("unresolved", "UNKNOWN", None),
])
def test_real_native_facts_produce_explicit_distinct_regimes(kind, regime, direction):
    bundle = produced(kind)
    result = market.interpret_market(bundle)
    assert (result["regime"], result["direction"]) == (regime, direction), result["reasons"]
    assert result["requested_evaluation_timestamp"] == stamp(BOUNDARY)
    assert result["authority"] == native.AUTHORITY and result["execution"] is False
    assert market.validate_market_interpretation(result, bundle) == result
    assert result["timeframes"]["M1"]["facts"] == {}
    assert result["timeframes"]["M1"]["entry_assessment"] == "STRATEGY_ONLY"


def test_missing_primary_is_unknown_while_supplemental_does_not_override():
    assert market.interpret_market(produced(missing="M1"))["regime"] == "UNKNOWN"
    result = market.interpret_market(produced(missing="D1"))
    assert result["regime"] == "TREND"
    assert any(u["timeframe"] == "D1" and u["role"] == "SUPPLEMENTAL_ONLY" for u in result["uncertainties"])


@pytest.mark.parametrize("kind", ["stale", "gap"])
def test_stale_or_gapped_primary_evidence_is_not_current_market_context(kind):
    result = market.interpret_market(produced(kind))
    assert result["regime"] == "UNKNOWN"
    assert result["reasons"] == ["MISSING_STALE_OR_GAPPED_PRIMARY_SOURCE"]


def test_incomplete_candle_prices_never_enter_the_interpretation():
    a = market.interpret_market(produced(incomplete_close=100.0))
    b = market.interpret_market(produced(incomplete_close=10000.0))
    assert a == b


@pytest.mark.parametrize("changed", ["source", "context", "envelope", "composition", "authority"])
def test_native_content_and_cross_binding_tampering_fails(changed):
    bundle = deepcopy(produced())
    if changed == "source":
        bundle["evidence"]["sources"]["H4"]["approved_candle_history"][-1]["close"] += 1
    elif changed == "context":
        bundle["evidence"]["factual_context"]["requested_evaluation_timestamp"] = "2025-06-04T00:00:00Z"
    elif changed == "envelope":
        bundle["evidence"]["factual_envelopes"]["H4"]["market_structure"]["authoritative_result"]["structure_state"] = "bearish_structure"
    elif changed == "composition":
        bundle["composition"]["composition_state"] = "COMPLETE"
        bundle["composition"]["symbol"] = "EURUSD"
    else:
        bundle["evidence"]["factual_context"]["metadata"]["execution_output"] = True
    with pytest.raises(ValueError):
        market.interpret_market(bundle)


def test_interpretation_and_registry_detach_from_originals_and_reject_rehashed_forgery():
    bundle = deepcopy(produced())
    before = deepcopy(bundle)
    result = market.interpret_market(bundle)
    assert bundle == before
    result["regime"] = "RANGE"
    result["interpretation_id"] = "market_interpretation_" + market.digest(
        {k: v for k, v in result.items() if k != "interpretation_id"})
    with pytest.raises(ValueError):
        market.validate_market_interpretation(result, bundle)
    registry = selection.StrategyRegistry()
    supplied = definition()
    selection.register_strategy_one(registry, supplied)
    snapshot = registry.entries()
    supplied["direction"] = "SHORT"
    snapshot[0]["accepted_regimes"].append("UNKNOWN")
    assert registry.entries()[0]["direction"] == "LONG"
    assert "UNKNOWN" not in registry.entries()[0]["accepted_regimes"]


@pytest.mark.parametrize("kind,direction,eligibility,decision", [
    ("trend", "LONG", "ELIGIBLE", "ELIGIBLE_STRATEGY"),
    ("trend", "SHORT", "INELIGIBLE", "NO_TRADE"),
    ("range", "LONG", "INELIGIBLE", "NO_TRADE"),
    ("unresolved", "LONG", "UNKNOWN", "UNKNOWN"),
])
def test_selector_has_three_states_without_executing_native_strategy(monkeypatch, kind, direction, eligibility, decision):
    def forbidden(*args, **kwargs):
        raise AssertionError("Eligibility must precede all native strategy assessment")
    monkeypatch.setattr(native.XAUUSD_CAUSAL_LIQUIDITY_REVERSAL, "analyze", forbidden)
    registry = selection.StrategyRegistry()
    registration_id = selection.register_strategy_one(registry, definition(direction))
    bundle = produced(kind)
    interpretation = market.interpret_market(bundle)
    result = selection.select_strategies(interpretation, bundle, registry)
    assert result["decision"] == decision
    assert result["assessments"][0]["eligibility"] == eligibility
    assert result["eligible_registration_ids"] == ([registration_id] if eligibility == "ELIGIBLE" else [])
    assert result["authority"] == native.AUTHORITY and result["execution"] is False
    assert selection.validate_strategy_selection(result, interpretation, bundle, registry) == result


def test_native_history_gap_remains_unknown_and_future_founding_is_ineligible():
    bundle = produced()
    interpretation = market.interpret_market(bundle)
    registry = selection.StrategyRegistry()
    supplied = definition()
    supplied["configuration"]["history_starts"]["M1"] = stamp(BOUNDARY-timedelta(minutes=25))
    selection.register_strategy_one(registry, supplied)
    result = selection.select_strategies(interpretation, bundle, registry)
    assert result["decision"] == "UNKNOWN"
    assert "MISSING_CONFIGURED_NATIVE_HISTORY" in result["assessments"][0]["reasons"]
    registry = selection.StrategyRegistry()
    supplied = definition()
    supplied["configuration"]["founding_start"] = stamp(BOUNDARY+timedelta(minutes=1))
    selection.register_strategy_one(registry, supplied)
    assert selection.select_strategies(interpretation, bundle, registry)["decision"] == "NO_TRADE"


def test_no_registered_strategies_is_unknown_and_selector_rejects_output_mutation():
    bundle = produced()
    interpretation = market.interpret_market(bundle)
    registry = selection.StrategyRegistry()
    assert selection.select_strategies(interpretation, bundle, registry)["decision"] == "UNKNOWN"
    selection.register_strategy_one(registry, definition())
    result = selection.select_strategies(interpretation, bundle, registry)
    result["authority"]["execution"] = True
    with pytest.raises(ValueError):
        selection.validate_strategy_selection(result, interpretation, bundle, registry)


def test_generic_registration_requires_explicit_bounded_requirements():
    registry = selection.StrategyRegistry()
    # Test-only descriptor demonstrates the reusable registry without installing
    # or declaring a second strategy validated in the product.
    registry.register(strategy_id="test_descriptor", strategy_version="fixture", direction="LONG",
        accepted_regimes=("TREND",), required_timeframes=("H4", "H1"),
        required_facts=(("H4", "market_structure"),), design_scope="Test only",
        invalidations=("Opposing structure",), evidence_requirements=("Native sources",))
    assert registry.entries()[0]["validation_status"] == "RESEARCH_ONLY_NOT_INDEPENDENTLY_VALIDATED"
    with pytest.raises(TypeError):
        registry.register(strategy_id="test_descriptor", future_returns=[10])
