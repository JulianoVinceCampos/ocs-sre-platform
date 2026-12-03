"""Diameter message and AVP codec (RFC 6733 sections 3 and 4).

Design goals:
* Total decoding: any byte string either decodes or raises ``DiameterDecodeError``.
  Malformed input never leaks ``IndexError``/``struct.error`` (property-tested in the suite),
  which matters for a proxy and for the pcap analyzer that read untrusted bytes.
* Unknown AVPs survive a decode/encode round trip byte for byte (proxies must forward them).
* Values are plain Python types: ``int``, ``str``, ``bytes``, ``datetime``, ``ip_address``,
  or ``list[Avp]`` for Grouped AVPs.
"""

from __future__ import annotations

import ipaddress
import struct
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import IntEnum
from typing import Any

from ocs.diameter import constants as c
from ocs.diameter.dictionary import AvpDef, AvpType, by_code, lookup

_U32 = struct.Struct(">I")
_I32 = struct.Struct(">i")
_U64 = struct.Struct(">Q")
_I64 = struct.Struct(">q")
_F32 = struct.Struct(">f")
_F64 = struct.Struct(">d")
_HEADER = struct.Struct(">IIIII")


class DiameterDecodeError(ValueError):
    def __init__(self, message: str, offset: int = 0) -> None:
        super().__init__(f"{message} (offset {offset})")
        self.offset = offset


def _pad4(length: int) -> int:
    return (length + 3) & ~3


# ---------------------------------------------------------------------------------------
# Time (NTP timestamp, RFC 6733 section 4.3.1). Values with the most significant bit clear
# belong to NTP era 1 (after 2036-02-07), per RFC 4330 section 3, so the codec is valid
# from 1968 to 2104.
# ---------------------------------------------------------------------------------------
def datetime_to_ntp(value: datetime | int | float) -> int:
    unix = value.timestamp() if isinstance(value, datetime) else float(value)
    return int(unix + c.NTP_UNIX_OFFSET) & 0xFFFFFFFF


def ntp_to_datetime(seconds: int) -> datetime:
    if not seconds & 0x80000000:
        seconds += 1 << 32
    return datetime.fromtimestamp(seconds - c.NTP_UNIX_OFFSET, tz=UTC)


# ---------------------------------------------------------------------------------------
# Value encoders / decoders by AVP type
# ---------------------------------------------------------------------------------------
def _encode_value(defn: AvpDef | None, value: Any) -> bytes:
    if isinstance(value, list):
        return b"".join(child.encode() for child in value)
    if defn is None:
        if isinstance(value, bytes | bytearray):
            return bytes(value)
        raise TypeError("unknown AVPs can only carry raw bytes")
    t = defn.type
    try:
        if t in (AvpType.UTF8STRING, AvpType.DIAMETER_IDENTITY, AvpType.DIAMETER_URI):
            return value.encode("utf-8") if isinstance(value, str) else bytes(value)
        if t is AvpType.OCTET_STRING:
            return value.encode("utf-8") if isinstance(value, str) else bytes(value)
        if t in (AvpType.UNSIGNED32,):
            return _U32.pack(int(value))
        if t in (AvpType.INTEGER32, AvpType.ENUMERATED):
            return _I32.pack(int(value))
        if t is AvpType.UNSIGNED64:
            return _U64.pack(int(value))
        if t is AvpType.INTEGER64:
            return _I64.pack(int(value))
        if t is AvpType.FLOAT32:
            return _F32.pack(float(value))
        if t is AvpType.FLOAT64:
            return _F64.pack(float(value))
        if t is AvpType.TIME:
            return _U32.pack(datetime_to_ntp(value))
        if t is AvpType.ADDRESS:
            addr = ipaddress.ip_address(value)
            family = 1 if addr.version == 4 else 2
            return struct.pack(">H", family) + addr.packed
        if t is AvpType.GROUPED:
            raise TypeError(f"{defn.name} is Grouped: value must be a list of Avp")
    except struct.error as exc:
        raise ValueError(f"value {value!r} out of range for {defn.name} ({t.value})") from exc
    raise TypeError(f"unsupported AVP type {t}")  # pragma: no cover


