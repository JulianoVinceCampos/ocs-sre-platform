"""`ocs-vendor-sla`: monthly SLA settlement for a support/platform contract.

Turns the incident log into what a vendor-management review needs: measured availability,
response and restore times per severity against the contract, the service credits owed
(in money, with the contractual cap applied) and the items to raise in the monthly review.

    ocs-vendor-sla --contract contract.toml --incidents incidents.csv --period 2026-11 [--out FILE.md]

Rules implemented (common in telecom support contracts, see docs/sre/vendor-governance.md):

* Downtime counts only incidents with service impact that are attributable to the vendor and
  are not inside an announced maintenance window; overlapping incidents are merged so the same
  minute is never counted twice.
* Availability credit is the tier for the measured availability (highest breached tier wins).
* Each response or restore breach adds a per-severity credit; the total is capped.
"""

from __future__ import annotations

import argparse
import calendar
import csv
import json
import tomllib
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class SeverityTerms:
    response_minutes: float
    restore_hours: float
    response_credit_pct: float = 0.0
    restore_credit_pct: float = 0.0


@dataclass
class Contract:
    vendor: str
    contract_id: str
    service: str
    monthly_fee: float
    currency: str
    availability_target: float
    availability_tiers: list[tuple[float, float]]  # (below this availability %, credit %)
    credit_cap_pct: float
    severities: dict[str, SeverityTerms] = field(default_factory=dict)

    @classmethod
    def load(cls, path: str | Path) -> Contract:
        with open(path, "rb") as fh:
            raw = tomllib.load(fh)
        tiers = sorted(
            ((float(t["below"]), float(t["credit_pct"])) for t in raw["availability"]["tiers"]),
            key=lambda t: t[0],
        )
        return cls(
            vendor=raw["vendor"],
            contract_id=raw["contract_id"],
            service=raw["service"],
            monthly_fee=float(raw["monthly_fee"]),
            currency=raw.get("currency", "BRL"),
            availability_target=float(raw["availability"]["target"]),
            availability_tiers=tiers,
            credit_cap_pct=float(raw.get("credit_cap_pct", 100)),
            severities={k: SeverityTerms(**v) for k, v in raw["severity"].items()},
        )


@dataclass
class Incident:
    id: str
    severity: str
    opened_at: datetime
    responded_at: datetime | None
    restored_at: datetime | None
    service_impact: bool
    attributable: str  # vendor | customer | third_party
    maintenance: bool
    summary: str

    @classmethod
    def from_row(cls, row: dict[str, str]) -> Incident:
        def ts(v: str) -> datetime | None:
            if not v.strip():
                return None
            parsed = datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)

        opened = ts(row["opened_at"])
        if opened is None:
            raise ValueError(f"incident {row.get('id')}: opened_at is required")
        return cls(
            id=row["id"],
            severity=row["severity"].upper(),
            opened_at=opened,
            responded_at=ts(row["responded_at"]),
            restored_at=ts(row["restored_at"]),
            service_impact=row["service_impact"].strip().lower() in ("1", "true", "yes"),
            attributable=row["attributable"].strip().lower(),
            maintenance=row["maintenance"].strip().lower() in ("1", "true", "yes"),
            summary=row.get("summary", ""),
        )


def load_incidents(path: str | Path) -> list[Incident]:
    with open(path, newline="", encoding="utf-8") as fh:
        return [Incident.from_row(r) for r in csv.DictReader(fh)]


def month_bounds(period: str) -> tuple[datetime, datetime]:
    year, month = (int(x) for x in period.split("-"))
    start = datetime(year, month, 1, tzinfo=UTC)
    return start, start + timedelta(days=calendar.monthrange(year, month)[1])


