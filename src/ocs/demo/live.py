"""Real-time layer of the public demo: who is watching, who did what, incidents opened and
closed from the edge SLIs, the on-call challenge, and a rate limit for the write endpoints.

An incident here is what a customer would notice: the share of failed or slow CCRs measured at
the DRA crosses a threshold. It is opened from the SLIs, never from the chaos buttons, so a
fault the platform absorbs (a crashed node behind DRA failover) may never become an incident,
exactly as in production. Detection is the first paging alert from the burn-rate rules, so the
time to detect shown in the console is the one an on-call engineer would live through.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import time
from collections import Counter, deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, Protocol

# Scale reference for the business impact: the demo moves cents, an operator moves millions.
# The console shows "the same failure ratio at an operator with R$ 1 billion/year of prepaid
# revenue", a plain proportion clearly labelled as such.
REFERENCE_ANNUAL_REVENUE_BRL = 1_000_000_000
MINUTES_PER_YEAR = 525_600

# Incident thresholds over a 5 s window of edge SLIs.
OPEN_BAD, OPEN_SLOW = 0.02, 0.10  # 2 % failed or 10 % slow CCRs opens an incident
HEALTHY_BAD, HEALTHY_SLOW = 0.01, 0.05  # below this the service is back to normal
MIN_COUNT = 5  # do not judge a window with fewer CCRs than this
SUSTAIN_S = 3  # seconds out of the norm before opening: a one-second stall of the host is noise
CONFIRM_S = 10  # healthy for this long before the incident is closed

ANIMALS = (
    "Capivara",
    "Tucano",
    "Onça",
    "Arara",
    "Jabuti",
    "Lobo-guará",
    "Mico-leão",
    "Boto",
    "Quati",
    "Tamanduá",
    "Sabiá",
    "Bem-te-vi",
    "Tatu",
    "Sagui",
    "Ariranha",
    "Seriema",
)
TRAITS = (
    "Ágil",
    "Veloz",
    "Sagaz",
    "Audaz",
    "Tenaz",
    "Leal",
    "Gentil",
    "Firme",
    "Valente",
    "Vigilante",
    "Paciente",
    "Brilhante",
    "Constante",
    "Prudente",
    "Eficiente",
    "Feliz",
)
_CID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


def clean_cid(value: str | None) -> str | None:
    """The browser's random id, or None if it does not look like one."""
    return value if value and _CID.match(value) else None


def operator_handle(cid: str | None) -> str:
    """Stable anonymous nickname for a browser. Visitors never type text that other visitors
    see: names, chat and leaderboards on a public page would need moderation."""
    if not cid:
        return "Operador anônimo"
    digest = hashlib.sha256(cid.encode()).digest()
    return f"{ANIMALS[digest[0] % len(ANIMALS)]} {TRAITS[digest[1] % len(TRAITS)]}"


# ---------------------------------------------------------------------------------------
# Demo sign-in
# ---------------------------------------------------------------------------------------
# Fictitious on-call personas sharing one password that the login screen prints. It is the door
# into the demo, not access control: the API stays open, and the leaderboard keeps the anonymous
# nickname, since many visitors sign in as the same persona.
DEMO_PASSWORD = "plantao2026"  # noqa: S105  # nosec B105


@dataclass(frozen=True, slots=True)
class Persona:
    user: str
    name: str
    role: str
    mission: str
    start: str  # console page the persona lands on

    def view(self) -> dict[str, str]:
        return {
            "user": self.user,
            "name": self.name,
            "role": self.role,
            "mission": self.mission,
            "start": self.start,
        }