def _decode_value(defn: AvpDef, data: bytes, offset: int) -> Any:
    t = defn.type
    try:
        if t in (AvpType.UTF8STRING, AvpType.DIAMETER_IDENTITY, AvpType.DIAMETER_URI):
            return data.decode("utf-8")
        if t is AvpType.OCTET_STRING:
            return data
        if t is AvpType.UNSIGNED32:
            return _U32.unpack(data)[0]
        if t is AvpType.INTEGER32:
            return _I32.unpack(data)[0]
        if t is AvpType.ENUMERATED:
            raw = _I32.unpack(data)[0]
            if defn.enum is not None:
                try:
                    return defn.enum(raw)
                except ValueError:
                    return raw
            return raw
        if t is AvpType.UNSIGNED64:
            return _U64.unpack(data)[0]
        if t is AvpType.INTEGER64:
            return _I64.unpack(data)[0]
        if t is AvpType.FLOAT32:
            return _F32.unpack(data)[0]
        if t is AvpType.FLOAT64:
            return _F64.unpack(data)[0]
        if t is AvpType.TIME:
            return ntp_to_datetime(_U32.unpack(data)[0])
        if t is AvpType.ADDRESS:
            if len(data) < 2:
                raise DiameterDecodeError(f"{defn.name}: Address shorter than 2 bytes", offset)
            family = struct.unpack(">H", data[:2])[0]
            if family == 1 and len(data) == 6:
                return ipaddress.IPv4Address(data[2:])
            if family == 2 and len(data) == 18:
                return ipaddress.IPv6Address(data[2:])
            return data  # other address families are kept raw
        if t is AvpType.GROUPED:
            return list(_decode_avps(data, 0, len(data), base_offset=offset))
    except struct.error as exc:
        raise DiameterDecodeError(f"{defn.name}: bad length {len(data)} for {t.value}", offset) from exc
    except UnicodeDecodeError as exc:
        raise DiameterDecodeError(f"{defn.name}: invalid UTF-8", offset) from exc
    raise DiameterDecodeError(f"unsupported type {t}", offset)  # pragma: no cover


# ---------------------------------------------------------------------------------------
# AVP
# ---------------------------------------------------------------------------------------
@dataclass(slots=True)
class Avp:
    code: int
    value: Any
    vendor: int = 0
    flags: int = c.AVP_FLAG_MANDATORY

    @classmethod
    def new(cls, name: str, value: Any, *, mandatory: bool | None = None) -> Avp:
        defn = lookup(name)
        flags = c.AVP_FLAG_VENDOR if defn.vendor else 0
        if defn.mandatory if mandatory is None else mandatory:
            flags |= c.AVP_FLAG_MANDATORY
        return cls(code=defn.code, value=value, vendor=defn.vendor, flags=flags)

    @property
    def definition(self) -> AvpDef | None:
        return by_code(self.code, self.vendor)

    @property
    def name(self) -> str:
        defn = self.definition
        if defn is not None:
            return defn.name
        return f"AVP-{self.code}" + (f"@{self.vendor}" if self.vendor else "")

    @property
    def mandatory(self) -> bool:
        return bool(self.flags & c.AVP_FLAG_MANDATORY)

    @property
    def is_grouped(self) -> bool:
        return isinstance(self.value, list)

    def encode(self) -> bytes:
        data = _encode_value(self.definition, self.value)
        flags = self.flags | (c.AVP_FLAG_VENDOR if self.vendor else 0)
        header_len = c.AVP_VENDOR_HEADER_LENGTH if self.vendor else c.AVP_HEADER_LENGTH
        length = header_len + len(data)
        if length > 0xFFFFFF:
            raise ValueError(f"AVP {self.name} too long ({length} bytes)")
        out = _U32.pack(self.code) + _U32.pack((flags << 24) | length)
        if self.vendor:
            out += _U32.pack(self.vendor)
        return out + data + b"\x00" * (_pad4(length) - length)

    # Grouped helpers --------------------------------------------------------------------
    def children(self) -> list[Avp]:
        return self.value if isinstance(self.value, list) else []

    def find(self, name: str) -> Avp | None:
        return _find(self.children(), name)

    def find_all(self, name: str) -> list[Avp]:
        return _find_all(self.children(), name)

    def get(self, name: str, default: Any = None) -> Any:
        found = self.find(name)
        return default if found is None else found.value


def avp(name: str, value: Any, *, mandatory: bool | None = None) -> Avp:
    """Build an AVP by dictionary name; Grouped AVPs take a list of ``Avp``."""
    return Avp.new(name, value, mandatory=mandatory)


def _matches(a: Avp, defn: AvpDef) -> bool:
    return a.code == defn.code and a.vendor == defn.vendor


def _find(avps: Iterable[Avp], name: str) -> Avp | None:
    defn = lookup(name)
    for a in avps:
        if _matches(a, defn):
            return a
    return None


def _find_all(avps: Iterable[Avp], name: str) -> list[Avp]:
    defn = lookup(name)
    return [a for a in avps if _matches(a, defn)]


