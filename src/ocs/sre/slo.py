"""`ocs-slo`: error budget, burn rate and a deploy gate driven by the SLO definitions.

    ocs-slo calc   --objective 99.95 --good N --total N [--window-days 30] [--elapsed-days D]
    ocs-slo report --prometheus URL [--slo config/slo.toml] [--json]
    ocs-slo gate   --prometheus URL [--slo config/slo.toml] [--min-budget 0.0] [--max-burn 14.4]

The math is in pure functions (``error_budget``, ``burn_rate``, ``evaluate_burn_alerts``) so the
same code runs in the CI gate, in the CLI and in the demo console.

Burn rate = observed error ratio / allowed error ratio. A burn rate of 1 spends exactly the
budget over the SLO window; 14.4 over one hour spends 2% of a 30-day budget in that hour.
"""

from __future__ import annotations

import argparse
import json
import sys
import tomllib
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class SloSpec:
    name: str
    objective: float  # percent, e.g. 99.95
    window_days: int = 30
    total: str = ""
    bad: str = ""
    good: str = ""
    description: str = ""

    @property
    def allowed_error_ratio(self) -> float:
        return 1 - self.objective / 100


@dataclass(frozen=True)
class BurnAlert:
    long: str
    short: str
    factor: float
    severity: str


@dataclass
class SloConfig:
    slos: list[SloSpec] = field(default_factory=list)
    burn_alerts: list[BurnAlert] = field(default_factory=list)

    @classmethod
    def load(cls, path: str | Path) -> SloConfig:
        with open(path, "rb") as fh:
            raw = tomllib.load(fh)
        slos = [SloSpec(**s) for s in raw.get("slo", [])]
        for s in slos:
            if not 0 < s.objective < 100:
                raise ValueError(f"{s.name}: objective must be in (0, 100)")
            if not s.total or bool(s.bad) == bool(s.good):
                raise ValueError(f"{s.name}: define `total` and exactly one of `bad` / `good`")
        return cls(slos, [BurnAlert(**b) for b in raw.get("burn_alert", [])])


# ---------------------------------------------------------------------------------------
# Pure math
# ---------------------------------------------------------------------------------------
def burn_rate(error_ratio: float, objective: float) -> float:
    allowed = 1 - objective / 100
    return error_ratio / allowed if allowed > 0 else float("inf")


def error_budget(
    objective: float, good: float, total: float, window_days: float = 30, elapsed_days: float | None = None
) -> dict[str, Any]:
    """Budget accounting for counts observed so far in the window.

    ``elapsed_days`` (how far into the window the counts go) enables the projection: at the
    current pace, when does the budget run out, and how many bad events can still be afforded
    if traffic continues at the same rate until the end of the window.
    """
    if total < 0 or good < 0 or good > total:
        raise ValueError("need 0 <= good <= total")
    allowed_ratio = 1 - objective / 100
    bad = total - good
    error_ratio = bad / total if total else 0.0
    out: dict[str, Any] = {
        "objective_pct": objective,
        "window_days": window_days,
        "total": total,
        "good": good,
        "bad": bad,
        "sli_pct": 100 * (good / total) if total else 100.0,
        "error_ratio": error_ratio,
        "burn_rate": burn_rate(error_ratio, objective),
    }
    if elapsed_days:
        projected_total = total * window_days / elapsed_days
        allowed_bad = allowed_ratio * projected_total
        consumed = bad / allowed_bad if allowed_bad else (0.0 if bad == 0 else float("inf"))
        bad_per_day = bad / elapsed_days
        out.update(
            {
                "elapsed_days": elapsed_days,
                "allowed_bad_events": allowed_bad,
                "budget_consumed": consumed,
                "budget_remaining": 1 - consumed,
                "bad_events_left": allowed_bad - bad,
                "days_to_exhaustion": ((allowed_bad - bad) / bad_per_day)
                if bad_per_day > 0 and allowed_bad > bad
                else (0.0 if allowed_bad <= bad else None),
            }
        )
    else:
        # Without elapsed time the window total is unknown: budget is relative to what was seen.
        allowed_bad = allowed_ratio * total
        consumed = bad / allowed_bad if allowed_bad else 0.0
        out.update(
            {
                "allowed_bad_events": allowed_bad,
                "budget_consumed": consumed,
                "budget_remaining": 1 - consumed,
                "bad_events_left": allowed_bad - bad,
            }
        )
    return out


def evaluate_burn_alerts(burn_by_window: dict[str, float], alerts: list[BurnAlert]) -> list[dict[str, Any]]:
    """An alert fires only when both the long and the short window burn above the factor:
    the long window gives significance, the short one makes it reset fast after recovery."""
    out = []
    for a in alerts:
        long_b, short_b = burn_by_window.get(a.long), burn_by_window.get(a.short)
        firing = long_b is not None and short_b is not None and long_b >= a.factor and short_b >= a.factor
        out.append({**asdict(a), "long_burn": long_b, "short_burn": short_b, "firing": firing})
    return out


# ---------------------------------------------------------------------------------------
# Prometheus
# ---------------------------------------------------------------------------------------
Query = Callable[[str], float | None]


