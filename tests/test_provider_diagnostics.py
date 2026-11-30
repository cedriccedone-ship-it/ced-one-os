"""Safe failure evidence through the real offline Mission Control/archive path."""
import json
import socket
import ssl

import pytest

from ced_one.core.intelligence import IntelligenceError, safe_provider_diagnostic
from ced_one.core.intelligence_application import read_session
from ced_one.integrations import openai_model as provider
from tests.test_core_intelligence import OfflineAdapter, config, proposal, provider_request, tiny


SENSITIVE = "private-sentinel-credentials-query-body"


@pytest.fixture(autouse=True)
def no_real_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Offline diagnostics must not open network connections")
    monkeypatch.setattr(provider.http.client, "HTTPSConnection", forbidden)


def fake_http(monkeypatch, status, *, request_error=None):
    calls = []
    class Response:
        def __init__(self): self.status = status
        def read1(self, size): pytest.fail("Error response body must never be read")
        def getheader(self, *args): pytest.fail("Error headers must never be read")
    class Connection:
        def __init__(self, *args, **kwargs): calls.append("connect")
        def request(self, *args, **kwargs):
            calls.append("request")
            if request_error is not None: raise request_error
        def getresponse(self): return Response()
        def close(self): calls.append("close")
    monkeypatch.setattr(provider.http.client, "HTTPSConnection", Connection)
    return calls


@pytest.mark.parametrize("status,category", [
    (401, "AUTHENTICATION_ERROR"), (403, "PERMISSION_DENIED"),
    (404, "MODEL_OR_ENDPOINT_UNAVAILABLE"), (429, "QUOTA_OR_RATE_LIMIT"),
    (500, "PROVIDER_UNAVAILABLE"), (503, "PROVIDER_UNAVAILABLE"),
    (599, "PROVIDER_UNAVAILABLE"), (400, "HTTP_ERROR"), (302, "HTTP_ERROR"),
])
def test_http_diagnostics_archived_without_sensitive_content(tmp_path, monkeypatch, capsys, caplog, status, category):
    session, goals = tiny(tmp_path, monkeypatch)
    session.adapter = provider.OpenAIIntentAdapter(config())
    monkeypatch.setenv("OPENAI_API_KEY", SENSITIVE)
    calls = fake_http(monkeypatch, status)
    preview = session.start("Explain")
    with pytest.raises(IntelligenceError, match="^INTERPRETATION_DENIED_OR_FAILED$"):
        session.interpret(preview["request_sha256"])
    expected = dict(category=category, exception_type="IntelligenceError", http_status=status)
    assert session.state["provider_diagnostic"] == expected
    record = read_session(session.archive, **session.last_reference)
    assert record.result.result_payload["provider_diagnostic"] == expected
    child = session.archive.get(session.state["children"][0]["mission_id"])
    assert child.result.metadata["execution_result"]["failure_reason"] == "IntelligenceError: MODEL_HTTP_ERROR"
    assert session.state["intent"] is None and session.state["report"] is None and goals == []
    assert session.state["status"] == "FAILED"
    assert session.adapter.calls == 1 and session.adapter.reserved_usd > 0
    assert calls == ["connect", "request", "close"]  # One attempt; no redirects/retries.
    assert SENSITIVE.encode() not in session.archive.path.read_bytes()
    assert SENSITIVE not in capsys.readouterr().out + caplog.text


@pytest.mark.parametrize("exception,category,label,code", [
    (ssl.SSLCertVerificationError(SENSITIVE), "TLS_CERTIFICATE_ERROR", "SSLCertVerificationError", "MODEL_PROVIDER_FAILURE"),
    (ssl.SSLError(SENSITIVE), "TLS_ERROR", "SSLError", "MODEL_PROVIDER_FAILURE"),
    (socket.gaierror(SENSITIVE), "NETWORK_ERROR", "gaierror", "MODEL_PROVIDER_FAILURE"),
    (ConnectionRefusedError(SENSITIVE), "NETWORK_ERROR", "ConnectionRefusedError", "MODEL_PROVIDER_FAILURE"),
    (OSError(SENSITIVE), "NETWORK_ERROR", "OSError", "MODEL_PROVIDER_FAILURE"),
    (TimeoutError(SENSITIVE), "TIMEOUT", "TimeoutError", "MODEL_TIMEOUT"),
    (provider.http.client.RemoteDisconnected(SENSITIVE), "NETWORK_ERROR", "RemoteDisconnected", "MODEL_PROVIDER_FAILURE"),
    (RuntimeError(SENSITIVE), "UNKNOWN_PROVIDER_ERROR", "RuntimeError", "MODEL_PROVIDER_FAILURE"),
    (IntelligenceError(SENSITIVE), "UNKNOWN_PROVIDER_ERROR", "IntelligenceError", "MODEL_PROVIDER_FAILURE"),
    (type("Private" + SENSITIVE, (Exception,), {})(SENSITIVE), "UNKNOWN_PROVIDER_ERROR", "UNKNOWN_EXCEPTION", "MODEL_PROVIDER_FAILURE"),
])
def test_transport_exception_categories_and_original_contract(tmp_path, monkeypatch, capsys, caplog, exception, category, label, code):
    session, goals = tiny(tmp_path, monkeypatch)
    def fail(*args): raise exception
    monkeypatch.setattr(session.adapter, "_post", fail)
    preview = session.start("Explain")
    with pytest.raises(IntelligenceError, match="^INTERPRETATION_DENIED_OR_FAILED$"):
        session.interpret(preview["request_sha256"])
    expected = dict(category=category, exception_type=label, http_status=None)
    assert session.state["provider_diagnostic"] == expected
    assert read_session(session.archive, **session.last_reference).result.result_payload["provider_diagnostic"] == expected
    child = session.archive.get(session.state["children"][0]["mission_id"])
    assert child.result.metadata["execution_result"]["failure_reason"] == "IntelligenceError: " + code
    assert session.state["status"] == "FAILED" and goals == [] and session.adapter.calls == 1
    assert SENSITIVE.encode() not in session.archive.path.read_bytes()
    assert SENSITIVE not in capsys.readouterr().out + caplog.text


