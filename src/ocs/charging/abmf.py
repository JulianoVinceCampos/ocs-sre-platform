"""Account Balance Management Function (ABMF).

Two-phase money movement, the core safety property of an OCS:

    reserve(units)  -> moves availability into `reserved` (nothing is debited yet)
    commit(used)    -> releases the reservation and debits exactly what was used
    release()       -> releases without debit (session ended early, PCEF crashed, ...)
    expire(now)     -> releases reservations whose Validity-Time passed with no report

Consumption order inside an account: allowance buckets of the right kind that apply to
the rating group (priority, then soonest expiry: "use it or lose it"), then money.

Every operation is a read-modify-write of the Account aggregate with optimistic
concurrency: load (with version) -> mutate a copy -> save(expected_version). A conflict
retries from a fresh load, so concurrent CCRs of the same subscriber (two PDN sessions,
a call and an SMS) never double-spend.
"""

from __future__ import annotations

import logging
import random
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TypeVar

from ocs.charging.models import (
    ALLOWANCE_FOR_UNIT,
    Account,
    Allocation,
    Bucket,
    BucketKind,
    Clock,
    LedgerEntry,
    Outcome,
    Reservation,
    SubscriberStatus,
    utc_now,
)
from ocs.charging.rating import Pricing
from ocs.store.base import BalanceStore, ConcurrencyError

log = logging.getLogger("ocs.abmf")
R = TypeVar("R")

_FAR_FUTURE = datetime.max.replace(tzinfo=None)


@dataclass(slots=True)
class ReserveResult:
    outcome: Outcome
    reservation: Reservation | None = None
    granted: int = 0
    final_unit: bool = False


@dataclass(slots=True)
class DebitResult:
    units_covered: int = 0
    allowance_units: int = 0
    money_units: int = 0
    charged_micros: int = 0
    overusage: int = 0
    ledger: list[LedgerEntry] = field(default_factory=list)


@dataclass(slots=True)
class _Plan:
    allocations: list[Allocation]
    allowance_units: int
    money_units: int
    money_micros: int

    @property
    def units(self) -> int:
        return self.allowance_units + self.money_units


