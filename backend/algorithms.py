"""Routing algorithms for ROUTECAST.

Everything here is pure Python (no Flask) so it can be unit-tested and reused.
Topologies are plain dicts:

    {"nodes": ["A", "B"], "edges": [{"source": "A", "target": "B", "cost": 4}]}

Links are undirected. Costs are positive integers below INF; a route costing INF or more is unreachable.
"""
from __future__ import annotations

import copy
import heapq
import math
import random

import networkx as nx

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


def to_nx(topology: dict) -> nx.Graph:
    """NetworkX graph of a topology; the link cost is stored as `weight`."""
    adj = build_adj(topology)
    g = nx.Graph()
    g.add_nodes_from(adj)
    for a in adj:
        for b, cost in adj[a].items():
            g.add_edge(a, b, weight=cost)
    return g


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
# Link state (LSA flooding, then Dijkstra on every router)
# --------------------------------------------------------------------------- #
# Each router keeps a link-state database (LSDB): {origin: {"seq": n, "links": {neighbour: cost}}}.
# A router floods its own LSA; every router passes a *newer* LSA to all its other neighbours,
# one hop per round, and reruns Dijkstra whenever its LSDB changes.

def _own_lsa(adj, router, seq):
    return {"seq": seq, "links": dict(adj[router])}


def _lsdb_topology(lsdb: dict, nodes: list) -> dict:
    """The network as one router believes it to be.

    A link counts only if both ends advertise it (OSPF's two-way check), so a dead router's
    stale LSA stops mattering once its neighbours' new LSAs arrive.
    """
    edges = []
    for a, lsa in lsdb.items():
        for b, cost in lsa["links"].items():
            back = lsdb.get(b, {}).get("links", {}).get(a)
            if a < b and back is not None:
                edges.append({"source": a, "target": b, "cost": max(cost, back)})  # ends can disagree mid-flood
    return {"nodes": sorted(set(nodes) | set(lsdb)), "edges": edges}


def _ls_table(lsdb: dict, router: str, nodes: list) -> dict:
    """Routing table `router` gets by running Dijkstra on its own LSDB."""
    res = dijkstra(_lsdb_topology(lsdb, nodes), router)
    table = {}
    for d in nodes:
        dist, path = res["dist"].get(d), res["paths"].get(d)
        if d == router:
            table[d] = {"cost": 0, "next_hop": router}
        elif path is None or dist >= INF:
            table[d] = {"cost": INF, "next_hop": None}
        else:
            table[d] = {"cost": dist, "next_hop": path[1]}
    return table


def _table_changes(old: dict, new: dict) -> list:
    changes = []
    for v, row in new.items():
        for d, e in row.items():
            o = old.get(v, {}).get(d, {"cost": INF, "next_hop": None})
            if (o["cost"], o["next_hop"]) != (e["cost"], e["next_hop"]):
                changes.append({"node": v, "dest": d, "old_cost": o["cost"], "new_cost": e["cost"],
                                "old_next_hop": o["next_hop"], "new_next_hop": e["next_hop"]})
    return changes


