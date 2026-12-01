"""Offline practical CLI chain; tiny fixtures, real native owners and archives."""
from copy import deepcopy
from datetime import timedelta
import io
import json
import socket

import pytest

from ced_one.business_divisions.trading.validation import parse_timestamp
from ced_one.communication.intelligence_cli import interact, main
from ced_one.core.intelligence import IntelligenceError, digest
from ced_one.core.intelligence_application import IntelligenceSession, ReadOnlyMissionArchive, read_session
from tests.test_core_intelligence import proposal
from tests.test_trading_intelligence import configured, write_source


@pytest.fixture(autouse=True)
def offline_only(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("No network is permitted in practical mission tests")
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)


@pytest.fixture(params=("json", "csv"))
def source_format(request):
    return request.param


def cli_source(source):
    args = ["--profiles", str(source.profiles_path), "--source-id", source.source_id,
            "--profile-id", source.profile_id]
    if source.histories_path:
        return args + ["--histories", str(source.histories_path)]
    return args + ["--dataset", str(source.dataset_path), "--manifest", str(source.manifest_path)]


def no_native(monkeypatch):
    monkeypatch.setattr("ced_one.business_divisions.trading.intelligence.create_analysis_service",
                        lambda **kw: pytest.fail("No native mission before execution consent"))


def test_preflight_has_no_model_analysis_or_archive_and_binds_inputs(tmp_path, monkeypatch, source_format):
    s, source, slots, hp, pp = configured(tmp_path, monkeypatch, source_format=source_format)
    no_native(monkeypatch)
    before = {p: p.read_bytes() for p in (hp, pp)}
    report = source.preflight(slots)
    assert report["status"] == "READY"
    assert report["inputs_sha256"] == digest(source.prepare(slots))
    assert report["financial_authority"] is False
    assert all(c["missing_candles"] == 0 and c["source_current"] for c in report["coverage"].values())
    assert report == source.preflight(slots)
    assert all(p.read_bytes() == raw for p, raw in before.items())
    assert not s.archive.path.exists() and not s.adapter.sent


@pytest.mark.parametrize("mutation", ["empty", "gap", "stale", "unfinished"])
def test_coverage_reports_missing_without_filling_or_lookahead(tmp_path, monkeypatch, source_format, mutation):
    s, source, slots, hp, pp = configured(tmp_path, monkeypatch, source_format=source_format)
    histories = source.prepare(slots)["histories"]
    at = parse_timestamp(source.prepare(slots)["intake"]["evaluation_time"])
    if mutation == "empty":
        histories["M5"] = []
    elif mutation == "gap":
        del histories["M5"][2]
    else:
        histories["M1"].pop()
        if mutation == "unfinished":
            # Opens at T, therefore must not hide the absent last completed M1.
            histories["M1"].append(dict(histories["M1"][-1], timestamp=at.isoformat()))
    write_source(tmp_path, histories, source_format)
    before = hp.read_bytes()
    checked = source.preflight(slots)
    assert checked["status"] == "INCOMPLETE"
    frame = checked["coverage"]["M5" if mutation in {"empty", "gap"} else "M1"]
    assert frame["missing_candles"] > 0 and frame["first_missing_timestamp"]
    if mutation in {"stale", "unfinished"}:
        assert frame["source_current"] is False
        assert parse_timestamp(frame["effective_causal_cutoff"]) < at
    assert hp.read_bytes() == before and not s.archive.path.exists()


@pytest.mark.parametrize("offset,accepted", [(-1, False), (0, True), (180, True), (181, False)])
def test_preflight_enforces_original_profile_period(tmp_path, monkeypatch, source_format, offset, accepted):
    s, source, slots, hp, pp = configured(tmp_path, monkeypatch, source_format=source_format)
    before = pp.read_bytes()
    founding = parse_timestamp(json.loads(before)[0]["strategy_definition"]["configuration"]["founding_start"])
    slots["local_time"] = (founding + timedelta(minutes=offset)).replace(tzinfo=None).isoformat()
    if accepted:
        checked = source.preflight(slots)
        assert parse_timestamp(checked["profile_periods"][0]["evaluation_start"]) == founding
        assert parse_timestamp(checked["profile_periods"][0]["evaluation_end"]) == founding + timedelta(minutes=180)
    else:
        with pytest.raises(IntelligenceError, match="TIME_OUTSIDE_REGISTERED_PROFILE_DOMAIN"):
            source.preflight(slots)
    assert pp.read_bytes() == before


