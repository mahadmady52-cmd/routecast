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


def test_random_topology_is_connected_valid_and_seeded():
    for n in (2, 5, 12, 30):
        for seed in range(10):
            r = alg.random_topology(n, max_cost=4, seed=seed)
            t = r["topology"]
            alg.build_adj(t)                            # validates costs / duplicates
            assert nx.is_connected(to_nx(t))
            assert set(r["positions"]) == set(t["nodes"])
    assert alg.random_topology(8, seed=3) == alg.random_topology(8, seed=3)


def test_random_topology_rejects_bad_input():
    for kwargs in ({"n": 1}, {"n": 31}, {"n": 5, "max_cost": 0}, {"n": 5, "max_cost": alg.INF}):
        try:
            alg.random_topology(**kwargs)
            assert False, kwargs
        except ValueError:
            pass


def test_hop_diameter():
    assert alg.hop_diameter(alg.SAMPLES["line"]["topology"]) == 2
    assert alg.hop_diameter(alg.SAMPLES["ring"]["topology"]) == 2


def test_failure_candidates_split_bridges_from_redundant_links():
    ring = alg.SAMPLES["ring"]["topology"]
    assert len(alg._failure_candidates(ring, "redundant")) == 5 and not alg._failure_candidates(ring, "bridge")
    line = alg.SAMPLES["line"]["topology"]
    assert len(alg._failure_candidates(line, "bridge")) == 2 and not alg._failure_candidates(line, "redundant")


def test_scaling_experiment_shape_and_loop_prevention_win_on_partitions():
    res = alg.scaling_experiment([4, 8], trials=6, failure="bridge", max_cost=2, seed=7)
    assert [r["n"] for r in res["rows"]] == [4, 8]
    for row in res["rows"]:
        assert row["trials_used"] > 0
        r = row["recovery_rounds"]
        assert r["none"] >= r["poison"] and r["none"] >= r["split"]
    redundant = alg.scaling_experiment([6], trials=5, failure="redundant", seed=2)["rows"][0]
    assert redundant["recovery_rounds"]["none"] is not None


def test_scaling_experiment_validates_input():
    for kwargs in ({"sizes": []}, {"sizes": [4], "trials": 0}, {"sizes": [4], "failure": "x"}):
        try:
            alg.scaling_experiment(**kwargs)
            assert False, kwargs
        except ValueError:
            pass


def test_link_state_flooding_matches_dijkstra():
    rng = random.Random(4)
    for _ in range(100):
        t = random_topology(rng, rng.randint(2, 9), max_cost=3)
        truth = {n: alg.dijkstra(t, n)["dist"] for n in t["nodes"]}
        run = alg.ls_run(t)
        assert run["converged"] and alg._matches_truth(run["final_tables"], truth)
        # flooding needs about one round per hop, plus one round where only duplicates arrive
        assert run["total_rounds"] <= alg.hop_diameter(t) + 2
        assert run["messages"] == sum(len(r["sends"]) for r in run["rounds"]) > 0


def test_link_state_failure_recovers_without_count_to_infinity():
    for name in ("line", "ring"):
        s = alg.SAMPLES[name]
        run = alg.ls_failure(s["topology"], s["suggested_change"])["after"]["run"]
        assert run["converged"] and not run["count_to_infinity"]
        assert run["rounds_to_converge"] <= 3
    line = alg.ls_failure(alg.SAMPLES["line"]["topology"], alg.SAMPLES["line"]["suggested_change"])["after"]["run"]
    assert line["final_tables"]["A"]["C"]["cost"] == alg.INF
    ring = alg.SAMPLES["ring"]["topology"]
    run = alg.ls_failure(ring, {"type": "remove_node", "node": "C"})["after"]["run"]
    truth = {n: alg.dijkstra(alg.apply_change(ring, {"type": "remove_node", "node": "C"}), n)["dist"]
             for n in "ABDE"}
    assert alg._matches_truth(run["final_tables"], truth)


def test_experiment_includes_real_link_state_row():
    s = alg.SAMPLES["line"]
    rows = {r["mode"]: r for r in alg.experiment(s["topology"], s["suggested_change"])["results"]}
    assert set(rows) == {"none", "split", "poison", "ls"}
    assert rows["ls"]["correct"] and rows["ls"]["rounds_to_converge"] < rows["none"]["rounds_to_converge"]


def test_live_change_mid_run_still_converges_correctly():
    t = alg.SAMPLES["classic"]["topology"]
    change = {"type": "remove_edge", "source": "C", "target": "F"}
    after_truth = {n: alg.dijkstra(alg.apply_change(t, change), n)["dist"] for n in t["nodes"]}
    dv = alg.dv_run(t, "poison")
    _, run = alg.dv_continue(t, change, dv["rounds"][1]["tables"], "poison")   # break it after round 1
    assert run["converged"] and alg._matches_truth(run["final_tables"], after_truth)
    ls = alg.ls_run(t)
    _, run = alg.ls_continue(t, change, ls["rounds"][1])                         # mid-flood
    assert run["converged"] and alg._matches_truth(run["final_tables"], after_truth)


def test_topology_kinds_are_connected():
    for kind in alg.TOPOLOGY_KINDS:
        for n in (2, 3, 7, 16, 30):
            t = alg.random_topology(n, kind=kind, seed=n)["topology"]
            assert len(t["nodes"]) == n and nx.is_connected(to_nx(t))
    grid = alg.random_topology(9, kind="grid", seed=1)["topology"]
    assert len(grid["edges"]) == 12                                              # 3x3 mesh


def test_network_stats():
    line = alg.network_stats(alg.SAMPLES["line"]["topology"])
    assert line["bridges"] == [["A", "B"], ["B", "C"]] and line["articulation_points"] == ["B"]
    assert line["busiest_router"] == "B" and line["diameter_hops"] == 2
    ring = alg.network_stats(alg.SAMPLES["ring"]["topology"])
    assert ring["bridges"] == [] and ring["articulation_points"] == [] and ring["avg_degree"] == 2
