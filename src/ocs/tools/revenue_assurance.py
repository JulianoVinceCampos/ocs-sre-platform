"""`ocs-ra`: revenue assurance. Reconciles what billing will invoice (CDRs) with what was
actually taken from balances (ledger), per (session, rating group).

    cdr_only     money in CDRs with no matching debit  -> customers billed for nothing (critical)
    mismatch     both sides present, amounts differ    -> rating/ledger defect (critical)
    ledger_only  debits with no CDR yet                -> session still open, or CDR lost
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path
from typing import Any


def read_jsonl(directory: str | Path) -> Iterator[dict[str, Any]]:
    for path in sorted(Path(directory).glob("*.jsonl")):
        with open(path, encoding="utf-8") as fh:
            for raw in fh:
                line = raw.strip()
                if line:
                    yield json.loads(line)


def reconcile(cdr_dir: str | Path, ledger_dir: str | Path, sample: int = 20) -> dict[str, Any]:
    billed: dict[tuple[str, int], int] = defaultdict(int)
    debited: dict[tuple[str, int], int] = defaultdict(int)
    cdrs = ledger_rows = 0
    for row in read_jsonl(cdr_dir):
        cdrs += 1
        billed[(row["session_id"], int(row["rating_group"]))] += int(row.get("charged_micros", 0))
    for row in read_jsonl(ledger_dir):
        ledger_rows += 1
        if row.get("bucket_kind") == "MONETARY" and row.get("reason") in ("DEBIT", "REFUND"):
            debited[(row["session_id"], int(row["rating_group"]))] -= int(row["delta"])

    mismatches, cdr_only, ledger_only = [], [], []
    matched = 0
    for key in sorted(set(billed) | set(debited)):
        b, d = billed.get(key), debited.get(key)
        item = {"session_id": key[0], "rating_group": key[1], "cdr_micros": b or 0, "ledger_micros": d or 0}
        if b is not None and d is not None:
            if b == d:
                matched += 1
            else:
                mismatches.append(item)
        elif b is not None:
            if b != 0:
                cdr_only.append(item)
            else:
                matched += 1  # zero-rated or allowance-only usage: nothing to debit in money
        elif d:
            ledger_only.append(item)
    total_b, total_d = sum(billed.values()), sum(debited.values())
    return {
        "cdr_records": cdrs,
        "ledger_entries": ledger_rows,
        "sessions": len(set(billed) | set(debited)),
        "matched": matched,
        "mismatches": mismatches[:sample],
        "mismatch_count": len(mismatches),
        "cdr_only": cdr_only[:sample],
        "cdr_only_count": len(cdr_only),
        "ledger_only": ledger_only[:sample],
        "ledger_only_count": len(ledger_only),
        "cdr_total_micros": total_b,
        "ledger_total_micros": total_d,
        "difference_micros": total_b - total_d,
    }


def render(r: dict[str, Any]) -> str:
    status = "OK" if not r["mismatch_count"] and not r["cdr_only_count"] else "DISCREPANCIES"
    lines = [
        f"revenue assurance: {status}",
        f"  CDRs {r['cdr_records']}, ledger entries {r['ledger_entries']}, "
        f"(session, rating group) pairs {r['sessions']}",
        f"  matched {r['matched']}, mismatched {r['mismatch_count']}, "
        f"billed without debit {r['cdr_only_count']}, debited without CDR {r['ledger_only_count']}",
        f"  billed R$ {r['cdr_total_micros'] / 1e6:,.6f}  debited R$ {r['ledger_total_micros'] / 1e6:,.6f}  "
        f"difference R$ {r['difference_micros'] / 1e6:,.6f}",
    ]
    for item in r["mismatches"] + r["cdr_only"]:
        lines.append(f"  ! {item}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="ocs-ra", description="Reconcile CDRs with the balance ledger")
    p.add_argument("--cdr-dir", default="var/cdr")
    p.add_argument("--ledger-dir", default="var/ledger")
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    result = reconcile(a.cdr_dir, a.ledger_dir)
    print(json.dumps(result, indent=2) if a.json else render(result))
    if result["mismatch_count"] or result["cdr_only_count"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
