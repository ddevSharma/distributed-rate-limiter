# Distributed Rate Limiter — Design Document

| | |
|---|---|
| **Status** | Draft v0.1 |
| **Date** | 2026-11-28 |
| **Language** | Python 3.12 (asyncio) |
| **Effort** | ~2 weeks of evenings (7 milestones, 1–2 evenings each) |
| **Goal** | Learn core system design by building a rate limiter that stays correct across many servers |
| **Reuse** | Becomes the rate-limiting component (M3) of `../llm-gateway` |

---

## 1. Problem

Every public API needs to stop one client from using more than its share: abusive scrapers, buggy retry loops, brute-force login attempts, or one customer starving the others.

Limiting on a **single server** is easy: keep a counter in memory.
It gets hard when the API runs on **many servers** behind a load balancer:

```
                 ┌──► API #1  (its own counter: 40)
Client ──► LB ───┼──► API #2  (its own counter: 35)     Limit is 100/min.
                 └──► API #3  (its own counter: 38)     Client actually got 113.
```

Each server sees only part of the traffic, so the client gets roughly **N × the limit**. The counters must be shared, and shared counters bring in the real lessons: race conditions, atomicity, clock skew, hot keys, and what to do when the shared store fails.

**What you'll learn:** distributed state, race conditions and atomic operations, algorithm trade-offs (accuracy vs. memory vs. speed), latency budgets, failure modes (fail open vs. fail closed), load testing, and measuring correctness under concurrency.

---

## 2. Requirements

### 2.1 Functional
| ID | Requirement |
|---|---|
| F1 | Limit requests per **client key** (API key, user ID, or IP) per **rule** |
| F2 | Rules are configured in YAML, e.g. `100 req/min per API key` and `5 req/min per IP on /login` |
| F3 | A request can match **several rules** (e.g. 10/sec *and* 500/hour). All are checked and taken **atomically**: if one fails, none are consumed |
| F4 | **Four algorithms**, swappable per rule: fixed window, sliding window log, sliding window counter, token bucket |
| F5 | Variable **cost** per request (default 1). This is what the LLM gateway needs for token limits |
| F6 | On rejection: HTTP 429 with `Retry-After`. On every response: `RateLimit-Limit`, `RateLimit-Remaining`, `RateLimit-Reset` headers |
| F7 | Ships as a Python library + FastAPI middleware, and a demo API that uses it |

### 2.2 Non-functional
| Property | Target |
|---|---|
| Correctness | With 3 instances under heavy concurrency, over-admission ≤ 1% for the atomic algorithms |
| Latency | One Redis round-trip per request. Measure p50/p99 added latency on your machine, and explain the number |
| Availability | If Redis is slow or down, the API keeps serving (fail open, see §7.5) |
| Memory | Bounded: every key has a TTL. Estimate memory per algorithm (§3) |

### 2.3 Out of scope
- Redis Cluster / multi-region (discussed in §8, not built)
- A config UI or dynamic rule API (YAML file only)

---

## 3. Back-of-the-envelope estimates

Assume **1M active clients** and a limit of 100 requests/min each.

| Algorithm | State per client | Memory for 1M clients |
|---|---|---|
| Fixed window | 1 counter (~60 B with key overhead) | **~60 MB** |
| Sliding window counter | 2 counters (~120 B) | **~120 MB** |
| Token bucket | 2 fields: tokens + timestamp (~120 B) | **~120 MB** |
| Sliding window log | Up to 100 timestamps in a sorted set (~70 B each) | **~7 GB** |

→ **Lesson:** the "exact" algorithm costs about 60× the memory. That's why most production limiters use a sliding window counter or a token bucket.

**Throughput:** at 10,000 req/s, Redis does 10,000 script calls/s. A single Redis instance handles roughly 100k simple ops/s, so one instance is enough. Scripts are a bit slower than plain commands, so measure this in M5.

---

## 4. API

