from contextlib import asynccontextmanager

import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from app.config import SHARD_DEBUG
from app.database import auth_cursor, is_connectivity_error, ping_track_topology
from app.limiter import limiter
from app.auth.router import router as auth_router
from app.routers.members import router as members_router
from app.routers.teams import router as teams_router
from app.routers.tournaments import router as tournaments_router
from app.routers.events import router as events_router
from app.routers.equipment import router as equipment_router
from app.routers.performance import router as performance_router
from app.routers.medical import router as medical_router
from app.routers.admin import router as admin_router
from app.routers.registration import router as registration_router
from app.routers.cluster import router as cluster_router
from app.routers.analytics import router as analytics_router
from app.services import monitor
from app.services.resilience import NodeUnavailable
from app.ui.routes import router as ui_router
from app.middleware import RefreshCookieMiddleware

@asynccontextmanager
async def lifespan(_: FastAPI):
    try:
        with auth_cursor() as (_c, cur):
            cur.execute("DELETE FROM sessions WHERE expires_at <= UTC_TIMESTAMP()")
    except Exception as exc:  # primary not reachable yet - the API still boots
        logging.getLogger("startup").warning("session cleanup skipped: %s", exc)
    monitor.start()
    yield
    monitor.stop()


app = FastAPI(
    title="Olympia Track",
    version="2.0",
    description="Horizontally sharded sports-league backend: bucket-based shard map, "
    "online rebalancing, sagas, read replicas and per-node circuit breakers.",
    lifespan=lifespan,
)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.add_middleware(RefreshCookieMiddleware)


@app.middleware("http")
async def shard_debug_headers(request: Request, call_next):
    response = await call_next(request)
    if SHARD_DEBUG:
        shard_target = getattr(request.state, "shard_target", None)
        shard_fanout = getattr(request.state, "shard_fanout", None)
        if shard_target:
            response.headers["X-Shard-Target"] = shard_target
        if shard_fanout:
            response.headers["X-Shard-Fanout"] = shard_fanout
    return response

app.include_router(auth_router,        prefix="/auth",                  tags=["auth"])

app.include_router(members_router,     prefix="/api/members",           tags=["members"])

app.include_router(teams_router,       prefix="/api/teams",             tags=["teams"])

app.include_router(tournaments_router, prefix="/api/tournaments",       tags=["tournaments"])

app.include_router(events_router,      prefix="/api/events",            tags=["events"])

app.include_router(equipment_router,   prefix="/api/equipment",         tags=["equipment"])

app.include_router(performance_router, prefix="/api/performance-logs",  tags=["performance"])

app.include_router(medical_router,     prefix="/api/medical-records",   tags=["medical"])

app.include_router(admin_router,        prefix="/admin",                tags=["admin"])

app.include_router(registration_router, prefix="/api/registrations",    tags=["registrations"])

app.include_router(cluster_router,      prefix="/api/cluster",          tags=["cluster"])

app.include_router(analytics_router,    prefix="/api/analytics",        tags=["analytics"])

app.include_router(ui_router,           prefix="/ui",                   tags=["ui"])


@app.exception_handler(NodeUnavailable)
async def node_unavailable_handler(_: Request, exc: NodeUnavailable):
    # A shard (or the primary) is down / its circuit is open: fail fast with
    # 503 instead of hanging, so clients can retry.
    return JSONResponse(
        status_code=503,
        content={"detail": f"Database node unavailable: {exc.node} ({exc.reason})"},
        headers={"Retry-After": "2"},
    )


@app.exception_handler(Exception)
async def connectivity_error_handler(request: Request, exc: Exception):
    if is_connectivity_error(exc):
        return JSONResponse(status_code=503, content={"detail": "Database node unavailable"}, headers={"Retry-After": "2"})
    logging.getLogger("api").exception("unhandled error on %s", request.url.path)
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


@app.get("/")
def root():
    return RedirectResponse(url="/ui/login", status_code=303)


@app.get("/health/live", include_in_schema=False)
def liveness():
    return {"status": "ok"}


@app.get("/health", description="Probes every node (primary, shard primaries, replicas).")
def health():
    nodes = ping_track_topology()
    degraded = [name for name, status in nodes.items() if status != "ok"]
    return JSONResponse(
        status_code=200 if not degraded else 207,
        content={"status": "ok" if not degraded else "degraded", "nodes": nodes, "down": degraded},
    )
