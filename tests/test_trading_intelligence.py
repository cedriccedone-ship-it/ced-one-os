"""Bounded synthetic integration: the model is mocked; native Trading is real."""
from copy import deepcopy
import csv
from datetime import timedelta
import hashlib
import json

import pytest

from ced_one.core.intelligence import GoalRegistry, IntelligenceError, digest
from ced_one.core.intelligence_application import IntelligenceSession
from ced_one.business_divisions.trading.intelligence import LocalTradingInputs, evaluation_time
from ced_one.business_divisions.trading.historical_market_data import CONTRACT, ORDER, stamp
from ced_one.business_divisions.trading.causal_snapshot_availability import VALID_TIMEFRAME_DURATIONS
from ced_one.business_divisions.trading.validation import parse_timestamp
from ced_one.memory.mission_store import SQLiteMissionArchive
from tests.test_analysis_mission import inputs
from tests.test_core_intelligence import OfflineAdapter, proposal


@pytest.fixture(params=("json", "csv"))
def source_format(request):
    return request.param


def write_source(tmp_path, histories, source_format):
    """Export the same small native fixture through each public input route."""
    if source_format == "json":
        path = tmp_path / "histories.json"
        path.write_text(json.dumps(histories), encoding="utf-8")
        return path, dict(histories_path=path)
    path, manifest_path = tmp_path / "candles.csv", tmp_path / "manifest.json"
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=("timeframe", "timestamp", "open", "high", "low", "close"))
        writer.writeheader()
        for tf in ORDER:
            writer.writerows(dict(timeframe=tf, **row) for row in histories.get(tf, []))
    specs = {tf: dict(anchor=rows[0]["timestamp"], coverage_start=rows[0]["timestamp"],
                      coverage_end=stamp(parse_timestamp(rows[-1]["timestamp"]) + VALID_TIMEFRAME_DURATIONS[tf]))
             for tf, rows in histories.items() if rows}
    manifest = dict(contract=CONTRACT, symbol="XAUUSD", source_namespace="synthetic", dataset_id="tiny",
                    dataset_revision="v1", price_basis="MID", csv_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                    timeframes=specs, sessions=[dict(open=specs["M1"]["coverage_start"],
                                                   close=specs["M1"]["coverage_end"])], dataset_end=None)
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return path, dict(dataset_path=path, manifest_path=manifest_path)


def configured(tmp_path, monkeypatch, variant="candidate", *, source_format="json"):
    monkeypatch.setenv("OPENAI_API_KEY", "offline-fixture")
    intake, histories, profiles = inputs(30 if variant == "waiting" else 31,
                                        missing="H4" if variant == "unknown" else None,
                                        opposite=variant == "no_trade")
    hp, source_args = write_source(tmp_path, histories, source_format)
    pp = tmp_path / "profiles.json"
    pp.write_text(json.dumps(profiles))
    archive = SQLiteMissionArchive(tmp_path / "missions.sqlite")
    source = LocalTradingInputs(source_id="synthetic", profile_id="approved", profiles_path=pp, **source_args)
    slots = dict(subject="XAUUSD", local_time=intake["evaluation_time"].replace("Z", ""),
                 timezone="UTC", source_id="synthetic", profile_id="approved")
    adapter = OfflineAdapter(proposal("trading.analysis", slots))
    session = IntelligenceSession(registry=GoalRegistry([source.capability(archive)]), adapter=adapter, archive=archive)
    return session, source, slots, hp, pp


@pytest.mark.parametrize("variant,decision,status", [
    ("candidate", "STRATEGY_WITH_VALID_SETUP", "COMPLETED"),
    ("unknown", "UNKNOWN", "INCOMPLETE"),
    ("no_trade", "NO_TRADE", "COMPLETED"),
    ("waiting", "ELIGIBLE_NO_ENTRY", "COMPLETED"),
])
def test_language_to_real_verified_native_trading_and_memory(tmp_path, monkeypatch, source_format, variant, decision, status):
    session, source, slots, hp, pp = configured(tmp_path, monkeypatch, variant, source_format=source_format)
    protected = [hp, pp] + ([source.manifest_path] if source.manifest_path else [])
    before = {path: path.read_bytes() for path in protected}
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
    assert all(path.read_bytes() == raw for path, raw in before.items())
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


def test_source_change_after_approval_prevents_analysis(tmp_path, monkeypatch, source_format):
    s, source, slots, hp, pp = configured(tmp_path, monkeypatch, source_format=source_format)
    preview = s.start("Analyseer")
    s.interpret(preview["request_sha256"])
    approval = s.state["proposal"]["plan_sha256"]
    hp.write_text(hp.read_text() + "\n")
    monkeypatch.setattr("ced_one.business_divisions.trading.intelligence.create_analysis_service",
                        lambda **kwargs: pytest.fail("must not execute"))
    expected = "EXACT_PLAN_APPROVAL_REQUIRED" if source_format == "json" else "APPROVED_INPUT_NO_LONGER_VALID"
    with pytest.raises(IntelligenceError, match="^" + expected + "$"):
        s.execute(approval)


