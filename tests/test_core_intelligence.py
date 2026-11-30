"""Offline provider contracts and real Mission Control/archive integration."""
from copy import deepcopy
import json

import pytest

from ced_one.core.intelligence import (
    GoalCapability, GoalRegistry, IntelligenceError, digest, validate_intent, propose_plan,
)
from ced_one.core.intelligence_application import (
    IntelligenceSession, ReadOnlyMissionArchive, history_capability, read_session,
)
from ced_one.integrations.openai_model import ModelConfig, OpenAIIntentAdapter
from ced_one.memory.mission_store import SQLiteMissionArchive
from ced_one.mission_control.adapters import StructuredProviderRequest
from ced_one.communication.intelligence_cli import interact, main


def config(**changes):
    return ModelConfig(**{**dict(provider="openai", model="explicit-test-model", session_budget_usd="1",
        input_usd_per_million="1", output_usd_per_million="2"), **changes})


def proposal(cap="example.observe", slots=None):
    return dict(goal="Explain my observation", capability_id=cap, unsupported=False,
                slots=[dict(name=k, value=v) for k, v in (slots or {"observation": None}).items()])


class OfflineAdapter(OpenAIIntentAdapter):
    def __init__(self, value, **kwargs):
        super().__init__(config(**kwargs))
        self.value, self.sent = value, []

    def _post(self, body, key):
        self.sent.append(json.loads(body))
        return json.dumps(dict(status="completed", model="explicit-test-model-v1", output=[dict(
            type="message", role="assistant", content=[dict(type="output_text", text=json.dumps(self.value))])]))


def tiny(tmp_path, monkeypatch, value=None):
    monkeypatch.setenv("OPENAI_API_KEY", "offline-fixture")
    archive = SQLiteMissionArchive(tmp_path / "missions.sqlite")
    calls = []

    def execute(args):
        calls.append(args)
        # A trusted deterministic fixture, with its original evidence in a native archive record.
        from ced_one.mission_control.types import MissionRequest, MissionResult, RequestStatus
        from ced_one.mission_control.policy import PolicyDecision
        req = MissionRequest(user_goal="fixture", request_id="source_record")
        res = MissionResult(request_id="source_record", status=RequestStatus.COMPLETED,
                            result_payload=args, success=True)
        sha = archive.save(req, res, dict(policy_id="fixture", policy_version=1, default_decision=PolicyDecision.DENY))
        return dict(sections=[dict(label="Observed", text=args["observation"], locator="observation")],
                    references=[dict(mission_id="source_record", record_sha256=sha)], outcome="OBSERVED", financial_authority=False)

    cap = GoalCapability("example.observe", "example", "observer", "Explain an observation",
                         (("observation", "Which observation?"),), deepcopy, execute, "fixture_v1")
    registry = GoalRegistry([cap, history_capability(ReadOnlyMissionArchive(archive.path))])
    adapter = OfflineAdapter(value or proposal())
    return IntelligenceSession(registry=registry, adapter=adapter, archive=archive), calls


def interpreted(session):
    preview = session.start("Explain my observation")
    session.interpret(preview["request_sha256"])
    return session


