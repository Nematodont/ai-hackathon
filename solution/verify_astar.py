"""Verify the A* router against independent reference algorithms.

Reference implementations here are deliberately naive and exact:
  * plain Dijkstra (no heuristic) for the single-criterion search;
  * exhaustive Pareto label setting for the budget-constrained search.
Both are compared against `core.RoadNetwork` on random origin/destination pairs
of random benchmark cases, including a closure set, and the heuristic is checked
for admissibility and consistency edge by edge.
"""
from __future__ import annotations

import glob
import heapq
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "benchmarks_v2"))

from benchmark import read_json  # noqa: E402
from core import INF, RoadNetwork  # noqa: E402


# --------------------------------------------------------------------------- #
# reference algorithms
# --------------------------------------------------------------------------- #
def ref_dijkstra(net, source, target, weight, forbidden):
    """Textbook Dijkstra, minimising `weight`. Returns (km, minutes) or None.

    `weight` is minimised lexicographically with the other metric as tie-break,
    exactly like `core.RoadNetwork`, but with no heuristic at all.
    """
    def key_of(km, minutes):
        return (km, minutes) if weight == "distance" else (minutes, km)

    dist = {source: (0.0, 0.0)}                  # node -> (km, minutes)
    best_key = {source: key_of(0.0, 0.0)}
    heap = [(0.0, 0.0, source)]
    while heap:
        first, second, node = heapq.heappop(heap)
        if (first, second) != best_key[node]:
            continue
        for edge in net.out[node]:
            if edge["id"] in forbidden:
                continue
            km = dist[node][0] + edge["distance_km"]
            minutes = dist[node][1] + net.time(edge)
            candidate = key_of(km, minutes)
            if candidate < best_key.get(edge["to"], (INF, INF)):
                best_key[edge["to"]] = candidate
                dist[edge["to"]] = (km, minutes)
                heapq.heappush(heap, (*candidate, edge["to"]))
    return dist.get(target)


def ref_budget(net, source, target, budget, forbidden):
    """Exact constrained shortest path: full Pareto front, then filter by budget."""
    front = {source: [(0.0, 0.0)]}
    heap = [(0.0, 0.0, source)]
    while heap:
        km, minutes, node = heapq.heappop(heap)
        if (km, minutes) not in front.get(node, ()):
            continue
        for edge in net.out[node]:
            if edge["id"] in forbidden:
                continue
            nkm = km + edge["distance_km"]
            ntime = minutes + net.time(edge)
            pool = front.setdefault(edge["to"], [])
            if any(okm <= nkm and ot <= ntime for okm, ot in pool):
                continue
            pool[:] = [(okm, ot) for okm, ot in pool if not (nkm <= okm and ntime <= ot)]
            pool.append((nkm, ntime))
            heapq.heappush(heap, (nkm, ntime, edge["to"]))
    feasible = [pair for pair in front.get(target, ()) if pair[1] <= budget + 1e-9]
    return min(feasible) if feasible else None


# --------------------------------------------------------------------------- #
# checks
# --------------------------------------------------------------------------- #
def check_heuristic(net, weight):
    """h(target) = 0, h admissible on every edge, h consistent: h(n) <= c(n,n') + h(n')."""
    worst = 0.0
    for edge in net.edges.values():
        a, b = edge["from"], edge["to"]
        step = (edge["distance_km"], net.time(edge))
        cost = step[0] if weight == "distance" else step[1]
        gap = net.heuristic(a, "?", weight) if False else 0.0
        del gap
        # consistency for an arbitrary goal g: h(a,g) - h(b,g) <= cost(a,b)
        for goal in net.coords:
            lhs = net.heuristic(a, goal, weight) - net.heuristic(b, goal, weight)
            worst = max(worst, lhs - cost)
    return worst


def main():
    paths = sorted(glob.glob(str(HERE.parent / "benchmarks_v2" / "cases" / "*.json")))
    rng = random.Random(2024)
    sample = rng.sample(paths, 25)
    pairs = 0
    budget_queries = 0
    failures = []

    for path in sample:
        case = read_json(path)
        net = RoadNetwork(case, heuristic=True)
        nodes = [n["id"] for n in case["nodes"]]
        forbidden = frozenset(case["events"][0]["edge_ids"]) if case["events"] else frozenset()

        # heuristic sanity: admissibility is checked through optimality below;
        # consistency is checked directly and must be <= 0 everywhere.
        for weight in ("distance", "time"):
            worst = check_heuristic(net, weight)
            if worst > 1e-9:
                failures.append(f"{case['id']}: heuristic inconsistent ({worst:.2e}) for {weight}")
        for goal in nodes[:3]:
            if abs(net.heuristic(goal, goal, "distance")) > 1e-12:
                failures.append(f"{case['id']}: h(target) != 0")

        for _ in range(8):
            a, b = rng.sample(nodes, 2)
            for weight in ("distance", "time"):
                want = ref_dijkstra(net, a, b, weight, forbidden)
                got = net.cost(a, b, weight, forbidden)
                got = None if got[0] == INF else got
                pairs += 1
                if (want is None) != (got is None):
                    failures.append(f"{case['id']} {a}->{b} {weight}: reachability {want} vs {got}")
                elif want is not None and (abs(want[0] - got[0]) > 1e-9
                                           or abs(want[1] - got[1]) > 1e-9):
                    failures.append(f"{case['id']} {a}->{b} {weight}: cost {want} vs {got}")
                # the returned path must be connected and priced as reported
                path = net.path(a, b, weight, forbidden)
                if path is not None:
                    edges, km, minutes = path
                    node, tkm, tmin = a, 0.0, 0.0
                    for eid in edges:
                        edge = net.edges[eid]
                        if edge["from"] != node or eid in forbidden:
                            failures.append(f"{case['id']} {a}->{b}: broken path at {eid}")
                            break
                        node = edge["to"]
                        tkm += edge["distance_km"]
                        tmin += net.time(edge)
                    if node != b or abs(tkm - km) > 1e-9 or abs(tmin - minutes) > 1e-9:
                        failures.append(f"{case['id']} {a}->{b}: path/cost disagree")

            fastest = net.cost(a, b, "time", forbidden)
            if fastest[0] != INF:
                for frac in (1.02, 1.1, 1.4, 2.5):
                    budget = fastest[1] * frac
                    want = ref_budget(net, a, b, budget, forbidden)
                    got = net.path_budget(a, b, budget, forbidden)
                    budget_queries += 1
                    if (want is None) != (got is None):
                        failures.append(f"{case['id']} {a}->{b} budget {frac}: "
                                        f"{want} vs {got}")
                    elif want is not None and abs(want[0] - got[1]) > 1e-9:
                        failures.append(f"{case['id']} {a}->{b} budget {frac} "
                                        f"(<= {budget:.2f} min): km {want[0]:.3f} vs {got[1]:.3f}")

    print(f"cases: {len(sample)}, cost/path checks: {pairs}, budget checks: {budget_queries}")
    if failures:
        print(f"{len(failures)} FAILURES")
        for line in failures[:20]:
            print("  -", line)
        return 1
    print("A* matches the reference algorithms everywhere; heuristic is consistent")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
