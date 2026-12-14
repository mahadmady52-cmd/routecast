import os
import random
import sys

import networkx as nx
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import app  # noqa: E402
from engine import (  # noqa: E402
    DistanceVector,
    Topology,
    compare_modes,
    dijkstra,
    find_loops,
    run_scenario,
    snapshot,
)
from presets import PRESETS  # noqa: E402


def preset(name):
    return Topology.from_dict(PRESETS[name])


def random_topology(seed, n=8, extra=6):
    rng = random.Random(seed)
    topo = Topology()
    names = [chr(65 + i) for i in range(n)]
    for name in names:
        topo.add_node(name)
    for i in range(1, n):  # random spanning tree keeps it connected
        topo.add_link(names[i], names[rng.randrange(i)], rng.randint(1, 9))
    for _ in range(extra):
        u, v = rng.sample(names, 2)
        if not topo.graph.has_edge(u, v):
            topo.add_link(u, v, rng.randint(1, 9))
    return topo


# ---- Dijkstra ------------------------------------------------------------- #
@pytest.mark.parametrize("seed", range(20))
def test_dijkstra_matches_networkx(seed):
    topo = random_topology(seed)
    g = topo.active_graph()
    for src in topo.nodes():
        want = nx.single_source_dijkstra_path_length(g, src, weight="weight")
        got = dijkstra(topo, src)["dist"]
        assert got == {n: want.get(n) for n in topo.nodes()}


def test_dijkstra_textbook_example():
    res = dijkstra(preset("kurose"), "u")
    assert res["dist"] == {"u": 0, "v": 2, "w": 3, "x": 1, "y": 2, "z": 4}
    assert res["table"]["z"]["path"] == ["u", "x", "y", "z"]
    assert res["table"]["z"]["next_hop"] == "x"


def test_dijkstra_steps_visit_in_nondecreasing_cost():
    res = dijkstra(random_topology(3), "A")
    costs = [s["cost"] for s in res["steps"]]
    assert costs == sorted(costs)
    assert len(res["steps"]) == len(res["dist"])


def test_dijkstra_ignores_failed_links_and_reports_unreachable():
    topo = preset("line3")
    topo.set_up("B", "C", False)
    res = dijkstra(topo, "A")
    assert res["dist"]["C"] is None
    assert "C" not in res["table"]


# ---- Distance vector ------------------------------------------------------ #
@pytest.mark.parametrize("mode", ["none", "split", "poison"])
@pytest.mark.parametrize("seed", range(10))
def test_dv_converges_to_dijkstra(seed, mode):
    topo = random_topology(seed)
    res = run_scenario(topo, mode=mode, infinity=100)
    assert res["phases"][0]["converged"]
    assert res["phases"][0]["matches_dijkstra"]


def test_dv_cold_start_rounds_bounded_by_node_count():
    res = run_scenario(random_topology(1, n=8), mode="none", infinity=100)
    assert res["phases"][0]["rounds"] <= 8


def test_dv_next_hops_form_valid_paths():
    topo = preset("kurose")
    dv = DistanceVector(topo)
    while dv.step()["changed"]:
        pass
    tables = snapshot(dv.tables)
    assert find_loops(tables, dv.infinity) == []
    assert tables["u"]["z"] == [4, "x"]


def test_count_to_infinity_on_line():
    res = run_scenario(preset("line3"), "none", 16, {"type": "fail", "u": "B", "v": "C"})
    p = res["phases"][1]
    assert p["converged"]
    assert p["count_to_infinity"]
    assert p["rounds"] >= 10
    assert p["loop_frames"] > 0
    assert p["matches_dijkstra"]


def test_split_horizon_and_poison_fix_two_node_loop():
    ev = {"type": "fail", "u": "B", "v": "C"}
    for mode in ("split", "poison"):
        p = run_scenario(preset("line3"), mode, 16, ev)["phases"][1]
        assert not p["count_to_infinity"], mode
        assert p["rounds"] <= 3, mode
        assert p["loop_frames"] == 0, mode
        assert p["matches_dijkstra"], mode


def test_poison_reverse_does_not_fix_three_node_loop():
    p = run_scenario(preset("poison-fails"), "poison", 16, PRESETS["poison-fails"]["event"])["phases"][1]
    assert p["count_to_infinity"]
    assert p["loop_frames"] > 0
    assert p["matches_dijkstra"]