def _ls_simulate(adj: dict, lsdbs: dict, fresh: dict, max_rounds: int = 60) -> dict:
    """Flood until no router has a new LSA to pass on.

    fresh = {router: {origin: received_from}}: LSAs a router installed last round and must forward
    (received_from is None for the router's own LSA). Returns the same shape as dv_run, plus
    per-round `sends`, `lsdbs` and `fresh` so the UI can animate the flood and resume from any round.
    """
    nodes = list(adj)
    tables = {v: _ls_table(lsdbs[v], v, nodes) for v in nodes}

    def snapshot(r, changes, sends):
        return {"round": r, "tables": copy.deepcopy(tables), "changes": changes, "sends": sends,
                "lsdbs": copy.deepcopy(lsdbs), "fresh": copy.deepcopy(fresh)}

    rounds = [snapshot(0, [], [])]
    converged = False
    for r in range(1, max_rounds + 1):
        if not any(fresh.values()):
            converged = True
            break
        # Collect every transmission first so all routers act on last round's state (synchronous).
        outgoing = [(u, v, origin, copy.deepcopy(lsdbs[u][origin]))
                    for u in sorted(fresh) for origin, came_from in sorted(fresh[u].items())
                    for v in sorted(adj[u]) if v != came_from]
        sends, new_fresh = [], {v: {} for v in nodes}
        for u, v, origin, lsa in outgoing:
            newer = origin not in lsdbs[v] or lsdbs[v][origin]["seq"] < lsa["seq"]
            sends.append({"from": u, "to": v, "origin": origin, "new": newer})
            if newer:
                lsdbs[v][origin] = lsa
                new_fresh[v][origin] = u
        fresh = new_fresh
        old = tables
        tables = {v: _ls_table(lsdbs[v], v, nodes) if fresh[v] else old[v] for v in nodes}
        rounds.append(snapshot(r, _table_changes(old, tables), sends))
    else:
        converged = not any(fresh.values())

    last_change = max((x["round"] for x in rounds if x["changes"]), default=0)
    return {
        "mode": "ls",
        "converged": converged,
        "rounds_to_converge": last_change if converged else None,
        "total_rounds": len(rounds) - 1,
        "total_updates": sum(len(x["changes"]) for x in rounds),
        "messages": sum(len(x["sends"]) for x in rounds),
        "max_finite_cost_seen": _max_finite(rounds),
        "count_to_infinity": False,
        "rounds": rounds,
        "final_tables": tables,
    }


def ls_run(topology: dict, max_rounds: int = 60) -> dict:
    """Cold start: each router knows only its own links and floods its own LSA."""
    adj = build_adj(topology)
    lsdbs = {v: {v: _own_lsa(adj, v, 1)} for v in adj}
    fresh = {v: {v: None} for v in adj}
    return _ls_simulate(adj, lsdbs, fresh, max_rounds)


def ls_continue(topology: dict, change: dict, state: dict, max_rounds: int = 60) -> tuple[dict, dict]:
    """Apply `change` on top of a round snapshot ({"lsdbs", "fresh"}) and keep flooding.

    Routers whose own links changed notice at once and originate a new LSA with seq + 1.
    """
    old_adj = build_adj(topology)
    after_topology = apply_change(topology, change)
    adj = build_adj(after_topology)
    lsdbs = {v: copy.deepcopy(state["lsdbs"][v]) for v in adj}
    fresh = {v: dict(state["fresh"].get(v) or {}) for v in adj}
    for v in adj:
        if adj[v] != old_adj[v]:
            lsdbs[v][v] = _own_lsa(adj, v, lsdbs[v][v]["seq"] + 1)
            fresh[v][v] = None
    return after_topology, _ls_simulate(adj, lsdbs, fresh, max_rounds)


def ls_failure(topology: dict, change: dict, max_rounds: int = 60) -> dict:
    """Flood to convergence, apply `change`, then watch the new LSAs spread."""
    before = ls_run(topology, max_rounds)
    after_topology, after = ls_continue(topology, change, before["rounds"][-1], max_rounds)
    return {
        "mode": "ls",
        "change": change,
        "before": {"topology": topology, "run": before},
        "after": {"topology": after_topology, "run": after},
    }


# --------------------------------------------------------------------------- #
# Failure-recovery experiments
# --------------------------------------------------------------------------- #
def dv_continue(topology: dict, change: dict, tables: dict, mode: str = "none",
                max_rounds: int = 60) -> tuple[dict, dict]:
    """Apply `change` while routers hold `tables`, then keep running DV from there."""
    after_topology = apply_change(topology, change)
    run = dv_run(after_topology, mode, tables=tables, max_rounds=max_rounds)
    run["count_to_infinity"] = _count_to_infinity(run)
    return after_topology, run


