# ROUTECAST: Routing Algorithm Simulator, Emulator and Visualizer

ROUTECAST lets you build a network, watch link-state (Dijkstra / OSPF-style flooding) and
distance-vector (Bellman-Ford / RIP-style) routing compute routes, break links and routers,
and **measure** how each protocol recovers: time to converge, control traffic, and data
packets lost while routing is still settling.

It works at three levels:

1. **Step-by-step simulation** of the algorithms, for learning (Dijkstra, DV rounds, LSA flooding).
2. **Head-to-head experiments** on random networks and on **real ISP backbones** from the
   Internet Topology Zoo (Abilene, NSFNET, ARPANET 1972, GEANT, Janet, Sprint).
3. **Live emulation over real UDP**: every router is a socket exchanging real binary packets
   with RIP-style or OSPF-style timers. You can capture the traffic in **Wireshark** (custom
   dissector included) or run the routers as separate processes on **different laptops**.

**Demo video:** [docs/ROUTECAST_demo.mp4](docs/ROUTECAST_demo.mp4) (2:11) ·
**Report:** [docs/ROUTECAST_Project_Report.pdf](docs/ROUTECAST_Project_Report.pdf) ·
**Team guide and presentation script:** [docs/TEAM_GUIDE.md](docs/TEAM_GUIDE.md)

## Run it

    pip install -r requirements.txt
    python backend/app.py                 # open http://127.0.0.1:5000
    python -m pytest -q tests             # 58 tests
    python scripts/run_benchmarks.py      # regenerate docs/results (about 2 minutes)

Python 3.11 or newer. Everything works offline (vis-network is vendored).

## What you can do (one tab each)

| Tab | What it shows |
|---|---|
| **Dijkstra** | Step through Dijkstra from any source: settled set, relaxations, shortest-path tree. Optional **quiz mode** asks you to predict each step. |
| **Distance vector** | Synchronous Bellman-Ford rounds with no loop prevention, split horizon or poison reverse. Quiz mode asks you to predict the next table entry. |
| **Link-state flooding** | LSAs spreading hop by hop (coloured per originating router), each router's link-state database, duplicate suppression, acknowledgements, SPF reruns. Cold start or after a failure. |
| **Failure lab** | Fail a link, change a cost or kill a router; compare link-state and all three DV variants side by side (time, messages, bytes, packets lost, count-to-infinity). **Send a data packet** at any moment and watch it loop or get dropped while routes converge. |
| **Live network** | Starts real routers on `127.0.0.1:5200+`. Cut a link (carrier loss), make it fail silently (only timers notice), add packet loss or delay, crash and restart routers, send pings. Convergence time is measured in seconds against Dijkstra ground truth. |
| **Experiments** | Link-state vs distance-vector across network sizes, with charts and per-trial CSV export. Also the original DV scaling study. |
| **Library** | Topologies saved in SQLite, the Internet Topology Zoo (or import any `.gml`), and the history of every run with CSV export. |

## Architecture

```mermaid
flowchart LR
  subgraph Browser["Browser (static/)"]
    core["app.js<br/>graph, stepper, Dijkstra/DV views"]
    mods["js/ modules<br/>linkstate, lab-forwarding, live,<br/>experiments, library, quiz"]
    core <--> mods
  end
  subgraph Flask["Flask API (backend/app.py)"]
    sim["Simulators<br/>algorithms.py (Dijkstra, DV)<br/>linkstate.py (LSA flooding)<br/>forwarding.py (data plane)<br/>experiments.py"]
    zoo["topozoo.py<br/>GML import"]
    db[("storage.py<br/>SQLite: topologies, run history")]
    ctl["live.py<br/>controller + convergence clock"]
  end
  subgraph UDP["Real UDP sockets (127.0.0.1:5200+)"]
    r1["emulator.Router A"] <-->|"ROUTECAST packets<br/>(packets.py)"| r2["emulator.Router B"]
    r2 <--> r3["emulator.Router C"]
  end
  Browser -- "JSON over HTTP" --> Flask
  ctl --> UDP
  UDP -. "capture" .-> ws["Wireshark +<br/>wireshark/routecast.lua"]
  node["router_node.py<br/>one router per process / laptop"] <-->|UDP over LAN| UDP
```

- **One wire format** (`backend/packets.py`) is shared by the emulator, the simulators (so
  simulated byte counts equal real packet sizes) and the Wireshark dissector.