def merge_intervals(intervals: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    merged: list[tuple[datetime, datetime]] = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def settle(
    contract: Contract, incidents: list[Incident], period: str, now: datetime | None = None
) -> dict[str, Any]:
    start, end = month_bounds(period)
    now = now or datetime.now(UTC)
    in_period = [
        i for i in incidents if start <= i.opened_at < end or (i.restored_at or now) > start > i.opened_at
    ]

    outage: list[tuple[datetime, datetime]] = []
    for i in in_period:
        if i.service_impact and i.attributable == "vendor" and not i.maintenance:
            s, e = max(i.opened_at, start), min(i.restored_at or min(now, end), end)
            if e > s:
                outage.append((s, e))
    downtime_min = sum((e - s).total_seconds() for s, e in merge_intervals(outage)) / 60
    period_min = (end - start).total_seconds() / 60
    availability = 100 * (1 - downtime_min / period_min)

    availability_credit = 0.0
    for below, pct in contract.availability_tiers:
        if availability < below:
            availability_credit = max(availability_credit, pct)

    rows, breach_credit = [], 0.0
    per_sev: dict[str, dict[str, list[float]]] = {}
    for i in sorted(in_period, key=lambda x: x.opened_at):
        terms = contract.severities.get(i.severity)
        resp = (i.responded_at - i.opened_at).total_seconds() / 60 if i.responded_at else None
        rest = (i.restored_at - i.opened_at).total_seconds() / 3600 if i.restored_at else None
        resp_breach = rest_breach = False
        credit = 0.0
        if terms and i.attributable == "vendor" and not i.maintenance:
            resp_breach = resp is None or resp > terms.response_minutes
            open_hours = rest if rest is not None else (min(now, end) - i.opened_at).total_seconds() / 3600
            rest_breach = open_hours > terms.restore_hours
            credit = (terms.response_credit_pct if resp_breach else 0) + (
                terms.restore_credit_pct if rest_breach else 0
            )
            breach_credit += credit
        stats = per_sev.setdefault(i.severity, {"response": [], "restore": []})
        if resp is not None:
            stats["response"].append(resp)
        if rest is not None:
            stats["restore"].append(rest)
        rows.append(
            {
                "id": i.id,
                "severity": i.severity,
                "opened_at": i.opened_at.isoformat(),
                "summary": i.summary,
                "attributable": i.attributable,
                "maintenance": i.maintenance,
                "service_impact": i.service_impact,
                "response_min": None if resp is None else round(resp, 1),
                "restore_h": None if rest is None else round(rest, 2),
                "response_breach": resp_breach,
                "restore_breach": rest_breach,
                "credit_pct": credit,
                "open": i.restored_at is None,
            }
        )

    total_pct = min(contract.credit_cap_pct, availability_credit + breach_credit)
    severity_stats = {
        sev: {
            "count": sum(1 for r in rows if r["severity"] == sev),
            "mtta_min": round(sum(v["response"]) / len(v["response"]), 1) if v["response"] else None,
            "mttr_h": round(sum(v["restore"]) / len(v["restore"]), 2) if v["restore"] else None,
        }
        for sev, v in sorted(per_sev.items())
    }
    return {
        "vendor": contract.vendor,
        "contract_id": contract.contract_id,
        "service": contract.service,
        "period": period,
        "incidents": rows,
        "downtime_minutes": round(downtime_min, 1),
        "availability_pct": round(availability, 4),
        "availability_target_pct": contract.availability_target,
        "availability_met": availability >= contract.availability_target,
        "availability_credit_pct": availability_credit,
        "breach_credit_pct": breach_credit,
        "credit_cap_pct": contract.credit_cap_pct,
        "credit_pct": total_pct,
        "credit_amount": round(contract.monthly_fee * total_pct / 100, 2),
        "currency": contract.currency,
        "capped": availability_credit + breach_credit > contract.credit_cap_pct,
        "severity_stats": severity_stats,
        "review_items": review_items(rows, availability, contract),
    }


def review_items(rows: list[dict[str, Any]], availability: float, contract: Contract) -> list[str]:
    items = []
    if availability < contract.availability_target:
        items.append(
            f"Availability {availability:.3f}% below target {contract.availability_target}%: request RCA and "
            "a corrective action plan with dates (contract remedy clause)."
        )
    for sev in sorted({r["severity"] for r in rows}):
        breaches = [r for r in rows if r["severity"] == sev and (r["response_breach"] or r["restore_breach"])]
        if len(breaches) >= 2:
            items.append(
                f"{len(breaches)} {sev} incidents breached SLA ({', '.join(r['id'] for r in breaches)}): "
                "recurrent pattern, invoke the escalation matrix."
            )
    still_open = [r["id"] for r in rows if r["open"]]
    if still_open:
        items.append(
            f"Incidents still open at settlement: {', '.join(still_open)}; carry over to next period."
        )
    disputed = [r["id"] for r in rows if r["attributable"] != "vendor" and r["service_impact"]]
    if disputed:
        items.append(
            f"Impacting incidents excluded as not vendor-attributable ({', '.join(disputed)}): "
            "confirm attribution in the review minutes to avoid later dispute."
        )
    return items


def render_markdown(r: dict[str, Any]) -> str:
    money = f"{r['currency']} {r['credit_amount']:,.2f}"
    lines = [
        f"# Apuração de SLA - {r['vendor']} ({r['contract_id']}) - {r['period']}",
        "",
        f"Serviço: **{r['service']}**",
        "",
        "| Indicador | Valor |",
        "|---|---|",
        f"| Disponibilidade medida | {r['availability_pct']:.3f}% (meta {r['availability_target_pct']}%) "
        f"{'✅' if r['availability_met'] else '❌'} |",
        f"| Indisponibilidade atribuível ao fornecedor | {r['downtime_minutes']:.1f} min |",
        f"| Crédito por disponibilidade | {r['availability_credit_pct']:.1f}% |",
        f"| Crédito por violação de atendimento | {r['breach_credit_pct']:.1f}% |",
        f"| **Crédito total** | **{r['credit_pct']:.1f}% = {money}**"
        f"{' (limitado pelo teto contratual)' if r['capped'] else ''} |",
        "",
        "## Incidentes",
        "",
        "| ID | Sev | Aberto em (UTC) | Resposta (min) | Restauração (h) | Atribuição | Crédito | Resumo |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for i in r["incidents"]:
        resp = (
            "—" if i["response_min"] is None else f"{i['response_min']}{' ⚠' if i['response_breach'] else ''}"
        )
        rest = "aberto" if i["open"] else f"{i['restore_h']}{' ⚠' if i['restore_breach'] else ''}"
        attr = i["attributable"] + (" (manutenção)" if i["maintenance"] else "")
        lines.append(
            f"| {i['id']} | {i['severity']} | {i['opened_at'][:16]} | {resp} | {rest} | {attr} | "
            f"{i['credit_pct']:.1f}% | {i['summary']} |"
        )
    lines += [
        "",
        "## MTTA / MTTR por severidade",
        "",
        "| Sev | Qtde | MTTA (min) | MTTR (h) |",
        "|---|---|---|---|",
    ]
    for sev, s in r["severity_stats"].items():
        lines.append(
            f"| {sev} | {s['count']} | {s['mtta_min'] if s['mtta_min'] is not None else '—'} | "
            f"{s['mttr_h'] if s['mttr_h'] is not None else '—'} |"
        )
    lines += ["", "## Pauta para a reunião mensal com o fornecedor", ""]
    lines += [f"- {item}" for item in r["review_items"]] or ["- Sem pontos de atenção."]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="ocs-vendor-sla", description="Monthly vendor SLA settlement")
    p.add_argument("--contract", required=True)
    p.add_argument("--incidents", required=True)
    p.add_argument("--period", required=True, help="YYYY-MM")
    p.add_argument("--out")
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    result = settle(Contract.load(a.contract), load_incidents(a.incidents), a.period)
    text = json.dumps(result, indent=2, ensure_ascii=False) if a.json else render_markdown(result)
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
        print(
            f"written {a.out}: credit {result['credit_pct']:.1f}% = "
            f"{result['currency']} {result['credit_amount']:,.2f}"
        )
    else:
        print(text)


if __name__ == "__main__":
    main()
