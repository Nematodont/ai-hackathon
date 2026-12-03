"""Service layer shared by the CLI and the HTTP API.

One function, `solve_payload`, turns a case dict into everything the web UI
needs in a single response:

    solution   official {"routes": [...]} - accepted by benchmarks_v2/benchmark.py
    reroutes   the re-planning log (the ⟳ markers)
    metrics    distance_km / makespan_minutes / completeness / reroute count
    replay     per-van timeline of edge traversals and station visits
    city       the map (nodes, edges, stations, trucks) in a drawable form

Keeping this here means the API, the CLI and the tests all produce identical
numbers: the metrics come from the exact replay in `eval.py`, never recomputed.
"""
from __future__ import annotations

import time

from build import expand, insert_best
from core import RoadNetwork
from eval import Simulation
from main import solve
from route import to_solution
from tasks import transport_tasks

DEFAULTS = {"seeds": 3, "iterations": 3000, "budget": 3000, "blind": False}


def solve_payload(case, seeds=None, iterations=None, budget=None, blind=None,
                  progress=None, want_baseline=True, want_greedy_plan=False):
    """Solve one case and return the complete response payload.

    `blind` plans the routes without the `events` list, so every closure is
    discovered while driving (see README). The payload then also carries
    `navigation`, which the UI animates as a map being mapped out piece by piece.
    """
    seeds = DEFAULTS["seeds"] if seeds is None else int(seeds)
    iterations = DEFAULTS["iterations"] if iterations is None else int(iterations)
    budget = DEFAULTS["budget"] if budget is None else int(budget)
    blind = DEFAULTS["blind"] if blind is None else bool(blind)

    started = time.perf_counter()
    cost, plan, solver_metrics = solve(case, seeds=seeds, iterations=iterations,
                                       budget=budget, blind=blind, progress=progress)
    graph = RoadNetwork(case)
    solution, replay = to_solution(case, graph, plan, trace=True)
    elapsed = time.perf_counter() - started

    baseline = None
    greedy_plan = None
    if want_baseline:
        # the reference greedy from benchmarks_v2, for the "vs greedy" panel
        try:
            import benchmark as official
            greedy_plan = official.greedy(case)
            greedy = official.evaluate(case, greedy_plan)
            baseline = {
                "distance_km": round(greedy["distance_km"], 2),
                "makespan_minutes": round(greedy["makespan_minutes"], 2),
                "complete": greedy["complete"],
            }
        except Exception:  # noqa: BLE001 - the baseline is optional decoration
            baseline = None

    closure_events = [{"at_minute": float(event["at_minute"]),
                       "edge_ids": list(event["edge_ids"])}
                      for event in sorted(case["events"], key=lambda e: e["at_minute"])]

    payload = {
        "case_id": case.get("id"),
        "difficulty": case.get("difficulty"),
        "period": case.get("period"),
        "deadline_minutes": case.get("deadline_minutes"),
        "settings": {"seeds": seeds, "iterations": iterations,
                     "budget": budget, "blind": blind},
        "metrics": {
            "complete": replay["complete"],
            "distance_km": round(replay["km"], 2),
            "makespan_minutes": round(replay["makespan"], 2),
            "unmet_target": replay["unmet"],
            "reroute_count": len(replay["log"]),
            # legs the van drove differently from a closure-blind plan: the real
            # measure of adaptation, since a mid-leg closure is rare on this corpus
            "adaptive_legs": len(replay["adaptive"]),
            "legs_total": sum(len(legs) for legs in replay["legs"]),
            "adaptive_extra_km": round(sum(a["extra_km"] for a in replay["adaptive"]), 2),
            "runtime_seconds": round(elapsed, 2),
            "vehicle_minutes": round(sum(v["minutes"] for v in replay["per_van"].values()), 2),
            "blind": blind,
        },
        "baseline_greedy": baseline,
        "solution": solution,
        "reroutes": replay["log"],
        "adaptive": replay["adaptive"],
        "replay": {
            "timeline": replay["timeline"],
            "per_van": replay["per_van"],
            "final_stock": replay["stock"],
        },
        "city": city_payload(case),
        "closures": closure_events,
        "navigation": navigation_payload(case, blind),
    }
    if want_greedy_plan and greedy_plan is not None:
        payload["greedy"] = greedy_plan
    return payload


def navigation_payload(case, blind):
    """How much of the network the planner knew when it made the plan.

    Seeded runs plan with the full event list, so the whole map is "known" from
    minute zero. A blind run plans as if no road ever closes: that is the
    dispatcher's true knowledge at the start, and the UI draws exactly that
    network while the closures are only discovered during the drive.
    """
    if not blind:
        return {"known_edge_ids": [edge["id"] for edge in case["edges"]],
                "blind": False, "closed_initially": []}
    known = [edge["id"] for edge in case["edges"]]
    initially = sorted({eid for event in case["events"] for eid in event["edge_ids"]})
    return {"known_edge_ids": known, "blind": True, "closed_initially": initially}


def city_payload(case):
    """The map in the shape the browser draws (ids, coordinates, kinds)."""
    return {
        "nodes": [{"id": n["id"], "x": n.get("x_km"), "y": n.get("y_km")}
                  for n in case["nodes"]],
        "edges": [{"id": e["id"], "from": e["from"], "to": e["to"],
                   "km": e["distance_km"],
                   "minutes": e["travel_minutes"].get(case["period"])}
                  for e in case["edges"]],
        "stations": [{"id": s["id"], "node_id": s["node_id"], "kind": s.get("kind"),
                      "available": s["available"], "target": s["target"]}
                     for s in case["stations"]],
        "trucks": [{"id": t["id"], "start_node_id": t["start_node_id"],
                    "capacity": t["capacity"]} for t in case["trucks"]],
        "closures": [{"at_minute": e["at_minute"], "edge_ids": e["edge_ids"]}
                     for e in case["events"]],
    }


def plan_only(case, seeds=None, iterations=None, budget=None, blind=None):
    """Fast path used by tests: the plan and its official solution, no replay."""
    seeds = DEFAULTS["seeds"] if seeds is None else int(seeds)
    iterations = DEFAULTS["iterations"] if iterations is None else int(iterations)
    budget = DEFAULTS["budget"] if budget is None else int(budget)
    blind = DEFAULTS["blind"] if blind is None else bool(blind)
    _, plan, metrics = solve(case, seeds=seeds, iterations=iterations,
                             budget=budget, blind=blind)
    graph = RoadNetwork(case)
    return to_solution(case, graph, plan), plan, metrics, graph


def greedy_payload(case):
    """The reference greedy plan alone - handy for a quick comparison endpoint."""
    import benchmark as official
    solution = official.greedy(case)
    result = official.evaluate(case, solution)
    return {
        "solution": solution,
        "metrics": {
            "complete": result["complete"],
            "distance_km": round(result["distance_km"], 2),
            "makespan_minutes": round(result["makespan_minutes"], 2),
            "unmet_target": result["unmet_target"],
            "reroute_count": result["reroute_count"],
        },
    }


__all__ = ["DEFAULTS", "city_payload", "greedy_payload", "plan_only", "solve_payload",
           "expand", "insert_best", "transport_tasks", "Simulation"]
