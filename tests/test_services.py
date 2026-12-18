"""Wire format, SQLite storage, Topology Zoo import and the HTTP API."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
os.environ["ROUTECAST_DB"] = ":memory:"

import pytest

import algorithms as alg
import packets as pk
import storage
import topozoo


# --------------------------------------------------------------------------- packets
def test_packets_round_trip():
    cases = [
        (pk.encode_hello(1, "A", ["B", "C"], 1000, 4000), {"type_name": "HELLO", "neighbors": ["B", "C"], "dead_ms": 4000}),
        (pk.encode_dv(2, "A", [("A", 0), ("B", 3), ("C", 32)]), {"type_name": "DV_UPDATE", "entries": [("A", 0), ("B", 3), ("C", 32)]}),
        (pk.encode_lsa(3, "B", "A", 7, 0, {"B": 1, "C": 4}), {"type_name": "LSA", "origin": "A", "lsa_seq": 7, "links": {"B": 1, "C": 4}}),
        (pk.encode_ack(4, "B", "A", 7), {"type_name": "LSA_ACK", "origin": "A", "lsa_seq": 7}),
        (pk.encode_data(5, "A", "A", "E", 31, 99, ["A"]), {"type_name": "DATA", "dst": "E", "ttl": 31, "packet_id": 99, "hops": ["A"]}),
    ]
    for raw, want in cases:
        got = pk.decode(raw)
        for k, v in want.items():
            assert got[k] == v
        assert got["size"] == len(raw)


def test_packet_sizes_match_encoders():
    assert len(pk.encode_dv(1, "A", [("B", 1)] * 5)) == pk.dv_size(5)
    assert len(pk.encode_lsa(1, "A", "A", 1, 0, {"B": 1, "C": 2})) == pk.lsa_size(2)
    assert len(pk.encode_ack(1, "A", "B", 1)) == pk.ACK_SIZE


@pytest.mark.parametrize("bad", [b"", b"XX" + bytes(14), pk.encode_ack(1, "A", "B", 1)[:-1],
                                 pk.encode_ack(1, "A", "B", 1) + b"!", b"RC\x01\x09" + bytes(12)])
def test_decode_rejects_malformed(bad):
    with pytest.raises(pk.PacketError):
        pk.decode(bad)


def test_router_names_are_limited():
    with pytest.raises(pk.PacketError):
        pk.encode_ack(1, "TOOLONGNAME", "B", 1)


# --------------------------------------------------------------------------- storage
@pytest.fixture
def db():
    s = storage.Store(":memory:")
    yield s
    s.close()


def test_store_topologies_crud(db):
    data = {"nodes": [{"id": "A"}, {"id": "B"}], "edges": [{"source": "A", "target": "B", "cost": 2}]}
    t = db.save_topology("lab", data)
    assert db.get_topology(t["id"])["data"] == data
    assert db.list_topologies()[0]["routers"] == 2
    with pytest.raises(ValueError):
        db.save_topology("lab", data)
    db.save_topology("lab", {**data, "edges": []}, overwrite=True)
    assert db.get_topology(t["id"])["data"]["edges"] == []
    db.delete_topology(t["id"])
    with pytest.raises(LookupError):
        db.get_topology(t["id"])


def test_store_runs_and_csv(db):
    topo = alg.SAMPLES["line"]["topology"]
    db.record_run("dv", {"mode": "none"}, {"rounds": 31, "nested": {"a": 1}}, topo, "line")
    db.record_run("ls", {}, {"ticks": 2}, topo)
    assert [r["kind"] for r in db.list_runs()] == ["ls", "dv"]
    assert len(db.list_runs("dv")) == 1
    csv_text = db.runs_csv()
    assert "rounds" in csv_text.splitlines()[0] and '{""a"": 1}' in csv_text
    with pytest.raises(ValueError):
        db.record_run("bogus", {}, {})
    assert db.clear_runs() == 2


# --------------------------------------------------------------------------- topology zoo
def test_zoo_bundled_networks_are_valid_and_routable():
    names = [m["name"] for m in topozoo.list_bundled()]
    assert {"Abilene", "Nsfnet", "Arpanet19728", "Geant2012"} <= set(names)
    for n in names:
        r = topozoo.load_bundled(n)
        adj = alg.build_adj(r["topology"])
        assert set(r["positions"]) == set(adj)
        for name in adj:
            assert 1 <= len(name) <= 8 and name.replace("_", "").isalnum()
        # No shortest path may reach "infinity", or real routers would look unreachable.
        dist = alg.dijkstra(r["topology"], r["topology"]["nodes"][0])["dist"]
        assert all(v is not None and v < alg.INF for v in dist.values())


def test_zoo_hops_mode_and_bad_names():
    r = topozoo.load_bundled("Abilene", "hops")
    assert {e["cost"] for e in r["topology"]["edges"]} == {1}
    with pytest.raises(ValueError):
        topozoo.load_bundled("../secret")
    with pytest.raises(LookupError):
        topozoo.load_bundled("Atlantis")


def test_zoo_imports_gml_text_and_keeps_largest_component():
    gml = """graph [ node [ id 0 label "Alpha" ] node [ id 1 label "Beta" ] node [ id 2 label "Gamma" ]
                    node [ id 3 label "Lonely" ] edge [ source 0 target 1 ] edge [ source 1 target 2 ] ]"""
    r = topozoo.load_gml_text(gml)
    assert sorted(r["topology"]["nodes"]) == ["Alpha", "Beta", "Gamma"]
    assert r["dropped_routers"] == 1
    with pytest.raises(ValueError):
        topozoo.load_gml_text("this is not gml")


# --------------------------------------------------------------------------- HTTP API
@pytest.fixture
def client():
    import app as app_module
    app_module._store = storage.Store(":memory:")
    app_module.app.config["TESTING"] = True
    with app_module.app.test_client() as c:
        yield c


def test_api_simulations_record_history(client):
    topo = alg.SAMPLES["ring"]["topology"]
    change = alg.SAMPLES["ring"]["suggested_change"]
    assert client.post("/api/dv/run", json={"topology": topo, "mode": "split"}).status_code == 200
    r = client.post("/api/ls/run", json={"topology": topo}).get_json()
    assert "final_lsdbs" not in r and r["converged"]
    r = client.post("/api/experiment", json={"topology": topo, "change": change}).get_json()
    assert {x["protocol"] for x in r["results"]} == {"ls", "none", "split", "poison"}
    r = client.post("/api/forward", json={"topology": topo, "change": change, "protocol": "ls",
                                          "source": "A", "dest": "B"}).get_json()
    assert r["status"] == "delivered"
    kinds = [x["kind"] for x in client.get("/api/runs").get_json()]
    assert kinds == ["lab", "ls", "dv"]
    assert client.get("/api/runs.csv").status_code == 200


def test_api_topologies_and_zoo(client):
    data = {"nodes": [{"id": "A", "x": 0, "y": 0}, {"id": "B", "x": 1, "y": 1}],
            "edges": [{"source": "A", "target": "B", "cost": 3}]}
    t = client.post("/api/topologies", json={"name": "mine", "data": data}).get_json()
    assert client.get(f"/api/topologies/{t['id']}").get_json()["data"] == data
    assert client.post("/api/topologies", json={"name": "bad", "data": {"nodes": ["A"], "edges": [
        {"source": "A", "target": "Z", "cost": 1}]}}).status_code == 400
    assert client.delete(f"/api/topologies/{t['id']}").status_code == 200
    assert client.get(f"/api/topologies/{t['id']}").status_code == 404
    assert len(client.get("/api/zoo").get_json()) >= 4
    assert client.get("/api/zoo/Abilene").get_json()["name"] == "Abilene"
    assert client.get("/api/zoo/Nowhere").status_code == 404


def test_api_errors_are_json(client):
    r = client.post("/api/dijkstra", json={"topology": {"nodes": ["A"], "edges": []}})
    assert r.status_code == 400 and "source" in r.get_json()["error"]
    assert client.post("/api/live/send", json={"source": "A", "dest": "B"}).status_code == 400
    assert client.post("/api/quiz/score", json={"correct": 5, "total": 3}).status_code == 400
    r = client.post("/api/dijkstra", json={"topology": {"nodes": [["A"]], "edges": []}, "source": "A"})
    assert r.status_code == 400
    r = client.post("/api/dijkstra", json={"topology": {"nodes": ["A"], "edges": 5}, "source": "A"})
    assert r.status_code == 400 and "error" in r.get_json()
    r = client.post("/api/live/config", json={"topology": {"nodes": ["Toolongname", "B"], "edges": []}})
    assert r.status_code == 400 and "1-8" in r.get_json()["error"]


def test_api_router_config(client):
    topo = alg.SAMPLES["line"]["topology"]
    cfg = client.post("/api/live/config", json={"topology": topo, "hosts": {"A": "10.0.0.5"}}).get_json()
    assert cfg["routers"]["A"] == {"host": "10.0.0.5", "port": 5200}
    assert cfg["routers"]["C"]["port"] == 5202
