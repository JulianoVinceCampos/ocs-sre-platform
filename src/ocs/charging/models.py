"""Domain model of the charging core. Protocol-agnostic: Gy (Diameter) and Nchf (5G HTTP)
adapters translate to and from these types, so business rules exist exactly once."""

from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum

Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


MICROS_PER_UNIT = 1_000_000  # money is integer micro-units of the plan currency (no floats, ever)


class UnitKind(StrEnum):
    BYTES = "bytes"
    SECONDS = "seconds"
    EVENTS = "events"


class BucketKind(StrEnum):
    MONETARY = "MONETARY"
    DATA = "DATA"
    VOICE = "VOICE"
    SMS = "SMS"


ALLOWANCE_FOR_UNIT = {
    UnitKind.BYTES: BucketKind.DATA,
    UnitKind.SECONDS: BucketKind.VOICE,
    UnitKind.EVENTS: BucketKind.SMS,
}


class SubscriberStatus(StrEnum):
    ACTIVE = "ACTIVE"
    SUSPENDED = "SUSPENDED"
    TERMINATED = "TERMINATED"


class Outcome(StrEnum):
    SUCCESS = "SUCCESS"
    CREDIT_LIMIT_REACHED = "CREDIT_LIMIT_REACHED"
    END_USER_SERVICE_DENIED = "END_USER_SERVICE_DENIED"
    USER_UNKNOWN = "USER_UNKNOWN"
    RATING_FAILED = "RATING_FAILED"
    UNKNOWN_SESSION = "UNKNOWN_SESSION"
    OUT_OF_SEQUENCE = "OUT_OF_SEQUENCE"
    INVALID_REQUEST = "INVALID_REQUEST"


class RequestType(StrEnum):
    INITIAL = "INITIAL"
    UPDATE = "UPDATE"
    TERMINATION = "TERMINATION"
    EVENT = "EVENT"


class EventAction(StrEnum):
    DIRECT_DEBITING = "DIRECT_DEBITING"
    REFUND_ACCOUNT = "REFUND_ACCOUNT"
    CHECK_BALANCE = "CHECK_BALANCE"
    PRICE_ENQUIRY = "PRICE_ENQUIRY"


# ---------------------------------------------------------------------------------------
# Account aggregate (ABMF)
# ---------------------------------------------------------------------------------------
@dataclass(slots=True)
class Bucket:
    id: str
    kind: BucketKind
    amount: int  # micros for MONETARY, else bytes / seconds / events
    reserved: int = 0
    priority: int = 100  # lower is consumed first
    rating_groups: frozenset[int] | None = None  # None = applies to every rating group
    expires_at: datetime | None = None

    @property
    def available(self) -> int:
        return self.amount - self.reserved

    def is_valid(self, now: datetime) -> bool:
        return self.expires_at is None or self.expires_at > now

    def applies_to(self, rating_group: int) -> bool:
        return self.rating_groups is None or rating_group in self.rating_groups


@dataclass(slots=True)
class Allocation:
    bucket_id: str
    units: int  # in the bucket's unit (micros for MONETARY)
    service_units: int  # service units (bytes/seconds/events) this allocation covers


@dataclass(slots=True)
class Reservation:
    id: str
    session_id: str
    rating_group: int
    unit: UnitKind
    granted: int
    allocations: list[Allocation]
    created_at: datetime
    expires_at: datetime


@dataclass(slots=True)
class Subscriber:
    id: str  # MSISDN (E.164 without '+')
    imsi: str | None
    status: SubscriberStatus = SubscriberStatus.ACTIVE
    tariff_plan: str = "PRE-PAGO-LAB"


@dataclass(slots=True)
class Account:
    subscriber: Subscriber
    buckets: dict[str, Bucket] = field(default_factory=dict)
    reservations: dict[str, Reservation] = field(default_factory=dict)
    version: int = 0

    def snapshot(self) -> Account:
        return copy.deepcopy(self)

    def money_available(self, now: datetime) -> int:
        return sum(
            b.available for b in self.buckets.values() if b.kind is BucketKind.MONETARY and b.is_valid(now)
        )


@dataclass(frozen=True, slots=True)
class LedgerEntry:
    """One balance movement. The ledger is append-only; revenue assurance reconciles it with CDRs."""

    ts: datetime
    subscriber_id: str
    session_id: str
    reservation_id: str | None
    bucket_id: str
    bucket_kind: BucketKind
    rating_group: int
    delta: int  # negative = debit, in the bucket's unit
    service_units: int
    reason: str  # DEBIT | REFUND | TOPUP | EXPIRY

    def to_dict(self) -> dict[str, object]:
        return {
            "ts": self.ts.isoformat(),
            "subscriber_id": self.subscriber_id,
            "session_id": self.session_id,
            "reservation_id": self.reservation_id,
            "bucket_id": self.bucket_id,
            "bucket_kind": self.bucket_kind.value,
            "rating_group": self.rating_group,
            "delta": self.delta,
            "service_units": self.service_units,
            "reason": self.reason,
        }


# ---------------------------------------------------------------------------------------
# Requests and answers (SBCF / EBCF)
# ---------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class RatingContext:
    timestamp: datetime
    serving_plmn: str | None = None  # MCC+MNC of the serving network (roaming zone)
    service_context: str | None = None


@dataclass(slots=True)
class UnitRequest:
    rating_group: int
    service_id: int | None = None
    request_units: bool = True  # Requested-Service-Unit present (possibly empty = "OCS decides")
    requested: int | None = None
    used: int = 0
    reporting_reason: str | None = None


@dataclass(slots=True)
class ChargingRequest:
    session_id: str
    subscriber_key: str  # MSISDN or IMSI
    request_type: RequestType
    request_number: int
    units: list[UnitRequest]
    context: RatingContext
    termination_cause: str | None = None


@dataclass(slots=True)
class UnitResult:
    rating_group: int
    service_id: int | None
    outcome: Outcome
    unit: UnitKind | None = None
    granted: int = 0
    validity_time: int | None = None
    final_unit: bool = False
    tariff_time_change: datetime | None = None
    quota_threshold: int | None = None


@dataclass(slots=True)
class ChargingResult:
    outcome: Outcome
    units: list[UnitResult] = field(default_factory=list)
    error_message: str | None = None
    duplicate: bool = False


@dataclass(slots=True)
class EventRequest:
    session_id: str
    subscriber_key: str
    action: EventAction
    rating_group: int
    context: RatingContext
    request_number: int = 0
    service_id: int | None = None
    units: int | None = None


@dataclass(slots=True)
class EventResult:
    outcome: Outcome
    granted: int = 0
    unit: UnitKind | None = None
    cost_micros: int = 0
    currency: str = "BRL"
    enough_credit: bool | None = None
    error_message: str | None = None
    duplicate: bool = False


class ChargingObserver:
    """Hook for metrics and logs; the domain stays free of any monitoring library."""

    def on_outcome(self, outcome: str) -> None: ...

    def on_charge(self, service: str, zone: str, micros: int, units: int, unit: UnitKind) -> None: ...

    def on_overusage(self, service: str, units: int) -> None: ...

    def on_cdr(self, cause: str) -> None: ...

    def on_duplicate(self) -> None: ...

    def on_expired(self, count: int) -> None: ...
