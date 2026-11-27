import logging
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response

from app.config import get_settings
from app.observability.logging import configure_logging, request_id_var
from app.security.startup import validate_security_settings
from app.api import (
    discover,
    stores,
    products,
    saved_products,
    alerts,
    health,
    auth,
    documents,
    jobs,
    rag,
    document_search_router,
    events,
)

settings = get_settings()
configure_logging()
validate_security_settings(settings)  # refuses to start with the default JWT secret outside development
logger = logging.getLogger("shopdeck.http")

app = FastAPI(
    title="ShopDeck Enterprise API & GenAI Engine",
    description="Enterprise R&D Ingestion, Hybrid Search (pgvector), and Grounded RAG Platform",
    version="2.0.0",
)

# Explicit origin list (never "*"): credentials are bearer tokens in a header,
# but there is still no reason to let arbitrary sites call the API from a browser.
origins = sorted({o.strip() for o in settings.cors_origins.split(",") if o.strip()} | {settings.frontend_origin})
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-Request-ID"],
    expose_headers=["X-Request-ID"],
)


@app.middleware("http")
async def request_context(request: Request, call_next):
    """Request id (propagated from X-Request-ID or generated), access log line,
    and latency histogram labelled by route template (not raw path, to keep
    metric cardinality bounded)."""
    request_id = request.headers.get("x-request-id") or uuid.uuid4().hex
    token = request_id_var.set(request_id)
    started = time.perf_counter()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        response.headers["X-Request-ID"] = request_id
        return response
    finally:
        elapsed = time.perf_counter() - started
        route = request.scope.get("route")
        template = getattr(route, "path", "unmatched")
        from app.observability.metrics import HTTP_LATENCY
        HTTP_LATENCY.labels(method=request.method, route=template, status=str(status)).observe(elapsed)
        if template not in ("/metrics", "/livez", "/readyz"):
            logger.info("%s %s %s %.1fms", request.method, template, status, elapsed * 1000,
                        extra={"http_method": request.method, "route": template, "status": status,
                               "duration_ms": round(elapsed * 1000, 2)})
        request_id_var.reset(token)


@app.get("/")
def root():
    return {
        "status": "ok",
        "app": "ShopDeck Enterprise R&D + GenAI Platform",
        "version": "2.0.0",
        "docs": "/docs",
    }


@app.get("/metrics", include_in_schema=False)
def metrics():
    from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

    from app.observability.metrics import register_state_collector

    register_state_collector()
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


# Core Catalogue Routes
app.include_router(health.router)
app.include_router(stores.router)
app.include_router(products.router)
app.include_router(saved_products.router)
app.include_router(alerts.router)

# Enterprise R&D & GenAI Routes
app.include_router(auth.router)
app.include_router(documents.router)
app.include_router(jobs.router)
app.include_router(events.router)
app.include_router(rag.router)
app.include_router(document_search_router.router)
app.include_router(discover.router)
