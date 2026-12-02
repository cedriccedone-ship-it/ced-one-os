"""One bounded Core/Mission Control plan, with separately governed specialists.

No dispatch loop lives here: CoreMissionControlService runs the declared steps,
stops on governance/archive failure and owns every durable child reference.
Only native assessment/verifier exceptions become explicitly incomplete results.
"""
from copy import deepcopy
from datetime import timedelta
import re

from ced_one.core.application import CoreMissionControlService, digest
from ced_one.core.mission import MissionTemplate, MissionStep, STAGES, validate_intake, ANALYSIS_AUTHORITIES, DEFAULT_CONSTRAINTS
from ced_one.mission_control.runtime import LocalExecutionRuntime, CapabilityExecutionContract
from ced_one.mission_control.policy import ExecutionPolicy, PolicyRule, PolicyDecision
from . import analysis_mission as legacy
from .market_regime import AUTHORITY, interpret_market, validate_market_bundle
from .specialist_contracts import evidence_checks, readonly_assessment
from .strategy_selection import StrategyRegistry, select_strategies
from .causal_factual_multi_timeframe_context import TIMEFRAME_ORDER
from .causal_snapshot_availability import VALID_TIMEFRAME_DURATIONS
from .validation import parse_timestamp, validate_history

CONTRACT = "trading.multi_specialist_analysis.v1"


def _result(kind, **fields):
    return dict(contract=CONTRACT + "." + kind, **fields, authority=dict(AUTHORITY), execution=False)


def _error(category, exc):
    name = type(exc).__name__
    return dict(category=category, exception_type=name if name in {
        "ValueError", "TypeError", "KeyError", "RuntimeError", "TimeoutError", "OSError",
        "AssertionError", "AttributeError"} else "UNKNOWN_EXCEPTION")


class SpecialistDivisionResolver(legacy.AnalysisDivisionResolver):
    def __init__(self, routes):
        self.routes = deepcopy(routes)

    def _route(self, request):
        return self.routes.get(request.request_type)


