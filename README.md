# ROUTECAST — Routing Algorithm Simulator & Visualizer

Web app: build a topology, then watch Dijkstra (link-state) and distance-vector routing
compute routes, react to a link/cost change, and recover from failures.

## Run
    pip install -r requirements.txt
    python backend/app.py          # http://127.0.0.1:5000
    python -m pytest -q tests      # 15 tests (Dijkstra and distance-vector checked against NetworkX)

## Layout
- backend/algorithms.py — random connected topologies, scaling experiments; Dijkstra with step trace; synchronous distance-vector with
  none / split horizon / poison reverse; failure recovery; mode comparison. INF = 32.
- backend/app.py — Flask JSON API (/api/dijkstra, /api/dv/run, /api/dv/failure, /api/experiment, /api/generate, /api/scaling)
- static/ — vis-network (vendored, works offline) UI: topology editor, steppers, failure lab
- tests/ — Dijkstra and DV vs NetworkX; count-to-infinity and split-horizon behaviour

## Features
Dijkstra stepper · distance-vector rounds (none / split horizon / poison reverse) · failure lab ·
random network generator · save/load topology as JSON · Experiments tab (rounds vs network size)

## Plan to 23 Dec
1. Week 1 (to 6 Dec): core + UI (done) — add topology save/load (JSON), a larger random-topology generator
2. Week 2 (to 13 Dec): experiments — convergence rounds vs topology size/diameter, bad-news-travels-slow, charts
3. Week 3 (to 20 Dec): polish, link-state flooding visual, README/report, screenshots
4. Final days: slides/demo script, rehearse, buffer
