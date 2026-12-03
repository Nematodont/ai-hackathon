"""Construction: ordered pickup/delivery tasks -> stop sequences per van."""
from __future__ import annotations

from core import RoadNetwork
from model import Stop, StopRoutes, TaskRoutes


def stops_of(stops):
    """Merge adjacent visits to the same station (drop-then-pickup semantics)."""
    out = []
    for stop in stops:
        if stop.pickup == 0 and stop.drop == 0:
            continue
        if out and out[-1].sid == stop.sid:
            out[-1] = Stop(stop.sid, out[-1].pickup + stop.pickup,
                           out[-1].drop + stop.drop)
        else:
            out.append(Stop(stop.sid, stop.pickup, stop.drop))
    return out


def profile_ok(stops, capacity=10):
    """True when the stop list never overfills or empties a van.

    Mirrors the evaluator: at a stop the drop happens first, then the pickup.
    """
    load = 0
    for stop in stops:
        if stop.drop > load:
            return False
        load += stop.pickup - stop.drop
        if load < 0 or load > capacity:
            return False
    return load == 0


def expand(case, graph, task_routes, capacity=None):
    """Insert each task's delivery at the cheapest feasible position after its pickup."""
    node_of = {s["id"]: s["node_id"] for s in case["stations"]}
    capacity = capacity or max(t["capacity"] for t in case["trucks"])
    out = []
    for tasks in task_routes.routes:
        stops = []
        for task in tasks:
            pick_at = len(stops)
            stops.append(Stop(task.src, pickup=task.count))
            dst = node_of[task.dst]
            best = None
            for pos in range(pick_at + 1, len(stops) + 1):
                head = node_of[stops[pos - 1].sid]
                if pos < len(stops):
                    tail = node_of[stops[pos].sid]
                    extra = (graph.km(head, dst) + graph.km(dst, tail)
                             - graph.km(head, tail))
                else:
                    extra = graph.km(head, dst)
                candidate = (stops[:pos] + [Stop(task.dst, drop=task.count)]
                             + stops[pos:])
                if not profile_ok(candidate, capacity):
                    continue
                if best is None or extra < best[0]:
                    best = (extra, pos)
            if best is None:  # cannot happen for tasks <= capacity, kept as a guard
                stops.append(Stop(task.dst, drop=task.count))
            else:
                stops.insert(best[1], Stop(task.dst, drop=task.count))
        out.append(stops_of(stops))
    return StopRoutes(out)


def route_km(case, graph, tid, stops):
    node_of = {s["id"]: s["node_id"] for s in case["stations"]}
    node = next(t["start_node_id"] for t in case["trucks"] if t["id"] == tid)
    total = 0.0
    for stop in stops:
        total += graph.km(node, node_of[stop.sid])
        node = node_of[stop.sid]
    return total


def insert_best(case, graph, tasks, rng=None, balance=0.7):
    """Cheapest-insertion construction: whole tasks, balanced load between vans."""
    ids = sorted(t["id"] for t in case["trucks"])
    routes = [[] for _ in ids]
    work = [0.0] * len(ids)
    order = list(tasks)
    if rng is not None:
        rng.shuffle(order)
    else:
        order.sort(key=lambda t: (-t.count, t.src, t.dst))
    for task in order:
        best = None
        limit = min(work) + balance * (max(work) - min(work) + 1e-9)
        for v, tid in enumerate(ids):
            if work[v] > limit:
                continue
            base = route_km(case, graph, tid, expand(case, graph, TaskRoutes([routes[v]])).routes[0])
            for pos in range(len(routes[v]) + 1):
                cand = routes[v][:pos] + [task] + routes[v][pos:]
                stops = expand(case, graph, TaskRoutes([cand])).routes[0]
                extra = route_km(case, graph, tid, stops) - base
                key = (extra, work[v])
                if best is None or key < best[0]:
                    best = (key, v, pos, extra)
        if best is None:
            best = ((0.0, 0.0), 0, len(routes[0]), 0.0)
        _, v, pos, extra = best
        routes[v].insert(pos, task)
        work[v] += extra
    return TaskRoutes(routes)
