"""pcap/pcapng reader and writer with TCP reassembly into Diameter messages.

Reader: libpcap (usec and nsec, both byte orders) and pcapng (SHB/IDB/EPB/SPB), link types
Ethernet (with 802.1Q), Linux cooked SLL/SLL2 (tcpdump -i any), raw IP and BSD loopback;
IPv4 and IPv6. Reassembly tolerates retransmissions, out-of-order segments, captures that
start mid-stream (resynchronizes on a plausible Diameter header) and gaps.

Writer: synthesizes Ethernet/IPv4/TCP frames with a 3-way handshake and correct checksums
from application payloads, so the load generator can act as a "virtual tap" and the file
opens in Wireshark with the Diameter dissector.
"""

from __future__ import annotations

import ipaddress
import struct
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO

from ocs.diameter import constants as c
from ocs.diameter.codec import DiameterDecodeError, Message

LINKTYPE_NULL = 0
LINKTYPE_ETHERNET = 1
LINKTYPE_RAW = 101
LINKTYPE_LINUX_SLL = 113
LINKTYPE_IPV4 = 228
LINKTYPE_IPV6 = 229
LINKTYPE_LINUX_SLL2 = 276

TCP_FIN, TCP_SYN, TCP_RST, TCP_PSH, TCP_ACK = 0x01, 0x02, 0x04, 0x08, 0x10
KNOWN_COMMANDS = {int(cmd) for cmd in c.Command}


class PcapError(ValueError):
    pass


@dataclass(slots=True)
class TcpSegment:
    ts: float
    src: str
    sport: int
    dst: str
    dport: int
    seq: int
    flags: int
    payload: bytes


# ---------------------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------------------
def _frames(fh: BinaryIO) -> Iterator[tuple[float, int, bytes]]:
    """Yield (timestamp, linktype, frame) from pcap or pcapng."""
    magic = fh.read(4)
    if len(magic) < 4:
        raise PcapError("empty file")
    if magic == b"\x0a\x0d\x0d\x0a":
        yield from _pcapng(fh, magic)
        return
    formats = {
        b"\xd4\xc3\xb2\xa1": ("<", 1e-6),
        b"\xa1\xb2\xc3\xd4": (">", 1e-6),
        b"\x4d\x3c\xb2\xa1": ("<", 1e-9),
        b"\xa1\xb2\x3c\x4d": (">", 1e-9),
    }
    if magic not in formats:
        raise PcapError("not a pcap/pcapng file")
    endian, resolution = formats[magic]
    header = fh.read(20)
    if len(header) < 20:
        raise PcapError("truncated pcap header")
    linktype = struct.unpack(endian + "HHiIII", header)[5] & 0x0FFFFFFF
    rec = struct.Struct(endian + "IIII")
    while True:
        h = fh.read(16)
        if len(h) < 16:
            return
        sec, frac, incl, _orig = rec.unpack(h)
        data = fh.read(incl)
        if len(data) < incl:
            return  # truncated last packet (capture killed mid-write)
        yield sec + frac * resolution, linktype, data


def _pcapng(fh: BinaryIO, first: bytes) -> Iterator[tuple[float, int, bytes]]:
    endian = "<"
    interfaces: list[tuple[int, float]] = []
    pending = first
    while True:
        head = pending + fh.read(8 - len(pending)) if pending else fh.read(8)
        pending = b""
        if len(head) < 8:
            return
        block_type_raw = head[:4]
        if block_type_raw == b"\x0a\x0d\x0d\x0a":
            bom = head[4:8]  # actually block length; byte-order magic follows
            rest = fh.read(4)
            endian = "<" if rest == b"\x4d\x3c\x2b\x1a" else ">"
            length = struct.unpack(endian + "I", bom)[0]
            fh.read(length - 12)
            interfaces = []
            continue
        btype, length = struct.unpack(endian + "II", head)
        if length < 12:
            raise PcapError("corrupt pcapng block")
        body = fh.read(length - 8)
        if len(body) < length - 8:
            return
        body = body[:-4]  # trailing block length
        if btype == 1:  # Interface Description Block
            linktype = struct.unpack(endian + "H", body[:2])[0]
            resolution = 1e-6
            opts = body[8:]
            while len(opts) >= 4:
                code, olen = struct.unpack(endian + "HH", opts[:4])
                if code == 0:
                    break
                val = opts[4 : 4 + olen]
                if code == 9 and val:  # if_tsresol
                    r = val[0]
                    resolution = 2.0 ** -(r & 0x7F) if r & 0x80 else 10.0**-r
                opts = opts[4 + ((olen + 3) & ~3) :]
            interfaces.append((linktype, resolution))
        elif btype == 6 and len(body) >= 20:  # Enhanced Packet Block
            iface, hi, lo, cap, _orig = struct.unpack(endian + "IIIII", body[:20])
            if iface < len(interfaces):
                linktype, resolution = interfaces[iface]
                yield ((hi << 32) | lo) * resolution, linktype, body[20 : 20 + cap]
        elif btype == 3 and interfaces and len(body) >= 4:  # Simple Packet Block (no timestamp)
            linktype, _ = interfaces[0]
            yield 0.0, linktype, body[4:]


