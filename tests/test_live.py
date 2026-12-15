"""Live emulation over real UDP sockets on localhost.

Timers are sped up 5x so each test takes a few seconds. Ports 5300+ avoid clashing with a
copy of the app that might be running on the default 5200.
"""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import pytest

import algorithms as alg
import live
from algorithms import INF
from emulator import Link, Route, Router, Timers

SPEED = 5


def wait_converged(net, timeout=12.0):
    end = time.time() + timeout
    while net.pending is not None and time.time() < end:
        time.sleep(0.05)
    m = net.measurements[-1]
    assert m["status"] == "converged", m
    return m


@pytest.fixture(params=["dv", "ls"])
def ring(request):
    port = 5300 if request.param == "dv" else 5340
    net = live.LiveNetwork(alg.SAMPLES["ring"]["topology"], protocol=request.param, dv_mode="poison",
                           speed=SPEED, base_port=port, seed=1)
    net.start()
    yield net
    net.stop()


def test_live_converges_and_recovers_from_cut(ring):
    wait_converged(ring)
    ring.set_link("A", "B", state="cut")
    m = wait_converged(ring)
    assert m["seconds"] < 3
    table = ring.routers["A"].snapshot()["table"]
    assert table["B"]["cost"] == 4 and table["B"]["next_hop"] == "E"


def test_live_silent_failure_needs_timers(ring):
    wait_converged(ring)
    ring.set_link("A", "B", state="silent")
    m = wait_converged(ring)
    detect = ring.timers.route_timeout if ring.protocol == "dv" else ring.timers.dead_interval
    assert m["seconds"] >= detect * 0.8  # cannot be noticed before the timer expires


def test_live_data_packet_follows_routes(ring):
    wait_converged(ring)
    pid = ring.send_data("A", "C")
    end = time.time() + 3
    while time.time() < end:
        evs = [e for e in ring.events_since(0)[0] if e["kind"] == "data" and e["packet_id"] == pid]
        if any(e["status"] == "delivered" for e in evs):
            break
        time.sleep(0.05)
    delivered = [e for e in evs if e["status"] == "delivered"]
    assert delivered and delivered[0]["hops"] == ["A", "B", "C"]


def test_live_router_crash_and_restart(ring):
    wait_converged(ring)
    ring.kill_router("C")
    wait_converged(ring)
    assert ring.snapshot()["routers"]["C"]["alive"] is False
    ring.revive_router("C")
    wait_converged(ring)
    assert ring.routers["A"].snapshot()["table"]["C"]["cost"] == 2


def test_live_validation():
    with pytest.raises(ValueError):
        live.LiveNetwork({"nodes": ["A"], "edges": []})
    net = live.LiveNetwork(alg.SAMPLES["line"]["topology"], base_port=5380, speed=SPEED)
    net.start()
    try:
        with pytest.raises(ValueError):
            net.set_link("A", "C", state="cut")
        with pytest.raises(ValueError):
            net.set_link("A", "B", loss=2)
        with pytest.raises(ValueError):
            net.kill_router("Z")
    finally:
        net.stop()


def test_live_ls_retransmits_lsas_over_lossy_link():
    net = live.LiveNetwork(alg.SAMPLES["ring"]["topology"], protocol="ls", speed=SPEED, base_port=5390, seed=3)
    net.start()
    try:
        wait_converged(net)
        net.set_link("A", "E", loss=0.5)        # lossy, but up
        net.set_link("A", "B", state="cut")    # A must get its new LSA across the lossy link
        wait_converged(net, timeout=20)
        # Reliable flooding: A keeps retransmitting until E acknowledges, so the queue drains.
        end = time.time() + 15
        while net.routers["A"].snapshot() and net.routers["A"].rxmt["E"] and time.time() < end:
            time.sleep(0.05)
        assert not net.routers["A"].rxmt["E"], "A's LSA was never acknowledged"
        events = net.events_since(0)[0]
        lost = [e for e in events if e["kind"] == "drop" and e["reason"] == "random_loss" and e["ptype"] == "LSA"
                and e["router"] == "A"]
        resent = [e for e in events if e["kind"] == "tx" and e.get("retransmit") and e["router"] == "A"]
        assert not lost or resent, "a lost LSA must be retransmitted"
        assert net.routers["E"].snapshot()["lsdb"]["A"]["links"] == {"E": 1}
    finally:
        net.stop()


def _lone_router(protocol, port, **timers):
    """A router whose methods are called directly (its thread is never started)."""
    return Router("A", ("127.0.0.1", port), {"B": Link("B", ("127.0.0.1", port + 1), 1)},
                  protocol=protocol, timers=Timers.from_dict(timers))


def test_ls_echo_of_own_lsa_is_not_reoriginated():
    r = _lone_router("ls", 5395)
    try:
        own = r.own_lsa_seq
        echo = {"origin": "A", "lsa_seq": own, "links": dict(r.lsdb["A"]["links"])}
        r._ls_receive_lsa("B", echo)                 # our current LSA flooded back to us
        assert r.own_lsa_seq == own
        r._ls_receive_lsa("B", {**echo, "lsa_seq": own + 5, "links": {"B": 9}})  # from before a restart
        assert r.own_lsa_seq == own + 6 and r.lsdb["A"]["links"] == {}
    finally:
        r.sock.close()


def test_dv_holddown_keeps_garbage_timer():
    r = _lone_router("dv", 5397, holddown=60)
    try:
        r.routes["C"] = Route(2, "B", 1, r.now())
        r._dv_invalidate("C", r.now(), why="test")
        gc_at = r.routes["C"].gc_at
        r._dv_receive("B", [("C", 1)])               # the route comes back during hold-down
        assert r.routes["C"].metric == INF and r.routes["C"].gc_at == gc_at
    finally:
        r.sock.close()


def test_timers_and_names_are_validated():
    with pytest.raises(ValueError):
        Timers.from_dict({"update_interval": 0})
    with pytest.raises(ValueError):
        Timers.from_dict({}, speed=0)
    assert Timers.from_dict({"holddown": 0}).holddown == 0
    with pytest.raises(ValueError):
        live.LiveNetwork({"nodes": ["Toolongname", "B"], "edges": [{"source": "Toolongname", "target": "B", "cost": 1}]})
