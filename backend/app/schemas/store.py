from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, HttpUrl, ConfigDict


class StoreCreate(BaseModel):
    url: HttpUrl


class StoreOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    url: str
    domain: str
    logo_url: str | None
    banner_url: str | None
    accent_color: str | None
    status: str
    kind: str
    status_detail: str | None
    product_count: int
    created_at: datetime
    last_refresh_succeeded_at: datetime | None


class StoreRefreshOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    started_at: datetime
    finished_at: datetime | None
    result: str | None
    products_found: int | None
    products_updated: int | None
    error_message: str | None
