# ROUTECAST team guide

What every member built, the key concepts, the headline results and the 2-minute presentation script.

Deliverables in this folder:

- [Project report (PDF)](ROUTECAST_Project_Report.pdf)
- [Demo video (MP4, 2:11)](ROUTECAST_demo.mp4)

## What ROUTECAST is

ROUTECAST is a web app that shows how routers find paths and measures how fast two families of routing protocols recover when something breaks. Our headline result: link-state re-converges 1.7x to 4.6x faster than distance-vector on 6 real ISP backbones and loses almost no packets.

The app works at three levels:

1. **Simulation (for learning):** step through Dijkstra, distance-vector rounds and link-state flooding one step at a time.
2. **Experiments (for measuring):** fail links on random networks and real ISP maps, then compare link-state with three distance-vector variants by time, messages, bytes and lost packets.
3. **Live emulation (real networking):** every router is a real UDP socket on 127.0.0.1 sending real binary packets, which Wireshark can capture and decode with our own dissector.

Stack: Python 3.11+ with Flask on the backend, plain JavaScript with vis-network in the browser, SQLite for storage, pytest for 58 tests, GitHub Actions for CI. Run it with `python backend/app.py` and open http://127.0.0.1:5000.

## How the pieces fit together

![ROUTECAST architecture, coloured by owner](architecture.png)

The browser only draws and sends requests. All routing logic runs in Python: the simulators answer instantly, while the live controller starts real router threads that talk over UDP, which Wireshark can capture.

## Who did what

Each member owns a set of modules and must be able to explain them alone in the viva. The report, demo video and viva prep are shared.

| Member | Modules | Main files |
| --- | --- | --- |
| Mahad (@mahadmady52-cmd) | Core simulator and UI, link-state flooding, packet forwarding animation, quiz mode | `backend/algorithms.py`, `linkstate.py`, `forwarding.py`, `static/app.js`, `js/linkstate.js`, `js/lab-forwarding.js`, `js/quiz.js` |
| Abdul Manan (@mananmughal1506) | Live UDP emulation, RIP timers and hold-down, wire format, Wireshark dissector | `backend/packets.py`, `emulator.py`, `live.py`, `router_node.py`, `wireshark/routecast.lua`, `js/live.js` |
| Ibrahim (@justsomeguy2401) | SQLite storage, experiments and benchmarks, Topology Zoo import, CI | `backend/storage.py`, `experiments.py`, `topozoo.py`, `scripts/run_benchmarks.py`, `.github/workflows/ci.yml`, `js/experiments.js`, `js/library.js` |

### Mahad: the simulators and the UI

- **Dijkstra** (`algorithms.py`): records every step (settled set, tentative distances, relaxations) so the UI can replay it. Checked against NetworkX in tests.
- **Distance vector** (`algorithms.py`): synchronous Bellman-Ford rounds with three variants: none, split horizon, poison reverse. Infinity is 32. Shows count-to-infinity when a failure splits the network.
- **Failure lab**: fail a link, change a cost or kill a router, then compare link-state and the three DV variants side by side.
- **Link-state flooding** (`linkstate.py`): each router floods an LSA with a sequence number. Duplicates are dropped, every LSA is acknowledged, and SPF (Dijkstra) reruns after each database change. A link is used only if both ends report it (the two-way check).
- **Packet forwarding** (`forwarding.py`): sends data packets while routes are still settling. A packet either arrives, loops until its TTL expires, or hits a black hole (no route). This gives the packet-loss metric.
- **Quiz mode** (`quiz.js`): before each step the user predicts the next router Dijkstra settles, or the next DV table entry. The score is saved.
- Mahad also built the random topology generator, save/load and the dark UI with vis-network.

Viva focus: Dijkstra vs Bellman-Ford, why count-to-infinity happens, how split horizon and poison reverse help, why link-state floods instead of sharing tables.

### Abdul Manan: real networking

