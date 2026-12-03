"""Provisioning helpers: demo subscribers from TOML and synthetic subscribers for load tests."""

from __future__ import annotations

import tomllib
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from ocs.charging.models import (
    MICROS_PER_UNIT,
    Account,
    Bucket,
    BucketKind,
    Subscriber,
    SubscriberStatus,
)
from ocs.store.memory import InMemoryStore

SYNTHETIC_MSISDN_START = 5511991000000
SYNTHETIC_IMSI_START = 1010100000000  # rendered with 15 digits: 001010100000000


def money(value: str | int | float | Decimal) -> int:
    """'50.00' BRL -> 50_000_000 micros, exactly."""
    return int(Decimal(str(value)) * MICROS_PER_UNIT)


def _bucket(doc: dict[str, Any], now: datetime) -> Bucket:
    kind = BucketKind(doc["kind"])
    amount = money(doc["amount"]) if kind is BucketKind.MONETARY else int(doc["amount"])
    expires = None
    if "expires_in_days" in doc:
        expires = now + timedelta(days=float(doc["expires_in_days"]))
    rgs = doc.get("rating_groups")
    return Bucket(
        id=doc["id"],
        kind=kind,
        amount=amount,
        priority=int(doc.get("priority", 100 if kind is BucketKind.MONETARY else 10)),
        rating_groups=frozenset(int(r) for r in rgs) if rgs else None,
        expires_at=expires,
    )


def load_subscribers(path: str | Path, now: datetime) -> list[Account]:
    with open(path, "rb") as fh:
        doc = tomllib.load(fh)
    accounts = []
    for s in doc.get("subscribers", []):
        sub = Subscriber(
            id=str(s["msisdn"]),
            imsi=str(s["imsi"]) if s.get("imsi") else None,
            status=SubscriberStatus(s.get("status", "ACTIVE")),
            tariff_plan=s.get("plan", "PRE-PAGO-LAB"),
        )
        buckets = {b["id"]: _bucket(b, now) for b in s.get("buckets", [])}
        accounts.append(Account(subscriber=sub, buckets={k: v for k, v in buckets.items()}))
    return accounts


def synthetic_account(index: int, now: datetime) -> Account:
    msisdn = str(SYNTHETIC_MSISDN_START + index)
    imsi = f"{SYNTHETIC_IMSI_START + index:015d}"
    return Account(
        subscriber=Subscriber(id=msisdn, imsi=imsi),
        buckets={
            "main": Bucket("main", BucketKind.MONETARY, money("20.00"), priority=100),
            "data-30d": Bucket(
                "data-30d",
                BucketKind.DATA,
                500 * 1024 * 1024,
                priority=10,
                rating_groups=frozenset({100}),
                expires_at=now + timedelta(days=30),
            ),
        },
    )


def provision_memory_store(
    store: InMemoryStore, now: datetime, subscribers_file: str | Path | None, synthetic: int
) -> int:
    count = 0
    if subscribers_file and Path(subscribers_file).exists():
        for account in load_subscribers(subscribers_file, now):
            store.add_account(account)
            count += 1
    for i in range(synthetic):
        store.add_account(synthetic_account(i, now))
        count += 1
    return count
