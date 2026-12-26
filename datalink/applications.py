"""Flight simulation CPDLC and ADS-C application state machines.

This module models application semantics only; it does not connect to real
aviation networks or systems.
"""
from __future__ import annotations

import math
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any

from .protocol import Envelope, PROFILES


class AppError(ValueError):
    """Invalid application message or state transition."""


_REQUEST_RESPONSES = {"APPROVED", "UNABLE"}
_ALLOWED_RESPONSES = {"WILCO", "UNABLE", "STANDBY"}


def _nonempty(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _finite_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except (OverflowError, TypeError):
        return False


def _envelope(src: str, dst: str, app: str, kind: str, body: dict[str, Any]) -> Envelope:
    return Envelope(src=src, dst=dst, app=app, kind=kind, body=body)


def _validate_position(position: dict[str, Any]) -> dict[str, float]:
    if not isinstance(position, dict):
        raise AppError("position must be a mapping")
    pair = ("latitude", "longitude") if "latitude" in position or "longitude" in position else ("lat", "lon")
    required = (*pair, "altitude")
    if any(k not in position for k in required):
        raise AppError("position requires lat/lon (or latitude/longitude) and altitude")
    vals = {}
    for key in required:
        value = position[key]
        if not _finite_number(value):
            raise AppError(f"{key} must be numeric")
        vals[key] = float(value)
    lat_key, lon_key = pair
    if not -90 <= vals[lat_key] <= 90:
        raise AppError("latitude out of range")
    if not -180 <= vals[lon_key] <= 180:
        raise AppError("longitude out of range")
    if vals["altitude"] < 0:
        raise AppError("altitude must be nonnegative")
    return vals


@dataclass
class Airborne:
    address: str
    ground: str
    profile: str
    flight: str | None = None
    session: str | None = None
    logged_on: bool = False
    pending_clearances: dict[str, Envelope] = field(default_factory=dict)
    contracts: dict[str, dict[str, Any]] = field(default_factory=dict)

    pending_requests: dict[str, Envelope] = field(default_factory=dict)
    request_results: dict[str, str] = field(default_factory=dict)
    pending_logon_id: str | None = None

    def __post_init__(self) -> None:
        if not _nonempty(self.address) or not _nonempty(self.ground):
            raise AppError("aircraft and ground addresses are required")
        if self.profile not in PROFILES:
            raise AppError(f"unknown profile {self.profile!r}")

    def logon(self, flight: str) -> Envelope:
        if not isinstance(flight, str) or not flight.strip():
            raise AppError("flight identifier is required")
        if self.logged_on or self.pending_logon_id is not None:
            raise AppError("logon already active or pending")
        self.flight = flight.strip()
        message = _envelope(self.address, self.ground, "cm" if self.profile == "atn-vdl" else "afn", "request",
                            {"flight": self.flight, "profile": self.profile})
        self.pending_logon_id = message.id
        return message

    def receive(self, message: Envelope) -> list[Envelope]:
        if not isinstance(message, Envelope) or message.dst != self.address:
            raise AppError("message is not addressed to this aircraft")
        if message.src != self.ground:
            raise AppError("message is not from the connected ground station")
        if message.app in {"cm", "afn"} and message.kind == "accept":
            expected_app = "cm" if self.profile == "atn-vdl" else "afn"
            if message.app != expected_app:
                raise AppError("logon acceptance uses the wrong application")
            if self.logged_on or self.pending_logon_id is None or message.body.get("in_reply_to") != self.pending_logon_id or self.flight is None or message.body.get("flight") != self.flight:
                raise AppError("unexpected logon acceptance")
            session = message.body.get("session")
            if not _nonempty(session):
                raise AppError("logon acceptance has no session")
            self.session = session
            self.logged_on = True
            self.pending_logon_id = None
            return []
        if not self.logged_on:
            raise AppError("aircraft is not logged on")
        if message.app == "cpdlc" and message.kind == "request-reply":
            dialogue = message.body.get("dialogue")
            response = message.body.get("response")
            if not _nonempty(dialogue) or dialogue not in self.pending_requests or message.body.get("in_reply_to") != dialogue or not isinstance(response, str) or response not in _REQUEST_RESPONSES:
                raise AppError("invalid request reply correlation or response")
            del self.pending_requests[dialogue]
            self.request_results[dialogue] = response
            return []
        if message.app == "cpdlc" and message.kind == "clearance":
            if message.id in self.pending_clearances:
                raise AppError("duplicate clearance identifier")
            self.pending_clearances[message.id] = message
            return []
        if message.app == "cpdlc" and message.kind == "closure":
            dialogue = message.body.get("dialogue")
            if not isinstance(dialogue, str) or dialogue not in self.pending_clearances:
                raise AppError("closure refers to an unknown dialogue")
            del self.pending_clearances[dialogue]
            return []
        if message.app == "ads-c" and message.kind == "contract":
            if self.profile not in {"fans-vdl", "fans-satcom"}:
                raise AppError("ADS-C requires fans-satcom")
            cid, interval = message.body.get("contract_id"), message.body.get("interval_s")
            if not isinstance(cid, str) or not cid:
                raise AppError("contract_id is required")
            if not _finite_number(interval) or interval <= 0:
                raise AppError("interval_s must be positive")
            threshold = message.body.get("event_threshold")
            if threshold is not None and (not _finite_number(threshold) or threshold <= 0):
                raise AppError("event_threshold must be a positive finite number")
            self.contracts[cid] = {"interval_s": float(interval), "event_threshold": threshold, "next_due": None, "last_position": None, "demand_pending": False}
            return [_envelope(self.address, self.ground, "ads-c", "contract-accepted", {"contract_id": cid})]
        if message.app == "ads-c" and message.kind == "demand":
            cid = message.body.get("contract_id")
            if not isinstance(cid, str) or not cid:
                raise AppError("contract_id is required")
            if cid not in self.contracts:
                raise AppError("demand refers to an unknown contract")
            self.contracts[cid]["demand_pending"] = True
            return []
        if message.app == "ads-c" and message.kind == "cancel":
            cid = message.body.get("contract_id")
            if not isinstance(cid, str) or not cid:
                raise AppError("contract_id is required")
            if cid not in self.contracts:
                raise AppError("cancellation refers to an unknown contract")
            del self.contracts[cid]
            return [_envelope(self.address, self.ground, "ads-c", "contract-cancelled", {"contract_id": cid})]
        raise AppError(f"unsupported message {message.app}/{message.kind}")

    def request(self, text: str) -> Envelope:
        if not self.logged_on:
            raise AppError("aircraft is not logged on")
        if not _nonempty(text):
            raise AppError("request text is required")
        message = _envelope(self.address, self.ground, "cpdlc", "request", {"text": text.strip()})
        self.pending_requests[message.id] = message
        return message

    def respond(self, message_id: str, response: str) -> Envelope:
        if not self.logged_on:
            raise AppError("aircraft is not logged on")
        if not isinstance(message_id, str) or message_id not in self.pending_clearances:
            raise AppError("unknown or closed CPDLC dialogue")
        response = response.upper() if isinstance(response, str) else response
        if not isinstance(response, str) or response not in _ALLOWED_RESPONSES:
            raise AppError("response must be WILCO, UNABLE, or STANDBY")
        return _envelope(self.address, self.ground, "cpdlc", "response",
                         {"dialogue": message_id, "in_reply_to": message_id, "response": response})

    def reports(self, now: float, position: dict[str, Any]) -> list[Envelope]:
        if not self.logged_on:
            raise AppError("aircraft is not logged on")
        if not _finite_number(now):
            raise AppError("now must be numeric")
        pos = _validate_position(position)
        out = []
        for cid, contract in self.contracts.items():
            last = contract["last_position"]
            first_sample = last is None
            if first_sample:
                last = pos
                contract["next_due"] = float(now) + contract["interval_s"]
            periodic_due = not first_sample and contract["next_due"] is not None and now >= contract["next_due"]
            threshold = contract["event_threshold"]
            if first_sample or threshold is None:
                event = not first_sample and pos != last
            else:
                event = abs(pos["altitude"] - last["altitude"]) >= threshold
            if periodic_due:
                out.append(_envelope(self.address, self.ground, "ads-c", "report",
                                     {"contract_id": cid, "position": deepcopy(pos), "reason": "periodic", "timestamp": float(now)}))
                contract["next_due"] = float(now) + contract["interval_s"]
                contract["last_position"] = deepcopy(pos)
            elif event and not first_sample:
                out.append(_envelope(self.address, self.ground, "ads-c", "report",
                                     {"contract_id": cid, "position": deepcopy(pos), "reason": "event", "timestamp": float(now)}))
                contract["last_position"] = deepcopy(pos)
            elif first_sample:
                contract["last_position"] = deepcopy(pos)
            if contract["demand_pending"]:
                out.append(_envelope(self.address, self.ground, "ads-c", "report",
                                     {"contract_id": cid, "position": deepcopy(pos), "reason": "demand", "timestamp": float(now)}))
                contract["last_position"] = deepcopy(pos)
                contract["demand_pending"] = False
        return out


@dataclass
class Ground:
    address: str
    profile: str
    sessions: dict[str, dict[str, str]] = field(default_factory=dict)
    pending_dialogues: dict[str, dict[str, str]] = field(default_factory=dict)
    dialogue_results: dict[str, str] = field(default_factory=dict)
    last_reports: dict[str, dict[str, Any]] = field(default_factory=dict)
    contracts: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    report_history: list[dict[str, Any]] = field(default_factory=list)
    pending_cancellations: set[tuple[str, str]] = field(default_factory=set)

    pending_requests: dict[str, Envelope] = field(default_factory=dict)
    request_results: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not _nonempty(self.address):
            raise AppError("ground address is required")
        if self.profile not in PROFILES:
            raise AppError(f"unknown profile {self.profile!r}")

    def _require_session(self, aircraft: str) -> None:
        if aircraft not in self.sessions:
            raise AppError("aircraft has no active logon")

    def receive(self, message: Envelope) -> list[Envelope]:
        if not isinstance(message, Envelope) or message.dst != self.address:
            raise AppError("message is not addressed to this ground station")
        aircraft = message.src
        if message.app in {"cm", "afn"} and message.kind == "request":
            expected_app = "cm" if self.profile == "atn-vdl" else "afn"
            if message.app != expected_app:
                raise AppError("logon request uses the wrong application")
            flight, profile = message.body.get("flight"), message.body.get("profile")
            if not isinstance(flight, str) or not flight.strip() or profile != self.profile:
                raise AppError("invalid logon request or profile mismatch")
            if aircraft in self.sessions:
                raise AppError("aircraft already logged on")
            session = f"{aircraft}:{message.id}"
            self.sessions[aircraft] = {"flight": flight.strip(), "session": session}
            return [_envelope(self.address, aircraft, message.app, "accept", {"flight": flight.strip(), "session": session, "in_reply_to": message.id})]
        self._require_session(aircraft)
        if message.app == "cpdlc" and message.kind == "request":
            if message.id in self.pending_requests or message.id in self.request_results or not _nonempty(message.body.get("text")):
                raise AppError("invalid or duplicate CPDLC request")
            self.pending_requests[message.id] = message
            return []
        if message.app == "cpdlc" and message.kind == "response":
            dialogue = message.body.get("dialogue")
            if not isinstance(dialogue, str):
                raise AppError("dialogue identifier is required")
            pending = self.pending_dialogues.get(dialogue)
            if pending is None or pending["aircraft"] != aircraft:
                raise AppError("response refers to unknown or mismatched dialogue")
            response = message.body.get("response")
            if not isinstance(response, str) or response not in _ALLOWED_RESPONSES or message.body.get("in_reply_to") != dialogue:
                raise AppError("invalid CPDLC response correlation")
            if response == "STANDBY":
                self.dialogue_results[dialogue] = response
                return []
            del self.pending_dialogues[dialogue]
            self.dialogue_results[dialogue] = response
            return [_envelope(self.address, aircraft, "cpdlc", "closure", {"dialogue": dialogue, "response": response})]
        if message.app == "ads-c" and message.kind == "contract-accepted":
            cid = message.body.get("contract_id")
            if not isinstance(cid, str) or not cid:
                raise AppError("contract_id is required")
            contract = self.contracts.get((aircraft, cid))
            if contract is None or not contract["active"]:
                raise AppError("acknowledgement refers to an unknown contract")
            contract["accepted"] = True
            return []
        if message.app == "ads-c" and message.kind == "contract-cancelled":
            cid = message.body.get("contract_id")
            if not isinstance(cid, str) or not cid:
                raise AppError("contract_id is required")
            if (aircraft, cid) not in self.pending_cancellations:
                raise AppError("unexpected contract cancellation acknowledgement")
            self.pending_cancellations.remove((aircraft, cid))
            contract = self.contracts.get((aircraft, cid))
            if contract is None or not contract["cancelling"]:
                raise AppError("contract was not cancelling")
            contract["active"] = False
            contract["cancelling"] = False
            return []
        if message.app == "ads-c" and message.kind == "report":
            if self.profile not in {"fans-vdl", "fans-satcom"}:
                raise AppError("ADS-C requires a FANS profile")
            cid = message.body.get("contract_id")
            if not isinstance(cid, str) or not cid:
                raise AppError("contract_id is required")
            if (aircraft, cid) not in self.contracts:
                raise AppError("report refers to an unknown contract")
            contract = self.contracts[(aircraft, cid)]
            if not contract["active"] or not contract["accepted"]:
                raise AppError("report refers to an inactive or unaccepted contract")
            reason, timestamp = message.body.get("reason"), message.body.get("timestamp")
            if reason not in {"periodic", "event", "demand"}:
                raise AppError("invalid ADS-C report reason")
            if not _finite_number(timestamp):
                raise AppError("report timestamp must be finite numeric")
            previous = contract.get("last_timestamp")
            if previous is not None and timestamp < previous:
                raise AppError("report timestamp moved backwards")
            report = {"contract_id": cid, "position": _validate_position(message.body.get("position")),
                      "reason": reason, "timestamp": float(timestamp)}
            contract["last_timestamp"] = float(timestamp)
            self.last_reports[aircraft] = report
            self.report_history.append({"aircraft": aircraft, **deepcopy(report)})
            return []
        raise AppError(f"unsupported message {message.app}/{message.kind}")

    def reply_request(self, request_id: str, response: str) -> Envelope:
        if not _nonempty(request_id) or request_id not in self.pending_requests:
            raise AppError("unknown CPDLC request")
        if not isinstance(response, str) or response.upper() not in _REQUEST_RESPONSES:
            raise AppError("response must be APPROVED or UNABLE")
        request = self.pending_requests.pop(request_id)
        result = response.upper()
        self.request_results[request_id] = result
        return _envelope(self.address, request.src, "cpdlc", "request-reply",
                         {"dialogue": request_id, "in_reply_to": request_id, "response": result})

    def clearance(self, aircraft: str, instruction: str) -> Envelope:
        self._require_session(aircraft)
        if not isinstance(instruction, str) or not instruction.strip():
            raise AppError("instruction is required")
        msg = _envelope(self.address, aircraft, "cpdlc", "clearance", {"instruction": instruction.strip()})
        self.pending_dialogues[msg.id] = {"aircraft": aircraft, "instruction": instruction.strip()}
        return msg

    def contract(self, aircraft: str, contract_id: str, interval_s: float, event_threshold: float | None = None) -> Envelope:
        self._require_session(aircraft)
        if self.profile not in {"fans-vdl", "fans-satcom"}:
            raise AppError("ADS-C requires a FANS profile")
        if not isinstance(contract_id, str) or not contract_id:
            raise AppError("contract_id is required")
        if not _finite_number(interval_s) or interval_s <= 0:
            raise AppError("interval_s must be positive")
        if event_threshold is not None and (not _finite_number(event_threshold) or event_threshold <= 0):
            raise AppError("event_threshold must be a positive finite number")
        existing = self.contracts.get((aircraft, contract_id))
        if existing is not None and existing["active"]:
            raise AppError("contract identifier is already active or cancelling")
        self.contracts[(aircraft, contract_id)] = {"interval_s": float(interval_s), "event_threshold": event_threshold, "active": True, "cancelling": False, "accepted": False, "last_timestamp": None}
        body = {"contract_id": contract_id, "interval_s": float(interval_s)}
        if event_threshold is not None:
            body["event_threshold"] = float(event_threshold)
        return _envelope(self.address, aircraft, "ads-c", "contract", body)

    def demand(self, aircraft: str, contract_id: str) -> Envelope:
        self._require_active_contract(aircraft, contract_id)
        return _envelope(self.address, aircraft, "ads-c", "demand", {"contract_id": contract_id})

    def cancel_contract(self, aircraft: str, contract_id: str) -> Envelope:
        contract = self._require_active_contract(aircraft, contract_id)
        contract["cancelling"] = True
        self.pending_cancellations.add((aircraft, contract_id))
        return _envelope(self.address, aircraft, "ads-c", "cancel", {"contract_id": contract_id})

    def _require_active_contract(self, aircraft: str, contract_id: str) -> dict[str, Any]:
        self._require_session(aircraft)
        if not isinstance(contract_id, str) or not contract_id:
            raise AppError("contract_id is required")
        contract = self.contracts.get((aircraft, contract_id))
        if contract is None or not contract["active"] or contract["cancelling"]:
            raise AppError("unknown or inactive ADS-C contract")
        if not contract["accepted"]:
            raise AppError("ADS-C contract is not accepted yet")
        return contract