- **Wire format** (`packets.py`): a binary packet layout (header with magic, version, type and sender, then HELLO, DV update, LSA, ACK or DATA payload). Router names are 1 to 8 ASCII characters. The simulators use the same format, so simulated byte counts equal real packet sizes.
- **Emulated router** (`emulator.py`): one thread and one UDP socket per router on 127.0.0.1:5200 and up.
  - RIP-style DV: periodic updates with jitter, triggered updates, route timeout, garbage collection, optional hold-down, split horizon or poison reverse.
  - OSPF-style LS: HELLOs with a dead interval, two-way check, reliable flooding with ACK and retransmit, database sync when a neighbour comes up, SPF.
- **Live controller** (`live.py`): starts the network, cuts links (carrier loss), fails them silently (only timers notice), adds loss or delay, crashes and restarts routers, sends pings. A monitor thread compares every routing table against Dijkstra and records convergence time in seconds.
- **Wireshark dissector** (`routecast.lua`): decodes ROUTECAST packets so the capture shows field names. Filter `routecast` on the loopback adapter.
- **Multi-laptop mode** (`router_node.py`): runs one router per process, so routers can live on different machines on the same LAN.

Viva focus: why UDP, what the timers do, why a silent failure takes as long as the dead interval or route timeout, what hold-down prevents, how the dissector parses a packet.

### Ibrahim: data, experiments and quality

- **SQLite storage** (`storage.py`): two tables, saved topologies and run history. Every simulation, experiment and live session is logged automatically and can be exported to CSV.
- **Experiments** (`experiments.py`): for each network size it builds random networks, fails a link (one with a backup path, or a bridge that splits the network) and measures all four protocols. Results feed the charts in the Experiments tab.
- **Topology Zoo import** (`topozoo.py`): reads real ISP maps in GML format with networkx (Abilene, NSFNET, ARPANET 1972, GEANT, Janet, Sprint). Link cost is either 1 per hop or the great-circle distance between cities.
- **Benchmarks** (`scripts/run_benchmarks.py`): regenerates every number in `docs/results/` in about 2 minutes.
- **CI** (`.github/workflows/ci.yml`): runs the 58 tests on Linux and Windows with Python 3.11 and 3.13 on every pull request.

Viva focus: how a fair comparison is set up (same networks, same failures, 1 round = 1 tick = 1 link traversal), what the results show, what the database schema stores, what CI checks.

## Key concepts everyone should know

| Concept | One-line explanation |
| --- | --- |
| Link-state (OSPF) | Every router learns the whole map by flooding LSAs, then runs Dijkstra itself. Fast and loop-free, but more control traffic. |
| Distance vector (RIP) | Each router only tells neighbours its distance to each destination (Bellman-Ford). Simple, but slow to learn bad news. |
| Convergence | The moment every routing table matches the true shortest paths again. We measure the time it takes. |
| Count-to-infinity | After a failure, two DV routers keep advertising the dead route to each other, raising the cost by 1 each round until it hits infinity (32). |
| Split horizon | Do not advertise a route back to the neighbour you learned it from. |
| Poison reverse | Advertise it back, but with cost infinity, so the neighbour drops it at once. |
| Hold-down | After a route dies, ignore good news about it for a while, so stale news cannot revive it. |
| Routing loop / black hole | During convergence a packet may bounce between routers until its TTL expires (loop), or reach a router with no route (black hole). Both count as lost packets. |
| Cut vs silent failure | A cut is noticed at once (carrier loss). A silent failure is only noticed when HELLOs or updates stop, after the dead interval (LS) or route timeout (DV). |
| Time unit | 1 DV round = 1 LS tick = 1 link traversal, so the protocols are compared fairly. |
| Why UDP | Routing protocols send small periodic messages and handle loss themselves (RIP itself uses UDP port 520). |

## Results in numbers

Link-state wins on speed and packet loss everywhere. Distance-vector only wins on simplicity. All numbers come from [`results/RESULTS.md`](results/RESULTS.md).

**Real ISP backbones, every redundant link failed in turn (173 failures):**

