"""
Builds RAG documents from product data.

A product page is not prose: it is a few facts (price, stock), a
specification table, variants, a description and, for listings, reviews.
Chunking it like a PDF mixes those up, so a document is assembled from
named sections and chunked section by section:

  * structure-aware chunking: a chunk never spans two sections, and every
    chunk carries its section name in metadata;
  * contextual chunk headers: each chunk starts with "<product> · <source> ·
    <section>", so a chunk retrieved on its own still says what it is about
    (otherwise "Price: ₹799." is unattributable);
  * long sections (descriptions, many reviews) go through the same
    TextChunker as uploaded documents, with overlap;
  * provenance stays visible: an attribute ShopDeck inferred from free text
    is written as unverified, so the answer can't present it as a fact.

Pure functions, no database access: sync.py loads rows and calls these.
"""
from __future__ import annotations

import hashlib
import html
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Iterable

from app.ingestion.base import NormalizedChunk
from app.ingestion.chunker import TextChunker

BUILDER_VERSION = "product-knowledge-v1"

SECTION_LABELS = {
    "overview": "Overview",
    "specifications": "Specifications",
    "attributes": "Details",
    "variants": "Variants",
    "description": "Description",
    "reviews": "Reviews",
    "review_themes": "What reviewers mention",
}

MAX_VARIANTS = 40
MAX_REVIEWS = 40
MAX_ATTRIBUTE_CHARS = 300

_AVAILABILITY = {"in_stock": "in stock", "out_of_stock": "out of stock", "unknown": "not stated by the store"}
_SOURCE_WORDS = {
    "feed": "the retailer's product data", "variant_options": "the variant options", "spec_table": "the specification table",
    "title": "the product title", "description": "the description", "user": "a person's correction",
}


@dataclass
class Section:
    key: str
    body: str


@dataclass
class KnowledgeDocument:
    source_kind: str            # catalogue_product | discovery_listing
    title: str
    source_uri: str
    source_label: str           # store or retailer name, used in chunk headers
    sections: list[Section]
    metadata: dict[str, Any] = field(default_factory=dict)
    doc_type: str = "product"

    @property
    def content(self) -> str:
        return "\n\n".join(f"## {SECTION_LABELS.get(s.key, s.key)}\n{s.body}" for s in self.sections)

    def content_hash(self, embedding_model: str) -> str:
        h = hashlib.sha256()
        for part in (BUILDER_VERSION, embedding_model, self.title, self.source_uri, self.content,
                     json.dumps(self.metadata, sort_keys=True, default=str)):
            h.update(part.encode("utf-8"))
            h.update(b"\x00")
        return h.hexdigest()

    def header(self, section_key: str) -> str:
        return f"{self.title} · {self.source_label} · {SECTION_LABELS.get(section_key, section_key)}"


# --------------------------------------------------------------- chunking

def chunk_document(doc: KnowledgeDocument, chunker: TextChunker) -> list[NormalizedChunk]:
    """Chunks per section. char_start/char_end point into `doc.content` (the
    section body, without the header line the chunk text is prefixed with)."""
    out: list[NormalizedChunk] = []
    offset = 0
    for i, section in enumerate(doc.sections):
        heading = f"## {SECTION_LABELS.get(section.key, section.key)}\n"
        body_start = offset + len(heading)
        for piece in chunker.chunk_text(section.body, base_metadata={}):
            out.append(NormalizedChunk(
                chunk_index=len(out),
                content=f"{doc.header(section.key)}\n{piece.content}",
                char_start=body_start + piece.char_start,
                char_end=body_start + piece.char_end,
                metadata={**{k: doc.metadata[k] for k in ("product_id", "listing_id", "url") if k in doc.metadata},
                          "section": section.key},
            ))
        offset = body_start + len(section.body) + (2 if i < len(doc.sections) - 1 else 0)
    return out


# --------------------------------------------------------------- formatting

