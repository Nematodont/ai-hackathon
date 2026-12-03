"""Stop-level local search: relocate / swap / Or-opt / 2-opt over stops.

The multiset of pickups and drops is fixed by the task decomposition, so the
total stock moved per zone never changes; only the visiting order does. Every
candidate is validated by the exact replay, which also enforces "drop before
pickup", van capacity and stock availability at the moment of the visit.
"""
from __future__ import annotations

import math
import random

from eval import Simulation
from model import StopRoutes, Stop

INF = float("inf")


def _merge(stops):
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


def normalize(routes):
    for i, stops in enumerate(routes.routes):
        routes.routes[i] = _merge(stops)
    return routes


def neighbour(routes, rng):
    """Random feasible-looking move on the stop sequences.

    Four neighbourhoods: Or-opt relocation (single stop or short segment to
    another position/van), swap of two stops, 2-opt reversal inside one van.
    """
    cand = routes.copy()
    n = len(cand.routes)
    kind = rng.choices(["relocate", "swap", "two_opt", "segment"],
                       weights=[6, 3, 3, 2])[0]
    if kind in ("relocate", "segment"):
        a = rng.randrange(n)
        if not cand.routes[a]:
            return None
        take = 1
        i = rng.randrange(len(cand.routes[a]))
        if kind == "segment" and len(cand.routes[a]) > 2:
            take = rng.randint(1, min(3, len(cand.routes[a])))
            i = rng.randrange(len(cand.routes[a]) - take + 1)
        chunk = cand.routes[a][i:i + take]
        del cand.routes[a][i:i + take]
        b = rng.randrange(n)
        pos = rng.randrange(len(cand.routes[b]) + 1)
        cand.routes[b][pos:pos] = chunk
        return normalize(cand)
    if kind == "swap":
        a, b = rng.randrange(n), rng.randrange(n)
        if not cand.routes[a] or not cand.routes[b]:
            return None
        i, j = rng.randrange(len(cand.routes[a])), rng.randrange(len(cand.routes[b]))
        cand.routes[a][i], cand.routes[b][j] = cand.routes[b][j], cand.routes[a][i]
        return normalize(cand)
    v = rng.randrange(n)
    stops = cand.routes[v]
    if len(stops) < 3:
        return None
    i = rng.randrange(len(stops) - 1)
    j = rng.randrange(i + 1, len(stops))
    cand.routes[v] = stops[:i] + stops[i:j + 1][::-1] + stops[j + 1:]
    return normalize(cand)


def anneal_stops(case, graph, routes, sim=None, iterations=4000, seed=0,
                 t0=1.5, t1=0.01, budget=4000):
    """Simulated annealing over stop sequences.

    The cooling rate is fixed by `budget`, not by `iterations`, so raising the
    iteration budget only extends the same trajectory: the result can improve but
    never get worse (important when we tune the budget).
    """
    sim = sim or Simulation(case, graph)
    rng = random.Random(seed)
    current = normalize(routes.copy())
    current_cost, metrics = sim.score(current)
    if current_cost == INF:
        return routes, INF, None
    best, best_cost, best_metrics = current, current_cost, metrics
    alpha = (t1 / t0) ** (1.0 / max(1, budget))
    temperature = t0
    for _ in range(iterations):
        temperature *= alpha
        cand = neighbour(current, rng)
        if cand is None:
            continue
        cost, met = sim.score(cand)
        if cost == INF:
            continue
        delta = cost - current_cost
        if delta <= 0 or rng.random() < math.exp(-delta / max(temperature, 1e-12)):
            current, current_cost = cand, cost
            if cost < best_cost - 1e-9:
                best, best_cost, best_metrics = cand, cost, met
    return best, best_cost, best_metrics