| Network | Routers | Avg time LS / DV none / DV poison | Packets lost LS / DV none / DV poison |
| --- | --- | --- | --- |
| Abilene | 11 | 3.00 / 6.07 / 4.43 | 0.1% / 1.1% / 2.5% |
| ARPANET 1972 | 29 | 7.16 / 20.28 / 14.09 | 0.2% / 0.7% / 3.1% |
| GEANT 2012 | 40 | 3.98 / 6.94 / 5.96 | 0.0% / 0.2% / 0.4% |
| Janet backbone | 29 | 3.04 / 9.53 / 6.11 | 0.0% / 0.3% / 0.5% |
| NSFNET | 13 | 2.83 / 8.33 / 4.75 | 0.3% / 1.1% / 2.2% |
| Sprint | 11 | 1.59 / 7.29 / 3.18 | 0.0% / 0.9% / 1.6% |

**Three findings to quote:**

- **Partition:** when a failure splits the network, plain DV counts to infinity (about 30 rounds). Split horizon and poison reverse cut that to about 20. Link-state needs about 5 ticks.
- **Surprise:** with a backup path, split horizon and poison reverse converge faster than plain DV but lose more packets (black holes instead of short loops).
- **Real UDP (timers at 4x):** a cut link converges in 0.01 s (LS) or 0.2 s (DV). A silent failure takes 0.92 s (LS) or 1.8 s (DV), matching the dead interval and route timeout.

## 2-minute presentation script

About 290 words, roughly 40 seconds per speaker. Keep the app open on the Dijkstra tab when you start.

| Time | Speaker | Say | Show |
| --- | --- | --- | --- |
| 0:00 to 0:40 | Mahad | "Assalam o Alaikum. We are presenting ROUTECAST, a routing simulator, emulator and visualizer. Routers must find the shortest path, and when a link fails they must find a new one. There are two families of protocols: link-state, like OSPF, where every router learns the full map and runs Dijkstra, and distance-vector, like RIP, where routers only share distances with neighbours. Here you can step through Dijkstra, and here distance-vector. When I fail this link, plain distance-vector counts to infinity, while split horizon and poison reverse stop it sooner. Quiz mode lets students predict each step." | Dijkstra tab, DV tab, Failure lab: fail a bridge link, then flooding tab |
| 0:40 to 1:20 | Abdul Manan | "Simulation is not enough, so we built real networking. In the Live tab every router is a real UDP socket on this laptop, sending our own binary packets with real RIP and OSPF timers. When I cut a link, link-state recovers in about 10 milliseconds. A silent failure takes about one dead interval, exactly as the protocol predicts. Here is a ping finding the new path. And in Wireshark our own dissector decodes every packet: HELLOs, LSAs, acknowledgements and DV updates." | Live tab: start LS, cut C-F, ping A to F, then Wireshark |
| 1:20 to 2:00 | Ibrahim | "To compare the protocols fairly we built an experiments suite and imported six real ISP backbones from the Internet Topology Zoo, including Abilene and GEANT. Across 173 link failures, link-state converged 1.7 to 4.6 times faster than distance-vector and lost at most 0.3 percent of packets. Every run is saved in SQLite and can be exported to CSV, and 58 automated tests run on every pull request through GitHub Actions. ROUTECAST shows why the Internet core uses link-state: it is faster and safer, and the cost is more control traffic. Thank you." | Library: load Abilene; Experiments chart; history table |

Tips: rehearse with a timer, keep the app already running, and have the Live network started before Manan speaks if time is tight.

## Demo video

[`ROUTECAST_demo.mp4`](ROUTECAST_demo.mp4) (2:11, 1600x900) is a real recording of the app with subtitles and a computer voice-over. It covers 11 scenes: title, Dijkstra, distance vector, link-state flooding, count-to-infinity, a looping packet, live UDP with RIP-style DV and OSPF-style LS, the GEANT backbone, experiments and run history. To re-record the voice-over in our own voices, use the subtitles as the script.

## Remaining to-dos

- [ ] Fill in the instructor name on the report cover and re-export the PDF
- [ ] Each member reads their own section above and the matching report chapter before the viva
- [ ] Ibrahim accepts the GitHub collaborator invite
- [ ] Install the Wireshark plugin on the demo laptop and do one test capture
- [ ] Optional: re-record the video voice-over in our own voices
- [ ] Rehearse the 2-minute script with a timer