@pytest.mark.parametrize("mutation", ["missing", "malformed", "shape", "ohlc", "duplicate", "profile", "oversized"])
def test_invalid_preparation_stops_before_provider_safely(tmp_path, monkeypatch, mutation):
    s, source, slots, hp, pp = configured(tmp_path, monkeypatch)
    no_native(monkeypatch)
    if mutation == "missing": hp.unlink()
    elif mutation == "malformed": hp.write_text("private-source-detail: invalid json")
    elif mutation == "shape": hp.write_text("[]")
    elif mutation == "profile": pp.write_text('{"private-source-detail": true}')
    elif mutation == "oversized": pp.write_bytes(b" " * 65537)
    else:
        histories = json.loads(hp.read_text())
        if mutation == "ohlc": histories["M1"][0]["high"] = "private-source-detail"
        else: histories["M1"].insert(0, deepcopy(histories["M1"][0]))
        hp.write_text(json.dumps(histories))
    shown = []
    result = interact(s, trading_source=source, local_time=slots["local_time"], timezone="UTC",
        question="Analyseer XAUUSD", allow_network=True,
        ask=lambda _: pytest.fail("Must stop before consent"), show=shown.append)
    assert result == 2 and not s.adapter.sent and not s.archive.path.exists()
    assert "private-source-detail" not in " ".join(shown)


def test_preflight_command_needs_no_model_configuration_or_database(tmp_path, monkeypatch, source_format, capsys):
    s, source, slots, *_ = configured(tmp_path, monkeypatch, source_format=source_format)
    no_native(monkeypatch)
    monkeypatch.setattr("ced_one.communication.intelligence_cli.ModelConfig.from_environment",
                        lambda: pytest.fail("Offline preflight must not require model configuration"))
    monkeypatch.delenv("OPENAI_API_KEY")
    assert main(["--preflight", *cli_source(source), "--local-time", slots["local_time"], "--timezone", "UTC"]) == 0
    assert "Lokale voorbereiding: READY" in capsys.readouterr().out
    assert not s.archive.path.exists()


@pytest.mark.parametrize("extra", [[], ["--local-time", "2026-01-02T00:31:00"], ["--allow-network"], ["--read", "old"]])
def test_preflight_requires_explicit_time_and_never_accepts_network_or_read_mode(tmp_path, monkeypatch, extra):
    s, source, *_ = configured(tmp_path, monkeypatch)
    assert main(["--preflight", *cli_source(source), *extra]) == 2
    assert not s.archive.path.exists() and not s.adapter.sent


@pytest.mark.parametrize("boundary", ["no_host_opt_in", "no_send", "no_execute", "prepare_cancel", "interrupt"])
def test_each_consent_boundary_prevents_native_execution(tmp_path, monkeypatch, boundary):
    s, source, slots, *_ = configured(tmp_path, monkeypatch)
    no_native(monkeypatch)
    prompts = []
    def ask(prompt):
        prompts.append(prompt)
        if boundary == "prepare_cancel": return ":stop"
        if boundary == "interrupt": raise EOFError()
        if "VERSTUUR" in prompt: return "VERSTUUR" if boundary == "no_execute" else "nee"
        if "UITVOEREN" in prompt: return ":stop"
        pytest.fail("Unexpected prompt: " + prompt)
    assert interact(s, trading_source=source,
        local_time=None if boundary == "prepare_cancel" else slots["local_time"], timezone="UTC",
        question="Analyseer XAUUSD", allow_network=boundary != "no_host_opt_in", ask=ask, show=lambda _: None) == 1
    assert len(s.adapter.sent) == (1 if boundary == "no_execute" else 0)
    assert s.state["report"] is None and s.state["financial_authority"] is False
    if boundary == "no_host_opt_in": assert prompts == []


@pytest.mark.parametrize("target", ["source", "profile"])
def test_change_during_send_consent_blocks_paid_call(tmp_path, monkeypatch, source_format, target):
    s, source, slots, hp, pp = configured(tmp_path, monkeypatch, source_format=source_format)
    no_native(monkeypatch)
    def ask(prompt):
        assert "VERSTUUR" in prompt
        path = hp if target == "source" else pp
        path.write_bytes(path.read_bytes() + b"\n")
        return "VERSTUUR"
    assert interact(s, trading_source=source, local_time=slots["local_time"], timezone="UTC",
        question="Analyseer XAUUSD", allow_network=True, ask=ask, show=lambda _: None) == 2
    assert not s.adapter.sent and s.state["error"] == "PREPARED_INPUT_NO_LONGER_VALID"
    assert read_session(s.archive, **s.last_reference).result.result_payload["status"] == "FAILED"