@pytest.mark.parametrize("body,category", [
    ("not-json-" + SENSITIVE, "INVALID_RESPONSE"),
    ('{"status":"completed","status":"incomplete"}', "INVALID_RESPONSE"),
    ('{"status":"incomplete"}', "INVALID_RESPONSE"),
    (json.dumps(dict(status="completed", output=[None])), "INVALID_RESPONSE"),
    (json.dumps(dict(status="completed", output=[dict(type="message",role="assistant",content=[dict(type="refusal",refusal=SENSITIVE)])])), "INVALID_RESPONSE"),
])
def test_malformed_response_diagnostics(tmp_path, monkeypatch, body, category):
    session, goals = tiny(tmp_path, monkeypatch)
    monkeypatch.setattr(session.adapter, "_post", lambda *args: body)
    preview = session.start("Explain")
    with pytest.raises(IntelligenceError): session.interpret(preview["request_sha256"])
    assert session.state["provider_diagnostic"]["category"] == category
    assert SENSITIVE.encode() not in session.archive.path.read_bytes() and goals == []


@pytest.mark.parametrize("mutation", ["field", "type", "unknown_capability", "authority"])
def test_invalid_intent_schema_diagnostic_does_not_execute(tmp_path, monkeypatch, mutation):
    value = proposal()
    if mutation == "field": value["unexpected"] = SENSITIVE
    if mutation == "type": value["slots"] = SENSITIVE
    if mutation == "unknown_capability": value["capability_id"] = SENSITIVE
    if mutation == "authority": value["broker_orders"] = True
    session, goals = tiny(tmp_path, monkeypatch, value)
    preview = session.start("Explain")
    with pytest.raises(IntelligenceError): session.interpret(preview["request_sha256"])
    assert session.state["provider_diagnostic"] == dict(category="SCHEMA_VALIDATION_ERROR",
                                                       exception_type="IntelligenceError", http_status=None)
    assert goals == [] and session.state["intent"] is None
    assert SENSITIVE.encode() not in session.archive.path.read_bytes()


def test_diagnostics_cannot_carry_arbitrary_payloads():
    valid = dict(category="NETWORK_ERROR", exception_type="OSError", http_status=None)
    for bad in ({**valid, "message": SENSITIVE}, {**valid, "category": SENSITIVE},
                {**valid, "exception_type": SENSITIVE}, {**valid, "http_status": SENSITIVE},
                {**valid, "http_status": True}, {**valid, "http_status": 999}):
        with pytest.raises(IntelligenceError, match="INVALID_PROVIDER_DIAGNOSTIC"):
            safe_provider_diagnostic(bad)
    error = IntelligenceError("MODEL_PROVIDER_FAILURE", diagnostic=valid)
    error.provider_diagnostic["category"] = SENSITIVE
    assert error.provider_diagnostic == valid and str(error) == "MODEL_PROVIDER_FAILURE"


def test_no_consent_never_creates_provider_diagnostic_or_calls_transport(tmp_path, monkeypatch):
    session, goals = tiny(tmp_path, monkeypatch)
    session.start("Explain")
    with pytest.raises(IntelligenceError): session.interpret()
    assert "provider_diagnostic" not in session.state
    assert session.adapter.calls == 0 and session.adapter.sent == [] and goals == []


def test_deadline_timeout_preserves_specific_category(monkeypatch):
    calls = fake_http(monkeypatch, 200)
    monkeypatch.setenv("OPENAI_API_KEY", SENSITIVE)
    ticks = iter([0, 31])
    monkeypatch.setattr(provider.time, "monotonic", lambda: next(ticks))
    adapter = provider.OpenAIIntentAdapter(config())
    with pytest.raises(IntelligenceError, match="^MODEL_TIMEOUT$") as caught:
        adapter.execute(provider_request(adapter))
    assert caught.value.provider_diagnostic["category"] == "TIMEOUT"
    assert calls == ["connect", "request", "close"]
