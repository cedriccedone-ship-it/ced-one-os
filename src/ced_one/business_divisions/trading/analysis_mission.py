"""One bounded, governed XAUUSD product workflow; no live or financial authority.

The host registers explicit unchanged native strategy profiles. The new market
interpretation/eligibility rules are research implementation decisions, not a
claim about the unavailable original blueprint or a validated trading edge.
"""
from copy import deepcopy
from datetime import timedelta

from ced_one.core.application import CoreMissionControlService, digest
from ced_one.core.mission import MissionStep, MissionTemplate, SUCCESS_CRITERIA
from ced_one.mission_control.policy import ExecutionPolicy, PolicyRule, PolicyDecision
from ced_one.mission_control.runtime import LocalExecutionRuntime, CapabilityExecutionContract
from ced_one.mission_control.types import DivisionResolutionResult
from .resolver import TradingDivisionResolver
from . import execution as native_execution
from . import xauusd_causal_liquidity_reversal as strategy
from . import causal_trading_policy_strategy_action_formulation as actions
from . import xauusd_technical_trade_candidate as candidates
from .market_regime import (interpret_market, validate_market_interpretation, validate_market_bundle,
                            PRIMARY_TIMEFRAMES)
from .strategy_selection import (StrategyRegistry, register_strategy_one, select_strategies,
                                 validate_strategy_selection)
from .validation import parse_timestamp
from .causal_snapshot_availability import VALID_TIMEFRAME_DURATIONS


AUTHORITY = dict(quantity_selection=False, budget_approval=False, position_effect_compliance=False,
                 margin_capital_approval=False, trade_decision=False, financial_risk=False, execution=False)
ROUTES = {
    "facts": ("factual_market_context_analyst", "factual_market_context_composition", "trading.factual_market_context_composition.v1"),
    "interpret": ("market_interpretation_analyst", "interpret_xauusd_market", "trading.interpret_xauusd_market.v1"),
    "select": ("strategy_eligibility_analyst", "select_xauusd_strategy", "trading.select_xauusd_strategy.v1"),
    "assess": ("native_strategy_analyst", "assess_selected_xauusd_strategy", "trading.assess_selected_xauusd_strategy.v1"),
    "verify": ("analysis_verifier", "verify_xauusd_analysis", "trading.verify_xauusd_analysis.v1"),
    "report": ("analysis_reporter", "report_xauusd_analysis", "trading.report_xauusd_analysis.v1"),
}
CRITERIA = (*SUCCESS_CRITERIA, "market_evidence_sufficient")
TEMPLATE = MissionTemplate(
    template_id="xauusd_top_down_analysis", version="1", division="trading", supported_symbols=("XAUUSD",),
    steps=tuple(MissionStep(name, description, ROUTES[name][0], ROUTES[name][1]) for name, description in (
        ("facts", "Produce causal market facts from the declared source at T"),
        ("interpret", "Interpret H4/H1 and lower-timeframe facts with explicit uncertainty"),
        ("select", "Assess registered strategy eligibility before native setup evaluation"),
        ("assess", "Evaluate unchanged native setup rules only for eligible registrations"),
        ("verify", "Independently reconstruct factual evidence and validate the decision"),
        ("report", "Explain the verified decision and remaining limitations"))),
    supported_success_criteria=CRITERIA,
)


class AnalysisDivisionResolver(TradingDivisionResolver):
    """Add exact named product tasks; preserve existing Trading routing."""
    def _route(self, request):
        return next((value for value in ROUTES.values() if value[1] == request.request_type), None)

    def resolve_request(self, request, classification=None):
        route = self._route(request)
        if route:
            return DivisionResolutionResult("trading", True, True, 1.0,
                                            "Explicit bounded analysis task", route[0], route[1])
        return super().resolve_request(request, classification)

    def resolve_specialist(self, request):
        route = self._route(request)
        if route:
            return dict(name=route[0], division_name="trading", permission_scope="read_only")
        return super().resolve_specialist(request)

    def resolve_capability(self, request):
        route = self._route(request)
        if route:
            return dict(name=route[1], division_name="trading", permission_scope="read_only", contract=route[2])
        return super().resolve_capability(request)


