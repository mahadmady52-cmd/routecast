# ROUTECAST

Routing algorithm simulator for our Computer Networks project. You build a network of routers
in the browser and step through how link state and distance vector routing find routes, and
what happens when a link or router fails.

- Link state: routers flood LSAs until everyone has the full map, then each runs Dijkstra (like OSPF).
- Distance vector: routers exchange tables with neighbours using Bellman-Ford (like RIP). Can run
  with no loop prevention, split horizon or poison reverse.

## How to run

Needs Python 3.11+.

```
pip install -r requirements.txt
python backend/app.py
```

Open http://127.0.0.1:5000 in a browser. Ctrl+C stops the server.

Tests:

```
python -m pytest -q tests
```

There are 21 tests. Most of them compare our Dijkstra / DV / link state results with NetworkX.

## Deploy

The repo has a `render.yaml`, so it deploys on Render's free plan: in Render choose New > Blueprint, pick this
repo, and press Apply. It runs `gunicorn` from `backend/`. Free services sleep after 15 minutes without visitors,
so the first visit after that takes about a minute to wake up.

## Using it

Left panel: choose a sample network or make your own. + Router and + Link add things, Edit cost
(or double click a link) changes a cost (1 to 31), Delete removes the selected router or link,
Clear removes everything. Topologies can be saved and loaded as JSON. You can also generate a
random, scale-free or grid network.

Tabs:

- Link state - LSA flooding animation, and Dijkstra step by step from a chosen router
- Distance vector - routing tables round by round
- Failure lab - fail a link/router or change a cost and compare all the modes
- Experiments - rounds to converge vs network size on random networks

While a simulation is playing you can right click a link or router to fail it, or double click a
link to change its cost. Trace route (right panel) sends a packet along the current next hops. It
has a TTL of 16 so it gets dropped if it ends up in a loop.

## Results

Rounds to recover after one change, on the sample networks (from the Failure lab):

| Network / change | No prevention | Split horizon | Poison reverse | Link state |
|---|---|---|---|---|
| Line A-B-C, B-C fails | 31 (count to infinity) | 2 | 2 | 1 |
| Line A-B-C, B-C cost 1 to 10 | 10 | 2 | 2 | 1 |
| Classic 6 routers, C-F fails | 3 | 3 | 3 | 1 |
| Ring of 5, A-B fails | 3 | 3 | 3 | 1 |

Link state recovers fastest but sends more messages and every router has to run Dijkstra. Split
horizon and poison reverse fix the A-B-C case but they don't help with loops of 3 or more routers.

## Notes on the simulation

- It runs in rounds. In a round every router sends at the same time and only uses what its
  neighbours had at the end of the last round. Converged = a round where no table changes.
- Infinity is 32 (RIP uses 16). This is what stops count to infinity eventually.
- In DV, if two neighbours give the same cost the router keeps its current next hop, so routes
  don't keep switching.
- In link state a router only keeps an LSA if its sequence number is higher than the one it
  already has, otherwise it's dropped. A link is only used if both routers on it list it (same
  as OSPF), so a dead router's old LSA doesn't matter once its neighbours send new ones.

## Files

```
backend/algorithms.py   all the routing code, experiments, topology generator, stats
backend/app.py          Flask API
static/                 front end (index.html, app.js, style.css, vis-network in vendor/)
tests/                  pytest tests
```

API routes: /api/samples, /api/dijkstra, /api/dv/run, /api/dv/failure, /api/ls/run,
/api/ls/failure, /api/live, /api/path, /api/stats, /api/experiment, /api/generate, /api/scaling
