"""Versioned, conservative interpretation of the native factual composition.

These rules are implementation choices for the bounded analysis mission, not a
reconstruction of the unavailable original blueprint or evidence of an edge.
No detector, strategy, entry, risk gate, or execution permission is changed.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json

from .causal_snapshot_availability import validate_source, VALID_TIMEFRAME_DURATIONS
from .causal_multi_timeframe_context import validate_source_context
from .causal_factual_intelligence_envelope import validate_factual_envelope, envelope_reference
from .causal_factual_multi_timeframe_context import (
    validate_factual_context, TIMEFRAME_ORDER, CAPABILITY_ORDER,
)
from .factual_market_context_composition import validate_factual_composition
from .validation import parse_timestamp

CONTRACT = "trading.market_regime_interpretation.v1"
RULE_VERSION = "conservative_top_down_v1"
PRIMARY_TIMEFRAMES = ("H4", "H1", "M15", "M5", "M1")
REGIMES = frozenset({"TREND", "CORRECTION", "RANGE", "POSSIBLE_BREAKOUT", "UNKNOWN"})
AUTHORITY = {"trade_decision": False, "financial_risk": False, "execution": False}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def validate_market_bundle(bundle):
    """Validate native artifacts and every connection without replaying detectors.

Content bindings establish integrity, not independent provider authenticity.
The Mission Control producer remains responsible for native execution.
"""
    try:
        if type(bundle) is not dict or set(bundle) != {"composition", "evidence"}:
            raise ValueError("Expected the complete native composition bundle.")
        evidence = bundle["evidence"]
        if type(evidence) is not dict or set(evidence) != {
            "sources", "source_context", "factual_envelopes", "factual_context",
        }:
            raise ValueError("Expected original sources, contexts and factual envelopes.")
        sources, matrix = evidence["sources"], evidence["factual_envelopes"]
        if set(sources) != set(TIMEFRAME_ORDER) or set(matrix) != set(TIMEFRAME_ORDER):
            raise ValueError("Exactly seven native timeframe slots are required.")
        context = validate_factual_context(evidence["factual_context"])
        source_context = validate_source_context(evidence["source_context"])
        boundary = parse_timestamp(context["requested_evaluation_timestamp"])

        def bound(artifact):
            metadata = artifact["metadata"]
            if (artifact["symbol"] != "XAUUSD" or
                    parse_timestamp(artifact["requested_evaluation_timestamp"]) != boundary):
                raise ValueError("Native artifact symbol or economic boundary mismatch.")
            if (metadata.get("authority_scope") != "read_only" or
                    metadata.get("observation_only") is not True or
                    any(metadata.get(k) is not False for k in (
                        "advisory_output", "strategy_output", "execution_output"))):
                raise ValueError("Native factual authority must remain read-only.")

        bound(context)
        bound(source_context)
        if context["source_context_id"] != source_context["context_id"]:
            raise ValueError("Factual/source context binding mismatch.")
        fields = ("timeframe", "requested_evaluation_timestamp", "effective_causal_cutoff",
                  "source_snapshot_id", "source_availability", "availability_reason", "completion_state")
        for tf in TIMEFRAME_ORDER:
            source = validate_source(sources[tf])
            bound(source)
            if source["timeframe"] != tf or source["source_availability"] == "INVALID":
                raise ValueError("Invalid native source slot.")
            if source_context["timeframes"][tf] != {k: source[k] for k in fields}:
                raise ValueError("Source/context descriptor mismatch.")
            slot = context["timeframes"][tf]
            if (any(slot[k] != source[k] for k in (
                    "source_snapshot_id", "effective_causal_cutoff", "source_availability")) or
                    slot["source_completion_state"] != source["completion_state"]):
                raise ValueError("Factual context source binding mismatch.")
            if set(matrix[tf]) != set(CAPABILITY_ORDER):
                raise ValueError("Exactly ten native capability envelopes are required.")
            for name in CAPABILITY_ORDER:
                envelope = validate_factual_envelope(matrix[tf][name], source_context["timeframes"][tf])
                bound(envelope)
                if (envelope["timeframe"] != tf or envelope["capability"]["name"] != name or
                        envelope["context_id"] != source_context["context_id"] or
                        envelope["factual_availability"] == "INVALID" or
                        envelope_reference(envelope) != slot["factual_capabilities"][name]):
                    raise ValueError("Native envelope/content reference mismatch.")
        composition = validate_factual_composition(bundle["composition"], context)
        bound(composition)
        canonical(bundle)
        return bundle
    except (KeyError, TypeError, AttributeError, IndexError) as exc:
        raise ValueError("Malformed native market bundle.") from exc


_FIELDS = {
    "market_structure": ("structure_state", "latest_swing_high", "latest_swing_low",
        "latest_high_relationship", "latest_low_relationship", "continuation_break_candidate",
        "continuation_break_confirmed", "reversal_break_candidate", "reversal_break_confirmed",
        "broken_anchor_type", "broken_anchor_timestamp", "broken_anchor_price", "confirmation_timestamp"),
    "volatility_range": ("volatility_state", "range_state", "volatility_trend", "gap_state"),
    "liquidity_intelligence": ("liquidity_levels",),
    "liquidity_events": ("liquidity_events",),
    "order_block_intelligence": ("order_blocks",),
    "displacement_intelligence": ("displacement_events",),
    "fvg_imbalance_intelligence": ("fair_value_gaps",),
}


def _claim(envelope, tf, name):
    completed = envelope["provenance"]["execution_progress"]["terminal"] == "COMPLETED"
    usable = completed and envelope["factual_availability"] in {"AVAILABLE_PRESENT", "AVAILABLE_ABSENT"}
    # A completed structure owner explicitly retains measured pivots even when
    # its *direction* is unresolved. Preserve that distinction for the narrow
    # contraction rule below; failed detector results are never consumed.
    measured_structure = (completed and name == "market_structure" and
                          envelope["availability_reason"] == "unresolved_or_insufficient_structure")
    result = envelope["authoritative_result"] if usable or measured_structure else None
    value = {k: deepcopy(result.get(k)) for k in _FIELDS[name]} if result else None
    if value is not None and name == "market_structure":
        value["confirmed_high_count"] = len(result.get("evidence", {}).get("swing_highs", []))
        value["confirmed_low_count"] = len(result.get("evidence", {}).get("swing_lows", []))
    return {
        "availability": envelope["factual_availability"], "reason": envelope["availability_reason"],
        "usable": usable, "value": value,
        "provenance": {"locator": f"evidence.factual_envelopes.{tf}.{name}.authoritative_result",
            "envelope_content_fingerprint": envelope_reference(envelope)["content_fingerprint"],
            "authoritative_result_id": envelope["authoritative_result_id"],
            "source_snapshot_id": envelope["source_snapshot_id"],
            "effective_causal_cutoff": envelope["effective_causal_cutoff"],
            "capability": deepcopy(envelope["capability"])},
    }


def _direction(structure):
    return {"bullish_structure": "LONG", "bearish_structure": "SHORT"}.get(structure.get("structure_state"))


def _contracting(frame):
    """Positive measured contraction, never 'unknown means range'."""
    structure = frame["facts"]["market_structure"]["value"] or {}
    volatility = frame["facts"]["volatility_range"]
    return (structure.get("confirmed_high_count", 0) >= 2 and
            structure.get("confirmed_low_count", 0) >= 2 and
            structure.get("latest_high_relationship") == "LH" and
            structure.get("latest_low_relationship") == "HL" and
            volatility["usable"] and volatility["value"].get("range_state") == "compressed" and
            not any(structure.get(k) for k in ("continuation_break_candidate",
                "continuation_break_confirmed", "reversal_break_candidate", "reversal_break_confirmed")))


def _classify(frames):
    """Fixed precedence; explicit contradiction wins over a directional label."""
    h4, h1 = (frames[tf]["facts"]["market_structure"]["value"] or {} for tf in ("H4", "H1"))
    if any(not frames[tf]["source_current"] or not frames[tf]["history_contiguous"]
           for tf in PRIMARY_TIMEFRAMES):
        return "UNKNOWN", None, "MISSING_STALE_OR_GAPPED_PRIMARY_SOURCE"
    if not h4 or not h1:
        return "UNKNOWN", None, "MISSING_H4_OR_H1_STRUCTURE_EVIDENCE"
    if h4.get("reversal_break_candidate") or h4.get("reversal_break_confirmed"):
        return "UNKNOWN", None, "H4_REVERSAL_CONFLICT_REQUIRES_RESOLUTION"
    if h1.get("reversal_break_candidate") or h1.get("reversal_break_confirmed"):
        return "UNKNOWN", None, "H1_REVERSAL_CONFLICT_REQUIRES_RESOLUTION"
    if _contracting(frames["H4"]) and _contracting(frames["H1"]):
        return "RANGE", None, "CONFIRMED_NESTED_PIVOT_CONTRACTION_AND_COMPRESSED_RANGES"
    direction, child = _direction(h4), _direction(h1)
    if direction is None or child is None:
        return "UNKNOWN", None, "UNRESOLVED_H4_OR_H1_DIRECTION"
    if direction != child:
        anchor = h4.get("latest_swing_low" if direction == "LONG" else "latest_swing_high")
        price = anchor.get("low" if direction == "LONG" else "high") if anchor else None
        close = frames["H1"]["latest_close"]
        intact = price is not None and close is not None and (
            close > float(price) if direction == "LONG" else close < float(price))
        if intact:
            return "CORRECTION", direction, "OPPOSING_H1_STRUCTURE_WITHIN_H4_ANCHOR"
        return "UNKNOWN", None, "H1_OPPOSITION_OUTSIDE_H4_ANCHOR"
    if h4.get("continuation_break_candidate") or h4.get("continuation_break_confirmed"):
        return "POSSIBLE_BREAKOUT", direction, "H4_CONTINUATION_BREAK_WITH_ALIGNED_H1"
    return "TREND", direction, "ALIGNED_CONFIRMED_H4_H1_STRUCTURE"


def interpret_market(bundle):
    """Interpret a validated point-in-time bundle; never execute an assessment."""
    validate_market_bundle(bundle)
    evidence = bundle["evidence"]
    boundary = parse_timestamp(bundle["composition"]["requested_evaluation_timestamp"])
    frames, uncertainties = {}, []
    for tf in TIMEFRAME_ORDER:
        source = evidence["sources"][tf]
        cutoff = source["effective_causal_cutoff"]
        current = source["source_availability"] == "AVAILABLE" and cutoff is not None and (
            boundary - parse_timestamp(cutoff) < VALID_TIMEFRAME_DURATIONS[tf])
        # M1 is data availability only here: native strategies own entry meaning.
        names = () if tf == "M1" else _FIELDS
        facts = {name: _claim(evidence["factual_envelopes"][tf][name], tf, name) for name in names}
        rows = source["approved_candle_history"]
        contiguous = bool(rows) and all(
            parse_timestamp(right["timestamp"]) - parse_timestamp(left["timestamp"]) == VALID_TIMEFRAME_DURATIONS[tf]
            for left, right in zip(rows, rows[1:]))
        frames[tf] = {
            "role": "PRIMARY" if tf in PRIMARY_TIMEFRAMES else "SUPPLEMENTAL_ONLY",
            "source_current": bool(current), "source_availability": source["source_availability"],
            "history_contiguous": contiguous,
            "source_snapshot_id": source["source_snapshot_id"], "effective_causal_cutoff": cutoff,
            "latest_close": float(rows[-1]["close"]) if rows else None, "facts": facts,
            "entry_assessment": "STRATEGY_ONLY" if tf == "M1" else "NOT_AN_ENTRY_SIGNAL",
        }
        if not current:
            uncertainties.append({"timeframe": tf, "reason": "SOURCE_MISSING_OR_STALE", "role": frames[tf]["role"]})
        if rows and not contiguous:
            uncertainties.append({"timeframe": tf, "reason": "SOURCE_HISTORY_GAP", "role": frames[tf]["role"]})
        for name, claim in facts.items():
            if not claim["usable"]:
                uncertainties.append({"timeframe": tf, "capability": name, "reason": claim["reason"],
                                      "role": frames[tf]["role"]})
    regime, direction, reason = _classify(frames)
    h4 = frames["H4"]["facts"]["market_structure"]["value"] or {}
    anchor_key = "latest_swing_low" if direction == "LONG" else "latest_swing_high"
    scenario = {
        "status": "CONDITIONAL_CONTEXT_ONLY" if direction else "UNKNOWN",
        "h1_relation": "OPPOSED_WITHIN_H4_ANCHOR" if regime == "CORRECTION" else
                       "ALIGNED" if regime in {"TREND", "POSSIBLE_BREAKOUT"} else "UNRESOLVED_OR_CONTRACTING",
        "invalidation": {"condition": "COMPLETED_H1_CLOSE_THROUGH_H4_ANCHOR",
                         "anchor": deepcopy(h4.get(anchor_key)), "direction": direction} if direction else None,
        "zone_source": "timeframes.H1.facts.order_block_intelligence",
        "limitations": "Context hypothesis only; native strategy owns its exact setup and invalidation rules.",
    }
    result = {
        "contract": CONTRACT, "rule_version": RULE_VERSION, "symbol": "XAUUSD",
        "requested_evaluation_timestamp": bundle["composition"]["requested_evaluation_timestamp"],
        "regime": regime, "direction": direction, "reasons": [reason],
        "primary_timeframe_order": list(PRIMARY_TIMEFRAMES), "timeframes": frames,
        "h1_scenario": scenario, "uncertainties": uncertainties,
        "provenance": {"bundle_sha256": digest(bundle),
            "composition_id": bundle["composition"]["composition_id"],
            "factual_context_id": evidence["factual_context"]["factual_context_id"],
            "source_context_id": evidence["source_context"]["context_id"],
            "source_authenticity": "NOT_INDEPENDENTLY_VERIFIED"},
        "authority": dict(AUTHORITY), "execution": False,
        "limitations": ["Deterministic interpretation; no demonstrated trading edge.",
            "Resolved H4/H1 direction and current contiguous primary sources are new conservative product-layer requirements, not native Strategy #1 rules.",
            "D1 and M30 are supplemental and cannot override the primary chain.",
            "M1 creates no independent entry signal; missing lower-timeframe facts remain visible."],
    }
    return {"interpretation_id": "market_interpretation_" + digest(result), **result}


def validate_market_interpretation(result, bundle):
    expected = interpret_market(bundle)
    if canonical(result) != canonical(expected):
        raise ValueError("Market interpretation differs from native evidence or versioned rules.")
    return deepcopy(result)
