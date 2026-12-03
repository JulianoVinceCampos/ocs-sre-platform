"""Persistence port for the Account Balance Management Function."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    # Type-only: importing ocs.charging here would close the cycle
    # ocs.store -> ocs.charging -> abmf -> ocs.store.base (e.g. `ocs-oracle-schema`).
    from ocs.charging.models import Account, LedgerEntry, Subscriber

LedgerSink = Callable[[list["LedgerEntry"]], None]


class ConcurrencyError(Exception):
    """The account changed since it was loaded (optimistic concurrency); retry the operation."""


class AccountNotFound(KeyError):
    pass


class BalanceStore(Protocol):
    """Aggregate-oriented store: one Account (subscriber + buckets + reservations) per call.

    ``save`` must be atomic and must fail with ``ConcurrencyError`` when the stored version
    differs from ``expected_version``. Ledger entries are persisted in the same transaction.
    """

    name: str

    def find_subscriber(self, key: str) -> Subscriber | None: ...

    def load(self, subscriber_id: str) -> Account: ...

    def save(self, account: Account, expected_version: int, ledger: list[LedgerEntry]) -> None: ...

    def expired_reservations(self, now: datetime, limit: int = 500) -> list[tuple[str, str]]: ...

    def active_reservations(self) -> int: ...

    def ping(self) -> bool: ...
