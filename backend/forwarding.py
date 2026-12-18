"""Data-packet forwarding while routing tables are still converging.

A *timeline* is a list of routing-table snapshots, one per time step (a distance-vector
round or a link-state tick): timeline[t] = {router: {dest: {"cost", "next_hop"}}}.
After the last snapshot the tables are assumed to stay as they are.

A packet moves one hop per time step and every router forwards it using its table *at the
moment the packet arrives*. That is exactly how transient loops and black holes appear
during convergence, and why they disappear once routing has settled.
"""
from __future__ import annotations

import heapq
import random

from algorithms import INF

DEFAULT_TTL = 32
OUTCOMES = ("delivered", "looped", "no_route", "link_down")


def forward_packet(timeline: list[dict], adj: dict, src: str, dst: str,
                   start: int = 0, ttl: int = DEFAULT_TTL) -> dict:
    """Follow one packet hop by hop.

    status: delivered | looped (TTL ran out) | no_route (router has no route: black hole)
            | link_down (table still points across a failed link)
    """
    if src not in adj or dst not in adj:
        raise ValueError("Source and destination must be routers in the topology")
    hops = [{"tick": start, "node": src}]
    cur, t, status = src, start, "delivered"
    while cur != dst:
        table = timeline[min(t, len(timeline) - 1)].get(cur, {})
        entry = table.get(dst)
        if entry is None or entry["next_hop"] is None or entry["cost"] >= INF:
            status = "no_route"
            break
        nh = entry["next_hop"]
        if nh not in adj[cur]:
            status = "link_down"
            break
        ttl -= 1
        if ttl <= 0:
            status = "looped"
            break
        cur, t = nh, t + 1
        hops.append({"tick": t, "node": cur})
    visited = [h["node"] for h in hops]
    return {"src": src, "dst": dst, "start": start, "status": status, "hops": hops,
            "revisited": len(set(visited)) != len(visited)}


def _reachable_pairs(adj):
    """Ordered pairs whose shortest path costs less than INF (i.e. routable at all)."""
    pairs = []
    for s in sorted(adj):
        dist, heap = {s: 0}, [(0, s)]
        while heap:
            d, u = heapq.heappop(heap)
            if d > dist[u]:
                continue
            for v, c in adj[u].items():
                if d + c < dist.get(v, INF):
                    dist[v] = d + c
                    heapq.heappush(heap, (d + c, v))
        pairs.extend((s, d) for d in sorted(dist) if d != s)
    return pairs


def traffic_loss(timeline: list[dict], adj: dict, window: int, max_pairs: int = 400,
                 seed: int = 7) -> dict:
    """Inject one packet per (source, destination) pair at every tick 0..window.

    Only pairs that are still routable (cost below INF) after the event are used, so every lost packet is
    caused by routing not having converged yet, not by the network being partitioned.
    Large networks are sampled down to `max_pairs` pairs (seeded, so results repeat).
    """
    pairs = _reachable_pairs(adj)
    sampled = len(pairs) > max_pairs
    if sampled:
        pairs = random.Random(seed).sample(pairs, max_pairs)
    totals = {k: 0 for k in OUTCOMES}
    per_tick = []
    for t in range(window + 1):
        row = {k: 0 for k in OUTCOMES}
        for s, d in pairs:
            row[forward_packet(timeline, adj, s, d, start=t)["status"]] += 1
        for k in OUTCOMES:
            totals[k] += row[k]
        per_tick.append({"tick": t, **row})
    sent = sum(totals.values())
    lost = sent - totals["delivered"]
    return {
        "pairs": len(pairs), "sampled": sampled, "window": window,
        "sent": sent, "lost": lost, "loss_rate": round(lost / sent, 4) if sent else 0.0,
        "totals": totals, "per_tick": per_tick,
    }