def money(amount, currency: str | None) -> str | None:
    if amount is None:
        return None
    value = Decimal(str(amount))
    text = f"{value:,.0f}" if value == value.to_integral_value() else f"{value:,.2f}"
    if (currency or "").upper() == "INR":
        return f"₹{text}"
    return f"{currency.upper()} {text}" if currency else text


def price_range(low, high, currency) -> str | None:
    a, b = money(low, currency), money(high, currency)
    if a is None:
        return None
    return a if b is None or b == a else f"{a} to {b}"


def clean_text(raw: str | None) -> str | None:
    """HTML descriptions (Shopify body_html) to plain text; paragraph breaks
    kept so the chunker can use them."""
    if not raw:
        return None
    text = str(raw)
    if "<" in text and ">" in text:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(text, "lxml")
        for br in soup.find_all("br"):
            br.replace_with("\n")
        blocks = [b.get_text(" ", strip=True) for b in soup.find_all(["p", "li", "h1", "h2", "h3", "h4", "tr", "div"])
                  if not b.find(["p", "li", "div", "tr"])]
        text = "\n\n".join(b for b in blocks if b) or soup.get_text(" ", strip=True)
    text = html.unescape(text)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n\s*", "\n\n", text)
    return text.strip() or None


def _sentence(text: str) -> str:
    text = text.strip()
    return text if not text or text[-1] in ".!?" else text + "."


def humanize(value) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, (int, float, Decimal)):
        return f"{value}"
    if isinstance(value, dict):
        # composition {"cotton": 60, "polyester": 40}
        if value and all(isinstance(v, (int, float)) for v in value.values()):
            return ", ".join(f"{humanize(v)}% {humanize(k)}" for k, v in sorted(value.items(), key=lambda kv: -kv[1]))
        return ", ".join(f"{humanize(k)} {humanize(v)}" for k, v in value.items())
    if isinstance(value, (list, tuple, set)):
        return ", ".join(humanize(v) for v in value)
    return str(value).replace("_", " ").strip()


_UNIT_WORDS = {"gb": "GB", "mm": "mm", "in": "inches", "hz": "Hz", "g": "g", "months": "months", "gsm": "GSM", "count": ""}


def with_unit(value, unit: str | None) -> str:
    text = humanize(value)
    word = _UNIT_WORDS.get((unit or "").lower(), unit or "")
    return f"{text} {word}".strip() if word and not isinstance(value, (dict, list)) else text


# --------------------------------------------------------------- catalogue products

def build_product_document(product, store) -> KnowledgeDocument:
    """`product`: app.models.product.Product (variants and tags loaded);
    `store`: its Store."""
    store_name = store.name or store.domain
    sections: list[Section] = []

    facts = [f"{product.name} is listed by {store_name} ({store.domain})."]
    if product.brand:
        facts.append(f"Brand: {product.brand}.")
    price = money(product.price, product.currency)
    if price:
        facts.append(f"Price: {price}.")
    facts.append(f"Availability: {_AVAILABILITY.get(product.availability, product.availability)}.")
    tags = sorted(t.name for t in (product.tags or []) if t.name)
    if tags:
        facts.append(f"Tags: {', '.join(tags)}.")
    facts.append(f"Link: {product.original_url}")
    sections.append(Section("overview", "\n".join(facts)))

    attrs = _flat_attributes(product.raw_attributes or {})
    if attrs:
        sections.append(Section("attributes", "\n".join(_sentence(f"{k}: {v}") for k, v in attrs)))

    variants = list(product.variants or [])
    if len(variants) > 1 or (variants and variants[0].label.lower() not in ("default title", "default")):
        lines = []
        for v in variants[:MAX_VARIANTS]:
            bits = [v.label]
            p = money(v.price, product.currency)
            if p:
                bits.append(p)
            bits.append(_AVAILABILITY.get(v.availability, v.availability))
            lines.append(_sentence(" — ".join(bits)))
        if len(variants) > MAX_VARIANTS:
            lines.append(f"{len(variants) - MAX_VARIANTS} more variants are not listed here.")
        sections.append(Section("variants", "\n".join(lines)))

    description = clean_text(product.description)
    if description:
        sections.append(Section("description", description))

    return KnowledgeDocument(
        source_kind="catalogue_product", title=product.name, source_uri=product.original_url, source_label=store_name,
        sections=sections,
        metadata={"product_id": str(product.id), "store_id": str(store.id), "store": store_name, "url": product.original_url,
                  "price": float(product.price) if product.price is not None else None, "currency": product.currency,
                  "availability": product.availability, "kind": getattr(store.kind, "value", store.kind)},
    )


