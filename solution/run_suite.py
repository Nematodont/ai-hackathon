"""Benchmark the solver over a folder of cases, compare with greedy, export solutions."""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "benchmarks_v2"))
sys.path.insert(0, str(HERE))

from benchmark import evaluate, read_json  # noqa: E402
from core import RoadNetwork  # noqa: E402
from eval import Simulation  # noqa: E402
from main import solve  # noqa: E402
from route import to_solution  # noqa: E402

FIELDS = ["case_id", "difficulty", "period", "method", "status", "complete",
          "unmet_target", "makespan_minutes", "distance_km", "vehicle_minutes",
          "reroute_count", "our_km", "our_makespan", "runtime_ms", "error"]


def run_one(args):
    path, seeds, iterations, save_dir = args
    case = read_json(path)
    started = time.perf_counter()
    row = {"case_id": case["id"], "difficulty": case.get("difficulty"),
           "period": case["period"], "method": "ours"}
    try:
        cost, plan, metrics = solve(case, seeds, iterations)
        graph = RoadNetwork(case)
        # explicit edge_ids are submitted, so the official evaluator reports no
        # reroutes; our own replay tells how many re-plannings actually happened.
        our = Simulation(case, graph).simulate(plan)
        official = evaluate(case, to_solution(case, graph, plan))
        row.update(status="ok", complete=official["complete"],
                   unmet_target=official["unmet_target"],
                   makespan_minutes=round(official["makespan_minutes"], 2),
                   distance_km=round(official["distance_km"], 2),
                   vehicle_minutes=round(official["vehicle_minutes"], 2),
                   reroute_count=len(our["log"]),
                   our_km=round(our["km"], 2), our_makespan=round(our["makespan"], 2))
        if save_dir:
            save_dir.mkdir(parents=True, exist_ok=True)
            (save_dir / f"{case['id']}.json").write_text(
                json.dumps(to_solution(case, RoadNetwork(case), plan),
                           ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except Exception as error:  # noqa: BLE001 - keep the suite running
        row.update(status="error", error=f"{type(error).__name__}: {error}")
    row["runtime_ms"] = round((time.perf_counter() - started) * 1000, 1)
    return row


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", type=Path, default=ROOT / "benchmarks_v2" / "cases")
    ap.add_argument("--out", type=Path, default=HERE / "results")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--seeds", type=int, default=3)
    ap.add_argument("--iterations", type=int, default=2500)
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    ap.add_argument("--save", action="store_true")
    args = ap.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    save_dir = args.out / "solutions" if args.save else None
    paths = sorted(args.cases.glob("*.json"))
    if args.limit:
        paths = paths[: args.limit]
    jobs = [(p, args.seeds, args.iterations, save_dir) for p in paths]
    started = time.perf_counter()
    if args.workers > 1:
        with ProcessPoolExecutor(max_workers=args.workers) as pool:
            rows = list(pool.map(run_one, jobs, chunksize=4))
    else:
        rows = [run_one(job) for job in jobs]
    with (args.out / "ours.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    failures = sum(1 for r in rows if r["status"] != "ok" or not r.get("complete"))
    print(f"{len(rows)} cases, {failures} incomplete/error, "
          f"{time.perf_counter() - started:.1f}s -> {args.out / 'ours.csv'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
