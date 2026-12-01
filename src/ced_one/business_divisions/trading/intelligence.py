"""Trading-owned bridge from generic goal slots to the existing native workflow.

Host-selected local files only. No model-selected paths or parameter generation.
Research profiles retain their original dates, windows and strategy rules.
"""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import hashlib

from ced_one.core.intelligence import GoalCapability, IntelligenceError, digest, strict_json, safe_text
from ced_one.core.mission import ANALYSIS_AUTHORITIES, DEFAULT_CONSTRAINTS
from .analysis_mission import TradingAnalysisWorkflow, create_analysis_service, analysis_policy, CRITERIA, factual_input
from .historical_market_data import load_dataset
from .market_regime import PRIMARY_TIMEFRAMES
from .validation import parse_timestamp, validate_history
from .causal_snapshot_availability import VALID_TIMEFRAME_DURATIONS


def evaluation_time(local_time, zone):
    try:
        naive = datetime.fromisoformat(local_time)
        if naive.tzinfo is not None or "T" not in local_time:
            raise ValueError()
        tz = ZoneInfo(zone)
        variants = [naive.replace(tzinfo=tz, fold=f) for f in (0, 1)]
        if any(v.astimezone(timezone.utc).astimezone(tz).replace(tzinfo=None) != naive for v in variants):
            raise ValueError()
        if variants[0].utcoffset() != variants[1].utcoffset():
            raise ValueError()  # Explicit UTC required for an ambiguous local clock.
        value = variants[0].astimezone(timezone.utc)
        if value > datetime.now(timezone.utc):
            raise ValueError()
        return value.isoformat().replace("+00:00", "Z")
    except (ValueError, ZoneInfoNotFoundError, OverflowError):
        raise IntelligenceError("EXPLICIT_UNAMBIGUOUS_HISTORICAL_TIME_REQUIRED") from None


def _read(path, limit):
    with Path(path).open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise IntelligenceError("LOCAL_SOURCE_SIZE_LIMIT")
    return raw


