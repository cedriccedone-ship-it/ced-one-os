"""Compatibility adapter for the unchanged native Strategy #1 owners.

Top-down eligibility, candidate policy and entry timing remain Strategy #1
policy. They are not defaults in the independent specialist contract.
"""
from copy import deepcopy

from . import xauusd_causal_liquidity_reversal as native
from .market_regime import AUTHORITY, digest
from .specialist_contracts import SpecialistAdapter


def normalize_profile(profile):
    from .execution import _strategy_replay_profile
    keys = {"strategy_definition", "setup_ordinal", "entry_validity_duration_seconds"}
    if type(profile) is not dict or set(profile) not in (keys, keys | {"native_versions"}):
        raise ValueError("Invalid Strategy #1 adapter profile.")
    normalized = _strategy_replay_profile(**{key: deepcopy(profile[key]) for key in keys})
    if "native_versions" in profile and profile["native_versions"] != normalized["native_versions"]:
        raise ValueError("Strategy #1 native version binding mismatch.")
    if normalized["setup_ordinal"] > 3:
        raise ValueError("This product workflow supports setup ordinals zero through three.")
    return normalized


def requirements(profile):
    return dict(required_timeframes=list(native.TIMEFRAMES),
                history_starts=deepcopy(profile["strategy_definition"]["configuration"]["history_starts"]),
                required_facts=[["H4", "market_structure"]],
                assessment_conditions=["TOP_DOWN_REGIME", "H4_DIRECTION", "CA1", "P1", "L1",
                                       "E1", "R1", "K1", "RT1", "T1"])


def native_input(value):
    profile = value["binding"]["profile"]
    return dict(strategy_definition=deepcopy(profile["strategy_definition"]), as_of=value["as_of"],
                setup_ordinal=profile["setup_ordinal"], sources=deepcopy(value["sources"]))


def evaluate(value):
    supplied = native_input(value)
    diagnosed = native.XAUUSD_CAUSAL_LIQUIDITY_REVERSAL.analyze_with_diagnostics(supplied)
    assessment = native.validate_strategy_assessment(diagnosed["assessment"], supplied)
    return dict(assessment=assessment, diagnostics=diagnosed["diagnostics"],
                authority=dict(AUTHORITY), execution=False)


def verify(result, value):
    # Separate native reconstruction, including diagnostic evidence. The governed
    # workflow separately verifies the Strategy #1 action/candidate policies.
    diagnosed = native.XAUUSD_CAUSAL_LIQUIDITY_REVERSAL.analyze_with_diagnostics(native_input(value))
    expected = dict(assessment=diagnosed["assessment"], diagnostics=diagnosed["diagnostics"],
                    authority=dict(AUTHORITY), execution=False)
    if digest(result) != digest(expected):
        raise ValueError("Native assessment or diagnostic trace differs from independent reconstruction.")
    return True


STRATEGY_ONE_ADAPTER = SpecialistAdapter(
    specialist_id=native.STRATEGY_ID, specialist_version=native.STRATEGY_VERSION,
    adapter_version="1", profile_contract="trading.strategy_one_profile.v1",
    evaluator_id="trading.strategy_one.evaluate.v1", verifier_id="trading.strategy_one.verify.v1",
    normalize_profile=normalize_profile, requirements=requirements, evaluate=evaluate, verify=verify)