def _flat_attributes(raw: dict, prefix: str = "") -> list[tuple[str, str]]:
    """raw_attributes is a connector escape hatch: keep scalar facts, flatten
    one level of nesting, drop URLs/ids/blobs that only add noise."""
    out: list[tuple[str, str]] = []
    for key, value in raw.items():
        name = f"{prefix}{str(key).replace('_', ' ')}".strip()
        if value in (None, "", [], {}) or re.search(r"(^|\s)(id|url|html|image|images|handle)$", name.lower()):
            continue
        if isinstance(value, dict) and not prefix:
            out.extend(_flat_attributes(value, prefix=f"{name} "))
            continue
        if isinstance(value, (dict, list)) and any(isinstance(v, (dict, list)) for v in (value.values() if isinstance(value, dict) else value)):
            continue
        text = humanize(value) if not isinstance(value, str) else value.strip()
        if text:
            out.append((name[:1].upper() + name[1:], text[:MAX_ATTRIBUTE_CHARS]))
    return out


# --------------------------------------------------------------- discovery listings

@dataclass
class ReviewRow:
    rating: float | None
    title: str | None
    body: str
    verified_purchase: bool | None
    reviewed_at: datetime | None
    flags: list[str]


@dataclass
class ThemeQuote:
    theme_key: str
    polarity: str
    quote: str


