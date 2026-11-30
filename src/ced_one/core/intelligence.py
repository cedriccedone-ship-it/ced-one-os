"""Bounded intent proposals and host-owned goal plans, independent of any division.

Models choose a registered goal, not executable code or permissions. Domain owners
validate arguments; human confirmation binds the resulting immutable proposal.
"""
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
import re


class IntelligenceError(ValueError):
    """Public errors contain fixed codes, never provider responses or credentials."""

    def __init__(self, code, *, diagnostic=None):
        super().__init__(code)
        self._diagnostic = safe_provider_diagnostic(diagnostic) if diagnostic is not None else None

    @property
    def provider_diagnostic(self):
        return deepcopy(self._diagnostic)


PROVIDER_ERROR_CATEGORIES = frozenset({
    "AUTHENTICATION_ERROR", "PERMISSION_DENIED", "MODEL_OR_ENDPOINT_UNAVAILABLE",
    "QUOTA_OR_RATE_LIMIT", "PROVIDER_UNAVAILABLE", "HTTP_ERROR", "NETWORK_ERROR",
    "TLS_ERROR", "TLS_CERTIFICATE_ERROR", "TIMEOUT", "INVALID_RESPONSE",
    "SCHEMA_VALIDATION_ERROR", "UNKNOWN_PROVIDER_ERROR",
})
PROVIDER_EXCEPTION_TYPES = frozenset({
    "IntelligenceError", "TimeoutError", "SSLCertVerificationError", "SSLError",
    "gaierror", "ConnectionError", "ConnectionRefusedError", "ConnectionResetError",
    "RemoteDisconnected", "OSError", "HTTPException", "UnicodeError",
    "TypeError", "ValueError", "KeyError", "AttributeError", "RuntimeError",
    "Exception", "UNKNOWN_EXCEPTION",
})


def safe_provider_diagnostic(value):
    """Closed diagnostic vocabulary; never accept raw exception names/messages."""
    if (type(value) is not dict or set(value) != {"category", "exception_type", "http_status"}
            or type(value["category"]) is not str or value["category"] not in PROVIDER_ERROR_CATEGORIES
            or type(value["exception_type"]) is not str or value["exception_type"] not in PROVIDER_EXCEPTION_TYPES
            or (value["http_status"] is not None and
                (type(value["http_status"]) is not int or not 100 <= value["http_status"] <= 599))):
        raise IntelligenceError("INVALID_PROVIDER_DIAGNOSTIC")
    return deepcopy(value)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def safe_text(value, limit=4096):
    if (type(value) is not str or not value.strip() or len(value) > limit
            or any(ord(c) < 32 and c not in "\n\t" for c in value)
            or re.search(r"sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9]{20,}|-----BEGIN .*PRIVATE KEY|(?i:bearer)\s+\S+", value)):
        raise IntelligenceError("INVALID_OR_SENSITIVE_TEXT")
    return value


def strict_json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise IntelligenceError("DUPLICATE_JSON_KEY")
            result[key] = value
        return result
    def invalid(_):
        raise IntelligenceError("NONFINITE_JSON")
    try:
        return json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid)
    except (ValueError, TypeError, RecursionError):
        raise IntelligenceError("INVALID_JSON") from None


INTENT_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["goal", "capability_id", "slots", "unsupported"],
    "properties": {
        "goal": {"type": "string"},
        "capability_id": {"type": ["string", "null"]},
        "unsupported": {"type": "boolean"},
        "slots": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["name", "value"],
            "properties": {"name": {"type": "string"}, "value": {"type": ["string", "null"]}},
        }},
    },
}


@dataclass(frozen=True)
class GoalCapability:
    capability_id: str
    division: str
    specialist: str
    description: str
    fields: tuple[tuple[str, str], ...]
    prepare: object
    execute: object
    binding: str
    implementation_kind: str = "DETERMINISTIC_SOFTWARE"

    def describe(self):
        return dict(capability_id=self.capability_id, division=self.division,
                    specialist=self.specialist, description=self.description,
                    fields=[dict(name=n, question=q) for n, q in self.fields],
                    binding=self.binding, implementation_kind=self.implementation_kind,
                    permission_scope="read_only")


