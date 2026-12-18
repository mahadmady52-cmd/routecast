"""A real router that speaks the ROUTECAST protocol over UDP.

Each Router owns a UDP socket and runs its own thread. It exchanges real datagrams
(see packets.py) with its neighbours, so the traffic can be captured in Wireshark.

Two routing protocols are implemented:

* "dv": a RIP-style distance-vector protocol
    - periodic updates every `update_interval` seconds (with jitter, like RIP's 30 s)
    - triggered updates shortly after any route change
    - route timeout (RIP: 180 s) marks a route unreachable; garbage collection
      (RIP: 120 s) then deletes it
    - optional split horizon / poison reverse, and an optional hold-down timer
* "ls": an OSPF-style link-state protocol
    - HELLOs every `hello_interval`; a neighbour is declared dead after `dead_interval`
    - two-way check: a neighbour is adjacent only once it lists us in its HELLO
    - LSAs are flooded reliably: every LSA is acknowledged and retransmitted until it is
    - full LSDB sync when an adjacency comes up; SPF (Dijkstra) after every LSDB change

Links are emulated at the sender: each neighbour link can be cut (both ends notice at once,
like losing carrier), fail silently (packets vanish; only timers notice), drop a fraction
of packets, or add delay.
"""
from __future__ import annotations

import heapq
import queue
import random
import select
import socket
import threading
import time
from dataclasses import dataclass, field

import packets as pk
from algorithms import INF
from linkstate import spf

DV_MODES = ("none", "split", "poison")


@dataclass
class Timers:
    update_interval: float = 2.0     # DV periodic update (RIP: 30 s)
    route_timeout: float = 7.0       # DV route timeout (RIP: 180 s)
    gc_interval: float = 5.0         # DV garbage collection (RIP: 120 s)
    holddown: float = 0.0            # DV hold-down; 0 disables it (IGRP-style: 280 s)
    triggered_delay: float = 0.15    # DV wait before a triggered update (RIP: 1-5 s)
    hello_interval: float = 1.0      # LS HELLO (OSPF: 10 s)
    dead_interval: float = 4.0       # LS dead interval (OSPF: 40 s)
    rxmt_interval: float = 1.0       # LS LSA retransmit (OSPF: 5 s)

    @classmethod
    def from_dict(cls, d: dict | None, speed: float = 1.0) -> "Timers":
        t = cls(**{k: float(v) for k, v in (d or {}).items() if k in cls.__dataclass_fields__})
        if not speed > 0:
            raise ValueError("speed must be positive")
        for k in cls.__dataclass_fields__:
            # A zero interval would make a router send on every loop iteration (a packet storm).
            if not (getattr(t, k) >= 0 if k == "holddown" else getattr(t, k) > 0):
                raise ValueError(f"Timer {k} must be {'zero or more' if k == 'holddown' else 'positive'}")
        for k in cls.__dataclass_fields__:
            setattr(t, k, getattr(t, k) / speed)
        return t


@dataclass
class Link:
    name: str
    addr: tuple
    cost: int
    state: str = "up"        # up | cut | silent
    loss: float = 0.0        # probability a packet is dropped
    delay: float = 0.0       # seconds added to every packet


@dataclass
class Route:
    metric: int
    next_hop: str | None
    advertised: int = 0      # metric the next hop advertised (so cost changes can be applied)
    updated: float = 0.0
    gc_at: float | None = None
    holddown_until: float = 0.0


@dataclass
class Stats:
    tx: dict = field(default_factory=dict)
    rx: dict = field(default_factory=dict)
    tx_bytes: int = 0
    rx_bytes: int = 0
    drops: dict = field(default_factory=dict)

    def as_dict(self):
        return {"tx": dict(self.tx), "rx": dict(self.rx), "tx_bytes": self.tx_bytes,
                "rx_bytes": self.rx_bytes, "drops": dict(self.drops)}