- **Simulations are deterministic** (seeded) and checked against NetworkX in the tests.
- **Time units:** one DV round = one LS tick = one link traversal, so the protocols compare fairly.

## The protocols as implemented

**Distance vector (RIP-style)**: periodic updates with jitter, triggered updates, route timeout
then garbage collection, optional hold-down, split horizon / poison reverse, infinity = 32
(RIP uses 16; 32 leaves room for weighted links).

**Link-state (OSPF-style)**: HELLOs with a dead interval, two-way check before a link is used,
LSAs with sequence numbers flooded reliably (acknowledged and retransmitted), full database
sync when an adjacency comes up, SPF after every database change.

Default live timers are scaled down so a demo takes seconds (RIP's 30 s update becomes 2 s,
OSPF's 10 s hello becomes 1 s) and can be sped up a further 2x or 4x in the UI.

## Live network, Wireshark and multiple laptops

1. Copy `wireshark/routecast.lua` into `%APPDATA%\Wireshark\plugins\` and restart Wireshark.
2. Start a live network in the **Live network** tab.
3. In Wireshark, capture on *Adapter for loopback traffic capture* and filter `routecast`.
   Try `routecast.type == 3` (LSAs) or `routecast.dv.metric == 32` (poisoned routes).

To run routers on separate machines: press **Download multi-machine config**, set each
router's `host` to the laptop's IP, copy the file to every laptop, and on each one run

    python backend/router_node.py --config routecast-network.json --name A

(allow UDP through the firewall). Each process prints its routing table every few seconds;
stop one with Ctrl+C and watch the others time it out.

## Results

`docs/TEST_PLAN.md` describes what is tested and how; `docs/results/RESULTS.md` has the
measured numbers (regenerate them with `scripts/run_benchmarks.py`). Highlights:

- On 6 real ISP backbones (173 link failures), link-state re-converged 1.7x to 4.6x faster
  than plain distance-vector and lost the fewest data packets (at most 0.3%).
- Split horizon and poison reverse converge faster than plain DV but, for failures with a
  backup path, lose more packets (about 1-5% vs 0.3-4%), because they create black holes
  instead of short loops.
- When a failure partitions the network, plain DV counts to infinity (about 30 rounds);
  split horizon and poison reverse cut this to about 20; link-state needs about 5 ticks.
- Over real UDP (timers at 4x), a cut link converges in about 0.01 s (LS) or 0.2 s (DV),
  while a silent failure takes about the dead interval (0.92 s, LS) or route timeout
  (1.8 s, DV), exactly as the timers predict.

## Project layout

    backend/
      app.py            Flask API and static server
      algorithms.py     Dijkstra, synchronous distance-vector, failure lab, random topologies
      linkstate.py      OSPF-style LSA flooding simulation and SPF with the two-way check
      forwarding.py     data packets during convergence (loops, black holes, loss)
      experiments.py    link-state vs distance-vector comparisons
      packets.py        ROUTECAST binary wire format
      emulator.py       a real UDP router (RIP-style DV or OSPF-style LS)
      live.py           runs a network of emulated routers and measures convergence
      router_node.py    run one router as its own process (multi-machine demo)
      storage.py        SQLite persistence
      topozoo.py        Internet Topology Zoo / GML import
    static/             index.html, app.js (core), js/ (feature modules), style.css
    data/topologyzoo/   bundled GML networks (CC BY 4.0)
    wireshark/          Lua dissector
    scripts/            benchmark runner
    tests/              pytest suite (simulators, storage, API, live UDP)
    docs/               test plan, measured results, report, demo video and team guide

## Team

| Member | GitHub | Modules |
|---|---|---|
| Abdul Manan | @mananmughal1506 | Live UDP emulation, RIP timers and hold-down, Wireshark dissector |
| Mahad | @mahadmady52-cmd | Core simulator and UI, link-state flooding, packet forwarding animation, quiz mode |
| Ibrahim | @justsomeguy2401 | SQLite storage, experiments suite and benchmarks, Topology Zoo import, CI |

## Data and credits

Network topologies: *The Internet Topology Zoo*, S. Knight, H. X. Nguyen, N. Falkner, R. Bowden
and M. Roughan, IEEE Journal on Selected Areas in Communications, 2011
(http://www.topology-zoo.org), licensed CC BY 4.0. Graph drawing: vis-network (MIT/Apache-2.0).
