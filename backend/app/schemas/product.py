from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class VariantOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    label: str
    size: str | None
    color: str | None
    price: float | None
    availability: str


class ProductOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    store_id: UUID
    name: str
    description: str | None
    brand: str | None
    price: float | None
    currency: str | None
    images: list[str]
    original_url: str
    availability: str
    tags: list[str] = []
    variants: list[VariantOut] = []
    is_saved: bool = False
    raw_attributes: dict | None = None

    @classmethod
    def from_product(cls, product, *, is_saved: bool = False) -> "ProductOut":
        return cls(
            id=product.id,
            store_id=product.store_id,
            name=product.name,
            description=product.description,
            brand=product.brand,
            price=float(product.price) if product.price is not None else None,
            currency=product.currency,
            images=product.images or [],
            original_url=product.original_url,
            availability=product.availability,
            tags=[t.name for t in product.tags],
            variants=[VariantOut.model_validate(v) for v in product.variants],
            is_saved=is_saved,
            raw_attributes=product.raw_attributes,
        )


class SearchResult(BaseModel):
    product: ProductOut
    score: float
    store_name: str


class SearchResponse(BaseModel):
    query: str
    total_results: int
    stores_searched: int
    results: list[SearchResult]


class SavedProductOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    created_at: datetime
    product: ProductOut


class AlertCreate(BaseModel):
    product_id: UUID
    email: str


class AlertOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    product_id: UUID
    email: str
    enabled: bool
    triggered_at: datetime | None
    created_at: datetime
