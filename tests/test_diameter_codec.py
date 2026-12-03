import contextlib
import ipaddress
import random
import unittest
from datetime import UTC, datetime

from ocs.diameter import constants as c
from ocs.diameter.codec import (
    Avp,
    DiameterDecodeError,
    Message,
    avp,
    datetime_to_ntp,
    ntp_to_datetime,
    peek_length,
    render,
)


def sample_ccr() -> Message:
    msg = Message.request(c.Command.CREDIT_CONTROL, c.Application.CREDIT_CONTROL)
    msg.hop_by_hop, msg.end_to_end = 0x11223344, 0x55667788
    msg.add("Session-Id", "pgw.lab;1;2")
    msg.add("Origin-Host", "pgw.lab")
    msg.add("Origin-Realm", "lab")
    msg.add("Destination-Realm", "ocs.lab")
    msg.add("Auth-Application-Id", 4)
    msg.add("Service-Context-Id", c.SERVICE_CONTEXT_PS)
    msg.add("CC-Request-Type", c.CCRequestType.INITIAL_REQUEST)
    msg.add("CC-Request-Number", 0)
    msg.add("Event-Timestamp", datetime(2026, 11, 30, 12, 0, tzinfo=UTC))
    msg.append(
        avp(
            "Subscription-Id",
            [
                avp("Subscription-Id-Type", c.SubscriptionIdType.END_USER_E164),
                avp("Subscription-Id-Data", "5511990000001"),
            ],
        ),
        avp(
            "Multiple-Services-Credit-Control",
            [
                avp("Requested-Service-Unit", [avp("CC-Total-Octets", 10 * 1024 * 1024)]),
                avp("Rating-Group", 100),
            ],
        ),
        avp("Service-Information", [avp("PS-Information", [avp("3GPP-SGSN-MCC-MNC", "00101")])]),
    )
    return msg


class HeaderTests(unittest.TestCase):
    def test_header_layout_matches_rfc6733(self) -> None:
        raw = sample_ccr().encode()
        self.assertEqual(raw[0], 1)  # version
        self.assertEqual(int.from_bytes(raw[1:4], "big"), len(raw))  # 24-bit length
        self.assertEqual(raw[4], c.FLAG_REQUEST | c.FLAG_PROXIABLE)
        self.assertEqual(int.from_bytes(raw[5:8], "big"), 272)
        self.assertEqual(int.from_bytes(raw[8:12], "big"), 4)
        self.assertEqual(raw[12:16], bytes.fromhex("11223344"))
        self.assertEqual(raw[16:20], bytes.fromhex("55667788"))
        self.assertEqual(len(raw) % 4, 0)
        self.assertEqual(peek_length(raw[:4]), len(raw))

    def test_known_wire_bytes_for_session_id(self) -> None:
        # Session-Id "abc": code 263, M flag, length 8+3=11, padded to 12.
        self.assertEqual(avp("Session-Id", "abc").encode(), bytes.fromhex("00000107 4000000b 61626300"))

    def test_vendor_avp_has_v_flag_and_vendor_id(self) -> None:
        raw = avp("Reporting-Reason", c.ReportingReason.QUOTA_EXHAUSTED).encode()
        self.assertEqual(int.from_bytes(raw[0:4], "big"), 872)
        self.assertEqual(raw[4], c.AVP_FLAG_VENDOR | c.AVP_FLAG_MANDATORY)
        self.assertEqual(int.from_bytes(raw[5:8], "big"), 16)
        self.assertEqual(int.from_bytes(raw[8:12], "big"), c.VENDOR_3GPP)
        self.assertEqual(int.from_bytes(raw[12:16], "big"), 3)


