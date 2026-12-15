"""Run ONE ROUTECAST router as its own process, for example one per laptop on a LAN.

    python backend/router_node.py --config network.json --name A

network.json (the web app's Live tab can download one for the current topology):

    {"protocol": "dv", "dv_mode": "poison", "timers": {},
     "routers": {"A": {"host": "192.168.1.10", "port": 5200},
                 "B": {"host": "192.168.1.11", "port": 5201}},
     "links": [{"source": "A", "target": "B", "cost": 1}]}

The router binds to 0.0.0.0 on its own port, so the other machines can reach it, and prints
its routing table every few seconds. Stop it with Ctrl+C (the others will notice through
their timers, exactly like a real router crash).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))

from algorithms import INF  # noqa: E402
from emulator import Link, Router, Timers  # noqa: E402

QUIET_KINDS = {"tx", "rx"}


def load_config(path: str, name: str) -> dict:
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    if name not in cfg.get("routers", {}):
        raise SystemExit(f"Router {name!r} is not in {path}")
    return cfg


def build_router(cfg: dict, name: str, bind_host: str, verbose: bool) -> Router:
    me = cfg["routers"][name]
    links = {}
    for e in cfg["links"]:
        if name in (e["source"], e["target"]):
            nbr = e["target"] if e["source"] == name else e["source"]
            peer = cfg["routers"][nbr]
            links[nbr] = Link(nbr, (peer["host"], int(peer["port"])), int(e["cost"]))

    def show(ev):
        if verbose or ev["kind"] not in QUIET_KINDS:
            detail = {k: v for k, v in ev.items() if k not in ("t", "router", "kind")}
            print(f"[{ev['t']:8.2f}s] {ev['kind']:<14} {detail}", flush=True)

    return Router(name, (bind_host, int(me["port"])), links, cfg.get("protocol", "dv"),
                  cfg.get("dv_mode", "poison"), Timers.from_dict(cfg.get("timers")), emit=show)


def print_table(r: Router):
    snap = r.snapshot()
    print(f"\n--- routing table of {r.rname} ({r.protocol.upper()}) ---")
    print(f"{'dest':<10}{'cost':>6}  next hop")
    for d, e in sorted(snap["table"].items()):
        cost = "inf" if e["cost"] >= INF else e["cost"]
        print(f"{d:<10}{cost:>6}  {e['next_hop'] or '-'}")
    print(flush=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", required=True, help="network JSON file")
    ap.add_argument("--name", required=True, help="which router in the file this process is")
    ap.add_argument("--bind", default="0.0.0.0", help="local address to bind (default 0.0.0.0)")
    ap.add_argument("--every", type=float, default=5.0, help="seconds between table printouts")
    ap.add_argument("--verbose", action="store_true", help="also log every packet sent and received")
    args = ap.parse_args(argv)

    cfg = load_config(args.config, args.name)
    r = build_router(cfg, args.name, args.bind, args.verbose)
    print(f"Router {args.name} listening on UDP {args.bind}:{cfg['routers'][args.name]['port']} "
          f"with neighbours {', '.join(r.links) or 'none'}", flush=True)
    r.start()
    try:
        while r.is_alive():
            time.sleep(args.every)
            print_table(r)
    except KeyboardInterrupt:
        print("stopping...")
    finally:
        r.stop()
        r.join(timeout=2)


if __name__ == "__main__":
    main()