PERSONAS = (
    Persona(
        "lia.plantao",
        "Lia Moreira",
        "Plantonista N1",
        "Assuma o pager no Desafio do plantão: ache o nó doente pelos sinais e cure antes do relógio.",
        "chaos",
    ),
    Persona(
        "rafael.sre",
        "Rafael Duarte",
        "SRE",
        "Quebre um nó em Caos e carga e veja o error budget queimar e o alerta de burn rate disparar.",
        "sre",
    ),
    Persona(
        "bruna.ops",
        "Bruna Tavares",
        "Gerente de operações",
        "Acompanhe o impacto em R$ durante um incidente e leia o postmortem com MTTD e MTTR.",
        "overview",
    ),
    Persona(
        "caio.receita",
        "Caio Nunes",
        "Analista de receita",
        "Simule uma sessão 4G e confira o saldo, o ledger e o CDR que ela gerou.",
        "simulate",
    ),
)


def sign_in(user: str, password: str) -> Persona | None:
    """The persona for these demo credentials, or None (the password is compared in constant time)."""
    persona = next((p for p in PERSONAS if p.user == user.strip().lower()), None)
    ok = hmac.compare_digest(password.encode(), DEMO_PASSWORD.encode())
    return persona if persona is not None and ok else None


def at_scale_brl_per_min(bad_ratio: float) -> float:
    return round(bad_ratio * REFERENCE_ANNUAL_REVENUE_BRL / MINUTES_PER_YEAR, 2)


def _num(v: float, digits: int = 0) -> str:
    return f"{v:,.{digits}f}".replace(",", "\x00").replace(".", ",").replace("\x00", ".")


