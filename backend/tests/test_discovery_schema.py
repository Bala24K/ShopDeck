"""
Category registry, attribute validation and unit normalisation (no DB).
"""
import json
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from app.discovery import units
from app.discovery.attributes import InvalidValue, find_values, normalize, parse_composition
from app.discovery.categories import (
    AttributeSpec, AttrType, CategoryRegistry, CategorySpec, Method, Role, get_registry,
)

HASHES = Path(__file__).parent / "fixtures" / "category_schema_hashes.json"


@pytest.fixture(scope="module")
def reg():
    return get_registry()


def attr(reg, category, key):
    a = reg.attribute(category, key)
    assert a is not None, key
    return a


# ---------------------------------------------------------------- registry

def test_acceptance_categories_exist_as_leaves(reg):
    leaves = {c.key for c in reg.leaves()}
    assert {"apparel.tops.tshirt", "electronics.computers.laptop", "footwear.athletic.running_shoes"} <= leaves
    assert {"electronics.displays.monitor", "furniture.seating.office_chair"} <= leaves
    assert all(not c.abstract for c in reg.leaves())


def test_children_inherit_and_override_parent_schema(reg):
    tshirt = reg.get("apparel.tops.tshirt")
    keys = {a.key for a in tshirt.attributes}
    assert {"composition", "fit", "gsm", "size"} <= keys          # from apparel
    assert {"neckline", "sleeve"} <= keys                          # own
    assert {t.key for t in tshirt.review_themes} >= {"stitching", "shrinkage"}
    assert tshirt.ranking is not None
    laptop = reg.get("electronics.computers.laptop")
    assert attr(reg, laptop.key, "warranty_months").dimension == "period"  # inherited


def test_category_schemas_are_distinct_per_category(reg):
    """T-shirt comparisons never show laptop fields and vice versa."""
    tshirt = set(reg.get("apparel.tops.tshirt").comparison)
    laptop = set(reg.get("electronics.computers.laptop").comparison)
    shoes = set(reg.get("footwear.athletic.running_shoes").comparison)
    assert not tshirt & laptop and not tshirt & {"ram_gb", "gpu_model"} and "cushioning" in shoes


def test_adding_a_category_needs_no_code_outside_its_definition():
    base = get_registry().all()
    kettle = CategorySpec(
        key="home.kitchen.kettle", label="Kettles", version=1, parent=None,
        synonyms=("kettle", "electric kettle"),
        attributes=(AttributeSpec("capacity_l", "Capacity", AttrType.NUMBER, dimension="data_size"),),
        comparison=("capacity_l",),
    )
    r = CategoryRegistry([*base, kettle])
    assert r.get("home.kitchen.kettle").comparison == ("capacity_l",)


@pytest.mark.parametrize("bad, message", [
    (CategorySpec(key="x", label="X", version=1, parent="missing"), "unknown parent"),
    (CategorySpec(key="x", label="X", version=1, comparison=("nope",)), "unknown attributes"),
])
def test_registry_rejects_inconsistent_definitions(bad, message):
    with pytest.raises(ValueError, match=message):
        CategoryRegistry([bad])


def test_attribute_spec_rejects_meaningless_definitions():
    with pytest.raises(ValueError):
        AttributeSpec("n", "N", AttrType.NUMBER)                       # no dimension
    with pytest.raises(ValueError):
        AttributeSpec("t", "T", AttrType.TEXT, hard_filterable=True)  # free text can't be a hard filter
    with pytest.raises(ValueError):
        AttributeSpec("e", "E", AttrType.ENUM, values=("a",), synonyms={"b": ("bee",)})


def test_schema_version_must_be_bumped_when_a_definition_changes(reg):
    """Locks each (category, version) to its resolved-schema hash. Editing a
    definition without bumping `version` fails here; after bumping, add the
    new key@version hash to tests/fixtures/category_schema_hashes.json."""
    recorded = json.loads(HASHES.read_text())
    current = {f"{c.key}@{c.version}": CategoryRegistry.schema_hash(c) for c in reg.all()}
    for key, h in current.items():
        assert key in recorded, f"new schema version {key}: record its hash {h}"
        assert recorded[key] == h, f"{key} changed without a version bump"


# ---------------------------------------------------------------- units

@pytest.mark.parametrize("text, dimension, value", [
    ("1TB SSD", "data_size", 1024.0),
    ("512 GB", "data_size", 512.0),
    ("15.6-inch FHD", "display", 15.6),
    ('27" IPS', "display", 27.0),
    ("144Hz", "frequency", 144.0),
    ("1.65 kg", "mass", 1650.0),
    ("240 GSM", "density", 240.0),
    ("2 Years", "period", 24.0),
    ("10 mm drop", "length", 10.0),
    ("70Wh battery", "energy", 70.0),
])
def test_quantities_normalise_to_canonical_units(text, dimension, value):
    q = units.parse_quantity(text, dimension=dimension)
    assert q is not None and q.value == pytest.approx(value) and q.unit == units.CANONICAL_UNIT[dimension]


