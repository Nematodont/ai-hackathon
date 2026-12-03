# Smart rebalancing and routing of shared scooters — hackathon prototype

Solution for the Week 14 brief (`benchmarks_v2`, 1000 synthetic weekday scenarios).
Everything is plain Python 3 (standard library only), no external dependencies.

```
solution/
│  ── solver ──────────────────────────────────────────────────────────────
├── core.py        road graph, A* search (+ heuristic), budget router, Task
├── tasks.py       Stage 1 — imbalance → transportation problem → pickup/delivery tasks
├── build.py       Stage 2 — cheapest-insertion construction of stop sequences
├── build2.py      Stage 2 — simulated annealing over stop sequences (local search)
├── eval.py        exact replay: metrics, capacity/stock/deadline, closures, reroutes,
│                  animation timeline
├── route.py       Stage 4 — export official solution JSON + reroute log
├── main.py        CLI: solve one case
├── run_suite.py   CLI: solve a folder of cases in parallel, validate with the official evaluator
├── compare.py     table: our results vs the reference greedy baseline
├── demo.py        build case + solution + reroute log for the bundled visualizer
│  ── service + UI ────────────────────────────────────────────────────────
├── service.py     one payload for API and UI (solution, metrics, replay, city)
├── server.py      HTTP API + static UI server (stdlib only)
├── web/index.html the web UI: map, truck animation, click-to-track
├── web/ui_test.js headless test of the browser logic (run with node)
│  ── verification ────────────────────────────────────────────────────────
├── verify_astar.py A* vs reference Dijkstra/Pareto, heuristic admissibility check
├── api_test.py    end-to-end HTTP API tests
└── selftest.py    self-checks (references, evaluator agreement, guards, A*, reroutes)
```

## Quick start

```bash
cd solution

# web UI + API  →  http://127.0.0.1:8000
python3 server.py
python3 server.py --port 8080 --host 0.0.0.0     # let other teams reach it

# one case → solution JSON + reroute log
python3 main.py ../benchmarks_v2/cases/easy_daytime_s11.json --out s11.json --verbose

# same, but the planner does NOT see the closures: they are learned while driving
python3 main.py ../benchmarks_v2/cases/easy_daytime_s11.json --out s11b.json --blind

# ready-made visualizer inputs (case + solution + reroute log)
python3 demo.py                       # easy_daytime_s11
python3 demo.py hard_morning_s11      # or any other case id

# the official evaluator must accept it
python3 ../benchmarks_v2/benchmark.py evaluate \
        ../benchmarks_v2/cases/easy_daytime_s11.json s11.json

# the whole corpus (parallel), then the comparison table
python3 run_suite.py --out results/astar   # → results/astar/ours.csv
python3 compare.py --ours results/astar/ours.csv

# self-checks (includes A* correctness + heuristic admissibility/consistency)
python3 selftest.py
python3 verify_astar.py       # longer A* verification, 400 searches + 800 budget queries
python3 api_test.py           # end-to-end HTTP API tests (31 checks)
node web/ui_test.js payload.json   # browser-logic tests against a real payload
```

Load the produced `s11.json` (and `s11.reroutes.json`) into `vizualizator (2).html`
as described in `VIZUALIZATOR_GUIDE (2).md` — the visualizer replays the same evaluator.

## Problem statement, as we model it

| Brief requirement | Our model |
|---|---|
| All imbalances resolved | `available == target` for every zone at the end |
| Total distance minimised | objective = `distance_km + λ·makespan`, λ = 0 by default (pure kilometres) |
| Van capacity not exceeded | every stop is validated during replay (drop first, then pickup) |
| Route + path between zones with traffic | A* on the period-weighted graph, per-leg path recorded as `edge_ids` |
| Prompt re-planning on a road closure | the van replans from its current node as soon as a closure hits its remaining path |
| Metric 1 (reported): completion time of the last van | `makespan_minutes` |
| Metric 2 (reported): total distance of all vans | `distance_km` |

## Algorithm (all stages from the course)

