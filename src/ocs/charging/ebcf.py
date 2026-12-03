"""Event Based Charging Function (EBCF): SMS, MMS, content purchases (CCR-EVENT).

Immediate Event Charging (IEC): one request, all-or-nothing debit. Retransmissions are
detected by (Session-Id, CC-Request-Number) and answered from cache: a duplicated SMS
CCR after a timeout must never charge the subscriber twice.
"""

from __future__ import annotations

import dataclasses
import threading
import uuid
from collections import OrderedDict

from ocs.charging.abmf import Abmf
from ocs.charging.cdr import CdrWriter
from ocs.charging.models import (
    ChargingObserver,
    Clock,
    EventAction,
    EventRequest,
    EventResult,
    Outcome,
    SubscriberStatus,
    utc_now,
)
from ocs.charging.rating import RatingEngine, RatingError
from ocs.store.base import BalanceStore


class EventCharging:
    def __init__(
        self,
        abmf: Abmf,
        rating: RatingEngine,
        store: BalanceStore,
        cdr: CdrWriter | None,
        *,
        node: str,
        clock: Clock = utc_now,
        observer: ChargingObserver | None = None,
        dedup_cache_size: int = 100_000,
    ) -> None:
        self.abmf = abmf
        self.rating = rating
        self.store = store
        self.cdr = cdr
        self.node = node
        self.clock = clock
        self.observer = observer or ChargingObserver()
        self._seen: OrderedDict[tuple[str, int], EventResult] = OrderedDict()
        self._seen_size = dedup_cache_size
        self._lock = threading.Lock()

    def handle(self, req: EventRequest) -> EventResult:
        key = (req.session_id, req.request_number)
        with self._lock:
            cached = self._seen.get(key)
        if cached is not None:
            self.observer.on_duplicate()
            return dataclasses.replace(cached, duplicate=True)
        result = self._handle(req)
        with self._lock:
            self._seen[key] = result
            while len(self._seen) > self._seen_size:
                self._seen.popitem(last=False)
        return result

    def _handle(self, req: EventRequest) -> EventResult:
        currency = self.rating.plan.currency
        subscriber = self.store.find_subscriber(req.subscriber_key)
        if subscriber is None:
            self.observer.on_outcome("user_unknown")
            return EventResult(
                Outcome.USER_UNKNOWN, currency=currency, error_message="subscriber not provisioned"
            )
        try:
            pricing = self.rating.rate(req.rating_group, req.context)
        except RatingError as exc:
            self.observer.on_outcome("rating_failed")
            return EventResult(Outcome.RATING_FAILED, currency=currency, error_message=str(exc))
        units = req.units or pricing.default_grant

        if req.action is EventAction.PRICE_ENQUIRY:
            return EventResult(
                Outcome.SUCCESS, unit=pricing.unit, cost_micros=pricing.cost(units), currency=currency
            )
        if req.action is EventAction.CHECK_BALANCE:
            enough = self.abmf.can_afford(subscriber.id, pricing, units)
            return EventResult(Outcome.SUCCESS, unit=pricing.unit, enough_credit=enough, currency=currency)
        if req.action is EventAction.REFUND_ACCOUNT:
            micros = pricing.cost(units)
            self.abmf.refund(subscriber.id, req.session_id, req.rating_group, micros)
            self._cdr(req, subscriber.id, pricing.service, pricing.zone, units, -micros, "REFUND")
            return EventResult(
                Outcome.SUCCESS, granted=units, unit=pricing.unit, cost_micros=micros, currency=currency
            )

        if subscriber.status is not SubscriberStatus.ACTIVE:
            self.observer.on_outcome("service_denied")
            return EventResult(
                Outcome.END_USER_SERVICE_DENIED, currency=currency, error_message=subscriber.status.value
            )
        debit = self.abmf.direct_debit(subscriber.id, req.session_id, pricing, units)
        if debit.units_covered < units:
            self.observer.on_outcome("credit_limit_reached")
            return EventResult(Outcome.CREDIT_LIMIT_REACHED, unit=pricing.unit, currency=currency)
        self.observer.on_outcome("granted")
        self.observer.on_charge(pricing.service, pricing.zone, debit.charged_micros, units, pricing.unit)
        self._cdr(
            req,
            subscriber.id,
            pricing.service,
            pricing.zone,
            units,
            debit.charged_micros,
            "NORMAL",
            allowance=debit.allowance_units,
            money=debit.money_units,
        )
        return EventResult(
            Outcome.SUCCESS,
            granted=units,
            unit=pricing.unit,
            cost_micros=debit.charged_micros,
            currency=currency,
        )

    def _cdr(
        self,
        req: EventRequest,
        subscriber_id: str,
        service: str,
        zone: str,
        units: int,
        micros: int,
        cause: str,
        *,
        allowance: int = 0,
        money: int = 0,
    ) -> None:
        now = self.clock()
        if self.cdr is not None:
            self.cdr.write(
                {
                    "record_type": "OCS-EVENT",
                    "cdr_id": uuid.uuid4().hex,
                    "node": self.node,
                    "session_id": req.session_id,
                    "subscriber_id": subscriber_id,
                    "rating_group": req.rating_group,
                    "service_id": req.service_id,
                    "service": service,
                    "unit": "events",
                    "zone": zone,
                    "serving_plmn": req.context.serving_plmn,
                    "units_used": units,
                    "allowance_units": allowance,
                    "money_units": money,
                    "charged_micros": micros,
                    "overusage_units": 0,
                    "currency": self.rating.plan.currency,
                    "opened_at": now.isoformat(),
                    "closed_at": now.isoformat(),
                    "duration_s": 0,
                    "updates": 0,
                    "cause": cause,
                }
            )
        self.observer.on_cdr(cause)