def _ip_payload(linktype: int, frame: bytes) -> tuple[int, bytes] | None:
    """Return (ip_version, ip_packet) for supported link layers."""
    if linktype == LINKTYPE_ETHERNET:
        if len(frame) < 14:
            return None
        ethertype = struct.unpack(">H", frame[12:14])[0]
        offset = 14
        while ethertype in (0x8100, 0x88A8) and len(frame) >= offset + 4:  # VLAN tags
            ethertype = struct.unpack(">H", frame[offset + 2 : offset + 4])[0]
            offset += 4
        pkt = frame[offset:]
    elif linktype == LINKTYPE_LINUX_SLL:
        if len(frame) < 16:
            return None
        ethertype = struct.unpack(">H", frame[14:16])[0]
        pkt = frame[16:]
    elif linktype == LINKTYPE_LINUX_SLL2:
        if len(frame) < 20:
            return None
        ethertype = struct.unpack(">H", frame[0:2])[0]
        pkt = frame[20:]
    elif linktype == LINKTYPE_NULL:
        if len(frame) < 4:
            return None
        family = struct.unpack("<I", frame[:4])[0]
        pkt = frame[4:]
        ethertype = 0x0800 if family == 2 else 0x86DD
    elif linktype in (LINKTYPE_RAW, LINKTYPE_IPV4, LINKTYPE_IPV6):
        if not frame:
            return None
        pkt = frame
        ethertype = 0x0800 if frame[0] >> 4 == 4 else 0x86DD
    else:
        return None
    if ethertype == 0x0800:
        return 4, pkt
    if ethertype == 0x86DD:
        return 6, pkt
    return None


def tcp_segments(path: str | Path) -> Iterator[TcpSegment]:
    with open(path, "rb") as fh:
        for ts, linktype, frame in _frames(fh):
            ip = _ip_payload(linktype, frame)
            if ip is None:
                continue
            version, pkt = ip
            if version == 4:
                if len(pkt) < 20:
                    continue
                ihl = (pkt[0] & 0x0F) * 4
                proto = pkt[9]
                total = struct.unpack(">H", pkt[2:4])[0]
                src, dst = str(ipaddress.IPv4Address(pkt[12:16])), str(ipaddress.IPv4Address(pkt[16:20]))
                frag = struct.unpack(">H", pkt[6:8])[0]
                if frag & 0x1FFF:  # non-first IP fragment: no TCP header here
                    continue
                l4 = pkt[ihl : total if total else len(pkt)]
            else:
                if len(pkt) < 40:
                    continue
                proto = pkt[6]
                plen = struct.unpack(">H", pkt[4:6])[0]
                src, dst = str(ipaddress.IPv6Address(pkt[8:24])), str(ipaddress.IPv6Address(pkt[24:40]))
                l4 = pkt[40 : 40 + plen]
            if proto != 6 or len(l4) < 20:
                continue
            sport, dport, seq, _ack, off_flags = struct.unpack(">HHIIH", l4[:14])
            data_off = (off_flags >> 12) * 4
            yield TcpSegment(ts, src, sport, dst, dport, seq, off_flags & 0x3F, bytes(l4[data_off:]))