def _decode_avps(buf: bytes, start: int, end: int, base_offset: int = 0) -> Iterator[Avp]:
    offset = start
    while offset < end:
        abs_off = base_offset + offset
        if end - offset < c.AVP_HEADER_LENGTH:
            raise DiameterDecodeError("truncated AVP header", abs_off)
        code = _U32.unpack_from(buf, offset)[0]
        flags_len = _U32.unpack_from(buf, offset + 4)[0]
        flags, length = flags_len >> 24, flags_len & 0xFFFFFF
        vendor = 0
        header_len = c.AVP_HEADER_LENGTH
        if flags & c.AVP_FLAG_VENDOR:
            header_len = c.AVP_VENDOR_HEADER_LENGTH
            if end - offset < header_len:
                raise DiameterDecodeError("truncated vendor AVP header", abs_off)
            vendor = _U32.unpack_from(buf, offset + 8)[0]
        if length < header_len or offset + length > end:
            raise DiameterDecodeError(f"invalid AVP length {length} for code {code}", abs_off)
        data = bytes(buf[offset + header_len : offset + length])
        defn = by_code(code, vendor)
        value = data if defn is None else _decode_value(defn, data, abs_off + header_len)
        yield Avp(code=code, value=value, vendor=vendor, flags=flags & ~c.AVP_FLAG_VENDOR)
        # Tolerate a missing pad on the very last AVP (seen in the wild); never read past `end`.
        offset = min(offset + _pad4(length), end)


# ---------------------------------------------------------------------------------------
# Message
# ---------------------------------------------------------------------------------------
@dataclass(slots=True)
class Message:
    command_code: int
    application_id: int = 0
    flags: int = 0
    hop_by_hop: int = 0
    end_to_end: int = 0
    avps: list[Avp] = field(default_factory=list)
    version: int = c.DIAMETER_VERSION

    # Flags ------------------------------------------------------------------------------
    @property
    def is_request(self) -> bool:
        return bool(self.flags & c.FLAG_REQUEST)

    @property
    def is_proxiable(self) -> bool:
        return bool(self.flags & c.FLAG_PROXIABLE)

    @property
    def is_error(self) -> bool:
        return bool(self.flags & c.FLAG_ERROR)

    @property
    def is_retransmit(self) -> bool:
        return bool(self.flags & c.FLAG_RETRANSMIT)

    @property
    def name(self) -> str:
        abbrev = c.COMMAND_ABBREV.get(self.command_code)
        if abbrev is None:
            return f"CMD-{self.command_code}-{'R' if self.is_request else 'A'}"
        return abbrev[0] if self.is_request else abbrev[1]

    # AVP access -------------------------------------------------------------------------
    def add(self, name: str, value: Any, *, mandatory: bool | None = None) -> Message:
        self.avps.append(avp(name, value, mandatory=mandatory))
        return self

    def append(self, *items: Avp) -> Message:
        self.avps.extend(items)
        return self

    def find(self, name: str) -> Avp | None:
        return _find(self.avps, name)

    def find_all(self, name: str) -> list[Avp]:
        return _find_all(self.avps, name)

    def get(self, name: str, default: Any = None) -> Any:
        found = self.find(name)
        return default if found is None else found.value

    def remove(self, name: str) -> None:
        defn = lookup(name)
        self.avps = [a for a in self.avps if not _matches(a, defn)]

    @property
    def session_id(self) -> str | None:
        value = self.get("Session-Id")
        return value if isinstance(value, str) else None

    @property
    def result_code(self) -> int | None:
        value = self.get("Result-Code")
        if value is not None:
            return int(value)
        exp = self.find("Experimental-Result")
        if exp is not None:
            code = exp.get("Experimental-Result-Code")
            return int(code) if code is not None else None
        return None

    # Construction -----------------------------------------------------------------------
    @classmethod
    def request(cls, command: int, application_id: int = 0, *, proxiable: bool = True) -> Message:
        flags = c.FLAG_REQUEST | (c.FLAG_PROXIABLE if proxiable else 0)
        return cls(command_code=command, application_id=application_id, flags=flags)

    def answer(self) -> Message:
        """Answer skeleton: same command, application and identifiers; P bit preserved.

        Session-Id, when present, is placed first as RFC 6733 section 8.8 requires.
        """
        ans = Message(
            command_code=self.command_code,
            application_id=self.application_id,
            flags=self.flags & c.FLAG_PROXIABLE,
            hop_by_hop=self.hop_by_hop,
            end_to_end=self.end_to_end,
        )
        sid = self.find("Session-Id")
        if sid is not None:
            ans.avps.append(Avp(code=sid.code, value=sid.value, vendor=sid.vendor, flags=sid.flags))
        return ans

    # Wire format ------------------------------------------------------------------------
    def encode(self) -> bytes:
        body = b"".join(a.encode() for a in self.avps)
        length = c.HEADER_LENGTH + len(body)
        if length > 0xFFFFFF:
            raise ValueError("message too long")
        header = _HEADER.pack(
            (self.version << 24) | length,
            (self.flags << 24) | (self.command_code & 0xFFFFFF),
            self.application_id,
            self.hop_by_hop,
            self.end_to_end,
        )
        return header + body

    @classmethod
    def decode(cls, data: bytes) -> Message:
        if len(data) < c.HEADER_LENGTH:
            raise DiameterDecodeError("shorter than the 20-byte header", 0)
        ver_len, flags_cmd, app_id, hbh, e2e = _HEADER.unpack_from(data, 0)
        version, length = ver_len >> 24, ver_len & 0xFFFFFF
        if version != c.DIAMETER_VERSION:
            raise DiameterDecodeError(f"unsupported version {version}", 0)
        if length < c.HEADER_LENGTH or length > len(data):
            raise DiameterDecodeError(f"invalid message length {length} (have {len(data)})", 1)
        if length % 4:
            raise DiameterDecodeError(f"message length {length} not a multiple of 4", 1)
        avps = list(_decode_avps(data, c.HEADER_LENGTH, length))
        return cls(
            command_code=flags_cmd & 0xFFFFFF,
            application_id=app_id,
            flags=flags_cmd >> 24,
            hop_by_hop=hbh,
            end_to_end=e2e,
            avps=avps,
            version=version,
        )