### 1. Zone imbalance is a balanced transportation problem — `tasks.py`
`balance(s) = available − target` splits the zones into donors (`+`) and receivers (`−`).
Moving scooters is a transportation LP; we solve it with the greedy **minimum-cost-arc**
primal rule and then improve it by **cancelling negative-cost 2-cycles**
(`a→b`, `c→d` becomes `a→d`, `c→b` when cheaper) — the stepping-stone / MODI idea
from the linear-programming part of the course. The result is split into chunks of at
most `capacity = 10`, giving atomic tasks `(source zone → destination zone, count)`.
Tasks are never split again, so stock conservation holds by construction.

### 2. Tasks → stop sequence per van — `build.py`, `build2.py`
* **Construction:** cheapest insertion (a classic VRP heuristic, a greedy informed
  search): each task is inserted at the position minimising the extra kilometres in the
  least-loaded van. The delivery is pushed to the cheapest feasible later position so
  trips are interleaved when that is shorter.
* **Improvement:** **simulated annealing** (Week 6) over four neighbourhoods —
  Or-opt relocation, swap between vans, 2-opt segment reversal and segment moves.
  Temperature follows a geometric cooling schedule `T_k = T0·(T1/T0)^(k/N)`.
  Every candidate is fully replayed by the simulator, so infeasible moves (capacity,
  stock, deadline) are rejected, not repaired. Several random restarts of stage 1/2 are
  run and the best result wins.

### 3. Paths between zones — `core.py`: A* with an admissible, consistent heuristic

Search is **A\*** (Week 6): `f(n) = g(n) + h(n)`, with the OPEN/CLOSED bookkeeping from
the lecture. `g` is the exact cost so far, `h` estimates the rest. Edge weights are
`travel_minutes[period]` when minimising time and `distance_km` when minimising
kilometres; the other metric is the tie-break, so among equally good primary paths the
cheaper secondary one wins (the search keeps going while `f` can still tie).

**Heuristic.** The benchmark cities provide node coordinates in kilometres, so

```
h(n) = c · ‖p(n) − p(target)‖₂ ,      c = min over edges of cost(edge) / ‖Δp(edge)‖₂
```

**Why it is admissible and consistent** (the two properties the lecture requires):

* by the definition of `c`, every edge satisfies `cost(edge) ≥ c·‖Δp‖`;
* by the triangle inequality, `‖p(n) − p(t)‖ ≤ ‖p(n) − p(n′)‖ + ‖p(n′) − p(t)‖`, so
  `c·‖p(n) − p(t)‖ − c·‖p(n′) − p(t)‖ ≤ c·‖p(n) − p(n′)‖ ≤ cost(edge)`;
* hence `h(n) ≤ cost(edge) + h(n′)`: the heuristic is **consistent**, and consistency
  implies **admissibility** by chaining the inequality along any path to the goal.
* When coordinates are absent (the hand-made reference cases) `c = 0` and A* degenerates
  into uniform-cost search — still exact, only slower.

A* with this heuristic expands **56 % fewer nodes** than the same search with `h ≡ 0`
(measured on `hard_morning_s11`), and its output is verified to be identical to a plain
Dijkstra benchmark in `verify_astar.py` / `selftest.py`.

Results are cached per `(source, target, criterion, closure set)`.

**Deadline-constrained variant.** The replay needs "shortest route that still arrives in
time", which is a constrained shortest path. It is solved with the same A* machinery:
OPEN is ordered by `f = g_km + h_km`, labels whose time can no longer fit the budget are
pruned with `g_time + h_time > budget`, labels that cannot beat the incumbent are pruned
with `f > best_km`, and a small Pareto set per node keeps the search exact.

### 4. Re-planning and the two metrics — `eval.py`, `route.py`
A time-ordered event loop replays all vans in parallel: the van that finishes a leg first
advances next. Each road entry is checked against the closure set *at that minute*.
Planning uses a **Pareto band**: among all non-dominated (km, minutes) paths we take the
shortest one whose travel time is within `band` × the fastest (default 1.35), then shrink
the budget to what the remaining deadline allows. This optimises km while guaranteeing
arrival — the exact constrained-shortest-path trade-off the deadline imposes.
If a closure invalidates the remaining path, the leg is re-planned from the current node
and a reroute record is emitted for the visualizer (`<solution>.reroutes.json`).

## Web UI and HTTP API — `server.py`, `service.py`, `web/index.html`

```bash
python3 server.py                 # http://127.0.0.1:8000   (UI at /, docs at /api)
python3 server.py --port 8080 --host 0.0.0.0
```

