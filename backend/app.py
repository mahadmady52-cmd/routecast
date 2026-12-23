"""Flask API for ROUTECAST. Also serves the front end. Run with: python backend/app.py"""
import os
import sys

from flask import Flask, jsonify, request, send_from_directory

sys.path.insert(0, os.path.dirname(__file__))
import algorithms as alg  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..", "static")
app = Flask(__name__, static_folder=ROOT, static_url_path="")


def _body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ValueError("Request body must be JSON")
    return data


@app.errorhandler(ValueError)
def bad_request(err):
    return jsonify({"error": str(err)}), 400


@app.errorhandler(KeyError)
def missing_field(err):
    return jsonify({"error": f"Missing field: {err.args[0]}"}), 400


@app.get("/")
def index():
    return send_from_directory(ROOT, "index.html")


@app.get("/api/samples")
def samples():
    return jsonify({"infinity": alg.INF, "samples": alg.SAMPLES})


@app.post("/api/dijkstra")
def dijkstra():
    d = _body()
    return jsonify(alg.dijkstra(d["topology"], d["source"]))


@app.post("/api/dv/run")
def dv_run():
    d = _body()
    return jsonify(alg.dv_run(d["topology"], d.get("mode", "none"), max_rounds=int(d.get("max_rounds", 60))))


@app.post("/api/dv/failure")
def dv_failure():
    d = _body()
    return jsonify(alg.dv_failure(d["topology"], d["change"], d.get("mode", "none"),
                                  max_rounds=int(d.get("max_rounds", 60))))


@app.post("/api/ls/run")
def ls_run():
    d = _body()
    return jsonify(alg.ls_run(d["topology"]))


@app.post("/api/ls/failure")
def ls_failure():
    d = _body()
    return jsonify(alg.ls_failure(d["topology"], d["change"]))


@app.post("/api/live")
def live():
    """Apply a change mid-simulation and carry on from that round's state."""
    d = _body()
    if d["algo"] == "dv":
        after, run = alg.dv_continue(d["topology"], d["change"], d["state"]["tables"], d.get("mode", "none"))
    elif d["algo"] == "ls":
        after, run = alg.ls_continue(d["topology"], d["change"], d["state"])
    else:
        raise ValueError("algo must be 'dv' or 'ls'")
    return jsonify({"topology": after, "run": run})


@app.post("/api/stats")
def stats():
    return jsonify(alg.network_stats(_body()["topology"]))


@app.post("/api/experiment")
def experiment():
    d = _body()
    return jsonify(alg.experiment(d["topology"], d["change"]))


@app.post("/api/generate")
def generate():
    d = _body()
    return jsonify(alg.random_topology(int(d.get("n", 8)), d.get("extra"), int(d.get("max_cost", 5)), d.get("seed"),
                                       d.get("kind", "random")))


@app.post("/api/scaling")
def scaling():
    d = _body()
    sizes = [int(x) for x in d["sizes"]]
    for n in sizes:
        if not 2 <= n <= alg.MAX_ROUTERS:
            raise ValueError(f"Network sizes must be between 2 and {alg.MAX_ROUTERS}")
    return jsonify(alg.scaling_experiment(sizes, int(d.get("trials", 10)), d.get("failure", "redundant"),
                                          int(d.get("max_cost", 3)), int(d.get("seed", 1))))


@app.post("/api/path")
def path():
    d = _body()
    return jsonify(alg.trace_path(d["tables"], d["source"], d["dest"]))


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5000)), debug=True)
