# ROUTECAST test plan

The project is tested at three levels: correctness of every algorithm against an independent
reference, behaviour of the real networking code, and measurable performance experiments.

## 1. Correctness (automated, `python -m pytest -q tests`, 58 tests)

| Area | What is checked | Reference |
|---|---|---|
| Dijkstra | Distances and paths on 50 random graphs; unreachable nodes | NetworkX `single_source_dijkstra` |
| Distance vector | Converges to the same costs as Dijkstra; no loops once stable; count-to-infinity appears without split horizon and disappears with it; cost increases; router removal | NetworkX, known textbook cases |
| Link-state flooding | Cold start matches NetworkX on 25 random graphs; each router installs each LSA exactly once; acks equal LSAs; two-way check; failures, cost changes and router loss | NetworkX, counting argument |
| Forwarding | Delivery on converged tables; loops during count-to-infinity; packets sent across a failed link; partitioned pairs excluded | Hand-built cases |
| Experiments | All four protocols end with correct tables; link-state is never slower than DV; input validation | Dijkstra ground truth |
| Wire format | Every packet type round-trips; sizes match the size helpers; malformed and truncated packets are rejected | `struct` layouts |
| Storage | Topology create/read/overwrite/delete; run history; CSV escaping | In-memory SQLite |
| Topology Zoo | Every bundled network parses, has valid router names and no shortest path reaching infinity; GML import keeps the largest component | Bundled GML files |
| HTTP API | Simulations are recorded in history; errors return JSON with 400/404 | Flask test client |
| Live emulation | Real UDP routers (both protocols) converge, recover from a cut link, need their timers for a silent failure, forward data along the right path, survive a router crash and restart; a router's own LSA echoed back is not re-flooded; hold-down keeps the garbage timer; bad timers and router names are rejected | Dijkstra on the live topology |

CI (`.github/workflows/ci.yml`) runs the suite on Linux and Windows with Python 3.11 and 3.13,
and checks every front-end script parses.

The browser UI was smoke-tested in headless Chrome: every tab, the quiz, the library, the
live network (both protocols, link cut, router crash, data packet) and a 400 px phone width,
with no JavaScript errors.

## 2. Networking demonstration

| Demo | How | Expected result |
|---|---|---|
| Real packets | Live network tab + Wireshark on the loopback adapter, filter `routecast` | HELLO, DV_UPDATE, LSA, LSA_ACK and DATA packets decoded field by field |
| Carrier loss vs silent failure | Cut a link, then restore it and make it fail silently | Cut: sub-second convergence. Silent: about one route timeout (DV) or dead interval (LS) |
| Packet loss and delay | Set 30% loss on a link with link-state running | LSAs are retransmitted until acknowledged; routes still converge |
| Router crash | Crash a router, then restart it | Neighbours notice through timers; a restarted LS router outbids its stale LSA |
| Multi-machine | `router_node.py` on several laptops with one config file | Routers on different machines exchange routes over the LAN |

## 3. Measurable experiments (`python scripts/run_benchmarks.py`)

Metrics, all for the same failure applied to every protocol:

- **Time to converge**: rounds (DV) or ticks (LS) until the last routing table change; one
  round = one tick = one link traversal. In the live emulator: seconds until every table
  matches Dijkstra on the current network.
- **Control overhead**: messages and bytes sent, using real ROUTECAST packet sizes (LS counts
  LSAs and acknowledgements).
- **Packets lost while converging**: one data packet per routable router pair is injected at
  every tick until the slowest protocol has converged; a packet is lost if it hits a black
  hole, a failed link or loops until its TTL runs out.
- **Correctness**: final tables equal Dijkstra on the new topology.

Workloads:

1. Random connected networks of 5 to 30 routers (10 per size, seeded), failing a link with a
   backup path and, separately, a link whose loss splits the network.
2. Six real backbones from the Internet Topology Zoo, failing every redundant link in turn
   (173 failures).
3. Live UDP emulation on the 6-router sample: cut vs silent failure, 5 runs per protocol.

Measured numbers: [results/RESULTS.md](results/RESULTS.md); raw per-trial data in the CSV files
next to it.
