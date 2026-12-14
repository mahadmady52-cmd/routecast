import os, random, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import networkx as nx
import algorithms as alg


def to_nx(topology):
    g = nx.Graph()
    g.add_nodes_from(topology["nodes"])
    for e in topology["edges"]:
        g.add_edge(e["source"], e["target"], weight=e["cost"])
    return g


def random_topology(rng, n, max_cost=4):
    nodes = [chr(65 + i) for i in range(n)]
    edges, seen = [], set()
    for i in range(1, n):  # spanning tree keeps it connected
        j = rng.randrange(i)
        edges.append({"source": nodes[j], "target": nodes[i], "cost": rng.randint(1, max_cost)})
        seen.add(frozenset((nodes[j], nodes[i])))
    for _ in range(rng.randint(0, n)):
        a, b = rng.sample(nodes, 2)
        if frozenset((a, b)) not in seen:
            seen.add(frozenset((a, b)))
            edges.append({"source": a, "target": b, "cost": rng.randint(1, max_cost)})
    return {"nodes": nodes, "edges": edges}


def test_dijkstra_matches_networkx():
    rng = random.Random(1)
    for _ in range(200):
        t = random_topology(rng, rng.randint(2, 9))
        g = to_nx(t)
        src = rng.choice(t["nodes"])
        res = alg.dijkstra(t, src)
        expected = nx.single_source_dijkstra_path_length(g, src)
        for n in t["nodes"]:
            assert res["dist"][n] == expected.get(n)
        for n, p in res["paths"].items():
            cost = sum(g[a][b]["weight"] for a, b in zip(p, p[1:]))
            assert cost == expected[n]


def test_dijkstra_unreachable():
    t = {"nodes": ["A", "B", "C"], "edges": [{"source": "A", "target": "B", "cost": 2}]}
    res = alg.dijkstra(t, "A")
    assert res["dist"]["C"] is None and "C" not in res["paths"]


def test_dv_converges_to_dijkstra_on_connected_graphs():
    rng = random.Random(2)
    for _ in range(150):
        t = random_topology(rng, rng.randint(2, 8))
        truth = {n: alg.dijkstra(t, n)["dist"] for n in t["nodes"]}
        for mode in alg.DV_MODES:
            run = alg.dv_run(t, mode)
            assert run["converged"]
            assert alg._matches_truth(run["final_tables"], truth), (mode, t)


def test_no_forwarding_loops_when_stable():
    rng = random.Random(3)
    for _ in range(100):
        t = random_topology(rng, rng.randint(2, 8), max_cost=2)  # keep paths under INF
        run = alg.dv_run(t, "split")
        for s in t["nodes"]:
            for d in t["nodes"]:
                assert alg.trace_path(run["final_tables"], s, d)["status"] == "ok"


def test_count_to_infinity_without_split_horizon():
    s = alg.SAMPLES["line"]
    f = alg.dv_failure(s["topology"], s["suggested_change"], "none")
    run = f["after"]["run"]
    assert run["count_to_infinity"]
    assert run["converged"]
    assert run["rounds_to_converge"] >= 10  # climbs to INF slowly


def test_split_horizon_fixes_line_topology():
    s = alg.SAMPLES["line"]
    for mode in ("split", "poison"):
        f = alg.dv_failure(s["topology"], s["suggested_change"], mode)
        run = f["after"]["run"]
        assert not run["count_to_infinity"]
        assert run["rounds_to_converge"] <= 3
        assert run["final_tables"]["A"]["C"]["cost"] == alg.INF


def test_ring_failure_recovers_correctly():
    s = alg.SAMPLES["ring"]
    res = alg.experiment(s["topology"], s["suggested_change"])
    for r in res["results"]:
        assert r["converged"] and r["correct"]


def test_cost_increase_counts_up_without_split_horizon():
    line = alg.SAMPLES["line"]["topology"]
    change = {"type": "set_cost", "source": "B", "target": "C", "cost": 10}
    none = alg.dv_failure(line, change, "none")["after"]["run"]
    poison = alg.dv_failure(line, change, "poison")["after"]["run"]
    assert none["count_to_infinity"] and not poison["count_to_infinity"]
    assert none["rounds_to_converge"] > poison["rounds_to_converge"]
    assert none["final_tables"]["A"]["C"]["cost"] == 11 and poison["final_tables"]["A"]["C"]["cost"] == 11


def test_node_removal_and_validation():
    t = alg.SAMPLES["ring"]["topology"]
    t2 = alg.apply_change(t, {"type": "remove_node", "node": "C"})
    assert "C" not in t2["nodes"] and all("C" not in (e["source"], e["target"]) for e in t2["edges"])
    f = alg.dv_failure(t, {"type": "remove_node", "node": "C"}, "poison")
    assert f["after"]["run"]["converged"]
    for bad in ({"nodes": ["A", "B"], "edges": [{"source": "A", "target": "B", "cost": 0}]},
                {"nodes": ["A", "B"], "edges": [{"source": "A", "target": "B", "cost": alg.INF}]},
                {"nodes": ["A"], "edges": [{"source": "A", "target": "Z", "cost": 1}]},
                {"nodes": ["A", "A"], "edges": []}):
        try:
            alg.build_adj(bad)
            assert False, bad
        except ValueError:
            pass
