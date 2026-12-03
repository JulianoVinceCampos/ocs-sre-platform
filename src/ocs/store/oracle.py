"""Oracle implementation of the BalanceStore port (python-oracledb, thin mode: no Instant Client).

Concurrency model (see docs/architecture/interfaces.md, section 6):

* The account aggregate is guarded by ``subscriber.version``. ``save`` starts with
  ``UPDATE subscriber SET version = version + 1 WHERE subscriber_id = :id AND version = :v``.
  Zero rows means somebody else committed first: roll back and raise ``ConcurrencyError``
  (the ABMF retries with jitter). One row means we now hold the row lock for the rest of the
  transaction, so the bucket/reservation writes that follow cannot interleave with another node.
* Buckets, reservations and ledger rows are written in that same transaction: a crash between
  statements can never leave money reserved without the reservation that explains it.
* ``balance_bucket`` has ``CHECK (0 <= reserved <= amount)``: a bug in the application still
  cannot produce a negative balance in the database.

All timestamps are stored as UTC in ``TIMESTAMP(6)`` columns (naive in the driver, aware here).
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ocs.charging.models import (
    Account,
    Allocation,
    Bucket,
    BucketKind,
    LedgerEntry,
    Reservation,
    Subscriber,
    SubscriberStatus,
    UnitKind,
)
from ocs.store.base import AccountNotFound, ConcurrencyError


def _to_db(ts: datetime | None) -> datetime | None:
    if ts is None:
        return None
    if ts.tzinfo is not None:
        ts = ts.astimezone(UTC).replace(tzinfo=None)
    return ts


def _from_db(ts: datetime | None) -> datetime | None:
    return None if ts is None else ts.replace(tzinfo=UTC)


def _groups_to_db(groups: frozenset[int] | None) -> str | None:
    return None if groups is None else ",".join(str(g) for g in sorted(groups))


def _groups_from_db(value: str | None) -> frozenset[int] | None:
    return None if not value else frozenset(int(x) for x in value.split(",") if x.strip())


class OracleStore:
    name = "oracle"

    def __init__(
        self, dsn: str, user: str, password: str, *, pool_min: int = 2, pool_max: int = 16, pool: Any = None
    ) -> None:
        if pool is None:
            import oracledb  # noqa: PLC0415 - optional dependency: pip install .[oracle]

            pool = oracledb.create_pool(
                user=user,
                password=password,
                dsn=dsn,
                min=pool_min,
                max=pool_max,
                increment=1,
                getmode=oracledb.POOL_GETMODE_TIMEDWAIT,
                wait_timeout=2000,
                ping_interval=30,
            )
        self._pool = pool

    @contextmanager
    def _conn(self) -> Iterator[Any]:
        conn = self._pool.acquire()
        try:
            yield conn
        finally:
            self._pool.release(conn)

    # ----------------------------------------------------------------------------- reads
    def find_subscriber(self, key: str) -> Subscriber | None:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT subscriber_id, imsi, status, tariff_plan FROM subscriber "
                "WHERE subscriber_id = :k OR imsi = :k",
                k=key,
            )
            row = cur.fetchone()
        if row is None:
            return None
        return Subscriber(row[0], row[1], SubscriberStatus(row[2]), row[3])

    def load(self, subscriber_id: str) -> Account:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT subscriber_id, imsi, status, tariff_plan, version FROM subscriber "
                "WHERE subscriber_id = :id",
                id=subscriber_id,
            )
            row = cur.fetchone()
            if row is None:
                raise AccountNotFound(subscriber_id)
            account = Account(
                Subscriber(row[0], row[1], SubscriberStatus(row[2]), row[3]), version=int(row[4])
            )
            cur.execute(
                "SELECT bucket_id, kind, amount, reserved, priority, rating_groups, expires_at "
                "FROM balance_bucket WHERE subscriber_id = :id",
                id=subscriber_id,
            )
            for b in cur.fetchall():
                account.buckets[b[0]] = Bucket(
                    id=b[0],
                    kind=BucketKind(b[1]),
                    amount=int(b[2]),
                    reserved=int(b[3]),
                    priority=int(b[4]),
                    rating_groups=_groups_from_db(b[5]),
                    expires_at=_from_db(b[6]),
                )
            cur.execute(
                "SELECT r.reservation_id, r.session_id, r.rating_group, r.unit, r.granted, r.created_at, "
                "r.expires_at, a.bucket_id, a.units, a.service_units "
                "FROM reservation r LEFT JOIN reservation_alloc a ON a.reservation_id = r.reservation_id "
                "WHERE r.subscriber_id = :id AND r.status = 'ACTIVE' ORDER BY r.reservation_id, a.bucket_id",
                id=subscriber_id,
            )
            for r in cur.fetchall():
                res = account.reservations.get(r[0])
                if res is None:
                    res = Reservation(
                        id=r[0],
                        session_id=r[1],
                        rating_group=int(r[2]),
                        unit=UnitKind(r[3]),
                        granted=int(r[4]),
                        allocations=[],
                        created_at=_from_db(r[5]) or datetime.now(UTC),
                        expires_at=_from_db(r[6]) or datetime.now(UTC),
                    )
                    account.reservations[r[0]] = res
                if r[7] is not None:
                    res.allocations.append(Allocation(r[7], int(r[8]), int(r[9])))
        return account

    def expired_reservations(self, now: datetime, limit: int = 500) -> list[tuple[str, str]]:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT subscriber_id, reservation_id FROM reservation "
                "WHERE status = 'ACTIVE' AND expires_at <= :now ORDER BY expires_at FETCH FIRST :n ROWS ONLY",
                now=_to_db(now),
                n=limit,
            )
            return [(r[0], r[1]) for r in cur.fetchall()]

    def active_reservations(self) -> int:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM reservation WHERE status = 'ACTIVE'")
            return int(cur.fetchone()[0])

    def ping(self) -> bool:
        try:
            with self._conn() as conn, conn.cursor() as cur:
                cur.execute("SELECT 1 FROM dual")
                return cur.fetchone() is not None
        except Exception:
            return False

    # ----------------------------------------------------------------------------- write
    def save(self, account: Account, expected_version: int, ledger: list[LedgerEntry]) -> None:
        with self._conn() as conn:
            try:
                with conn.cursor() as cur:
                    self._save(cur, account, expected_version, ledger)
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
        account.version = expected_version + 1

    def _save(self, cur: Any, account: Account, expected_version: int, ledger: list[LedgerEntry]) -> None:
        sid = account.subscriber.id
        cur.execute(
            "UPDATE subscriber SET version = version + 1, status = :st, "
            "updated_at = SYS_EXTRACT_UTC(SYSTIMESTAMP) WHERE subscriber_id = :id AND version = :v",
            st=account.subscriber.status.value,
            id=sid,
            v=expected_version,
        )
        if cur.rowcount != 1:
            raise ConcurrencyError(f"{sid}: version changed since {expected_version}")

        if account.buckets:
            cur.executemany(
                "MERGE INTO balance_bucket t "
                "USING (SELECT :sid subscriber_id, :bid bucket_id FROM dual) s "
                "ON (t.subscriber_id = s.subscriber_id AND t.bucket_id = s.bucket_id) "
                "WHEN MATCHED THEN UPDATE SET t.amount = :amount, t.reserved = :reserved, "
                "t.priority = :prio, t.expires_at = :exp "
                "WHEN NOT MATCHED THEN INSERT "
                "(subscriber_id, bucket_id, kind, rating_groups, amount, reserved, priority, expires_at) "
                "VALUES (:sid, :bid, :kind, :rgs, :amount, :reserved, :prio, :exp)",
                [
                    {
                        "sid": sid,
                        "bid": b.id,
                        "kind": b.kind.value,
                        "rgs": _groups_to_db(b.rating_groups),
                        "amount": b.amount,
                        "reserved": b.reserved,
                        "prio": b.priority,
                        "exp": _to_db(b.expires_at),
                    }
                    for b in account.buckets.values()
                ],
            )

        # Reservations: diff the ACTIVE rows (locked by the version update above) with the aggregate.
        cur.execute(
            "SELECT reservation_id FROM reservation WHERE subscriber_id = :id AND status = 'ACTIVE'", id=sid
        )
        stored = {r[0] for r in cur.fetchall()}
        current = account.reservations
        gone = stored - current.keys()
        if gone:
            closing_reason = {e.reservation_id: e.reason for e in ledger if e.reservation_id}
            status = {"DEBIT": "COMMITTED", "EXPIRY": "EXPIRED"}
            cur.executemany(
                "UPDATE reservation SET status = :st WHERE reservation_id = :rid AND status = 'ACTIVE'",
                [
                    {"rid": rid, "st": status.get(closing_reason.get(rid, ""), "RELEASED")}
                    for rid in sorted(gone)
                ],
            )
        kept = stored & current.keys()
        if kept:
            cur.executemany(
                "UPDATE reservation SET granted = :g, expires_at = :exp WHERE reservation_id = :rid",
                [
                    {"rid": rid, "g": current[rid].granted, "exp": _to_db(current[rid].expires_at)}
                    for rid in sorted(kept)
                ],
            )
            cur.executemany(
                "DELETE FROM reservation_alloc WHERE reservation_id = :rid",
                [{"rid": r} for r in sorted(kept)],
            )
        new = current.keys() - stored
        if new:
            cur.executemany(
                "INSERT INTO reservation (reservation_id, subscriber_id, session_id, rating_group, "
                "unit, granted, created_at, expires_at, status) "
                "VALUES (:rid, :sid, :sess, :rg, :unit, :g, :c, :exp, 'ACTIVE')",
                [
                    {
                        "rid": r.id,
                        "sid": sid,
                        "sess": r.session_id,
                        "rg": r.rating_group,
                        "unit": r.unit.value,
                        "g": r.granted,
                        "c": _to_db(r.created_at),
                        "exp": _to_db(r.expires_at),
                    }
                    for r in (current[rid] for rid in sorted(new))
                ],
            )
        allocs = [
            {"rid": rid, "bid": a.bucket_id, "sid": sid, "units": a.units, "su": a.service_units}
            for rid in sorted(kept | new)
            for a in current[rid].allocations
        ]
        if allocs:
            cur.executemany(
                "INSERT INTO reservation_alloc "
                "(reservation_id, bucket_id, subscriber_id, units, service_units) "
                "VALUES (:rid, :bid, :sid, :units, :su)",
                allocs,
            )

        if ledger:
            cur.executemany(
                "INSERT INTO ledger (subscriber_id, session_id, reservation_id, bucket_id, rating_group, "
                "delta, service_units, reason, created_at) "
                "VALUES (:sid, :sess, :rid, :bid, :rg, :delta, :su, :reason, :ts)",
                [
                    {
                        "sid": e.subscriber_id,
                        "sess": e.session_id,
                        "rid": e.reservation_id,
                        "bid": e.bucket_id,
                        "rg": e.rating_group,
                        "delta": e.delta,
                        "su": e.service_units,
                        "reason": e.reason,
                        "ts": _to_db(e.ts),
                    }
                    for e in ledger
                ],
            )


# ---------------------------------------------------------------------------------------
# Schema applier (ocs-oracle-schema)
# ---------------------------------------------------------------------------------------
def split_statements(text: str) -> list[str]:
    """Split a script on lines containing only '/', the SQL*Plus terminator.

    The convention (interfaces.md, section 6) is that *every* statement ends with '/', so
    PL/SQL bodies with inner ';' need no special parsing and the same file runs unchanged in
    SQL*Plus, SQLcl and here.
    """
    statements: list[str] = []
    buf: list[str] = []
    for line in text.splitlines():
        if line.strip() == "/":
            stmt = "\n".join(buf).strip()
            if stmt:
                statements.append(stmt)
            buf = []
        else:
            buf.append(line)
    rest = "\n".join(line for line in buf if not line.strip().startswith("--")).strip()
    if rest:
        raise ValueError(f"trailing statement without '/' terminator: {rest[:60]!r}")
    return statements


def apply_schema(conn: Any, directory: str | Path, *, echo: Any = print) -> int:
    count = 0
    for path in sorted(Path(directory).glob("*.sql")):
        for stmt in split_statements(path.read_text(encoding="utf-8")):
            with conn.cursor() as cur:
                cur.execute(stmt)
            count += 1
        conn.commit()
        echo(f"applied {path.name}")
    return count


def schema_main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="ocs-oracle-schema", description="Apply db/oracle/schema/*.sql in order")
    sub = p.add_subparsers(dest="cmd", required=True)
    ap = sub.add_parser("apply")
    ap.add_argument("--dsn", required=True)
    ap.add_argument("--user", required=True)
    ap.add_argument("--password-env", default="OCS_ORACLE_PASSWORD")
    ap.add_argument("--dir", default="db/oracle/schema")
    a = p.parse_args(argv)
    password = os.environ.get(a.password_env)
    if not password:
        sys.exit(f"environment variable {a.password_env} is empty")
    import oracledb  # noqa: PLC0415 - optional dependency: pip install .[oracle]

    with oracledb.connect(user=a.user, password=password, dsn=a.dsn) as conn:
        n = apply_schema(conn, a.dir)
    print(f"{n} statements applied")