def prometheus_query(base_url: str, timeout: float = 10.0) -> Query:
    if urllib.parse.urlsplit(base_url).scheme not in ("http", "https"):
        raise ValueError(f"--prometheus must be an http(s) URL, got {base_url!r}")

    def run(expr: str) -> float | None:
        url = base_url.rstrip("/") + "/api/v1/query?" + urllib.parse.urlencode({"query": expr})
        # Scheme checked above; the host is the operator's own Prometheus.
        with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310  # nosec B310
            body = json.load(resp)
        if body.get("status") != "success":
            raise RuntimeError(f"Prometheus error: {body.get('error')}")
        result = body["data"]["result"]
        if not result:
            return None
        return float(result[0]["value"][1])

    return run


def _window_ratio(spec: SloSpec, query: Query, window: str) -> float | None:
    total = query(spec.total.replace("{window}", window))
    if not total:
        return None
    if spec.bad:
        bad = query(spec.bad.replace("{window}", window)) or 0.0
    else:
        bad = total - (query(spec.good.replace("{window}", window)) or 0.0)
    return max(0.0, bad / total)


def evaluate(config: SloConfig, query: Query) -> list[dict[str, Any]]:
    windows = sorted({w for a in config.burn_alerts for w in (a.long, a.short)})
    report = []
    for spec in config.slos:
        full = _window_ratio(spec, query, f"{spec.window_days}d")
        burns = {}
        for w in windows:
            ratio = _window_ratio(spec, query, w)
            if ratio is not None:
                burns[w] = burn_rate(ratio, spec.objective)
        remaining = None if full is None else 1 - full / spec.allowed_error_ratio
        report.append(
            {
                "slo": spec.name,
                "objective_pct": spec.objective,
                "window_days": spec.window_days,
                "sli_pct": None if full is None else 100 * (1 - full),
                "budget_remaining": remaining,
                "burn_rates": burns,
                "alerts": evaluate_burn_alerts(burns, config.burn_alerts),
            }
        )
    return report


def gate(report: list[dict[str, Any]], *, min_budget: float = 0.0, max_burn: float = 14.4) -> list[str]:
    """Reasons to block a deploy (empty list = go). Policy: docs/sre/slo-policy.md."""
    reasons = []
    for r in report:
        if r["budget_remaining"] is not None and r["budget_remaining"] < min_budget:
            reasons.append(
                f"{r['slo']}: error budget remaining {r['budget_remaining']:.1%} < {min_budget:.1%}"
            )
        fast = max(r["burn_rates"].values(), default=0.0)
        if fast >= max_burn:
            reasons.append(f"{r['slo']}: burning budget at {fast:.1f}x (>= {max_burn}x)")
        if any(a["firing"] and a["severity"] == "page" for a in r["alerts"]):
            reasons.append(f"{r['slo']}: paging burn-rate alert is firing")
    return reasons


def render(report: list[dict[str, Any]]) -> str:
    lines = []
    for r in report:
        sli = "n/a" if r["sli_pct"] is None else f"{r['sli_pct']:.4f}%"
        rem = "n/a" if r["budget_remaining"] is None else f"{r['budget_remaining']:.1%}"
        lines.append(
            f"{r['slo']}: SLI {sli} (objective {r['objective_pct']}% / {r['window_days']}d), "
            f"budget left {rem}"
        )
        burns = ", ".join(f"{w}={b:.2f}x" for w, b in sorted(r["burn_rates"].items()))
        lines.append(f"  burn rates: {burns or 'no traffic'}")
        for a in r["alerts"]:
            if a["firing"]:
                lines.append(f"  FIRING {a['severity']}: {a['factor']}x over {a['long']} and {a['short']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="ocs-slo", description="Error budget, burn rate and deploy gate")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("report", "gate"):
        sp = sub.add_parser(name)
        sp.add_argument("--prometheus", required=True)
        sp.add_argument("--slo", default="config/slo.toml")
        sp.add_argument("--json", action="store_true")
        if name == "gate":
            sp.add_argument("--min-budget", type=float, default=0.0, help="minimum remaining budget fraction")
            sp.add_argument("--max-burn", type=float, default=14.4)
    cp = sub.add_parser("calc")
    cp.add_argument("--objective", type=float, required=True)
    cp.add_argument("--good", type=float, required=True)
    cp.add_argument("--total", type=float, required=True)
    cp.add_argument("--window-days", type=float, default=30)
    cp.add_argument("--elapsed-days", type=float)
    a = p.parse_args(argv)

    if a.cmd == "calc":
        print(json.dumps(error_budget(a.objective, a.good, a.total, a.window_days, a.elapsed_days), indent=2))
        return
    report = evaluate(SloConfig.load(a.slo), prometheus_query(a.prometheus))
    if a.cmd == "report":
        print(json.dumps(report, indent=2) if a.json else render(report))
        return
    reasons = gate(report, min_budget=a.min_budget, max_burn=a.max_burn)
    if a.json:
        print(json.dumps({"go": not reasons, "reasons": reasons, "report": report}, indent=2))
    else:
        print(render(report))
        print("DEPLOY GATE: " + ("GO" if not reasons else "NO-GO\n  - " + "\n  - ".join(reasons)))
    sys.exit(1 if reasons else 0)


if __name__ == "__main__":
    main()
