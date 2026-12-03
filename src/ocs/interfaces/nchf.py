"""5G Nchf_ConvergedCharging adapter (3GPP TS 32.290 / 32.291), JSON subset.

    POST /nchf-convergedcharging/v3/chargingdata                    -> create  (201 + Location)
    POST /nchf-convergedcharging/v3/chargingdata/{ref}/update       -> update  (200)
    POST /nchf-convergedcharging/v3/chargingdata/{ref}/release      -> release (204)

The same SBCF serves Gy and Nchf: a 5G SMF and a 4G PGW-C are rated by the same rules.
Lab simplification: HTTP/1.1 without TLS/OAuth2 (production SBI: HTTP/2 + mTLS + NRF tokens).
"""

from __future__ import annotations

import asyncio
import time
import uuid
from datetime import datetime
from typing import Any

from ocs.charging.models import (
    ChargingRequest,
    ChargingResult,
    Clock,
    Outcome,
    RatingContext,
    RequestType,
    UnitKind,
    UnitRequest,
    utc_now,
)
from ocs.charging.system import OnlineChargingSystem
from ocs.observability.http import HttpServer, Request, Response
from ocs.observability.ocs_metrics import OcsMetrics

BASE = "/nchf-convergedcharging/v3/chargingdata"
RESULT = {
    Outcome.SUCCESS: "SUCCESS",
    Outcome.CREDIT_LIMIT_REACHED: "QUOTA_LIMIT_REACHED",
    Outcome.END_USER_SERVICE_DENIED: "END_USER_SERVICE_DENIED",
    Outcome.USER_UNKNOWN: "USER_UNKNOWN",
    Outcome.RATING_FAILED: "RATING_FAILED",
}
UNIT_FIELD = {
    UnitKind.BYTES: "totalVolume",
    UnitKind.SECONDS: "time",
    UnitKind.EVENTS: "serviceSpecificUnits",
}


def _units(container: dict[str, Any] | None) -> int | None:
    if not container:
        return None
    for key in ("totalVolume", "time", "serviceSpecificUnits"):
        if key in container:
            return int(container[key])
    if "uplinkVolume" in container or "downlinkVolume" in container:
        return int(container.get("uplinkVolume", 0)) + int(container.get("downlinkVolume", 0))
    return None


def _subscriber(identifier: str) -> str:
    """SUPI 'imsi-001010000000001' or GPSI 'msisdn-5511990000001' -> bare identity."""
    for prefix in ("imsi-", "msisdn-", "nai-"):
        if identifier.startswith(prefix):
            return identifier[len(prefix) :]
    return identifier


