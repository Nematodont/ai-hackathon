"""End-to-end tests for the HTTP API, driven in-process with http.client.

    python3 api_test.py            # exits non-zero on failure

The server runs in a daemon thread on an ephemeral port, so the test needs no
network access and leaves nothing behind.
"""
from __future__ import annotations

import json
import sys
import threading
import time
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "benchmarks_v2"))

import benchmark as official  # noqa: E402
import server  # noqa: E402

FAILURES = []


def check(condition, label):
    print(("  ok   " if condition else "  FAIL ") + label)
    if not condition:
        FAILURES.append(label)


class Client:
    def __init__(self, port):
        self.port = port

    def request(self, method, path, body=None, timeout=180):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        headers = {"Content-Type": "application/json"} if body is not None else {}
        payload = None if body is None else json.dumps(body).encode()
        conn.request(method, path, body=payload, headers=headers)
        response = conn.getresponse()
        raw = response.read()
        conn.close()
        kind = response.getheader("Content-Type", "")
        data = json.loads(raw) if raw and "json" in kind else raw
        return response.status, data

    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def post(self, path, body, **kw):
        return self.request("POST", path, body, **kw)


def main():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    httpd.verbose = False
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    client = Client(port)
    case_id = "easy_daytime_s11"
    case = server.load_case(case_id)
    try:
        print("metadata endpoints")
        status, health = client.get("/api/health")
        check(status == 200 and health["status"] == "ok", f"/api/health -> {health}")
        status, doc = client.get("/api")
        check(status == 200 and len(doc["endpoints"]) >= 8,
              f"/api lists {len(doc.get('endpoints', []))} endpoints")
        status, cases = client.get("/api/cases")
        check(status == 200 and len(cases["cases"]) == 1000,
              f"/api/cases lists {len(cases.get('cases', []))} cases")
        status, one = client.get(f"/api/cases/{case_id}")
        check(status == 200 and one["id"] == case_id, "/api/cases/<id> returns the case")
        status, _ = client.get("/api/cases/nope")
        check(status == 404, "unknown case -> 404")

        print("UI")
        status, page = client.get("/")
        check(status == 200 and b"<svg id=\"map\"" in page,
              f"/ serves the UI ({len(page)} bytes)")
        check(b"select(" in page and b"api/solve/async" in page,
              "the page contains tracking + async solve wiring")

        print("solve (GET, bundled case)")
        started = time.perf_counter()
        status, payload = client.get(f"/api/solve/{case_id}?seeds=2&iterations=600")
        elapsed = time.perf_counter() - started
        check(status == 200, f"GET /api/solve/{case_id} -> {status} in {elapsed:.1f}s")
        metrics = payload["metrics"]
        check(metrics["complete"], f"plan is complete (km={metrics['distance_km']})")
        check(payload["baseline_greedy"]["distance_km"] > metrics["distance_km"],
              f"beats greedy {payload['baseline_greedy']['distance_km']} -> "
              f"{metrics['distance_km']} km")
        check(all(key in payload for key in
                  ("solution", "reroutes", "replay", "city", "metrics")),
              "payload has solution, reroutes, replay, city, metrics")
        check(set(payload["solution"]) == {"routes"},
              "solution has exactly the official 'routes' key")

        print("the returned solution must satisfy the official evaluator")
        result = official.evaluate(case, payload["solution"])
        check(result["complete"]
              and abs(result["distance_km"] - metrics["distance_km"]) < 0.01
              and abs(result["makespan_minutes"] - metrics["makespan_minutes"]) < 0.01,
              f"official evaluator agrees: km={result['distance_km']:.2f}, "
              f"makespan={result['makespan_minutes']:.2f}")

        print("replay timeline")
        timeline = payload["replay"]["timeline"]
        moves = [e for e in timeline if e["kind"] == "move"]
        visits = [e for e in timeline if e["kind"] == "visit"]
        check(len(moves) > 0 and len(visits) > 0,
              f"{len(moves)} road traversals, {len(visits)} station visits")
        check(all(m["arrive"] >= m["depart"] for m in moves),
              "every traversal ends after it starts")
        check(all(e["truck_id"] in {t["id"] for t in payload["city"]["trucks"]}
                  for e in timeline), "all timeline entries belong to known vans")
        check(abs(sum(m["km"] for m in moves) - metrics["distance_km"]) < 0.02,
              f"timeline kilometres add up to {metrics['distance_km']}")

        print("solve (POST, posted case)")
        status, posted = client.post("/api/solve?seeds=1&iterations=400", case)
        check(status == 200 and posted["metrics"]["complete"],
              f"POST /api/solve -> {status}, complete={posted['metrics']['complete']}")
        status, error = client.post("/api/solve", {"period": "morning"})
        check(status == 400 and "missing" in error["error"],
              f"invalid case -> 400 ({error.get('error')})")

        print("evaluate endpoint")
        status, evaluation = client.post("/api/evaluate",
                                         {"case": case, "solution": payload["solution"]})
        check(status == 200 and evaluation["complete"],
              f"POST /api/evaluate -> km={evaluation['distance_km']}")
        status, _ = client.post("/api/evaluate", {"case": case})
        check(status == 400, "missing solution -> 400")

        print("greedy endpoint")
        status, greedy = client.get(f"/api/greedy/{case_id}")
        check(status == 200 and greedy["metrics"]["complete"],
              f"GET /api/greedy/{case_id} -> km={greedy['metrics']['distance_km']}")

        print("async job with live progress")
        status, job = client.post("/api/solve/async?seeds=3&iterations=2500", case)
        check(status == 202 and "job_id" in job, f"POST /api/solve/async -> {status}")
        job_id = job["job_id"]
        seen_progress = set()
        deadline = time.time() + 180
        final = None
        while time.time() < deadline:
            status, state = client.get(f"/api/jobs/{job_id}")
            if status != 200:
                break
            seen_progress.add((state["progress"].get("done"), state["status"]))
            if state["status"] in ("done", "error"):
                final = state
                break
            time.sleep(0.2)
        check(final is not None, f"job finished (states seen: {sorted(seen_progress)})")
        if final:
            check(final["status"] == "done", f"job status = {final['status']}")
            check(len({p[0] for p in seen_progress if p[0] is not None}) >= 2,
                  "progress was reported incrementally")
            check(final["result"]["metrics"]["complete"],
                  f"job result complete, km={final['result']['metrics']['distance_km']}")
        status, _ = client.get("/api/jobs/deadbeef")
        check(status == 404, "unknown job -> 404")

        print("closure discipline (red roads are never driven on)")
        # hard_morning_s101 is the case reported by the user: two closures, both
        # happening while the fleet is already driving.
        hard_case = server.load_case("hard_morning_s101")
        status, hard = client.get("/api/solve/hard_morning_s101?seeds=2&iterations=1500")
        check(status == 200 and hard["metrics"]["complete"],
              f"hard_morning_s101 solved (km={hard['metrics']['distance_km']})")
        closed_at = {}
        for event in hard_case["events"]:
            for eid in event["edge_ids"]:
                closed_at.setdefault(eid, event["at_minute"])
        check(len(closed_at) == 4, f"case has {len(closed_at)} closed road ids")
        moved_on_closed = [
            e for e in hard["replay"]["timeline"]
            if e["kind"] == "move" and e["edge_id"] in closed_at
        ]
        check(not moved_on_closed,
              "no van ever enters a road that is closed at that minute")
        # and the official evaluator does not complain either
        official_hard = official.evaluate(hard_case, hard["solution"])
        check(official_hard["complete"] and official_hard["reroute_count"] == 0,
              f"official evaluator: complete, {official_hard['reroute_count']} rejections")
        early = [e for e in hard["replay"]["timeline"]
                 if e["kind"] == "move" and e["depart"] < min(closed_at.values())]
        check(len(early) > 0,
              f"{len(early)} traversals happen while all roads are still open "
              f"(they must not be painted as closed)")

        print("blind mode payload")
        status, blind_payload = client.get(
            "/api/solve/hard_morning_s101?seeds=1&iterations=600&blind=true")
        check(status == 200 and blind_payload["metrics"]["blind"] is True,
              "metrics flag the run as blind")
        check(blind_payload["navigation"]["blind"] is True,
              "navigation payload marks the map as undiscovered")
        check(len(blind_payload["navigation"]["known_edge_ids"]) ==
              len(hard_case["edges"]),
              "blind navigation still knows the geometry it planned with")
        check(len(blind_payload["closures"]) == len(hard_case["events"]),
              "closure events are exported with their minutes")
        check(all("at_minute" in c and c["edge_ids"]
                  for c in blind_payload["closures"]),
              "every closure carries a minute and its roads")
        bm = blind_payload["metrics"]
        check("adaptive_legs" in bm and "legs_total" in bm,
              f"adaptive legs are reported ({bm.get('adaptive_legs')}/"
              f"{bm.get('legs_total')})")
        check(0 <= bm["adaptive_legs"] <= bm["legs_total"],
              "adaptive legs never exceed the number of legs")
        check(bm["reroute_count"] <= bm["adaptive_legs"] or bm["adaptive_legs"] == 0,
              "a mid-leg reroute is a special case of an adaptive leg")
        check(isinstance(blind_payload.get("adaptive"), list),
              f"the adaptive log is exported "
              f"({len(blind_payload.get('adaptive', []))} entries)")

        print("robustness")
        status, _ = client.get("/api/does-not-exist")
        check(status == 404, "unknown endpoint -> 404")
        status, clamped = client.get(f"/api/solve/{case_id}?seeds=999&iterations=1")
        check(status == 200 and clamped["settings"]["seeds"] == 12
              and clamped["settings"]["iterations"] == 100,
              "settings are clamped to sane bounds")
        status, blind = client.get(f"/api/solve/{case_id}?seeds=1&iterations=300&blind=true")
        check(status == 200 and blind["settings"]["blind"] is True,
              "blind mode is honoured")
        status, options = client.request("OPTIONS", "/api/solve")
        check(status == 204, "CORS preflight -> 204")
    finally:
        httpd.shutdown()
        httpd.server_close()

    print()
    if FAILURES:
        print(f"{len(FAILURES)} check(s) failed")
        return 1
    print("all API checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
