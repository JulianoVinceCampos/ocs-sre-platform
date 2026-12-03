"""In-memory BalanceStore with the same optimistic-concurrency contract as the Oracle store."""

from __future__ import annotations

import threading
from datetime import datetime

from ocs.charging.models import Account, LedgerEntry, Subscriber
from ocs.store.base import AccountNotFound, ConcurrencyError, LedgerSink


class InMemoryStore:
    name = "memory"

    def __init__(self, ledger_sink: LedgerSink | None = None) -> None:
        self._accounts: dict[str, Account] = {}
        self._by_imsi: dict[str, str] = {}
        self._lock = threading.Lock()
        self._ledger_sink = ledger_sink
        self.ledger: list[LedgerEntry] = []  # kept for tests and the revenue assurance demo
        self.keep_ledger_in_memory = ledger_sink is None

    def add_account(self, account: Account) -> None:
        with self._lock:
            sub = account.subscriber
            self._accounts[sub.id] = account.snapshot()
            if sub.imsi:
                self._by_imsi[sub.imsi] = sub.id

    def find_subscriber(self, key: str) -> Subscriber | None:
        with self._lock:
            sid = key if key in self._accounts else self._by_imsi.get(key)
            if sid is None:
                return None
            sub = self._accounts[sid].subscriber
            return Subscriber(sub.id, sub.imsi, sub.status, sub.tariff_plan)

    def load(self, subscriber_id: str) -> Account:
        with self._lock:
            acct = self._accounts.get(subscriber_id)
            if acct is None:
                raise AccountNotFound(subscriber_id)
            return acct.snapshot()

    def save(self, account: Account, expected_version: int, ledger: list[LedgerEntry]) -> None:
        with self._lock:
            current = self._accounts.get(account.subscriber.id)
            if current is None:
                raise AccountNotFound(account.subscriber.id)
            if current.version != expected_version:
                raise ConcurrencyError(
                    f"{account.subscriber.id}: version {current.version} != {expected_version}"
                )
            for bucket in account.buckets.values():
                if bucket.reserved < 0 or bucket.reserved > bucket.amount or bucket.amount < 0:
                    # Same invariant the Oracle CHECK constraint enforces.
                    raise ValueError(f"bucket {bucket.id} would violate 0 <= reserved <= amount")
            stored = account.snapshot()
            stored.version = expected_version + 1
            self._accounts[account.subscriber.id] = stored
            account.version = stored.version
            if ledger:
                if self.keep_ledger_in_memory:
                    self.ledger.extend(ledger)
                if self._ledger_sink is not None:
                    self._ledger_sink(ledger)

    def expired_reservations(self, now: datetime, limit: int = 500) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        with self._lock:
            for sid, acct in self._accounts.items():
                for rid, res in acct.reservations.items():
                    if res.expires_at <= now:
                        out.append((sid, rid))
                        if len(out) >= limit:
                            return out
        return out

    def active_reservations(self) -> int:
        with self._lock:
            return sum(len(a.reservations) for a in self._accounts.values())

    def subscriber_ids(self) -> list[str]:
        with self._lock:
            return list(self._accounts)

    def ping(self) -> bool:
        return True

    def __len__(self) -> int:
        return len(self._accounts)