class GoalRegistry:
    def __init__(self, capabilities):
        self._entries = {}
        for item in capabilities:
            if (type(item) is not GoalCapability or item.capability_id in self._entries
                    or item.implementation_kind != "DETERMINISTIC_SOFTWARE"
                    or not callable(item.prepare) or not callable(item.execute)
                    or not item.fields or len(item.fields) > 16
                    or len({n for n, _ in item.fields}) != len(item.fields)):
                raise IntelligenceError("INVALID_GOAL_REGISTRATION")
            for text in (item.capability_id, item.division, item.specialist, item.description, item.binding):
                safe_text(text)
            for name, question in item.fields:
                safe_text(name, 64)
                safe_text(question, 1024)
            self._entries[item.capability_id] = item

    def get(self, name):
        if name not in self._entries:
            raise IntelligenceError("UNREGISTERED_CAPABILITY")
        return self._entries[name]

    def describe(self):
        return [self._entries[k].describe() for k in sorted(self._entries)]


def validate_intent(value, registry):
    if (type(value) is not dict or set(value) != set(INTENT_SCHEMA["required"])
            or type(value["unsupported"]) is not bool or type(value["slots"]) is not list
            or len(value["slots"]) > 16):
        raise IntelligenceError("INVALID_INTENT_SCHEMA")
    safe_text(value["goal"])
    if value["unsupported"] or value["capability_id"] is None:
        raise IntelligenceError("UNSUPPORTED_GOAL")
    if type(value["capability_id"]) is not str:
        raise IntelligenceError("INVALID_INTENT_SCHEMA")
    cap = registry.get(value["capability_id"])
    fields = {n for n, _ in cap.fields}
    found = {}
    for slot in value["slots"]:
        if (type(slot) is not dict or set(slot) != {"name", "value"}
                or type(slot["name"]) is not str or slot["name"] not in fields or slot["name"] in found):
            raise IntelligenceError("INVALID_INTENT_SLOTS")
        if slot["value"] is not None:
            safe_text(slot["value"], 256)
        found[slot["name"]] = slot["value"]
    # Omitted fields stay missing, even when a model claims the task is complete.
    return dict(goal=value["goal"], capability_id=cap.capability_id,
                slots={name: found.get(name) for name, _ in cap.fields})


def propose_plan(intent, registry):
    cap = registry.get(intent["capability_id"])
    missing = [dict(field=n, question=q) for n, q in cap.fields if intent["slots"].get(n) is None]
    if missing:
        return dict(status="NEEDS_CLARIFICATION", missing=missing)
    args = cap.prepare(deepcopy(intent["slots"]))
    plan = dict(contract="ced_one.goal_plan.v1", goal=intent["goal"],
                intent_sha256=digest(intent), registry_sha256=digest(registry.describe()),
                arguments=args, constraints=["ANALYSIS_ONLY", "NO_FINANCIAL_AUTHORITY"],
                success_criteria=["governed_execution", "verified_evidence", "durable_record"],
                steps=[dict(name="perform", capability=cap.capability_id, division=cap.division,
                            specialist=cap.specialist, implementation_kind=cap.implementation_kind,
                            dependencies=[]),
                       dict(name="explain", capability="core.explain_result", division="core",
                            specialist="evidence_reporter", implementation_kind="DETERMINISTIC_SOFTWARE",
                            dependencies=["perform"])],
                permission_scope="read_only", financial_authority=False)
    return dict(status="AWAITING_APPROVAL", plan=plan, plan_sha256=digest(plan))


def validate_evidence(value):
    if (type(value) is not dict or set(value) != {"sections", "references", "outcome", "financial_authority"}
            or value["financial_authority"] is not False or type(value["sections"]) is not list
            or not 1 <= len(value["sections"]) <= 20 or type(value["references"]) is not list
            or not value["references"] or len(value["references"]) > 20):
        raise IntelligenceError("INVALID_VERIFIED_EVIDENCE")
    safe_text(value["outcome"], 128)
    for row in value["sections"]:
        if type(row) is not dict or set(row) != {"label", "text", "locator"}:
            raise IntelligenceError("INVALID_VERIFIED_EVIDENCE")
        for key in row:
            safe_text(row[key], 4096)
    for row in value["references"]:
        if (type(row) is not dict or set(row) != {"mission_id", "record_sha256"}
                or type(row["record_sha256"]) is not str
                or re.fullmatch("[0-9a-f]{64}", row["record_sha256"]) is None):
            raise IntelligenceError("INVALID_EVIDENCE_REFERENCE")
        safe_text(row["mission_id"], 256)
    return deepcopy(value)


def explain_evidence(value):
    evidence = validate_evidence(value)
    return dict(evidence=evidence, evidence_sha256=digest(evidence),
                explanation="\n".join(f"{r['label']}: {r['text']}" for r in evidence["sections"]),
                financial_authority=False)