### 4.1 Library
```python
limiter = RateLimiter(redis, rules=load_rules("rules.yaml"))

decision = await limiter.check(
    client_key="key_123",
    route="/v1/search",
    cost=1,
)
# decision.allowed: bool
# decision.remaining: int        (lowest remaining across matched rules)
# decision.retry_after_s: float  (0 if allowed)
# decision.reset_s: float
```

### 4.2 Rules file
```yaml
rules:
  - name: per-key-burst
    match: { route: "*" }
    key: api_key
    algorithm: token_bucket
    capacity: 20            # burst size
    refill_per_sec: 2       # = 120/min sustained

  - name: per-key-hourly
    match: { route: "*" }
    key: api_key
    algorithm: sliding_window_counter
    limit: 2000
    window_sec: 3600

  - name: login-bruteforce
    match: { route: "/login" }
    key: ip
    algorithm: fixed_window
    limit: 5
    window_sec: 60
```

### 4.3 Demo API
```
GET  /v1/search?q=...      → 200 (fake work: sleep 5 ms)
POST /login                → 200
GET  /health               → 200 (not rate limited)
GET  /metrics              → Prometheus metrics (allowed/denied counts, limiter latency)
```

---

## 5. Architecture

```
   k6 load generator
          │
          ▼
   ┌──────────────┐
   │ nginx (LB)   │  round-robin
   └──┬────┬────┬─┘
      ▼    ▼    ▼
   ┌────┐┌────┐┌────┐
   │API1││API2││API3│   FastAPI + limiter middleware
   └─┬──┘└─┬──┘└─┬──┘   (each has a small local fallback limiter + denial cache)
     └─────┼─────┘
           ▼
      ┌─────────┐
      │  Redis  │   shared counters, updated only via Lua scripts
      └─────────┘

   Prometheus scrapes /metrics → Grafana dashboard
```

**Request path inside the middleware**
```
1. Match rules for (route, client)          → list of rules
2. Local denial cache: was this client denied
   with a retry_after that hasn't passed yet? → reject immediately, no Redis call
3. ONE Lua script call: check all matched rules, take from all or none
   (timeout 20 ms)
4. Redis error/timeout                      → local fallback limiter (§7.5)
5. Set headers; 429 if denied (and remember the denial locally)
```

---

## 6. Algorithms

Implement all four. Comparing them is the main learning.

### 6.1 Fixed window
`key = rl:{client}:{rule}:{floor(now / window)}` → `INCRBY cost`, set `EXPIRE` on the first hit.
- ✅ Simplest, smallest memory.
- ❌ **Boundary burst:** 100 requests at 0:59 and 100 at 1:00 means 200 requests in 2 seconds, all allowed.

### 6.2 Sliding window log
A sorted set of request timestamps. Remove entries older than `now − window`, count, and add if under the limit.
- ✅ Exact.
- ❌ Memory grows with the limit (see §3). Each request has an O(log n) cost.

### 6.3 Sliding window counter
Keep counts for the current and previous fixed windows. Estimate:
`count ≈ prev_count × (1 − elapsed_fraction_of_current_window) + curr_count`
- ✅ Small memory and smooths out the boundary burst.
- ❌ Approximate: it assumes requests in the previous window were spread evenly.

### 6.4 Token bucket
Fields: `tokens`, `last_refill`. On each request: `tokens = min(capacity, tokens + elapsed × refill_rate)`. Allow if `tokens ≥ cost`.
- ✅ Allows controlled bursts, supports variable cost naturally, small memory.
- ❌ Two parameters (capacity and rate) are harder to explain to users than "100 per minute".

---

## 7. Deep dives

### 7.1 The race condition (build it broken first, on purpose)
A naive shared counter:
```python
count = await redis.get(key)          # instance A reads 99
                                      # instance B reads 99
if int(count) < 100:
    await redis.set(key, count + 1)   # both write 100; both allowed → over-admission
```
**M3 exercise:** implement this, fire 1,000 concurrent requests at 3 instances, and **measure** how many get through. Then fix it.

