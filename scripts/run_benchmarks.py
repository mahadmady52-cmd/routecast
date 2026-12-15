"""Reproduce every number in docs/TEST_PLAN.md.

    python scripts/run_benchmarks.py            # full run (a few minutes)
    python scripts/run_benchmarks.py --quick    # smaller, for a smoke test

Writes CSV files and a Markdown summary into docs/results/. All randomness is seeded, so
the simulated results are identical on every machine; the live (real UDP) timings vary by a
few milliseconds because they depend on the operating system's scheduler.
"""
from __future__ import annotations

import argparse
import csv
import os
import statistics
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "backend"))

import algorithms as alg  # noqa: E402
import experiments as ex  # noqa: E402
import live  # noqa: E402
import topozoo  # noqa: E402

OUT = os.path.join(HERE, "..", "docs", "results")


def write_csv(name, rows):
    path = os.path.join(OUT, name)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    return path


def scaling(sizes, trials):
    md = []
    for failure in ("redundant", "bridge"):
        out = ex.protocol_scaling(sizes, trials=trials, failure=failure, seed=1)
        write_csv(f"scaling_{failure}_raw.csv", out["raw"])
        rows = []
        for r in out["rows"]:
            row = {"routers": r["n"], "trials": r["trials_used"]}
            for p in ex.PROTOCOLS:
                for k in ("time", "messages", "bytes", "loss_rate", "correct_rate"):
                    row[f"{p}_{k}"] = r[p][k]
            rows.append(row)
        write_csv(f"scaling_{failure}_summary.csv", rows)
        title = "link with a backup path" if failure == "redundant" else "link whose loss splits the network"
        md.append(f"### Failure of a {title} ({trials} random networks per size)\n")
        md.append("| Routers | Time LS / none / split / poison | Messages LS / none / split / poison | Packets lost LS / none / split / poison | Correct |")
        md.append("|---|---|---|---|---|")
        for r in out["rows"]:
            t = " / ".join(str(r[p]["time"]) for p in ex.PROTOCOLS)
            m = " / ".join(str(round(r[p]["messages"])) for p in ex.PROTOCOLS)
            lo = " / ".join(f'{round(r[p]["loss_rate"] * 100, 1)}%' for p in ex.PROTOCOLS)
            ok = min(r[p]["correct_rate"] for p in ex.PROTOCOLS)
            md.append(f"| {r['n']} | {t} | {m} | {lo} | {round(ok * 100)}% |")
        md.append("")
    return md


def zoo():
    rows, md = [], ["### Real networks (Internet Topology Zoo), every redundant link failed in turn\n",
                    "| Network | Routers | Failures | Avg time LS / DV none / DV poison | Avg packets lost LS / DV none / DV poison |",
                    "|---|---|---|---|---|"]
    for meta in topozoo.list_bundled():
        topo = topozoo.load_bundled(meta["name"])["topology"]
        cands = alg._failure_candidates(topo, "redundant")
        acc = {p: {"time": [], "loss": []} for p in ex.PROTOCOLS}
        for e in cands:
            change = {"type": "remove_edge", "source": e["source"], "target": e["target"]}
            out = ex.compare_protocols(topo, change, traffic_pairs=150)
            for r in out["results"]:
                acc[r["protocol"]]["time"].append(r["time_to_converge"])
                acc[r["protocol"]]["loss"].append(r["traffic"]["loss_rate"])
                rows.append({"network": meta["name"], "failed_link": f'{e["source"]}-{e["target"]}',
                             "protocol": r["protocol"], "time_to_converge": r["time_to_converge"],
                             "messages": r["messages"], "bytes": r["bytes"],
                             "loss_rate": r["traffic"]["loss_rate"], "correct": r["correct"]})
        avg = {p: (statistics.mean(a["time"]), statistics.mean(a["loss"])) for p, a in acc.items()}
        md.append(f"| {meta['name']} | {meta['routers']} | {len(cands)} | "
                  f"{avg['ls'][0]:.2f} / {avg['none'][0]:.2f} / {avg['poison'][0]:.2f} | "
                  f"{avg['ls'][1] * 100:.1f}% / {avg['none'][1] * 100:.1f}% / {avg['poison'][1] * 100:.1f}% |")
    write_csv("topology_zoo.csv", rows)
    md.append("")
    return md


