"""Versioned, simulation-only datalink framing; these are not aviation wire formats.

The VDL bearer refers to A716/A750 VHF communications/data radio avionics;
VDL Mode 2 protocol is separate and not implemented. Satcom is abstract.
FANS models A618 air/ground character-oriented ACARS, the A620 ground-system
interface, A622 ATS applications over ACARS, and an A623 character-oriented
ATS application service as a separate simulated path. ATN models Doc 9705 network and
transport/session layers. The mappings are illustrative, not implementations
of those standards, and must never be used for real aviation operations.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import Any


class ProtocolError(ValueError):
    """Invalid, unsupported, or incompatible simulated protocol data."""


# Profile names are intentionally explicit: there is no simulated ATN satcom.
PROFILES = {
    "atn-vdl": {"stack": "atn", "bearer": "vdl", "apps": ("cm", "cpdlc")},
    "fans-vdl": {"stack": "fans", "bearer": "vdl", "apps": ("afn", "cpdlc", "ads-c", "ats-text")},
    "fans-satcom": {"stack": "fans", "bearer": "satcom", "apps": ("afn", "cpdlc", "ads-c", "ats-text")},
}

_BEARER_MAPPING = {
    "vdl": "a716-a750-vhf-radio-reference",
    "satcom": "generic-satcom",
}
_TEXT_SERVICES = ("D-ATIS", "DCL", "OCL")


def _string(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ProtocolError(f"{name} must be a non-empty string")
    return value


def _body(value: Any) -> dict:
    if not isinstance(value, dict):
        raise ProtocolError("body must be an object")
    # JSON round-trip validates keys and values and makes a defensive deep copy.
    def check_keys(item: Any) -> None:
        if isinstance(item, dict):
            if any(not isinstance(key, str) for key in item):
                raise ProtocolError("body object keys must be strings")
            for child in item.values():
                check_keys(child)
        elif isinstance(item, (list, tuple)):
            for child in item:
                check_keys(child)
    try:
        check_keys(value)
        return json.loads(json.dumps(value, allow_nan=False))
    except (TypeError, ValueError, RecursionError) as exc:
        raise ProtocolError("body must contain JSON values") from exc


@dataclass(frozen=True)
class Envelope:
    src: str
    dst: str
    app: str
    kind: str
    body: dict
    id: str = field(default_factory=lambda: str(uuid.uuid4()))

    def __post_init__(self) -> None:
        for name in ("src", "dst", "app", "kind", "id"):
            _string(getattr(self, name), name)
        object.__setattr__(self, "body", _body(self.body))


def _profile(profile: str) -> dict:
    try:
        return PROFILES[profile]
    except (KeyError, TypeError) as exc:
        raise ProtocolError(f"unknown profile: {profile!r}") from exc


def _layers(spec: dict, envelope: Envelope) -> dict:
    app, src, dst = envelope.app, envelope.src, envelope.dst
    if app not in spec["apps"]:
        raise ProtocolError(f"application {app!r} is incompatible with profile")
    if spec["stack"] == "atn":
        return {
            "network": {"mapping": "icao-doc-9705-atn", "source": src, "destination": dst},
            "transport_session": {
                "mapping": "atn-transport-session",
                "application": app,
                "message_id": envelope.id,
            },
            "application": app,
        }
    layers = {
        "air_ground": {"mapping": "a618-acars", "source": src, "destination": dst},
        "ground_interface": {"mapping": "a620-acars-ground-system", "destination": dst},
        "application": app,
    }
    if app == "ats-text":
        service = envelope.body.get("service")
        if service not in _TEXT_SERVICES:
            raise ProtocolError("ATS text service must be D-ATIS, DCL, or OCL")
        _string(envelope.body.get("text"), "ATS service text")
        layers["character_ats_service"] = {
            "mapping": "a623-character-ats",
            "service": service,
            "message_id": envelope.id,
        }
    else:
        layers["ats_acars"] = {
            "mapping": "a622-ats-over-acars",
            "application": app,
            "message_id": envelope.id,
        }
    return layers


def _bearer(spec: dict) -> dict:
    kind = spec["bearer"]
    return {"type": kind, "mapping": _BEARER_MAPPING[kind]}


def encode(envelope: Envelope, profile: str) -> bytes:
    spec = _profile(profile)
    if not isinstance(envelope, Envelope):
        raise ProtocolError("expected Envelope")
    # Revalidate in case the caller modified the mutable body after construction.
    for name in ("src", "dst", "app", "kind", "id"):
        _string(getattr(envelope, name), name)
    body = _body(envelope.body)
    document = {
        "version": 1,
        "profile": profile,
        "bearer": _bearer(spec),
        "addressing": {"src": envelope.src, "dst": envelope.dst},
        "stack": {"type": spec["stack"], "layers": _layers(spec, envelope)},
        "message": {"id": envelope.id, "app": envelope.app, "kind": envelope.kind, "body": body},
    }
    return json.dumps(document, ensure_ascii=True, allow_nan=False, separators=(",", ":"), sort_keys=True).encode("utf-8")


def _object(value: Any, keys: set[str], name: str) -> dict:
    if not isinstance(value, dict) or set(value) != keys:
        raise ProtocolError(f"invalid {name} fields")
    return value


def decode(data: bytes, profile: str) -> Envelope:
    spec = _profile(profile)
    if not isinstance(data, bytes):
        raise ProtocolError("data must be bytes")
    def pairs(items: list[tuple[str, Any]]) -> dict:
        result = {}
        for key, value in items:
            if key in result:
                raise ProtocolError(f"duplicate field: {key}")
            result[key] = value
        return result
    def bad_constant(value: str) -> None:
        raise ProtocolError(f"invalid JSON constant: {value}")
    try:
        doc = json.loads(data.decode("utf-8"), object_pairs_hook=pairs, parse_constant=bad_constant)
        _object(doc, {"version", "profile", "bearer", "addressing", "stack", "message"}, "document")
        if type(doc["version"]) is not int or doc["version"] != 1 or doc["profile"] != profile:
            raise ProtocolError("unsupported version or profile mismatch")
        bearer = _object(doc["bearer"], {"type", "mapping"}, "bearer")
        if bearer != _bearer(spec):
            raise ProtocolError("bearer mismatch")
        addr = _object(doc["addressing"], {"src", "dst"}, "addressing")
        stack = _object(doc["stack"], {"type", "layers"}, "stack")
        msg = _object(doc["message"], {"id", "app", "kind", "body"}, "message")
        envelope = Envelope(
            src=addr["src"], dst=addr["dst"], app=msg["app"],
            kind=msg["kind"], body=msg["body"], id=msg["id"],
        )
        if stack != {"type": spec["stack"], "layers": _layers(spec, envelope)}:
            raise ProtocolError("stack layers mismatch")
        return envelope
    except ProtocolError:
        raise
    except (UnicodeError, json.JSONDecodeError, TypeError, ValueError, RecursionError) as exc:
        raise ProtocolError("invalid protocol data") from exc
