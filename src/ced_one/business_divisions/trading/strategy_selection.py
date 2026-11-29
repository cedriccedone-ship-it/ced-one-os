"""Host-owned strategy eligibility; no optimization, setup, or order authority.

The registry describes analysis compatibility. ELIGIBLE means the native owner
may assess its unchanged rules, never that an entry or a profitable trade exists.
"""
from __future__ import annotations

from copy import deepcopy
import json

from .market_regime import (
    AUTHORITY, PRIMARY_TIMEFRAMES, REGIMES, canonical, digest, validate_market_interpretation,
)
from .validation import parse_timestamp
from .causal_snapshot_availability import VALID_TIMEFRAME_DURATIONS

CONTRACT = "trading.strategy_selection.v1"
RULE_VERSION = "explicit_strategy_eligibility_v1"


class StrategyRegistry:
    """Detached, deterministic registrations supplied by trusted host code.

No registry is built from user prose, performance rankings, or previous mission
results. New registrations cannot claim independent validation in this version.
"""
    def __init__(self):
        self._entries: dict[str, str] = {}

    def register(self, *, strategy_id, strategy_version, direction, accepted_regimes,
                 required_timeframes, required_facts, design_scope, invalidations,
                 evidence_requirements, native_definition=None):
        if not all(type(v) is str and v.strip() for v in (
                strategy_id, strategy_version, design_scope)):
            raise ValueError("Strategy identity/version and design scope must be explicit.")
        if direction not in {"LONG", "SHORT"}:
            raise ValueError("Strategy analysis direction must be explicit.")
        regimes, timeframes = tuple(accepted_regimes), tuple(required_timeframes)
        facts = tuple(tuple(item) for item in required_facts)
        if (not regimes or not set(regimes) <= REGIMES - {"UNKNOWN"} or
                len(set(regimes)) != len(regimes) or
                not timeframes or not set(timeframes) <= set(PRIMARY_TIMEFRAMES) or
                len(set(timeframes)) != len(timeframes)):
            raise ValueError("Explicit supported regime and primary-timeframe requirements are required.")
        for item in facts:
            if (len(item) != 2 or item[0] not in timeframes or item[0] == "M1" or
                    item[1] not in {"market_structure", "volatility_range", "liquidity_intelligence",
                        "liquidity_events", "order_block_intelligence", "displacement_intelligence",
                        "fvg_imbalance_intelligence"}):
                raise ValueError("Unsupported factual eligibility requirement.")
        for description in (invalidations, evidence_requirements):
            if (type(description) not in (tuple, list) or not description or
                    any(type(v) is not str or not v.strip() for v in description)):
                raise ValueError("Invalidation and evidence requirements must be described.")
        if native_definition is not None:
            from . import xauusd_causal_liquidity_reversal as native
            native_definition = native.normalize_strategy_definition(native_definition)
            if (strategy_id, strategy_version, direction) != (
                    native_definition["strategy_id"], native_definition["strategy_version"],
                    native_definition["direction"]):
                raise ValueError("Registration differs from the native strategy definition.")
        entry = {
            "strategy_id": strategy_id, "strategy_version": strategy_version, "direction": direction,
            "accepted_regimes": list(regimes), "required_timeframes": list(timeframes),
            "required_facts": [list(item) for item in facts], "design_scope": design_scope,
            "invalidations": list(invalidations), "evidence_requirements": list(evidence_requirements),
            "native_definition": deepcopy(native_definition),
            "definition_sha256": digest(native_definition) if native_definition is not None else None,
            "validation_status": "RESEARCH_ONLY_NOT_INDEPENDENTLY_VALIDATED",
            "authority": dict(AUTHORITY), "execution": False,
        }
        registration_id = "strategy_registration_" + digest(entry)
        if registration_id in self._entries:
            raise ValueError("Duplicate strategy registration.")
        self._entries[registration_id] = canonical({"registration_id": registration_id, **entry})
        return registration_id

    def entries(self):
        return [json.loads(self._entries[key]) for key in sorted(self._entries)]


def register_strategy_one(registry, native_definition):
    """Register compatibility with the existing native owner, not a new variant."""
    from . import xauusd_causal_liquidity_reversal as native
    definition = native.normalize_strategy_definition(native_definition)
    return registry.register(
        strategy_id=native.STRATEGY_ID, strategy_version=native.STRATEGY_VERSION,
        direction=definition["direction"], accepted_regimes=("TREND", "CORRECTION", "POSSIBLE_BREAKOUT"),
        required_timeframes=PRIMARY_TIMEFRAMES, required_facts=(("H4", "market_structure"),),
        design_scope="Liquidity reversal assessment aligned with confirmed H4 structure; "
                     "compatibility gate only, without changing native setup rules.",
        invalidations=("Wrong H4 direction makes this directional registration ineligible.",
                       "Native CA1/P1/L1 invalidations and E1/R1/K1/RT1/T1 deadlines remain owned by Strategy #1."),
        evidence_requirements=("Validated causal sources and original content bindings at T.",
            "Complete configured native history domain; missing evidence remains UNKNOWN.",
            "ELIGIBLE grants no financial permission; native assessment is still required."),
        native_definition=definition,
    )