Standard library only (`http.server` + `ThreadingHTTPServer`), so there is nothing to
install. The page solves the selected case immediately on load and animates the result.

### What the UI does
* **Map from the real case** — nodes at their `x_km / y_km` coordinates, every directed
  road, stations coloured by their *live* imbalance (green = surplus, amber = deficit,
  blue = balanced); a closed road turns red dashed **at its own minute**, never earlier.
* **Stations that actually change** — the stock of every station is replayed from the same
  timeline as the vans, so a surplus zone shrinks as it is emptied, a deficit zone fills up
  as deliveries arrive, and the dot flips to blue the moment it hits its target. A
  *Zones balanced n/N* bar shows the plan converging (see below).
* **Loading and unloading** — each completed visit fires a short burst: amber scooters fly
  from the street into the van on a pickup, green ones fly out of the van on a drop, the
  station ring pulses in the matching colour, and a `−5` / `+10` label floats away, so the
  exchange of scooters is visible rather than inferred.
* **Truck animation** — every van moves edge by edge along the exact paths the evaluator
  replays, at the real travel times; a scrubber, play/pause, 0.25×–4× speed and keyboard
  shortcuts (`space`, `←`, `→`, `esc`) control the timeline.
* **Click-to-track** — clicking a van (on the map or in the fleet list) isolates it: its
  route is drawn over the map in its colour, the roads it has already driven turn green,
  all other roads and vans fade out, and the panel shows its route sheet with arrival
  minutes and pickups/drops. `esc` or clicking again untracks.
* **Live progress** — while the solver runs, a truck drives back and forth over a road at
  the top of the map and the bar reports *"restart 2/3 · best 7.8 km / 11.1 min"*.
* **Blind mode** — tick it and the map starts empty: roads appear as the vans discover them,
  and closures turn red at the exact minute they happen (see the section below).
* **Metrics panel** — completeness, reroute count, metric 1 (max van time), metric 2
  (total distance), and the comparison against the reference greedy.

### Endpoints

| Method | Path | Purpose |
|---|---|---|
| GET | `/api` | machine-readable description of the API |
| GET | `/api/health` | liveness, version, case count, running jobs |
| GET | `/api/cases` | list the 1000 bundled cases with their shape |
| GET | `/api/cases/{case_id}` | the raw case JSON |
| POST | `/api/solve` | solve a posted case (body = case JSON) |
| GET | `/api/solve/{case_id}` | solve a bundled case; `?seeds=&iterations=&budget=&blind=` |
| POST | `/api/solve/async` | start a job, then poll `/api/jobs/{job_id}` for progress |
| GET | `/api/jobs/{job_id}` | job status, live progress and, when done, the result |
| POST | `/api/evaluate` | validate a solution: body `{case, solution}` |
| GET | `/api/greedy/{case_id}` | the reference greedy plan, for comparison |

```bash
curl -s localhost:8000/api/solve/easy_daytime_s11?seeds=3 > out.json
curl -s -X POST localhost:8000/api/solve \
     -H 'Content-Type: application/json' \
     --data-binary @../benchmarks_v2/cases/easy_daytime_s11.json > out.json
curl -s "localhost:8000/api/solve/hard_morning_s11?seeds=1&iterations=800" | jq .metrics
```

Every solve response carries:

```jsonc
{
  "metrics":  { "complete": true, "distance_km": 7.82, "makespan_minutes": 11.13,
                "unmet_target": 0, "reroute_count": 0, "runtime_seconds": 1.4 },
  "baseline_greedy": { "distance_km": 18.3, "makespan_minutes": 22.96, "complete": true },
  "solution": { "routes": [ ... ] },       // official format, accepted by benchmark.py
  "reroutes": [ ... ],                     // the ⟳ log
  "replay":   { "timeline": [ ... ], "per_van": { ... }, "final_stock": { ... } },
  "city":     { "nodes": [...], "edges": [...], "stations": [...], "trucks": [...],
                "closures": [...] },
  "closures": [ { "at_minute": 2.0, "edge_ids": ["n061_n062", "n062_n061"] }, ... ],
  "navigation": { "blind": false, "known_edge_ids": [...], "closed_initially": [...] }
}
```

`metrics.blind` tells a client which mode produced the numbers, and every closure carries its
`at_minute`, which is what the UI uses to reveal the red markers in time.