def analysis_policy():
    """Explicit host opt-in; callers never obtain this policy through intake."""
    return ExecutionPolicy("bounded_xauusd_analysis", 1, rules=[
        PolicyRule("allow_" + name, 1, 1, PolicyDecision.ALLOW,
                   division_name="trading", specialist_name=specialist, capability_name=capability,
                   permission_scope="read_only", adapter_name="local", execution_mode="local",
                   risk_level="low", impact_level="limited")
        for name, (specialist, capability, _) in ROUTES.items()
    ])


def factual_input(intake, histories, supplemental_timeframes=()):
    if type(histories) is not dict or not set(PRIMARY_TIMEFRAMES) <= set(histories):
        raise ValueError("Supply all primary timeframe slots; use [] for explicitly missing evidence.")
    allowed = set(PRIMARY_TIMEFRAMES) | set(supplemental_timeframes)
    if set(histories) - allowed:
        raise ValueError("Supplemental timeframes require explicit host registration.")
    for tf, rows in histories.items():
        if type(rows) is not list or len(rows) > 512:
            raise ValueError("Bounded analysis permits at most 512 supplied candles per timeframe.")
    return dict(symbol=intake["symbol"], requested_evaluation_timestamp=intake["evaluation_time"],
                timeframe_histories={tf: deepcopy(histories.get(tf, [])) for tf in
                                     ("D1", "H4", "H1", "M30", "M15", "M5", "M1")})


