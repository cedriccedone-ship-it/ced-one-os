"""Bounded synthetic integration: the model is mocked; native Trading is real."""
from copy import deepcopy
import json

import pytest

from ced_one.core.intelligence import GoalRegistry, IntelligenceError, digest
from ced_one.core.intelligence_application import IntelligenceSession
from ced_one.business_divisions.trading.intelligence import LocalTradingInputs, evaluation_time
from ced_one.memory.mission_store import SQLiteMissionArchive
from tests.test_analysis_mission import inputs
from tests.test_core_intelligence import OfflineAdapter, proposal


def configured(tmp_path, monkeypatch, variant="candidate"):
    monkeypatch.setenv("OPENAI_API_KEY", "offline-fixture")
    intake, histories, profiles = inputs(missing="H4" if variant == "unknown" else None,
                                        opposite=variant == "no_trade")
    hp, pp = tmp_path / "histories.json", tmp_path / "profiles.json"
    hp.write_text(json.dumps(histories))
    pp.write_text(json.dumps(profiles))
    archive = SQLiteMissionArchive(tmp_path / "missions.sqlite")
    source = LocalTradingInputs(source_id="synthetic", profile_id="approved", histories_path=hp, profiles_path=pp)
    slots = dict(subject="XAUUSD", local_time=intake["evaluation_time"].replace("Z", ""),
                 timezone="UTC", source_id="synthetic", profile_id="approved")
    adapter = OfflineAdapter(proposal("trading.analysis", slots))
    session = IntelligenceSession(registry=GoalRegistry([source.capability(archive)]), adapter=adapter, archive=archive)
    return session, source, slots, hp, pp


@pytest.mark.parametrize("variant,decision,status", [
    ("candidate", "STRATEGY_WITH_VALID_SETUP", "COMPLETED"),
    ("unknown", "UNKNOWN", "INCOMPLETE"),
    ("no_trade", "NO_TRADE", "COMPLETED"),
])
def test_language_to_real_verified_native_trading_and_memory(tmp_path, monkeypatch, variant, decision, status):
    session, source, slots, hp, pp = configured(tmp_path, monkeypatch, variant)
    before = hp.read_bytes(), pp.read_bytes()
    preview = session.start("Analyseer XAUUSD en vertel of de strategie past.")
    session.interpret(preview["request_sha256"])
    assert session.state["status"] == "AWAITING_APPROVAL"
    result = session.execute(session.state["proposal"]["plan_sha256"])
    assert result["status"] == status
    evidence = result["report"]["evidence"]
    assert evidence["outcome"] == decision and evidence["financial_authority"] is False
    ref = evidence["references"][0]
    original = session.archive.get(ref["mission_id"])
    assert original.record_sha256 == ref["record_sha256"]
    native = original.result.result_payload
    assert native["report"]["decision"] == decision
    assert native["report"]["verification"]["status"] == "VERIFIED"
    assert [c["step"] for c in native["child_missions"]] == ["facts", "interpret", "select", "assess", "verify", "report"]
    assert hp.read_bytes() == before[0] and pp.read_bytes() == before[1]
    # Only natural-language intent and capability descriptors went to the provider.
    wire = json.dumps(session.adapter.sent)
    assert "timeframe_histories" not in wire and "native_assessment" not in wire
    assert str(tmp_path) not in wire


@pytest.mark.parametrize("time,zone", [
    ("2025-10-26T02:30:00", "Europe/Amsterdam"),  # Ambiguous fall-back hour.
    ("2025-03-30T02:30:00", "Europe/Amsterdam"),  # Nonexistent spring-forward hour.
    ("2025-10-15T14:00:00", ""),
    ("2025-10-15T14:00:00Z", "Europe/Amsterdam"),
    ("2099-10-15T14:00:00", "UTC"),
])
def test_timezones_never_silently_default(time, zone):
    with pytest.raises(IntelligenceError): evaluation_time(time, zone)


def test_example_time_is_explicitly_converted():
    assert evaluation_time("2025-10-15T14:00:00", "Europe/Amsterdam") == "2025-10-15T12:00:00Z"


def test_source_change_after_approval_prevents_analysis(tmp_path, monkeypatch):
    s, source, slots, hp, pp = configured(tmp_path, monkeypatch)
    preview = s.start("Analyseer")
    s.interpret(preview["request_sha256"])
    approval = s.state["proposal"]["plan_sha256"]
    hp.write_text(hp.read_text() + "\n")
    monkeypatch.setattr("ced_one.business_divisions.trading.intelligence.create_analysis_service",
                        lambda **kwargs: pytest.fail("must not execute"))
    with pytest.raises(IntelligenceError, match="EXACT_PLAN"):
        s.execute(approval)


def test_mismatching_profile_requires_correction_without_rewriting(tmp_path, monkeypatch):
    s, source, slots, hp, pp = configured(tmp_path, monkeypatch)
    before = pp.read_bytes()
    slots["local_time"] = "2025-10-15T14:00:00"
    s.adapter.value = proposal("trading.analysis", slots)
    preview = s.start("Analyseer 15 oktober")
    s.interpret(preview["request_sha256"])
    assert s.state["status"] == "NEEDS_CORRECTION"
    assert pp.read_bytes() == before


def test_wrong_source_and_unregistered_profile_are_rejected(tmp_path, monkeypatch):
    s, source, slots, *_ = configured(tmp_path, monkeypatch)
    for field in ("source_id", "profile_id", "subject"):
        invalid = {**slots, field: "invented"}
        with pytest.raises(IntelligenceError, match="UNREGISTERED"):
            source.prepare(invalid)


def test_missing_source_is_recorded_without_losing_question(tmp_path, monkeypatch):
    s, source, slots, hp, pp = configured(tmp_path, monkeypatch)
    hp.unlink()  # A disposable test fixture, never the original research inputs.
    preview = s.start("Analyseer deze lokale bron")
    s.interpret(preview["request_sha256"])
    assert s.state["status"] == "NEEDS_CORRECTION"
    assert s.state["error"] == "HOST_SOURCE_UNAVAILABLE"
    assert s.state["original_question"] == "Analyseer deze lokale bron"
    assert s.archive.get(s.last_reference["mission_id"]).result.result_payload == s.state