class Router(threading.Thread):
    def __init__(self, name: str, bind: tuple, links: dict[str, Link], protocol: str = "dv",
                 dv_mode: str = "poison", timers: Timers | None = None, emit=None, clock_zero: float | None = None,
                 seed: int | None = None):
        super().__init__(name=f"router-{name}", daemon=True)
        if protocol not in ("dv", "ls"):
            raise ValueError("protocol must be 'dv' or 'ls'")
        if dv_mode not in DV_MODES:
            raise ValueError(f"dv_mode must be one of {DV_MODES}")
        self.rname = name
        self.links = links
        self.protocol = protocol
        self.dv_mode = dv_mode
        self.timers = timers or Timers()
        self._emit = emit or (lambda ev: None)
        self.t0 = clock_zero if clock_zero is not None else time.monotonic()
        self.rng = random.Random(seed)
        self.lock = threading.RLock()
        self.commands: queue.Queue = queue.Queue()
        self.stats = Stats()
        self.seq = 0
        self._halt = threading.Event()
        self._delayed: list = []          # heap of (send_at, counter, bytes, link name, ptype)
        self._counter = 0

        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        if hasattr(socket, "SIO_UDP_CONNRESET"):
            # Windows reports ICMP "port unreachable" as an error on the next recv; ignore it.
            self.sock.ioctl(socket.SIO_UDP_CONNRESET, False)
        self.sock.bind(bind)
        self.sock.setblocking(False)
        self.addr_to_name = {l.addr: n for n, l in links.items()}

        now = self.now()
        # distance vector state
        self.routes: dict[str, Route] = {name: Route(0, name, 0, now)}
        self.next_periodic = now + self.rng.uniform(0, self.timers.update_interval)
        self.triggered_at: float | None = now  # announce ourselves straight away
        # link state state
        self.heard: dict[str, float] = {}     # neighbor -> last HELLO time
        self.two_way: set[str] = set()
        self.adjacent: set[str] = set()
        self.lsdb: dict[str, dict] = {}
        self.own_lsa_seq = 0
        self.rxmt: dict[str, dict] = {n: {} for n in links}  # neighbor -> {(origin, seq): next_send}
        self.next_hello = now
        self.ls_table: dict = {}
        if protocol == "ls":
            self._originate_lsa(reason="startup")

    # ------------------------------------------------------------------ utilities
    def now(self) -> float:
        return time.monotonic() - self.t0

    def emit(self, kind: str, **data):
        self._emit({"t": round(self.now(), 3), "router": self.rname, "kind": kind, **data})

    def _next_seq(self) -> int:
        self.seq = (self.seq + 1) & 0xFFFFFFFF
        return self.seq

    def _send(self, nbr: str, data: bytes, ptype: int, info: dict | None = None):
        link = self.links[nbr]
        tname = pk.TYPE_NAMES[ptype]
        if link.state == "cut":
            self._drop(tname, "link_cut", nbr, info)
            return
        if link.state == "silent":
            self._drop(tname, "link_silent", nbr, info)
            return
        if link.loss and self.rng.random() < link.loss:
            self._drop(tname, "random_loss", nbr, info)
            return
        self.stats.tx[tname] = self.stats.tx.get(tname, 0) + 1
        self.stats.tx_bytes += len(data)
        self.emit("tx", to=nbr, ptype=tname, size=len(data), **(info or {}))
        if link.delay > 0:
            self._counter += 1
            heapq.heappush(self._delayed, (time.monotonic() + link.delay, self._counter, data, nbr))
        else:
            self._sendto(data, link.addr)

    def _sendto(self, data, addr):
        try:
            self.sock.sendto(data, addr)
        except OSError as exc:  # e.g. the neighbour's socket is gone; the link layer shrugs
            self.emit("error", message=f"send to {addr} failed: {exc}")

    def _drop(self, tname, reason, nbr=None, info=None):
        self.stats.drops[reason] = self.stats.drops.get(reason, 0) + 1
        self.emit("drop", ptype=tname, reason=reason, to=nbr,
                  **{k: v for k, v in (info or {}).items() if k in ("origin", "lsa_seq", "packet_id")})
        if tname == "DATA" and info and "packet_id" in info:
            self.emit("data", packet_id=info["packet_id"], status="lost", reason=reason,
                      src=info.get("src"), dst=info.get("dst"), hops=info.get("hops", []))

    def stop(self):
        self._halt.set()

    # ------------------------------------------------------------------ main loop
    def run(self):
        try:
            while not self._halt.is_set():
                try:
                    readable, _, _ = select.select([self.sock], [], [], 0.02)
                except (OSError, ValueError):
                    break
                with self.lock:
                    if readable:
                        self._drain_socket()
                    self._run_commands()
                    self._flush_delayed()
                    self._timers()
        finally:
            self.sock.close()

    def _drain_socket(self):
        for _ in range(256):
            try:
                data, addr = self.sock.recvfrom(65535)
            except BlockingIOError:
                return
            except (ConnectionResetError, OSError):
                return
            self._receive(data, addr)

    def _flush_delayed(self):
        now = time.monotonic()
        while self._delayed and self._delayed[0][0] <= now:
            _, _, data, nbr = heapq.heappop(self._delayed)
            self._sendto(data, self.links[nbr].addr)

    def _run_commands(self):
        while True:
            try:
                fn = self.commands.get_nowait()
            except queue.Empty:
                return
            fn()

    def _timers(self):
        now = self.now()
        if self.protocol == "dv":
            self._dv_timers(now)
        else:
            self._ls_timers(now)

    # ------------------------------------------------------------------ receive path
    def _receive(self, data: bytes, addr):
        try:
            pkt = pk.decode(data)
        except pk.PacketError as exc:
            self._drop("?", "malformed")
            self.emit("error", message=str(exc))
            return
        nbr = pkt["sender"]
        if nbr not in self.links:
            self._drop(pkt["type_name"], "unknown_neighbor")
            return
        if self.links[nbr].state != "up":
            # The far end has not noticed the failure yet; this end refuses the traffic.
            info = ({"packet_id": pkt["packet_id"], "src": pkt["src"], "dst": pkt["dst"], "hops": pkt["hops"]}
                    if pkt["type"] == pk.DATA else None)
            self._drop(pkt["type_name"], "link_" + self.links[nbr].state, nbr, info)
            return
        t = pkt["type_name"]
        self.stats.rx[t] = self.stats.rx.get(t, 0) + 1
        self.stats.rx_bytes += len(data)
        self.emit("rx", frm=nbr, ptype=t, size=len(data))
        if pkt["type"] == pk.DATA:
            self._forward_data(pkt, came_from=nbr)
        elif self.protocol == "dv" and pkt["type"] == pk.DV_UPDATE:
            self._dv_receive(nbr, pkt["entries"])
        elif self.protocol == "ls":
            if pkt["type"] == pk.HELLO:
                self._ls_hello(nbr, pkt)
            elif pkt["type"] == pk.LSA:
                self._ls_receive_lsa(nbr, pkt)
            elif pkt["type"] == pk.LSA_ACK:
                self.rxmt[nbr].pop((pkt["origin"], pkt["lsa_seq"]), None)

    # ------------------------------------------------------------------ distance vector
    def _dv_receive(self, nbr: str, entries):
        now = self.now()
        cost = self.links[nbr].cost
        changed = False
        for dest, adv in entries:
            if dest == self.rname:
                continue
            adv = min(adv, INF)
            new = min(INF, adv + cost)
            cur = self.routes.get(dest)
            if cur is not None and cur.next_hop == nbr:
                # News from our current next hop is always believed, good or bad, except that
                # hold-down ignores a route coming back too soon (the route keeps its garbage timer).
                if cur.metric >= INF and new < INF and now < cur.holddown_until:
                    self.emit("holddown", dest=dest, ignored_from=nbr, cost=new)
                    continue
                if new < INF:
                    cur.updated = now
                    cur.gc_at = None
                cur.advertised = adv
                if new != cur.metric:
                    if new >= INF:
                        self._dv_invalidate(dest, now, why=f"{nbr} says unreachable")
                    else:
                        cur.metric = new
                        self.emit("route", dest=dest, cost=new, next_hop=nbr, why=f"update from {nbr}")
                    changed = True
            elif new < (cur.metric if cur else INF):
                if cur is not None and cur.metric >= INF and now < cur.holddown_until:
                    self.emit("holddown", dest=dest, ignored_from=nbr, cost=new)
                    continue
                self.routes[dest] = Route(new, nbr, adv, now)
                self.emit("route", dest=dest, cost=new, next_hop=nbr, why=f"better path via {nbr}")
                changed = True
        if changed:
            self._dv_trigger()

    def _dv_invalidate(self, dest, now, why):
        r = self.routes[dest]
        r.metric = INF
        r.gc_at = now + self.timers.gc_interval
        r.holddown_until = now + self.timers.holddown
        self.emit("route", dest=dest, cost=INF, next_hop=r.next_hop, why=why)

    def _dv_trigger(self):
        if self.triggered_at is None:
            self.triggered_at = self.now() + self.timers.triggered_delay * self.rng.uniform(0.5, 1.5)

    def _dv_timers(self, now):
        for dest, r in list(self.routes.items()):
            if dest == self.rname:
                continue
            if r.metric < INF and now - r.updated > self.timers.route_timeout:
                self._dv_invalidate(dest, now, why="route timed out")
                self._dv_trigger()
            elif r.metric >= INF and r.gc_at is not None and now >= r.gc_at:
                del self.routes[dest]
                self.emit("route_deleted", dest=dest)
        if self.triggered_at is not None and now >= self.triggered_at:
            self.triggered_at = None
            self._dv_send_all("triggered")
        if now >= self.next_periodic:
            # RIP jitters its timer so routers do not synchronise.
            self.next_periodic = now + self.timers.update_interval * self.rng.uniform(0.85, 1.15)
            self._dv_send_all("periodic")

    def _dv_send_all(self, why):
        for nbr in self.links:
            entries = []
            for dest, r in sorted(self.routes.items()):
                if self.dv_mode != "none" and r.next_hop == nbr and dest != nbr and dest != self.rname:
                    if self.dv_mode == "split":
                        continue
                    entries.append((dest, INF))   # poison reverse
                else:
                    entries.append((dest, min(r.metric, INF)))
            self._send(nbr, pk.encode_dv(self._next_seq(), self.rname, entries), pk.DV_UPDATE,
                       {"why": why, "entries": len(entries)})

    def _dv_link_down(self, nbr):
        now = self.now()
        for dest, r in self.routes.items():
            if r.next_hop == nbr and dest != self.rname and r.metric < INF:
                self._dv_invalidate(dest, now, why=f"link to {nbr} down")
        self._dv_trigger()

    def _dv_cost_change(self, nbr):
        cost = self.links[nbr].cost
        for dest, r in self.routes.items():
            if r.next_hop == nbr and dest != self.rname and r.metric < INF:
                r.metric = min(INF, r.advertised + cost)
                self.emit("route", dest=dest, cost=r.metric, next_hop=nbr, why="link cost changed")
        self._dv_trigger()

    # ------------------------------------------------------------------ link state
    def _ls_timers(self, now):
        for nbr, last in list(self.heard.items()):
            if now - last > self.timers.dead_interval:
                del self.heard[nbr]
                self.emit("neighbor", neighbor=nbr, state="down", why="dead interval expired")
                self._ls_update_adjacency()
        if now >= self.next_hello:
            self.next_hello = now + self.timers.hello_interval
            seen = sorted(self.heard)
            for nbr in self.links:
                self._send(nbr, pk.encode_hello(self._next_seq(), self.rname, seen,
                                                int(self.timers.hello_interval * 1000),
                                                int(self.timers.dead_interval * 1000)), pk.HELLO)
        mono = time.monotonic()
        for nbr, pending in self.rxmt.items():
            if nbr not in self.adjacent:
                pending.clear()
                continue
            for (origin, seq), due in list(pending.items()):
                if mono >= due and origin in self.lsdb and self.lsdb[origin]["seq"] == seq:
                    pending[(origin, seq)] = mono + self.timers.rxmt_interval
                    self._ls_send_lsa(nbr, self.lsdb[origin], retransmit=True)
                elif origin not in self.lsdb or self.lsdb[origin]["seq"] != seq:
                    pending.pop((origin, seq), None)

    def _ls_hello(self, nbr, pkt):
        first = nbr not in self.heard
        self.heard[nbr] = self.now()
        if first:
            self.emit("neighbor", neighbor=nbr, state="init")
        sees_us = self.rname in pkt["neighbors"]
        if sees_us != (nbr in self.two_way) or first:
            self._ls_update_adjacency(hello_from=nbr, sees_us=sees_us)

    def _ls_update_adjacency(self, hello_from=None, sees_us=None):
        if hello_from is not None:
            if sees_us:
                self.two_way.add(hello_from)
            else:
                self.two_way.discard(hello_from)
        self.two_way &= set(self.heard)
        new_adj = {n for n in self.two_way if self.links[n].state == "up"}
        if new_adj != self.adjacent:
            for n in sorted(new_adj - self.adjacent):
                self.emit("neighbor", neighbor=n, state="full")
                for lsa in self.lsdb.values():           # database sync with the new neighbour
                    self._ls_send_lsa(n, lsa, reliable=True)
            for n in sorted(self.adjacent - new_adj):
                self.emit("neighbor", neighbor=n, state="down")
            self.adjacent = new_adj
            self._originate_lsa(reason="adjacency change")

    def _originate_lsa(self, reason):
        self.own_lsa_seq += 1
        links = {n: self.links[n].cost for n in sorted(self.adjacent)}
        lsa = {"origin": self.rname, "seq": self.own_lsa_seq, "links": links}
        self.lsdb[self.rname] = lsa
        self.emit("lsa_originated", seq=self.own_lsa_seq, links=links, why=reason)
        for n in self.adjacent:
            self._ls_send_lsa(n, lsa, reliable=True)
        self._ls_spf()

    def _ls_send_lsa(self, nbr, lsa, reliable=True, retransmit=False):
        data = pk.encode_lsa(self._next_seq(), self.rname, lsa["origin"], lsa["seq"], 0, lsa["links"])
        if reliable and not retransmit:
            self.rxmt[nbr][(lsa["origin"], lsa["seq"])] = time.monotonic() + self.timers.rxmt_interval
        self._send(nbr, data, pk.LSA, {"origin": lsa["origin"], "lsa_seq": lsa["seq"],
                                       "retransmit": retransmit})

    def _ls_receive_lsa(self, nbr, pkt):
        origin, seq = pkt["origin"], pkt["lsa_seq"]
        self._send(nbr, pk.encode_ack(self._next_seq(), self.rname, origin, seq), pk.LSA_ACK,
                   {"origin": origin, "lsa_seq": seq})
        if origin == self.rname:
            mine = self.lsdb[self.rname]
            if seq > self.own_lsa_seq or (seq == self.own_lsa_seq and dict(pkt["links"]) != mine["links"]):
                # A copy of our own LSA from before a restart: outbid it.
                self.own_lsa_seq = seq
                self._originate_lsa(reason="stale self-LSA seen")
            else:
                # Our current LSA (or an older one) echoed back: like OSPF, only acknowledge it.
                self.rxmt[nbr].pop((origin, seq), None)
            return
        have = self.lsdb.get(origin)
        if have is not None and seq == have["seq"]:
            self.rxmt[nbr].pop((origin, seq), None)  # duplicate = implied acknowledgement
        if have is None or seq > have["seq"]:
            self.lsdb[origin] = {"origin": origin, "seq": seq, "links": dict(pkt["links"])}
            self.emit("lsa_installed", origin=origin, seq=seq, frm=nbr)
            for n in self.adjacent:
                if n != nbr:
                    self._ls_send_lsa(n, self.lsdb[origin], reliable=True)
            self._ls_spf()
        elif seq < have["seq"] and nbr in self.adjacent:
            self._ls_send_lsa(nbr, have, reliable=True)  # neighbour is behind: send our newer copy

    def _ls_spf(self):
        nodes = set(self.lsdb) | {n for lsa in self.lsdb.values() for n in lsa["links"]} | {self.rname}
        old = self.ls_table
        self.ls_table = spf(self.lsdb, self.rname, sorted(nodes))
        for d, e in self.ls_table.items():
            o = old.get(d)
            if o is None or (o["cost"], o["next_hop"]) != (e["cost"], e["next_hop"]):
                if d != self.rname:
                    self.emit("route", dest=d, cost=e["cost"], next_hop=e["next_hop"], why="SPF")

    # ------------------------------------------------------------------ data plane
    def _route_for(self, dest):
        if self.protocol == "dv":
            r = self.routes.get(dest)
            return (r.metric, r.next_hop) if r else (INF, None)
        e = self.ls_table.get(dest)
        return (e["cost"], e["next_hop"]) if e else (INF, None)

    def _forward_data(self, pkt, came_from=None):
        hops = pkt["hops"] + [self.rname]
        if pkt["dst"] == self.rname:
            self.emit("data", packet_id=pkt["packet_id"], status="delivered", src=pkt["src"],
                      dst=pkt["dst"], hops=hops)
            return
        metric, nh = self._route_for(pkt["dst"])
        if nh is None or metric >= INF or nh == self.rname:
            self.emit("data", packet_id=pkt["packet_id"], status="no_route", src=pkt["src"], dst=pkt["dst"], hops=hops)
            return
        ttl = pkt["ttl"] - 1
        if ttl <= 0:
            self.emit("data", packet_id=pkt["packet_id"], status="ttl_expired", src=pkt["src"], dst=pkt["dst"], hops=hops)
            return
        if self.links[nh].state == "cut":
            self.emit("data", packet_id=pkt["packet_id"], status="link_down", src=pkt["src"], dst=pkt["dst"], hops=hops)
            return
        data = pk.encode_data(self._next_seq(), self.rname, pkt["src"], pkt["dst"], ttl, pkt["packet_id"], hops)
        self._send(nh, data, pk.DATA, {"packet_id": pkt["packet_id"], "src": pkt["src"], "dst": pkt["dst"], "hops": hops})

    # ------------------------------------------------------------------ control (thread-safe)
    def call(self, fn):
        """Run fn inside the router thread (between packets)."""
        self.commands.put(fn)

    def set_link(self, nbr, state=None, cost=None, loss=None, delay=None):
        def apply():
            link = self.links[nbr]
            old_state, old_cost = link.state, link.cost
            if loss is not None:
                link.loss = max(0.0, min(1.0, float(loss)))
            if delay is not None:
                link.delay = max(0.0, float(delay))
            if state is not None:
                link.state = state
            if cost is not None:
                link.cost = int(cost)
            if link.state == "cut" and old_state != "cut":
                # Carrier loss: this router notices immediately.
                self.emit("link", neighbor=nbr, state="cut")
                if self.protocol == "dv":
                    self._dv_link_down(nbr)
                else:
                    self.heard.pop(nbr, None)
                    self._ls_update_adjacency()
            elif link.state == "up" and old_state != "up":
                self.emit("link", neighbor=nbr, state="up")
                if self.protocol == "dv":
                    self._dv_trigger()
                else:
                    self.next_hello = self.now()
            elif link.state == "silent" and old_state != "silent":
                self.emit("link", neighbor=nbr, state="silent")   # nobody is told
            if cost is not None and cost != old_cost:
                if self.protocol == "dv":
                    self._dv_cost_change(nbr)
                elif nbr in self.adjacent:
                    self._originate_lsa(reason=f"cost to {nbr} changed")
        self.call(apply)

    def send_data(self, dst, packet_id, ttl=32):
        def apply():
            self.emit("data", packet_id=packet_id, status="sent", src=self.rname, dst=dst, hops=[])
            self._forward_data({"src": self.rname, "dst": dst, "ttl": ttl + 1, "packet_id": packet_id, "hops": []})
        self.call(apply)

    def snapshot(self) -> dict:
        with self.lock:
            if self.protocol == "dv":
                table = {d: {"cost": r.metric, "next_hop": r.next_hop if r.metric < INF else None}
                         for d, r in self.routes.items()}
                extra = {"timers": {d: {"age": round(self.now() - r.updated, 1),
                                        "gc_in": round(r.gc_at - self.now(), 1) if r.gc_at else None,
                                        "holddown": r.metric >= INF and self.now() < r.holddown_until}
                                    for d, r in self.routes.items() if d != self.rname}}
            else:
                table = {d: dict(e) for d, e in self.ls_table.items()}
                extra = {"adjacent": sorted(self.adjacent),
                         "lsdb": {o: {"seq": l["seq"], "links": dict(l["links"])} for o, l in self.lsdb.items()}}
            return {"table": table, "stats": self.stats.as_dict(),
                    "links": {n: {"state": l.state, "cost": l.cost, "loss": l.loss, "delay": l.delay}
                              for n, l in self.links.items()}, **extra}