@dataclass
class _Stream:
    next_seq: int | None = None
    buffer: bytearray = field(default_factory=bytearray)
    pending: dict[int, bytes] = field(default_factory=dict)
    gaps: int = 0
    resync_bytes: int = 0


@dataclass(slots=True)
class DiameterPacket:
    ts: float
    src: str
    sport: int
    dst: str
    dport: int
    message: Message


@dataclass
class ExtractStats:
    packets: int = 0
    tcp_segments: int = 0
    messages: int = 0
    decode_errors: int = 0
    gaps: int = 0
    resync_bytes: int = 0
    first_ts: float | None = None
    last_ts: float | None = None


def _plausible(buf: bytearray, i: int) -> int:
    """Length of a plausible Diameter message starting at buf[i], or 0."""
    if len(buf) - i < 8:
        return -1  # need more data
    if buf[i] != c.DIAMETER_VERSION:
        return 0
    length = int.from_bytes(buf[i + 1 : i + 4], "big")
    command = int.from_bytes(buf[i + 5 : i + 8], "big")
    flags = buf[i + 4]
    if length < c.HEADER_LENGTH or length > c.MAX_MESSAGE_LENGTH or length % 4 or flags & 0x0F:
        return 0
    if command not in KNOWN_COMMANDS:
        return 0
    return length


def extract_diameter(
    path: str | Path, ports: set[int] | None = None, max_pending: int = 256
) -> tuple[list[DiameterPacket], ExtractStats]:
    ports = ports or {3868}
    stats = ExtractStats()
    streams: dict[tuple[str, int, str, int], _Stream] = {}
    out: list[DiameterPacket] = []
    for seg in tcp_segments(path):
        stats.packets += 1
        if seg.sport not in ports and seg.dport not in ports:
            continue
        stats.tcp_segments += 1
        if seg.ts:
            stats.first_ts = seg.ts if stats.first_ts is None else min(stats.first_ts, seg.ts)
            stats.last_ts = seg.ts if stats.last_ts is None else max(stats.last_ts, seg.ts)
        key = (seg.src, seg.sport, seg.dst, seg.dport)
        st = streams.setdefault(key, _Stream())
        if seg.flags & TCP_SYN:
            st.next_seq = (seg.seq + 1) & 0xFFFFFFFF
            st.buffer.clear()
            st.pending.clear()
            continue
        if not seg.payload:
            continue
        if st.next_seq is None:
            st.next_seq = seg.seq  # capture started mid-stream
        _feed(st, seg.seq, seg.payload, max_pending)
        _drain(st, seg, out, stats)
    for st in streams.values():
        stats.gaps += st.gaps
        stats.resync_bytes += st.resync_bytes
    return out, stats


def _feed(st: _Stream, seq: int, payload: bytes, max_pending: int) -> None:
    if st.next_seq is None:  # set from the SYN or the first segment of the stream
        raise RuntimeError("TCP stream fed before its initial sequence number was known")
    delta = (seq - st.next_seq) & 0xFFFFFFFF
    if delta >= 0x80000000:  # segment starts before next_seq: retransmission or overlap
        overlap = (st.next_seq - seq) & 0xFFFFFFFF
        if overlap >= len(payload):
            return
        payload, seq = payload[overlap:], st.next_seq
        delta = 0
    if delta > 0:
        st.pending.setdefault(seq, payload)
        if len(st.pending) > max_pending:  # lost segment: skip the hole and resync
            st.gaps += 1
            st.buffer.clear()
            st.next_seq = min(st.pending, key=lambda s: (s - st.next_seq) & 0xFFFFFFFF)  # type: ignore[operator]
        else:
            return
    else:
        st.buffer += payload
        st.next_seq = (seq + len(payload)) & 0xFFFFFFFF
    while st.next_seq in st.pending:
        chunk = st.pending.pop(st.next_seq)
        st.buffer += chunk
        st.next_seq = (st.next_seq + len(chunk)) & 0xFFFFFFFF


