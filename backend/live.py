"""Runs a whole network of emulated routers (emulator.Router) on this machine.

Every router is a thread with its own UDP socket on 127.0.0.1 (ports base_port, base_port+1,
...). The controller injects events (cut a link, kill a router, add loss...), collects the
routers' event logs for the UI, and measures how long the network really takes, in seconds,
to converge after each event by comparing every router's table with Dijkstra on the
network as it now is.
"""
from __future__ import annotations

import collections
import itertools
import threading
import time

import algorithms as alg
import packets as pk
from emulator import Link, Router, Timers

MAX_EVENTS = 20000
LIVE_MAX_ROUTERS = 40


class LiveNetwork:
    def __init__(self, topology: dict, protocol: str = "dv", dv_mode: str = "poison",
                 timers: dict | None = None, speed: float = 1.0, base_port: int = 5200,
                 host: str = "127.0.0.1", seed: int | None = None):
        self.adj = alg.build_adj(topology)
        _check_names(self.adj)
        if not 2 <= len(self.adj) <= LIVE_MAX_ROUTERS:
            raise ValueError(f"Live mode supports 2 to {LIVE_MAX_ROUTERS} routers")
        if not 1024 <= base_port <= 65000:
            raise ValueError("base_port must be between 1024 and 65000")
        self.topology = topology
        self.protocol = protocol
        self.dv_mode = dv_mode
        self.timers = Timers.from_dict(timers, speed)
        self.host = host
        self.seed = seed
        self.ports = {n: base_port + i for i, n in enumerate(self.adj)}
        self.link_state = {frozenset((a, b)): {"state": "up", "cost": c, "loss": 0.0, "delay": 0.0}
                           for a in self.adj for b, c in self.adj[a].items()}
        self.alive = {n: True for n in self.adj}
        self.routers: dict[str, Router] = {}
        self.events: collections.deque = collections.deque(maxlen=MAX_EVENTS)
        self.event_seq = itertools.count(1)
        self.ev_lock = threading.Lock()
        self.t0 = time.monotonic()
        self.measurements: list[dict] = []
        self.pending: dict | None = None
        self.m_lock = threading.Lock()   # the monitor and API threads both touch `pending`
        self.last_route_change = 0.0
        self.packet_ids = itertools.count(1)
        self._stop = threading.Event()
        self._monitor = threading.Thread(target=self._watch, name="live-monitor", daemon=True)
        self.started = False

    # ------------------------------------------------------------------ lifecycle
    def start(self):
        try:
            for i, n in enumerate(self.adj):
                self.routers[n] = self._make_router(n, i)
        except OSError as exc:
            self.stop()
            raise ValueError(f"Could not open UDP port for a router ({exc}). Is another live network running?") from exc
        for r in self.routers.values():
            r.start()
        self.started = True
        self._begin_measurement("network started")
        self._monitor.start()

    def _make_router(self, n, i):
        links = {}
        for nbr, cost in self.adj[n].items():
            ls = self.link_state[frozenset((n, nbr))]
            links[nbr] = Link(nbr, (self.host, self.ports[nbr]), ls["cost"], ls["state"], ls["loss"], ls["delay"])
        seed = None if self.seed is None else self.seed * 1000 + i
        return Router(n, (self.host, self.ports[n]), links, self.protocol, self.dv_mode, self.timers,
                      emit=self._record, clock_zero=self.t0, seed=seed)

    def stop(self):
        self._stop.set()
        for r in self.routers.values():
            r.stop()
        for r in self.routers.values():
            if r.is_alive():
                r.join(timeout=1.0)

    def now(self):
        return time.monotonic() - self.t0

    # ------------------------------------------------------------------ events
    def _record(self, ev):
        with self.ev_lock:
            ev["id"] = next(self.event_seq)
            self.events.append(ev)
            if ev["kind"] in ("route", "route_deleted"):
                self.last_route_change = max(self.last_route_change, ev["t"])

    def events_since(self, cursor: int, limit: int = 2000, include_hello: bool = True):
        with self.ev_lock:
            out = [e for e in self.events if e["id"] > cursor]
        if not include_hello:
            out = [e for e in out if e.get("ptype") not in ("HELLO", "LSA_ACK")]
        new_cursor = out[-1]["id"] if out else cursor
        if len(out) > limit:
            out = out[-limit:]
        return out, new_cursor

    # ------------------------------------------------------------------ convergence measurement
    def effective_topology(self) -> dict:
        """The network as it physically is now: dead routers and failed links removed."""
        nodes = [n for n in self.adj if self.alive[n]]
        edges = []
        for key, ls in self.link_state.items():
            a, b = sorted(key)
            if ls["state"] == "up" and self.alive[a] and self.alive[b]:
                edges.append({"source": a, "target": b, "cost": ls["cost"]})
        return {"nodes": nodes, "edges": edges}

    def _converged(self) -> bool:
        topo = self.effective_topology()
        for n in topo["nodes"]:
            truth = alg.dijkstra(topo, n)["dist"]
            table = self.routers[n].snapshot()["table"]
            for d in topo["nodes"]:
                want = truth[d] if truth[d] is not None and truth[d] < alg.INF else alg.INF
                have = table.get(d, {"cost": alg.INF})["cost"]
                if have != want:
                    return False
        return True

    def _begin_measurement(self, label):
        with self.m_lock:
            self._begin_measurement_locked(label)

    def _begin_measurement_locked(self, label):
        if self.pending is not None:
            self.pending["status"] = "superseded"
            self.pending["ended"] = round(self.now(), 3)
        self.last_route_change = self.now()
        self.pending = {"event": label, "started": round(self.now(), 3), "status": "converging",
                        "ended": None, "seconds": None}
        self.measurements.append(self.pending)
        self._record({"t": self.pending["started"], "router": "*", "kind": "event", "label": label})

    def _watch(self):
        while not self._stop.wait(0.1):
            p = self.pending
            if p is None:
                continue
            try:
                converged = self._converged()
            except Exception as exc:  # a router may be mid-restart; try again next tick
                self._record({"t": round(self.now(), 3), "router": "*", "kind": "error", "message": str(exc)})
                continue
            with self.m_lock:
                # A new event may have started while we were checking; then this result is stale.
                if converged and self.pending is p:
                    # The monitor only looks every 100 ms; the network actually converged at
                    # the last routing-table change, which the routers timestamped themselves.
                    p["ended"] = round(max(p["started"], min(self.last_route_change, self.now())), 3)
                    p["seconds"] = round(p["ended"] - p["started"], 3)
                    p["status"] = "converged"
                    self.pending = None
                    self._record({"t": p["ended"], "router": "*", "kind": "converged",
                                  "label": p["event"], "seconds": p["seconds"]})

    # ------------------------------------------------------------------ commands
    def _link(self, a, b):
        key = frozenset((a, b))
        if key not in self.link_state:
            raise ValueError(f"There is no link {a}-{b}")
        return key

    def set_link(self, a: str, b: str, state: str | None = None, cost: int | None = None,
                 loss: float | None = None, delay_ms: float | None = None):
        key = self._link(a, b)
        ls = self.link_state[key]
        if state is not None and state not in ("up", "cut", "silent"):
            raise ValueError("Link state must be up, cut or silent")
        if cost is not None and not (isinstance(cost, int) and 1 <= cost < alg.INF):
            raise ValueError(f"Cost must be an integer from 1 to {alg.INF - 1}")
        if loss is not None and not 0 <= loss <= 1:
            raise ValueError("Loss must be between 0 and 1")
        if delay_ms is not None and not 0 <= delay_ms <= 5000:
            raise ValueError("Delay must be between 0 and 5000 ms")
        changes_routing = (state is not None and state != ls["state"]) or (cost is not None and cost != ls["cost"])
        if state is not None:
            ls["state"] = state
        if cost is not None:
            ls["cost"] = cost
        if loss is not None:
            ls["loss"] = loss
        if delay_ms is not None:
            ls["delay"] = delay_ms / 1000
        if changes_routing:
            what = {"cut": "cut", "silent": "failed silently", "up": "restored"}.get(state, "")
            label = f"link {a}-{b} " + (what if state else f"cost -> {cost}")
            self._begin_measurement(label)
        for x, y in ((a, b), (b, a)):
            if self.alive[x]:
                self.routers[x].set_link(y, state=state, cost=cost, loss=loss,
                                         delay=None if delay_ms is None else delay_ms / 1000)

    def kill_router(self, n: str):
        if n not in self.routers:
            raise ValueError(f"Unknown router {n}")
        if not self.alive[n]:
            raise ValueError(f"Router {n} is already down")
        self.alive[n] = False
        self._begin_measurement(f"router {n} crashed")
        self.routers[n].stop()
        self.routers[n].join(timeout=1.0)

    def revive_router(self, n: str):
        if n not in self.routers:
            raise ValueError(f"Unknown router {n}")
        if self.alive[n]:
            raise ValueError(f"Router {n} is already running")
        r = self._make_router(n, list(self.adj).index(n))
        self.routers[n] = r
        self.alive[n] = True
        self._begin_measurement(f"router {n} restarted")
        r.start()

    def send_data(self, src: str, dst: str) -> int:
        if src not in self.routers or dst not in self.routers:
            raise ValueError("Unknown router")
        if not self.alive[src]:
            raise ValueError(f"Router {src} is down")
        pid = next(self.packet_ids)
        self.routers[src].send_data(dst, pid)
        return pid

    # ------------------------------------------------------------------ state for the UI
    def snapshot(self) -> dict:
        routers = {}
        for n, r in self.routers.items():
            if self.alive[n]:
                routers[n] = {"alive": True, "port": self.ports[n], **r.snapshot()}
            else:
                routers[n] = {"alive": False, "port": self.ports[n]}
        totals = {"tx_packets": 0, "tx_bytes": 0, "by_type": {}}
        for r in routers.values():
            st = r.get("stats")
            if not st:
                continue
            totals["tx_bytes"] += st["tx_bytes"]
            for t, c in st["tx"].items():
                totals["tx_packets"] += c
                totals["by_type"][t] = totals["by_type"].get(t, 0) + c
        return {
            "t": round(self.now(), 3),
            "protocol": self.protocol, "dv_mode": self.dv_mode,
            "timers": self.timers.__dict__,
            "host": self.host, "infinity": alg.INF,
            "routers": routers,
            "links": [{"source": sorted(k)[0], "target": sorted(k)[1], **v} for k, v in self.link_state.items()],
            "measurements": self.measurements[-50:],
            "converging": self.pending is not None,
            "totals": totals,
        }


def router_config(topology: dict, hosts: dict | None = None, base_port: int = 5200,
                  protocol: str = "dv", dv_mode: str = "poison", timers: dict | None = None) -> dict:
    """A config file for running each router as its own process, even on different machines
    (see router_node.py). `hosts` maps router -> IP address; default is localhost."""
    adj = alg.build_adj(topology)
    _check_names(adj)
    hosts = hosts or {}
    return {
        "protocol": protocol, "dv_mode": dv_mode, "timers": timers or {},
        "routers": {n: {"host": hosts.get(n, "127.0.0.1"), "port": base_port + i} for i, n in enumerate(adj)},
        "links": topology["edges"],
    }


def _check_names(adj):
    """Router names go on the wire, so they must fit the 8-byte field (see packets.py)."""
    for n in adj:
        if not isinstance(n, str) or not n.isascii() or not 1 <= len(n) <= 8:
            raise ValueError(f"Router name {n!r} must be 1-8 ASCII characters for live mode")