def wait(net, timeout=30.0):
    end = time.time() + timeout
    while net.pending is not None and time.time() < end:
        time.sleep(0.02)
    return net.measurements[-1]


def live_runs(repeats, speed):
    topo = alg.SAMPLES["classic"]["topology"]
    scenarios = [("cut", "C", "F"), ("silent", "C", "F")]
    configs = [("dv", "poison"), ("dv", "none"), ("ls", "poison")]
    rows = []
    port = 5600
    for proto, mode in configs:
        for state, a, b in scenarios:
            for i in range(repeats):
                net = live.LiveNetwork(topo, protocol=proto, dv_mode=mode, speed=speed, base_port=port, seed=i)
                port += 10
                net.start()
                try:
                    wait(net)
                    time.sleep(0.3)
                    before = net.snapshot()["totals"]["tx_packets"]
                    net.set_link(a, b, state=state)
                    m = wait(net)
                    after = net.snapshot()["totals"]["tx_packets"]
                finally:
                    net.stop()
                rows.append({"protocol": proto, "dv_mode": mode if proto == "dv" else "", "failure": state,
                             "repeat": i, "status": m["status"], "seconds": m["seconds"],
                             "packets_during_recovery": after - before, "speed": speed})
    write_csv("live_udp.csv", rows)
    t = live.Timers.from_dict(None, speed)
    md = [f"### Live emulation over real UDP (classic 6-router network, link C-F fails, timers at {speed}x, {repeats} runs each)\n",
          f"Timers at this speed: DV route timeout {t.route_timeout:.2f} s, LS dead interval {t.dead_interval:.2f} s.\n",
          "| Protocol | Failure | Median convergence (s) | Min / max (s) | Packets sent during recovery (median) |",
          "|---|---|---|---|---|"]
    for proto, mode in configs:
        for state, _, _ in scenarios:
            sel = [r for r in rows if r["protocol"] == proto and (r["dv_mode"] == mode or proto == "ls") and r["failure"] == state
                   and r["status"] == "converged"]
            if not sel:
                continue
            secs = [r["seconds"] for r in sel]
            name = "OSPF-style LS" if proto == "ls" else f"RIP-style DV ({mode})"
            md.append(f"| {name} | {state} | {statistics.median(secs):.2f} | {min(secs):.2f} / {max(secs):.2f} | "
                      f"{statistics.median(r['packets_during_recovery'] for r in sel):.0f} |")
    md.append("")
    return md


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    args = ap.parse_args()
    os.makedirs(OUT, exist_ok=True)
    sizes = [5, 10, 20] if args.quick else [5, 10, 15, 20, 25, 30]
    trials = 3 if args.quick else 10
    started = time.time()
    md = ["# ROUTECAST measured results\n",
          f"Generated by `scripts/run_benchmarks.py{' --quick' if args.quick else ''}`. "
          "Time is in rounds (distance-vector) or ticks (link-state); both equal one link traversal. "
          "Packets lost = share of data packets (one per routable router pair, every tick until the slowest protocol "
          "converged) that did not arrive.\n"]
    md += scaling(sizes, trials)
    md += zoo()
    md += live_runs(2 if args.quick else 5, speed=4.0)
    md.append(f"_Total run time: {time.time() - started:.0f} s._\n")
    path = os.path.join(OUT, "RESULTS.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(md))
    print("\n".join(md))
    print(f"\nWrote {path}")


if __name__ == "__main__":
    main()
