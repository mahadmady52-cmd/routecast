"""ROUTECAST Flask API + static file server.  Run:  python backend/app.py"""
import atexit
import os
import sys
import threading

from flask import Flask, Response, jsonify, request, send_from_directory

sys.path.insert(0, os.path.dirname(__file__))
import algorithms as alg  # noqa: E402
import experiments as ex  # noqa: E402
import forwarding as fwd  # noqa: E402
import linkstate as ls  # noqa: E402
import live  # noqa: E402
import storage  # noqa: E402
import topozoo  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..", "static")
app = Flask(__name__, static_folder=ROOT, static_url_path="")

_store = None
_store_lock = threading.Lock()
_live = None
_live_lock = threading.Lock()


def store() -> storage.Store:
    global _store
    with _store_lock:
        if _store is None:
            _store = storage.Store()
        return _store


def _body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ValueError("Request body must be JSON")
    return data


def _record(kind, params, summary, topology=None, label=""):
    """History is a convenience: a database problem must never break a simulation."""
    try:
        store().record_run(kind, params, summary, topology, label)
    except Exception as exc:  # noqa: BLE001
        app.logger.warning("could not record %s run: %s", kind, exc)


def _change_label(c):
    if c.get("type") == "remove_node":
        return f"router {c.get('node')} fails"
    if c.get("type") == "set_cost":
        return f"link {c.get('source')}-{c.get('target')} cost -> {c.get('cost')}"
    if c.get("type") == "add_edge":
        return f"link {c.get('source')}-{c.get('target')} added"
    return f"link {c.get('source')}-{c.get('target')} fails"


@app.errorhandler(ValueError)
def bad_request(err):
    return jsonify({"error": str(err)}), 400


@app.errorhandler(KeyError)
def missing_field(err):
    return jsonify({"error": f"Missing field: {err.args[0]}"}), 400


@app.errorhandler(TypeError)
def malformed(err):
    # e.g. a number where a list of links was expected
    return jsonify({"error": f"Malformed request: {err}"}), 400


@app.errorhandler(LookupError)
def not_found(err):
    if isinstance(err, KeyError):
        return missing_field(err)
    return jsonify({"error": str(err)}), 404


@app.get("/")
def index():
    return send_from_directory(ROOT, "index.html")


@app.get("/api/samples")
def samples():
    return jsonify({"infinity": alg.INF, "samples": alg.SAMPLES})


# --------------------------------------------------------------------------- #
# Simulators
# --------------------------------------------------------------------------- #
@app.post("/api/dijkstra")
def dijkstra():
    d = _body()
    out = alg.dijkstra(d["topology"], d["source"])
    _record("dijkstra", {"source": d["source"]}, {"steps": len(out["steps"]),
            "reachable": sum(1 for v in out["dist"].values() if v is not None)}, d["topology"], f"from {d['source']}")
    return jsonify(out)


@app.post("/api/dv/run")
def dv_run():
    d = _body()
    mode = d.get("mode", "none")
    out = alg.dv_run(d["topology"], mode, max_rounds=int(d.get("max_rounds", 60)))
    _record("dv", {"mode": mode}, {k: out[k] for k in ("converged", "rounds_to_converge", "total_updates",
            "messages", "bytes")}, d["topology"], f"mode {mode}")
    return jsonify(out)


@app.post("/api/dv/failure")
def dv_failure():
    d = _body()
    return jsonify(alg.dv_failure(d["topology"], d["change"], d.get("mode", "none"),
                                  max_rounds=int(d.get("max_rounds", 60))))


@app.post("/api/ls/run")
def ls_run():
    d = _body()
    out = ls._slim(ls.ls_run(d["topology"]))
    _record("ls", {"event": "cold start"}, {k: out[k] for k in ("ticks_to_converge", "flood_ticks", "lsa_messages",
            "ack_messages", "bytes", "spf_runs", "duplicates")}, d["topology"], "cold start")
    return jsonify(out)


@app.post("/api/ls/failure")
def ls_failure():
    d = _body()
    out = ls.ls_failure(d["topology"], d["change"])
    run = out["after"]["run"]
    _record("ls", {"change": d["change"]}, {k: run[k] for k in ("ticks_to_converge", "flood_ticks", "lsa_messages",
            "ack_messages", "bytes", "spf_runs", "duplicates")}, d["topology"], _change_label(d["change"]))
    return jsonify(out)


