# Scooter rebalancing solver + web UI.
#
# The solver has no third-party dependencies, so the image is just a slim Python
# base plus the source. Build from the REPOSITORY ROOT (the folder that contains
# both `solution/` and `benchmarks_v2/`):
#
#     docker build -f solution/Dockerfile -t scooter-rebalancing .
#     docker run --rm -p 8000:8000 scooter-rebalancing
#     open http://127.0.0.1:8000
#
# The official `benchmarks_v2/benchmark.py` is shipped inside the image, so the
# API can re-validate any solution with the same evaluator that grades the
# submission (POST /api/evaluate).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SCOOTER_ROOT=/app \
    SCOOTER_CASES=/app/benchmarks_v2/cases

WORKDIR /app

# Copy the two things the service needs and nothing else (no results, no caches).
COPY solution/ /app/solution/
COPY benchmarks_v2/ /app/benchmarks_v2/

# Run as an unprivileged user that cannot modify the code it serves. The files stay
# owned by root and are world-readable, so the service is read-only by construction
# (only the throwaway home directory is writable).
RUN useradd --create-home --uid 10001 scooter \
 && chmod -R a-w /app
USER scooter

WORKDIR /app/solution

EXPOSE 8000

# The service must answer /api/health, not merely keep the process alive.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python3 -c "import urllib.request,sys; \
urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4).read() or sys.exit(1)"

# 0.0.0.0 is required: a process bound to 127.0.0.1 inside a container is
# unreachable through the published port.
CMD ["python3", "server.py", "--host", "0.0.0.0", "--port", "8000"]
