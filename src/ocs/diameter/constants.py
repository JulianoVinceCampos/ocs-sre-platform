"""Diameter constants: RFC 6733 (base), RFC 4006/8506 (DCCA) and 3GPP TS 29.230 / 32.299."""

from __future__ import annotations

from enum import IntEnum

DIAMETER_VERSION = 1
HEADER_LENGTH = 20
AVP_HEADER_LENGTH = 8
AVP_VENDOR_HEADER_LENGTH = 12
MAX_MESSAGE_LENGTH = 1 << 20  # defensive cap; the protocol allows 2^24-1

VENDOR_3GPP = 10415
NTP_UNIX_OFFSET = 2_208_988_800  # seconds between 1900-01-01 and 1970-01-01

# Command flags (RFC 6733 section 3)
FLAG_REQUEST = 0x80
FLAG_PROXIABLE = 0x40
FLAG_ERROR = 0x20
FLAG_RETRANSMIT = 0x10

# AVP flags (RFC 6733 section 4.1)
AVP_FLAG_VENDOR = 0x80
AVP_FLAG_MANDATORY = 0x40
AVP_FLAG_PROTECTED = 0x20


class Command(IntEnum):
    CAPABILITIES_EXCHANGE = 257
    RE_AUTH = 258
    CREDIT_CONTROL = 272
    ABORT_SESSION = 274
    SESSION_TERMINATION = 275
    DEVICE_WATCHDOG = 280
    DISCONNECT_PEER = 282


COMMAND_ABBREV: dict[int, tuple[str, str]] = {
    Command.CAPABILITIES_EXCHANGE: ("CER", "CEA"),
    Command.RE_AUTH: ("RAR", "RAA"),
    Command.CREDIT_CONTROL: ("CCR", "CCA"),
    Command.ABORT_SESSION: ("ASR", "ASA"),
    Command.SESSION_TERMINATION: ("STR", "STA"),
    Command.DEVICE_WATCHDOG: ("DWR", "DWA"),
    Command.DISCONNECT_PEER: ("DPR", "DPA"),
}


class Application(IntEnum):
    COMMON = 0
    CREDIT_CONTROL = 4  # DCCA: used by 3GPP Gy and Ro
    RELAY = 0xFFFFFFFF


class ResultCode(IntEnum):
    SUCCESS = 2001
    LIMITED_SUCCESS = 2002
    COMMAND_UNSUPPORTED = 3001
    UNABLE_TO_DELIVER = 3002
    REALM_NOT_SERVED = 3003
    TOO_BUSY = 3004
    LOOP_DETECTED = 3005
    APPLICATION_UNSUPPORTED = 3007
    INVALID_HDR_BITS = 3008
    INVALID_AVP_BITS = 3009
    UNKNOWN_PEER = 3010
    END_USER_SERVICE_DENIED = 4010
    CREDIT_CONTROL_NOT_APPLICABLE = 4011
    CREDIT_LIMIT_REACHED = 4012
    AVP_UNSUPPORTED = 5001
    UNKNOWN_SESSION_ID = 5002
    INVALID_AVP_VALUE = 5004
    MISSING_AVP = 5005
    NO_COMMON_APPLICATION = 5010
    UNABLE_TO_COMPLY = 5012
    INVALID_MESSAGE_LENGTH = 5015
    USER_UNKNOWN = 5030
    RATING_FAILED = 5031


def is_protocol_error(code: int) -> bool:
    """3xxx answers are protocol errors and must carry the E bit (RFC 6733 section 7.1.3)."""
    return 3000 <= code < 4000


class CCRequestType(IntEnum):
    INITIAL_REQUEST = 1
    UPDATE_REQUEST = 2
    TERMINATION_REQUEST = 3
    EVENT_REQUEST = 4


class RequestedAction(IntEnum):
    DIRECT_DEBITING = 0
    REFUND_ACCOUNT = 1
    CHECK_BALANCE = 2
    PRICE_ENQUIRY = 3


class SubscriptionIdType(IntEnum):
    END_USER_E164 = 0
    END_USER_IMSI = 1
    END_USER_SIP_URI = 2
    END_USER_NAI = 3
    END_USER_PRIVATE = 4


class FinalUnitAction(IntEnum):
    TERMINATE = 0
    REDIRECT = 1
    RESTRICT_ACCESS = 2


class CheckBalanceResult(IntEnum):
    ENOUGH_CREDIT = 0
    NO_CREDIT = 1


class CreditControlFailureHandling(IntEnum):
    TERMINATE = 0
    CONTINUE = 1
    RETRY_AND_TERMINATE = 2


class ReportingReason(IntEnum):
    """3GPP TS 32.299 Reporting-Reason (vendor 10415, code 872)."""

    THRESHOLD = 0
    QHT = 1
    FINAL = 2
    QUOTA_EXHAUSTED = 3
    VALIDITY_TIME = 4
    OTHER_QUOTA_TYPE = 5
    RATING_CONDITION_CHANGE = 6
    FORCED_REAUTHORISATION = 7
    POOL_EXHAUSTED = 8


class DisconnectCause(IntEnum):
    REBOOTING = 0
    BUSY = 1
    DO_NOT_WANT_TO_TALK_TO_YOU = 2


class TerminationCause(IntEnum):
    LOGOUT = 1
    SERVICE_NOT_PROVIDED = 2
    BAD_ANSWER = 3
    ADMINISTRATIVE = 4
    LINK_BROKEN = 5
    AUTH_EXPIRED = 6
    USER_MOVED = 7
    SESSION_TIMEOUT = 8


# ISO 4217 numeric currency codes used in CC-Money / Cost-Information.
CURRENCY_NUMERIC = {"BRL": 986, "USD": 840, "EUR": 978}

# Service-Context-Id values from 3GPP TS 32.299 (charging domain of the request).
SERVICE_CONTEXT_PS = "32251@3gpp.org"  # packet switched (Gy)
SERVICE_CONTEXT_IMS = "32260@3gpp.org"  # IMS / VoLTE (Ro)
SERVICE_CONTEXT_SMS = "32274@3gpp.org"  # SMS
SERVICE_CONTEXT_5G = "32255@3gpp.org"  # 5G data connectivity (converged charging)
