# Results

Measurements from each milestone. Every number here comes from an actual run on this machine.

## M0 — Baseline (no rate limiter)

**Setup:** 3 API replicas behind nginx, Redis running but unused by requests.
**Test:** `loadtest/smoke.js` — 10 VUs, closed loop, 10 s, `GET /v1/search` (endpoint sleeps 5 ms).
**Date:** 2026-11-29

| Metric | Value |
|---|---|
| Requests | 16,261 |
| Throughput | ~1,625 req/s |
| Failed | 0.00% |
| Latency avg / median | 6.07 ms / 5.99 ms |
| Latency p95 / max | 7.19 ms / 14.31 ms |
| Split across instances | 5,421 / 5,420 / 5,420 |

**Observations**
- ~5 ms of each request is the endpoint's own sleep, so nginx + Docker networking + FastAPI add only **~1 ms**.
- Little's Law check: `throughput = VUs / latency = 10 / 0.00607 s ≈ 1,647 req/s`, matching the measured ~1,625 req/s. In a closed-loop test, throughput is capped by latency, not by server capacity. This test did not find the system's limit.
- Round-robin is near-perfect: the three counts differ by 1 request.
