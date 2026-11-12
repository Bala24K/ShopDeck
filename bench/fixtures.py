"""
Deterministic synthetic catalogue generator for benchmarks.

Same seed => byte-identical catalogue, so runs are comparable across
machines and commits. Shape roughly matches a Shopify store: names built
from a vocabulary, brands, 1-2 sentence descriptions, 2-5 tags from a
shared pool, 0-4 variants, ~8% out of stock, ~3% without a price.
"""
from __future__ import annotations

import random

ADJECTIVES = ["Classic", "Oversized", "Slim", "Organic", "Vintage", "Waterproof", "Lightweight", "Heavyweight",
              "Recycled", "Merino", "Linen", "Cotton", "Denim", "Quilted", "Packable", "Thermal", "Ribbed", "Cropped"]
NOUNS = ["Tee", "Hoodie", "Jacket", "Parka", "Jeans", "Chinos", "Sweater", "Cardigan", "Shirt", "Dress", "Skirt",
         "Sneaker", "Boot", "Backpack", "Tote", "Beanie", "Scarf", "Socks", "Shorts", "Vest", "Blazer", "Mug", "Lamp"]
COLOURS = ["Black", "White", "Navy", "Olive", "Sand", "Rust", "Charcoal", "Forest", "Cream", "Lilac"]
BRANDS = [f"Brand{i:02d}" for i in range(40)]
TAG_POOL = [f"tag-{i}" for i in range(300)] + ["sale", "new", "bestseller", "eco", "limited"]
SIZES = ["XS", "S", "M", "L", "XL"]


def generate(n: int, *, seed: int = 42, version: int = 1):
    """Return n NormalizedProducts. `version` > 1 changes ~10% of products
    (price/availability), for "re-ingest with some changes" scenarios."""
    from app.parsers.base import NormalizedProduct, NormalizedVariant, ParsedAvailability

    rng = random.Random(seed)
    change = random.Random(seed * 1000 + version)
    products = []
    for i in range(n):
        name = f"{rng.choice(ADJECTIVES)} {rng.choice(COLOURS)} {rng.choice(NOUNS)} {i}"
        price = None if rng.random() < 0.03 else round(rng.uniform(5, 400), 2)
        oos = rng.random() < 0.08
        if version > 1 and change.random() < 0.10:
            price = round((price or 20) * 1.1, 2)
            oos = not oos
        variants = [
            NormalizedVariant(label=size, size=size, color=rng.choice(COLOURS), price=price,
                              availability=ParsedAvailability.OUT_OF_STOCK if oos else ParsedAvailability.IN_STOCK,
                              source_variant_id=f"{i}-{size}")
            for size in rng.sample(SIZES, rng.randint(0, 4))
        ]
        products.append(NormalizedProduct(
            source_id=f"sku-{i}",
            name=name,
            price=price,
            currency="USD",
            images=[f"https://cdn.example/p/{i}.jpg"],
            product_url=f"https://shop.example/products/{i}",
            availability=ParsedAvailability.OUT_OF_STOCK if oos else ParsedAvailability.IN_STOCK,
            description=f"{name}. Made from {rng.choice(['cotton', 'wool', 'recycled polyester', 'linen'])} "
                        f"by {rng.choice(BRANDS)}, designed for {rng.choice(['everyday wear', 'travel', 'the outdoors', 'work'])}.",
            brand=rng.choice(BRANDS),
            tags=rng.sample(TAG_POOL, rng.randint(2, 5)),
            variants=variants,
            raw_attributes={"product_type": rng.choice(NOUNS)},
        ))
    return products


QUERIES = [
    "hoodie", "black jacket", "merino sweater", "waterproof parka", "denim", "linen shirt", "backpack",
    "vintage tee", "organic cotton", "thermal socks", "slim chinos", "brand07", "packable", "lamp", "olive",
    "quilted vest", "sneakr",  # typo: exercises the semantic arm
    "ribbed beanie", "cream cardigan", "lightweight shorts",
]
