"""Demo API that the rate limiter will protect.

The endpoints do fake work (a short sleep) so we can load-test them
without needing a real database or search engine.
"""

import asyncio
import os
import socket
from contextlib import asynccontextmanager

import redis.asyncio as redis
from fastapi import FastAPI, Request

# Read config from environment variables, so the same image works everywhere:
# on your PC it's localhost; inside Docker Compose it's the service name "redis".
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")

# Inside Docker, the hostname is the container ID, so each instance gets a unique name.
INSTANCE_ID = socket.gethostname()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Runs once at startup: create ONE Redis client with a connection pool.
    # Every request reuses pooled connections instead of opening a new one
    # (opening a TCP connection per request would add latency).
    # socket_timeout: never wait more than 20 ms on Redis (design doc §7.5).
    app.state.redis = redis.from_url(
        REDIS_URL, socket_timeout=0.02, socket_connect_timeout=0.5
    )
    yield
    # Runs once at shutdown: close the connections cleanly.
    await app.state.redis.aclose()


app = FastAPI(title="Rate limiter demo API", lifespan=lifespan)


@app.middleware("http")
async def add_instance_header(request: Request, call_next):
    # Middleware wraps EVERY request: code before call_next runs before the
    # endpoint, code after it runs on the way out. The rate limiter will plug
    # in exactly like this later (check the limit before call_next).
    response = await call_next(request)
    response.headers["X-Instance-Id"] = INSTANCE_ID
    return response


@app.get("/health")
async def health() -> dict:
    # Used by Docker / the load balancer to check the instance is alive.
    # This endpoint will never be rate limited.
    #
    # It REPORTS Redis status but always returns 200. If health failed whenever
    # Redis was down, the load balancer would remove every instance at once and
    # a Redis outage would become a full API outage. The design says we fail open.
    try:
        await app.state.redis.ping()
        redis_status = "ok"
    except redis.RedisError:
        redis_status = "down"
    return {"status": "ok", "redis": redis_status}


@app.get("/v1/search")
async def search(q: str = "") -> dict:
    # Pretend to do 5 ms of I/O work (like a database query).
    # asyncio.sleep pauses only THIS request; the server keeps handling others.
    await asyncio.sleep(0.005)
    return {"query": q, "results": []}


@app.post("/login")
async def login() -> dict:
    # Will get a strict per-IP limit later (brute-force protection).
    return {"ok": True}


@app.get("/debug/client")
async def debug_client(request: Request) -> dict:
    # Shows which client IP this instance believes it is talking to.
    # Per-IP rate limits depend on this being the REAL client, not nginx.
    return {"client_ip": request.client.host, "instance": INSTANCE_ID}
