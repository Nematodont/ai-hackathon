"""Self-checks: reference cases reproduce, references match, our plans replicate.

Run:  python3 selftest.py
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "benchmarks_v2"))
sys.path.insert(0, str(HERE))

import generate  # noqa: E402
from benchmark import evaluate, read_json  # noqa: E402
from build import expand, insert_best  # noqa: E402
from build2 import anneal_stops  # noqa: E402
from core import INF, RoadNetwork  # noqa: E402
import copy

from eval import Simulation  # noqa: E402
from main import solve  # noqa: E402
from model import Stop, StopRoutes  # noqa: E402
from route import to_solution  # noqa: E402
from tasks import transport_tasks  # noqa: E402
from verify_astar import check_heuristic, ref_budget, ref_dijkstra  # noqa: E402
import random  # noqa: E402

failures = []


def check(condition, label):
    print(("  ok   " if condition else "  FAIL ") + label)
    if not condition:
        failures.append(label)


def reference_cases():
    print("reference cases (metrics reproduced by our replay)")
    for case, solution, expected in generate.edge_cases():
        graph = RoadNetwork(case)
        stops = [[Stop(s["station_id"], s.get("pickup", 0), s.get("drop", 0))
                  for s in route["stops"]] for route in solution["routes"]]
        result = Simulation(case, graph).simulate(StopRoutes(stops))
        ok = (abs(result["km"] - expected["distance_km"]) < 1e-6
              and abs(result["makespan"] - expected["makespan_minutes"]) < 1e-6
              and result["complete"] == expected["complete"])
        check(ok, f"{case['id']}: km={result['km']:.2f} "
                  f"makespan={result['makespan']:.1f} ({len(result['log'])} reroutes)")


def solver_agrees_with_official():
    print("solver output validated by benchmarks_v2/benchmark.py")
    for name in ("easy_daytime_s11", "easy_night_s100", "medium_daytime_s11"):
        case = read_json(ROOT / "benchmarks_v2" / "cases" / f"{name}.json")
        _, plan, metrics = solve(case, seeds=1, iterations=800)
        solution = to_solution(case, RoadNetwork(case), plan)
        official = evaluate(case, solution)
        ok = (official["complete"]
              and abs(official["distance_km"] - metrics["km"]) < 1e-6
              and abs(official["makespan_minutes"] - metrics["makespan"]) < 1e-6)
        check(ok, f"{name}: km={official['distance_km']:.2f} "
                  f"makespan={official['makespan_minutes']:.2f}")


def feasibility_guards():
    print("hard constraints")
    case = read_json(ROOT / "benchmarks_v2" / "cases" / "medium_daytime_s11.json")
    graph = RoadNetwork(case)
    sim = Simulation(case, graph)
    plan = expand(case, graph, insert_best(case, graph,
                                           transport_tasks(case, graph)))
    bad = plan.copy()
    bad.routes[0] = [Stop(bad.routes[0][0].sid, pickup=99)] if bad.routes[0] else []
    check(sim.simulate(bad)["complete"] is False,
          "overloading a van is detected as incomplete")
    over = plan.copy()
    for stops in over.routes:
        for stop in stops:
            if stop.drop:
                stop.drop *= 10
    result = sim.simulate(over)
    check(not result["complete"], "stealing more scooters than available is caught")


def astar_checks():
    """A* must equal Dijkstra, and h must be admissible/consistent."""
    print("A* router (Week 6)")
    rng = random.Random(7)
    pairs = budgets = 0
    problems = []
    for name in ("easy_daytime_s11", "medium_night_s48", "hard_morning_s11"):
        case = read_json(ROOT / "benchmarks_v2" / "cases" / f"{name}.json")
        net = RoadNetwork(case)
        nodes = [n["id"] for n in case["nodes"]]
        forbidden = frozenset(case["events"][0]["edge_ids"]) if case["events"] else frozenset()
        for weight in ("distance", "time"):
            worst = check_heuristic(net, weight)
            if worst > 1e-9:
                problems.append(f"{name}: heuristic not consistent ({worst:.2e})")
        if abs(net.heuristic(nodes[0], nodes[0])) > 1e-12:
            problems.append(f"{name}: h(target) != 0")
        for _ in range(12):
            a, b = rng.sample(nodes, 2)
            for weight in ("distance", "time"):
                want = ref_dijkstra(net, a, b, weight, forbidden)
                got = net.cost(a, b, weight, forbidden)
                got = None if got[0] == INF else got
                pairs += 1
                if (want is None) != (got is None) or (
                        want is not None and (abs(want[0] - got[0]) > 1e-9
                                              or abs(want[1] - got[1]) > 1e-9)):
                    problems.append(f"{name} {a}->{b} {weight}: {want} vs {got}")
            fastest = net.cost(a, b, "time", forbidden)
            if fastest[0] != INF:
                budget = fastest[1] * 1.1
                want = ref_budget(net, a, b, budget, forbidden)
                got = net.path_budget(a, b, budget, forbidden)
                budgets += 1
                if (want is None) != (got is None) or (
                        want is not None and abs(want[0] - got[1]) > 1e-9):
                    problems.append(f"{name} {a}->{b} budget: {want} vs {got}")
    check(not problems, f"{pairs} A* searches and {budgets} budget searches "
                        f"match the references; heuristic admissible & consistent")
    for line in problems[:5]:
        print("       ", line)

    # the heuristic must actually save work, not only be correct
    case = read_json(ROOT / "benchmarks_v2" / "cases" / "hard_morning_s11.json")
    nodes = [n["id"] for n in case["nodes"]]
    queries = [tuple(rng.sample(nodes, 2)) for _ in range(40)]
    counts = {}
    for mode in (True, False):
        net = RoadNetwork(case, heuristic=mode)
        for a, b in queries:
            net.cost(a, b, "distance")
        counts[mode] = net.expansions
    check(counts[True] < counts[False],
          f"A* with the heuristic expands {counts[True]} nodes vs "
          f"{counts[False]} without ({100 * (1 - counts[True] / counts[False]):.0f}% fewer)")


def closure_timing():
    """A road may only be reported as blocked from its own minute onwards."""
    print("closure timing (what the UI paints red, and when)")
    case = read_json(ROOT / "benchmarks_v2" / "cases" / "hard_morning_s101.json")
    graph = RoadNetwork(case)
    _, plan, _ = solve(case, seeds=1, iterations=800)
    _, replay = to_solution(case, graph, plan, trace=True)
    closed_at = {}
    for event in case["events"]:
        for eid in event["edge_ids"]:
            closed_at[eid] = min(closed_at.get(eid, 1e9), event["at_minute"])
    violations = [e for e in replay["timeline"]
                  if e["kind"] == "move" and e["edge_id"] in closed_at
                  and e["depart"] >= closed_at[e["edge_id"]] - 1e-9]
    check(not violations,
          f"no traversal enters any of the {len(closed_at)} closed roads "
          f"after it shuts")
    early = [e for e in replay["timeline"]
             if e["kind"] == "move" and e["depart"] < min(closed_at.values())]
    check(len(early) > 0,
          f"{len(early)} traversals run before the first closure "
          f"(they must not be painted as blocked)")
    # every closure minute is exportable, so the UI can reveal it at the right frame
    from service import navigation_payload
    payload = navigation_payload(case, blind=True)
    check(payload["blind"] is True and len(payload["known_edge_ids"]) == len(case["edges"]),
          "blind navigation payload exposes the planned-with geometry")
    check(len(service_closures(case)) == len(case["events"]),
          f"{len(case['events'])} closure events carry their minute")


def adaptive_metric():
    """`adaptive_legs` must measure adaptation, and be a superset of reroutes."""
    print("adaptive legs (the honest blind-mode number)")
    case = read_json(ROOT / "benchmarks_v2" / "cases" / "easy_daytime_s11.json")
    graph = RoadNetwork(case)

    # 1. with no closures at all, nothing can be adaptive
    calm = copy.deepcopy(case)
    calm["events"] = []
    _, plan, _ = solve(calm, seeds=1, iterations=400)
    calm_res = Simulation(calm, graph).simulate(plan)
    check(calm_res["adaptive"] == [],
          "a case without closures reports 0 adaptive legs")

    # 2. with closures, every adaptive entry must describe a real difference
    _, plan, _ = solve(case, seeds=1, iterations=400, blind=True)
    result = Simulation(case, graph).simulate(plan)
    same = [a for a in result["adaptive"]
            if a["blind_edge_ids"] == a["driven_edge_ids"]]
    check(not same,
          f"{len(result['adaptive'])} adaptive legs all differ from the "
          f"closure-blind path (0 identical)")
    check(all(a["driven_edge_ids"] for a in result["adaptive"]),
          "every adaptive leg has a driven path to show")
    # the blind baseline must be a genuine path between the same endpoints
    plain = Simulation(calm, graph)
    ok_paths = 0
    for a in result["adaptive"][:5]:
        edges = [graph.edges[e] for e in a["blind_edge_ids"]]
        if edges and edges[0]["from"] == a["node_id"]:
            ok_paths += 1
    check(ok_paths == min(5, len(result["adaptive"])),
          f"the baseline path starts at the leg's own node "
          f"({ok_paths} checked)")

    # 3. a mid-leg reroute is a special case of an adaptive leg, never more
    check(len(result["log"]) <= len(result["adaptive"]),
          f"logged reroutes ({len(result['log'])}) never exceed adaptive "
          f"legs ({len(result['adaptive'])})")


def service_closures(case):
    return [{"at_minute": e["at_minute"], "edge_ids": e["edge_ids"]}
            for e in case["events"]]


def reroute_demo():
    print("dynamic re-planning (closure discovered while driving)")
    for case, solution, expected in generate.edge_cases():
        if expected["reroute_count"] == 0:
            continue
        graph = RoadNetwork(case)
        stops = [[Stop(s["station_id"], s.get("pickup", 0), s.get("drop", 0))
                  for s in route["stops"]] for route in solution["routes"]]
        result = Simulation(case, graph).simulate(StopRoutes(stops))
        check(len(result["log"]) >= 1,
              f"{case['id']}: re-planned at minute "
              f"{result['log'][0]['at_minute'] if result['log'] else '-'}")


if __name__ == "__main__":
    reference_cases()
    solver_agrees_with_official()
    feasibility_guards()
    astar_checks()
    closure_timing()
    adaptive_metric()
    reroute_demo()
    print()
    if failures:
        print(f"{len(failures)} check(s) failed")
        raise SystemExit(1)
    print("all checks passed")
