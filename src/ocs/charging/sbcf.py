"""Session Based Charging Function (SBCF): data sessions and voice calls (CCR-I/U/T).

Per session and per rating group it keeps the open reservation, the cumulative usage and
the money charged so far. Responsibilities:

* Duplicate detection by (Session-Id, CC-Request-Number): a retransmitted CCR (T flag after
  a PCEF timeout or a DRA failover) gets the cached answer and is never charged twice.
  Recently closed sessions are remembered too, so a retransmitted CCR-T is not a 5002.
* Validity-Time capped at the next tariff change (Tariff-Time-Change is sent as well).
* Quota threshold (Volume/Time-Quota-Threshold) so the PCEF re-authorizes before the
  grant runs out and the user never sees a stall.
* Session supervision: idle sessions are closed and their reservations released.
* One CDR per (session, rating group) when the session closes.
"""

from __future__ import annotations

import logging
import math
import threading
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from ocs.charging.abmf import Abmf, DebitResult
from ocs.charging.cdr import CdrWriter
from ocs.charging.models import (
    ChargingObserver,
    ChargingRequest,
    ChargingResult,
    Clock,
    Outcome,
    RatingContext,
    RequestType,
    Reservation,
    SubscriberStatus,
    UnitKind,
    UnitRequest,
    UnitResult,
    utc_now,
)
from ocs.charging.rating import Pricing, RatingEngine, RatingError
from ocs.store.base import BalanceStore

log = logging.getLogger("ocs.sbcf")

OUTCOME_METRIC = {
    Outcome.CREDIT_LIMIT_REACHED: "credit_limit_reached",
    Outcome.END_USER_SERVICE_DENIED: "service_denied",
    Outcome.USER_UNKNOWN: "user_unknown",
    Outcome.RATING_FAILED: "rating_failed",
}


@dataclass(slots=True)
class GroupState:
    rating_group: int
    service_id: int | None = None
    service: str = ""
    unit: UnitKind | None = None
    zone: str = ""
    reservation_id: str | None = None
    granted: int = 0
    used_total: int = 0
    money_units: int = 0  # cumulative units paid with money (drives incremental rating)
    allowance_units: int = 0
    charged_micros: int = 0
    overusage: int = 0


@dataclass(slots=True)
class Session:
    session_id: str
    subscriber_id: str
    imsi: str | None
    opened_at: datetime
    last_activity: datetime
    context: RatingContext
    request_number: int = -1
    last_answer: ChargingResult | None = None
    groups: dict[int, GroupState] = field(default_factory=dict)
    updates: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)