`replay.timeline` is a flat, time-ordered list of `move` entries
(`truck_id, edge_id, from, to, depart, arrive, km`) and `visit` entries
(`truck_id, minute, station_id, pickup, drop, load_after`) — everything an animation
or a third-party dashboard needs, already validated by the same replay that produces the
metrics. `solution` contains **only** the `routes` key, so it can be posted straight to
`benchmarks_v2/benchmark.py` or loaded into the bundled visualizer.

Robustness: `seeds`/`iterations`/`budget` are clamped (1–12, 100–100k, 100–100k), invalid
cases are rejected with the official `validate_case` message and HTTP 400, unknown ids give
404, CORS is open so other teams can call the API from their own pages, and every handler
catches exceptions instead of dropping the connection.

### Tests
`api_test.py` starts the server on an ephemeral port and drives all endpoints with
`http.client` (41 checks, including that no van ever enters a closed road on the reported
`hard_morning_s101` and that blind runs export their navigation/closure data): the returned solution is re-validated by the **official
evaluator**, the timeline kilometres are reconciled with the reported distance, the async
job is polled until done, and error paths are exercised.
`web/ui_test.js` runs the page's own JavaScript under a DOM shim (node): projection, every
van starting at its depot and ending on a real station, continuous motion, click-to-track
lighting exactly the tracked van's roads, **no road being red before its closure minute**,
blind mode revealing the network gradually (0 roads at `t=0`, a growing subset later),
stations whose live stock matches `final_stock` at the end (and never balances backwards),
and the load/unload burst spawning, travelling and cleaning itself up without detaching the
reusable pulse ring.

## Blind mode — planning without knowing the future

The brief says a van must re-plan *when* it is told that a road is blocked. The benchmark
pre-publishes those closures in `events`, which makes it possible to plan around them from
minute zero — and that is not the situation an operator is in. The solver therefore has two
modes, and both are visible in the API (`blind` flag, `metrics.blind`) and in the UI
("Blind mode" checkbox, header badge).

| | seeded run (default) | blind run (`--blind` / `blind=true`) |
|---|---|---|
| What the planner knows | the whole `events` list | nothing: the map is assumed open |
| Where closures come from | planned around up front | discovered while driving |
| What is measured | quality of the plan | quality of the plan **and** of the re-planning |
| Official `reroute_count` | 0 (paths are pre-resolved) | see `metrics.reroute_count` from our replay |

Mechanically, blind mode strips `events` before planning (`main.solve(..., blind=True)`), so
the imbalance split, the stop sequences and every A* leg are computed on the open map. The
plan is then replayed against the **real** case (`eval.py`), whose policy is:

* a road is checked at the minute the van wants to *enter* it;
* if a road that the van has not entered yet has just closed, the remaining leg is re-planned
  from the current node and a `reroute` record is appended (the ⟳ log);
* a van already on a closing road finishes that edge — exactly what the official evaluator
  does, so the two never disagree.

So on a blind run you can watch a van drive, see a road turn red in front of it, and see it
turn off onto a different road. On the published corpus this costs almost nothing (the
closures rarely fall on a planned path), which is itself a useful finding; on the reference
detour cases the same replay re-plans at the right minute (`selftest.py`).

### Visualising it — a map that is slowly learned

Blind runs animate the *discovery*, not just the driving:

* at `t = 0` no road is drawn — only stations, because that is all the dispatcher had;
* a road appears the first time a van actually drives it (`road.learned`), so the network
  grows before your eyes as the fleet explores (the panel reports how many roads are mapped);
* station labels are always visible: they are customer data, not road knowledge.

### Live stations, and the loading animation

A station is not a decoration: it is an actor with an inventory. The page keeps one counter
per station, initialised from `city.stations[].available` and mutated by every `visit` entry
in `replay.timeline` (`stock += drop - pickup`) once the playhead passes its minute.

| quantity | what drives it |
|---|---|
| dot colour | `stock == target` → blue, `stock > target` → green, `stock < target` → amber |
| dot radius | `4 + min(7, 0.55 · \|stock − target\|)` — the worse the imbalance, the bigger the dot |
| tooltip | live stock, the target, the current gap, and the stock it started with |
| *Zones balanced* bar | share of stations already at their target, updated every frame |