class MultiSpecialistTradingWorkflow:
    """Finite host-selected composition; registration is never user/model code."""
    def __init__(self, registry, selected_registration_ids):
        if (type(registry) is not StrategyRegistry or type(selected_registration_ids) not in (list, tuple)
                or not 1 <= len(selected_registration_ids) <= 2
                or any(type(key) is not str for key in selected_registration_ids)
                or len(set(selected_registration_ids)) != len(selected_registration_ids)):
            raise ValueError("Select exactly one or two distinct registered specialists.")
        self.registry = deepcopy(registry)
        available = self.registry.specialist_bindings()
        if any(key not in available for key in selected_registration_ids):
            raise ValueError("Selected specialist has no bound evaluator/verifier.")
        self.selected = tuple(selected_registration_ids)
        self.groups = {f"specialist_{i}": key for i, key in enumerate(self.selected, 1)}
        self.bindings = {key: available[key] for key in self.selected}
        self.binding = dict(contract=CONTRACT, selected_registration_ids=list(self.selected),
                            specialists=deepcopy(self.bindings), max_candles_per_timeframe=512)
        entries = {row["registration_id"]: row for row in registry.entries()}
        self.legacy = {}
        for key in self.selected:
            if "specialist_binding" not in entries[key]:
                profile = self.bindings[key]["profile"]
                self.legacy[key] = legacy.TradingAnalysisWorkflow([{k: deepcopy(profile[k]) for k in
                    ("strategy_definition", "setup_ordinal", "entry_validity_duration_seconds")}])
        self.routes = {}
        steps = []
        for group, key in self.groups.items():
            for stage in STAGES:
                name = group + "." + stage
                capability = "trading_specialists." + name
                owner = self.bindings[key]["specialist_id"] + "." + stage
                contract = (legacy.ROUTES[stage][2] if stage == "facts" or
                            key in self.legacy and stage in ("interpret", "select") else CONTRACT + "." + stage)
                self.routes[capability] = (owner, capability, contract)
                steps.append(MissionStep(name, f"{stage}: {key}", owner, capability))
        capability = "trading_specialists.report"
        self.routes[capability] = ("specialist_result_reporter", capability, CONTRACT + ".report")
        steps.append(MissionStep("report", "Report individually verified results without consensus",
                                 "specialist_result_reporter", capability))
        self.template = MissionTemplate(template_id="bounded_trading_specialists", version="1", division="trading",
            supported_symbols=("XAUUSD",), steps=tuple(steps), stage_groups=tuple(self.groups),
            supported_success_criteria=legacy.CRITERIA)

    def _snapshot(self, at, sources):
        if type(sources) is not dict or set(sources) != set(self.selected):
            raise ValueError("Supply exactly the selected specialist sources.")
        boundary = parse_timestamp(at)
        snapshot = {}
        for key in self.selected:
            value, binding = sources[key], self.bindings[key]
            if (type(value) is not dict or set(value) != {"source_id", "source_sha256", "manifest_sha256", "histories"}
                    or type(value["source_id"]) is not str or not value["source_id"].strip()
                    or len(value["source_id"]) > 256 or type(value["histories"]) is not dict
                    or set(value["histories"]) - set(TIMEFRAME_ORDER)):
                raise ValueError("Invalid explicit specialist source binding.")
            for field in ("source_sha256", "manifest_sha256"):
                if field == "manifest_sha256" and value[field] is None:
                    continue
                if type(value[field]) is not str or re.fullmatch("[0-9a-f]{64}", value[field]) is None:
                    raise ValueError("Invalid specialist source hash.")
            if key in self.legacy:
                founding = parse_timestamp(binding["profile"]["strategy_definition"]["configuration"]["founding_start"])
                if not timedelta(0) <= boundary - founding <= timedelta(minutes=180):
                    raise ValueError("Time outside the original Strategy #1 product domain.")
            histories = {tf: [] for tf in TIMEFRAME_ORDER}
            coverage = {}
            for tf, start in binding["requirements"]["history_starts"].items():
                start = parse_timestamp(start)
                duration = VALID_TIMEFRAME_DURATIONS[tf]
                count = int((boundary - start) // duration)
                if count > 512:
                    raise ValueError("Specialist history exceeds the 512-candle product bound.")
                rows = value["histories"].get(tf, [])
                if validate_history(rows, allow_empty=True):
                    raise ValueError("Invalid specialist candle history.")
                histories[tf] = [deepcopy(row) for row in rows if start <= parse_timestamp(row["timestamp"])
                                 and parse_timestamp(row["timestamp"]) + duration <= boundary]
                if len(histories[tf]) > 512:
                    raise ValueError("Specialist input exceeds the 512-candle product bound.")
                timestamps = {parse_timestamp(row["timestamp"]) for row in histories[tf]}
                missing = sum(start + i * duration not in timestamps for i in range(max(0, count)))
                coverage[tf] = dict(required_candles=max(0, count), closed_candles=len(histories[tf]),
                                    missing_candles=missing, ready=count > 0 and not missing)
            raw = dict(symbol="XAUUSD", requested_evaluation_timestamp=at, timeframe_histories=histories)
            snapshot[key] = dict(raw=raw, source_binding={k: deepcopy(value[k]) for k in value if k != "histories"},
                                 input_sha256=digest(raw), coverage=coverage)
        return snapshot

    def prepare_request(self, *, user_goal, evaluation_time, sources):
        at = parse_timestamp(evaluation_time).isoformat().replace("+00:00", "Z")
        snapshot = self._snapshot(at, sources)
        intake = dict(user_goal=user_goal, context={"selection_sha256": digest(self.binding)},
            symbol="XAUUSD", evaluation_time=at, data_source={"id": "specialist_sources", "sha256": digest(snapshot)},
            constraints=list(DEFAULT_CONSTRAINTS), desired_output="EXPLAINED_ANALYSIS",
            success_criteria=list(legacy.CRITERIA), allowed_authorities=dict(ANALYSIS_AUTHORITIES))
        checked = validate_intake(intake, template=self.template)
        if checked["status"] != "READY":
            raise ValueError("Specialist mission intake is not ready.")
        intake = checked["intake"]
        return dict(intake=intake, inputs_sha256=digest(dict(intake=intake, snapshot=snapshot, binding=self.binding)),
            specialists=[dict(registration_id=key, binding=deepcopy(self.bindings[key]),
                source_binding=snapshot[key]["source_binding"], input_sha256=snapshot[key]["input_sha256"],
                coverage=snapshot[key]["coverage"]) for key in self.selected])

    def prepare_input(self, intake, sources, *, approved_input_sha256=None):
        expected = self.prepare_request(user_goal=intake["user_goal"], evaluation_time=intake["evaluation_time"], sources=sources)
        if digest(intake) != digest(expected["intake"]) or approved_input_sha256 != expected["inputs_sha256"]:
            raise ValueError("EXACT_SPECIALIST_INPUT_APPROVAL_REQUIRED")
        return self._snapshot(intake["evaluation_time"], sources)

    def input_for(self, name, intake, raw, outputs, *, references):
        if name == "report":
            return dict(reports=[outputs[group + ".report"] for group in self.groups],
                        references=[r for r in references if r["step"] in {g + ".report" for g in self.groups}])
        group, stage = name.split(".")
        key = self.groups[group]
        local_intake = deepcopy(intake)
        local_intake["data_source"] = dict(id=raw[key]["source_binding"]["source_id"], sha256=raw[key]["input_sha256"])
        p = dict(registration_id=key, specialist_binding_sha256=digest(self.bindings[key]),
                 selection_sha256=digest(self.binding), raw_input=raw[key]["raw"],
                 source_binding=raw[key]["source_binding"], intake=local_intake)
        for prior in STAGES[:STAGES.index(stage)]:
            p[prior] = outputs[group + "." + prior]
        return p

    def _native_payload(self, p):
        return dict(bundle=p["facts"], interpretation=p["interpret"], selection=p["select"])

    def _interpret(self, p):
        if p["registration_id"] in self.legacy:
            return interpret_market(p["facts"])
        validate_market_bundle(p["facts"])
        return _result("interpret", bundle_sha256=digest(p["facts"]),
            checks=evidence_checks(self.bindings[p["registration_id"]], p["facts"]))

    def _select(self, p):
        key = p["registration_id"]
        if digest(p["interpret"]) != digest(self._interpret(p)):
            raise ValueError("Specialist interpretation binding mismatch.")
        if key in self.legacy:
            return select_strategies(p["interpret"], p["facts"], self.legacy[key].registry)
        return _result("select", registration_id=key, eligibility="ELIGIBLE" if all(
            row["status"] == "PASS" for row in p["interpret"]["checks"]) else "UNKNOWN",
            binding_sha256=digest(self.bindings[key]), input_sha256=digest(p["facts"]))

    def _assess(self, p):
        key = p["registration_id"]
        if digest(p["select"]) != digest(self._select(p)):
            raise ValueError("Specialist selection binding mismatch.")
        try:
            if key in self.legacy:
                native = self.legacy[key]._assessment(self._native_payload(p))
                status = {"UNKNOWN": "INCOMPLETE", "NO_TRADE": "NO_TRADE", "ELIGIBLE_NO_ENTRY": "NO_TRADE",
                          "STRATEGY_WITH_VALID_SETUP": "COMPLETE"}[native["decision"]]
            elif p["select"]["eligibility"] != "ELIGIBLE":
                native, status = None, "INCOMPLETE"
            else:
                native = self.registry.evaluate_specialist(key, p["facts"], profile_sha256=self.bindings[key]["profile_sha256"])
                status = {"COMPLETE": "COMPLETE", "NO_TRADE": "NO_TRADE", "UNKNOWN": "INCOMPLETE",
                          "INCOMPLETE": "INCOMPLETE", "WAITING": "NO_TRADE", "EXPIRED": "NO_TRADE",
                          "INVALIDATED": "NO_TRADE"}[native["status"]]
            return _result("assess", status=status, native=native, error=None)
        except Exception as exc:
            return _result("assess", status="INCOMPLETE", native=None, error=_error("SPECIALIST_EVALUATION_FAILED", exc))

    def _verify(self, p, request):
        key = p["registration_id"]
        original = deepcopy(request)
        original.input_payload = p["raw_input"]
        original.metadata["capability_contract"]["metadata"].pop("import_binding", None)
        reconstructed = legacy.native_execution.execute_factual_market_context_composition(original)
        if digest(reconstructed) != digest(p["facts"]) or digest(self._select(p)) != digest(p["select"]):
            raise ValueError("Independent specialist source/selection reconstruction mismatch.")
        native_verification = None
        error = p["assess"]["error"]
        if error is None:
            try:
                if key in self.legacy:
                    native_verification = self.legacy[key]._verify(dict(**self._native_payload(p),
                        raw_input=p["raw_input"], data_source=p["intake"]["data_source"], assessment=p["assess"]["native"]), request)
                    expected_status = {"UNKNOWN": "INCOMPLETE", "NO_TRADE": "NO_TRADE", "ELIGIBLE_NO_ENTRY": "NO_TRADE",
                                       "STRATEGY_WITH_VALID_SETUP": "COMPLETE"}[native_verification["decision"]]
                elif p["select"]["eligibility"] == "ELIGIBLE":
                    self.registry.verify_specialist(key, p["assess"]["native"], p["facts"],
                        profile_sha256=self.bindings[key]["profile_sha256"])
                    expected_status = {"COMPLETE": "COMPLETE", "NO_TRADE": "NO_TRADE", "UNKNOWN": "INCOMPLETE",
                        "INCOMPLETE": "INCOMPLETE", "WAITING": "NO_TRADE", "EXPIRED": "NO_TRADE",
                        "INVALIDATED": "NO_TRADE"}[p["assess"]["native"]["status"]]
                else:
                    if p["assess"]["native"] is not None:
                        raise ValueError("Assessment without sufficient declared evidence.")
                    expected_status = "INCOMPLETE"
                if p["assess"]["status"] != expected_status:
                    raise ValueError("Specialist status does not follow native evidence.")
            except Exception as exc:
                error = _error("SPECIALIST_VERIFICATION_FAILED", exc)
        return _result("verify", status="VERIFIED" if error is None else "NOT_VERIFIED", error=error,
                       native_verification=native_verification, input_sha256=digest(p))

    def _report(self, p):
        key = p["registration_id"]
        self._validate_verification(p["verify"], {k: v for k, v in p.items() if k != "verify"})
        verified = p["verify"]["status"] == "VERIFIED"
        native_report = None
        if verified and key in self.legacy:
            native_report = self.legacy[key]._report(dict(**self._native_payload(p), assessment=p["assess"]["native"],
                verification=p["verify"]["native_verification"], intake=p["intake"]))
        return _result("report", registration_id=key, binding=deepcopy(self.bindings[key]),
            source_binding=deepcopy(p["source_binding"]), input_sha256=digest(p["raw_input"]),
            status=p["assess"]["status"] if verified else "INCOMPLETE", verification=deepcopy(p["verify"]),
            native_result=deepcopy(p["assess"]["native"]) if verified else None, native_report=native_report,
            limitations=["RESEARCH_ONLY", "NO_FINANCIAL_AUTHORITY", "SOURCE_AUTHENTICATION_NOT_ESTABLISHED"])

    def _combined_report(self, p):
        if [row["registration_id"] for row in p["reports"]] != list(self.selected):
            raise ValueError("Combined report specialist selection mismatch.")
        if len(p["references"]) != len(self.selected):
            raise ValueError("Every specialist requires its own archived report.")
        for row, ref, group in zip(p["reports"], p["references"], self.groups):
            readonly_assessment(row)
            if (digest(row["binding"]) != digest(self.bindings[self.groups[group]]) or
                    row["status"] not in {"COMPLETE", "INCOMPLETE", "NO_TRADE"} or
                    ref["step"] != group + ".report" or ref["archive_status"] != "stored"
                    or ref["success"] is not True or ref["output_sha256"] != digest(row) or not ref.get("record_sha256")):
                raise ValueError("Specialist report archive binding mismatch.")
        complete = all(row["status"] != "INCOMPLETE" and row["verification"]["status"] == "VERIFIED" for row in p["reports"])
        return _result("report", status="COMPLETE" if complete else "INCOMPLETE", specialists=deepcopy(p["reports"]),
            references=deepcopy(p["references"]), consensus=False, combined_trade=None,
            summary="Afzonderlijke specialistbeoordelingen voltooid." if complete else
                    "Niet alle specialistbeoordelingen zijn volledig; zie de afzonderlijke resultaten.")

    @staticmethod
    def _validate_verification(result, p):
        readonly_assessment(result)
        if (result.get("contract") != CONTRACT + ".verify" or result.get("input_sha256") != digest(p)
                or result.get("status") not in {"VERIFIED", "NOT_VERIFIED"}
                or (result["status"] == "VERIFIED") is not (result.get("error") is None)
                or result["status"] == "VERIFIED" and p["assess"]["error"] is not None):
            raise ValueError("Specialist verification input/status mismatch.")

    def validate_output(self, name, result, p):
        stage = name.split(".")[-1]
        if stage == "facts":
            validate_market_bundle(result)
        elif stage in ("interpret", "select") and p["registration_id"] in self.legacy:
            expected = self._interpret(p) if stage == "interpret" else self._select(p)
            if digest(result) != digest(expected):
                raise ValueError("Legacy specialist context differs from its native owner.")
        else:
            readonly_assessment(result)
            if result.get("contract") != CONTRACT + "." + stage:
                raise ValueError("Specialist stage contract mismatch.")
            expected = (self._combined_report(p) if name == "report" else self._report(p) if stage == "report"
                        else self._interpret(p) if stage == "interpret" else self._select(p) if stage == "select" else None)
            if expected is not None and digest(result) != digest(expected):
                raise ValueError("Specialist output binding mismatch.")
            if stage == "verify":
                self._validate_verification(result, p)

    def criteria(self, outputs):
        report = outputs.get("report")
        verified = report is not None and all(row["verification"]["status"] == "VERIFIED" for row in report["specialists"])
        return dict(causal_evidence_bound=verified, interpretation_verified=verified, selection_verified=verified,
                    decision_verified=verified, market_evidence_sufficient=verified and report["status"] == "COMPLETE")

    def policy(self):
        return ExecutionPolicy("bounded_trading_specialists", 1, rules=[
            PolicyRule("allow_" + cap, 1, 1, PolicyDecision.ALLOW, division_name="trading", specialist_name=owner,
                capability_name=cap, permission_scope="read_only", adapter_name="local", execution_mode="local",
                risk_level="low", impact_level="limited") for owner, cap, _ in self.routes.values()])

    def register(self, runtime):
        bound = deepcopy(self)
        for step in self.template.steps:
            def execute(request, name=step.name):
                if digest(request.metadata["capability_contract"]["metadata"]["workflow_binding"]) != digest(bound.binding):
                    raise ValueError("Specialist workflow binding mismatch.")
                p = request.input_payload
                if name == "report":
                    return bound._combined_report(p)
                group, stage = name.split(".")
                key = bound.groups[group]
                if (p["registration_id"] != key or p["specialist_binding_sha256"] != digest(bound.bindings[key])
                        or p["selection_sha256"] != digest(bound.binding)
                        or digest(p["raw_input"]) != p["intake"]["data_source"]["sha256"]
                        or p["raw_input"]["requested_evaluation_timestamp"] != p["intake"]["evaluation_time"]):
                    raise ValueError("Specialist dispatch identity mismatch.")
                if stage == "facts":
                    original = deepcopy(request); original.input_payload = p["raw_input"]
                    return legacy.native_execution.execute_factual_market_context_composition(original)
                if stage == "verify":
                    return bound._verify(p, request)
                return getattr(bound, "_" + stage)(p)
            runtime.register(CapabilityExecutionContract(name=step.capability, division_name="trading",
                contract_id=self.routes[step.capability][2], permission_scope="read_only", retryable=False,
                input_schema={"required_fields": ["reports"] if step.name == "report" else ["registration_id", "raw_input"]},
                output_schema={"required_fields": ["composition", "evidence"] if step.name.endswith(".facts") else ["contract", "authority", "execution"]},
                metadata=dict(risk_level="low", impact_level="limited", workflow_binding=deepcopy(bound.binding))), execute)


def create_specialist_service(workflow, *, archive, policy=None):
    runtime = LocalExecutionRuntime()
    workflow.register(runtime)
    return CoreMissionControlService({"trading": SpecialistDivisionResolver(workflow.routes)},
        workflow=workflow, runtime=runtime, archive=archive, policy=policy)
