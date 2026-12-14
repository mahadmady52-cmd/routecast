"""Routing algorithms for ROUTECAST.

Everything here is pure Python (no Flask) so it can be unit-tested and reused.
Topologies are plain dicts:

    {"nodes": ["A", "B"], "edges": [{"source": "A", "target": "B", "cost": 4}]}

Links are undirected. Costs are positive integers below INF; a route costing INF or more is unreachable.
"""
from __future__ import annotations

import copy
import heapq

INF = 32  # "infinity": any route this costly is unreachable (RIP uses 16; 32 leaves room for weighted links)
DV_MODES = ("none", "split", "poison")  # no split horizon / split horizon / poison reverse


# --------------------------------------------------------------------------- #
# Topology helpers
# --------------------------------------------------------------------------- #
def build_adj(topology: dict) -> dict[str, dict[str, int]]:
    """Adjacency map {node: {neighbor: cost}}. Validates the topology."""
    nodes = list(topology.get("nodes", []))
    if len(set(nodes)) != len(nodes):
        raise ValueError("Duplicate node names")
    adj: dict[str, dict[str, int]] = {n: {} for n in nodes}
    for e in topology.get("edges", []):
        a, b, c = e["source"], e["target"], e["cost"]
        if a not in adj or b not in adj:
            raise ValueError(f"Edge {a}-{b} references an unknown node")
        if a == b:
            raise ValueError("Self-loops are not allowed")
        if not isinstance(c, int) or isinstance(c, bool) or c <= 0:
            raise ValueError(f"Edge {a}-{b}: cost must be a positive integer")
        if c >= INF:
            raise ValueError(f"Edge {a}-{b}: cost must be below {INF} (infinity)")
        if b in adj[a]:
            raise ValueError(f"Duplicate edge {a}-{b}")
        adj[a][b] = c
        adj[b][a] = c
    return adj


def apply_change(topology: dict, change: dict) -> dict:
    """Return a new topology with one change applied.

    change = {"type": "remove_edge", "source": "B", "target": "C"}
           | {"type": "set_cost",    "source": "B", "target": "C", "cost": 9}
           | {"type": "add_edge",    "source": "B", "target": "C", "cost": 2}
           | {"type": "remove_node", "node": "C"}
    """
    t = copy.deepcopy(topology)
    kind = change.get("type")

    def find(a, b):
        for i, e in enumerate(t["edges"]):
            if {e["source"], e["target"]} == {a, b}:
                return i
        return None

    if kind == "remove_edge":
        i = find(change["source"], change["target"])
        if i is None:
            raise ValueError("That link does not exist")
        t["edges"].pop(i)
    elif kind == "set_cost":
        i = find(change["source"], change["target"])
        if i is None:
            raise ValueError("That link does not exist")
        t["edges"][i]["cost"] = change["cost"]
    elif kind == "add_edge":
        if find(change["source"], change["target"]) is not None:
            raise ValueError("That link already exists")
        t["edges"].append({"source": change["source"], "target": change["target"], "cost": change["cost"]})
    elif kind == "remove_node":
        n = change["node"]
        t["nodes"] = [x for x in t["nodes"] if x != n]
        t["edges"] = [e for e in t["edges"] if n not in (e["source"], e["target"])]
    else:
        raise ValueError(f"Unknown change type: {kind!r}")
    return t


# --------------------------------------------------------------------------- #
# Dijkstra (link-state)
# --------------------------------------------------------------------------- #
def dijkstra(topology: dict, source: str) -> dict:
    """Dijkstra from `source`, returning the final tree and a step-by-step trace.

    Ties are broken alphabetically so the output is deterministic.
    """
    adj = build_adj(topology)
    if source not in adj:
        raise ValueError(f"Unknown source node {source!r}")

    dist = {n: None for n in adj}  # None = infinity
    prev: dict[str, str | None] = {n: None for n in adj}
    dist[source] = 0
    done: set[str] = set()
    heap = [(0, source)]
    steps = []

    while heap:
        d, u = heapq.heappop(heap)
        if u in done or d > dist[u]:
            continue
        done.add(u)
        relaxed = []
        for v in sorted(adj[u]):
            if v in done:
                continue
            nd = d + adj[u][v]
            if dist[v] is None or nd < dist[v]:
                relaxed.append({"node": v, "old": dist[v], "new": nd, "via": u})
                dist[v] = nd
                prev[v] = u
                heapq.heappush(heap, (nd, v))
        steps.append({
            "visited": u,
            "distance": d,
            "relaxed": relaxed,
            "dist": dict(dist),
            "prev": dict(prev),
            "settled": sorted(done),
        })

    paths = {n: _path_from_prev(prev, source, n) for n in adj if dist[n] is not None}
    tree_edges = [[prev[n], n] for n in adj if prev[n] is not None]
    return {
        "source": source,
        "dist": dist,
        "prev": prev,
        "paths": paths,
        "tree_edges": tree_edges,
        "steps": steps,
    }


