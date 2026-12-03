"""Stage 1 - zone imbalance -> atomic pickup/delivery tasks (transportation problem).

The imbalance is a balanced transportation problem. We solve it with the
greedy cheapest-arc (North-West / minimum-cost) primal rule and then run a
cycle-cancelling improvement that reroutes flows along negative-cost
2-cycles (the stepping-stone idea of the MODI method). Each resulting flow is
split into chunks of at most `capacity` scooters so that a chunk always fits
a single van trip.
"""
from __future__ import annotations

import random

from core import Task


def zone_balance(case):
    return {s["id"]: s["available"] - s["target"] for s in case["stations"]}


def unit_costs(case, graph):
    node_of = {s["id"]: s["node_id"] for s in case["stations"]}
    balance = zone_balance(case)
    donors = [sid for sid, v in balance.items() if v > 0]
    receivers = [sid for sid, v in balance.items() if v < 0]
    costs = {}
    for src in donors:
        for dst in receivers:
            km, minutes = graph.cost(node_of[src], node_of[dst], "distance")
            # distance is metric 1; minutes act as a small tie-break
            costs[(src, dst)] = km + 0.15 * minutes
    return costs, balance


def transport_tasks(case, graph, capacity=10, rng=None, jitter=0.0, cycles=True):
    """Return tasks covering the whole imbalance."""
    costs, balance = unit_costs(case, graph)
    if not costs:
        return []
    supply = {sid: v for sid, v in balance.items() if v > 0}
    demand = {sid: -v for sid, v in balance.items() if v < 0}
    cost = dict(costs)
    if jitter and rng is not None:
        for key in cost:
            cost[key] *= 1.0 + rng.uniform(-jitter, jitter)
    flow = []
    for (src, dst), _ in sorted(cost.items(), key=lambda kv: kv[1]):
        while supply.get(src, 0) > 0 and demand.get(dst, 0) > 0:
            count = min(supply[src], demand[dst])
            flow.append([src, dst, count])
            supply[src] -= count
            demand[dst] -= count
    if cycles:
        flow = _cancel_cycles(flow, cost)
    return _split(flow, capacity)


def _cancel_cycles(flow, cost, rounds=200):
    """Improve the transportation plan by rerouting flow along cheaper 2-cycles."""
    flow = [list(item) for item in flow if item[2] > 0]
    for _ in range(rounds):
        best = None
        for i in range(len(flow)):
            for j in range(i + 1, len(flow)):
                a, b = flow[i], flow[j]
                if a[0] == b[0] or a[1] == b[1]:
                    continue
                delta = (cost[(a[0], b[1])] + cost[(b[0], a[1])]
                         - cost[(a[0], a[1])] - cost[(b[0], b[1])])
                if delta < -1e-9:
                    shift = min(a[2], b[2])
                    gain = delta * shift
                    if best is None or gain < best[0]:
                        best = (gain, i, j, shift)
        if best is None:
            break
        _, i, j, shift = best
        a, b = flow[i], flow[j]
        flow.append([a[0], b[1], shift])
        flow.append([b[0], a[1], shift])
        a[2] -= shift
        b[2] -= shift
        flow = [item for item in flow if item[2] > 0]
    return flow


def _split(flow, capacity):
    tasks, uid = [], 0
    for src, dst, count in sorted(flow, key=lambda it: (-it[2], it[0], it[1])):
        while count > 0:
            take = min(count, capacity)
            tasks.append(Task(src, dst, take, uid))
            uid += 1
            count -= take
    return tasks