@pytest.mark.parametrize("variant,status,outcome", [
    ("candidate", "COMPLETED", "STRATEGY_WITH_VALID_SETUP"),
    ("no_trade", "COMPLETED", "NO_TRADE"),
    ("unknown", "INCOMPLETE", "UNKNOWN"),
])
def test_complete_dutch_practical_cli_mission_and_readback(tmp_path, monkeypatch, source_format,
                                                         variant, status, outcome, capsys):
    s, source, slots, hp, pp = configured(tmp_path, monkeypatch, variant, source_format=source_format)
    # The model does not invent the user's missing timezone/source/profile.
    s.adapter.value = proposal("trading.analysis", {**slots, "timezone": None, "source_id": None, "profile_id": None})
    protected = {p: p.read_bytes() for p in (hp, pp) + ((source.manifest_path,) if source.manifest_path else ())}
    prompts, shown = [], []
    def ask(prompt):
        prompts.append(prompt)
        if prompt.startswith("Welk lokaal tijdstip"): return slots["local_time"]
        if prompt.startswith("Welke IANA-tijdzone") and "Enter" not in prompt: return "UTC"
        if "VERSTUUR" in prompt:
            assert not s.adapter.sent
            assert any(line.startswith("Lokale voorbereiding:") for line in shown)
            return "VERSTUUR"
        if "Enter bevestigt" in prompt: return ""  # Explicitly accept a displayed earlier choice.
        if "UITVOEREN" in prompt:
            assert len(s.adapter.sent) == 1 and s.state["report"] is None
            assert any(line.startswith("Voorgenomen missie:") for line in shown)
            return "UITVOEREN"
        pytest.fail("Unexpected prompt: " + prompt)
    question = "Analyseer XAUUSD op 2 januari 2026 om 00:31 en bepaal of onze strategie geschikt is."
    result = interact(s, trading_source=source, question=question, allow_network=True, ask=ask, show=shown.append)
    assert result == (0 if status == "COMPLETED" else 1)
    assert s.state["status"] == status and len(s.adapter.sent) == 1
    assert s.state["original_question"] == question
    assert [row["field"] for row in s.state["clarifications"]] == ["timezone", "source_id", "profile_id"]
    assert s.state["preparation"]["inputs_sha256"] == s.state["execution_preparation"]["inputs_sha256"]
    report = s.state["report"]
    assert report["evidence"]["outcome"] == outcome and report["evidence"]["financial_authority"] is False
    assert "Beperkingen:" in report["explanation"]
    readonly = ReadOnlyMissionArchive(s.archive.path)
    saved = read_session(readonly, **s.last_reference)
    assert saved.result.result_payload == s.state
    native_ref = report["evidence"]["references"][0]
    native = readonly.get(native_ref["mission_id"])
    assert native.record_sha256 == native_ref["record_sha256"]
    payload = native.result.result_payload
    assert payload["report"]["verification"]["status"] == "VERIFIED"
    assert all(value is False for value in payload["report"]["authority"].values())
    assert [c["step"] for c in payload["child_missions"]] == ["facts", "interpret", "select", "assess", "verify", "report"]
    for ref in s.state["children"] + payload["child_missions"]:
        assert readonly.get(ref["mission_id"]).record_sha256 == ref["record_sha256"]
    before = s.archive.path.read_bytes()
    monkeypatch.setattr("ced_one.communication.intelligence_cli.ModelConfig.from_environment",
                        lambda: pytest.fail("Readback is offline"))
    assert main(["--archive", str(s.archive.path), "--read", s.last_reference["mission_id"],
                 "--record-sha256", s.last_reference["record_sha256"]]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == status
    assert s.archive.path.read_bytes() == before
    assert all(p.read_bytes() == raw for p, raw in protected.items())
    wire = json.dumps(s.adapter.sent)
    assert "input_preparation" not in wire and "source_file_sha256" not in wire
    assert str(tmp_path) not in wire and "timeframe_histories" not in wire


def test_prepared_time_is_not_silently_substituted_for_model_time(tmp_path, monkeypatch):
    s, source, slots, hp, pp = configured(tmp_path, monkeypatch)
    no_native(monkeypatch)
    proposed = {**slots, "local_time": "2026-01-02T00:30:00"}
    s.adapter.value = proposal("trading.analysis", proposed)
    def ask(prompt):
        if "VERSTUUR" in prompt: return "VERSTUUR"
        assert "UITVOEREN" in prompt
        assert s.state["intent"]["slots"]["local_time"] == proposed["local_time"]
        assert s.state["execution_preparation"]["slots"] == proposed
        assert s.state["preparation"]["slots"] == slots
        return ":stop"
    assert interact(s, trading_source=source, local_time=slots["local_time"], timezone="UTC",
        question="Analyseer XAUUSD", allow_network=True, ask=ask, show=lambda _: None) == 1
    assert s.state["status"] == "CANCELLED"


def test_main_wires_trading_preparation_before_model_consent(tmp_path, monkeypatch, capsys):
    s, source, slots, *_ = configured(tmp_path, monkeypatch)
    no_native(monkeypatch)
    sessions = []
    def capture_session(**kwargs):
        sessions.append(IntelligenceSession(**kwargs))
        return sessions[-1]
    monkeypatch.setattr("ced_one.communication.intelligence_cli.IntelligenceSession", capture_session)
    monkeypatch.setattr("ced_one.communication.intelligence_cli.ModelConfig.from_environment", lambda: None)
    monkeypatch.setattr("ced_one.communication.intelligence_cli.OpenAIIntentAdapter", lambda _: s.adapter)
    monkeypatch.setattr("sys.stdin", io.StringIO("VERSTUUR\n:stop\n"))
    assert main(["--archive", str(s.archive.path), *cli_source(source),
        "--local-time", slots["local_time"], "--timezone", "UTC",
        "--question", "Analyseer XAUUSD", "--allow-network"]) == 1
    output = capsys.readouterr().out
    assert output.index("Lokale voorbereiding: READY") < output.index("VERSTUUR")
    assert "Voorgenomen missie:" in output
    saved = read_session(ReadOnlyMissionArchive(s.archive.path), **sessions[0].last_reference)
    assert saved.result.result_payload["status"] == "CANCELLED"
    assert len(s.adapter.sent) == 1


@pytest.mark.parametrize("variant", ["candidate", "unknown"])
def test_preflight_even_with_archive_path_never_writes_database(tmp_path, monkeypatch, variant):
    s, source, slots, *_ = configured(tmp_path, monkeypatch, variant)
    no_native(monkeypatch)
    assert main(["--preflight", "--archive", str(s.archive.path), *cli_source(source),
        "--local-time", slots["local_time"], "--timezone", "UTC"]) == (0 if variant == "candidate" else 1)
    assert not s.archive.path.exists() and not s.adapter.sent


@pytest.mark.parametrize("mutation", ["hash", "manifest", "missing_manifest"])
def test_invalid_csv_preflight_prints_only_safe_error(tmp_path, monkeypatch, capsys, mutation):
    s, source, slots, hp, _ = configured(tmp_path, monkeypatch, source_format="csv")
    if mutation == "hash": hp.write_bytes(hp.read_bytes() + b"\nprivate-source-detail")
    elif mutation == "manifest": source.manifest_path.write_text('{"private-source-detail": true}')
    else: source.manifest_path.unlink()
    assert main(["--preflight", *cli_source(source), "--local-time", slots["local_time"], "--timezone", "UTC"]) == 2
    output = capsys.readouterr().out
    assert "private-source-detail" not in output and str(tmp_path) not in output
    assert not s.archive.path.exists() and not s.adapter.sent


def test_readback_rejects_wrong_record_binding_without_writes(tmp_path, monkeypatch, capsys):
    s, *_ = configured(tmp_path, monkeypatch)
    s.start("Analyseer XAUUSD")  # Snapshot only; no model call or native analysis.
    before = s.archive.path.read_bytes()
    assert main(["--archive", str(s.archive.path), "--read", s.last_reference["mission_id"],
        "--record-sha256", "0" * 64]) == 2
    assert "HISTORICAL_SESSION_BINDING_MISMATCH" in capsys.readouterr().out
    assert s.archive.path.read_bytes() == before and not s.adapter.sent
