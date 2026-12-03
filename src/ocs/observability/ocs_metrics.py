"""OCS metrics (names are a contract: docs/architecture/interfaces.md section 3)."""

from __future__ import annotations

from ocs import __version__
from ocs.charging.models import ChargingObserver, UnitKind
from ocs.observability.metrics import Registry


class OcsMetrics(ChargingObserver):
    def __init__(self, registry: Registry, *, node: str, store: str) -> None:
        r = registry
        self.registry = registry
        self.build_info = r.gauge("ocs_build_info", "Build information", ["version", "store", "node"])
        self.build_info.set(1, version=__version__, store=store, node=node)
        self.diameter_requests = r.counter(
            "ocs_diameter_requests_total",
            "Diameter requests answered",
            ["command", "request_type", "result_code"],
        )
        self.diameter_duration = r.histogram(
            "ocs_diameter_request_duration_seconds",
            "Time to answer a Diameter request",
            ["command", "request_type"],
        )
        self.nchf_requests = r.counter(
            "ocs_nchf_requests_total", "Nchf requests answered", ["operation", "status"]
        )
        self.nchf_duration = r.histogram(
            "ocs_nchf_request_duration_seconds", "Time to answer an Nchf request", ["operation"]
        )
        self.active_sessions = r.gauge("ocs_active_sessions", "Open charging sessions on this node")
        self.active_reservations = r.gauge(
            "ocs_active_reservations", "Open quota reservations in the balance store"
        )
        self.reservations_expired = r.counter(
            "ocs_reservations_expired_total", "Reservations released by expiry"
        )
        self.quota_outcomes = r.counter("ocs_quota_outcomes_total", "Quota decisions", ["outcome"])
        self.charged = r.counter(
            "ocs_charged_amount_micros_total",
            "Money charged, in micro-units of the plan currency",
            ["service", "zone"],
        )
        self.units = r.counter("ocs_units_consumed_total", "Service units consumed", ["service", "unit"])
        self.overusage = r.counter(
            "ocs_overusage_units_total",
            "Units used beyond the grant with no balance to cover (revenue leakage)",
            ["service"],
        )
        self.duplicates = r.counter(
            "ocs_duplicate_requests_total", "Retransmitted requests answered from cache"
        )
        self.cdrs = r.counter("ocs_cdr_records_total", "CDRs written", ["cause"])
        self.peers = r.gauge("ocs_diameter_peers_connected", "Diameter peers in Open state")
        self.ready = r.gauge("ocs_ready", "1 when the node accepts traffic")

    # ChargingObserver ---------------------------------------------------------------------
    def on_outcome(self, outcome: str) -> None:
        self.quota_outcomes.inc(outcome=outcome)

    def on_charge(self, service: str, zone: str, micros: int, units: int, unit: UnitKind) -> None:
        if micros:
            self.charged.inc(micros, service=service, zone=zone)
        if units:
            self.units.inc(units, service=service, unit=unit.value)

    def on_overusage(self, service: str, units: int) -> None:
        self.overusage.inc(units, service=service)

    def on_cdr(self, cause: str) -> None:
        self.cdrs.inc(cause=cause)

    def on_duplicate(self) -> None:
        self.duplicates.inc()

    def on_expired(self, count: int) -> None:
        self.reservations_expired.inc(count)

    # Protocol helpers --------------------------------------------------------------------
    def observe_diameter(
        self, command: str, request_type: str, result_code: int | None, seconds: float
    ) -> None:
        self.diameter_requests.inc(
            command=command, request_type=request_type, result_code=str(result_code or 0)
        )
        self.diameter_duration.observe(seconds, command=command, request_type=request_type)

    def observe_nchf(self, operation: str, status: int, seconds: float) -> None:
        self.nchf_requests.inc(operation=operation, status=str(status))
        self.nchf_duration.observe(seconds, operation=operation)
