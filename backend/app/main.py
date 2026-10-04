from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.api import (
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
)

settings = get_settings()

app = FastAPI(
    title="ShopDeck Enterprise API & GenAI Engine",
    description="Enterprise R&D Ingestion, Hybrid Search (pgvector), and Grounded RAG Platform",
    version="2.0.0",
)

origins = [
    settings.frontend_origin,
    "http://localhost:5173",
    "http://127.0.0.1:5173",
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.get("/")
def root():
    return {
        "status": "ok",
        "app": "ShopDeck Enterprise R&D + GenAI Platform",
        "version": "2.0.0",
        "docs": "/docs",
    }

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
app.include_router(rag.router)
app.include_router(document_search_router.router)

