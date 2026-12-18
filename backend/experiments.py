"""Head-to-head experiments: link-state vs distance-vector (three loop-prevention modes).

Every protocol faces the same topology and the same failure. For each one we measure:
  * time to re-converge (rounds / ticks, both = one link traversal),
  * control messages and bytes on the wire,
  * whether the final tables are correct,
  * data packets lost while routing was converging (see forwarding.traffic_loss).
"""
from __future__ import annotations

import random

import algorithms as alg
import forwarding as fwd
import linkstate as ls

PROTOCOLS = ("ls", "none", "split", "poison")
PROTOCOL_NAMES = {"ls": "Link-state (OSPF-style)", "none": "DV: no loop prevention",
                  "split": "DV: split horizon", "poison": "DV: poison reverse"}


def _truth(topology):
    return {n: alg.dijkstra(topology, n)["dist"] for n in alg.build_adj(topology)}


def compare_protocols(topology: dict, change: dict, max_rounds: int = 60,
                      traffic_pairs: int = 400) -> dict:
    """Run every protocol on one failure and return their metrics and timelines."""
    after_topology = alg.apply_change(topology, change)
    adj_after = alg.build_adj(after_topology)
    truth = _truth(after_topology)

    timelines, results = {}, []
    ls_out = ls.ls_failure(topology, change)
    ls_run = ls_out["after"]["run"]
    timelines["ls"] = [t["tables"] for t in ls_run["ticks"]]
    results.append({
        "protocol": "ls", "converged": ls_run["converged"],
        "time_to_converge": ls_run["ticks_to_converge"],
        "messages": ls_run["messages"], "bytes": ls_run["bytes"],
        "updates": sum(len(t["changes"]) for t in ls_run["ticks"]),
        "count_to_infinity": False,
        "correct": alg._matches_truth(ls_run["final_tables"], truth),
    })
    for mode in alg.DV_MODES:
        run = alg.dv_failure(topology, change, mode, max_rounds)["after"]["run"]
        timelines[mode] = [r["tables"] for r in run["rounds"]]
        results.append({
            "protocol": mode, "converged": run["converged"],
            "time_to_converge": run["rounds_to_converge"] if run["converged"] else run["total_rounds"],
            "messages": run["messages"], "bytes": run["bytes"],
            "updates": run["total_updates"],
            "count_to_infinity": run["count_to_infinity"],
            "correct": alg._matches_truth(run["final_tables"], truth),
        })

    window = max(r["time_to_converge"] for r in results)
    for r in results:
        traffic = fwd.traffic_loss(timelines[r["protocol"]], adj_after, window, max_pairs=traffic_pairs)
        r["traffic"] = {k: traffic[k] for k in ("sent", "lost", "loss_rate", "totals", "per_tick", "pairs", "sampled")}
    return {"change": change, "window": window, "results": results,
            "names": PROTOCOL_NAMES, "link_state": ls_out}


def protocol_scaling(sizes: list[int], trials: int = 5, failure: str = "redundant",
                     max_cost: int = 3, seed: int = 1, traffic_pairs: int = 120) -> dict:
    """Average every metric of compare_protocols over random networks of each size."""
    if failure not in ("redundant", "bridge"):
        raise ValueError("failure must be 'redundant' or 'bridge'")
    if not sizes or len(sizes) > 8:
        raise ValueError("Give between 1 and 8 network sizes")
    if not isinstance(trials, int) or not 1 <= trials <= 20:
        raise ValueError("Trials must be between 1 and 20")
    rows, raw = [], []
    for n in sizes:
        if not 3 <= n <= alg.MAX_ROUTERS:
            raise ValueError(f"Network sizes must be between 3 and {alg.MAX_ROUTERS}")
        acc = {p: {"time": [], "messages": [], "bytes": [], "loss": [], "correct": 0} for p in PROTOCOLS}
        used = 0
        for t in range(trials):
            topo = alg.random_topology(n, extra_edges=n // 2 if failure == "redundant" else n // 4,
                                       max_cost=max_cost, seed=seed * 1_000_003 + n * 1009 + t)["topology"]
            cands = alg._failure_candidates(topo, failure)
            if not cands:
                continue
            e = random.Random(seed + n * 31 + t).choice(cands)
            change = {"type": "remove_edge", "source": e["source"], "target": e["target"]}
            out = compare_protocols(topo, change, traffic_pairs=traffic_pairs)
            used += 1
            for r in out["results"]:
                a = acc[r["protocol"]]
                a["time"].append(r["time_to_converge"])
                a["messages"].append(r["messages"])
                a["bytes"].append(r["bytes"])
                a["loss"].append(r["traffic"]["loss_rate"])
                a["correct"] += 1 if r["correct"] else 0
                raw.append({"n": n, "trial": t, "failed_link": f'{e["source"]}-{e["target"]}',
                            "protocol": r["protocol"], "time_to_converge": r["time_to_converge"],
                            "messages": r["messages"], "bytes": r["bytes"],
                            "packets_sent": r["traffic"]["sent"], "packets_lost": r["traffic"]["lost"],
                            "loss_rate": r["traffic"]["loss_rate"], "correct": r["correct"],
                            "count_to_infinity": r["count_to_infinity"]})

        def avg(xs, digits=2):
            return round(sum(xs) / len(xs), digits) if xs else None

        rows.append({"n": n, "trials_used": used, **{
            p: {"time": avg(a["time"]), "messages": avg(a["messages"]), "bytes": avg(a["bytes"]),
                "loss_rate": avg(a["loss"], 4), "correct_rate": round(a["correct"] / used, 2) if used else None}
            for p, a in acc.items()}})
    return {"failure": failure, "trials": trials, "max_cost": max_cost, "seed": seed,
            "protocols": list(PROTOCOLS), "names": PROTOCOL_NAMES, "rows": rows, "raw": raw}