class LocalTradingInputs:
    def __init__(self, *, source_id, profile_id, profiles_path, histories_path=None,
                 dataset_path=None, manifest_path=None, max_csv_bytes=16 * 1024 * 1024):
        if bool(histories_path) == bool(dataset_path) or bool(dataset_path) != bool(manifest_path):
            raise IntelligenceError("SELECT_ONE_LOCAL_SOURCE_FORMAT")
        self.source_id, self.profile_id = source_id, profile_id
        self.profiles_path = Path(profiles_path)
        self.histories_path = Path(histories_path) if histories_path else None
        self.dataset_path = Path(dataset_path) if dataset_path else None
        self.manifest_path = Path(manifest_path) if manifest_path else None
        self.max_csv_bytes = max_csv_bytes

    def prepare(self, slots):
        if (slots["subject"] != "XAUUSD" or slots["source_id"] != self.source_id
                or slots["profile_id"] != self.profile_id):
            raise IntelligenceError("UNREGISTERED_TRADING_INPUT")
        at = evaluation_time(slots["local_time"], slots["timezone"])
        profile_raw = _read(self.profiles_path, 65536)
        profiles = strict_json(profile_raw)
        # Accept an existing single replay profile without changing its native definition.
        if type(profiles) is dict and {"strategy_definition", "setup_ordinal", "entry_validity_duration_seconds"} <= profiles.keys():
            profiles = [{key: profiles[key] for key in
                         ("strategy_definition", "setup_ordinal", "entry_validity_duration_seconds")}]
        workflow = TradingAnalysisWorkflow(profiles)
        boundary = parse_timestamp(at)
        for profile in profiles:
            founding = parse_timestamp(profile["strategy_definition"]["configuration"]["founding_start"])
            if not 0 <= (boundary - founding).total_seconds() <= 180 * 60:
                raise IntelligenceError("TIME_OUTSIDE_REGISTERED_PROFILE_DOMAIN")
        if self.histories_path:
            raw = _read(self.histories_path, 8 * 1024 * 1024)
            histories = strict_json(raw)
            source_hash = hashlib.sha256(raw).hexdigest()
            manifest_hash = None
        else:
            dataset = load_dataset(self.dataset_path, self.manifest_path, max_csv_bytes=self.max_csv_bytes)
            histories = dataset.histories
            source_hash = dataset.dataset_sha256
            manifest_hash = hashlib.sha256(dataset.manifest_json.encode()).hexdigest()
        # Slice only the explicitly registered native history domains, never fill gaps.
        selected = {}
        for tf in PRIMARY_TIMEFRAMES:
            start = min(parse_timestamp(p["strategy_definition"]["configuration"]["history_starts"][tf]) for p in profiles)
            selected[tf] = [deepcopy(row) for row in histories.get(tf, [])
                            if start <= parse_timestamp(row["timestamp"]) and
                            parse_timestamp(row["timestamp"]) + VALID_TIMEFRAME_DURATIONS[tf] <= boundary]
        intake = dict(user_goal="Verklaar de markt en de geschiktheid van de geregistreerde strategie.",
                      context={"source_file_sha256": source_hash, "manifest_file_sha256": manifest_hash,
                               "profile_file_sha256": hashlib.sha256(profile_raw).hexdigest()},
                      symbol="XAUUSD", evaluation_time=at,
                      data_source={"id": self.source_id, "sha256": ""},
                      constraints=list(DEFAULT_CONSTRAINTS), desired_output="EXPLAINED_ANALYSIS",
                      success_criteria=list(CRITERIA), allowed_authorities=dict(ANALYSIS_AUTHORITIES))
        intake["data_source"]["sha256"] = digest(factual_input(intake, selected))
        workflow.prepare_input(intake, selected)
        return dict(slots=deepcopy(slots), intake=intake, histories=selected, profiles=profiles)

    def preflight(self, slots):
        """Read-only input checks, without market interpretation or a mission.

        READY refers only to the registered history grids and product bounds.
        It cannot establish resolved market structure or strategy suitability.
        """
        try:
            if type(slots) is not dict or set(slots) != {"subject", "local_time", "timezone", "source_id", "profile_id"}:
                raise IntelligenceError("INVALID_PREPARATION_SLOTS")
            for value in slots.values():
                safe_text(value, 256)
            prepared = self.prepare(slots)
            boundary = parse_timestamp(prepared["intake"]["evaluation_time"])
            coverage, periods = {}, []
            for profile in prepared["profiles"]:
                definition = profile["strategy_definition"]
                founding = parse_timestamp(definition["configuration"]["founding_start"])
                periods.append(dict(direction=definition["direction"],
                    evaluation_start=founding.isoformat().replace("+00:00", "Z"),
                    evaluation_end=(founding + timedelta(minutes=180)).isoformat().replace("+00:00", "Z")))
            for tf in PRIMARY_TIMEFRAMES:
                rows = prepared["histories"][tf]
                if validate_history(rows, allow_empty=True):
                    raise IntelligenceError("INVALID_LOCAL_CANDLE_HISTORY")
                duration = VALID_TIMEFRAME_DURATIONS[tf]
                timestamps = [parse_timestamp(row["timestamp"]) for row in rows]
                required = set()
                # Same configured grids used by native strategy selection. Each
                # profile domain is already bounded to 512 candles by prepare().
                for profile in prepared["profiles"]:
                    cursor = parse_timestamp(profile["strategy_definition"]["configuration"]["history_starts"][tf])
                    while cursor + duration <= boundary:
                        required.add(cursor)
                        cursor += duration
                missing = sorted(required - set(timestamps))
                cutoff = timestamps[-1] + duration if timestamps else None
                coverage[tf] = dict(closed_candles=len(rows), required_candles=len(required),
                    missing_candles=len(missing),
                    first_missing_timestamp=missing[0].isoformat().replace("+00:00", "Z") if missing else None,
                    effective_causal_cutoff=cutoff.isoformat().replace("+00:00", "Z") if cutoff else None,
                    source_current=cutoff is not None and boundary - cutoff < duration,
                    history_contiguous=bool(rows) and all(b - a == duration for a, b in zip(timestamps, timestamps[1:])))
        except IntelligenceError:
            raise
        except OSError:
            raise IntelligenceError("HOST_SOURCE_UNAVAILABLE") from None
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            # Never display raw parser exceptions or source contents in the UI.
            raise IntelligenceError("INVALID_LOCAL_SOURCE_OR_PROFILE") from None
        ready = all(not row["missing_candles"] and row["source_current"] and row["history_contiguous"]
                    for row in coverage.values())
        return dict(contract="trading.input_preparation.v1", status="READY" if ready else "INCOMPLETE",
            slots=deepcopy(slots), evaluation_time=prepared["intake"]["evaluation_time"],
            inputs_sha256=digest(prepared), source_binding=prepared["intake"]["context"],
            profile_periods=periods, coverage=coverage, financial_authority=False,
            limitations=["Alleen bron-, profiel- en dekkingscontrole; geen strategiebeoordeling.",
                         "Volledige candles garanderen geen opgeloste marktstructuur of geldige setup.",
                         "Bronauthenticiteit is niet onafhankelijk vastgesteld; geen handelsbevoegdheid."])

    def capability(self, archive):
        def binding(slots, prepared):
            # Public plan is small; raw prices are never sent to the language model.
            return dict(slots=deepcopy(slots), evaluation_time=prepared["intake"]["evaluation_time"],
                        inputs_sha256=digest(prepared), source_binding=prepared["intake"]["context"])

        def prepare(slots):
            return binding(slots, self.prepare(slots))

        def execute(args):
            prepared = self.prepare(args["slots"])
            if binding(args["slots"], prepared) != args:
                raise IntelligenceError("APPROVED_SOURCE_CHANGED")
            service = create_analysis_service(profiles=prepared["profiles"], archive=archive, policy=analysis_policy())
            result = service.handle_mission(prepared["intake"], timeframe_histories=prepared["histories"])
            if result.metadata.get("archive", {}).get("status") != "stored":
                raise IntelligenceError("TRADING_ARCHIVE_FAILED")
            record = archive.get(result.request_id)
            report = result.result_payload.get("report")
            if (report is None or report["verification"]["status"] != "VERIFIED"
                    or report["verification"]["decision"] != report["decision"]
                    or any(v is not False for v in report["authority"].values())
                    or record.result.result_payload != result.result_payload):
                raise IntelligenceError("TRADING_RESULT_NOT_VERIFIED")
            sections = [
                ("Uitkomst", report["summary"], "report.summary"),
                ("Evaluatietijd (UTC)", report["evaluation_time"], "report.evaluation_time"),
                ("Marktinterpretatie", report["regime"] + ": " + "; ".join(report["interpretation"]["reasons"]), "report.interpretation"),
                ("Strategieselectie", report["selection"]["decision"], "report.selection.decision"),
            ]
            for selected in report["selection"]["assessments"]:
                sections.append(("Strategiegeschiktheid", selected["strategy_id"] + " " + selected["direction"]
                    + ": " + selected["eligibility"] + "; " + "; ".join(selected["reasons"]), "report.selection.assessments"))
            for tf in ("H4", "H1", "M15", "M5", "M1"):
                frame = report["interpretation"]["timeframes"][tf]
                structure = frame["facts"].get("market_structure", {})
                observed = (structure.get("value") or {}).get("structure_state", "UNKNOWN")
                sections.append(("Marktfeiten " + tf,
                    "Bron actueel: " + str(frame["source_current"]) + "; doorlopende historie: " + str(frame["history_contiguous"])
                    + ("; native structuur: " + observed if tf != "M1" else "; entrybetekenis alleen via de native strategie"),
                    "report.interpretation.timeframes." + tf))
            for row in report["native_outcomes"]:
                sections.append(("Native setup", row["status"] + ": " + row["reason"], "report.native_outcomes"))
                if row["candidate"] is not None:
                    candidate = row["candidate"]
                    sections.append(("Technische referentie", candidate["direction"] + "; entry "
                        + str(candidate["entry_reference"]["value"]) + "; stop " + str(candidate["stop_reference"]["value"])
                        + "; geen order of financiële goedkeuring", "report.native_outcomes.candidate"))
            uncertainties = report["interpretation"]["uncertainties"]
            sections.append(("Ontbrekend of onzeker bewijs", str(len(uncertainties)) +
                " gemelde onzekerheden; volledige bronverwijzingen staan in het opgeslagen rapport.", "report.interpretation.uncertainties"))
            sections.append(("Beperkingen", "; ".join(report["limitations"]), "report.limitations"))
            return dict(sections=[dict(label=a, text=b, locator=c) for a, b, c in sections],
                        references=[dict(mission_id=record.mission_id, record_sha256=record.record_sha256)],
                        outcome=report["decision"], financial_authority=False)

        return GoalCapability("trading.analysis", "trading", "governed_market_analyst",
            "Analyseer XAUUSD historisch met Strategy #1; geen orders of financiële toestemming.",
            (("subject", "Welk instrument? Beschikbaar: XAUUSD."),
             ("local_time", "Welk lokaal tijdstip (YYYY-MM-DDTHH:MM:SS)?"),
             ("timezone", "Welke IANA-tijdzone, bijvoorbeeld Europe/Amsterdam of UTC?"),
             ("source_id", "Welke toegestane databron? Beschikbaar: " + self.source_id),
             ("profile_id", "Welk goedgekeurd onderzoeksprofiel? Beschikbaar: " + self.profile_id)),
            prepare, execute, "native_trading_analysis_v1")