def test_cost_increase_is_slow_cost_decrease_is_fast():
    base = preset("line3")
    base.add_node("D")
    base.add_link("A", "D", 1)
    base.add_link("D", "C", 10)
    up = run_scenario(base, "none", 50, {"type": "cost", "u": "A", "v": "B", "cost": 40})["phases"][1]
    down = run_scenario(base, "none", 50, {"type": "cost", "u": "D", "v": "C", "cost": 1})["phases"][1]
    assert down["rounds"] < up["rounds"]


def test_link_restore_reconverges():
    topo = preset("ring5")
    topo.set_up("A", "B", False)
    res = run_scenario(topo, "poison", 16, {"type": "restore", "u": "A", "v": "B"})
    assert res["phases"][1]["matches_dijkstra"]
    assert res["frames"][-1]["tables"]["A"]["B"] == [1, "B"]


def test_partition_ends_with_unreachable_nodes():
    res = run_scenario(preset("line3"), "poison", 16, {"type": "fail", "u": "B", "v": "C"})
    last = res["frames"][-1]["tables"]
    assert last["A"]["C"][0] == 16 and last["A"]["C"][1] is None


def test_frames_are_consistent():
    res = run_scenario(preset("kurose"), "split", 16, PRESETS["kurose"]["event"])
    assert [f["index"] for f in res["frames"]] == list(range(len(res["frames"])))
    ev_frames = [f for f in res["frames"] if f["event"]]
    assert len(ev_frames) == 1 and ev_frames[0]["phase"] == 1
    assert res["link_state"]["flood_rounds"] >= 1
    assert res["frames"][-1]["changed"] == []


def test_compare_modes_returns_all_modes():
    out = compare_modes(preset("line3"), {"type": "fail", "u": "B", "v": "C"})
    assert set(out["runs"]) == {"none", "split", "poison"}
    assert out["runs"]["none"]["phases"][1]["rounds"] > out["runs"]["poison"]["phases"][1]["rounds"]


# ---- Validation ------------------------------------------------------------ #
def test_topology_validation():
    topo = Topology()
    topo.add_node("A")
    topo.add_node("B")
    with pytest.raises(ValueError):
        topo.add_node("A")
    with pytest.raises(ValueError):
        topo.add_link("A", "A", 1)
    with pytest.raises(ValueError):
        topo.add_link("A", "Z", 1)
    with pytest.raises(ValueError):
        topo.add_link("A", "B", 0)
    with pytest.raises(ValueError):
        topo.add_link("A", "B", 1.5)
    topo.add_link("A", "B", 2)
    with pytest.raises(ValueError):
        topo.add_link("B", "A", 3)


def test_bad_infinity_and_mode():
    topo = preset("line3")
    with pytest.raises(ValueError):
        DistanceVector(topo, infinity=1)
    with pytest.raises(ValueError):
        DistanceVector(topo, infinity=1000)
    with pytest.raises(ValueError):
        DistanceVector(topo, mode="bogus")


# ---- HTTP API --------------------------------------------------------------- #
@pytest.fixture
def client():
    app.config["TESTING"] = True
    return app.test_client()


def test_api_roundtrip(client):
    topo = PRESETS["line3"]
    assert client.get("/").status_code == 200
    assert "line3" in client.get("/api/presets").get_json()

    r = client.post("/api/dijkstra", json={"topology": topo, "source": "A"})
    assert r.status_code == 200 and r.get_json()["dist"]["C"] == 2

    r = client.post("/api/dv", json={"topology": topo, "mode": "poison", "event": topo["event"]})
    body = r.get_json()
    assert r.status_code == 200 and len(body["phases"]) == 2

    r = client.post("/api/compare", json={"topology": topo, "event": topo["event"]})
    assert set(r.get_json()["runs"]) == {"none", "split", "poison"}


def test_api_errors_are_400_json(client):
    assert client.post("/api/dv", json={}).status_code == 400
    r = client.post("/api/dijkstra", json={"topology": PRESETS["line3"], "source": "Z"})
    assert r.status_code == 400 and "error" in r.get_json()
    r = client.post("/api/dijkstra", json={"topology": PRESETS["line3"]})
    assert r.status_code == 400
    bad = {"nodes": [{"id": "A"}], "links": [{"u": "A", "v": "B", "cost": 1}]}
    assert client.post("/api/dv", json={"topology": bad}).status_code == 400
