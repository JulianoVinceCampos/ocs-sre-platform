"""`ocs-oracle-doctor`: Oracle performance triage for the OCS schema.

Runs the read-only queries in ``db/oracle/troubleshooting/`` (the same files a DBA runs by
hand in SQL*Plus/SQLcl) and turns the rows into findings with a probable cause and an action,
written as a Markdown report that can be attached to an incident.

The heuristics encode what matters for an online charging workload: short OLTP transactions,
one hot row per subscriber (``subscriber.version``), commit on every CCR, and a scheduler job
that must keep returning expired reservations to the balance.

``--no-diag-pack`` skips the ASH query (``v$active_session_history`` requires the Diagnostics
Pack license) and falls back to cumulative ``v$system_event`` deltas.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ocs.store.oracle import split_statements

Rows = list[dict[str, Any]]

QUERIES = (
    "top_sql_elapsed",
    "wait_events_ash",
    "blocking_sessions",
    "log_file_sync",
    "hot_segments",
    "tablespace_usage",
    "stale_reservations",
)
DIAG_PACK_ONLY = {"wait_events_ash"}

SYSTEM_EVENT_SQL = (
    "SELECT event, wait_class, total_waits, time_waited_micro FROM v$system_event WHERE wait_class <> 'Idle'"
)

# Wait event -> (probable cause, action). Matched by prefix.
WAIT_PLAYBOOK: dict[str, tuple[str, str]] = {
    "log file sync": (
        "commit latency: every CCR commits, so redo write time is on the request path",
        "check 'log file parallel write' latency (redo on fast storage, separate from datafiles); "
        "confirm the app is not committing more than once per CCR",
    ),
    "enq: TX - row lock contention": (
        "sessions waiting on the same subscriber row (optimistic version update or hot account)",
        "list blockers (blocking_sessions.sql); look for one MSISDN with many parallel sessions or a "
        "transaction left open by a client that hung",
    ),
    "enq: TX - index contention": (
        "right-hand index growth on a sequence/timestamp key (ledger, cdr)",
        "hash-partition the index or use a reverse key / scalable sequence",
    ),
    "enq: TX - allocate ITL entry": (
        "too many concurrent transactions on the same block",
        "raise INITRANS on balance_bucket/reservation and rebuild",
    ),
    "db file sequential read": (
        "single-block reads: index access missing the buffer cache, or slow storage",
        "compare average wait with storage latency; check top SQL buffer gets per execution",
    ),
    "db file scattered read": (
        "multi-block reads: full table scans on an OLTP path",
        "find the SQL in top_sql_elapsed.sql and the missing index (high BUFFER_GETS_PER_EXEC)",
    ),
    "direct path read": (
        "serial direct reads of large segments (full scans bypassing the cache)",
        "a report or batch is scanning hot tables during peak; move it or add an index",
    ),
    "latch: cache buffers chains": (
        "hot block: many sessions reading the same buffer",
        "find the segment in hot_segments.sql; spread the hot rows or reduce logical I/O of the SQL",
    ),
    "buffer busy waits": (
        "concurrent changes to the same block",
        "check hot_segments.sql; consider hash partitioning or higher PCTFREE/INITRANS",
    ),
    "gc ": (
        "RAC cache fusion traffic: the same blocks are modified from several instances",
        "use service-based affinity so a subscriber range is served by one instance",
    ),
    "CPU": (
        "sessions on CPU: inefficient SQL or plain load",
        "tune the top SQL by elapsed/CPU; compare executions with the CCR rate to spot N+1 queries",
    ),
}


@dataclass(frozen=True)
class Finding:
    severity: str  # CRITICAL | WARNING | INFO
    area: str
    title: str
    detail: str
    action: str


def _f(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _playbook(event: str) -> tuple[str, str] | None:
    for prefix, advice in WAIT_PLAYBOOK.items():
        if event.startswith(prefix):
            return advice
    return None


# ---------------------------------------------------------------------------------------
# Heuristics: pure functions over rows, unit-tested without a database
# ---------------------------------------------------------------------------------------
def check_top_sql(rows: Rows, *, slow_ms: float = 20.0, gets_per_exec: float = 10_000) -> list[Finding]:
    out: list[Finding] = []
    plans: dict[str, set[Any]] = {}
    for r in rows:
        plans.setdefault(str(r.get("SQL_ID")), set()).add(r.get("PLAN_HASH_VALUE"))
    for r in rows:
        sql_id, text = r.get("SQL_ID"), str(r.get("SQL_TEXT") or "")[:80]
        ela, gets = _f(r.get("ELAPSED_MS_PER_EXEC")), _f(r.get("BUFFER_GETS_PER_EXEC"))
        rows_per = _f(r.get("ROWS_PER_EXEC"))
        if gets >= gets_per_exec and rows_per < 100:
            out.append(
                Finding(
                    "CRITICAL",
                    "SQL",
                    f"{sql_id}: {gets:,.0f} buffer gets per execution for {rows_per:.0f} rows",
                    text,
                    "likely full scan or wrong index: compare with DBMS_XPLAN.DISPLAY_CURSOR "
                    f"('{sql_id}') and add/fix the index",
                )
            )
        elif ela >= slow_ms:
            out.append(
                Finding(
                    "WARNING",
                    "SQL",
                    f"{sql_id}: {ela:.1f} ms per execution",
                    text,
                    "on the CCR path the whole request budget is 50 ms; check the plan and waits of "
                    "this cursor (v$sql_monitor or ASH filtered by sql_id)",
                )
            )
    for sql_id, hashes in plans.items():
        if len(hashes) > 1:
            out.append(
                Finding(
                    "WARNING",
                    "SQL",
                    f"{sql_id}: {len(hashes)} execution plans in the cursor cache",
                    "plan instability (bind peeking / statistics change)",
                    "compare plans; if the good one is known, fix it with a SQL Plan Baseline",
                )
            )
    return out


def check_waits(rows: Rows) -> list[Finding]:
    """rows: EVENT, WAIT_CLASS, PCT (share of DB time / samples)."""
    out: list[Finding] = []
    for r in sorted(rows, key=lambda x: -_f(x.get("PCT")))[:5]:
        event, pct = str(r.get("EVENT") or "CPU"), _f(r.get("PCT"))
        if pct < 10:
            continue
        advice = _playbook(event)
        severity = "CRITICAL" if pct >= 40 and event != "CPU" else "WARNING"
        cause, action = advice or (
            "no playbook entry for this event",
            "check Oracle documentation for the event",
        )
        out.append(Finding(severity, "Waits", f"{event}: {pct:.1f}% of DB time", cause, action))
    return out


def check_blocking(rows: Rows, *, max_wait_s: float = 5.0) -> list[Finding]:
    out: list[Finding] = []
    roots = [r for r in rows if _f(r.get("LVL")) == 1]
    waiters = [r for r in rows if _f(r.get("LVL")) > 1]
    if not waiters:
        return out
    worst = max(_f(r.get("SECONDS_IN_WAIT")) for r in waiters)
    for root in roots:
        n = sum(1 for w in waiters if str(w.get("BLOCKING_SESSION")) == str(root.get("SID")))
        out.append(
            Finding(
                "CRITICAL" if worst >= max_wait_s else "WARNING",
                "Locks",
                f"SID {root.get('SID')},{root.get('SERIAL')} ({root.get('USERNAME')}) "
                f"blocks {n} session(s), worst wait {worst:.0f} s",
                f"object {root.get('OBJECT_NAME')}, blocker event {root.get('EVENT')}, "
                f"sql_id {root.get('SQL_ID')}",
                "if the blocker is idle in a transaction ('SQL*Net message from client'), "
                "its client hung mid-transaction: kill it "
                "(ALTER SYSTEM KILL SESSION 'sid,serial#' IMMEDIATE) and fix the client",
            )
        )
    return out


def check_log_file_sync(rows: Rows, *, max_ms: float = 5.0) -> list[Finding]:
    out: list[Finding] = []
    by_event = {str(r.get("EVENT")): _f(r.get("AVG_WAIT_MS")) for r in rows}
    sync, write = by_event.get("log file sync"), by_event.get("log file parallel write")
    if sync is not None and sync > max_ms:
        if write is not None and write > max_ms * 0.6:
            cause = f"LGWR write itself is slow ({write:.1f} ms): redo storage latency"
            action = "move redo logs to low-latency storage; check IOPS/throughput limits of the volume"
        else:
            cause = f"LGWR writes fast ({write or 0:.1f} ms) but commits wait: CPU starvation or commit storm"
            action = "check host CPU/run queue and commits per second vs CCR rate"
        out.append(
            Finding("WARNING", "Redo", f"log file sync average {sync:.1f} ms (> {max_ms} ms)", cause, action)
        )
    return out


def check_hot_segments(rows: Rows) -> list[Finding]:
    out: list[Finding] = []
    for r in rows:
        stat, value = str(r.get("STATISTIC_NAME")), _f(r.get("VALUE"))
        if stat in ("row lock waits", "ITL waits", "buffer busy waits") and value > 0:
            out.append(
                Finding(
                    "INFO",
                    "Segments",
                    f"{r.get('OWNER')}.{r.get('OBJECT_NAME')}: {value:,.0f} {stat}",
                    "segment under contention",
                    "raise INITRANS for ITL waits; for row lock waits look for hot subscribers",
                )
            )
    return out[:5]


def check_tablespaces(rows: Rows, *, warn: float = 85.0, crit: float = 92.0) -> list[Finding]:
    out: list[Finding] = []
    for r in rows:
        pct = _f(r.get("USED_PCT"))
        if pct >= warn:
            out.append(
                Finding(
                    "CRITICAL" if pct >= crit else "WARNING",
                    "Space",
                    f"tablespace {r.get('TABLESPACE_NAME')} at {pct:.1f}% "
                    f"({_f(r.get('USED_MB')):,.0f} of {_f(r.get('MAX_MB')):,.0f} MB)",
                    "ledger and cdr grow every day (interval partitions)",
                    "add a datafile or extend autoextend MAXSIZE; drop/archive old partitions "
                    "past the retention period",
                )
            )
    return out


def check_stale_reservations(
    rows: Rows, now: datetime, *, grace: timedelta = timedelta(minutes=5)
) -> list[Finding]:
    out: list[Finding] = []
    for r in rows:
        if str(r.get("STATUS")) != "ACTIVE":
            continue
        oldest = r.get("OLDEST_EXPIRES_AT")
        if isinstance(oldest, datetime):
            oldest = oldest if oldest.tzinfo else oldest.replace(tzinfo=UTC)
            if oldest < now - grace:
                late = now - oldest
                out.append(
                    Finding(
                        "CRITICAL",
                        "ABMF",
                        f"{int(_f(r.get('CNT')))} reservations still ACTIVE, "
                        f"oldest expired {late.total_seconds() / 60:.0f} min ago",
                        "the expiry job is not running: reserved balance is locked away from subscribers",
                        "check USER_SCHEDULER_JOB_RUN_DETAILS for job OCS_HOUSEKEEPING (enabled? failing?), "
                        "then run EXEC abmf_pkg.run_housekeeping once and re-enable the job",
                    )
                )
    return out


def diagnose(results: dict[str, Rows], now: datetime | None = None) -> list[Finding]:
    now = now or datetime.now(UTC)
    findings: list[Finding] = []
    findings += check_top_sql(results.get("top_sql_elapsed", []))
    findings += check_waits(results.get("wait_events_ash", []) or results.get("system_event_delta", []))
    findings += check_blocking(results.get("blocking_sessions", []))
    findings += check_log_file_sync(results.get("log_file_sync", []))
    findings += check_hot_segments(results.get("hot_segments", []))
    findings += check_tablespaces(results.get("tablespace_usage", []))
    findings += check_stale_reservations(results.get("stale_reservations", []), now)
    order = {"CRITICAL": 0, "WARNING": 1, "INFO": 2}
    return sorted(findings, key=lambda f: order[f.severity])


# ---------------------------------------------------------------------------------------
# Collection
# ---------------------------------------------------------------------------------------
def run_query(conn: Any, sql: str) -> Rows:
    with conn.cursor() as cur:
        cur.execute(sql)
        names = [d[0].upper() for d in cur.description]
        return [dict(zip(names, row, strict=True)) for row in cur.fetchall()]


def system_event_delta(conn: Any, seconds: float, sleep: Any = time.sleep) -> Rows:
    """Diagnostics-Pack-free alternative to ASH: two snapshots of v$system_event."""
    first = {r["EVENT"]: r for r in run_query(conn, SYSTEM_EVENT_SQL)}
    sleep(seconds)
    second = run_query(conn, SYSTEM_EVENT_SQL)
    deltas = []
    for r in second:
        before = first.get(r["EVENT"], {"TIME_WAITED_MICRO": 0})
        waited = _f(r["TIME_WAITED_MICRO"]) - _f(before["TIME_WAITED_MICRO"])
        if waited > 0:
            deltas.append({"EVENT": r["EVENT"], "WAIT_CLASS": r["WAIT_CLASS"], "WAITED": waited})
    total = sum(d["WAITED"] for d in deltas) or 1.0
    return [{**d, "PCT": 100 * d["WAITED"] / total} for d in deltas]


def collect(
    conn: Any,
    directory: str | Path,
    *,
    diag_pack: bool = True,
    sample_seconds: float = 10.0,
    sleep: Any = time.sleep,
) -> tuple[dict[str, Rows], dict[str, str]]:
    results: dict[str, Rows] = {}
    errors: dict[str, str] = {}
    for name in QUERIES:
        if name in DIAG_PACK_ONLY and not diag_pack:
            continue
        path = Path(directory) / f"{name}.sql"
        try:
            statements = split_statements(path.read_text(encoding="utf-8"))
            results[name] = run_query(conn, statements[0])
        except Exception as exc:
            errors[name] = f"{type(exc).__name__}: {exc}"
    if not diag_pack:
        try:
            results["system_event_delta"] = system_event_delta(conn, sample_seconds, sleep)
        except Exception as exc:
            errors["system_event_delta"] = f"{type(exc).__name__}: {exc}"
    return results, errors


def _table(rows: Rows, limit: int = 10) -> list[str]:
    if not rows:
        return ["_(sem linhas)_", ""]
    cols = list(rows[0])
    lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for r in rows[:limit]:
        cells = [str(r[c])[:60].replace("|", "\\|").replace("\n", " ") for c in cols]
        lines.append("| " + " | ".join(cells) + " |")
    return [*lines, ""]


def render_markdown(
    results: dict[str, Rows], errors: dict[str, str], findings: list[Finding], now: datetime
) -> str:
    icon = {"CRITICAL": "🔴", "WARNING": "🟠", "INFO": "🔵"}
    out = [f"# Oracle doctor - {now:%Y-%m-%d %H:%M} UTC", ""]
    out += ["## Achados", ""]
    if not findings:
        out += ["Nenhum achado acima dos limiares.", ""]
    for f in findings:
        out += [
            f"- {icon[f.severity]} **{f.severity}** [{f.area}] {f.title}",
            f"  - causa provável: {f.detail}",
            f"  - ação: {f.action}",
        ]
    out.append("")
    for name, rows in results.items():
        out += [f"## {name}", "", *_table(rows)]
    if errors:
        out += ["## Consultas que falharam", ""] + [f"- `{k}`: {v}" for k, v in errors.items()] + [""]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(
        prog="ocs-oracle-doctor", description="Oracle performance triage for the OCS schema"
    )
    p.add_argument("--dsn", required=True)
    p.add_argument("--user", required=True)
    p.add_argument("--password-env", default="OCS_ORACLE_PASSWORD")
    p.add_argument("--dir", default="db/oracle/troubleshooting")
    p.add_argument(
        "--no-diag-pack", action="store_true", help="do not query ASH (no Diagnostics Pack license)"
    )
    p.add_argument("--sample-seconds", type=float, default=10.0)
    p.add_argument("--out", help="write the Markdown report to this file")
    a = p.parse_args(argv)
    password = os.environ.get(a.password_env)
    if not password:
        sys.exit(f"environment variable {a.password_env} is empty")
    import oracledb  # noqa: PLC0415 - optional dependency: pip install .[oracle]

    now = datetime.now(UTC)
    with oracledb.connect(user=a.user, password=password, dsn=a.dsn) as conn:
        results, errors = collect(conn, a.dir, diag_pack=not a.no_diag_pack, sample_seconds=a.sample_seconds)
    findings = diagnose(results, now)
    report = render_markdown(results, errors, findings, now)
    if a.out:
        Path(a.out).write_text(report, encoding="utf-8")
        print(f"report written to {a.out}")
    else:
        print(report)
    raise SystemExit(2 if any(f.severity == "CRITICAL" for f in findings) else 0)


if __name__ == "__main__":
    main()
