"""ROUTECAST wire format.

One binary format is shared by the live UDP emulator (real datagrams), the simulators
(so their byte counts match what is actually sent) and the Wireshark dissector
(wireshark/routecast.lua). All integers are big-endian (network byte order).

Common header, 16 bytes:
    magic "RC" (2) | version (1) | type (1) | sequence (4) | sender router name (8)

Payloads:
    HELLO      hello_interval_ms (2) | dead_interval_ms (4) | count (2) | count x neighbor name (8)
    DV_UPDATE  count (2) | count x [destination (8) | metric (2)]
    LSA        origin (8) | lsa_seq (4) | age_s (2) | count (2) | count x [neighbor (8) | cost (2)]
    LSA_ACK    origin (8) | lsa_seq (4)
    DATA       src (8) | dst (8) | ttl (1) | packet_id (4) | count (1) | count x hop name (8)

Router names are 1-8 ASCII characters, padded with NUL bytes on the wire.
"""
from __future__ import annotations

import struct

MAGIC = b"RC"
VERSION = 1

HELLO, DV_UPDATE, LSA, LSA_ACK, DATA = 1, 2, 3, 4, 5
TYPE_NAMES = {HELLO: "HELLO", DV_UPDATE: "DV_UPDATE", LSA: "LSA", LSA_ACK: "LSA_ACK", DATA: "DATA"}

_HEADER = struct.Struct("!2sBBI8s")
_NAME = struct.Struct("!8s")
_ENTRY = struct.Struct("!8sH")  # DV entry and LSA link share the same layout
_HELLO = struct.Struct("!HIH")
_LSA = struct.Struct("!8sIHH")
_ACK = struct.Struct("!8sI")
_DATA = struct.Struct("!8s8sBIB")

HEADER_SIZE = _HEADER.size  # 16
MAX_RECORDED_HOPS = 64


class PacketError(ValueError):
    """Raised for datagrams that are not valid ROUTECAST packets."""


def _name(s: str) -> bytes:
    raw = s.encode("ascii")
    if not 1 <= len(raw) <= 8:
        raise PacketError(f"Router name {s!r} must be 1-8 ASCII characters")
    return raw


def _unname(b: bytes) -> str:
    return b.rstrip(b"\0").decode("ascii", errors="replace")


def _header(ptype: int, seq: int, sender: str) -> bytes:
    return _HEADER.pack(MAGIC, VERSION, ptype, seq & 0xFFFFFFFF, _name(sender))


# --------------------------------------------------------------------------- #
# Encoders
# --------------------------------------------------------------------------- #
def encode_hello(seq: int, sender: str, neighbors_seen: list[str],
                 hello_ms: int, dead_ms: int) -> bytes:
    body = _HELLO.pack(min(hello_ms, 0xFFFF), dead_ms, len(neighbors_seen))
    body += b"".join(_NAME.pack(_name(n)) for n in neighbors_seen)
    return _header(HELLO, seq, sender) + body


def encode_dv(seq: int, sender: str, entries: list[tuple[str, int]]) -> bytes:
    body = struct.pack("!H", len(entries))
    body += b"".join(_ENTRY.pack(_name(d), m) for d, m in entries)
    return _header(DV_UPDATE, seq, sender) + body


def encode_lsa(seq: int, sender: str, origin: str, lsa_seq: int, age: int,
               links: dict[str, int]) -> bytes:
    body = _LSA.pack(_name(origin), lsa_seq, min(age, 0xFFFF), len(links))
    body += b"".join(_ENTRY.pack(_name(n), c) for n, c in sorted(links.items()))
    return _header(LSA, seq, sender) + body


def encode_ack(seq: int, sender: str, origin: str, lsa_seq: int) -> bytes:
    return _header(LSA_ACK, seq, sender) + _ACK.pack(_name(origin), lsa_seq)


def encode_data(seq: int, sender: str, src: str, dst: str, ttl: int, packet_id: int,
                hops: list[str]) -> bytes:
    hops = hops[-MAX_RECORDED_HOPS:]
    body = _DATA.pack(_name(src), _name(dst), ttl, packet_id, len(hops))
    body += b"".join(_NAME.pack(_name(h)) for h in hops)
    return _header(DATA, seq, sender) + body


# --------------------------------------------------------------------------- #
# Decoder
# --------------------------------------------------------------------------- #
def decode(data: bytes) -> dict:
    """Parse a datagram into a dict. Raises PacketError if it is malformed."""
    if len(data) < HEADER_SIZE:
        raise PacketError("Datagram shorter than the ROUTECAST header")
    magic, version, ptype, seq, sender = _HEADER.unpack_from(data)
    if magic != MAGIC or version != VERSION:
        raise PacketError("Not a ROUTECAST packet (bad magic or version)")
    if ptype not in TYPE_NAMES:
        raise PacketError(f"Unknown packet type {ptype}")
    out = {"type": ptype, "type_name": TYPE_NAMES[ptype], "seq": seq,
           "sender": _unname(sender), "size": len(data)}
    off = HEADER_SIZE
    try:
        if ptype == HELLO:
            hello_ms, dead_ms, count = _HELLO.unpack_from(data, off)
            off += _HELLO.size
            out.update(hello_ms=hello_ms, dead_ms=dead_ms,
                       neighbors=[_unname(_NAME.unpack_from(data, off + i * 8)[0]) for i in range(count)])
            off += count * 8
        elif ptype == DV_UPDATE:
            (count,) = struct.unpack_from("!H", data, off)
            off += 2
            entries = []
            for _ in range(count):
                d, m = _ENTRY.unpack_from(data, off)
                off += _ENTRY.size
                entries.append((_unname(d), m))
            out["entries"] = entries
        elif ptype == LSA:
            origin, lsa_seq, age, count = _LSA.unpack_from(data, off)
            off += _LSA.size
            links = {}
            for _ in range(count):
                n, c = _ENTRY.unpack_from(data, off)
                off += _ENTRY.size
                links[_unname(n)] = c
            out.update(origin=_unname(origin), lsa_seq=lsa_seq, age=age, links=links)
        elif ptype == LSA_ACK:
            origin, lsa_seq = _ACK.unpack_from(data, off)
            off += _ACK.size
            out.update(origin=_unname(origin), lsa_seq=lsa_seq)
        elif ptype == DATA:
            src, dst, ttl, pid, count = _DATA.unpack_from(data, off)
            off += _DATA.size
            hops = [_unname(_NAME.unpack_from(data, off + i * 8)[0]) for i in range(count)]
            off += count * 8
            out.update(src=_unname(src), dst=_unname(dst), ttl=ttl, packet_id=pid, hops=hops)
    except struct.error as exc:
        raise PacketError(f"Truncated {TYPE_NAMES[ptype]} packet") from exc
    if off != len(data):
        raise PacketError(f"{TYPE_NAMES[ptype]} packet has {len(data) - off} trailing bytes")
    return out


# --------------------------------------------------------------------------- #
# Sizes (used by the simulators to report bytes on the wire)
# --------------------------------------------------------------------------- #
def dv_size(entries: int) -> int:
    return HEADER_SIZE + 2 + entries * _ENTRY.size


def lsa_size(links: int) -> int:
    return HEADER_SIZE + _LSA.size + links * _ENTRY.size


ACK_SIZE = HEADER_SIZE + _ACK.size