@app.post("/api/experiment")
def experiment():
    """Failure lab: every protocol on the same event, including packet loss."""
    d = _body()
    out = ex.compare_protocols(d["topology"], d["change"])
    _record("lab", {"change": d["change"]}, {r["protocol"]: {"time": r["time_to_converge"], "messages": r["messages"],
            "bytes": r["bytes"], "loss_rate": r["traffic"]["loss_rate"], "correct": r["correct"]}
            for r in out["results"]}, d["topology"], _change_label(d["change"]))
    return jsonify(out)


@app.post("/api/forward")
def forward():
    """Send one data packet at a given moment while the network recovers from `change`."""
    d = _body()
    proto = d.get("protocol", "none")
    after_topology = alg.apply_change(d["topology"], d["change"])
    adj = alg.build_adj(after_topology)
    if proto == "ls":
        run = ls.ls_failure(d["topology"], d["change"])["after"]["run"]
        timeline = [t["tables"] for t in run["ticks"]]
    elif proto in alg.DV_MODES:
        run = alg.dv_failure(d["topology"], d["change"], proto)["after"]["run"]
        timeline = [r["tables"] for r in run["rounds"]]
    else:
        raise ValueError("protocol must be ls, none, split or poison")
    return jsonify(fwd.forward_packet(timeline, adj, d["source"], d["dest"], start=int(d.get("start", 0))))


@app.post("/api/generate")
def generate():
    d = _body()
    return jsonify(alg.random_topology(int(d.get("n", 8)), d.get("extra"), int(d.get("max_cost", 5)), d.get("seed")))


@app.post("/api/scaling")
def scaling():
    d = _body()
    sizes = [int(x) for x in d["sizes"]]
    for n in sizes:
        if not 2 <= n <= alg.MAX_ROUTERS:
            raise ValueError(f"Network sizes must be between 2 and {alg.MAX_ROUTERS}")
    out = alg.scaling_experiment(sizes, int(d.get("trials", 10)), d.get("failure", "redundant"),
                                 int(d.get("max_cost", 3)), int(d.get("seed", 1)))
    _record("scaling", {k: out[k] for k in ("failure", "trials", "max_cost")}, {"rows": out["rows"]},
            label=f"DV scaling, {out['failure']} failure")
    return jsonify(out)


@app.post("/api/protocols/scaling")
def protocols_scaling():
    d = _body()
    sizes = [int(x) for x in d["sizes"]]
    out = ex.protocol_scaling(sizes, int(d.get("trials", 5)), d.get("failure", "redundant"),
                              int(d.get("max_cost", 3)), int(d.get("seed", 1)))
    _record("experiment", {k: out[k] for k in ("failure", "trials", "max_cost", "seed")},
            {"rows": out["rows"], "raw": out["raw"]}, label=f"LS vs DV, {out['failure']} failure, sizes {sizes}")
    return jsonify(out)


@app.post("/api/path")
def path():
    d = _body()
    return jsonify(alg.trace_path(d["tables"], d["source"], d["dest"]))


# --------------------------------------------------------------------------- #
# Saved topologies and run history (SQLite)
# --------------------------------------------------------------------------- #
@app.get("/api/topologies")
def list_topologies():
    return jsonify(store().list_topologies())


@app.post("/api/topologies")
def save_topology():
    d = _body()
    data = d["data"]
    alg.build_adj({"nodes": [n["id"] if isinstance(n, dict) else n for n in data.get("nodes", [])],
                   "edges": data.get("edges", [])})  # validate before storing
    return jsonify(store().save_topology(d["name"], data, d.get("source", "user"), bool(d.get("overwrite"))))


@app.get("/api/topologies/<int:tid>")
def get_topology(tid):
    return jsonify(store().get_topology(tid))


@app.delete("/api/topologies/<int:tid>")
def delete_topology(tid):
    store().delete_topology(tid)
    return jsonify({"deleted": tid})


@app.get("/api/runs")
def list_runs():
    return jsonify(store().list_runs(request.args.get("kind") or None, int(request.args.get("limit", 100))))


@app.get("/api/runs/<int:rid>")
def get_run(rid):
    return jsonify(store().get_run(rid))


@app.delete("/api/runs")
def clear_runs():
    return jsonify({"deleted": store().clear_runs()})


@app.get("/api/runs.csv")
def runs_csv():
    return _csv(store().runs_csv(request.args.get("kind") or None), "routecast-runs.csv")


@app.get("/api/runs/<int:rid>/raw.csv")
def run_raw_csv(rid):
    run = store().get_run(rid)
    raw = run["summary"].get("raw")
    if not raw:
        raise LookupError("This run has no raw per-trial data")
    return _csv(storage.rows_to_csv(raw), f"routecast-experiment-{rid}.csv")


