# Distributed Rate Limiter

A rate limiter that stays correct when an API runs on **many servers**, built step by step to learn system design.

Limiting requests on one server is easy: keep a counter in memory. Behind a load balancer, each server only sees part of the traffic, so a client can get roughly *N × the limit*. This project shares the counters in Redis and works through what that brings: race conditions, atomic Lua scripts, clock skew, hot keys, and what to do when Redis fails.

- **Design:** [docs/DESIGN.md](docs/DESIGN.md)
- **Measurements:** [docs/RESULTS.md](docs/RESULTS.md)

## Architecture

```
k6 ──► nginx (load balancer) ──► API ×3 (FastAPI) ──► Redis
```

## Run it

Requires Docker.

```bash
docker compose up --build -d                      # Redis, 3 API instances, nginx
curl -i http://localhost:8000/v1/search           # note the X-Instance-Id header rotating
docker compose run --rm k6 run /scripts/smoke.js  # load test
docker compose down
```

## Progress

| Milestone | Status |
|---|---|
| M0 — Setup: Docker Compose, nginx + 3 instances, Redis, k6 smoke test | ✅ |
| M1 — In-memory fixed window, single instance | ⏳ |
| M2 — Show why in-memory state breaks across 3 instances | |
| M3 — Redis: naive version (race condition), then atomic Lua | |
| M4 — All four algorithms, multi-rule all-or-nothing | |
| M5 — Benchmarks: accuracy, memory, latency | |
| M6 — Failure handling: fail open, fallback, denial cache | |
| M7 — Stretch: dashboards, rule versioning, token leasing | |
