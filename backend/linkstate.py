"""Link-state routing (OSPF-style) with explicit LSA flooding.

The simulation runs in *ticks*: one tick is one link traversal, the same time unit as one
distance-vector round, so the two protocols can be compared directly.

Model (a simplified OSPF):
  * every router originates a link-state advertisement (LSA) listing its links and costs,
    stamped with a sequence number;
  * a router that receives an LSA newer than the copy in its link-state database (LSDB)
    installs it, acknowledges it, and floods it out of every other interface;
  * an older or duplicate LSA is only acknowledged;
  * whenever its LSDB changes, a router reruns Dijkstra (SPF) over the LSDB. A link is used
    only if *both* ends advertise it (OSPF's two-way check), so a failure takes effect as soon
    as either end's new LSA arrives.
"""
from __future__ import annotations

import copy
import heapq

from algorithms import INF, apply_change, build_adj
from packets import ACK_SIZE, lsa_size


def spf(lsdb: dict, root: str, nodes: list[str]) -> dict:
    """Shortest paths from `root` using only what is in its LSDB.

    lsdb = {origin: {"seq": int, "links": {neighbor: cost}}}
    Returns a routing table {dest: {"cost": c, "next_hop": n}} covering `nodes`.
    """
    def two_way(u, v):
        return v in lsdb and u in lsdb[v]["links"]

    dist = {root: 0}
    first: dict[str, str] = {root: root}
    heap = [(0, root)]
    done = set()
    while heap:
        d, u = heapq.heappop(heap)
        if u in done:
            continue
        done.add(u)
        if u not in lsdb:
            continue
        for v, c in sorted(lsdb[u]["links"].items()):
            if v in done or not two_way(u, v):
                continue
            nd = d + c
            if v not in dist or nd < dist[v]:
                dist[v] = nd
                first[v] = v if u == root else first[u]
                heapq.heappush(heap, (nd, v))
    table = {}
    for n in nodes:
        if n == root:
            table[n] = {"cost": 0, "next_hop": n}
        elif n in dist and dist[n] < INF:
            table[n] = {"cost": dist[n], "next_hop": first[n]}
        else:
            table[n] = {"cost": INF, "next_hop": None}
    return table


def _flood(adj: dict, lsdbs: dict, originate: dict, tables: dict, max_ticks: int) -> dict:
    """Flood the LSAs in `originate` ({router: lsa}) until no LSA is in flight."""
    nodes = list(adj)
    ticks = []
    stats = {"lsa_messages": 0, "ack_messages": 0, "duplicates": 0, "bytes": 0, "spf_runs": 0}
    in_flight: list[tuple[str, str, str, dict]] = []  # (from, to, origin, lsa) arriving next tick

    changed_t0 = []
    for r, lsa in sorted(originate.items()):
        lsdbs[r][r] = copy.deepcopy(lsa)
        for n in sorted(adj[r]):
            in_flight.append((r, n, r, lsa))
    for r in sorted(originate):
        changed_t0.extend(_recompute(r, lsdbs, tables, nodes, stats))
    ticks.append({"tick": 0, "transmissions": [], "changes": changed_t0,
                  "originated": sorted(originate), "tables": copy.deepcopy(tables),
                  "lsdb": _lsdb_summary(lsdbs)})

    t = 0
    while in_flight and t < max_ticks:
        t += 1
        arriving, in_flight = in_flight, []
        transmissions, dirty = [], set()
        for frm, to, origin, lsa in arriving:
            stats["lsa_messages"] += 1
            stats["bytes"] += lsa_size(len(lsa["links"]))
            stats["ack_messages"] += 1           # every LSA received is acknowledged
            stats["bytes"] += ACK_SIZE
            have = lsdbs[to].get(origin)
            if have is None or lsa["seq"] > have["seq"]:
                lsdbs[to][origin] = copy.deepcopy(lsa)
                dirty.add(to)
                for n in sorted(adj[to]):
                    if n != frm:
                        in_flight.append((to, n, origin, lsa))
                result = "new"
            else:
                stats["duplicates"] += 1
                result = "duplicate"
            transmissions.append({"from": frm, "to": to, "origin": origin, "seq": lsa["seq"], "result": result})
        changes = []
        for r in sorted(dirty):
            changes.extend(_recompute(r, lsdbs, tables, nodes, stats))
        ticks.append({"tick": t, "transmissions": transmissions, "changes": changes,
                      "originated": [], "tables": copy.deepcopy(tables), "lsdb": _lsdb_summary(lsdbs)})

    last_change = max((x["tick"] for x in ticks if x["changes"]), default=0)
    return {
        "ticks": ticks,
        "converged": not in_flight,
        "ticks_to_converge": last_change,
        "flood_ticks": len(ticks) - 1,
        "messages": stats["lsa_messages"] + stats["ack_messages"],
        **stats,
        "final_tables": copy.deepcopy(tables),
        "final_lsdbs": copy.deepcopy(lsdbs),
    }


def _recompute(r, lsdbs, tables, nodes, stats) -> list[dict]:
    stats["spf_runs"] += 1
    old = tables.get(r, {})
    new = spf(lsdbs[r], r, nodes)
    tables[r] = new
    changes = []
    for d in nodes:
        o = old.get(d, {"cost": INF, "next_hop": None})
        n = new[d]
        if (o["cost"], o["next_hop"]) != (n["cost"], n["next_hop"]):
            changes.append({"node": r, "dest": d, "old_cost": o["cost"], "new_cost": n["cost"],
                            "old_next_hop": o["next_hop"], "new_next_hop": n["next_hop"]})
    return changes


def _lsdb_summary(lsdbs):
    return {r: {o: lsa["seq"] for o, lsa in db.items()} for r, db in lsdbs.items()}


def _own_lsa(adj, r, seq):
    return {"origin": r, "seq": seq, "links": dict(sorted(adj[r].items()))}


def ls_run(topology: dict, max_ticks: int = 200) -> dict:
    """Cold start: every router knows nothing, originates its LSA, and flooding begins."""
    adj = build_adj(topology)
    lsdbs = {r: {} for r in adj}
    tables = {r: spf({}, r, list(adj)) for r in adj}
    return _flood(adj, lsdbs, {r: _own_lsa(adj, r, 1) for r in adj}, tables, max_ticks)


def ls_failure(topology: dict, change: dict, max_ticks: int = 200) -> dict:
    """Converge, apply `change`, then flood only the LSAs of routers whose links changed."""
    before = ls_run(topology, max_ticks)
    after_topology = apply_change(topology, change)
    adj0, adj1 = build_adj(topology), build_adj(after_topology)

    lsdbs = {r: copy.deepcopy(before["final_lsdbs"][r]) for r in adj1}
    tables = {r: {d: copy.deepcopy(e) for d, e in before["final_tables"][r].items() if d in adj1} for r in adj1}
    originate = {}
    for r in adj1:
        if adj1[r] != adj0.get(r):
            seq = before["final_lsdbs"][r][r]["seq"] + 1
            originate[r] = _own_lsa(adj1, r, seq)
    after = _flood(adj1, lsdbs, originate, tables, max_ticks)
    return {
        "change": change,
        "before": {"topology": topology, "run": _slim(before)},
        "after": {"topology": after_topology, "run": _slim(after)},
    }


def _slim(run):
    """Drop the bulky final LSDB copies before sending a run to the browser."""
    return {k: v for k, v in run.items() if k != "final_lsdbs"}