class SessionCharging:
    def __init__(
        self,
        abmf: Abmf,
        rating: RatingEngine,
        store: BalanceStore,
        cdr: CdrWriter | None,
        *,
        node: str,
        clock: Clock = utc_now,
        validity_time: int = 600,
        reservation_grace: int = 30,
        observer: ChargingObserver | None = None,
        closed_cache_size: int = 50_000,
    ) -> None:
        self.abmf = abmf
        self.rating = rating
        self.store = store
        self.cdr = cdr
        self.node = node
        self.clock = clock
        self.validity_time = validity_time
        self.reservation_grace = reservation_grace
        self.idle_timeout = timedelta(seconds=validity_time * 2 + reservation_grace)
        self.observer = observer or ChargingObserver()
        self._sessions: dict[str, Session] = {}
        self._table_lock = threading.Lock()
        self._closed: OrderedDict[str, tuple[int, ChargingResult]] = OrderedDict()
        self._closed_cache_size = closed_cache_size

    # ------------------------------------------------------------------------- public
    @property
    def active_sessions(self) -> int:
        return len(self._sessions)

    def get(self, session_id: str) -> Session | None:
        return self._sessions.get(session_id)

    def handle(self, req: ChargingRequest) -> ChargingResult:
        if req.request_type is RequestType.INITIAL:
            return self._initial(req)
        session = self._sessions.get(req.session_id)
        if session is None:
            closed = self._closed.get(req.session_id)
            if closed is not None and closed[0] == req.request_number:
                self.observer.on_duplicate()
                return _as_duplicate(closed[1])
            return ChargingResult(Outcome.UNKNOWN_SESSION, error_message="unknown or closed session")
        with session.lock:
            early = self._sequence_check(session, req)
            if early is not None:
                return early
            session.last_activity = self.clock()
            session.context = req.context
            if req.request_type is RequestType.UPDATE:
                session.updates += 1
                result = self._process_units(session, req)
            else:
                result = self._terminate(session, req)
            session.request_number = req.request_number
            session.last_answer = result
            return result

    def drop_all(self) -> int:
        """Forget every session without releasing anything (simulates a process crash).

        The reservations stay in the balance store until they expire, which is exactly what
        happens when a real node dies; another node's sweeper (or the DB job) returns them."""
        with self._table_lock:
            count = len(self._sessions)
            self._sessions.clear()
        return count

    def sweep(self, now: datetime | None = None) -> tuple[int, int]:
        """Expire stale reservations and close idle sessions. Returns (expired, closed)."""
        now = now or self.clock()
        expired = self.abmf.expire(now)
        for res in expired:
            self._forget_reservation(res)
        if expired:
            self.observer.on_expired(len(expired))
        closed = 0
        for session in [
            s for s in list(self._sessions.values()) if s.last_activity + self.idle_timeout < now
        ]:
            with session.lock:
                if session.session_id not in self._sessions:
                    continue
                self._close(session, cause="SESSION_TIMEOUT", now=now)
                closed += 1
        return len(expired), closed

    # ------------------------------------------------------------------------- flows
    def _initial(self, req: ChargingRequest) -> ChargingResult:
        existing = self._sessions.get(req.session_id)
        if existing is not None:
            with existing.lock:
                if existing.request_number == req.request_number and existing.last_answer is not None:
                    self.observer.on_duplicate()
                    return _as_duplicate(existing.last_answer)
            return ChargingResult(Outcome.INVALID_REQUEST, error_message="session already exists")

        subscriber = self.store.find_subscriber(req.subscriber_key)
        if subscriber is None:
            self.observer.on_outcome("user_unknown")
            return ChargingResult(Outcome.USER_UNKNOWN, error_message="subscriber not provisioned")
        if subscriber.status is not SubscriberStatus.ACTIVE:
            self.observer.on_outcome("service_denied")
            return ChargingResult(
                Outcome.END_USER_SERVICE_DENIED, error_message=f"subscriber {subscriber.status.value}"
            )

        now = self.clock()
        session = Session(
            session_id=req.session_id,
            subscriber_id=subscriber.id,
            imsi=subscriber.imsi,
            opened_at=now,
            last_activity=now,
            context=req.context,
        )
        with self._table_lock:
            if req.session_id in self._sessions:
                return ChargingResult(Outcome.INVALID_REQUEST, error_message="session already exists")
            self._sessions[req.session_id] = session
        with session.lock:
            result = self._process_units(session, req)
            session.request_number = req.request_number
            session.last_answer = result
            if result.outcome is not Outcome.SUCCESS:
                # Nothing was granted: the PCEF will not establish the bearer. Do not keep state.
                self._close(session, cause="REJECTED", now=now, write_cdr=False)
            return result

    def _sequence_check(self, session: Session, req: ChargingRequest) -> ChargingResult | None:
        if req.request_number == session.request_number and session.last_answer is not None:
            self.observer.on_duplicate()
            return _as_duplicate(session.last_answer)
        if req.request_number < session.request_number:
            return ChargingResult(
                Outcome.OUT_OF_SEQUENCE,
                error_message=f"CC-Request-Number {req.request_number} < {session.request_number}",
            )
        return None

    def _process_units(self, session: Session, req: ChargingRequest) -> ChargingResult:
        results: list[UnitResult] = []
        terminating = req.request_type is RequestType.TERMINATION
        for unit_req in req.units:
            group = session.groups.get(unit_req.rating_group)
            if group is None:
                group = GroupState(unit_req.rating_group, unit_req.service_id)
                session.groups[unit_req.rating_group] = group
            try:
                pricing = self.rating.rate(unit_req.rating_group, req.context)
            except RatingError as exc:
                self.observer.on_outcome("rating_failed")
                results.append(UnitResult(unit_req.rating_group, unit_req.service_id, Outcome.RATING_FAILED))
                log.warning(str(exc), extra={"ctx": {"session_id": session.session_id}})
                continue
            group.service, group.unit, group.zone = pricing.service, pricing.unit, pricing.zone

            if group.reservation_id is not None or unit_req.used > 0:
                self._report_usage(session, group, pricing, unit_req.used)

            if terminating or not unit_req.request_units:
                if not terminating:
                    results.append(
                        UnitResult(unit_req.rating_group, unit_req.service_id, Outcome.SUCCESS, pricing.unit)
                    )
                continue
            results.append(self._reserve(session, group, pricing, unit_req))

        if not results or any(r.outcome is Outcome.SUCCESS for r in results):
            top = Outcome.SUCCESS
        else:
            top = (
                results[0].outcome if len({r.outcome for r in results}) == 1 else Outcome.CREDIT_LIMIT_REACHED
            )
        return ChargingResult(top, results)

    def _report_usage(self, session: Session, group: GroupState, pricing: Pricing, used: int) -> None:
        debit: DebitResult = self.abmf.commit(
            session.subscriber_id,
            group.reservation_id,
            used,
            pricing,
            session.session_id,
            cumulative_money_units=group.money_units,
        )
        group.reservation_id = None
        group.granted = 0
        group.used_total += max(used, 0)
        group.money_units += debit.money_units
        group.allowance_units += debit.allowance_units
        group.charged_micros += debit.charged_micros
        if debit.units_covered or debit.charged_micros:
            self.observer.on_charge(
                pricing.service, pricing.zone, debit.charged_micros, debit.units_covered, pricing.unit
            )
        if debit.overusage:
            group.overusage += debit.overusage
            self.observer.on_overusage(pricing.service, debit.overusage)

    def _reserve(
        self, session: Session, group: GroupState, pricing: Pricing, unit_req: UnitRequest
    ) -> UnitResult:
        requested = min(unit_req.requested or pricing.default_grant, pricing.max_grant)
        validity = self._validity(pricing)
        res = self.abmf.reserve(
            session.subscriber_id,
            session.session_id,
            pricing,
            requested,
            ttl_seconds=validity + self.reservation_grace,
            cumulative_money_units=group.money_units,
        )
        if res.outcome is not Outcome.SUCCESS or res.reservation is None:
            self.observer.on_outcome(OUTCOME_METRIC.get(res.outcome, "credit_limit_reached"))
            log.info(
                "credit limit reached",
                extra={
                    "ctx": {
                        "event": "credit.limit_reached",
                        "session_id": session.session_id,
                        "subscriber": session.subscriber_id,
                        "rating_group": group.rating_group,
                    }
                },
            )
            return UnitResult(group.rating_group, unit_req.service_id, res.outcome, pricing.unit)
        group.reservation_id = res.reservation.id
        group.granted = res.granted
        self.observer.on_outcome("final_unit" if res.final_unit else "granted")
        threshold = None
        pct = self.rating.plan.quota_threshold_pct
        if pct and pricing.unit is not UnitKind.EVENTS and not res.final_unit:
            threshold = max(1, res.granted * pct // 100)
        return UnitResult(
            rating_group=group.rating_group,
            service_id=unit_req.service_id,
            outcome=Outcome.SUCCESS,
            unit=pricing.unit,
            granted=res.granted,
            validity_time=validity,
            final_unit=res.final_unit,
            tariff_time_change=pricing.valid_until,
            quota_threshold=threshold,
        )

    def _validity(self, pricing: Pricing) -> int:
        validity = self.validity_time
        if pricing.valid_until is not None:
            seconds = math.ceil((pricing.valid_until - self.clock()).total_seconds())
            validity = max(1, min(validity, seconds))
        return validity

    def _terminate(self, session: Session, req: ChargingRequest) -> ChargingResult:
        self._process_units(session, req)
        self._close(session, cause=req.termination_cause or "NORMAL", now=self.clock())
        result = ChargingResult(Outcome.SUCCESS)
        self._remember_closed(session.session_id, req.request_number, result)
        return result

    def _close(self, session: Session, *, cause: str, now: datetime, write_cdr: bool = True) -> None:
        for group in session.groups.values():
            if group.reservation_id is not None:
                self.abmf.release(session.subscriber_id, group.reservation_id)
                group.reservation_id = None
        with self._table_lock:
            self._sessions.pop(session.session_id, None)
        if write_cdr:
            self._write_cdrs(session, cause, now)

    def _write_cdrs(self, session: Session, cause: str, now: datetime) -> None:
        records: list[dict[str, Any]] = []
        for group in session.groups.values():
            if not group.service:
                continue
            records.append(
                {
                    "record_type": "OCS-SESSION",
                    "cdr_id": uuid.uuid4().hex,
                    "node": self.node,
                    "session_id": session.session_id,
                    "subscriber_id": session.subscriber_id,
                    "imsi": session.imsi,
                    "rating_group": group.rating_group,
                    "service_id": group.service_id,
                    "service": group.service,
                    "unit": group.unit.value if group.unit else None,
                    "zone": group.zone,
                    "serving_plmn": session.context.serving_plmn,
                    "units_used": group.used_total,
                    "allowance_units": group.allowance_units,
                    "money_units": group.money_units,
                    "charged_micros": group.charged_micros,
                    "overusage_units": group.overusage,
                    "currency": self.rating.plan.currency,
                    "opened_at": session.opened_at.isoformat(),
                    "closed_at": now.isoformat(),
                    "duration_s": round((now - session.opened_at).total_seconds(), 3),
                    "updates": session.updates,
                    "cause": cause,
                }
            )
        if records and self.cdr is not None:
            self.cdr.write_many(records)
        for _ in records:
            self.observer.on_cdr(cause)

    def _remember_closed(self, session_id: str, request_number: int, result: ChargingResult) -> None:
        self._closed[session_id] = (request_number, result)
        while len(self._closed) > self._closed_cache_size:
            self._closed.popitem(last=False)

    def _forget_reservation(self, reservation: Reservation) -> None:
        session = self._sessions.get(reservation.session_id)
        if session is None:
            return
        with session.lock:
            group = session.groups.get(reservation.rating_group)
            if group is not None and group.reservation_id == reservation.id:
                group.reservation_id = None
                group.granted = 0


def _as_duplicate(result: ChargingResult) -> ChargingResult:
    return ChargingResult(result.outcome, result.units, result.error_message, duplicate=True)