**Fix:** a Lua script. Redis runs each script atomically, so no other command can run between the read and the write.
(For fixed window alone, `INCR` is already atomic. Lua becomes necessary for the other algorithms and for multi-rule checks.)

### 7.2 Multiple rules, all-or-nothing (F3)
If a request matches "20 burst" and "2,000/hour", checking them in two separate calls is wrong: the first rule can consume its slot, the second can reject, and the slot is wasted.
→ **One script receives all matched rules**, checks every one, and only then takes from all of them. If any fails, it writes nothing except refill/cleanup bookkeeping.

```
KEYS = [rl:{client}:burst, rl:{client}:hourly:cur, rl:{client}:hourly:prev]
-- the {client} hash tag keeps them on one Redis Cluster node (§8)
phase 1: compute each rule's state and whether it would allow `cost`
phase 2: if all allow → apply all; else → apply none
return allowed, min remaining, max retry_after
```

### 7.3 Whose clock? (clock skew)
If each API server uses its own clock, and server clocks differ by 300 ms, the windows and refill calculations disagree.
→ Use **Redis's clock** (`redis.call('TIME')`) inside the script. Every instance then sees the same "now".
**Exercise:** add a fake offset to one instance's clock in the naive version and watch the accuracy drop.

### 7.4 Hot keys and the denial cache
An abusive client sending 5,000 req/s, all rejected, still causes 5,000 Redis calls/s on one key.
→ When a client is denied with `retry_after = 2 s`, each instance remembers that locally for 2 s and rejects without asking Redis.
**Trade-off:** if the limit is changed or reset during those 2 s, the instance is briefly out of date. That's acceptable for a denial.

### 7.5 When Redis fails
| Option | Behavior | Risk |
|---|---|---|
| Fail closed | Reject everything | Your rate limiter takes the whole API down |
| Fail open | Allow everything | Abuse goes unchecked during the outage |
| **Fail open + local fallback (chosen)** | Each instance enforces `limit / N` in memory (N = number of instances, from config) | Approximate, but bounded |

Details:
- Redis call timeout: **20 ms**. A slow limiter must not make every request slow.
- A small **circuit breaker** around Redis: after 5 consecutive failures, skip Redis for 5 s and use the fallback. This stops every request from waiting out the timeout.
- Expose a metric `limiter_mode{mode="redis|fallback"}` and alert on it.

### 7.6 Measuring correctness
"It seems to work" isn't a measurement. For each algorithm, the load test:
1. Sends a known pattern (steady, a burst at the window boundary, many concurrent clients).
2. Counts the **allowed** responses per client per window.
3. Compares against the theoretical maximum → reports **over-admission %**.

Record the results in `docs/RESULTS.md`, one table per algorithm. That table is the project's main output.

---

## 8. Scaling beyond one Redis (discussion, not built)
- **Redis Cluster:** keys are spread across nodes. A multi-key script only works if all its keys are on the **same node**, so keys share a hash tag: `rl:{client}:...`. That's why the tag is in the key format from day one.
- **Replication lag:** if you read from a replica, counts can be stale. Rate-limit reads and writes both go to the primary.
- **Multi-region:** a global limit needs cross-region coordination (slow). Common answer: give each region a share of the limit and rebalance periodically.
- **Local batching:** each instance takes a lease of e.g. 10 tokens from Redis at once and spends them locally. Far fewer Redis calls, at the cost of accuracy.

---

## 9. Failure modes

| Failure | Impact | Mitigation |
|---|---|---|
| Redis down | No shared counters | Fail open with the `limit / N` local fallback, circuit breaker, alert |
| Redis slow | Every request slows down | 20 ms timeout, then fallback |
| Instance count changes | The local fallback's `limit / N` is wrong | Acceptable for an outage mode; N comes from config |
| Hot abusive key | Redis load on one key | Local denial cache |
| Clock skew between servers | Inconsistent windows | Use Redis `TIME` in scripts |
| Unbounded memory | Redis OOM | TTL on every key; sliding log only for low limits |
| Rule changed while running | Old counters keep the old meaning | Include a rule version in the key; old keys expire on their own |

