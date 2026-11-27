"""
Product knowledge documents (app/knowledge/builder.py): what goes into a
document built from a catalogue product or a discovery listing, and how it
is chunked. No database.
"""
import uuid
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace as NS

from app.ingestion.chunker import TextChunker
from app.knowledge.builder import (
    ReviewRow,
    ThemeQuote,
    build_listing_document,
    build_product_document,
    chunk_document,
    clean_text,
    money,
)


def _store(**kw):
    return NS(id=uuid.uuid4(), name="Nobero", domain="nobero.com", kind="shopping", user_id=uuid.uuid4(), **kw)


def _product(**kw):
    base = dict(
        id=uuid.uuid4(), name="Oversized Cotton Tee", brand="Nobero", price=Decimal("799.00"), currency="INR",
        availability="in_stock", original_url="https://nobero.com/products/tee",
        description="<p>Heavyweight <b>240 GSM</b> cotton.</p><ul><li>Drop shoulder</li><li>Machine wash cold</li></ul>",
        raw_attributes={"material": "100% cotton", "image_url": "https://x/y.jpg", "fit": {"type": "oversized"}},
        tags=[NS(name="tees"), NS(name="summer")],
        variants=[NS(label="M / Black", price=Decimal("799"), availability="in_stock"),
                  NS(label="L / Black", price=Decimal("849"), availability="out_of_stock")],
    )
    base.update(kw)
    return NS(**base)


def _listing(**kw):
    base = dict(
        id=uuid.uuid4(), title="Campus Trail Runner", brand="Campus", seller=None, url="https://campusshoes.com/p/trail",
        price_min=Decimal("2499"), price_max=Decimal("2999"), currency="INR", availability="in_stock",
        last_checked_at=datetime(2026, 11, 20), last_fetched_at=datetime(2026, 11, 19), gone_at=None,
        description="Breathable mesh upper.", category_key="running_shoes", canonical_product_id=None,
        attrs={"weight": {"v": 250.0, "u": "g", "verified": True, "m": "spec_table", "src": "spec_table", "c": 0.9},
               "cushioning": {"v": "high", "verified": False, "m": "text", "src": "description", "c": 0.5},
               "size": {"v": ["8", "9"], "verified": True, "m": "structured", "src": "variant_options", "c": 0.95, "variants": True}},
        variants=[NS(axes={"size": "8"}, title=None, price=Decimal("2499"), currency="INR", availability="in_stock")],
    )
    base.update(kw)
    return NS(**base)


RETAILER = NS(key="shopify:campusshoes.com", name="Campus Shoes")


def test_product_document_has_only_collected_facts_in_named_sections():
    doc = build_product_document(_product(), _store())
    assert [s.key for s in doc.sections] == ["overview", "attributes", "variants", "description"]
    overview = doc.sections[0].body
    assert "Price: ₹799." in overview and "Availability: in stock." in overview
    assert "Link: https://nobero.com/products/tee" in overview
    assert "Tags: summer, tees." in overview
    attrs = doc.sections[1].body
    assert "Material: 100% cotton." in attrs and "Fit type: oversized." in attrs
    assert "image" not in attrs.lower()                       # URLs/blobs dropped
    assert "L / Black — ₹849 — out of stock." in doc.sections[2].body
    assert "<" not in doc.sections[3].body and "Drop shoulder" in doc.sections[3].body
    assert doc.metadata["product_id"] and doc.source_kind == "catalogue_product"


def test_missing_fields_are_left_out_not_invented():
    doc = build_product_document(_product(brand=None, price=None, description=None, raw_attributes=None, tags=[],
                                          availability="unknown",
                                          variants=[NS(label="Default Title", price=None, availability="unknown")]),
                                 _store())
    assert [s.key for s in doc.sections] == ["overview"]
    text = doc.content
    assert "Brand" not in text and "Price" not in text
    assert "Availability: not stated by the store." in text


