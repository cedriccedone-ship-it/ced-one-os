"""Local interactive Core workflow. No network without host opt-in and preview consent."""
import argparse
from pathlib import Path

from ced_one.core.intelligence import GoalRegistry, IntelligenceError, canonical
from ced_one.core.intelligence_application import (
    IntelligenceSession, ReadOnlyMissionArchive, history_capability, read_session,
)
from ced_one.integrations.openai_model import ModelConfig, OpenAIIntentAdapter
from ced_one.memory.mission_store import SQLiteMissionArchive, ArchiveError
from ced_one.business_divisions.trading.intelligence import LocalTradingInputs


def interact(session, *, allow_network=False, question=None, ask=input, show=print):
    """Explicit confirmations are UI decisions; model content never answers them."""
    try:
        preview = session.start(question or ask("Opdracht: "))
        show("Modelvoorstel via " + preview["destination"])
        show("Deze gegevens worden verzonden; marktdata en missiearchieven blijven lokaal:")
        show(canonical(preview))
        if not allow_network:
            show("Netwerktoegang niet toegestaan. Host-opt-in --allow-network ontbreekt.")
            session.cancel()
            return 1
        if ask("Toestaan voor precies deze aanvraag? Typ VERSTUUR: ") != "VERSTUUR":
            session.cancel()
            return 1
        session.interpret(preview["request_sha256"])
        while session.state["status"] in {"NEEDS_CLARIFICATION", "NEEDS_CORRECTION", "AWAITING_APPROVAL"}:
            state = session.state
            show("Oorspronkelijke vraag: " + state["original_question"])
            show("Gevalideerd voorstel: " + canonical(state["intent"]))
            if state["status"] == "NEEDS_CLARIFICATION":
                missing = state["proposal"]["missing"][0]
                answer = ask(missing["question"] + " (:stop om te stoppen) ")
                if answer == ":stop":
                    session.cancel()
                    return 1
                session.clarify(missing["field"], answer)
            elif state["status"] == "NEEDS_CORRECTION":
                show("De invoer past niet bij de geregistreerde bron, tijdzone of profielgrenzen.")
                show("Reden: " + state["error"])
                show("Beschikbare velden: " + ", ".join(state["intent"]["slots"]))
                field = ask("Welk veld corrigeren? (:stop om te stoppen) ")
                if field == ":stop":
                    session.cancel()
                    return 1
                session.clarify(field, ask("Nieuwe waarde: "))
            else:
                show("Voorgenomen missie: " + canonical(state["proposal"]["plan"]))
                show("Alleen lokale analyse en archivering; geen handels- of brokerbevoegdheid.")
                answer = ask("Typ UITVOEREN, een veldnaam om te corrigeren, of :stop: ")
                if answer == ":stop":
                    session.cancel()
                    return 1
                if answer != "UITVOEREN":
                    session.clarify(answer, ask("Nieuwe waarde: "))
                    continue
                session.execute(state["proposal"]["plan_sha256"],
                                progress=lambda step: show("Bezig: " + step))
        if session.state["report"]:
            show(session.state["report"]["explanation"])
            show("Bewijs: " + canonical(session.state["report"]["evidence"]["references"]))
        show("Status: " + session.state["status"])
        show("Teruglezen met missie-ID en SHA256: " + canonical(session.last_reference))
        return 0 if session.state["status"] == "COMPLETED" else 1
    except (EOFError, KeyboardInterrupt):
        session.state.update(status="INTERRUPTED", error="USER_INTERRUPTED")
        session._save()
        show("Gestopt; er wordt niets automatisch hervat.")
        return 1
    except IntelligenceError as exc:
        show("Fout: " + str(exc))
        if session.last_reference is not None:
            show("Laatst opgeslagen toestand: " + canonical(session.last_reference))
        return 2


def parser():
    p = argparse.ArgumentParser(description="CED-One: gebruikersdoel naar gecontroleerde analyse")
    p.add_argument("--archive", required=True)
    p.add_argument("--question")
    p.add_argument("--allow-network", action="store_true")
    p.add_argument("--histories")
    p.add_argument("--dataset")
    p.add_argument("--manifest")
    p.add_argument("--profiles")
    p.add_argument("--source-id")
    p.add_argument("--profile-id")
    p.add_argument("--max-csv-mib", type=int, choices=(16, 256), default=16)
    p.add_argument("--read")
    p.add_argument("--record-sha256")
    p.add_argument("--previous-mission-id")
    p.add_argument("--previous-record-sha256")
    return p


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        archive_path = Path(args.archive).expanduser().resolve()
        if args.read:
            record = read_session(ReadOnlyMissionArchive(archive_path), args.read, args.record_sha256)
            print(canonical(record.result.result_payload))
            return 0
        if bool(args.previous_mission_id) != bool(args.previous_record_sha256):
            raise IntelligenceError("COMPLETE_HISTORY_REFERENCE_REQUIRED")
        if args.record_sha256:
            raise IntelligenceError("READ_MODE_REQUIRED")
        archive = SQLiteMissionArchive(archive_path)
        readonly = ReadOnlyMissionArchive(archive_path)
        entries = [history_capability(readonly)]
        if args.histories or args.dataset:
            if not all((args.profiles, args.source_id, args.profile_id)):
                raise IntelligenceError("HOST_SOURCE_AND_PROFILE_REGISTRATION_REQUIRED")
            paths = [p for p in (args.histories, args.dataset, args.manifest, args.profiles) if p]
            if any(Path(p).expanduser().resolve() == archive_path for p in paths):
                raise IntelligenceError("ARCHIVE_CANNOT_BE_A_SOURCE")
            if args.max_csv_mib == 256:
                print("Bronimport kan tot 256 MiB lezen en meer werkgeheugen gebruiken; geen jaarscan.")
            source = LocalTradingInputs(source_id=args.source_id, profile_id=args.profile_id,
                profiles_path=args.profiles, histories_path=args.histories, dataset_path=args.dataset,
                manifest_path=args.manifest, max_csv_bytes=args.max_csv_mib * 1024 * 1024)
            entries.append(source.capability(archive))
        adapter = OpenAIIntentAdapter(ModelConfig.from_environment())
        previous = dict(mission_id=args.previous_mission_id, record_sha256=args.previous_record_sha256) if args.previous_mission_id else None
        session = IntelligenceSession(registry=GoalRegistry(entries), adapter=adapter, archive=archive, previous=previous)
        return interact(session, allow_network=args.allow_network, question=args.question)
    except (IntelligenceError, ArchiveError) as exc:
        print("Fout: " + (str(exc) if isinstance(exc, IntelligenceError) else exc.code))
        return 2
    except (OSError, ValueError, TypeError):
        print("Fout: LOCAL_CONFIGURATION_OR_INPUT_INVALID")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
