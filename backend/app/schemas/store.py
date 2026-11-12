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
    job_id: UUID | None = None
    job_status: str | None = None
    deduplicated: bool = False  # an equivalent refresh job was already queued or running


class RefreshRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    store_id: UUID
    job_id: UUID | None
    started_at: datetime
    finished_at: datetime | None
    result: str | None
    fetch_complete: bool | None
    products_found: int | None
    products_updated: int | None
    products_deactivated: int | None
    error_message: str | None
    diagnostics: dict | None
