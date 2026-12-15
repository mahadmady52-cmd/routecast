"""Import real ISP and research networks from the Internet Topology Zoo (GML files).

Data: The Internet Topology Zoo, S. Knight, H. X. Nguyen, N. Falkner, R. Bowden, M. Roughan,
IEEE JSAC 2011. http://www.topology-zoo.org (CC BY 4.0). Bundled files live in
data/topologyzoo/.

Link costs come from the great-circle distance between the two cities (so long-haul links
cost more, like propagation delay), scaled into 1..MAX_ZOO_COST. "hops" mode gives every
link cost 1.
"""
from __future__ import annotations

import math
import os
import re

import networkx as nx

from algorithms import INF

ZOO_DIR = os.path.join(os.path.dirname(__file__), "..", "data", "topologyzoo")
MAX_ZOO_ROUTERS = 50
MAX_ZOO_COST = 20
CANVAS = 900  # width of the drawing area the positions are scaled into

DESCRIPTIONS = {
    "Abilene": "Internet2's Abilene research backbone, USA (2000s)",
    "Nsfnet": "NSFNET T1 backbone, USA (1991), a direct ancestor of today's Internet",
    "Sprint": "Sprint's US backbone",
    "Arpanet19728": "ARPANET in 1972, the first packet-switched network",
    "Janetbackbone": "Janet, the UK academic network backbone",
    "Geant2012": "GEANT pan-European research network (2012)",
}


def list_bundled() -> list[dict]:
    out = []
    for fname in sorted(os.listdir(ZOO_DIR)):
        if not fname.lower().endswith(".gml"):
            continue
        name = fname[:-4]
        g = _largest_component(_read(os.path.join(ZOO_DIR, fname)))
        out.append({"name": name, "routers": g.number_of_nodes(), "links": g.number_of_edges(),
                    "description": DESCRIPTIONS.get(name, "")})
    return out


def load_bundled(name: str, cost_mode: str = "distance") -> dict:
    if not re.fullmatch(r"[A-Za-z0-9_]+", name or ""):
        raise ValueError("Invalid topology name")
    path = os.path.join(ZOO_DIR, name + ".gml")
    if not os.path.isfile(path):
        raise LookupError(f"No bundled Topology Zoo network called {name!r}")
    result = convert(_read(path), cost_mode)
    result["name"] = name
    result["description"] = DESCRIPTIONS.get(name, "")
    return result


def load_gml_text(text: str, cost_mode: str = "distance") -> dict:
    if len(text) > 2_000_000:
        raise ValueError("GML file is too large")
    try:
        g = nx.parse_gml(text, label="id")
    except Exception as exc:  # networkx raises several exception types for bad GML
        raise ValueError(f"Could not parse GML: {exc}") from exc
    result = convert(g, cost_mode)
    result["name"] = str(g.graph.get("Network") or g.graph.get("label") or "Imported network")
    result["description"] = "Imported from a GML file"
    return result


def _read(path):
    return nx.read_gml(path, label="id")


def _largest_component(g) -> nx.Graph:
    simple = nx.Graph()
    simple.add_nodes_from(g.nodes(data=True))
    simple.add_edges_from((u, v) for u, v in g.edges() if u != v)  # collapse parallel links, drop loops
    if simple.number_of_nodes() == 0:
        raise ValueError("The network has no routers")
    biggest = max(nx.connected_components(simple), key=len)
    return simple.subgraph(biggest).copy()


def _short_names(g) -> dict:
    """Router names must be 1-8 letters/digits/underscores: derive them from city labels."""
    used, names = set(), {}
    for n, d in g.nodes(data=True):
        label = str(d.get("label", n))
        base = re.sub(r"[^A-Za-z0-9]", "", label.title())[:6] or "R"
        cand, i = base, 2
        while cand in used:
            suffix = str(i)
            cand = base[: 8 - len(suffix)] + suffix
            i += 1
        used.add(cand)
        names[n] = cand
    return names