Because the counters are derived from the timeline rather than animated independently, the
last frame is guaranteed to equal `replay.final_stock` — `web/ui_test.js` asserts exactly
that, and that balancing never goes backwards.

The burst animation is deliberately small and short (~0.75 s): scooters leave the street dot
and rise into the van's roof (or the reverse for a drop), with a dashed guide line, a reused
pulse ring on the station, and a floating count. Effects live in their own SVG layer, are
skipped when the playhead jumps backwards, and remove themselves when they expire, so
scrubbing never leaves residue.

### Closures appear at their own minute (bug fix)

Earlier the UI painted every closed road red from frame zero, because it only had the edge
list and ignored `at_minute`. That made it look as if vans were driving through red roads —
they were not: the replay refuses to enter a closed edge, and the official evaluator agrees
(`api_test.py` and `selftest.py` now assert both facts on `hard_morning_s101`).

Roads are now painted from the playhead:

| state | look |
|---|---|
| open | grey, 1.6 px |
| closed (from its `at_minute`) | red dashed — the marker only appears at that minute |
| on the tracked van's remaining route | blue |
| already driven by the tracked van | green |
| discovered in a blind run | slightly brighter grey |
| not yet mapped (blind, `t` too early) | almost invisible, dotted |

The legend now floats in the top-right corner of the map (the projection insets the drawing
area on that side so no node hides underneath it).

## Results (all 1000 scenarios, `run_suite.py --seeds 3 --iterations 3000`)

Every plan is re-validated by `benchmarks_v2/benchmark.py`; every one is `complete: true`.
(`results/astar/ours.csv`, table generated by `python3 compare.py --ours results/astar/ours.csv`)

| Group | n | complete | km ours | km greedy | gain | makespan ours | makespan greedy |
|---|---:|---:|---:|---:|---:|---:|---:|
| easy | 331 | 331 | 10.13 | 18.39 | **−45 %** | 14.4 | 25.0 |
| medium | 330 | 330 | 35.35 | 71.80 | **−51 %** | 33.7 | 61.8 |
| hard | 330 | 330 | 106.60 | 216.46 | **−51 %** | 64.8 | 112.1 |
| reference (`edge_*`) | 9 | 9 | 2.96 | 2.96 | 0 % | 5.3 | 5.3 |

Both metrics improve together: less distance *and* earlier completion. On the 9 hand-computed
reference cases our replay reproduces the published distance, makespan and reroute count
exactly (`selftest.py`); there our result equals greedy because those cases have a single
optimal solution and greedy is already optimal on them.

Runtime on one core (median / max over 1000 cases): easy 1.1 s / 1.4 s, medium 4.2 s / 5.1 s,
hard 13.6 s / 16.2 s with 3 seeds; `run_suite.py` parallelises over cases. Switching the
router from Dijkstra to A* cut the search work (fewer node expansions per query) and made
the suite about 30 % faster at identical solution quality.

## Methods used, and which lecture they come from

| Method | Where | Lecture |
|---|---|---|
| **A\*** (`f = g + h`), OPEN/CLOSED, admissible & consistent heuristics | `core._astar`, `core._astar_budget` | Week 6 |
| best-first search, uniform-cost ordering (A* with `h ≡ 0`) | reference & fallback | Week 5 |
| constrained shortest path, Pareto label dominance pruning | `core._astar_budget` | Week 6 |
| simulated annealing, exploration/exploitation | `build2.anneal_stops` | Week 6 |
| greedy minimum-cost-arc + cycle cancelling (transportation LP) | `tasks.py` | linear programming |
| cheapest insertion, 2-opt, Or-opt (VRP local search) | `build.py`, `build2.py` | heuristic search / TSP tutorial |
| agent design: PEAS, environment properties | whole system | Week 3 |

## Extra functionality (bonus)

1. **Reroute log** (`*.reroutes.json`) — the ⟳ markers in the visualizer show the moments
   the solver re-planned a van after a closure. The official evaluator cannot observe this;
   we produce it as a separate artefact.
2. **Two path modes** — with and without `edge_ids`, per `uniform_rules_for_everyone.txt`;
   we always emit `edge_ids` so our own router is what gets measured.
3. **Blind mode** (`--blind`) — plan with the `events` list stripped, then replay against the
   real closures: this isolates the re-planning ability from the planning ability.
   On the published corpus it costs almost nothing (116 vs 113 km on a hard case, both
   complete) because the closures never hit a planned path; on the reference detour cases the
   very same replay re-plans at the right minute (`selftest.py`).
