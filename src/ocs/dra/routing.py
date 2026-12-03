"""Routing decisions of the DRA, kept pure so they are trivially testable."""

from __future__ import annotations

import hashlib

from ocs.diameter import constants as c
from ocs.diameter.codec import Message


def hrw_rank(key: str, peers: list[str]) -> list[str]:
    """Rendezvous (highest random weight) hashing: every DRA replica computes the same order
    without coordination, and removing a peer only moves the keys that peer owned."""

    def score(peer: str) -> int:
        digest = hashlib.blake2b(f"{peer}|{key}".encode(), digest_size=8).digest()
        return int.from_bytes(digest, "big")

    return sorted(peers, key=score, reverse=True)


def routing_key(msg: Message) -> str:
    """Subscriber affinity first: all sessions of one subscriber land on the same OCS node,
    so its balance is touched by one node (no cross-node optimistic-lock contention on hot
    accounts, and consistent balances even with per-node in-memory stores). Falls back to
    Session-Id, then to the End-to-End identifier."""
    for sub in msg.find_all("Subscription-Id"):
        kind, data = sub.get("Subscription-Id-Type"), sub.get("Subscription-Id-Data")
        if data and kind in (c.SubscriptionIdType.END_USER_E164, c.SubscriptionIdType.END_USER_IMSI):
            return f"sub:{data}"
    if msg.session_id:
        return f"sid:{msg.session_id}"
    return f"e2e:{msg.end_to_end}"


def has_loop(msg: Message, own_identity: str) -> bool:
    """RFC 6733 6.1.3: a request carrying our own identity in Route-Record is looping."""
    return any(rr.value == own_identity for rr in msg.find_all("Route-Record"))
