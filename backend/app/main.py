from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.api import stores, products, saved_products, alerts, health

settings = get_settings()

app = FastAPI(title="ShopDeck API", version="0.1.0")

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
    return {"status": "ok", "app": "ShopDeck API", "docs": "/docs"}

app.include_router(health.router)
app.include_router(stores.router)
app.include_router(products.router)
app.include_router(saved_products.router)
app.include_router(alerts.router)

