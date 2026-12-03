r"""Graph model: A* search with admissible/consistent heuristics, budget routing.

Path finding is done with **A\*** (Week 6 lecture):

    f(n) = g(n) + h(n)

`g` is the exact cost from the start, `h` is an estimate of the remaining cost.
The lecture states that a heuristic must be *admissible* (never overestimate) and
*consistent* (monotone) for A* to stay optimal; both properties are established
below and verified numerically in `selftest.py`.

Heuristic
    The benchmark cities store node coordinates in kilometres, so we use the
    straight-line (Euclidean) distance scaled by a constant `c`:

        h(n) = c * dist(n, target),  c = min over edges of cost(edge) / dist(edge)

    Consistency: for an edge (n -> n'),
        cost(edge) >= c * dist(n, n') >= c * |dist(n,t) - dist(n',t)|
                                  = |h(n) - h(n')|
    (the first inequality is the definition of `c`, the second is the triangle
    inequality), hence h(n) <= cost(edge) + h(n'), and admissibility follows by
    induction along any path. If coordinates are missing (for example in the
    hand-made reference cases) `c` is 0 and A* degenerates to uniform-cost
    search, i.e. to Dijkstra — still exact, just without the speed-up.

Everything else in the project (simulation, metaheuristics) talks to this module
through `path`, `cost`, `km`, `path_band` and `path_budget`, so the search
algorithm can be swapped without touching them.
"""
from __future__ import annotations

import heapq
import math
from collections import defaultdict

INF = float("inf")
TOL = 1e-9