def test_mismatching_profile_requires_correction_without_rewriting(tmp_path, monkeypatch, source_format):
    s, source, slots, hp, pp = configured(tmp_path, monkeypatch, source_format=source_format)
    before = pp.read_bytes()
    slots["local_time"] = "2025-10-15T14:00:00"
    s.adapter.value = proposal("trading.analysis", slots)
    preview = s.start("Analyseer 15 oktober")
    s.interpret(preview["request_sha256"])
    assert s.state["status"] == "NEEDS_CORRECTION"
    assert pp.read_bytes() == before


def test_wrong_source_and_unregistered_profile_are_rejected(tmp_path, monkeypatch, source_format):
    s, source, slots, *_ = configured(tmp_path, monkeypatch, source_format=source_format)
    for field in ("source_id", "profile_id", "subject"):
        invalid = {**slots, field: "invented"}
        with pytest.raises(IntelligenceError, match="UNREGISTERED"):
            source.prepare(invalid)


def test_missing_source_is_recorded_without_losing_question(tmp_path, monkeypatch, source_format):
    s, source, slots, hp, pp = configured(tmp_path, monkeypatch, source_format=source_format)
    hp.unlink()  # A disposable test fixture, never the original research inputs.
    preview = s.start("Analyseer deze lokale bron")
    s.interpret(preview["request_sha256"])
    assert s.state["status"] == "NEEDS_CORRECTION"
    assert s.state["error"] == "HOST_SOURCE_UNAVAILABLE"
    assert s.state["original_question"] == "Analyseer deze lokale bron"
    assert s.archive.get(s.last_reference["mission_id"]).result.result_payload == s.state


@pytest.mark.parametrize("target", ["source", "profiles"])
def test_bridge_size_errors_are_archived_without_execution(tmp_path, monkeypatch, source_format, target):
    s, source, slots, hp, pp = configured(tmp_path, monkeypatch, source_format=source_format)
    if target == "profiles":
        path, limit = pp, 65536
    elif source_format == "json":
        path, limit = hp, 8 * 1024 * 1024
    else:
        path, limit = hp, hp.stat().st_size - 1
        source.max_csv_bytes = limit
    if target == "profiles" or source_format == "json":
        with path.open("r+b") as stream:
            stream.truncate(limit + 1)
    before = hp.read_bytes(), pp.read_bytes()
    monkeypatch.setattr("ced_one.business_divisions.trading.intelligence.create_analysis_service",
                        lambda **kwargs: pytest.fail("must not execute"))
    preview = s.start("Analyseer deze lokale bron")
    s.interpret(preview["request_sha256"])
    assert s.state["status"] == "NEEDS_CORRECTION"
    assert s.state["error"] == ("DOMAIN_ARGUMENTS_INVALID" if source_format == "csv" and target == "source"
                                  else "LOCAL_SOURCE_SIZE_LIMIT")
    with pytest.raises(IntelligenceError, match="PLAN_NOT_READY"):
        s.execute()
    assert s.archive.get(s.last_reference["mission_id"]).result.result_payload == s.state
    assert (hp.read_bytes(), pp.read_bytes()) == before


@pytest.mark.parametrize("mutation", ["malformed", "duplicate", "nonfinite"])
def test_invalid_json_never_becomes_an_executable_plan(tmp_path, monkeypatch, mutation):
    s, source, slots, hp, pp = configured(tmp_path, monkeypatch)
    hp.write_text({"malformed": "{", "duplicate": '{"H4":[],"H4":[]}',
                   "nonfinite": '{"H4":NaN}'}[mutation])
    preview = s.start("Analyseer")
    s.interpret(preview["request_sha256"])
    assert s.state["status"] == "NEEDS_CORRECTION"
    assert s.state["error"] == "INVALID_JSON"
    assert s.state["proposal"] is None
    assert all(s.archive.get(ref["mission_id"]).result.capability == "core.interpret_intent"
               for ref in s.state["children"])


