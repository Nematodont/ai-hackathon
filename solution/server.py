"""HTTP API + web UI for the scooter rebalancing solver.

Standard library only (`http.server`), so it runs anywhere Python 3 runs:

    python3 server.py                 # http://127.0.0.1:8000
    python3 server.py --port 8080

Pages
    /                       the web UI (map, truck animation, click-to-track)
    /api                    machine-readable description of the endpoints

Endpoints (all JSON, CORS enabled so other teams can call us)
    GET  /api/health                        liveness + solver version
    GET  /api/cases                         list of bundled benchmark cases
    GET  /api/cases/<case_id>               the raw case JSON
    POST /api/solve                         solve a posted case
    GET  /api/solve/<case_id>               solve a bundled case (query: seeds,
                                            iterations, budget, blind)
    POST /api/solve/async                   start a job, poll it for progress
    GET  /api/jobs/<job_id>                 job status / result
    POST /api/evaluate                      validate a solution against a case
    GET  /api/greedy/<case_id>              reference greedy plan for comparison

Example
    curl -s localhost:8000/api/solve/easy_daytime_s11 > out.json
    curl -s -X POST localhost:8000/api/solve \
         -H 'Content-Type: application/json' \
         --data-binary @benchmarks_v2/cases/easy_daytime_s11.json > out.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import traceback
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent

# Where the benchmark lives. The default is the repo layout (solution/ next to
# benchmarks_v2/); SCOOTER_CASES lets a container or a caller point somewhere else
# without editing code. ROOT itself is overridable too, for a flattened image.
ROOT = Path(os.environ.get("SCOOTER_ROOT", ROOT)).resolve()
CASE_DIR = Path(os.environ.get("SCOOTER_CASES", ROOT / "benchmarks_v2" / "cases")).resolve()
if not CASE_DIR.is_dir():
    raise SystemExit(
        f"benchmark cases not found: {CASE_DIR}\n"
        "Point SCOOTER_CASES at a directory of case JSON files."
    )
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(CASE_DIR.parent))

import benchmark as official  # noqa: E402
import service  # noqa: E402

VERSION = "1.0"
INDEX = HERE / "web" / "index.html"

# case_id -> path, built once so a request never walks the disk
CASES = {path.stem: path for path in sorted(CASE_DIR.glob("*.json"))}
# job_id -> {"status", "progress", "result", "error", "started", "case_id"}
JOBS = {}
JOBS_LOCK = threading.Lock()
MAX_CASE_BYTES = 8 * 1024 * 1024


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def load_case(case_id):
    path = CASES.get(case_id)
    if path is None:
        raise KeyError(f"unknown case: {case_id}")
    return json.loads(path.read_text(encoding="utf-8-sig"))


def case_summary(case_id):
    """Cheap metadata for the case picker (no solver involved)."""
    case = load_case(case_id)
    return {
        "id": case_id,
        "difficulty": case.get("difficulty"),
        "period": case.get("period"),
        "nodes": len(case["nodes"]),
        "edges": len(case["edges"]),
        "stations": len(case["stations"]),
        "trucks": len(case["trucks"]),
        "scooters": sum(s["available"] for s in case["stations"]),
        "deadline_minutes": case.get("deadline_minutes"),
        "closures": len(case["events"]),
    }


def settings_from_query(query):
    def number(name):
        value = query.get(name, [None])[0]
        return None if value in (None, "") else int(float(value))

    def flag(name):
        value = query.get(name, [None])[0]
        if value in (None, ""):
            return None
        return value.lower() in ("1", "true", "yes", "on")

    settings = {"seeds": number("seeds"), "iterations": number("iterations"),
                "budget": number("budget"), "blind": flag("blind")}
    return {key: value for key, value in settings.items() if value is not None}


def clamp_settings(settings):
    """Keep a single request from monopolising the server."""
    out = dict(settings)
    if "seeds" in out:
        out["seeds"] = max(1, min(12, int(out["seeds"])))
    if "iterations" in out:
        out["iterations"] = max(100, min(100000, int(out["iterations"])))
    if "budget" in out:
        out["budget"] = max(100, min(100000, int(out["budget"])))
    return out


def json_bytes(payload):
    return json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")


# --------------------------------------------------------------------------- #
# job runner (async endpoint, so the UI can show live progress)
# --------------------------------------------------------------------------- #
def start_job(case, settings):
    job_id = uuid.uuid4().hex[:12]
    with JOBS_LOCK:
        JOBS[job_id] = {"job_id": job_id, "case_id": case.get("id"), "status": "running",
                        "progress": {"done": 0, "total": settings.get("seeds", 3)},
                        "result": None, "error": None, "started": time.time(),
                        "finished": None}

    def progress(done, total, best):
        with JOBS_LOCK:
            job = JOBS.get(job_id)
            if job is None:
                return
            job["progress"] = {
                "done": done, "total": total,
                "best_distance_km": None if best is None else round(best["km"], 2),
                "best_makespan_minutes": None if best is None else round(best["makespan"], 2),
            }

    def run():
        try:
            payload = service.solve_payload(case, progress=progress, **settings)
            with JOBS_LOCK:
                JOBS[job_id].update(status="done", result=payload,
                                    finished=time.time())
        except Exception as error:  # noqa: BLE001 - reported to the client
            with JOBS_LOCK:
                JOBS[job_id].update(status="error", finished=time.time(),
                                    error=f"{type(error).__name__}: {error}")

    threading.Thread(target=run, daemon=True).start()
    return job_id


def job_status(job_id):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job is None:
            raise KeyError(f"unknown job: {job_id}")
        out = {key: value for key, value in job.items() if key != "result"}
        out["elapsed_seconds"] = round(
            (job["finished"] or time.time()) - job["started"], 2)
        return out, job["result"]


# --------------------------------------------------------------------------- #
# request handler
# --------------------------------------------------------------------------- #
class Handler(BaseHTTPRequestHandler):
    server_version = f"ScooterSolver/{VERSION}"
    protocol_version = "HTTP/1.1"

    # -- plumbing ------------------------------------------------------- #
    def log_message(self, fmt, *args):  # quieter console
        if self.server.verbose:
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def send_json(self, payload, status=HTTPStatus.OK):
        body = json_bytes(payload)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_file(self, path, content_type):
        try:
            body = path.read_bytes()
        except OSError:
            self.send_json({"error": f"not found: {path.name}"}, HTTPStatus.NOT_FOUND)
            return
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_error_json(self, status, message):
        self.send_json({"error": message, "status": int(status)}, status)

    def read_json_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            raise ValueError("empty request body")
        if length > MAX_CASE_BYTES:
            raise ValueError("request body too large")
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8-sig"))
        except json.JSONDecodeError as error:
            raise ValueError(f"invalid JSON: {error}") from error

    def do_OPTIONS(self):
        self.send_response(HTTPStatus.NO_CONTENT)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Length", "0")
        self.end_headers()

    # -- routing -------------------------------------------------------- #
    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)
        try:
            if path in ("/", "/index.html"):
                return self.send_file(INDEX, "text/html; charset=utf-8")
            if path == "/api":
                return self.send_json(api_description())
            if path == "/api/health":
                return self.send_json({"status": "ok", "version": VERSION,
                                       "cases": len(CASES),
                                       "jobs_running": sum(
                                           1 for job in JOBS.values()
                                           if job["status"] == "running")})
            if path == "/api/cases":
                return self.send_json({"cases": [case_summary(cid) for cid in CASES]})
            if path.startswith("/api/cases/"):
                return self.send_json(load_case(path.rsplit("/", 1)[-1]))
            if path.startswith("/api/solve/"):
                case_id = path.rsplit("/", 1)[-1]
                case = load_case(case_id)
                payload = service.solve_payload(case, **clamp_settings(
                    settings_from_query(query)))
                return self.send_json(payload)
            if path.startswith("/api/greedy/"):
                return self.send_json(service.greedy_payload(
                    load_case(path.rsplit("/", 1)[-1])))
            if path.startswith("/api/jobs/"):
                status, result = job_status(path.rsplit("/", 1)[-1])
                status["result"] = result
                return self.send_json(status)
            return self.send_error_json(HTTPStatus.NOT_FOUND,
                                        f"no such endpoint: {path}")
        except KeyError as error:
            return self.send_error_json(HTTPStatus.NOT_FOUND, str(error).strip("'\""))
        except ValueError as error:
            return self.send_error_json(HTTPStatus.BAD_REQUEST, str(error))
        except Exception as error:  # noqa: BLE001
            traceback.print_exc()
            return self.send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR,
                                        f"{type(error).__name__}: {error}")

    def do_POST(self):
        path = urlparse(self.path).path.rstrip("/") or "/"
        try:
            if path == "/api/solve":
                case = self.read_json_body()
                validate_case_shape(case)
                settings = clamp_settings(settings_from_query(parse_qs(urlparse(self.path).query)))
                return self.send_json(service.solve_payload(case, **settings))
            if path == "/api/solve/async":
                case = self.read_json_body()
                validate_case_shape(case)
                settings = clamp_settings(settings_from_query(parse_qs(urlparse(self.path).query)))
                job_id = start_job(case, settings)
                return self.send_json({"job_id": job_id, "status": "running",
                                       "poll": f"/api/jobs/{job_id}"},
                                      HTTPStatus.ACCEPTED)
            if path == "/api/evaluate":
                body = self.read_json_body()
                for key in ("case", "solution"):
                    if key not in body:
                        raise ValueError(f"missing '{key}' in request body")
                result = official.evaluate(body["case"], body["solution"])
                return self.send_json({
                    "complete": result["complete"],
                    "unmet_target": result["unmet_target"],
                    "distance_km": round(result["distance_km"], 2),
                    "makespan_minutes": round(result["makespan_minutes"], 2),
                    "vehicle_minutes": round(result["vehicle_minutes"], 2),
                    "reroute_count": result["reroute_count"],
                })
            return self.send_error_json(HTTPStatus.NOT_FOUND,
                                        f"no such endpoint: {path}")
        except KeyError as error:
            return self.send_error_json(HTTPStatus.NOT_FOUND, str(error).strip("'\""))
        except ValueError as error:
            return self.send_error_json(HTTPStatus.BAD_REQUEST, str(error))
        except Exception as error:  # noqa: BLE001
            traceback.print_exc()
            return self.send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR,
                                        f"{type(error).__name__}: {error}")


def validate_case_shape(case):
    """Cheap structural check before handing the case to the solver."""
    if not isinstance(case, dict):
        raise ValueError("case must be a JSON object")
    for key in ("nodes", "edges", "stations", "trucks", "period", "deadline_minutes"):
        if key not in case:
            raise ValueError(f"case is missing '{key}'")
    case.setdefault("id", "posted-case")
    case.setdefault("events", [])
    official.validate_case(case)


def api_description():
    def endpoint(method, path, summary, body=None):
        item = {"method": method, "path": path, "summary": summary}
        if body:
            item["body"] = body
        return item

    return {
        "name": "Smart scooter rebalancing API",
        "version": VERSION,
        "ui": "/",
        "endpoints": [
            endpoint("GET", "/api/health", "liveness probe"),
            endpoint("GET", "/api/cases", "list bundled benchmark cases"),
            endpoint("GET", "/api/cases/{case_id}", "raw case JSON"),
            endpoint("POST", "/api/solve", "solve a posted case instance",
                     "benchmarks_v2 case JSON"),
            endpoint("GET", "/api/solve/{case_id}",
                     "solve a bundled case; query: seeds, iterations, budget, blind"),
            endpoint("POST", "/api/solve/async",
                     "start a solve job; poll /api/jobs/{job_id} for progress"),
            endpoint("GET", "/api/jobs/{job_id}", "job status with progress and result"),
            endpoint("POST", "/api/evaluate",
                     "validate a solution; body: {case, solution}"),
            endpoint("GET", "/api/greedy/{case_id}", "reference greedy plan"),
        ],
        "response": {
            "metrics": "complete, distance_km, makespan_minutes, reroute_count",
            "solution": "official {'routes': [...]} - accepted by benchmarks_v2",
            "replay.timeline": "per-edge traversals and station visits with minutes",
            "city": "nodes/edges/stations/trucks/closures for drawing",
        },
    }


def serve(host="127.0.0.1", port=8000, verbose=True):
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.verbose = verbose
    print(f"Scooter solver UI + API on http://{host}:{port}")
    print(f"  UI      : http://{host}:{port}/")
    print(f"  API doc : http://{host}:{port}/api")
    print(f"  cases   : {len(CASES)} bundled in {CASE_DIR}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nshutting down")
    finally:
        httpd.server_close()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)
    serve(args.host, args.port, verbose=not args.quiet)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