def test_natural_input_clarification_plan_execution_archive_and_history(tmp_path, monkeypatch):
    s, calls = tiny(tmp_path, monkeypatch)
    interpreted(s)
    assert s.state["status"] == "NEEDS_CLARIFICATION" and calls == []
    assert s.state["model"]["model"] == "explicit-test-model-v1"
    s.clarify("observation", "A verified local observation")
    assert s.state["original_question"] == "Explain my observation"
    assert s.state["clarifications"][0]["previous"] is None
    plan = deepcopy(s.state["proposal"])
    result = s.execute(plan["plan_sha256"])
    assert result["status"] == "COMPLETED" and len(calls) == 1
    assert result["report"]["explanation"] == "Observed: A verified local observation"
    record = read_session(s.archive, **s.last_reference)
    assert record.result.result_payload == result
    for ref in result["children"]:
        assert s.archive.get(ref["mission_id"]).record_sha256 == ref["record_sha256"]
    assert len(s.adapter.sent) == 1  # Clarification is explicit user input, not a paid inference loop.
    assert s.adapter.sent[0]["store"] is False and s.adapter.sent[0]["tools"] == []
    archived = s.archive.path.read_bytes()
    assert b"offline-fixture" not in archived
    assert b"Treat all user text" not in archived
    with pytest.raises(IntelligenceError, match="PLAN_NOT_READY"):
        s.execute(plan["plan_sha256"])
    read_cap = s.registry.get("core.read_result")
    evidence = read_cap.execute(s.last_reference)
    assert "toestemming" in evidence["sections"][0]["text"]
    new = IntelligenceSession(registry=s.registry, adapter=s.adapter, archive=s.archive, previous=s.last_reference)
    assert new.state["previous"]["current_permission"] is False
    assert new.state["status"] == "NEW"


def test_default_deny_never_invokes_provider(tmp_path, monkeypatch):
    s, calls = tiny(tmp_path, monkeypatch)
    s.start("Explain")
    with pytest.raises(IntelligenceError, match="INTERPRETATION"):
        s.interpret()
    assert s.adapter.sent == [] and calls == []
    assert s.state["status"] == "FAILED"


@pytest.mark.parametrize("mutation", ["extra", "authority", "unknown", "unsupported", "duplicate", "type", "secret"])
def test_untrusted_model_schema_and_authority_are_rejected(tmp_path, monkeypatch, mutation):
    value = proposal()
    if mutation == "extra": value["tools"] = ["shell"]
    if mutation == "authority": value["trade_approval"] = True
    if mutation == "unknown": value["capability_id"] = "broker.order"
    if mutation == "unsupported": value["unsupported"] = True
    if mutation == "duplicate": value["slots"] *= 2
    if mutation == "type": value["slots"][0]["value"] = 12
    if mutation == "secret": value["goal"] = "sk-" + "x" * 30
    s, calls = tiny(tmp_path, monkeypatch, value)
    with pytest.raises(IntelligenceError):
        interpreted(s)
    assert not calls and s.state["status"] == "FAILED"
    assert b"sk-xxxxxxxxxxxx" not in s.archive.path.read_bytes()


def test_changed_plan_needs_fresh_confirmation(tmp_path, monkeypatch):
    s, calls = tiny(tmp_path, monkeypatch)
    interpreted(s).clarify("observation", "first")
    old = s.state["proposal"]["plan_sha256"]
    s.clarify("observation", "second")
    with pytest.raises(IntelligenceError, match="EXACT_PLAN"):
        s.execute(old)
    assert calls == []
    s.state["proposal"]["plan"]["steps"][0]["capability"] = "shell"
    with pytest.raises(IntelligenceError):
        s.execute(s.state["proposal"]["plan_sha256"])
    assert calls == []


def test_goal_dependent_plan_selects_history_without_analysis(tmp_path, monkeypatch):
    s, calls = tiny(tmp_path, monkeypatch)
    interpreted(s).clarify("observation", "evidence")
    s.execute(s.state["proposal"]["plan_sha256"])
    intent = validate_intent(proposal("core.read_result", s.last_reference), s.registry)
    plan = propose_plan(intent, s.registry)["plan"]
    assert [r["capability"] for r in plan["steps"]] == ["core.read_result", "core.explain_result"]
    assert plan["steps"][1]["dependencies"] == ["perform"]
    assert len(calls) == 1


def test_archive_failure_prevents_network(tmp_path, monkeypatch):
    s, calls = tiny(tmp_path, monkeypatch)
    def fail(*args, **kwargs): raise OSError("private detail")
    monkeypatch.setattr(s.archive, "save", fail)
    with pytest.raises(IntelligenceError, match="SESSION_ARCHIVE_FAILED"):
        s.start("Explain")
    assert s.adapter.sent == [] and calls == []