def peek_length(header: bytes) -> int:
    """Return the message length from the first 4 bytes of a header (framing on TCP)."""
    if len(header) < 4:
        raise DiameterDecodeError("need 4 bytes to frame a message", 0)
    ver_len = _U32.unpack_from(header, 0)[0]
    if ver_len >> 24 != c.DIAMETER_VERSION:
        raise DiameterDecodeError(f"unsupported version {ver_len >> 24}", 0)
    return int(ver_len & 0xFFFFFF)


# ---------------------------------------------------------------------------------------
# Human-readable rendering (Wireshark-like tree) used by tools and debug logs
# ---------------------------------------------------------------------------------------
def _render_value(a: Avp) -> str:
    v = a.value
    if isinstance(v, IntEnum):
        return f"{v.name} ({int(v)})"
    if isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, bytes):
        return v.hex() if len(v) <= 32 else v[:32].hex() + "..."
    return str(v)


def render(msg: Message) -> str:
    lines = [
        f"{msg.name} cmd={msg.command_code} app={msg.application_id} flags={msg.flags:#04x} "
        f"hbh={msg.hop_by_hop:#010x} e2e={msg.end_to_end:#010x}"
    ]

    def walk(avps: list[Avp], depth: int) -> None:
        for a in avps:
            pad = "  " * depth
            if a.is_grouped:
                lines.append(f"{pad}{a.name}:")
                walk(a.children(), depth + 1)
            else:
                lines.append(f"{pad}{a.name}: {_render_value(a)}")

    walk(msg.avps, 1)
    return "\n".join(lines)


def _json_value(v: Any) -> Any:
    if isinstance(v, IntEnum):
        return f"{v.name} ({int(v)})"
    if isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, bytes):
        return v.hex()
    if isinstance(v, int | float | str):
        return v
    return str(v)


def to_tree(msg: Message) -> dict[str, Any]:
    """JSON-friendly view of a message (used by the web console and `ocs-pcap --json`)."""

    def node(a: Avp) -> dict[str, Any]:
        out: dict[str, Any] = {"name": a.name, "code": a.code}
        if a.vendor:
            out["vendor"] = a.vendor
        if a.is_grouped:
            out["avps"] = [node(child) for child in a.children()]
        else:
            out["value"] = _json_value(a.value)
        return out

    return {
        "name": msg.name,
        "command_code": msg.command_code,
        "application_id": msg.application_id,
        "flags": {"R": msg.is_request, "P": msg.is_proxiable, "E": msg.is_error, "T": msg.is_retransmit},
        "hop_by_hop": f"{msg.hop_by_hop:#010x}",
        "end_to_end": f"{msg.end_to_end:#010x}",
        "length": len(msg.encode()),
        "avps": [node(a) for a in msg.avps],
    }
