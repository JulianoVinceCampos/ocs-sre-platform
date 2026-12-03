"""OnlineChargingSystem: composition root of the charging core (RF + ABMF + SBCF + EBCF)."""

from __future__ import annotations

from pathlib import Path

from ocs.charging.abmf import Abmf
from ocs.charging.cdr import CdrWriter
from ocs.charging.ebcf import EventCharging
from ocs.charging.models import (
    ChargingObserver,
    ChargingRequest,
    ChargingResult,
    Clock,
    EventRequest,
    EventResult,
    utc_now,
)
from ocs.charging.rating import RatingEngine, TariffPlan
from ocs.charging.sbcf import SessionCharging
from ocs.store.base import BalanceStore


class OnlineChargingSystem:
    def __init__(
        self,
        plan: TariffPlan,
        store: BalanceStore,
        *,
        node: str,
        data_dir: str | Path | None = None,
        clock: Clock = utc_now,
        validity_time: int = 600,
        observer: ChargingObserver | None = None,
    ) -> None:
        self.plan = plan
        self.store = store
        self.node = node
        self.clock = clock
        self.observer = observer or ChargingObserver()
        self.cdr = CdrWriter(Path(data_dir) / "cdr", node, clock) if data_dir is not None else None
        self.rating = RatingEngine(plan)
        self.abmf = Abmf(store, clock)
        self.sessions = SessionCharging(
            self.abmf,
            self.rating,
            store,
            self.cdr,
            node=node,
            clock=clock,
            validity_time=validity_time,
            observer=self.observer,
        )
        self.events = EventCharging(
            self.abmf, self.rating, store, self.cdr, node=node, clock=clock, observer=self.observer
        )

    def charge_session(self, request: ChargingRequest) -> ChargingResult:
        return self.sessions.handle(request)

    def charge_event(self, request: EventRequest) -> EventResult:
        return self.events.handle(request)

    def housekeeping(self) -> tuple[int, int]:
        return self.sessions.sweep()

    @property
    def active_sessions(self) -> int:
        return self.sessions.active_sessions

    def active_reservations(self) -> int:
        return self.store.active_reservations()

    def close(self) -> None:
        if self.cdr is not None:
            self.cdr.close()