def dv_failure(topology: dict, change: dict, mode: str = "none", max_rounds: int = 60) -> dict:
    """Converge, apply `change`, then watch DV re-converge from the old tables."""
    before = dv_run(topology, mode, max_rounds=max_rounds)
    after_topology, after = dv_continue(topology, change, before["final_tables"], mode, max_rounds)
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
    """Compare all DV modes and link-state flooding on the same failure."""
    results = []
    after_topology = apply_change(topology, change)
    truth = {n: dijkstra(after_topology, n)["dist"] for n in build_adj(after_topology)}
    for mode in DV_MODES + ("ls",):
        f = ls_failure(topology, change, max_rounds) if mode == "ls" else dv_failure(topology, change, mode, max_rounds)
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
    return {"change": change, "results": results}


def _matches_truth(tables, truth) -> bool:
    for v, row in tables.items():
        for d, e in row.items():
            t = truth.get(v, {}).get(d)
            expected = INF if t is None or t >= INF else t
            if e["cost"] != expected:
                return False
    return True


# --------------------------------------------------------------------------- #
# Random topologies and scaling experiments
# --------------------------------------------------------------------------- #
MAX_ROUTERS = 30


def _router_name(i: int) -> str:
    return chr(65 + i) if i < 26 else f"R{i + 1}"


TOPOLOGY_KINDS = ("random", "scale_free", "grid")


def _grid_graph(n: int) -> tuple[nx.Graph, list]:
    """First n cells of a near-square grid, row by row (so the last row stays attached)."""
    cols = math.ceil(math.sqrt(n))
    grid = nx.grid_2d_graph(math.ceil(n / cols), cols)
    cells = sorted(grid)[:n]
    return nx.relabel_nodes(grid.subgraph(cells), {c: i for i, c in enumerate(cells)}), cells


def random_topology(n: int, extra_edges: int | None = None, max_cost: int = 5,
                    seed: int | None = None, kind: str = "random") -> dict:
    """Random *connected* topology with x/y positions so the UI can draw it straight away.

    kind = "random":     a random spanning tree plus `extra_edges` more links
           "scale_free": Barabasi-Albert graph (a few well-connected hubs, like the internet)
           "grid":       a mesh where every router links to its 2-4 grid neighbours
    """
    if not isinstance(n, int) or not 2 <= n <= MAX_ROUTERS:
        raise ValueError(f"Number of routers must be between 2 and {MAX_ROUTERS}")
    if not isinstance(max_cost, int) or not 1 <= max_cost < INF:
        raise ValueError(f"Max cost must be between 1 and {INF - 1}")
    if kind not in TOPOLOGY_KINDS:
        raise ValueError(f"kind must be one of {TOPOLOGY_KINDS}")
    rng = random.Random(seed)
    nodes = [_router_name(i) for i in range(n)]
    radius = 60 + 14 * n
    positions = {nd: [round(radius * math.cos(2 * math.pi * i / n)), round(radius * math.sin(2 * math.pi * i / n))]
                 for i, nd in enumerate(nodes)}

    if kind != "random":
        if kind == "scale_free":
            g = nx.barabasi_albert_graph(n, min(2, n - 1), seed=rng.randrange(2 ** 31))
        else:
            g, cells = _grid_graph(n)
            positions = {nodes[i]: [c * 130, r * 130] for i, (r, c) in enumerate(cells)}
        edges = [{"source": nodes[a], "target": nodes[b], "cost": rng.randint(1, max_cost)}
                 for a, b in sorted(tuple(sorted(e)) for e in g.edges())]
        return {"topology": {"nodes": nodes, "edges": edges}, "positions": positions}

    pairs = set()
    edges = []

    def add(a, b):
        pairs.add(frozenset((a, b)))
        edges.append({"source": a, "target": b, "cost": rng.randint(1, max_cost)})

    for i in range(1, n):                       # spanning tree: attach each node to an earlier one
        add(nodes[rng.randrange(i)], nodes[i])
    if extra_edges is None:
        extra_edges = n // 2
    possible = n * (n - 1) // 2 - len(pairs)
    for _ in range(min(max(extra_edges, 0), possible)):
        while True:
            a, b = rng.sample(nodes, 2)
            if frozenset((a, b)) not in pairs:
                add(a, b)
                break

    return {"topology": {"nodes": nodes, "edges": edges}, "positions": positions}


