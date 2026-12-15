"""Link-state flooding, packet forwarding during convergence, and the LS vs DV experiments."""
import os
import random
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import pytest

import algorithms as alg
import experiments as ex
import forwarding as fwd
import linkstate as ls
from test_algorithms import random_topology, to_nx

import networkx as nx


def truth(topology):
    return {n: alg.dijkstra(topology, n)["dist"] for n in topology["nodes"]}


# --------------------------------------------------------------------------- link state
def test_ls_cold_start_matches_networkx():
    rng = random.Random(3)
    for _ in range(25):
        topo = random_topology(rng, rng.randint(2, 12))
        run = ls.ls_run(topo)
        assert run["converged"]
        g = to_nx(topo)
        for src, row in run["final_tables"].items():
            want = nx.single_source_dijkstra_path_length(g, src)
            for dst, e in row.items():
                assert e["cost"] == want[dst]


def test_ls_floods_each_lsa_once_per_link_direction():
    # Every LSA crosses each link at most once in each direction.
    topo = alg.SAMPLES["classic"]["topology"]
    run = ls.ls_run(topo)
    n, e = len(topo["nodes"]), len(topo["edges"])
    assert run["lsa_messages"] <= n * 2 * e
    assert run["ack_messages"] == run["lsa_messages"]
    assert run["lsa_messages"] - run["duplicates"] == n * (n - 1)  # each router installs every other LSA once


def test_ls_failure_recovers_and_beats_dv_on_count_to_infinity():
    s = alg.SAMPLES["line"]
    out = ls.ls_failure(s["topology"], s["suggested_change"])
    after = out["after"]["run"]
    assert after["converged"]
    assert after["final_tables"]["A"]["C"]["cost"] == alg.INF
    dv = alg.dv_failure(s["topology"], s["suggested_change"], "none")["after"]["run"]
    assert after["ticks_to_converge"] < dv["rounds_to_converge"]


def test_ls_two_way_check_drops_link_when_one_end_reports_it():
    lsdb = {"A": {"seq": 1, "links": {"B": 1}}, "B": {"seq": 2, "links": {}}}
    table = ls.spf(lsdb, "A", ["A", "B"])
    assert table["B"]["cost"] == alg.INF


def test_ls_handles_router_failure_and_cost_change():
    topo = alg.SAMPLES["classic"]["topology"]
    for change in ({"type": "remove_node", "node": "C"},
                   {"type": "set_cost", "source": "C", "target": "F", "cost": 20}):
        out = ls.ls_failure(topo, change)
        after_topo = out["after"]["topology"]
        assert alg._matches_truth(out["after"]["run"]["final_tables"], truth(after_topo))


# --------------------------------------------------------------------------- forwarding
def test_forwarding_delivers_on_converged_tables():
    topo = alg.SAMPLES["classic"]["topology"]
    run = alg.dv_run(topo)
    adj = alg.build_adj(topo)
    p = fwd.forward_packet([run["final_tables"]], adj, "A", "E")
    assert p["status"] == "delivered"
    assert [h["node"] for h in p["hops"]][0] == "A" and p["hops"][-1]["node"] == "E"


def test_forwarding_detects_loop_during_count_to_infinity():
    # Line A-B-C, B-C fails, no split horizon: A and B bounce packets for C between them.
    s = alg.SAMPLES["line"]
    topo = {"nodes": ["A", "B", "C", "D"], "edges": s["topology"]["edges"] + [{"source": "C", "target": "D", "cost": 1}]}
    change = {"type": "remove_edge", "source": "B", "target": "C"}
    run = alg.dv_failure(topo, change, "none")["after"]["run"]
    adj = alg.build_adj(alg.apply_change(topo, change))
    timeline = [r["tables"] for r in run["rounds"]]
    statuses = {fwd.forward_packet(timeline, adj, "A", "C", start=t)["status"] for t in range(3)}
    assert "looped" in statuses or "no_route" in statuses


def test_forwarding_reports_link_down():
    adj = {"A": {}, "B": {}}
    timeline = [{"A": {"B": {"cost": 1, "next_hop": "B"}}}]
    assert fwd.forward_packet(timeline, adj, "A", "B")["status"] == "link_down"


def test_traffic_loss_is_zero_when_already_converged():
    topo = alg.SAMPLES["classic"]["topology"]
    run = alg.dv_run(topo)
    out = fwd.traffic_loss([run["final_tables"]], alg.build_adj(topo), window=3)
    assert out["lost"] == 0 and out["sent"] == 6 * 5 * 4


def test_traffic_loss_ignores_partitioned_pairs():
    s = alg.SAMPLES["line"]
    after = alg.apply_change(s["topology"], s["suggested_change"])
    out = fwd.traffic_loss([alg.dv_run(after)["final_tables"]], alg.build_adj(after), window=0)
    assert out["pairs"] == 2  # only A<->B remain routable


# --------------------------------------------------------------------------- experiments
def test_compare_protocols_all_correct_and_ls_fastest():
    for key in ("ring", "line", "classic"):
        s = alg.SAMPLES[key]
        change = s.get("suggested_change", {"type": "remove_edge", "source": "C", "target": "F"})
        out = ex.compare_protocols(s["topology"], change)
        by = {r["protocol"]: r for r in out["results"]}
        assert set(by) == set(ex.PROTOCOLS)
        assert all(r["correct"] for r in out["results"])
        assert by["ls"]["time_to_converge"] <= min(by[m]["time_to_converge"] for m in alg.DV_MODES)
        for r in out["results"]:
            assert 0 <= r["traffic"]["loss_rate"] <= 1
            assert r["bytes"] > 0


def test_protocol_scaling_shape_and_validation():
    out = ex.protocol_scaling([4, 8], trials=2)
    assert [r["n"] for r in out["rows"]] == [4, 8]
    assert all(p in out["rows"][0] for p in ex.PROTOCOLS)
    assert out["raw"] and {"protocol", "packets_lost", "bytes"} <= set(out["raw"][0])
    with pytest.raises(ValueError):
        ex.protocol_scaling([], trials=2)
    with pytest.raises(ValueError):
        ex.protocol_scaling([4], trials=0)
    with pytest.raises(ValueError):
        ex.protocol_scaling([4], failure="meteor")


def test_dv_reports_bytes_and_split_horizon_sends_less():
    topo = alg.SAMPLES["classic"]["topology"]
    none = alg.dv_run(topo, "none")
    split = alg.dv_run(topo, "split")
    assert none["bytes"] > 0
    assert split["bytes"] < none["bytes"]