def test_listing_specs_keep_provenance_and_unverified_values_say_so():
    doc = build_listing_document(_listing(), RETAILER, category_label="Running shoes",
                                 labels={"weight": "Weight", "cushioning": "Cushioning"})
    specs = next(s for s in doc.sections if s.key == "specifications").body
    assert "Weight: 250 g (stated in the specification table)." in specs
    assert "Cushioning: high (inferred from the description, not verified)." in specs
    assert "Size: 8, 9 (available options)." in specs
    overview = doc.sections[0].body
    assert "Price: ₹2,499 to ₹2,999." in overview and "Category: Running shoes." in overview
    assert "last checked on 2026-11-20" in overview


def test_listing_reviews_exclude_duplicates_and_themes_quote_reviews():
    reviews = [
        ReviewRow(rating=5, title="Great", body="Very comfortable for long runs.", verified_purchase=True, reviewed_at=None, flags=[]),
        ReviewRow(rating=1, title=None, body="Copy pasted text.", verified_purchase=None, reviewed_at=None, flags=["duplicate_text"]),
        ReviewRow(rating=4, title=None, body="Sole wore out in 3 months.", verified_purchase=None, reviewed_at=None, flags=["burst"]),
    ]
    themes = [ThemeQuote("comfort", "positive", "Very comfortable"), ThemeQuote("durability", "negative", "Sole wore out")]
    doc = build_listing_document(_listing(), RETAILER, reviews=reviews, themes=themes)
    body = next(s for s in doc.sections if s.key == "reviews").body
    assert "ShopDeck collected 3 reviews from Campus Shoes; average rating 4.5 out of 5 across 2 rated reviews." in body
    assert "1 duplicated review left out." in body
    assert "Copy pasted" not in body
    assert "Review (5/5, verified purchase): Great. Very comfortable for long runs." in body
    assert "posted in a burst of similar reviews" in body
    themes_body = next(s for s in doc.sections if s.key == "review_themes").body
    assert 'Comfort (positive, 1 mention): "Very comfortable".' in themes_body


def test_gone_listing_says_so():
    doc = build_listing_document(_listing(gone_at=datetime(2026, 11, 25)), RETAILER)
    assert "no longer lists this product (since 2026-11-25)" in doc.content
    assert doc.metadata["gone"] is True


def test_chunks_never_span_sections_and_carry_a_context_header():
    long_desc = "\n\n".join(f"Paragraph {i}. " + "Soft breathable fabric for daily wear. " * 8 for i in range(6))
    doc = build_product_document(_product(description=long_desc), _store())
    chunks = chunk_document(doc, TextChunker(chunk_size=300, chunk_overlap=40))
    assert len(chunks) > 4
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))
    for c in chunks:
        header, body = c.content.split("\n", 1)
        assert header == f"Oversized Cotton Tee · Nobero · {header.rsplit(' · ', 1)[1]}"
        assert c.metadata["section"] in {"overview", "attributes", "variants", "description"}
        assert c.metadata["product_id"] == doc.metadata["product_id"]
        # offsets point at the body inside the document content
        assert doc.content[c.char_start:c.char_end].strip().startswith(body.strip()[:40])
    assert sum(c.metadata["section"] == "description" for c in chunks) >= 3


def test_content_hash_changes_with_content_and_embedding_model():
    a = build_product_document(_product(), _store())
    b = build_product_document(_product(price=Decimal("699")), _store())
    assert a.content_hash("hash-v1") != b.content_hash("hash-v1")
    assert a.content_hash("hash-v1") != a.content_hash("other-model")
    assert a.content_hash("hash-v1") == a.content_hash("hash-v1")


def test_money_and_html_cleanup():
    assert money(Decimal("1299.00"), "INR") == "₹1,299"
    assert money(Decimal("12.5"), "usd") == "USD 12.50"
    assert money(None, "INR") is None
    assert clean_text("<p>One</p><p>Two &amp; three</p>") == "One\n\nTwo & three"
    assert clean_text("plain text") == "plain text"