class RoundTripTests(unittest.TestCase):
    def test_ccr_round_trip(self) -> None:
        msg = sample_ccr()
        decoded = Message.decode(msg.encode())
        self.assertEqual(decoded.encode(), msg.encode())
        self.assertEqual(decoded.name, "CCR")
        self.assertEqual(decoded.session_id, "pgw.lab;1;2")
        self.assertIs(decoded.get("CC-Request-Type"), c.CCRequestType.INITIAL_REQUEST)
        mscc = decoded.find("Multiple-Services-Credit-Control")
        assert mscc is not None
        self.assertEqual(mscc.get("Rating-Group"), 100)
        rsu = mscc.find("Requested-Service-Unit")
        assert rsu is not None
        self.assertEqual(rsu.get("CC-Total-Octets"), 10 * 1024 * 1024)
        ps = decoded.find("Service-Information").find("PS-Information")  # type: ignore[union-attr]
        self.assertEqual(ps.get("3GPP-SGSN-MCC-MNC"), "00101")  # type: ignore[union-attr]

    def test_all_scalar_types(self) -> None:
        values = {
            "Host-IP-Address": ipaddress.ip_address("10.1.2.3"),
            "Validity-Time": 4_000_000_000,
            "CC-Total-Octets": 2**63 + 5,
            "Value-Digits": -123456789012,
            "Exponent": -6,
            "Event-Timestamp": datetime(2040, 1, 1, tzinfo=UTC),  # NTP era 1
        }
        for name, value in values.items():
            with self.subTest(name=name):
                decoded = Message.decode(Message(command_code=272, avps=[avp(name, value)]).encode())
                self.assertEqual(decoded.get(name), value)

    def test_ipv6_address(self) -> None:
        addr = ipaddress.ip_address("2001:db8::1")
        decoded = Message.decode(Message(command_code=257, avps=[avp("Host-IP-Address", addr)]).encode())
        self.assertEqual(decoded.get("Host-IP-Address"), addr)

    def test_unknown_avp_is_preserved_byte_for_byte(self) -> None:
        unknown = Avp(code=99999, value=b"\x01\x02\x03", vendor=12345, flags=0)
        msg = Message(command_code=272, avps=[unknown, avp("Session-Id", "x")])
        decoded = Message.decode(msg.encode())
        self.assertEqual(decoded.avps[0].value, b"\x01\x02\x03")
        self.assertEqual(decoded.avps[0].vendor, 12345)
        self.assertEqual(decoded.avps[0].name, "AVP-99999@12345")
        self.assertEqual(decoded.encode(), msg.encode())

    def test_unknown_enum_value_kept_as_int(self) -> None:
        msg = Message(command_code=272, avps=[avp("CC-Request-Type", 9)])
        self.assertEqual(Message.decode(msg.encode()).get("CC-Request-Type"), 9)

    def test_answer_copies_identifiers_and_session(self) -> None:
        req = sample_ccr()
        ans = req.answer()
        self.assertFalse(ans.is_request)
        self.assertTrue(ans.is_proxiable)
        self.assertEqual((ans.hop_by_hop, ans.end_to_end), (req.hop_by_hop, req.end_to_end))
        self.assertEqual(ans.avps[0].name, "Session-Id")
        self.assertEqual(ans.name, "CCA")

    def test_render_is_readable(self) -> None:
        text = render(sample_ccr())
        self.assertIn("CC-Request-Type: INITIAL_REQUEST (1)", text)
        self.assertIn("    CC-Total-Octets: 10485760", text)


class NtpTests(unittest.TestCase):
    def test_ntp_eras(self) -> None:
        for dt in (
            datetime(1999, 5, 1, tzinfo=UTC),
            datetime(2036, 2, 8, tzinfo=UTC),
            datetime(2100, 1, 1, tzinfo=UTC),
        ):
            self.assertEqual(ntp_to_datetime(datetime_to_ntp(dt)), dt)


class MalformedInputTests(unittest.TestCase):
    def test_rejects_bad_version_and_lengths(self) -> None:
        raw = bytearray(sample_ccr().encode())
        bad_version = bytes([2]) + raw[1:]
        with self.assertRaises(DiameterDecodeError):
            Message.decode(bad_version)
        with self.assertRaises(DiameterDecodeError):
            Message.decode(bytes(raw[:19]))
        truncated = bytes(raw[:-4])
        with self.assertRaises(DiameterDecodeError):
            Message.decode(truncated)

    def test_avp_length_overflowing_message_is_rejected(self) -> None:
        raw = bytearray(sample_ccr().encode())
        raw[20 + 5 : 20 + 8] = (0xFFFFF0).to_bytes(3, "big")  # first AVP claims a huge length
        with self.assertRaises(DiameterDecodeError):
            Message.decode(bytes(raw))

    def test_fuzz_decoder_only_raises_decode_error(self) -> None:
        """Mutate valid messages at random: decode either succeeds or raises DiameterDecodeError."""
        rng = random.Random(6733)
        base = sample_ccr().encode()
        for _ in range(3000):
            data = bytearray(base)
            for _ in range(rng.randint(1, 8)):
                data[rng.randrange(len(data))] = rng.randrange(256)
            if rng.random() < 0.3:
                data = data[: rng.randrange(len(data))]
            with contextlib.suppress(DiameterDecodeError):
                Message.decode(bytes(data))

    def test_fuzz_random_bytes(self) -> None:
        rng = random.Random(4006)
        for _ in range(2000):
            data = bytes(rng.randrange(256) for _ in range(rng.randrange(0, 96)))
            with contextlib.suppress(DiameterDecodeError):
                Message.decode(data)


if __name__ == "__main__":
    unittest.main()