class RoadNetwork:
    """Weighted directed road graph with per-period travel times."""

    def __init__(self, case, heuristic=True):
        self.case = case
        self.period = case["period"]
        self.use_heuristic = heuristic
        self.edges = {e["id"]: e for e in case["edges"]}
        self.out = defaultdict(list)
        for edge in case["edges"]:
            self.out[edge["from"]].append(edge)
        # a road closes at the earliest event mentioning it and stays shut
        self.closed_at = {}
        for event in case["events"]:
            at = float(event["at_minute"])
            for eid in event["edge_ids"]:
                if eid not in self.closed_at or at < self.closed_at[eid]:
                    self.closed_at[eid] = at
        self.coords = {}
        for node in case["nodes"]:
            x, y = node.get("x_km"), node.get("y_km")
            if isinstance(x, (int, float)) and isinstance(y, (int, float)):
                self.coords[node["id"]] = (float(x), float(y))
        self._scale = {}
        self._cache = {}
        self.expansions = 0          # nodes popped from OPEN, for the report
        self.calls = 0               # A* invocations, ditto

    # ------------------------------------------------------------------ #
    # basics
    # ------------------------------------------------------------------ #
    def time(self, edge):
        return edge["travel_minutes"][self.period]

    def edge_km(self, eid):
        return self.edges[eid]["distance_km"]

    def edge_time(self, eid):
        return self.time(self.edges[eid])

    def _step(self, edge, weight):
        """Cost increment as (primary, secondary) for the optimised criterion."""
        if weight == "distance":
            return edge["distance_km"], self.time(edge)
        return self.time(edge), edge["distance_km"]

    # ------------------------------------------------------------------ #
    # heuristic h(n): admissible and consistent
    # ------------------------------------------------------------------ #
    def _heuristic_scale(self, weight):
        """c = min over edges of cost(edge)/euclid(edge); 0 disables the heuristic."""
        if weight in self._scale:
            return self._scale[weight]
        scale = 0.0
        if self.use_heuristic and len(self.coords) == len(self.case["nodes"]):
            best = INF
            for edge in self.edges.values():
                a, b = self.coords.get(edge["from"]), self.coords.get(edge["to"])
                if a is None or b is None:
                    best = 0.0
                    break
                length = math.hypot(a[0] - b[0], a[1] - b[1])
                if length <= 0.0:
                    continue
                ratio = self._step(edge, weight)[0] / length
                if ratio < best:
                    best = ratio
            if best != INF and best > 0.0:
                scale = best * (1.0 - 1e-9)     # guard against floating-point drift
        self._scale[weight] = scale
        return scale

    def heuristic(self, node, target, weight="distance"):
        """h(n) = c * Euclidean distance to the target (0 when no coordinates)."""
        scale = self._heuristic_scale(weight)
        if scale <= 0.0:
            return 0.0
        a, b = self.coords.get(node), self.coords.get(target)
        if a is None or b is None:
            return 0.0
        return scale * math.hypot(a[0] - b[0], a[1] - b[1])

    # ------------------------------------------------------------------ #
    # A* (single criterion) — OPEN/CLOSED exactly as in the lecture
    # ------------------------------------------------------------------ #
    def _astar(self, source, target, weight, forbidden):
        """Return (g_of_target, parent) with parent[n] = edge used to reach n."""
        key = ("astar", source, target, weight, forbidden)
        hit = self._cache.get(key)
        if hit is not None:
            return hit
        self.calls += 1
        if source == target:
            result = ((0.0, 0.0), {})
            self._cache[key] = result
            return result
        g = {source: (0.0, 0.0)}          # g(n), as (primary, secondary)
        parent = {}
        closed = set()                    # CLOSED
        open_heap = [(self.heuristic(source, target, weight), 0.0, source)]  # OPEN
        found = None
        while open_heap:
            f, secondary, node = heapq.heappop(open_heap)
            if node in closed:            # stale entry
                continue
            # f is a lower bound on the primary cost of any completion, so once it
            # exceeds the best found value nothing better can appear. We keep
            # searching while f ties: among equal primary costs the cheaper
            # secondary (kilometres vs minutes) wins, so the result is the exact
            # lexicographic optimum.
            if found is not None and f > found[0] + TOL:
                break
            closed.add(node)              # push Current to CLOSED
            self.expansions += 1
            if node == target:
                if found is None or g[node] < found:
                    found = g[node]
                continue
            for edge in self.out[node]:
                if edge["id"] in forbidden:
                    continue
                following = edge["to"]
                if following in closed:
                    continue
                step = self._step(edge, weight)
                candidate = (g[node][0] + step[0], g[node][1] + step[1])
                if candidate < g.get(following, (INF, INF)):
                    g[following] = candidate                    # better path
                    parent[following] = edge
                    heapq.heappush(open_heap, (
                        candidate[0] + self.heuristic(following, target, weight),
                        candidate[1], following))
        result = (found, parent if found is not None else {})
        self._cache[key] = result
        return result

    def path(self, source, target, weight="distance", forbidden=frozenset()):
        """(edge ids, kilometres, minutes) of the A*-optimal single-criterion path."""
        found, parent = self._astar(source, target, weight, forbidden)
        if found is None:
            return None
        primary, secondary = found
        km, minutes = ((primary, secondary) if weight == "distance"
                       else (secondary, primary))
        return self._rebuild(source, target, parent), km, minutes

    def cost(self, source, target, weight="distance", forbidden=frozenset()):
        """Always returns (kilometres, minutes), whatever the optimised weight."""
        found, _ = self._astar(source, target, weight, forbidden)
        if found is None:
            return (INF, INF)
        primary, secondary = found
        return (primary, secondary) if weight == "distance" else (secondary, primary)

    def km(self, source, target, forbidden=frozenset()):
        return self.cost(source, target, "distance", forbidden)[0]

    @staticmethod
    def _rebuild(source, target, parent):
        route, node = [], target
        while node != source:
            edge = parent[node]
            route.append(edge["id"])
            node = edge["from"]
        route.reverse()
        return route

    # ------------------------------------------------------------------ #
    # A* under a time budget: shortest (km) path that arrives in time
    # ------------------------------------------------------------------ #
    def _astar_budget(self, source, target, budget, forbidden):
        """A* for the kilometre-shortest path whose travel time is <= `budget`.

        This is A* with a resource constraint: OPEN is ordered by f = g_km + h_km,
        labels that cannot fit the budget are pruned with the admissible time
        heuristic (`g_time + h_time > budget`), and labels that cannot beat the
        best solution found so far are pruned with `f >= best_km`. A small
        Pareto set per node (kilometres, minutes) keeps the search exact.
        """
        key = ("budget", source, target, round(budget, 9), forbidden)
        hit = self._cache.get(key)
        if hit is not None:
            return hit
        self.calls += 1
        if source == target:
            self._cache[key] = ([], 0.0, 0.0)
            return self._cache[key]
        labels = {source: [(0.0, 0.0, ())]}
        open_heap = [(self.heuristic(source, target, "distance"), 0.0, 0.0, 0, source, ())]
        counter = 0
        best = None
        while open_heap:
            f, km, minutes, _, node, edges = heapq.heappop(open_heap)
            # f is a lower bound on the km of any completion -> nothing better left
            if best is not None and f > best[0] + TOL:
                break
            if node == target:
                if best is None or km < best[0]:
                    best = (km, minutes, edges)
                continue
            if not any(label[0] == km and label[1] == minutes
                       for label in labels.get(node, ())):
                continue                     # stale label, already dominated
            self.expansions += 1
            for edge in self.out[node]:
                if edge["id"] in forbidden:
                    continue
                following = edge["to"]
                nkm = km + edge["distance_km"]
                ntime = minutes + self.time(edge)
                if ntime + self.heuristic(following, target, "time") > budget + TOL:
                    continue                 # cannot fit the budget any more
                lower = nkm + self.heuristic(following, target, "distance")
                if best is not None and lower > best[0] + TOL:
                    continue                 # cannot improve on the incumbent
                pool = labels.setdefault(following, [])
                if any(okm <= nkm + TOL and otime <= ntime + TOL
                       for okm, otime, _ in pool):
                    continue                 # dominated by an existing label
                pool[:] = [lab for lab in pool
                           if not (nkm <= lab[0] + TOL and ntime <= lab[1] + TOL)]
                pool.append((nkm, ntime, edges + (edge["id"],)))
                counter += 1
                heapq.heappush(open_heap, (lower, nkm, ntime, counter, following,
                                           edges + (edge["id"],)))
        result = None if best is None else (list(best[2]), best[0], best[1])
        self._cache[key] = result
        return result

    def path_budget(self, source, target, budget, forbidden=frozenset()):
        """Kilometre-shortest path that arrives within `budget` minutes (or None)."""
        return self._astar_budget(source, target, budget, forbidden)

    def path_band(self, source, target, forbidden=frozenset(), band=1.25):
        """Kilometre-shortest path whose travel time stays within `band` x fastest."""
        fast = self.path(source, target, "time", forbidden)
        if fast is None:
            return None
        return self.path_budget(source, target, fast[2] * band, forbidden)

    # ------------------------------------------------------------------ #
    def stats(self):
        return {"calls": self.calls, "expansions": self.expansions}


class Task:
    """Atomic pickup -> delivery move of `count` scooters (count <= van capacity)."""

    __slots__ = ("src", "dst", "count", "uid")

    def __init__(self, src, dst, count, uid=0):
        self.src, self.dst, self.count, self.uid = src, dst, count, uid

    def __repr__(self):
        return f"Task({self.src}->{self.dst},{self.count})"


def imbalance(stations):
    return {s["id"]: s["available"] - s["target"] for s in stations}
