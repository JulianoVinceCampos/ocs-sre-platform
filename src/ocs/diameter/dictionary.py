"""AVP dictionary: base protocol (RFC 6733), DCCA (RFC 4006) and the 3GPP AVPs used on Gy/Ro.

Only the AVPs this platform speaks are listed. Unknown AVPs are still decoded (as raw
OctetString) so that proxies and the pcap analyzer never drop data they do not understand.
"""

from __future__ import annotations

import builtins
from dataclasses import dataclass
from enum import Enum, IntEnum

from ocs.diameter import constants as c


class AvpType(Enum):
    OCTET_STRING = "OctetString"
    INTEGER32 = "Integer32"
    INTEGER64 = "Integer64"
    UNSIGNED32 = "Unsigned32"
    UNSIGNED64 = "Unsigned64"
    FLOAT32 = "Float32"
    FLOAT64 = "Float64"
    GROUPED = "Grouped"
    ADDRESS = "Address"
    TIME = "Time"
    UTF8STRING = "UTF8String"
    DIAMETER_IDENTITY = "DiameterIdentity"
    DIAMETER_URI = "DiameterURI"
    ENUMERATED = "Enumerated"


@dataclass(frozen=True, slots=True)
class AvpDef:
    code: int
    name: str
    type: AvpType
    vendor: int = 0
    mandatory: bool = True
    enum: builtins.type[IntEnum] | None = None  # `type` is a field name in this class


T = AvpType
V3 = c.VENDOR_3GPP