def _haversine_km(a, b):
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(min(1.0, h)))


def convert(g, cost_mode: str = "distance") -> dict:
    if cost_mode not in ("distance", "hops"):
        raise ValueError("cost_mode must be 'distance' or 'hops'")
    original = g.number_of_nodes()
    g = _largest_component(g)
    if g.number_of_nodes() > MAX_ZOO_ROUTERS:
        raise ValueError(f"Network has {g.number_of_nodes()} routers; the limit is {MAX_ZOO_ROUTERS}")
    if g.number_of_nodes() < 2:
        raise ValueError("Network needs at least 2 connected routers")
    names = _short_names(g)
    coords = {n: (float(d["Latitude"]), float(d["Longitude"]))
              for n, d in g.nodes(data=True) if "Latitude" in d and "Longitude" in d}

    km = {}
    for u, v in g.edges():
        if u in coords and v in coords:
            km[(u, v)] = _haversine_km(coords[u], coords[v])
    known = sorted(km.values())
    median_km = known[len(known) // 2] if known else None

    def build(max_cost):
        unit = (known[-1] / max_cost) if known else 1.0
        out = []
        for u, v in g.edges():
            if cost_mode == "hops" or not known:
                cost = 1
            elif (u, v) in km:
                cost = max(1, round(km[(u, v)] / unit))
            else:  # a city without coordinates: assume a typical link
                cost = max(1, round(median_km / unit))
            out.append({"source": names[u], "target": names[v], "cost": min(cost, INF - 1)})
        return out, unit

    # Every shortest path must stay below "infinity", or far-apart routers would look
    # unreachable. Shrink the cost scale until the weighted diameter fits.
    max_cost = MAX_ZOO_COST
    while True:
        edges, unit = build(max_cost)
        if _weighted_diameter(names.values(), edges) < INF or max_cost == 1:
            break
        max_cost -= 1
    if _weighted_diameter(names.values(), edges) >= INF:
        raise ValueError(f"Network is too wide: some routers are {INF}+ hops apart (infinity)")

    positions = _positions(g, coords, names)
    labels = {names[n]: str(d.get("label", n)) for n, d in g.nodes(data=True)}
    return {
        "topology": {"nodes": [names[n] for n in g.nodes()], "edges": edges},
        "positions": positions,
        "labels": labels,
        "cost_mode": cost_mode,
        "km_per_cost_unit": round(unit, 1) if known and cost_mode == "distance" else None,
        "max_link_cost": max(e["cost"] for e in edges),
        "dropped_routers": original - g.number_of_nodes(),
        "missing_coordinates": g.number_of_nodes() - len(coords),
    }


def _weighted_diameter(nodes, edges) -> int:
    g = nx.Graph()
    g.add_nodes_from(nodes)
    g.add_weighted_edges_from((e["source"], e["target"], e["cost"]) for e in edges)
    return max(max(d.values()) for _, d in nx.all_pairs_dijkstra_path_length(g))


def _positions(g, coords, names) -> dict:
    """Map positions: equirectangular projection; routers without coordinates are placed
    by a spring layout that keeps the geographic ones fixed."""
    if coords:
        mean_lat = math.radians(sum(c[0] for c in coords.values()) / len(coords))
        xy = {n: (c[1] * math.cos(mean_lat), -c[0]) for n, c in coords.items()}
    else:
        xy = {}
    if len(xy) < g.number_of_nodes():
        if xy:
            pos = nx.spring_layout(g, pos=xy, fixed=list(xy), seed=1)
        else:
            pos = nx.kamada_kawai_layout(g)
        xy = {n: (float(p[0]), float(p[1])) for n, p in pos.items()}
    xs, ys = [p[0] for p in xy.values()], [p[1] for p in xy.values()]
    span = max(max(xs) - min(xs), max(ys) - min(ys)) or 1.0
    cx, cy = (max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2
    return {names[n]: [round((p[0] - cx) / span * CANVAS), round((p[1] - cy) / span * CANVAS)] for n, p in xy.items()}
