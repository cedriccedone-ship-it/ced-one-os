"""Host-owned specialist bindings, not a registry or an execution authority.

Callbacks are supplied by reviewed Python code, never loaded from profile text.
The existing StrategyRegistry owns registration and Mission Control owns runtime
permission. Requirements describe evidence; only the specialist's verifier may
validate the meaning of its assessment conditions.
"""
from copy import deepcopy
from dataclasses import dataclass
from typing import Callable

from .causal_factual_multi_timeframe_context import TIMEFRAME_ORDER, CAPABILITY_ORDER
from .causal_snapshot_availability import VALID_TIMEFRAME_DURATIONS
from .market_regime import AUTHORITY, canonical, digest
from .validation import parse_timestamp

CONTRACT = "trading.specialist_binding.v1"


def _label(value):
    return type(value) is str and bool(value.strip()) and len(value) <= 200


@dataclass(frozen=True)
class SpecialistAdapter:
    """Versioned, trusted native owners; no dynamic imports or model callbacks."""
    specialist_id: str
    specialist_version: str
    adapter_version: str
    profile_contract: str
    evaluator_id: str
    verifier_id: str
    normalize_profile: Callable
    requirements: Callable
    evaluate: Callable
    verify: Callable

    def identity(self):
        names = ("specialist_id", "specialist_version", "adapter_version",
                 "profile_contract", "evaluator_id", "verifier_id")
        if not all(_label(getattr(self, name)) for name in names):
            raise ValueError("Explicit specialist, adapter, profile and owner versions are required.")
        if (not all(callable(getattr(self, name)) for name in
                    ("normalize_profile", "requirements", "evaluate", "verify")) or
                self.evaluate is self.verify or self.evaluator_id == self.verifier_id):
            raise ValueError("Separate explicit evaluator and verifier bindings are required.")
        return {name: getattr(self, name) for name in names}


def bind_specialist(adapter, profile):
    if type(adapter) is not SpecialistAdapter:
        raise ValueError("A host-owned SpecialistAdapter is required.")
    identity = adapter.identity()
    normalized = adapter.normalize_profile(deepcopy(profile))
    if type(normalized) is not dict or not normalized:
        raise ValueError("An explicit normalized specialist profile is required.")
    canonical(normalized)
    requirements = adapter.requirements(deepcopy(normalized))
    if type(requirements) is not dict or set(requirements) != {
            "required_timeframes", "history_starts", "required_facts", "assessment_conditions"}:
        raise ValueError("Explicit specialist requirements are required.")
    frames = requirements["required_timeframes"]
    starts = requirements["history_starts"]
    facts = requirements["required_facts"]
    conditions = requirements["assessment_conditions"]
    if (type(frames) not in (list, tuple) or not frames or
            any(type(tf) is not str for tf in frames) or
            len(set(frames)) != len(frames) or not set(frames) <= set(TIMEFRAME_ORDER) or
            type(starts) is not dict or set(starts) != set(frames)):
        raise ValueError("Timeframes and historical domains must match exactly.")
    for tf, start in starts.items():
        parse_timestamp(start)
    if (type(facts) not in (list, tuple) or any(
            type(item) not in (list, tuple) or len(item) != 2 or
            item[0] not in frames or item[1] not in CAPABILITY_ORDER for item in facts) or
            len({tuple(item) for item in facts}) != len(facts)):
        raise ValueError("Required facts must belong to declared timeframes and native capabilities.")
    if (type(conditions) not in (list, tuple) or not conditions or
            not all(_label(item) for item in conditions) or len(set(conditions)) != len(conditions)):
        raise ValueError("Explicit, unique specialist assessment conditions are required.")
    # Detach and canonicalize tuples as well as dictionaries supplied by callers.
    import json
    requirements = json.loads(canonical(requirements))
    normalized = json.loads(canonical(normalized))
    return dict(contract=CONTRACT, **identity, profile=normalized,
                profile_sha256=digest(normalized), requirements=requirements,
                configuration_sha256=digest(dict(profile=normalized, requirements=requirements)),
                authority=dict(AUTHORITY), execution=False)


def evidence_checks(binding, bundle):
    """Only declared evidence, without H4/H1, regime or Strategy #1 setup gates."""
    boundary = parse_timestamp(bundle["composition"]["requested_evaluation_timestamp"])
    requirements = binding["requirements"]
    checks = []
    for tf in requirements["required_timeframes"]:
        source = bundle["evidence"]["sources"][tf]
        duration = VALID_TIMEFRAME_DURATIONS[tf]
        start = parse_timestamp(requirements["history_starts"][tf])
        count = int((boundary - start) // duration)
        rows = source["approved_candle_history"]
        timestamps = {parse_timestamp(row["timestamp"]) for row in rows}
        complete = (0 < count <= 512 and all(start + i * duration in timestamps for i in range(count)))
        checks.append(dict(condition="DECLARED_HISTORY", status="PASS" if complete else "UNKNOWN",
                           reason="COMPLETE_DECLARED_HISTORY" if complete else "MISSING_OR_OUT_OF_BOUNDS_HISTORY",
                           evidence=f"evidence.sources.{tf}", timeframe=tf))
    for tf, name in requirements["required_facts"]:
        envelope = bundle["evidence"]["factual_envelopes"][tf][name]
        usable = (envelope["provenance"]["execution_progress"]["terminal"] == "COMPLETED" and
                  envelope["factual_availability"] in {"AVAILABLE_PRESENT", "AVAILABLE_ABSENT"})
        checks.append(dict(condition="DECLARED_FACT", status="PASS" if usable else "UNKNOWN",
                           reason=envelope["availability_reason"],
                           evidence=f"evidence.factual_envelopes.{tf}.{name}"))
    return checks


def specialist_input(binding, bundle):
    """A causal, detached view containing only this specialist's declared inputs."""
    requirements = binding["requirements"]
    return dict(binding=deepcopy(binding), symbol="XAUUSD",
                as_of=bundle["composition"]["requested_evaluation_timestamp"],
                sources={tf: deepcopy(bundle["evidence"]["sources"][tf])
                         for tf in requirements["required_timeframes"]},
                facts={tf: {name: deepcopy(bundle["evidence"]["factual_envelopes"][tf][name])
                            for fact_tf, name in requirements["required_facts"] if fact_tf == tf}
                       for tf in requirements["required_timeframes"]})


def readonly_assessment(result):
    if (type(result) is not dict or result.get("authority") != AUTHORITY or
            any(value is not False for value in result.get("authority", {}).values()) or
            result.get("execution") is not False):
        raise ValueError("Specialist assessment must retain the exact read-only authority contract.")
    canonical(result)
    return deepcopy(result)