class TradingAnalysisWorkflow:
    template = TEMPLATE

    def __init__(self, profiles, *, supplemental_timeframes=()):
        if type(profiles) is not list or not 1 <= len(profiles) <= 2:
            raise ValueError("Register one or two explicit directional Strategy #1 profiles.")
        if (type(supplemental_timeframes) not in (tuple, list) or
                len(set(supplemental_timeframes)) != len(supplemental_timeframes) or
                not set(supplemental_timeframes) <= {"D1", "M30"}):
            raise ValueError("Only D1/M30 may be explicitly supplemental.")
        self.supplemental_timeframes = tuple(supplemental_timeframes)
        self.registry = StrategyRegistry()
        self.profiles = {}
        for value in profiles:
            strategy.exact(value, {"strategy_definition", "setup_ordinal", "entry_validity_duration_seconds"}, "Host profile")
            normalized = native_execution._strategy_replay_profile(**deepcopy(value))
            if normalized["setup_ordinal"] > 3:
                raise ValueError("This product workflow supports setup ordinals zero through three.")
            key = register_strategy_one(self.registry, normalized["strategy_definition"])
            self.profiles[key] = normalized
        self.binding = dict(profiles=deepcopy(self.profiles), registry=self.registry.entries(),
                            supplemental_timeframes=list(self.supplemental_timeframes),
                            max_candles_per_timeframe=512, max_founding_elapsed_minutes=180)

    def prepare_input(self, intake, histories):
        if set(intake["success_criteria"]) != set(CRITERIA):
            raise ValueError("This mission requires every declared product success criterion.")
        payload = factual_input(intake, histories, self.supplemental_timeframes)
        if digest(payload) != intake["data_source"]["sha256"]:
            raise ValueError("DATA_SOURCE_SHA256_MISMATCH")
        at = parse_timestamp(intake["evaluation_time"])
        for profile in self.profiles.values():
            config = profile["strategy_definition"]["configuration"]
            if at - parse_timestamp(config["founding_start"]) > timedelta(minutes=180):
                raise ValueError("Native assessment domain exceeds the 180-minute product bound.")
            for tf, start in config["history_starts"].items():
                if (at - parse_timestamp(start)) / VALID_TIMEFRAME_DURATIONS[tf] > 512:
                    raise ValueError("Configured native history exceeds the 512-candle product bound.")
        return payload

    def input_for(self, name, intake, raw, outputs):
        if name == "facts":
            return raw
        payload = {"bundle": outputs["facts"]}
        if name in ("select", "assess", "verify", "report"):
            payload["interpretation"] = outputs["interpret"]
        if name in ("assess", "verify", "report"):
            payload["selection"] = outputs["select"]
        if name in ("verify", "report"):
            payload["assessment"] = outputs["assess"]
        if name == "verify":
            payload["raw_input"] = raw
            payload["data_source"] = intake["data_source"]
        if name == "report":
            payload["verification"] = outputs["verify"]
            payload["intake"] = intake
        return payload

    def criteria(self, outputs):
        verified = outputs.get("verify", {})
        return {key: verified.get(key) for key in CRITERIA if key != "result_archived"}

    @staticmethod
    def _action_policy(profile):
        return dict(contract=actions.DEFINITION_CONTRACT, policy_id="bounded_analysis.intent", policy_version=1,
                    strategy_definition=deepcopy(profile["strategy_definition"]),
                    configuration_fingerprint=strategy.identity("configuration_", profile["strategy_definition"]["configuration"]),
                    declared_action=dict(action_type="DIRECTIONAL_ENTRY_INTENT", direction=profile["strategy_definition"]["direction"]))

    @staticmethod
    def _candidate_policy(profile):
        return dict(contract=candidates.POLICY_CONTRACT, policy_id="bounded_analysis.candidate", policy_version=1,
                    configuration=dict(entry_validity_duration_seconds=profile["entry_validity_duration_seconds"]))

    @staticmethod
    def _readonly(result, contract, keys=AUTHORITY):
        if (type(result) is not dict or result.get("contract") != contract or
                result.get("execution") is not False or type(result.get("authority")) is not dict or
                set(result["authority"]) != set(keys) or any(value is not False for value in result["authority"].values())):
            raise ValueError("Analysis output contract or read-only authority mismatch.")

    def validate_output(self, stage, result, payload):
        """Guard actual child output before the parent can complete a task.

        Deep evidence reconstruction belongs to the separately governed verifier;
        report validation additionally binds the final human-facing projection.
        """
        if stage == "facts":
            validate_market_bundle(result)
        elif stage == "interpret":
            validate_market_interpretation(result, payload["bundle"])
        elif stage == "select":
            validate_strategy_selection(result, payload["interpretation"], payload["bundle"], self.registry)
        else:
            self._readonly(result, ROUTES[stage][2])
            if stage == "verify":
                if (result.get("status") != "VERIFIED" or
                        result.get("input_sha256") != digest({k: v for k, v in payload.items() if k != "raw_input"}) or
                        result.get("decision") != payload["assessment"]["decision"] or
                        any(result.get(k) is not True for k in CRITERIA if k not in ("result_archived", "market_evidence_sufficient")) or
                        result.get("market_evidence_sufficient") is not (result["decision"] != "UNKNOWN")):
                    raise ValueError("Verification result is not bound to its exact analysis evidence.")
            if stage == "report" and digest(result) != digest(self._report(payload)):
                raise ValueError("Report differs from its independently verified evidence.")

    def _assessment(self, payload):
        bundle, interpretation, selection = (payload[k] for k in ("bundle", "interpretation", "selection"))
        validate_strategy_selection(selection, interpretation, bundle, self.registry)
        evaluated = []
        for registration_id in selection["eligible_registration_ids"]:
            profile = self.profiles[registration_id]
            native = dict(strategy_definition=deepcopy(profile["strategy_definition"]),
                          as_of=interpretation["requested_evaluation_timestamp"],
                          setup_ordinal=profile["setup_ordinal"],
                          sources={tf: deepcopy(bundle["evidence"]["sources"][tf]) for tf in strategy.TIMEFRAMES})
            diagnosed = strategy.XAUUSD_CAUSAL_LIQUIDITY_REVERSAL.analyze_with_diagnostics(native)
            assessment = strategy.validate_strategy_assessment(diagnosed["assessment"], native)
            candidate = candidate_input = formulation = None
            # Same C=T research boundary used by the existing annual scanner.
            if (assessment["status"] == "COMPLETE" and
                    parse_timestamp(assessment["bindings"]["T1"]["available_at"]) == parse_timestamp(native["as_of"])):
                action_input = dict(action_policy_definition=self._action_policy(profile), strategy_assessment=assessment, assessment_input=native)
                action = actions.STRATEGY_ACTION_FORMULATION.analyze(action_input).to_dict()
                candidate_input = dict(candidate_policy_definition=self._candidate_policy(profile),
                    strategy_assessment=assessment, action_formulation=action, action_formulation_input=action_input)
                formulation = candidates.XAUUSD_TECHNICAL_TRADE_CANDIDATE.analyze(candidate_input).to_dict()
                formulation = candidates.validate_technical_candidate_formulation(formulation, candidate_input)
                candidate = formulation["candidate"]
            evaluated.append(dict(registration_id=registration_id, native_input=native,
                                  native_assessment=assessment, diagnostics=diagnosed["diagnostics"],
                                  candidate_input=candidate_input, candidate_formulation=formulation, candidate=candidate))
        decision = self._decision(selection, evaluated)
        return dict(contract=ROUTES["assess"][2], decision=decision, evaluations=evaluated,
                    selection_id=selection["selection_id"], authority=deepcopy(AUTHORITY), execution=False)

    @staticmethod
    def _decision(selection, evaluated):
        if selection["decision"] in ("UNKNOWN", "NO_TRADE"):
            return selection["decision"]
        if any(row["native_assessment"]["status"] == "UNKNOWN" for row in evaluated):
            return "UNKNOWN"
        count = sum(row["candidate"] is not None for row in evaluated)
        return "UNKNOWN" if count > 1 else "STRATEGY_WITH_VALID_SETUP" if count == 1 else "ELIGIBLE_NO_ENTRY"

    def _verify(self, payload, request):
        raw, bundle = payload["raw_input"], payload["bundle"]
        if digest(raw) != payload["data_source"]["sha256"]:
            raise ValueError("Verification source binding mismatch.")
        # A distinct governed verifier reconstructs facts from the original raw
        # input, independently of the earlier task's detached envelopes/hashes.
        original = deepcopy(request)
        original.input_payload = raw
        original.metadata["capability_contract"]["metadata"].pop("import_binding", None)
        reconstructed = native_execution.execute_factual_market_context_composition(original)
        if digest(reconstructed) != digest(bundle):
            raise ValueError("Independent factual reconstruction mismatch.")
        validate_market_interpretation(payload["interpretation"], bundle)
        validate_strategy_selection(payload["selection"], payload["interpretation"], bundle, self.registry)
        assessment = payload["assessment"]
        self._readonly(assessment, ROUTES["assess"][2])
        expected_ids = payload["selection"]["eligible_registration_ids"]
        if ([r["registration_id"] for r in assessment["evaluations"]] != expected_ids or
                assessment["selection_id"] != payload["selection"]["selection_id"] or
                assessment["authority"] != AUTHORITY or assessment["execution"] is not False):
            raise ValueError("Assessment selection/authority mismatch.")
        for row in assessment["evaluations"]:
            profile = self.profiles[row["registration_id"]]
            expected_input = dict(strategy_definition=profile["strategy_definition"],
                                  as_of=payload["interpretation"]["requested_evaluation_timestamp"],
                                  setup_ordinal=profile["setup_ordinal"],
                                  sources={tf: bundle["evidence"]["sources"][tf] for tf in strategy.TIMEFRAMES})
            if digest(row["native_input"]) != digest(expected_input):
                raise ValueError("Native assessment input substituted.")
            reconstructed_setup = strategy.XAUUSD_CAUSAL_LIQUIDITY_REVERSAL.analyze_with_diagnostics(expected_input)
            native = reconstructed_setup["assessment"]
            if (digest(native) != digest(row["native_assessment"]) or
                    digest(reconstructed_setup["diagnostics"]) != digest(row["diagnostics"])):
                raise ValueError("Native assessment or diagnostic trace differs from independent reconstruction.")
            current = (native["status"] == "COMPLETE" and
                       parse_timestamp(native["bindings"]["T1"]["available_at"]) == parse_timestamp(expected_input["as_of"]))
            if current:
                if row["candidate_formulation"] is None or row["candidate_input"] is None:
                    raise ValueError("Current complete setup omitted candidate verification.")
                if (digest(row["candidate_input"]["candidate_policy_definition"]) != digest(self._candidate_policy(profile)) or
                        digest(row["candidate_input"]["action_formulation_input"]["action_policy_definition"]) != digest(self._action_policy(profile))):
                    raise ValueError("Candidate or action policy differs from the registered host profile.")
                candidate = candidates.validate_technical_candidate_formulation(row["candidate_formulation"], row["candidate_input"])
                if (digest(row["candidate_input"]["strategy_assessment"]) != digest(native) or
                        digest(row["candidate_input"]["action_formulation_input"]["assessment_input"]) != digest(expected_input) or
                        digest(candidate["candidate"]) != digest(row["candidate"])):
                    raise ValueError("Candidate is not bound to the selected native assessment.")
            elif any(row[k] is not None for k in ("candidate", "candidate_formulation", "candidate_input")):
                raise ValueError("Candidate without current complete setup.")
        decision = self._decision(payload["selection"], assessment["evaluations"])
        if assessment["decision"] != decision:
            raise ValueError("Decision does not follow verified selection and setup evidence.")
        return dict(contract=ROUTES["verify"][2], status="VERIFIED", decision=decision,
                    causal_evidence_bound=True, interpretation_verified=True, selection_verified=True,
                    decision_verified=True, market_evidence_sufficient=decision != "UNKNOWN",
                    input_sha256=digest({k: v for k, v in payload.items() if k != "raw_input"}),
                    authority=deepcopy(AUTHORITY), execution=False,
                    verification_scope="SEPARATE_GOVERNED_RECONSTRUCTION_SAME_NATIVE_RULES")

    def _report(self, payload):
        verified = payload["verification"]
        self._readonly(verified, ROUTES["verify"][2])
        bound = {k: payload[k] for k in ("bundle", "interpretation", "selection", "assessment")}
        bound["data_source"] = payload["intake"]["data_source"]
        if (verified.get("status") != "VERIFIED" or verified["decision"] != payload["assessment"]["decision"] or
                verified.get("input_sha256") != digest(bound) or
                payload["intake"]["evaluation_time"] != payload["interpretation"]["requested_evaluation_timestamp"] or
                payload["intake"]["symbol"] != payload["interpretation"]["symbol"]):
            raise ValueError("A report requires verified decision evidence.")
        descriptions = {
            "UNKNOWN": "Onvoldoende of tegenstrijdig bewijs; geen handelsvoorstel.",
            "NO_TRADE": "Geen geregistreerde strategie is geschikt voor de vastgestelde context.",
            "ELIGIBLE_NO_ENTRY": "Een geregistreerde strategie is geschikt, maar levert nu geen geldige entry.",
            "STRATEGY_WITH_VALID_SETUP": "Een geschikte strategie levert een geverifieerde technische setup voor dit historische tijdstip.",
        }
        interpretation, decision = payload["interpretation"], verified["decision"]
        return dict(contract=ROUTES["report"][2], user_goal=payload["intake"]["user_goal"],
                    evaluation_time=payload["intake"]["evaluation_time"], data_source=payload["intake"]["data_source"],
                    decision=decision, summary=descriptions[decision], regime=interpretation["regime"],
                    interpretation=interpretation, selection=payload["selection"],
                    native_outcomes=[dict(registration_id=r["registration_id"], status=r["native_assessment"]["status"],
                                          reason=r["native_assessment"]["reason"], candidate=r["candidate"])
                                     for r in payload["assessment"]["evaluations"]],
                    verification=verified, authority=deepcopy(AUTHORITY), execution=False,
                    limitations=["RESEARCH_ONLY", "SOURCE_AUTHENTICATION_NOT_ESTABLISHED",
                                 "NO_FINANCIAL_RISK_APPROVAL", "NO_BROKER_EXECUTION",
                                 "DETERMINISTIC_TEMPLATE_NOT_GENERAL_AI_AUTONOMY"])

    def register(self, runtime):
        native_execution.register_factual_market_context_executor(runtime)
        bound = deepcopy(self)
        for stage in ("interpret", "select", "assess", "verify", "report"):
            def executor(request, stage=stage):
                metadata = request.metadata["capability_contract"]["metadata"]
                if digest(metadata["workflow_binding"]) != digest(bound.binding):
                    raise ValueError("Workflow registration binding mismatch.")
                p = request.input_payload
                if stage == "interpret":
                    return interpret_market(p["bundle"])
                if stage == "select":
                    return select_strategies(p["interpretation"], p["bundle"], bound.registry)
                if stage == "assess":
                    return bound._assessment(p)
                if stage == "verify":
                    return bound._verify(p, request)
                return bound._report(p)
            runtime.register(CapabilityExecutionContract(
                name=ROUTES[stage][1], division_name="trading", contract_id=ROUTES[stage][2],
                permission_scope="read_only", retryable=False,
                input_schema={"required_fields": ["bundle"]},
                output_schema={"required_fields": ["contract", "authority", "execution"]},
                metadata=dict(risk_level="low", impact_level="limited", rule_version=ROUTES[stage][2],
                              workflow_binding=deepcopy(bound.binding))), executor)


def create_analysis_service(*, profiles, archive, policy=None, supplemental_timeframes=()):
    workflow = TradingAnalysisWorkflow(profiles, supplemental_timeframes=supplemental_timeframes)
    runtime = LocalExecutionRuntime()
    workflow.register(runtime)
    return CoreMissionControlService({"trading": AnalysisDivisionResolver()}, workflow=workflow,
                                     runtime=runtime, policy=policy, archive=archive)