@pytest.mark.parametrize("mutation", ["hash", "header", "manifest", "missing_manifest"])
def test_invalid_csv_or_manifest_never_becomes_an_executable_plan(tmp_path, monkeypatch, mutation):
    s, source, slots, hp, pp = configured(tmp_path, monkeypatch, source_format="csv")
    if mutation == "hash":
        hp.write_bytes(hp.read_bytes() + b"\n")
    elif mutation == "header":
        hp.write_text("incorrect,header\n")
        manifest = json.loads(source.manifest_path.read_text())
        manifest["csv_sha256"] = hashlib.sha256(hp.read_bytes()).hexdigest()
        source.manifest_path.write_text(json.dumps(manifest))
    elif mutation == "manifest":
        source.manifest_path.write_text("{}")
    else:
        source.manifest_path.unlink()
    before = hp.read_bytes(), pp.read_bytes()
    preview = s.start("Analyseer")
    s.interpret(preview["request_sha256"])
    assert s.state["status"] == "NEEDS_CORRECTION"
    assert s.state["error"] == ("HOST_SOURCE_UNAVAILABLE" if mutation == "missing_manifest"
                                  else "DOMAIN_ARGUMENTS_INVALID")
    assert s.state["proposal"] is None
    assert (hp.read_bytes(), pp.read_bytes()) == before
    assert all(s.archive.get(ref["mission_id"]).result.capability == "core.interpret_intent"
               for ref in s.state["children"])


@pytest.mark.parametrize("minutes,accepted", [(-1, False), (0, True), (180, True), (181, False)])
def test_profile_time_boundaries_are_identical_for_both_routes(tmp_path, monkeypatch, source_format, minutes, accepted):
    s, source, slots, hp, pp = configured(tmp_path, monkeypatch, source_format=source_format)
    profile_raw = pp.read_bytes()
    founding = parse_timestamp(json.loads(profile_raw)[0]["strategy_definition"]["configuration"]["founding_start"])
    slots["local_time"] = (founding + timedelta(minutes=minutes)).replace(tzinfo=None).isoformat()
    if accepted:
        prepared = source.prepare(slots)
        assert prepared["intake"]["evaluation_time"] == stamp(founding + timedelta(minutes=minutes))
        assert prepared["profiles"] == json.loads(profile_raw)
    else:
        with pytest.raises(IntelligenceError, match="TIME_OUTSIDE_REGISTERED_PROFILE_DOMAIN"):
            source.prepare(slots)
    assert pp.read_bytes() == profile_raw


@pytest.mark.parametrize("mutation", ["history_span", "ordinal"])
def test_native_profile_bounds_are_preserved_for_both_routes(tmp_path, monkeypatch, source_format, mutation):
    s, source, slots, hp, pp = configured(tmp_path, monkeypatch, source_format=source_format)
    profiles = json.loads(pp.read_text())
    if mutation == "ordinal":
        profiles[0]["setup_ordinal"] = 4
    else:
        start = parse_timestamp(profiles[0]["strategy_definition"]["configuration"]["history_starts"]["H4"])
        profiles[0]["strategy_definition"]["configuration"]["history_starts"]["H4"] = stamp(
            start - VALID_TIMEFRAME_DURATIONS["H4"] * 513)
    pp.write_text(json.dumps(profiles))
    before = pp.read_bytes()
    with pytest.raises(ValueError, match="512-candle|ordinals zero through three"):
        source.prepare(slots)
    assert pp.read_bytes() == before


def test_json_and_csv_prepare_identical_closed_native_histories(tmp_path, monkeypatch):
    prepared = {}
    for kind in ("json", "csv"):
        directory = tmp_path / kind
        directory.mkdir()
        s, source, slots, *_ = configured(directory, monkeypatch, source_format=kind)
        if kind == "csv":
            source.max_csv_bytes = 256 * 1024 * 1024
        prepared[kind] = source.prepare(slots)
    assert prepared["json"]["histories"] == prepared["csv"]["histories"]
    assert prepared["json"]["profiles"] == prepared["csv"]["profiles"]
    assert prepared["json"]["intake"]["data_source"] == prepared["csv"]["intake"]["data_source"]
    boundary = parse_timestamp(prepared["csv"]["intake"]["evaluation_time"])
    assert all(parse_timestamp(row["timestamp"]) + VALID_TIMEFRAME_DURATIONS[tf] <= boundary
               for tf, rows in prepared["csv"]["histories"].items() for row in rows)


def test_existing_replay_object_preserves_profile_and_source_bindings(tmp_path, monkeypatch, source_format):
    s, source, slots, hp, pp = configured(tmp_path, monkeypatch, source_format=source_format)
    profiles = json.loads(pp.read_text())
    pp.write_text(json.dumps(dict(**profiles[0], T=slots["local_time"] + "Z")))
    before = pp.read_bytes()
    prepared = source.prepare(slots)
    assert prepared["profiles"] == profiles
    context = prepared["intake"]["context"]
    assert context["profile_file_sha256"] == hashlib.sha256(before).hexdigest()
    assert context["source_file_sha256"] == hashlib.sha256(hp.read_bytes()).hexdigest()
    assert context["manifest_file_sha256"] == (hashlib.sha256(source.manifest_path.read_bytes()).hexdigest()
                                               if source.manifest_path else None)
    assert pp.read_bytes() == before