def _path_from_prev(prev, source, dest):
    path = [dest]
    while path[-1] != source:
        p = prev[path[-1]]
        if p is None:
            return None
        path.append(p)
    return path[::-1]


# --------------------------------------------------------------------------- #
# Distance vector (Bellman-Ford, synchronous rounds)
# --------------------------------------------------------------------------- #
def dv_init(topology: dict) -> dict:
    """Round-0 tables: each router knows itself (0) and its direct neighbours."""
    adj = build_adj(topology)
    nodes = list(adj)
    tables = {}
    for n in nodes:
        tables[n] = {}
        for d in nodes:
            if d == n:
                tables[n][d] = {"cost": 0, "next_hop": n}
            elif d in adj[n]:
                tables[n][d] = {"cost": adj[n][d], "next_hop": d}
            else:
                tables[n][d] = {"cost": INF, "next_hop": None}
    return tables


def _advertised(tables, sender, receiver, dest, mode):
    """Cost `sender` tells `receiver` for `dest`, honouring split horizon / poison reverse."""
    entry = tables[sender].get(dest, {"cost": INF, "next_hop": None})
    cost = entry["cost"]
    if mode in ("split", "poison") and entry["next_hop"] == receiver and dest != receiver:
        return None if mode == "split" else INF
    return cost


def dv_round(adj, tables, mode="none") -> tuple[dict, list]:
    """One synchronous exchange. Every router reads its neighbours' *old* tables."""
    if mode not in DV_MODES:
        raise ValueError(f"mode must be one of {DV_MODES}")
    nodes = list(adj)
    new = {}
    changes = []
    for v in nodes:
        new[v] = {}
        for d in nodes:
            old = tables.get(v, {}).get(d, {"cost": INF, "next_hop": None})
            if d == v:
                new[v][d] = {"cost": 0, "next_hop": v}
                continue
            best_cost, best_nh = INF, None
            # Prefer keeping the current next hop on ties (avoids pointless flapping).
            candidates = sorted(adj[v], key=lambda n: (n != old["next_hop"], n))
            for n in candidates:
                adv = _advertised(tables, n, v, d, mode) if n in tables else INF
                if adv is None:
                    continue
                total = min(INF, adj[v][n] + adv)
                if total < best_cost:
                    best_cost, best_nh = total, n
            if best_cost >= INF:
                best_cost, best_nh = INF, None
            new[v][d] = {"cost": best_cost, "next_hop": best_nh}
            if (new[v][d]["cost"], new[v][d]["next_hop"]) != (old["cost"], old["next_hop"]):
                changes.append({
                    "node": v, "dest": d,
                    "old_cost": old["cost"], "new_cost": best_cost,
                    "old_next_hop": old["next_hop"], "new_next_hop": best_nh,
                })
    return new, changes


def dv_run(topology: dict, mode: str = "none", tables: dict | None = None,
           max_rounds: int = 60) -> dict:
    """Run DV until no table changes (or max_rounds).

    Pass `tables` to continue from an earlier converged state (used for failure recovery).
    Returns every round's snapshot so the UI can step through it.
    """
    adj = build_adj(topology)
    if tables is None:
        tables = dv_init(topology)
    else:
        tables = _reconcile_tables(adj, tables)

    rounds = [{"round": 0, "tables": copy.deepcopy(tables), "changes": []}]
    converged = False
    for r in range(1, max_rounds + 1):
        tables, changes = dv_round(adj, tables, mode)
        rounds.append({"round": r, "tables": copy.deepcopy(tables), "changes": changes})
        if not changes:
            converged = True
            break

    last_change = max((x["round"] for x in rounds if x["changes"]), default=0)
    edges = sum(len(v) for v in adj.values()) // 2
    return {
        "mode": mode,
        "converged": converged,
        "rounds_to_converge": last_change if converged else None,
        "total_rounds": len(rounds) - 1,
        "total_updates": sum(len(x["changes"]) for x in rounds),
        "messages": 2 * edges * (len(rounds) - 1),
        "max_finite_cost_seen": _max_finite(rounds),
        "rounds": rounds,
        "final_tables": tables,
    }


def _reconcile_tables(adj, tables):
    """Keep old routing state for surviving routers; drop routers that no longer exist."""
    nodes = list(adj)
    out = {}
    for n in nodes:
        out[n] = {}
        for d in nodes:
            out[n][d] = copy.deepcopy(tables.get(n, {}).get(d, {"cost": INF if d != n else 0,
                                                                  "next_hop": None if d != n else n}))
    return out


def _max_finite(rounds):
    best = 0
    for r in rounds:
        for t in r["tables"].values():
            for e in t.values():
                if e["cost"] < INF:
                    best = max(best, e["cost"])
    return best


def trace_path(tables, src, dst):
    """Follow next hops from src to dst. Reports loops and black holes."""
    path, seen = [src], {src}
    cur = src
    while cur != dst:
        entry = tables.get(cur, {}).get(dst)
        if entry is None or entry["next_hop"] is None or entry["cost"] >= INF:
            return {"path": path, "status": "unreachable"}
        cur = entry["next_hop"]
        path.append(cur)
        if cur in seen:
            return {"path": path, "status": "loop"}
        seen.add(cur)
    return {"path": path, "status": "ok"}