class NchfApplication:
    def __init__(
        self,
        ocs: OnlineChargingSystem,
        *,
        metrics: OcsMetrics | None = None,
        offload: bool = False,
        clock: Clock = utc_now,
    ) -> None:
        self.ocs = ocs
        self.metrics = metrics
        self.offload = offload
        self.clock = clock

    def register(self, server: HttpServer) -> None:
        server.route("POST", BASE, self.create)
        server.route("POST", BASE + r"/(?P<ref>[A-Za-z0-9-]+)/update", self.update)
        server.route("POST", BASE + r"/(?P<ref>[A-Za-z0-9-]+)/release", self.release)

    async def create(self, req: Request) -> Response:
        return await self._run("create", req, RequestType.INITIAL, uuid.uuid4().hex)

    async def update(self, req: Request) -> Response:
        return await self._run("update", req, RequestType.UPDATE, req.params["ref"])

    async def release(self, req: Request) -> Response:
        return await self._run("release", req, RequestType.TERMINATION, req.params["ref"])

    async def _run(self, operation: str, req: Request, rtype: RequestType, ref: str) -> Response:
        started = time.perf_counter()
        body = req.json()
        resp = (
            await asyncio.to_thread(self._handle, body, rtype, ref)
            if self.offload
            else self._handle(body, rtype, ref)
        )
        if self.metrics is not None:
            self.metrics.observe_nchf(operation, resp.status, time.perf_counter() - started)
        return resp

    def _handle(self, body: dict[str, Any], rtype: RequestType, ref: str) -> Response:
        subscriber = body.get("subscriberIdentifier")
        if not subscriber:
            return Response.problem(400, "Missing subscriberIdentifier", "MANDATORY_IE_MISSING")
        result = self.ocs.charge_session(self._request(body, rtype, ref, _subscriber(str(subscriber))))
        if result.outcome is Outcome.USER_UNKNOWN:
            return Response.problem(404, "Subscriber unknown", "USER_UNKNOWN")
        if result.outcome is Outcome.UNKNOWN_SESSION:
            return Response.problem(404, "Charging data reference not found", "CHARGING_DATA_REF_NOT_FOUND")
        if result.outcome is Outcome.END_USER_SERVICE_DENIED:
            return Response.problem(
                403, "Service denied", "END_USER_REQUEST_DENIED", result.error_message or ""
            )
        if rtype is RequestType.INITIAL and result.outcome is Outcome.CREDIT_LIMIT_REACHED:
            return Response.problem(403, "Quota limit reached", "QUOTA_LIMIT_REACHED")
        if result.outcome in (Outcome.OUT_OF_SEQUENCE, Outcome.INVALID_REQUEST):
            return Response.problem(
                400, "Invalid request", "INVALID_INVOCATION_SEQUENCE", result.error_message or ""
            )
        if rtype is RequestType.TERMINATION:
            return Response(204)
        payload = self._response(body, result)
        if rtype is RequestType.INITIAL:
            return Response.json(payload, 201, {"Location": f"{BASE}/{ref}"})
        return Response.json(payload, 200)

    def _request(
        self, body: dict[str, Any], rtype: RequestType, ref: str, subscriber: str
    ) -> ChargingRequest:
        ts_raw = body.get("invocationTimeStamp")
        timestamp = datetime.fromisoformat(ts_raw.replace("Z", "+00:00")) if ts_raw else self.clock()
        pdu = body.get("pDUSessionChargingInformation", {}).get("pduSessionInformation", {})
        plmn_id = pdu.get("servingCNPlmnId") or {}
        plmn = f"{plmn_id.get('mcc', '')}{plmn_id.get('mnc', '')}" or None
        units = []
        for mu in body.get("multipleUnitUsage", []):
            used = sum(_units(c) or 0 for c in mu.get("usedUnitContainer", []))
            units.append(
                UnitRequest(
                    rating_group=int(mu["ratingGroup"]),
                    request_units="requestedUnit" in mu,
                    requested=_units(mu.get("requestedUnit")),
                    used=used,
                )
            )
        return ChargingRequest(
            session_id=ref,
            subscriber_key=subscriber,
            request_type=rtype,
            request_number=int(body.get("invocationSequenceNumber", 0)),
            units=units,
            context=RatingContext(timestamp=timestamp, serving_plmn=plmn, service_context="32255@3gpp.org"),
        )

    def _response(self, body: dict[str, Any], result: ChargingResult) -> dict[str, Any]:
        infos = []
        for u in result.units:
            info: dict[str, Any] = {
                "ratingGroup": u.rating_group,
                "resultCode": RESULT.get(u.outcome, "RATING_FAILED"),
            }
            if u.granted and u.unit is not None:
                info["grantedUnit"] = {UNIT_FIELD[u.unit]: u.granted}
            if u.validity_time is not None:
                info["validityTime"] = u.validity_time
            if u.final_unit:
                info["finalUnitIndication"] = {"finalUnitAction": "TERMINATE"}
            if u.quota_threshold is not None:
                key = "volumeQuotaThreshold" if u.unit is UnitKind.BYTES else "timeQuotaThreshold"
                info[key] = u.quota_threshold
            infos.append(info)
        return {
            "invocationTimeStamp": self.clock().isoformat(),
            "invocationSequenceNumber": body.get("invocationSequenceNumber", 0),
            "multipleUnitInformation": infos,
        }