def _native_coverage(entry, bundle, boundary):
    definition = entry["native_definition"]
    if definition is None:
        return None
    config = definition["configuration"]
    if boundary < parse_timestamp(config["founding_start"]):
        return {"condition": "NATIVE_DOMAIN", "status": "FAIL", "reason": "BEFORE_NATIVE_FOUNDING_START"}
    for tf, start in config["history_starts"].items():
        duration = VALID_TIMEFRAME_DURATIONS[tf]
        timestamps = {parse_timestamp(row["timestamp"]) for row in
                      bundle["evidence"]["sources"][tf]["approved_candle_history"]}
        cursor = parse_timestamp(start)
        while cursor + duration <= boundary:
            if cursor not in timestamps:
                return {"condition": "NATIVE_DOMAIN", "status": "UNKNOWN",
                        "reason": "MISSING_CONFIGURED_NATIVE_HISTORY", "timeframe": tf,
                        "first_missing_timestamp": cursor.isoformat().replace("+00:00", "Z")}
            cursor += duration
    return {"condition": "NATIVE_DOMAIN", "status": "PASS", "reason": "COMPLETE_CONFIGURED_NATIVE_HISTORY"}


def select_strategies(interpretation, bundle, registry):
    """Select only from explicit registrations, before native setup assessment."""
    if type(registry) is not StrategyRegistry:
        raise ValueError("Selection requires a host-owned StrategyRegistry.")
    validate_market_interpretation(interpretation, bundle)
    entries = registry.entries()
    boundary = parse_timestamp(interpretation["requested_evaluation_timestamp"])
    assessments = []
    for entry in entries:
        checks = []
        regime = interpretation["regime"]
        checks.append({"condition": "MARKET_REGIME",
                       "status": "UNKNOWN" if regime == "UNKNOWN" else
                           "PASS" if regime in entry["accepted_regimes"] else "FAIL",
                       "reason": regime, "evidence": "interpretation.regime"})
        direction = interpretation["direction"]
        checks.append({"condition": "H4_DIRECTION",
                       "status": "UNKNOWN" if direction is None else
                           "PASS" if direction == entry["direction"] else "FAIL",
                       "reason": direction or "UNRESOLVED", "evidence": "interpretation.direction"})
        for tf in entry["required_timeframes"]:
            current = interpretation["timeframes"][tf]["source_current"]
            checks.append({"condition": "CURRENT_PRIMARY_SOURCE", "status": "PASS" if current else "UNKNOWN",
                           "reason": tf, "evidence": f"evidence.sources.{tf}"})
        for tf, name in entry["required_facts"]:
            fact = interpretation["timeframes"][tf]["facts"][name]
            checks.append({"condition": "REQUIRED_FACT", "status": "PASS" if fact["usable"] else "UNKNOWN",
                           "reason": fact["reason"], "evidence": fact["provenance"]["locator"]})
        coverage = _native_coverage(entry, bundle, boundary)
        if coverage:
            checks.append(coverage)
        # One proved incompatibility suffices for INELIGIBLE. An unknown alone
        # never becomes proof of unsuitability or an entry opportunity.
        eligibility = ("INELIGIBLE" if any(c["status"] == "FAIL" for c in checks) else
                       "UNKNOWN" if any(c["status"] == "UNKNOWN" for c in checks) else "ELIGIBLE")
        assessments.append({
            "registration_id": entry["registration_id"], "strategy_id": entry["strategy_id"],
            "strategy_version": entry["strategy_version"], "direction": entry["direction"],
            "definition_sha256": entry["definition_sha256"], "eligibility": eligibility,
            "reasons": [c["reason"] for c in checks if c["status"] != "PASS"] or ["ALL_REQUIREMENTS_SATISFIED"],
            "checks": checks,
        })
    eligible = [a["registration_id"] for a in assessments if a["eligibility"] == "ELIGIBLE"]
    decision = ("ELIGIBLE_STRATEGY" if eligible else
                "NO_TRADE" if assessments and all(a["eligibility"] == "INELIGIBLE" for a in assessments)
                else "UNKNOWN")
    result = {
        "contract": CONTRACT, "rule_version": RULE_VERSION,
        "interpretation_id": interpretation["interpretation_id"],
        "requested_evaluation_timestamp": interpretation["requested_evaluation_timestamp"],
        "registry_sha256": digest(entries), "assessments": assessments,
        "eligible_registration_ids": eligible, "decision": decision,
        "authority": dict(AUTHORITY), "execution": False,
    }
    return {"selection_id": "strategy_selection_" + digest(result), **result}


def validate_strategy_selection(result, interpretation, bundle, registry):
    expected = select_strategies(interpretation, bundle, registry)
    if canonical(result) != canonical(expected):
        raise ValueError("Strategy selection differs from explicit eligibility requirements.")
    return deepcopy(result)