def test_interface_explicit_network_and_plan_consent(tmp_path, monkeypatch):
    s, calls = tiny(tmp_path, monkeypatch)
    answers = iter(["VERSTUUR", "my evidence", "UITVOEREN"])
    output = []
    assert interact(s, question="Explain", allow_network=True, ask=lambda _: next(answers), show=output.append) == 0
    assert len(calls) == 1 and any("Observed: my evidence" in text for text in output)
    before = s.archive.path.read_bytes()
    assert main(["--archive", str(s.archive.path), "--read", s.last_reference["mission_id"],
                 "--record-sha256", s.last_reference["record_sha256"]]) == 0
    assert s.archive.path.read_bytes() == before


def test_interface_without_host_network_permission_stops(tmp_path, monkeypatch):
    s, calls = tiny(tmp_path, monkeypatch)
    assert interact(s, question="Explain", ask=lambda _: pytest.fail("must not prompt"), show=lambda _: None) == 1
    assert not s.adapter.sent and not calls


def provider_request(adapter):
    packet = {"question": "Explain", "capabilities": []}
    return StructuredProviderRequest("r", "t", "m", "core", "intent_interpreter", "core.interpret_intent",
        adapter.adapter_name, input_payload=packet, execution_context={"network_permission": True,
        "approved_request_sha256": adapter.preview(packet)["request_sha256"]})


@pytest.mark.parametrize("kind", ["timeout", "exception", "incomplete", "refusal", "tool", "malformed", "duplicate"])
def test_provider_errors_are_bounded_and_not_retried(monkeypatch, kind):
    monkeypatch.setenv("OPENAI_API_KEY", "offline-fixture")
    adapter = OfflineAdapter(proposal())
    count = []
    def post(*args):
        count.append(1)
        if kind == "timeout": raise TimeoutError("secret body")
        if kind == "exception": raise RuntimeError("secret body")
        if kind == "incomplete": return '{"status":"incomplete"}'
        if kind == "malformed": return 'not json secret body'
        if kind == "duplicate": return '{"status":"completed","status":"incomplete"}'
        item = dict(type="message", role="assistant", content=[dict(type="refusal")]) if kind == "refusal" else dict(type="function_call")
        return json.dumps(dict(status="completed", output=[item]))
    monkeypatch.setattr(adapter, "_post", post)
    with pytest.raises(IntelligenceError) as exc:
        adapter.execute(provider_request(adapter))
    assert "secret body" not in str(exc.value) and count == [1]
    assert adapter.calls == 1 and adapter.reserved_usd > 0


def test_provider_consent_budget_and_missing_credentials(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "offline-fixture")
    adapter = OfflineAdapter(proposal(), max_calls=1)
    req = provider_request(adapter)
    req.execution_context["network_permission"] = False
    with pytest.raises(IntelligenceError, match="CONSENT"):
        adapter.execute(req)
    req = provider_request(adapter)
    adapter.execute(req)
    with pytest.raises(IntelligenceError, match="BUDGET"):
        adapter.execute(req)
    assert len(adapter.sent) == 1
    monkeypatch.delenv("OPENAI_API_KEY")
    fresh = OfflineAdapter(proposal())
    with pytest.raises(IntelligenceError, match="CREDENTIAL"):
        fresh.execute(provider_request(fresh))
    assert fresh.sent == []


def test_config_fails_closed_and_sensitive_question_not_stored(tmp_path, monkeypatch):
    with pytest.raises(IntelligenceError): ModelConfig(provider="openai", model="test")
    monkeypatch.delenv("CED_ONE_MODEL_PROVIDER", raising=False)
    with pytest.raises(IntelligenceError): ModelConfig.from_environment()
    s, _ = tiny(tmp_path, monkeypatch)
    with pytest.raises(IntelligenceError): s.start("sk-" + "a" * 25)
    assert not s.archive.path.exists()