def _csv(text, filename):
    return Response(text, mimetype="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@app.post("/api/quiz/score")
def quiz_score():
    d = _body()
    correct, total = int(d["correct"]), int(d["total"])
    if not 0 <= correct <= total <= 10000:
        raise ValueError("Invalid score")
    _record("quiz", {"mode": d.get("mode", "")}, {"correct": correct, "total": total,
            "percent": round(100 * correct / total) if total else 0}, label=f"quiz: {d.get('mode', '')}")
    return jsonify({"ok": True})


# --------------------------------------------------------------------------- #
# Internet Topology Zoo
# --------------------------------------------------------------------------- #
@app.get("/api/zoo")
def zoo_list():
    return jsonify(topozoo.list_bundled())


@app.get("/api/zoo/<name>")
def zoo_get(name):
    return jsonify(topozoo.load_bundled(name, request.args.get("cost", "distance")))


@app.post("/api/zoo/import")
def zoo_import():
    d = _body()
    return jsonify(topozoo.load_gml_text(d["gml"], d.get("cost_mode", "distance")))


# --------------------------------------------------------------------------- #
# Live UDP emulation
# --------------------------------------------------------------------------- #
def _require_live():
    if _live is None:
        raise ValueError("No live network is running. Start one first.")
    return _live


def _stop_live(record=True):
    global _live
    net, _live = _live, None
    if net is None:
        return None
    net.stop()
    snap = net.snapshot()
    if record:
        done = [m for m in snap["measurements"] if m["status"] == "converged"]
        _record("live", {"protocol": net.protocol, "dv_mode": net.dv_mode, "timers": snap["timers"]},
                {"duration_s": snap["t"], "measurements": done, "packets": snap["totals"]["tx_packets"],
                 "bytes": snap["totals"]["tx_bytes"], "by_type": snap["totals"]["by_type"]},
                net.topology, f"live {net.protocol.upper()}" + (f" ({net.dv_mode})" if net.protocol == "dv" else ""))
    return snap


@app.post("/api/live/start")
def live_start():
    global _live
    d = _body()
    with _live_lock:
        _stop_live()
        net = live.LiveNetwork(d["topology"], d.get("protocol", "dv"), d.get("dv_mode", "poison"),
                               d.get("timers"), float(d.get("speed", 1.0)), int(d.get("base_port", 5200)))
        net.start()
        _live = net
    return jsonify({"started": True, "ports": net.ports, "timers": net.timers.__dict__})


@app.post("/api/live/stop")
def live_stop():
    with _live_lock:
        snap = _stop_live()
    return jsonify({"stopped": snap is not None})


@app.get("/api/live/state")
def live_state():
    net = _live
    if net is None:
        return jsonify({"running": False})
    events, cursor = net.events_since(int(request.args.get("cursor", 0)),
                                      include_hello=request.args.get("hello", "1") == "1")
    return jsonify({"running": True, "cursor": cursor, "events": events, **net.snapshot()})


@app.post("/api/live/link")
def live_link():
    d = _body()
    cost = d.get("cost")
    _require_live().set_link(d["source"], d["target"], d.get("state"),
                             int(cost) if cost is not None else None,
                             float(d["loss"]) if d.get("loss") is not None else None,
                             float(d["delay_ms"]) if d.get("delay_ms") is not None else None)
    return jsonify({"ok": True})


@app.post("/api/live/router")
def live_router():
    d = _body()
    net = _require_live()
    if d["action"] == "kill":
        net.kill_router(d["node"])
    elif d["action"] == "revive":
        net.revive_router(d["node"])
    else:
        raise ValueError("action must be kill or revive")
    return jsonify({"ok": True})


@app.post("/api/live/send")
def live_send():
    d = _body()
    return jsonify({"packet_id": _require_live().send_data(d["source"], d["dest"])})


@app.post("/api/live/config")
def live_config():
    d = _body()
    return jsonify(live.router_config(d["topology"], d.get("hosts"), int(d.get("base_port", 5200)),
                                      d.get("protocol", "dv"), d.get("dv_mode", "poison"), d.get("timers")))


atexit.register(lambda: _stop_live(record=False))

if __name__ == "__main__":
    # The reloader would start a second copy of the server and with it a second set of
    # router sockets, so it stays off even in debug mode.
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5000)), debug=True,
            use_reloader=False, threaded=True)