def _drain(st: _Stream, seg: TcpSegment, out: list[DiameterPacket], stats: ExtractStats) -> None:
    buf = st.buffer
    while buf:
        length = _plausible(buf, 0)
        if length < 0:
            return
        if length == 0:
            nxt = 1
            while nxt < len(buf) and _plausible(buf, nxt) == 0:
                nxt += 1
            st.resync_bytes += nxt
            del buf[:nxt]
            continue
        if len(buf) < length:
            return
        raw = bytes(buf[:length])
        del buf[:length]
        try:
            msg = Message.decode(raw)
        except DiameterDecodeError:
            stats.decode_errors += 1
            continue
        stats.messages += 1
        out.append(DiameterPacket(seg.ts, seg.src, seg.sport, seg.dst, seg.dport, msg))


# ---------------------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------------------
def _checksum(data: bytes) -> int:
    if len(data) % 2:
        data += b"\x00"
    total: int = sum(struct.unpack(f">{len(data) // 2}H", data))
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return ~total & 0xFFFF


class PcapWriter:
    """Writes Ethernet/IPv4/TCP frames for one or more synthetic TCP flows."""

    def __init__(self, path: str | Path, snaplen: int = 262144) -> None:
        self._fh = open(path, "wb")  # noqa: SIM115 - closed in close()
        self._fh.write(struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, snaplen, LINKTYPE_ETHERNET))
        self._seq: dict[tuple[str, int, str, int], int] = {}
        self._ip_id = 0
        self.frames = 0

    def _frame(
        self, ts: float, src: str, sport: int, dst: str, dport: int, flags: int, payload: bytes
    ) -> None:
        key, rkey = (src, sport, dst, dport), (dst, dport, src, sport)
        seq = self._seq.get(key, 1000)
        ack = self._seq.get(rkey, 0)
        tcp_wo_sum = struct.pack(">HHIIBBHHH", sport, dport, seq, ack, 5 << 4, flags, 65535, 0, 0)
        s_ip, d_ip = ipaddress.IPv4Address(src).packed, ipaddress.IPv4Address(dst).packed
        pseudo = s_ip + d_ip + struct.pack(">BBH", 0, 6, len(tcp_wo_sum) + len(payload))
        tcp_sum = _checksum(pseudo + tcp_wo_sum + payload)
        tcp = tcp_wo_sum[:16] + struct.pack(">H", tcp_sum) + tcp_wo_sum[18:]
        self._ip_id = (self._ip_id + 1) & 0xFFFF
        total = 20 + len(tcp) + len(payload)
        ip_wo_sum = struct.pack(">BBHHHBBH4s4s", 0x45, 0, total, self._ip_id, 0x4000, 64, 6, 0, s_ip, d_ip)
        ip = ip_wo_sum[:10] + struct.pack(">H", _checksum(ip_wo_sum)) + ip_wo_sum[12:]
        eth = b"\x02\x00\x00\x00\x00\x02" + b"\x02\x00\x00\x00\x00\x01" + b"\x08\x00"
        frame = eth + ip + tcp + payload
        sec = int(ts)
        self._fh.write(struct.pack("<IIII", sec, int((ts - sec) * 1e6), len(frame), len(frame)))
        self._fh.write(frame)
        self.frames += 1
        advance = len(payload) + (1 if flags & (TCP_SYN | TCP_FIN) else 0)
        self._seq[key] = (seq + advance) & 0xFFFFFFFF

    def handshake(self, ts: float, client: tuple[str, int], server: tuple[str, int]) -> None:
        (cip, cport), (sip, sport) = client, server
        self._frame(ts, cip, cport, sip, sport, TCP_SYN, b"")
        self._frame(ts, sip, sport, cip, cport, TCP_SYN | TCP_ACK, b"")
        self._frame(ts, cip, cport, sip, sport, TCP_ACK, b"")

    def data(self, ts: float, src: tuple[str, int], dst: tuple[str, int], payload: bytes) -> None:
        for i in range(0, len(payload), 65000):
            self._frame(ts, src[0], src[1], dst[0], dst[1], TCP_PSH | TCP_ACK, payload[i : i + 65000])

    def close(self) -> None:
        self._fh.close()