def _hop_diameter(g: nx.Graph) -> int:
    return max((nx.diameter(g.subgraph(c)) for c in nx.connected_components(g)), default=0)


def hop_diameter(topology: dict) -> int:
    """Longest shortest path measured in hops (ignores link costs); per component if split."""
    return _hop_diameter(to_nx(topology))


def _failure_candidates(topology: dict, kind: str) -> list[dict]:
    """Links whose failure keeps the network connected ('redundant') or splits it ('bridge')."""
    bridges = {frozenset(b) for b in nx.bridges(to_nx(topology))}
    return [e for e in topology["edges"]
            if (frozenset((e["source"], e["target"])) in bridges) == (kind == "bridge")]


def network_stats(topology: dict) -> dict:
    """Graph metrics (NetworkX) that predict how routing will behave on this network."""
    g = to_nx(topology)
    n = g.number_of_nodes()
    if n == 0:
        return {"routers": 0, "links": 0}
    between = nx.betweenness_centrality(g, weight="weight")  # share of shortest paths through each router
    busiest = max(sorted(between), key=between.get)
    return {
        "routers": n,
        "links": g.number_of_edges(),
        "connected": nx.is_connected(g),
        "diameter_hops": _hop_diameter(g),
        "avg_degree": round(2 * g.number_of_edges() / n, 2),
        "bridges": sorted(sorted(b) for b in nx.bridges(g)),
        "articulation_points": sorted(nx.articulation_points(g)),
        "busiest_router": busiest,
        "busiest_share": round(between[busiest], 2),
    }


def scaling_experiment(sizes: list[int], trials: int = 10, failure: str = "redundant",
                       max_cost: int = 3, seed: int = 1) -> dict:
    """How do convergence and failure recovery change as the network grows?

    For each size: build `trials` random connected networks, converge distance-vector,
    break one link, and measure rounds to re-converge in each loop-prevention mode.
    """
    if failure not in ("redundant", "bridge"):
        raise ValueError("failure must be 'redundant' or 'bridge'")
    if not sizes or len(sizes) > 8:
        raise ValueError("Give between 1 and 8 network sizes")
    if not isinstance(trials, int) or not 1 <= trials <= 20:
        raise ValueError("Trials must be between 1 and 20")
    rows = []
    for n in sizes:
        diam, init = [], []
        recov = {m: [] for m in DV_MODES}
        updates = {m: [] for m in DV_MODES}
        cti = {m: 0 for m in DV_MODES}
        used = 0
        for t in range(trials):
            topo = random_topology(n, extra_edges=n // 2 if failure == "redundant" else n // 4, max_cost=max_cost,
                                   seed=seed * 1_000_003 + n * 1009 + t)["topology"]
            cands = _failure_candidates(topo, failure)
            if not cands:
                continue
            rng = random.Random(seed + n * 31 + t)
            e = rng.choice(cands)
            change = {"type": "remove_edge", "source": e["source"], "target": e["target"]}
            used += 1
            diam.append(hop_diameter(topo))
            init.append(dv_run(topo, "none")["rounds_to_converge"])
            for m in DV_MODES:
                run = dv_failure(topo, change, m)["after"]["run"]
                recov[m].append(run["rounds_to_converge"] if run["converged"] else run["total_rounds"])
                updates[m].append(run["total_updates"])
                cti[m] += 1 if run["count_to_infinity"] else 0

        def avg(xs):
            return round(sum(xs) / len(xs), 2) if xs else None

        rows.append({
            "n": n, "trials_used": used,
            "avg_diameter": avg(diam), "avg_initial_rounds": avg(init),
            "recovery_rounds": {m: avg(recov[m]) for m in DV_MODES},
            "recovery_updates": {m: avg(updates[m]) for m in DV_MODES},
            "count_to_infinity_rate": {m: round(cti[m] / used, 2) if used else None for m in DV_MODES},
        })
    return {"failure": failure, "trials": trials, "max_cost": max_cost, "rows": rows}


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