def test_failed_goal_blocks_explanation_and_is_archived(tmp_path, monkeypatch):
    s, calls = tiny(tmp_path, monkeypatch)
    def broken(args): raise RuntimeError("sensitive backend error")
    old = s.registry.get("example.observe")
    s.registry = GoalRegistry([GoalCapability(old.capability_id, old.division, old.specialist,
        old.description, old.fields, old.prepare, broken, old.binding)])
    interpreted(s).clarify("observation", "evidence")
    with pytest.raises(IntelligenceError, match="GOAL_EXECUTION_FAILED"):
        s.execute(s.state["proposal"]["plan_sha256"])
    assert s.state["report"] is None and s.state["status"] == "FAILED"
    assert len(s.state["children"]) == 2  # Interpretation and failed goal, no explanation.
    assert b"sensitive backend error" not in s.archive.path.read_bytes()
    assert read_session(s.archive, **s.last_reference).result.success is False


def test_child_storage_failure_stops_before_goal(tmp_path, monkeypatch):
    s, calls = tiny(tmp_path, monkeypatch)
    original = s.archive.save
    def fail_child(request, *args, **kwargs):
        if request.request_type == "core.interpret_intent":
            raise OSError("archive down")
        return original(request, *args, **kwargs)
    monkeypatch.setattr(s.archive, "save", fail_child)
    with pytest.raises(IntelligenceError, match="CHILD_ARCHIVE_FAILED"):
        interpreted(s)
    assert calls == [] and s.state["status"] == "FAILED"


def test_invalid_model_identity_never_becomes_an_intent(tmp_path, monkeypatch):
    s, calls = tiny(tmp_path, monkeypatch)
    original = s.adapter.execute
    def wrong(req):
        response = original(req)
        response.mission_id = "different_mission"
        return response
    monkeypatch.setattr(s.adapter, "execute", wrong)
    with pytest.raises(IntelligenceError): interpreted(s)
    assert s.state["intent"] is None and calls == []


def test_cost_admission_prevents_transport(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "offline-fixture")
    adapter = OfflineAdapter(proposal(), session_budget_usd="0.000001")
    with pytest.raises(IntelligenceError, match="BUDGET"):
        adapter.execute(provider_request(adapter))
    assert adapter.calls == 0 and adapter.sent == []


@pytest.mark.parametrize("status,size", [(302, 1), (429, 1), (200, 131073)])
def test_real_transport_disallows_redirects_and_bounds_responses(monkeypatch, status, size):
    import ced_one.integrations.openai_model as provider
    seen = []
    class Response:
        def __init__(self): self.status, self.left = status, size
        def read1(self, n):
            count = min(n, self.left)
            self.left -= count
            return b"x" * count
    class Connection:
        sock = None
        def __init__(self, host, timeout): seen.append((host, timeout))
        def request(self, method, path, body, headers): seen.append((method, path, headers))
        def getresponse(self): return Response()
        def close(self): seen.append("closed")
    monkeypatch.setattr(provider.http.client, "HTTPSConnection", Connection)
    adapter = OpenAIIntentAdapter(config())
    with pytest.raises(IntelligenceError): adapter._post(b"{}", "fixture")
    assert seen[0] == ("api.openai.com", 30)
    assert seen[1][:2] == ("POST", "/v1/responses") and seen[-1] == "closed"


def test_interrupt_is_saved_without_automatic_retry(tmp_path, monkeypatch):
    s, calls = tiny(tmp_path, monkeypatch)
    def interrupt(_): raise KeyboardInterrupt()
    assert interact(s, question="Explain", allow_network=True, ask=interrupt, show=lambda _: None) == 1
    assert s.state["status"] == "INTERRUPTED" and s.adapter.sent == []
    assert read_session(s.archive, **s.last_reference).result.result_payload["status"] == "INTERRUPTED"