# ---------------------------------------------------------------------------------------
# Rate limit and viewers
# ---------------------------------------------------------------------------------------
class RateLimiter:
    """Sliding window per client plus a global ceiling, for the endpoints that change state.
    A public demo is shared by everyone who opens the link; one visitor clicking in a loop
    must not take it away from the others."""

    def __init__(
        self,
        per_key: int,
        global_limit: int,
        window: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.per_key = per_key
        self.global_limit = global_limit
        self.window = window
        self.clock = clock
        self._hits: dict[str, deque[float]] = {}
        self._all: deque[float] = deque()

    def allow(self, key: str) -> bool:
        now = self.clock()
        cutoff = now - self.window
        while self._all and self._all[0] <= cutoff:
            self._all.popleft()
        hits = self._hits.setdefault(key, deque())
        while hits and hits[0] <= cutoff:
            hits.popleft()
        if len(hits) >= self.per_key or len(self._all) >= self.global_limit:
            return False
        hits.append(now)
        self._all.append(now)
        if len(self._hits) > 5000:
            for k in [k for k, d in self._hits.items() if not d or d[-1] <= cutoff]:
                del self._hits[k]
        return True


class Viewers:
    """Open live streams, counted once per browser (one browser may have several tabs)."""

    def __init__(self) -> None:
        self._open: Counter[str] = Counter()
        self._anon = 0

    def join(self, cid: str | None) -> str:
        if cid is None:
            self._anon += 1
            cid = f"anon-{self._anon}"
        self._open[cid] += 1
        return cid

    def leave(self, key: str) -> None:
        self._open[key] -= 1
        if self._open[key] <= 0:
            del self._open[key]

    @property
    def online(self) -> int:
        return len(self._open)

    @property
    def connections(self) -> int:
        return sum(self._open.values())


# ---------------------------------------------------------------------------------------
# Incidents
# ---------------------------------------------------------------------------------------
class SecondStats(Protocol):
    """One second of edge SLIs (the recorder's bucket)."""

    @property
    def t(self) -> int: ...
    @property
    def count(self) -> int: ...
    @property
    def bad(self) -> int: ...
    @property
    def slow(self) -> int: ...
    @property
    def affected(self) -> set[str] | None: ...


@dataclass
class Incident:
    id: int
    started_at: float
    kinds: set[str] = field(default_factory=set)
    total: int = 0
    failed: int = 0
    slow: int = 0
    revenue_at_risk_micros: float = 0.0
    affected: set[str] = field(default_factory=set)
    peak_error_pct: float = 0.0
    peak_slow_pct: float = 0.0
    detected_at: float | None = None
    detected_by: str | None = None
    last_bad_t: float = 0.0
    mitigated_at: float | None = None
    resolved_at: float | None = None
    resolved_by: str | None = None
    resolution: str | None = None
    challenge: int | None = None
    timeline: list[dict[str, Any]] = field(default_factory=list)

    def add(self, s: SecondStats, revenue_per_ccr: float) -> None:
        self.total += s.count
        self.failed += s.bad
        self.slow += s.slow
        self.revenue_at_risk_micros += s.bad * revenue_per_ccr
        if s.affected and len(self.affected) < 20_000:
            self.affected |= s.affected
        if s.count and (s.bad / s.count >= HEALTHY_BAD or s.slow / s.count >= HEALTHY_SLOW):
            self.last_bad_t = float(s.t)

    def to_dict(self, now: float) -> dict[str, Any]:
        ttd = self.detected_at - self.started_at if self.detected_at is not None else None
        ttr = self.mitigated_at - self.started_at if self.mitigated_at is not None else None
        duration = (self.mitigated_at or now) - self.started_at
        bad_ratio = self.failed / self.total if self.total else 0.0
        kind = " e ".join(sorted(self.kinds)) or "disponibilidade"
        revenue = self.revenue_at_risk_micros / 1_000_000
        at_scale = at_scale_brl_per_min(bad_ratio) * duration / 60
        return {
            "id": self.id,
            "status": "resolved" if self.resolved_at else "open",
            "kind": kind,
            "started_at": self.started_at,
            "duration_s": round(duration, 1),
            "detected_at": self.detected_at,
            "detected_by": self.detected_by,
            "ttd_s": None if ttd is None else round(ttd, 1),
            "mitigated_at": self.mitigated_at,
            "ttr_s": None if ttr is None else round(ttr, 1),
            "resolved_at": self.resolved_at,
            "resolved_by": self.resolved_by,
            "resolution": self.resolution,
            "total_ccr": self.total,
            "failed_ccr": self.failed,
            "slow_ccr": self.slow,
            "peak_error_pct": round(self.peak_error_pct, 1),
            "peak_slow_pct": round(self.peak_slow_pct, 1),
            "affected_subscribers": len(self.affected),
            "revenue_at_risk_brl": round(revenue, 2),
            "at_scale_brl": round(at_scale, 2),
            "challenge": self.challenge,
            "timeline": [
                {**e, "offset_s": round(e["t"] - self.started_at, 1)}
                for e in sorted(self.timeline, key=lambda e: e["t"])
            ],
            "summary": self.summary(ttd, ttr, kind, revenue, at_scale),
        }

    def summary(
        self, ttd: float | None, ttr: float | None, kind: str, revenue: float, at_scale: float
    ) -> str:
        what = []
        if self.failed and self.total:
            what.append(f"{_num(100 * self.failed / self.total, 1)}% das CCRs falharam")
        if self.slow and self.total:
            what.append(f"{_num(100 * self.slow / self.total, 1)}% passaram de 50 ms")
        lines = [f"Incidente #{self.id} ({kind}): " + (" e ".join(what) or "SLI fora do normal") + "."]
        if ttd is not None:
            lines.append(f"Detectado em {_num(ttd)} s pelo alerta {self.detected_by}.")
        else:
            lines.append("Não chegou a paginar: o impacto ficou abaixo do limiar de page.")
        if ttr is not None:
            who = f" ({self.resolution})" if self.resolution else ""
            lines.append(f"Recuperado em {_num(ttr)} s{who}.")
        lines.append(
            f"Impacto: {_num(self.failed)} CCRs com falha, {_num(len(self.affected))} assinantes afetados, "
            f"R$ {_num(revenue, 2)} em risco na demo (≈ R$ {_num(at_scale)} numa operadora com R$ 1 bi/ano)."
        )
        return " ".join(lines)


def _out_of_norm(s: SecondStats) -> bool:
    return bool(s.count) and (s.bad / s.count >= OPEN_BAD or s.slow / s.count >= OPEN_SLOW)


class IncidentTracker:
    """Opens, detects and closes incidents from the edge SLIs, once per second."""

    def __init__(self, history: int = 20) -> None:
        self.current: Incident | None = None
        self.history: deque[Incident] = deque(maxlen=history)
        self.seq = 0
        self._last_t = 0
        self._healthy_since: float | None = None
        self._recent: deque[dict[str, Any]] = deque(maxlen=20)  # actions before an incident

    def note(self, t: float, kind: str, text: str, actor: str | None = None) -> None:
        """Record an operator action. kind: "fault" (made things worse), "fix" (meant to
        repair) or "info". Actions just before an incident become its probable cause."""
        entry = {"t": t, "kind": kind, "text": text, "actor": actor}
        if self.current is not None:
            self.current.timeline.append(entry)
        else:
            self._recent.append(entry)

    def observe(
        self,
        now: float,
        seconds: Iterable[SecondStats],
        window: dict[str, Any],
        firing: list[dict[str, Any]],
        revenue_per_ccr: float,
        challenge: int | None = None,
    ) -> list[tuple[str, str]]:
        """`seconds` are the last completed one-second buckets (a few, in any order; already
        counted ones are skipped); `window` holds count/bad/slow for the last 5 s; `firing` is
        the alert list from the SLO rules. Returns (kind, text) events to publish."""
        recent = sorted(seconds, key=lambda s: s.t)
        fresh = [s for s in recent if s.t > self._last_t]
        if recent:
            self._last_t = max(self._last_t, recent[-1].t)
        count, bad, slow = int(window["count"]), int(window["bad"]), int(window["slow"])
        bad_r = bad / count if count else 0.0
        slow_r = slow / count if count else 0.0
        events: list[tuple[str, str]] = []

        inc = self.current
        if inc is None:
            if count < MIN_COUNT or (bad_r < OPEN_BAD and slow_r < OPEN_SLOW):
                return events
            out = [s.t for s in recent if _out_of_norm(s)]
            if len(out) < SUSTAIN_S:
                return events
            first = out[0]
            self.seq += 1
            inc = Incident(self.seq, float(first), challenge=challenge)
            inc.timeline = [e for e in self._recent if e["t"] >= first - 60]
            self._recent.clear()
            inc.timeline.append(
                {
                    "t": float(first),
                    "kind": "start",
                    "text": "SLI medido no DRA saiu do normal",
                    "actor": None,
                }
            )
            for s in recent:
                if s.t >= first:
                    inc.add(s, revenue_per_ccr)
            self.current = inc
            self._healthy_since = None
            what = (
                f"{_num(bad_r * 100, 1)}% das CCRs falhando"
                if bad_r >= OPEN_BAD
                else f"{_num(slow_r * 100, 1)}% das CCRs acima de 50 ms"
            )
            events.append(("incident", f"Incidente #{inc.id} aberto: {what}"))
        else:
            for s in fresh:
                inc.add(s, revenue_per_ccr)

        if bad_r >= OPEN_BAD:
            inc.kinds.add("disponibilidade")
        if slow_r >= OPEN_SLOW:
            inc.kinds.add("latência")
        inc.peak_error_pct = max(inc.peak_error_pct, bad_r * 100)
        inc.peak_slow_pct = max(inc.peak_slow_pct, slow_r * 100)

        if inc.detected_at is None:
            page = next((a for a in firing if a.get("severity") == "page"), None)
            if page is not None:
                inc.detected_at = now
                inc.detected_by = str(page["alert"])
                ttd = now - inc.started_at
                inc.timeline.append(
                    {
                        "t": now,
                        "kind": "detect",
                        "text": f"alerta {inc.detected_by} disparou (page)",
                        "actor": None,
                    }
                )
                events.append(
                    (
                        "incident",
                        f"Incidente #{inc.id}: {inc.detected_by} paginou {_num(ttd)} s após o início",
                    )
                )

        healthy = count == 0 or (bad_r < HEALTHY_BAD and slow_r < HEALTHY_SLOW)
        if not healthy:
            self._healthy_since = None
        elif self._healthy_since is None:
            self._healthy_since = now
        elif now - self._healthy_since >= CONFIRM_S:
            events.append(self._close(inc, now))
        return events

    def _close(self, inc: Incident, now: float) -> tuple[str, str]:
        inc.mitigated_at = max(inc.started_at + 1, (inc.last_bad_t or inc.started_at) + 1)
        inc.resolved_at = now
        fixes = [e for e in inc.timeline if e["kind"] == "fix" and e["t"] <= inc.mitigated_at + 3]
        if fixes:
            inc.resolved_by = fixes[-1]["actor"] or "operador"
            inc.resolution = f"{inc.resolved_by}: {fixes[-1]['text']}"
        else:
            inc.resolved_by = "automático"
            inc.resolution = "automático: failover do DRA e reconexão, sem ação humana"
        inc.timeline.append(
            {"t": inc.mitigated_at, "kind": "resolve", "text": "SLI de volta ao normal", "actor": None}
        )
        self.history.append(inc)
        self.current = None
        self._healthy_since = None
        ttr = inc.mitigated_at - inc.started_at
        return (
            "recovery",
            f"Incidente #{inc.id} encerrado: recuperado em {_num(ttr)} s, {_num(inc.failed)} CCRs com falha, "
            f"{_num(len(inc.affected))} assinantes afetados",
        )

    def stats(self) -> dict[str, Any]:
        done = list(self.history)
        ttd = [i.detected_at - i.started_at for i in done if i.detected_at is not None]
        ttr = [i.mitigated_at - i.started_at for i in done if i.mitigated_at is not None]
        return {
            "total": self.seq,
            "resolved": len(done),
            "paged": len(ttd),
            "mttd_s": round(sum(ttd) / len(ttd), 1) if ttd else None,
            "mttr_s": round(sum(ttr) / len(ttr), 1) if ttr else None,
        }

    def snapshot(self, now: float) -> dict[str, Any]:
        return {
            "open": self.current.to_dict(now) if self.current else None,
            "history": [i.to_dict(now) for i in reversed(self.history)],
            "stats": self.stats(),
            "thresholds": {
                "open_error_pct": OPEN_BAD * 100,
                "open_slow_pct": OPEN_SLOW * 100,
                "confirm_s": CONFIRM_S,
            },
        }


# ---------------------------------------------------------------------------------------
# On-call challenge
# ---------------------------------------------------------------------------------------
PENALTY_S = 20
TIME_LIMIT_S = 300


@dataclass
class Challenge:
    """A visitor takes the pager: a hidden fault is injected on one node and the clock runs
    until someone heals the right node. Healing the wrong node costs a penalty."""

    id: int
    started_by: str
    started_at: float
    node: str
    action: str  # "errors" or "latency"
    value: float
    mistakes: int = 0
    status: str = "running"  # running, solved, expired
    solved_by: str | None = None
    finished_at: float | None = None

    @property
    def running(self) -> bool:
        return self.status == "running"

    @property
    def fault_text(self) -> str:
        if self.action == "errors":
            return f"{self.value:.0f}% das CCRs respondidas com 5012"
        return f"+{self.value:.0f} ms de latência"

    def elapsed(self, now: float) -> float:
        return (self.finished_at or now) - self.started_at

    def score(self, now: float) -> float:
        return self.elapsed(now) + PENALTY_S * self.mistakes

    def public(self, now: float) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "status": self.status,
            "started_by": self.started_by,
            "started_at": self.started_at,
            "elapsed_s": round(self.elapsed(now), 1),
            "mistakes": self.mistakes,
            "penalty_s": PENALTY_S,
            "time_limit_s": TIME_LIMIT_S,
            "finished_at": self.finished_at,
        }
        if not self.running:  # the answer is revealed only when it is over
            out.update(
                node=self.node,
                fault=self.fault_text,
                solved_by=self.solved_by,
                score_s=round(self.score(now), 1),
            )
        return out
