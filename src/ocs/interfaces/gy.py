"""Gy/Ro adapter: Diameter Credit-Control (RFC 4006 + 3GPP TS 32.299) <-> charging domain.

Supports the multiple-services format (Multiple-Services-Credit-Control per Rating-Group)
and the single-service format (top-level RSU/USU, rating group from Service-Context-Id).
Validation follows RFC 6733: missing mandatory AVP -> 5005 with Failed-AVP; unknown AVP
with the M bit -> 5001; bad enumerated value -> 5004.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from typing import Any

from ocs.charging.models import (
    ChargingRequest,
    ChargingResult,
    Clock,
    EventAction,
    EventRequest,
    EventResult,
    Outcome,
    RatingContext,
    RequestType,
    UnitKind,
    UnitRequest,
    utc_now,
)
from ocs.charging.system import OnlineChargingSystem
from ocs.diameter import constants as c
from ocs.diameter.codec import Avp, Message, avp
from ocs.diameter.dictionary import AvpType, lookup
from ocs.diameter.peer import LocalIdentity, PeerConnection, make_answer
from ocs.observability.ocs_metrics import OcsMetrics

log = logging.getLogger("ocs.gy")

RESULT_CODE = {
    Outcome.SUCCESS: c.ResultCode.SUCCESS,
    Outcome.CREDIT_LIMIT_REACHED: c.ResultCode.CREDIT_LIMIT_REACHED,
    Outcome.END_USER_SERVICE_DENIED: c.ResultCode.END_USER_SERVICE_DENIED,
    Outcome.USER_UNKNOWN: c.ResultCode.USER_UNKNOWN,
    Outcome.RATING_FAILED: c.ResultCode.RATING_FAILED,
    Outcome.UNKNOWN_SESSION: c.ResultCode.UNKNOWN_SESSION_ID,
    Outcome.OUT_OF_SEQUENCE: c.ResultCode.UNABLE_TO_COMPLY,
    Outcome.INVALID_REQUEST: c.ResultCode.UNABLE_TO_COMPLY,
}
UNIT_AVP = {
    UnitKind.BYTES: "CC-Total-Octets",
    UnitKind.SECONDS: "CC-Time",
    UnitKind.EVENTS: "CC-Service-Specific-Units",
}
REQUEST_TYPE = {
    c.CCRequestType.INITIAL_REQUEST: RequestType.INITIAL,
    c.CCRequestType.UPDATE_REQUEST: RequestType.UPDATE,
    c.CCRequestType.TERMINATION_REQUEST: RequestType.TERMINATION,
    c.CCRequestType.EVENT_REQUEST: RequestType.EVENT,
}
ACTION = {
    c.RequestedAction.DIRECT_DEBITING: EventAction.DIRECT_DEBITING,
    c.RequestedAction.REFUND_ACCOUNT: EventAction.REFUND_ACCOUNT,
    c.RequestedAction.CHECK_BALANCE: EventAction.CHECK_BALANCE,
    c.RequestedAction.PRICE_ENQUIRY: EventAction.PRICE_ENQUIRY,
}
MANDATORY = (
    "Session-Id",
    "Origin-Host",
    "Origin-Realm",
    "Destination-Realm",
    "Auth-Application-Id",
    "Service-Context-Id",
    "CC-Request-Type",
    "CC-Request-Number",
)


def _zero_avp(name: str) -> Avp:
    """Example of a missing AVP for Failed-AVP: correct type, zero-filled value (RFC 6733 7.5)."""
    t = lookup(name).type
    if t is AvpType.GROUPED:
        return avp(name, [])
    if t in (AvpType.UTF8STRING, AvpType.DIAMETER_IDENTITY, AvpType.DIAMETER_URI):
        return avp(name, "")
    if t is AvpType.OCTET_STRING:
        return avp(name, b"")
    return avp(name, 0)


def _units_in(group: Avp | None) -> int | None:
    if group is None:
        return None
    for name in ("CC-Total-Octets", "CC-Time", "CC-Service-Specific-Units"):
        value = group.get(name)
        if value is not None:
            return int(value)
    io = (group.get("CC-Input-Octets"), group.get("CC-Output-Octets"))
    if any(v is not None for v in io):
        return sum(int(v or 0) for v in io)
    return None


class GyApplication:
    def __init__(
        self,
        ocs: OnlineChargingSystem,
        identity: LocalIdentity,
        *,
        metrics: OcsMetrics | None = None,
        offload: bool = False,
        clock: Clock = utc_now,
    ) -> None:
        self.ocs = ocs
        self.identity = identity
        self.metrics = metrics
        self.offload = offload
        self.clock = clock
        # Fault injection for chaos experiments (demo console, game days). Off by default.
        self.fault_delay = 0.0  # seconds added before answering
        self.fault_error_ratio = 0.0  # share of CCRs answered 5012 *without* being processed

    async def handle(self, msg: Message, conn: PeerConnection) -> Message:
        started = time.perf_counter()
        request_type = "NONE"
        if msg.command_code != c.Command.CREDIT_CONTROL:
            answer = make_answer(msg, self.identity, c.ResultCode.COMMAND_UNSUPPORTED)
        elif msg.application_id != c.Application.CREDIT_CONTROL:
            answer = make_answer(msg, self.identity, c.ResultCode.APPLICATION_UNSUPPORTED)
        else:
            rt = msg.get("CC-Request-Type")
            if isinstance(rt, c.CCRequestType):
                request_type = REQUEST_TYPE[rt].value
            if self.fault_delay:
                await asyncio.sleep(self.fault_delay)
            if self.fault_error_ratio and random.random() < self.fault_error_ratio:
                answer = make_answer(msg, self.identity, c.ResultCode.UNABLE_TO_COMPLY, "injected fault")
            else:
                try:
                    # Blocking stores (Oracle) run in the thread pool; the in-memory store stays on the loop.
                    answer = await asyncio.to_thread(self.process, msg) if self.offload else self.process(msg)
                except Exception:
                    # Store down, CDR disk full, retries exhausted on a hot account... Answered here
                    # (not by the peer's last-resort handler) so the 5012 is counted in the SLI.
                    ctx = {"event": "ccr.failed", "session_id": msg.session_id, "request_type": request_type}
                    log.exception("ccr failed", extra={"ctx": ctx})
                    answer = make_answer(msg, self.identity, c.ResultCode.UNABLE_TO_COMPLY, "internal error")
        elapsed = time.perf_counter() - started
        rc = answer.result_code
        if self.metrics is not None:
            self.metrics.observe_diameter("CCR", request_type, rc, elapsed)
        level = logging.DEBUG if rc == c.ResultCode.SUCCESS else logging.INFO
        if log.isEnabledFor(level):
            log.log(
                level,
                "ccr processed",
                extra={
                    "ctx": {
                        "event": "ccr.processed",
                        "session_id": msg.session_id,
                        "subscriber": self._subscriber(msg),
                        "request_type": request_type,
                        "request_number": msg.get("CC-Request-Number"),
                        "result_code": rc,
                        "duration_ms": round(elapsed * 1000, 3),
                        "peer": conn.label,
                    }
                },
            )
        return answer

    # ------------------------------------------------------------------------- decoding
    def process(self, msg: Message) -> Message:
        for name in MANDATORY:
            if msg.find(name) is None:
                return self._failed(msg, c.ResultCode.MISSING_AVP, _zero_avp(name), f"missing {name}")
        for a in msg.avps:
            if a.definition is None and a.mandatory:
                return self._failed(msg, c.ResultCode.AVP_UNSUPPORTED, a, f"unsupported AVP {a.name}")
        rt = msg.get("CC-Request-Type")
        if not isinstance(rt, c.CCRequestType):
            return self._failed(
                msg, c.ResultCode.INVALID_AVP_VALUE, msg.find("CC-Request-Type"), "bad CC-Request-Type"
            )
        subscriber = self._subscriber(msg)
        if subscriber is None:
            return self._failed(
                msg, c.ResultCode.MISSING_AVP, _zero_avp("Subscription-Id"), "missing Subscription-Id"
            )
        ctx = self._context(msg)
        if rt is c.CCRequestType.EVENT_REQUEST:
            return self._event(msg, subscriber, ctx)
        request = ChargingRequest(
            session_id=str(msg.session_id),
            subscriber_key=subscriber,
            request_type=REQUEST_TYPE[rt],
            request_number=int(msg.get("CC-Request-Number")),
            units=self._unit_requests(msg, ctx),
            context=ctx,
            termination_cause=self._termination_cause(msg),
        )
        return self._session_answer(msg, self.ocs.charge_session(request))

    @staticmethod
    def _subscriber(msg: Message) -> str | None:
        found: dict[int, str] = {}
        for sub in msg.find_all("Subscription-Id"):
            kind, data = sub.get("Subscription-Id-Type"), sub.get("Subscription-Id-Data")
            if kind is not None and data:
                found.setdefault(int(kind), str(data))
        for kind in (c.SubscriptionIdType.END_USER_E164, c.SubscriptionIdType.END_USER_IMSI):
            if kind in found:
                return found[kind]
        user = msg.get("User-Name")
        return str(user) if user else None

    def _context(self, msg: Message) -> RatingContext:
        plmn = None
        info = msg.find("Service-Information")
        if info is not None:
            ps = info.find("PS-Information")
            if ps is not None:
                plmn = ps.get("3GPP-SGSN-MCC-MNC")
        ts = msg.get("Event-Timestamp") or self.clock()
        return RatingContext(timestamp=ts, serving_plmn=plmn, service_context=msg.get("Service-Context-Id"))

    def _unit_requests(self, msg: Message, ctx: RatingContext) -> list[UnitRequest]:
        default_rg = self.ocs.plan.default_rating_group(ctx.service_context)
        msccs = msg.find_all("Multiple-Services-Credit-Control")
        if not msccs:
            rsu = msg.find("Requested-Service-Unit")
            used = sum(_units_in(u) or 0 for u in msg.find_all("Used-Service-Unit"))
            return [
                UnitRequest(
                    rating_group=default_rg if default_rg is not None else -1,
                    service_id=msg.get("Service-Identifier"),
                    request_units=rsu is not None,
                    requested=_units_in(rsu),
                    used=used,
                )
            ]
        units = []
        for m in msccs:
            rsu = m.find("Requested-Service-Unit")
            usus = m.find_all("Used-Service-Unit")
            reason = m.get("Reporting-Reason")
            for u in usus:
                reason = u.get("Reporting-Reason", reason)
            rg = m.get("Rating-Group", default_rg)
            units.append(
                UnitRequest(
                    rating_group=int(rg) if rg is not None else -1,
                    service_id=m.get("Service-Identifier"),
                    request_units=rsu is not None,
                    requested=_units_in(rsu),
                    used=sum(_units_in(u) or 0 for u in usus),
                    reporting_reason=reason.name if isinstance(reason, c.ReportingReason) else None,
                )
            )
        return units

    @staticmethod
    def _termination_cause(msg: Message) -> str | None:
        cause = msg.get("Termination-Cause")
        if isinstance(cause, c.TerminationCause):
            return "NORMAL" if cause is c.TerminationCause.LOGOUT else cause.name
        return None

    # ------------------------------------------------------------------------- encoding
    def _base_answer(self, msg: Message, result_code: int) -> Message:
        ans = make_answer(msg, self.identity, result_code)
        ans.add("Auth-Application-Id", c.Application.CREDIT_CONTROL)
        ans.add("CC-Request-Type", msg.get("CC-Request-Type"))
        ans.add("CC-Request-Number", msg.get("CC-Request-Number"))
        return ans

    def _failed(self, msg: Message, code: int, failed: Avp | None, error: str) -> Message:
        ans = make_answer(msg, self.identity, code, error)
        for name in ("CC-Request-Type", "CC-Request-Number"):
            value = msg.get(name)
            if value is not None:
                ans.add(name, value)
        if failed is not None:
            ans.append(avp("Failed-AVP", [failed]))
        return ans

    def _session_answer(self, msg: Message, result: ChargingResult) -> Message:
        ans = self._base_answer(msg, RESULT_CODE[result.outcome])
        if result.outcome is not Outcome.SUCCESS and result.error_message:
            ans.add("Error-Message", result.error_message)
        for u in result.units:
            children: list[Avp] = []
            if u.granted and u.unit is not None:
                children.append(avp("Granted-Service-Unit", [avp(UNIT_AVP[u.unit], u.granted)]))
            if u.rating_group >= 0:
                children.append(avp("Rating-Group", u.rating_group))
            if u.service_id is not None:
                children.append(avp("Service-Identifier", u.service_id))
            if u.validity_time is not None:
                children.append(avp("Validity-Time", u.validity_time))
            children.append(avp("Result-Code", RESULT_CODE[u.outcome]))
            if u.final_unit:
                children.append(
                    avp("Final-Unit-Indication", [avp("Final-Unit-Action", c.FinalUnitAction.TERMINATE)])
                )
            if u.tariff_time_change is not None:
                children.append(avp("Tariff-Time-Change", u.tariff_time_change))
            if u.quota_threshold is not None:
                name = "Volume-Quota-Threshold" if u.unit is UnitKind.BYTES else "Time-Quota-Threshold"
                children.append(avp(name, u.quota_threshold))
            ans.append(avp("Multiple-Services-Credit-Control", children))
        return ans

    def _event(self, msg: Message, subscriber: str, ctx: RatingContext) -> Message:
        action = msg.get("Requested-Action", c.RequestedAction.DIRECT_DEBITING)
        if not isinstance(action, c.RequestedAction):
            return self._failed(
                msg, c.ResultCode.INVALID_AVP_VALUE, msg.find("Requested-Action"), "bad Requested-Action"
            )
        mscc = msg.find("Multiple-Services-Credit-Control")
        scope: Any = mscc if mscc is not None else msg
        default_rg = self.ocs.plan.default_rating_group(ctx.service_context)
        rg = scope.get("Rating-Group", default_rg)
        result: EventResult = self.ocs.charge_event(
            EventRequest(
                session_id=str(msg.session_id),
                subscriber_key=subscriber,
                action=ACTION[action],
                rating_group=int(rg) if rg is not None else -1,
                context=ctx,
                request_number=int(msg.get("CC-Request-Number")),
                service_id=scope.get("Service-Identifier"),
                units=_units_in(scope.find("Requested-Service-Unit")),
            )
        )
        ans = self._base_answer(msg, RESULT_CODE[result.outcome])
        ans.add("Requested-Action", action)
        if result.error_message and result.outcome is not Outcome.SUCCESS:
            ans.add("Error-Message", result.error_message)
        granted: list[Avp] = []
        if result.granted and result.unit is not None:
            granted.append(avp("Granted-Service-Unit", [avp(UNIT_AVP[result.unit], result.granted)]))
        if mscc is not None:
            children = [*granted, avp("Rating-Group", int(rg)) if rg is not None else None]
            children.append(avp("Result-Code", RESULT_CODE[result.outcome]))
            ans.append(avp("Multiple-Services-Credit-Control", [a for a in children if a is not None]))
        else:
            ans.append(*granted)
        if action in (c.RequestedAction.PRICE_ENQUIRY, c.RequestedAction.DIRECT_DEBITING) and (
            result.outcome is Outcome.SUCCESS
        ):
            ans.append(
                avp(
                    "Cost-Information",
                    [
                        avp("Unit-Value", [avp("Value-Digits", result.cost_micros), avp("Exponent", -6)]),
                        avp("Currency-Code", c.CURRENCY_NUMERIC.get(result.currency, 986)),
                    ],
                )
            )
        if action is c.RequestedAction.CHECK_BALANCE and result.enough_credit is not None:
            ans.add(
                "Check-Balance-Result",
                c.CheckBalanceResult.ENOUGH_CREDIT
                if result.enough_credit
                else c.CheckBalanceResult.NO_CREDIT,
            )
        return ans