_DEFINITIONS: tuple[AvpDef, ...] = (
    # --- RFC 6733 base protocol ---------------------------------------------------------
    AvpDef(1, "User-Name", T.UTF8STRING),
    AvpDef(55, "Event-Timestamp", T.TIME),
    AvpDef(257, "Host-IP-Address", T.ADDRESS),
    AvpDef(258, "Auth-Application-Id", T.UNSIGNED32),
    AvpDef(259, "Acct-Application-Id", T.UNSIGNED32),
    AvpDef(260, "Vendor-Specific-Application-Id", T.GROUPED),
    AvpDef(263, "Session-Id", T.UTF8STRING),
    AvpDef(264, "Origin-Host", T.DIAMETER_IDENTITY),
    AvpDef(265, "Supported-Vendor-Id", T.UNSIGNED32),
    AvpDef(266, "Vendor-Id", T.UNSIGNED32),
    AvpDef(267, "Firmware-Revision", T.UNSIGNED32, mandatory=False),
    AvpDef(268, "Result-Code", T.UNSIGNED32),
    AvpDef(269, "Product-Name", T.UTF8STRING, mandatory=False),
    AvpDef(273, "Disconnect-Cause", T.ENUMERATED, enum=c.DisconnectCause),
    AvpDef(278, "Origin-State-Id", T.UNSIGNED32),
    AvpDef(279, "Failed-AVP", T.GROUPED),
    AvpDef(281, "Error-Message", T.UTF8STRING, mandatory=False),
    AvpDef(282, "Route-Record", T.DIAMETER_IDENTITY),
    AvpDef(283, "Destination-Realm", T.DIAMETER_IDENTITY),
    AvpDef(293, "Destination-Host", T.DIAMETER_IDENTITY),
    AvpDef(294, "Error-Reporting-Host", T.DIAMETER_IDENTITY, mandatory=False),
    AvpDef(295, "Termination-Cause", T.ENUMERATED, enum=c.TerminationCause),
    AvpDef(296, "Origin-Realm", T.DIAMETER_IDENTITY),
    AvpDef(297, "Experimental-Result", T.GROUPED),
    AvpDef(298, "Experimental-Result-Code", T.UNSIGNED32),
    AvpDef(299, "Inband-Security-Id", T.UNSIGNED32),
    # --- RFC 4006 Diameter Credit-Control ----------------------------------------------
    AvpDef(411, "CC-Correlation-Id", T.OCTET_STRING, mandatory=False),
    AvpDef(412, "CC-Input-Octets", T.UNSIGNED64),
    AvpDef(413, "CC-Money", T.GROUPED),
    AvpDef(414, "CC-Output-Octets", T.UNSIGNED64),
    AvpDef(415, "CC-Request-Number", T.UNSIGNED32),
    AvpDef(416, "CC-Request-Type", T.ENUMERATED, enum=c.CCRequestType),
    AvpDef(417, "CC-Service-Specific-Units", T.UNSIGNED64),
    AvpDef(419, "CC-Sub-Session-Id", T.UNSIGNED64),
    AvpDef(420, "CC-Time", T.UNSIGNED32),
    AvpDef(421, "CC-Total-Octets", T.UNSIGNED64),
    AvpDef(422, "Check-Balance-Result", T.ENUMERATED, enum=c.CheckBalanceResult),
    AvpDef(423, "Cost-Information", T.GROUPED),
    AvpDef(424, "Cost-Unit", T.UTF8STRING),
    AvpDef(425, "Currency-Code", T.UNSIGNED32),
    AvpDef(427, "Credit-Control-Failure-Handling", T.ENUMERATED, enum=c.CreditControlFailureHandling),
    AvpDef(428, "Direct-Debiting-Failure-Handling", T.ENUMERATED),
    AvpDef(429, "Exponent", T.INTEGER32),
    AvpDef(430, "Final-Unit-Indication", T.GROUPED),
    AvpDef(431, "Granted-Service-Unit", T.GROUPED),
    AvpDef(432, "Rating-Group", T.UNSIGNED32),
    AvpDef(436, "Requested-Action", T.ENUMERATED, enum=c.RequestedAction),
    AvpDef(437, "Requested-Service-Unit", T.GROUPED),
    AvpDef(439, "Service-Identifier", T.UNSIGNED32),
    AvpDef(443, "Subscription-Id", T.GROUPED),
    AvpDef(444, "Subscription-Id-Data", T.UTF8STRING),
    AvpDef(445, "Unit-Value", T.GROUPED),
    AvpDef(446, "Used-Service-Unit", T.GROUPED),
    AvpDef(447, "Value-Digits", T.INTEGER64),
    AvpDef(448, "Validity-Time", T.UNSIGNED32),
    AvpDef(449, "Final-Unit-Action", T.ENUMERATED, enum=c.FinalUnitAction),
    AvpDef(450, "Subscription-Id-Type", T.ENUMERATED, enum=c.SubscriptionIdType),
    AvpDef(451, "Tariff-Time-Change", T.TIME),
    AvpDef(455, "Multiple-Services-Indicator", T.ENUMERATED),
    AvpDef(456, "Multiple-Services-Credit-Control", T.GROUPED),
    AvpDef(458, "User-Equipment-Info", T.GROUPED, mandatory=False),
    AvpDef(459, "User-Equipment-Info-Type", T.ENUMERATED, mandatory=False),
    AvpDef(460, "User-Equipment-Info-Value", T.OCTET_STRING, mandatory=False),
    AvpDef(461, "Service-Context-Id", T.UTF8STRING),
    # --- 3GPP (vendor 10415): TS 29.061 and TS 32.299 -----------------------------------
    AvpDef(18, "3GPP-SGSN-MCC-MNC", T.UTF8STRING, vendor=V3),
    AvpDef(21, "3GPP-RAT-Type", T.OCTET_STRING, vendor=V3),
    AvpDef(831, "Calling-Party-Address", T.UTF8STRING, vendor=V3),
    AvpDef(832, "Called-Party-Address", T.UTF8STRING, vendor=V3),
    AvpDef(868, "Time-Quota-Threshold", T.UNSIGNED32, vendor=V3),
    AvpDef(869, "Volume-Quota-Threshold", T.UNSIGNED32, vendor=V3),
    AvpDef(870, "Trigger-Type", T.ENUMERATED, vendor=V3),
    AvpDef(871, "Quota-Holding-Time", T.UNSIGNED32, vendor=V3),
    AvpDef(872, "Reporting-Reason", T.ENUMERATED, vendor=V3, enum=c.ReportingReason),
    AvpDef(873, "Service-Information", T.GROUPED, vendor=V3),
    AvpDef(874, "PS-Information", T.GROUPED, vendor=V3),
    AvpDef(876, "IMS-Information", T.GROUPED, vendor=V3),
    AvpDef(881, "Quota-Consumption-Time", T.UNSIGNED32, vendor=V3),
    AvpDef(2000, "SMS-Information", T.GROUPED, vendor=V3),
)

BY_NAME: dict[str, AvpDef] = {d.name: d for d in _DEFINITIONS}
BY_CODE: dict[tuple[int, int], AvpDef] = {(d.code, d.vendor): d for d in _DEFINITIONS}

if len(BY_NAME) != len(_DEFINITIONS) or len(BY_CODE) != len(_DEFINITIONS):  # pragma: no cover
    raise RuntimeError("duplicate AVP definition in dictionary")


def lookup(name: str) -> AvpDef:
    try:
        return BY_NAME[name]
    except KeyError:
        raise KeyError(f"AVP {name!r} is not in the dictionary") from None


def by_code(code: int, vendor: int = 0) -> AvpDef | None:
    return BY_CODE.get((code, vendor))
