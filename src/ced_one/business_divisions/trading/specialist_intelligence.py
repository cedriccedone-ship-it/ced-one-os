"""Explicit host opt-in to specialist execution through existing Core Intelligence.

No additional CLI default or model-selected paths. A host installs this ordinary
GoalCapability in the existing GoalRegistry; the existing plan approval applies.
"""
from copy import deepcopy
from dataclasses import dataclass
import hashlib
from pathlib import Path

from ced_one.core.intelligence import GoalCapability, IntelligenceError, digest, strict_json, safe_text
from .historical_market_data import load_dataset
from .intelligence import _read, evaluation_time
from .specialist_mission import MultiSpecialistTradingWorkflow, create_specialist_service


@dataclass(frozen=True)
class LocalSpecialistSource:
    source_id: str
    histories_path: object = None
    dataset_path: object = None
    manifest_path: object = None
    max_csv_bytes: int = 16 * 1024 * 1024

    def __post_init__(self):
        safe_text(self.source_id, 256)
        if bool(self.histories_path) == bool(self.dataset_path) or bool(self.dataset_path) != bool(self.manifest_path):
            raise IntelligenceError("SELECT_ONE_LOCAL_SOURCE_FORMAT")

    def read(self):
        if self.histories_path:
            raw = _read(self.histories_path, 8 * 1024 * 1024)
            return dict(source_id=self.source_id, source_sha256=hashlib.sha256(raw).hexdigest(),
                        manifest_sha256=None, histories=strict_json(raw))
        dataset = load_dataset(self.dataset_path, self.manifest_path, max_csv_bytes=self.max_csv_bytes)
        return dict(source_id=self.source_id, source_sha256=dataset.dataset_sha256,
                    manifest_sha256=hashlib.sha256(dataset.manifest_json.encode()).hexdigest(),
                    histories=dataset.histories)


class RegisteredSpecialistInputs:
    """Host-owned registrations and files, user-selected exact registration IDs."""
    def __init__(self, *, registry, sources):
        self.registry = deepcopy(registry)
        self.sources = deepcopy(sources)
        if (type(sources) is not dict or not sources or
                any(key not in registry.specialist_bindings() or type(value) is not LocalSpecialistSource
                    for key, value in sources.items())):
            raise IntelligenceError("UNREGISTERED_SPECIALIST_SOURCE")

    def _prepared(self, slots):
        try:
            if type(slots) is not dict or set(slots) != {"subject", "local_time", "timezone", "specialist_ids"}:
                raise IntelligenceError("INVALID_SPECIALIST_SLOTS")
            for value in slots.values():
                safe_text(value, 256)
            if slots["subject"] != "XAUUSD":
                raise IntelligenceError("UNREGISTERED_TRADING_INPUT")
            selected = slots["specialist_ids"].split(",")
            if any(key not in self.sources for key in selected):
                raise IntelligenceError("UNREGISTERED_SPECIALIST_SELECTION")
            workflow = MultiSpecialistTradingWorkflow(self.registry, selected)
            at = evaluation_time(slots["local_time"], slots["timezone"])
            sources = {key: self.sources[key].read() for key in selected}
            prepared = workflow.prepare_request(user_goal="Beoordeel de expliciet geselecteerde XAUUSD-specialisten afzonderlijk.",
                                                evaluation_time=at, sources=sources)
            return workflow, sources, prepared
        except IntelligenceError:
            raise
        except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
            raise IntelligenceError("INVALID_SPECIALIST_SOURCE_OR_PROFILE") from None

    def prepare(self, slots):
        _, _, prepared = self._prepared(slots)
        return dict(slots=deepcopy(slots), inputs_sha256=prepared["inputs_sha256"],
                    specialists=prepared["specialists"], evaluation_time=prepared["intake"]["evaluation_time"])

    def preflight(self, slots):
        prepared = self.prepare(slots)
        ready = all(all(row["ready"] for row in specialist["coverage"].values()) for specialist in prepared["specialists"])
        return dict(contract="trading.specialist_input_preparation.v1", status="READY" if ready else "INCOMPLETE",
                    **prepared, financial_authority=False,
                    limitations=["Coverage only; no strategy assessment or source authentication."])

    def capability(self, archive):
        if any(Path(path).expanduser().resolve() == archive.path.resolve()
               for source in self.sources.values()
               for path in (source.histories_path, source.dataset_path, source.manifest_path) if path is not None):
            raise IntelligenceError("ARCHIVE_CANNOT_BE_A_SOURCE")

        def execute(args):
            if self.prepare(args["slots"]) != args:
                raise IntelligenceError("APPROVED_SPECIALIST_INPUT_CHANGED")
            workflow, sources, prepared = self._prepared(args["slots"])
            if prepared["inputs_sha256"] != args["inputs_sha256"]:
                raise IntelligenceError("APPROVED_SPECIALIST_INPUT_CHANGED")
            service = create_specialist_service(workflow, archive=archive, policy=workflow.policy())
            result = service.handle_mission(prepared["intake"], timeframe_histories=sources,
                                            approved_input_sha256=args["inputs_sha256"])
            if result.metadata.get("archive", {}).get("status") != "stored":
                raise IntelligenceError("TRADING_ARCHIVE_FAILED")
            record = archive.get(result.request_id)
            report = result.result_payload.get("report")
            if report is None or record.result.result_payload != result.result_payload:
                raise IntelligenceError("SPECIALIST_MISSION_STOPPED")
            sections = [dict(label="Gezamenlijke bewijsstatus", text=report["status"], locator="report.status")]
            references = [dict(mission_id=record.mission_id, record_sha256=record.record_sha256)]
            for row, ref in zip(report["specialists"], report["references"]):
                child = archive.get(ref["mission_id"])
                if child.record_sha256 != ref["record_sha256"] or digest(child.result.result_payload) != digest(row):
                    raise IntelligenceError("SPECIALIST_ARCHIVE_BINDING_MISMATCH")
                sections.append(dict(label=row["binding"]["specialist_id"] + " @ " + row["binding"]["specialist_version"],
                    text=row["registration_id"] + ": " + row["status"] + "; verificatie: " + row["verification"]["status"] +
                         ("; diagnose: " + row["verification"]["error"]["category"] if row["verification"]["error"] else ""),
                    locator="report.specialists." + row["registration_id"]))
                references.append(dict(mission_id=ref["mission_id"], record_sha256=ref["record_sha256"]))
            sections.append(dict(label="Beperkingen", text="Afzonderlijke beoordelingen; geen consensus, gezamenlijke trade of financiële bevoegdheid.",
                                 locator="report.consensus"))
            # Preserve the existing generic Core contract: UNKNOWN maps to the
            # session's INCOMPLETE state, never a successful joint assessment.
            return dict(sections=sections, references=references,
                        outcome="UNKNOWN" if report["status"] == "INCOMPLETE" else "COMPLETE", financial_authority=False)

        return GoalCapability("trading.specialists.analysis", "trading", "governed_specialist_analyst",
            "Beoordeel één of twee expliciet gekozen Trading-specialisten afzonderlijk; geen orders.",
            (("subject", "Welk instrument? Beschikbaar: XAUUSD."),
             ("local_time", "Welk lokaal tijdstip (YYYY-MM-DDTHH:MM:SS)?"),
             ("timezone", "Welke IANA-tijdzone?"),
             ("specialist_ids", "Welke één of twee registraties, kommagescheiden zonder spaties? Beschikbaar: " + ",".join(self.sources))),
            self.prepare, execute, "governed_specialist_analysis_v1")