def test_bare_numbers_need_an_explicit_unit():
    assert units.parse_quantity("16", dimension="data_size") is None
    assert units.parse_quantity("16", dimension="data_size", default_unit="GB").value == 16.0
    assert units.parse_quantity("10 in stock", dimension="display") is None  # 'in' is not an inch


@pytest.mark.parametrize("text, amount", [
    ("under ₹1,500", "1500"), ("below Rs. 70,000", "70000"), ("90000 rupees", "90000"),
    ("₹70k", "70000"), ("1.2 lakh rs", "120000.0"), ("INR 4,999", "4999"),
])
def test_inr_amounts(text, amount):
    (money, _, _), = units.find_money(text)
    assert money.currency == "INR" and money.amount == Decimal(amount)


def test_price_parsing_never_guesses_currency():
    assert units.parse_price(1299) is None
    assert units.parse_price(1299, "inr").currency == "INR"
    assert units.parse_price("₹1,299.00").amount == Decimal("1299.00")


# ---------------------------------------------------------------- validation

def test_numbers_are_bounds_checked(reg):
    ram = attr(reg, "electronics.computers.laptop", "ram_gb")
    assert normalize(ram, "16GB DDR5", method="text").value == 16.0
    with pytest.raises(InvalidValue):
        normalize(ram, "1024 GB", method="text")         # implausible laptop RAM
    with pytest.raises(InvalidValue):
        normalize(ram, 16, method="structured")          # no unit
    assert normalize(ram, 16, method="structured", unit_hint="GB").value == 16.0


def test_enum_values_are_canonicalised_and_ambiguity_is_rejected(reg):
    gpu = attr(reg, "electronics.computers.laptop", "gpu_model")
    assert normalize(gpu, "NVIDIA GeForce RTX 4060 Laptop GPU", method="text").value == "rtx_4060"
    assert normalize(gpu, "RTX4050", method="text").value == "rtx_4050"
    with pytest.raises(InvalidValue, match="ambiguous"):
        normalize(gpu, "RTX 4050 / RTX 4060", method="text")
    cpu = attr(reg, "electronics.computers.laptop", "cpu_family")
    assert normalize(cpu, "Intel Core Ultra 7 155H", method="spec_table").value == "intel_core_ultra_7"


def test_longest_phrase_wins(reg):
    material = attr(reg, "apparel.tops.tshirt", "material")
    assert [v for v, _, _ in find_values("Organic cotton tee", material)] == ["organic_cotton"]


def test_premium_cotton_is_never_a_composition(reg):
    comp = attr(reg, "apparel.tops.tshirt", "composition")
    with pytest.raises(InvalidValue):
        normalize(comp, "Premium cotton oversized tee", method="text")
    assert normalize(comp, "100% Cotton", method="text").value == {"cotton": 100.0}
    assert parse_composition("Cotton 60%, Polyester 40%") == {"cotton": 60.0, "polyester": 40.0}
    assert parse_composition("60% cotton") is None   # incomplete composition is not a claim of 60/40 anything


def test_verification_depends_on_extraction_method(reg):
    size = attr(reg, "apparel.tops.tshirt", "size")
    assert size.min_verified is Method.STRUCTURED and size.role is Role.VARIANT
    assert normalize(size, "M", method="structured").verified
    assert not normalize(size, "medium", method="text").verified
    upg = attr(reg, "electronics.computers.laptop", "ram_upgradeable")
    assert not normalize(upg, "yes", method="llm").verified           # an LLM guess stays unverified
    assert normalize(upg, "yes", method="spec_table").verified


def test_booleans_need_explicit_tokens(reg):
    hr = attr(reg, "furniture.seating.office_chair", "headrest")
    assert normalize(hr, "Yes", method="spec_table").value is True
    with pytest.raises(InvalidValue):
        normalize(hr, "Adjustable 3D", method="spec_table")


def test_identity_and_variant_roles_are_declared(reg):
    assert attr(reg, "electronics.computers.laptop", "ram_gb").role is Role.IDENTITY
    assert attr(reg, "apparel.tops.tshirt", "colour").role is Role.VARIANT
    assert attr(reg, "footwear.athletic.running_shoes", "size_uk").role is Role.VARIANT


def test_shoe_sizes_are_dimensionless(reg):
    size = attr(reg, "footwear.athletic.running_shoes", "size_uk")
    assert normalize(size, "UK 9", method="structured").value == 9.0
    with pytest.raises(InvalidValue):
        normalize(size, "42", method="structured")   # EU 42 is out of UK range: rejected, not misread