4. **Our-own reroute counter** — the official evaluator reports `reroute_count = 0` whenever
   `edge_ids` are submitted (it only validates them). `run_suite.py` therefore records both
   the official metrics and the number of re-plannings from our replay (`reroute_count`
   column vs `our_km`/`our_makespan`, which cross-check the evaluator).
5. **Web UI + HTTP API** (`server.py`, `web/index.html`) — a self-contained service that other
   teams can call, with a live map, animated vans, per-van tracking and a progress indicator.
   Bonus feature explicitly asked for in the brief ("Simulation of work also should be
   demonstrated"); it turns the benchmark into an interactive product demo.
6. **Guided A\* router** — the heuristic is derived from the map geometry, is provably
   admissible and consistent, and can be disabled (`RoadNetwork(case, heuristic=False)`) to
   obtain plain uniform-cost search; both are cross-checked against reference
   implementations in `verify_astar.py`. The deadline-constrained variant
   (`path_budget`/`path_band`) is the same A* with a resource constraint.

## Pros and cons

**Pros**
* Every candidate solution is validated by the same replay the official evaluator uses,
  so no plan is ever submitted that violates capacity, stock or the deadline.
* Construction and improvement are separate, so the search starts from a feasible plan
  and only accepts feasible moves.
* Deterministic and reproducible (`--seeds`); no library, no round-off surprises.
* Closure handling is genuinely dynamic: the path is committed and re-planned only when
  invalidated, like a real dispatcher.
* ~50 % less distance than the reference greedy with 100 % completeness.
* Routing is provably optimal for the chosen criterion: A* with an admissible, consistent
  heuristic returns exactly the Dijkstra-optimal path, only after expanding ~2× fewer nodes.
* The same code powers the CLI, the library and the web service: the API returns the very
  solution the official evaluator validates, so a demo can never drift from the benchmark.
* The web UI needs no build step, no framework and no network beyond the API itself.

**Cons**
* The transportation plan and the routing are optimised sequentially, not jointly; the
  matching of donors to receivers is fixed before sequencing, so a poor pairing cannot be
  recovered by routing.
* Simulated annealing gives no optimality guarantee; the gap to the true optimum is unknown
  (the benchmark provides no global optimum).
* Runtime grows with stops; 5 vans × 64 nodes × ~130 stops is near the limit of an
  in-process Python replay (~14 s per scenario with 3 restarts).
* The A* heuristic needs node coordinates. They are present in every benchmark case; on
  graphs without coordinates the router silently falls back to `h ≡ 0` (exact but
  unexplored by the heuristic).
* The objective prioritises distance; pushes near the deadline need the `band` parameter
  tuned or the deadline fallback, and then km degrades.
* The API solves synchronously per request and keeps jobs in memory: fine for a demo and a
  few concurrent clients, not for a multi-user deployment (no queue, persistence or auth).
* The UI draws a plain SVG map; with the 64-node hard cases and 5 vans it stays responsive,
  but a city-sized graph would need a canvas/WebGL renderer.

## Future work

* Joint optimisation: treat pairing and routing as one problem (ALNS with destroy/repair
  operators across both levels, or a MILP with a lazy cutting-plane loop on the deadline).
* Exact lower bounds on small cases to quantify the optimality gap; a proper anytime
  beam search over the PDP DAG for the ≤ 12-task subproblems.
* Rolling-horizon re-optimisation: when a closure arrives, re-optimise the *rest of the
  whole fleet*, not just the affected leg (currently each van replans alone).
* Traffic beyond period averages: per-edge time profiles inside the deadline window.
* Parallel metaheuristic (multiple islands, shared best) and a C++/numba replay kernel.
* Inadmissible-but-bounded heuristics (weighted A*, ε-admissible) with a re-planning step,
  trading a little optimality for speed on the big hard instances; the lecture explicitly
  allows them as long as the loss is bounded.
* Battery/charging constraints if the automatic-charging simplification is lifted.
* Service hardening for real use: a persistent job queue, per-client rate limits, an
  authentication token, and a WebSocket/SSE channel instead of polling for progress.
* Canvas/WebGL map rendering and a rolling-horizon replay that streams re-plans live.

