# Internet Topology Zoo networks

These GML files are unmodified copies from the Internet Topology Zoo
(https://github.com/mroughan/InternetTopologyZoo, http://www.topology-zoo.org).

> S. Knight, H. X. Nguyen, N. Falkner, R. Bowden and M. Roughan, "The Internet Topology Zoo,"
> IEEE Journal on Selected Areas in Communications, vol. 29, no. 9, pp. 1765-1775, 2011.

Licensed under the Creative Commons Attribution 4.0 International licence (CC BY 4.0).
ROUTECAST converts them on load (`backend/topozoo.py`): parallel links are merged, only the
largest connected component is kept, router names are shortened to 8 characters, and link
costs are derived from the great-circle distance between cities.