---

## 10. Decisions and trade-offs

| Decision | Chosen | Alternative | Why |
|---|---|---|---|
| Deployment | Library + middleware in each API instance | Separate rate-limit service (like Envoy's) | One fewer network hop; a separate service is better when many languages need it |
| Shared state | Redis + Lua | Postgres, local only | Fast, atomic scripts, built-in TTLs |
| Atomicity | One Lua script per request (all rules) | Multiple calls / `MULTI` | `MULTI` can't branch on values it reads; Lua can |
| Clock | Redis `TIME` | Server clocks | No skew between instances |
| Redis failure | Fail open + local fallback | Fail closed | The limiter must not be the reason the API is down |
| Default algorithm | Sliding window counter | Sliding log | ~60× less memory, accuracy close enough |

---

## 11. Tech stack

| Concern | Choice |
|---|---|
| API + middleware | FastAPI + uvicorn |
| Redis client | redis-py (asyncio), scripts loaded once with `SCRIPT LOAD` / `EVALSHA` |
| Config | YAML + Pydantic for validation |
| Tests | pytest, pytest-asyncio; a real Redis in Docker for integration tests |
| Load testing | k6 |
| Metrics | prometheus-client → Prometheus + Grafana |
| Local environment | Docker Compose: nginx, 3 API instances, Redis, Prometheus, Grafana |

---

## 12. Milestones

| # | Milestone | You'll learn | Done when |
|---|---|---|---|
| **M0** | Setup: demo API, Docker Compose with nginx + 3 instances + Redis, a k6 smoke test | Containers, load balancing | `docker compose up`, k6 hits all 3 instances |
| **M1** | In-memory fixed window, single instance | Basics, headers, 429 | Unit tests pass; k6 shows exactly `limit` allowed per window |
| **M2** | Run it on 3 instances, still in memory | Why local state breaks | k6 shows ~3× the limit allowed. Write down why |
| **M3** | Redis, **naive** GET/SET → measure the race; then fix with Lua | Race conditions, atomicity | Over-admission % before vs. after, recorded |
| **M4** | All four algorithms in Lua, multi-rule all-or-nothing, Redis `TIME` | Algorithm trade-offs | Each passes the same correctness test suite |
| **M5** | Benchmark: accuracy (incl. boundary burst), memory per key, p50/p99 latency, Redis ops/s | Measuring, not guessing | `RESULTS.md` comparison table + explanation of where it tops out |
| **M6** | Failure handling: timeout, circuit breaker, local fallback, denial cache | Fail open vs. closed, graceful degradation | Stop Redis during a load test: the API keeps serving, metrics show fallback mode, then recovery |
| **M7** *(stretch)* | Grafana dashboard; rule versioning in keys; local token leasing | Observability, accuracy vs. cost | Dashboard screenshot; leasing's accuracy cost measured |

---

## 13. Project layout

```
rate-limiter/
├── docs/
│   ├── DESIGN.md
│   └── RESULTS.md            # benchmarks and correctness results (filled in M3–M6)
├── ratelimiter/              # the library
│   ├── __init__.py
│   ├── limiter.py            # RateLimiter.check()
│   ├── rules.py              # YAML loading, rule matching
│   ├── algorithms/           # one module per algorithm (Python side)
│   ├── lua/                  # one .lua per algorithm + multi-rule script
│   ├── fallback.py           # local limiter + denial cache + circuit breaker
│   └── middleware.py         # FastAPI middleware
├── demo_api/
│   └── main.py
├── loadtest/                 # k6 scripts: steady, boundary-burst, many-clients, chaos
├── tests/
├── nginx.conf
├── rules.yaml
└── docker-compose.yml
```

---

## 14. Open questions
1. Should denied requests count against the limit? (Most limiters say no, but for login brute-force, counting them is safer.)
2. How should `limit / N` adapt if instances autoscale? (Could read N from Redis on recovery, or from service discovery.)
3. At what request rate does the denial cache pay for itself? Measure it in M6.