def build_listing_document(listing, retailer, *, category_label: str | None = None, labels: dict[str, str] | None = None,
                           reviews: Iterable[ReviewRow] = (), themes: Iterable[ThemeQuote] = ()) -> KnowledgeDocument:
    """`listing`: app.models.discovery.Listing (variants loaded);
    `labels`: attribute key -> label from the category schema."""
    labels = labels or {}
    retailer_name = retailer.name if retailer else "an unknown retailer"
    sections: list[Section] = []

    facts = [f"{listing.title} is listed by {retailer_name}" + (f", sold by {listing.seller}" if listing.seller else "") + "."]
    if listing.brand:
        facts.append(f"Brand: {listing.brand}.")
    if category_label:
        facts.append(f"Category: {category_label}.")
    price = price_range(listing.price_min, listing.price_max, listing.currency)
    if price:
        facts.append(f"Price: {price}.")
    facts.append(f"Availability: {_AVAILABILITY.get(listing.availability, listing.availability)}.")
    checked = listing.last_checked_at or listing.last_fetched_at
    if checked:
        facts.append(f"Price and stock last checked on {checked:%Y-%m-%d}.")
    if listing.gone_at:
        facts.append(f"The retailer no longer lists this product (since {listing.gone_at:%Y-%m-%d}).")
    facts.append(f"Link: {listing.url}")
    sections.append(Section("overview", "\n".join(facts)))

    spec_lines = []
    for key, entry in sorted((listing.attrs or {}).items()):
        if not isinstance(entry, dict) or "v" not in entry:
            continue
        label = labels.get(key) or key.replace("_", " ").capitalize()
        value = with_unit(entry["v"], entry.get("u"))
        where = _SOURCE_WORDS.get(entry.get("src"), entry.get("src") or "the listing")
        if entry.get("variants"):
            note = "available options"
        elif entry.get("verified"):
            note = f"stated in {where}"
        else:
            note = f"inferred from {where}, not verified"
        line = f"{label}: {value} ({note})"
        if entry.get("conflict"):
            line += f"; the listing also says {', '.join(humanize(c) for c in entry['conflict'] if humanize(c) != humanize(entry['v']))}"
        spec_lines.append(_sentence(line))
    if spec_lines:
        sections.append(Section("specifications", "\n".join(spec_lines)))

    variants = list(listing.variants or [])
    if variants:
        lines = []
        for v in variants[:MAX_VARIANTS]:
            axes = ", ".join(f"{humanize(k)} {humanize(val)}" for k, val in (v.axes or {}).items()) or (v.title or "Variant")
            bits = [axes]
            p = money(v.price, v.currency or listing.currency)
            if p:
                bits.append(p)
            bits.append(_AVAILABILITY.get(v.availability, v.availability))
            lines.append(_sentence(" — ".join(bits)))
        if len(variants) > MAX_VARIANTS:
            lines.append(f"{len(variants) - MAX_VARIANTS} more variants are not listed here.")
        sections.append(Section("variants", "\n".join(lines)))

    description = clean_text(listing.description)
    if description:
        sections.append(Section("description", description))

    reviews = list(reviews)
    kept = [r for r in reviews if "duplicate_text" not in (r.flags or []) and "cross_product_duplicate" not in (r.flags or [])]
    if reviews:
        rated = [r.rating for r in kept if r.rating is not None]
        summary = f"ShopDeck collected {len(reviews)} review{'s' if len(reviews) != 1 else ''} from {retailer_name}"
        summary += f"; average rating {sum(rated) / len(rated):.1f} out of 5 across {len(rated)} rated review{'s' if len(rated) != 1 else ''}." if rated else "."
        dropped = len(reviews) - len(kept)
        if dropped:
            summary += f" {dropped} duplicated review{'s' if dropped != 1 else ''} left out."
        paragraphs = [summary]
        for r in kept[:MAX_REVIEWS]:
            meta = []
            if r.rating is not None:
                meta.append(f"{humanize(round(r.rating, 1))}/5")
            if r.verified_purchase:
                meta.append("verified purchase")
            if "burst" in (r.flags or []):
                meta.append("posted in a burst of similar reviews")
            lead = f"Review ({', '.join(meta)})" if meta else "Review"
            text = " ".join(x for x in (_sentence(r.title) if r.title else "", r.body.strip()) if x)
            paragraphs.append(f"{lead}: {text}")
        sections.append(Section("reviews", "\n\n".join(paragraphs)))

    by_theme: dict[tuple[str, str], list[str]] = {}
    for t in themes:
        by_theme.setdefault((t.theme_key, t.polarity), []).append(t.quote)
    if by_theme:
        lines = []
        for (theme, polarity), quotes in sorted(by_theme.items(), key=lambda kv: (-len(kv[1]), kv[0])):
            sample = "; ".join(f"\"{q.strip()}\"" for q in quotes[:3])
            lines.append(f"{humanize(theme).capitalize()} ({polarity}, {len(quotes)} mention{'s' if len(quotes) != 1 else ''}): {sample}.")
        sections.append(Section("review_themes", "\n".join(lines)))

    return KnowledgeDocument(
        source_kind="discovery_listing", title=listing.title, source_uri=listing.url, source_label=retailer_name,
        sections=sections,
        metadata={"listing_id": str(listing.id), "retailer": retailer.key if retailer else None, "url": listing.url,
                  "price": float(listing.price_min) if listing.price_min is not None else None, "currency": listing.currency,
                  "availability": listing.availability, "category": listing.category_key,
                  "canonical_product_id": str(listing.canonical_product_id) if listing.canonical_product_id else None,
                  "reviews": len(reviews), "gone": listing.gone_at is not None},
    )