# --------------------------------------------------------------------------- #
# Failure-recovery experiments
# --------------------------------------------------------------------------- #
def dv_failure(topology: dict, change: dict, mode: str = "none", max_rounds: int = 60) -> dict:
    """Converge, apply `change`, then watch DV re-converge from the old tables."""
    before = dv_run(topology, mode, max_rounds=max_rounds)
    after_topology = apply_change(topology, change)
    after = dv_run(after_topology, mode, tables=before["final_tables"], max_rounds=max_rounds)
    after["count_to_infinity"] = _count_to_infinity(after)
    return {
        "mode": mode,
        "change": change,
        "before": {"topology": topology, "run": before},
        "after": {"topology": after_topology, "run": after},
    }


def _count_to_infinity(run) -> bool:
    """True if some route's cost keeps climbing across 3+ changes without ever dropping.

    The classic symptom alternates between routers (A's cost rises, then B's, ...), so a
    single entry typically rises every *other* round; unchanged rounds are skipped.
    """
    history: dict[tuple, list[int]] = {}
    for r in run["rounds"]:
        for v, t in r["tables"].items():
            for d, e in t.items():
                history.setdefault((v, d), []).append(e["cost"])
    for costs in history.values():
        distinct = [c for i, c in enumerate(costs) if i == 0 or c != costs[i - 1]]
        streak = 0
        for a, b in zip(distinct, distinct[1:]):
            streak = streak + 1 if b > a else 0
            if streak >= 3:
                return True
    return False


def experiment(topology: dict, change: dict, max_rounds: int = 60) -> dict:
    """Compare all DV modes and link-state (Dijkstra) on the same failure."""
    results = []
    after_topology = apply_change(topology, change)
    truth = {n: dijkstra(after_topology, n)["dist"] for n in build_adj(after_topology)}
    for mode in DV_MODES:
        f = dv_failure(topology, change, mode, max_rounds)
        run = f["after"]["run"]
        correct = _matches_truth(run["final_tables"], truth)
        results.append({
            "mode": mode,
            "converged": run["converged"],
            "rounds_to_converge": run["rounds_to_converge"],
            "total_updates": run["total_updates"],
            "messages": run["messages"],
            "count_to_infinity": run["count_to_infinity"],
            "correct": correct,
        })
    return {"change": change, "results": results, "link_state": {"rounds_to_converge": 1,
            "note": "Link-state floods the change once, then every router reruns Dijkstra locally."}}


def _matches_truth(tables, truth) -> bool:
    for v, row in tables.items():
        for d, e in row.items():
            t = truth.get(v, {}).get(d)
            expected = INF if t is None or t >= INF else t
            if e["cost"] != expected:
                return False
    return True


# --------------------------------------------------------------------------- #
# Sample topologies
# --------------------------------------------------------------------------- #
SAMPLES = {
    "classic": {
        "name": "Classic 6-router network",
        "topology": {
            "nodes": ["A", "B", "C", "D", "E", "F"],
            "edges": [
                {"source": "A", "target": "B", "cost": 7},
                {"source": "A", "target": "C", "cost": 9},
                {"source": "A", "target": "F", "cost": 14},
                {"source": "B", "target": "C", "cost": 10},
                {"source": "B", "target": "D", "cost": 15},
                {"source": "C", "target": "D", "cost": 11},
                {"source": "C", "target": "F", "cost": 2},
                {"source": "D", "target": "E", "cost": 6},
                {"source": "E", "target": "F", "cost": 9},
            ],
        },
        "positions": {"A": [-220, -60], "B": [-80, -170], "C": [-60, 40], "D": [120, -110], "E": [230, 60], "F": [60, 150]},
    },
    "line": {
        "name": "Count-to-infinity line (A-B-C)",
        "topology": {
            "nodes": ["A", "B", "C"],
            "edges": [
                {"source": "A", "target": "B", "cost": 1},
                {"source": "B", "target": "C", "cost": 1},
            ],
        },
        "positions": {"A": [-200, 0], "B": [0, 0], "C": [200, 0]},
        "suggested_change": {"type": "remove_edge", "source": "B", "target": "C"},
    },
    "ring": {
        "name": "Ring of 5 (failure recovery)",
        "topology": {
            "nodes": ["A", "B", "C", "D", "E"],
            "edges": [
                {"source": "A", "target": "B", "cost": 1},
                {"source": "B", "target": "C", "cost": 1},
                {"source": "C", "target": "D", "cost": 1},
                {"source": "D", "target": "E", "cost": 1},
                {"source": "E", "target": "A", "cost": 1},
            ],
        },
        "positions": {"A": [0, -150], "B": [143, -46], "C": [88, 121], "D": [-88, 121], "E": [-143, -46]},
        "suggested_change": {"type": "remove_edge", "source": "A", "target": "B"},
    },
}