class Abmf:
    def __init__(self, store: BalanceStore, clock: Clock = utc_now, max_retries: int = 10) -> None:
        self.store = store
        self.clock = clock
        self.max_retries = max_retries
        self.conflicts = 0

    # ------------------------------------------------------------------------- core loop
    def _mutate(self, subscriber_id: str, fn: Callable[[Account], tuple[R, list[LedgerEntry]]]) -> R:
        for attempt in range(self.max_retries):
            account = self.store.load(subscriber_id)
            expected = account.version
            result, ledger = fn(account)
            try:
                self.store.save(account, expected, ledger)
                return result
            except ConcurrencyError:
                self.conflicts += 1
                # Full jitter backoff keeps hot accounts (shared wallets) from livelocking.
                time.sleep(random.uniform(0, min(0.05, 0.001 * 2**attempt)))
        raise ConcurrencyError(f"{subscriber_id}: gave up after {self.max_retries} conflicting attempts")

    # ------------------------------------------------------------------------- planning
    def _plan(
        self,
        account: Account,
        pricing: Pricing,
        units: int,
        now: datetime,
        *,
        cumulative_money_units: int,
    ) -> _Plan:
        """Decide which buckets cover `units`. Pure function of the account snapshot."""
        allowance_kind = ALLOWANCE_FOR_UNIT[pricing.unit]
        allowances = sorted(
            (
                b
                for b in account.buckets.values()
                if b.kind is allowance_kind
                and b.applies_to(pricing.rating_group)
                and b.is_valid(now)
                and b.available > 0
            ),
            key=lambda b: (b.priority, (b.expires_at.replace(tzinfo=None) if b.expires_at else _FAR_FUTURE)),
        )
        allocations: list[Allocation] = []
        remaining = units
        allowance_units = 0
        for bucket in allowances:
            if remaining == 0:
                break
            take = min(bucket.available, remaining)
            allocations.append(Allocation(bucket.id, take, take))
            allowance_units += take
            remaining -= take

        money_units = 0
        money_micros = 0
        if remaining > 0:
            if pricing.zero_rated:
                money_units = remaining
            else:
                wallets = sorted(
                    (
                        b
                        for b in account.buckets.values()
                        if b.kind is BucketKind.MONETARY
                        and b.applies_to(pricing.rating_group)
                        and b.is_valid(now)
                    ),
                    key=lambda b: b.priority,
                )
                budget = sum(max(b.available, 0) for b in wallets)
                money_units = pricing.max_units_for(budget, remaining, cumulative_money_units)
                money_micros = pricing.incremental_cost(cumulative_money_units, money_units)
                left = money_micros
                for wallet in wallets:
                    if left == 0:
                        break
                    take = min(wallet.available, left)
                    if take > 0:
                        allocations.append(
                            Allocation(wallet.id, take, money_units if left == money_micros else 0)
                        )
                        left -= take
        return _Plan(allocations, allowance_units, money_units, money_micros)

    def _unreserve(self, account: Account, reservation: Reservation) -> None:
        for alloc in reservation.allocations:
            bucket = account.buckets.get(alloc.bucket_id)
            if bucket is not None:
                bucket.reserved = max(0, bucket.reserved - alloc.units)

    def _debit(
        self,
        account: Account,
        pricing: Pricing,
        used: int,
        now: datetime,
        *,
        session_id: str,
        reservation_id: str | None,
        cumulative_money_units: int,
        partial_ok: bool,
    ) -> DebitResult:
        plan = self._plan(account, pricing, used, now, cumulative_money_units=cumulative_money_units)
        result = DebitResult(
            units_covered=plan.units,
            allowance_units=plan.allowance_units,
            money_units=plan.money_units,
            charged_micros=plan.money_micros,
            overusage=max(0, used - plan.units),
        )
        if plan.units < used and not partial_ok:
            return DebitResult(overusage=used)
        for alloc in plan.allocations:
            bucket = account.buckets[alloc.bucket_id]
            bucket.amount -= alloc.units
            result.ledger.append(
                LedgerEntry(
                    ts=now,
                    subscriber_id=account.subscriber.id,
                    session_id=session_id,
                    reservation_id=reservation_id,
                    bucket_id=bucket.id,
                    bucket_kind=bucket.kind,
                    rating_group=pricing.rating_group,
                    delta=-alloc.units,
                    service_units=alloc.service_units,
                    reason="DEBIT",
                )
            )
        return result

    # ------------------------------------------------------------------------- operations
    def reserve(
        self,
        subscriber_id: str,
        session_id: str,
        pricing: Pricing,
        requested: int,
        ttl_seconds: int,
        *,
        cumulative_money_units: int = 0,
    ) -> ReserveResult:
        def op(account: Account) -> tuple[ReserveResult, list[LedgerEntry]]:
            now = self.clock()
            plan = self._plan(account, pricing, requested, now, cumulative_money_units=cumulative_money_units)
            if plan.units == 0:
                return ReserveResult(Outcome.CREDIT_LIMIT_REACHED), []
            for alloc in plan.allocations:
                account.buckets[alloc.bucket_id].reserved += alloc.units
            reservation = Reservation(
                id=uuid.uuid4().hex,
                session_id=session_id,
                rating_group=pricing.rating_group,
                unit=pricing.unit,
                granted=plan.units,
                allocations=plan.allocations,
                created_at=now,
                expires_at=now + timedelta(seconds=ttl_seconds),
            )
            account.reservations[reservation.id] = reservation
            return ReserveResult(Outcome.SUCCESS, reservation, plan.units, plan.units < requested), []

        return self._mutate(subscriber_id, op)

    def commit(
        self,
        subscriber_id: str,
        reservation_id: str | None,
        used: int,
        pricing: Pricing,
        session_id: str,
        *,
        cumulative_money_units: int = 0,
    ) -> DebitResult:
        """Debit `used` units and release whatever is left of the reservation.

        If the reservation already expired (late CCR-U/T), usage is still charged from the
        available balance: revenue is protected, and what cannot be covered is reported as
        overusage (revenue leakage metric) instead of silently disappearing.
        """

        def op(account: Account) -> tuple[DebitResult, list[LedgerEntry]]:
            now = self.clock()
            reservation = account.reservations.pop(reservation_id, None) if reservation_id else None
            if reservation is not None:
                self._unreserve(account, reservation)
            if used <= 0:
                return DebitResult(), []
            debit = self._debit(
                account,
                pricing,
                used,
                now,
                session_id=session_id,
                reservation_id=reservation_id,
                cumulative_money_units=cumulative_money_units,
                partial_ok=True,
            )
            return debit, debit.ledger

        return self._mutate(subscriber_id, op)

    def release(self, subscriber_id: str, reservation_id: str) -> bool:
        def op(account: Account) -> tuple[bool, list[LedgerEntry]]:
            reservation = account.reservations.pop(reservation_id, None)
            if reservation is None:
                return False, []
            self._unreserve(account, reservation)
            return True, []

        return self._mutate(subscriber_id, op)

    def direct_debit(self, subscriber_id: str, session_id: str, pricing: Pricing, units: int) -> DebitResult:
        """Immediate Event Charging: all or nothing (an SMS is either paid or not sent)."""

        def op(account: Account) -> tuple[DebitResult, list[LedgerEntry]]:
            debit = self._debit(
                account,
                pricing,
                units,
                self.clock(),
                session_id=session_id,
                reservation_id=None,
                cumulative_money_units=0,
                partial_ok=False,
            )
            return debit, debit.ledger

        return self._mutate(subscriber_id, op)

    def can_afford(self, subscriber_id: str, pricing: Pricing, units: int) -> bool:
        account = self.store.load(subscriber_id)
        plan = self._plan(account, pricing, units, self.clock(), cumulative_money_units=0)
        return plan.units >= units

    def refund(self, subscriber_id: str, session_id: str, rating_group: int, micros: int) -> int:
        def op(account: Account) -> tuple[int, list[LedgerEntry]]:
            wallets = sorted(
                (b for b in account.buckets.values() if b.kind is BucketKind.MONETARY),
                key=lambda b: b.priority,
            )
            if not wallets or micros <= 0:
                return 0, []
            main = wallets[-1]  # lowest-precedence wallet is the main balance
            main.amount += micros
            entry = LedgerEntry(
                ts=self.clock(),
                subscriber_id=account.subscriber.id,
                session_id=session_id,
                reservation_id=None,
                bucket_id=main.id,
                bucket_kind=main.kind,
                rating_group=rating_group,
                delta=micros,
                service_units=0,
                reason="REFUND",
            )
            return micros, [entry]

        return self._mutate(subscriber_id, op)

    def topup(self, subscriber_id: str, micros: int, reference: str = "topup") -> int:
        """Recharge (voucher, PIX, card): credit the main wallet. Returns the new main balance."""
        if micros <= 0:
            raise ValueError("top-up amount must be positive")

        def op(account: Account) -> tuple[int, list[LedgerEntry]]:
            wallets = sorted(
                (b for b in account.buckets.values() if b.kind is BucketKind.MONETARY),
                key=lambda b: b.priority,
            )
            if wallets:
                main = wallets[-1]
            else:
                main = account.buckets["main"] = Bucket("main", BucketKind.MONETARY, 0)
            main.amount += micros
            entry = LedgerEntry(
                ts=self.clock(),
                subscriber_id=account.subscriber.id,
                session_id=reference,
                reservation_id=None,
                bucket_id=main.id,
                bucket_kind=main.kind,
                rating_group=-1,
                delta=micros,
                service_units=0,
                reason="TOPUP",
            )
            return main.amount, [entry]

        return self._mutate(subscriber_id, op)

    def set_status(self, subscriber_id: str, status: SubscriberStatus) -> None:
        def op(account: Account) -> tuple[None, list[LedgerEntry]]:
            account.subscriber.status = status
            return None, []

        self._mutate(subscriber_id, op)

    def expire(self, now: datetime | None = None, limit: int = 500) -> list[Reservation]:
        """Release reservations past their expiry (the PCEF never reported, or a node died)."""
        now = now or self.clock()
        expired: list[Reservation] = []
        for subscriber_id, reservation_id in self.store.expired_reservations(now, limit):

            def op(
                account: Account, rid: str = reservation_id
            ) -> tuple[Reservation | None, list[LedgerEntry]]:
                res = account.reservations.get(rid)
                if res is None or res.expires_at > now:
                    return None, []
                del account.reservations[rid]
                self._unreserve(account, res)
                entries = [
                    LedgerEntry(
                        ts=now,
                        subscriber_id=account.subscriber.id,
                        session_id=res.session_id,
                        reservation_id=res.id,
                        bucket_id=a.bucket_id,
                        bucket_kind=account.buckets[a.bucket_id].kind,
                        rating_group=res.rating_group,
                        delta=0,
                        service_units=a.service_units,
                        reason="EXPIRY",
                    )
                    for a in res.allocations
                    if a.bucket_id in account.buckets
                ]
                return res, entries

            res = self._mutate(subscriber_id, op)
            if res is not None:
                expired.append(res)
        if expired:
            log.info(
                "reservations expired",
                extra={"ctx": {"event": "reservation.expired", "count": len(expired)}},
            )
        return expired
