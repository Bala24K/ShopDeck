"""
Query interpretation, constraint evaluation and edit validation (no DB).
"""
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.discovery.query import Constraint, QueryValidationError, StructuredQuery, evaluate, interpret, validate_structured
from app.discovery.query.assistant import assist


def cons(sq, attribute):
    return [c for c in sq.constraints if c.attribute == attribute]


def one(sq, attribute):
    found = cons(sq, attribute)
    assert len(found) == 1, (attribute, sq.constraints)
    return found[0]


# ------------------------------------------------------- acceptance queries A–C

def test_a_tshirt_query_is_interpreted_with_the_fashion_schema():
    sq = interpret("Find a durable oversized cotton T-shirt under ₹1,500.")
    assert sq.category == "apparel.tops.tshirt"
    assert one(sq, "fit").value == "oversized" and one(sq, "fit").hard
    assert one(sq, "material").op == "contains" and one(sq, "material").value == "cotton"
    assert not cons(sq, "composition")          # "cotton" is not a "100% cotton" claim
    assert sq.budget.max == Decimal("1500") and sq.budget.currency == "INR" and not sq.budget.currency_assumed
    assert [q.key for q in sq.qualities] == ["durability"]
    assert "durable" not in sq.keywords and "oversized" in sq.keywords and "t-shirt" in sq.keywords
    assert sq.original == "Find a durable oversized cotton T-shirt under ₹1,500."


def test_b_laptop_query_uses_the_electronics_schema_and_invents_nothing():
    sq = interpret("Find a reliable laptop under ₹70,000 with good battery life.")
    assert sq.category == "electronics.computers.laptop"
    assert sq.constraints == []                  # no spec was stated, so none is invented
    assert {q.key for q in sq.qualities} == {"reliability", "battery_life"}
    assert sq.budget.max == Decimal("70000") and sq.unparsed == []
    assert sq.keywords == "laptop"


def test_c_running_shoe_query_maps_intended_use_to_preferences():
    sq = interpret("Find comfortable daily running shoes under ₹5,000.")
    assert sq.category == "footwear.athletic.running_shoes"
    assert sq.use_cases == ["daily_road"]
    terrain = one(sq, "terrain")
    assert terrain.value == "road" and not terrain.hard and terrain.source == "use_case"
    assert [q.key for q in sq.qualities] == ["comfort"]
    assert sq.budget.max == Decimal("5000") and sq.unparsed == []


def test_the_three_categories_get_disjoint_attribute_sets():
    a = interpret("durable oversized cotton t-shirt under 1500 rupees")
    b = interpret("RTX 4060 laptop with 16GB RAM under 90000 rupees")
    c = interpret("trail running shoes under 5000 rupees")
    attrs = lambda sq: {x.attribute for x in sq.constraints}
    assert attrs(a) and attrs(b) and attrs(c)
    assert not attrs(a) & attrs(b) and not attrs(b) & attrs(c)


# ------------------------------------------------------- specs and units

def test_laptop_specs_with_shared_dimensions_are_attributed_by_nearest_alias():
    sq = interpret("RTX 4060 laptop with 16GB RAM, 1TB SSD, under 90000 rupees")
    assert one(sq, "gpu_model").value == "rtx_4060"
    ram, storage = one(sq, "ram_gb"), one(sq, "storage_gb")
    assert (ram.value, ram.op) == (16.0, "gte") and (storage.value, storage.op) == (1024.0, "gte")
    assert sq.ambiguities == [] and sq.unparsed == []
    assert sq.keywords == "rtx 4060 laptop 16gb ram 1tb ssd"


def test_a_quantity_that_fits_several_attributes_is_reported_not_guessed():
    sq = interpret("16GB laptop")
    assert not cons(sq, "ram_gb") and not cons(sq, "storage_gb")
    (amb,) = sq.ambiguities
    assert amb.text == "16gb" and set(amb.candidates) == {"ram_gb", "storage_gb"}


def test_plausibility_bounds_resolve_otherwise_ambiguous_units():
    sq = interpret("laptop with 2TB")       # 2048 GB can only be storage
    assert one(sq, "storage_gb").value == 2048.0


def test_monitor_comparators_and_units():
    sq = interpret("Find a 27-inch monitor with an IPS panel and at least 144Hz refresh rate.")
    assert sq.category == "electronics.displays.monitor"
    assert (one(sq, "screen_inches").value, one(sq, "screen_inches").op) == (27.0, "eq")
    assert (one(sq, "refresh_hz").value, one(sq, "refresh_hz").op) == (144.0, "gte")
    assert one(sq, "panel").value == "ips"
    assert sq.unparsed == []


def test_composition_claims_are_hard_constraints():
    sq = interpret("oversized 100% cotton t-shirt")
    comp = one(sq, "composition")
    assert comp.op == "composition_min" and comp.value == {"cotton": 100.0} and comp.hard


def test_negated_and_positive_booleans():
    assert one(interpret("laptop with upgradeable RAM"), "ram_upgradeable").op == "is_true"
    assert one(interpret("office chair without headrest"), "headrest").op == "is_false"


def test_soft_markers_make_preferences():
    sq = interpret("laptop with 16GB RAM, preferably 1TB SSD")
    assert one(sq, "ram_gb").hard and not one(sq, "storage_gb").hard


def test_alternatives_with_or_become_an_in_constraint():
    sq = interpret("t-shirt in black or navy")
    c = one(sq, "colour")
    assert c.op == "in" and c.value == ["black", "navy"]


def test_office_chair_use_case_preferences():
    sq = interpret("Find an ergonomic office chair suitable for long working hours.")
    assert sq.category == "furniture.seating.office_chair" and sq.use_cases == ["long_hours"]
    assert all(not c.hard for c in sq.constraints) and {"lumbar_support", "upholstery"} <= {c.attribute for c in sq.constraints}


# ------------------------------------------------------- budget

@pytest.mark.parametrize("q, lo, hi, assumed", [
    ("t-shirt under ₹1,500", None, "1500", False),
    ("laptop below Rs. 70k", None, "70000", False),
    ("laptop under 70000", None, "70000", True),
    ("laptop between 60000 and 80000 rupees", "60000", "80000", False),
    ("running shoes ₹3000-₹5000", "3000", "5000", False),
    ("laptop above ₹50,000", "50000", None, False),
])
def test_budgets(q, lo, hi, assumed):
    b = interpret(q).budget
    assert (str(b.min) if b.min is not None else None) == lo
    assert (str(b.max) if b.max is not None else None) == hi
    assert b.currency_assumed is assumed


def test_an_assumed_currency_is_reported_as_an_ambiguity():
    sq = interpret("laptop under 70000")
    assert any("INR" in a.candidates for a in sq.ambiguities)


# ------------------------------------------------------- category detection

def test_excluded_phrases_prevent_false_category_matches():
    sq = interpret("laptop bag under ₹2000")
    assert sq.category is None


def test_a_parent_only_mention_searches_the_parent_and_offers_leaves():
    sq = interpret("shoes under ₹3000")
    assert sq.category == "footwear" and sq.category_confidence == 0.5
    assert sq.category_alternatives == ["footwear.athletic.running_shoes"]


def test_unknown_products_keep_their_words_for_keyword_search():
    sq = interpret("bluetooth speaker under ₹3000")
    assert sq.category is None and "speaker" in sq.keywords and sq.unparsed


def test_explicit_category_overrides_detection():
    sq = interpret("something comfy for runs", category="footwear.athletic.running_shoes")
    assert sq.category == "footwear.athletic.running_shoes" and sq.category_confidence == 1.0


def test_unrecognised_words_survive_as_possible_brands():
    sq = interpret("asus rtx 4060 laptop")
    assert "asus" in sq.unparsed and sq.keywords.startswith("asus")


def test_empty_and_overlong_queries_are_rejected():
    with pytest.raises(ValueError):
        interpret("   ")
    with pytest.raises(ValueError):
        interpret("x" * 501)


def test_interpretation_is_deterministic():
    q = "RTX 4060 laptop with 16GB RAM, 1TB SSD, under 90000 rupees"
    assert interpret(q).model_dump() == interpret(q).model_dump()


# ------------------------------------------------------- evaluation

LAPTOP_Q = "RTX 4060 laptop with 16GB RAM under 90000 rupees"


def test_an_rtx_4050_laptop_never_passes_as_an_rtx_4060_match():
    sq = interpret(LAPTOP_Q)
    attrs = {"gpu_model": {"v": "rtx_4050", "verified": True, "m": "text"}, "ram_gb": {"v": 16.0, "verified": True}}
    ev = evaluate(sq.hard_constraints, attrs, budget=sq.budget, price=85000, currency="INR")
    assert ev.status == "excluded" and ev.failed == ["gpu_model"]


def test_match_partial_excluded():
    sq = interpret(LAPTOP_Q)
    good = {"gpu_model": {"v": "rtx_4060", "verified": True}, "ram_gb": {"v": 32.0, "verified": True}}
    assert evaluate(sq.hard_constraints, good, budget=sq.budget, price=89999, currency="INR").status == "match"
    assert evaluate(sq.hard_constraints, good, budget=sq.budget, price=95000, currency="INR").status == "excluded"
    unknown_ram = {"gpu_model": {"v": "rtx_4060", "verified": True}}
    ev = evaluate(sq.hard_constraints, unknown_ram, budget=sq.budget, price=80000, currency="INR")
    assert ev.status == "partial" and ev.missing == ["ram_gb"]


def test_unverified_values_neither_qualify_nor_exclude():
    sq = interpret("100% cotton t-shirt")
    llm_guess = {"composition": {"v": {"cotton": 100.0}, "verified": False, "m": "llm"}}
    ev = evaluate(sq.hard_constraints, llm_guess)
    assert ev.status == "partial" and ev.results[0].outcome == "unverified"
    contradicting_guess = {"composition": {"v": {"polyester": 100.0}, "verified": False, "m": "llm"}}
    assert evaluate(sq.hard_constraints, contradicting_guess).status == "partial"


def test_premium_cotton_listing_does_not_satisfy_a_composition_requirement():
    sq = interpret("100% cotton t-shirt")
    only_material = {"material": {"v": ["cotton"], "verified": True, "m": "text"}}
    ev = evaluate(sq.hard_constraints, only_material)
    assert ev.status == "partial" and ev.missing == ["composition"]


def test_prices_in_another_currency_are_unknown_not_compared():
    sq = interpret("t-shirt under ₹1500")
    assert evaluate([], {}, budget=sq.budget, price=20, currency="USD").budget == "unknown"


# ------------------------------------------------------- edit validation

def test_valid_edits_are_normalised():
    sq = interpret(LAPTOP_Q)
    edited = sq.model_copy(update={"constraints": [
        *sq.constraints, Constraint(attribute="storage_gb", op="gte", value="1 TB"),
        Constraint(attribute="refresh_hz", op="gte", value=144, unit="Hz", hard=False),
    ]})
    out = validate_structured(edited)
    assert one(out, "storage_gb").value == 1024.0 and one(out, "refresh_hz").value == 144.0


@pytest.mark.parametrize("bad", [
    Constraint(attribute="gsm", op="gte", value=180),                    # T-shirt attribute on a laptop
    Constraint(attribute="ram_gb", op="contains", value=16),             # wrong operator for a number
    Constraint(attribute="ram_gb", op="gte", value=4096),                # implausible
    Constraint(attribute="gpu_model", op="eq", value="rtx 9999"),        # not an allowed value
    Constraint(attribute="processor", op="eq", value="i7", hard=True),   # free text can't be hard
])
def test_invalid_edits_are_rejected(bad):
    sq = interpret(LAPTOP_Q)
    with pytest.raises(QueryValidationError):
        validate_structured(sq.model_copy(update={"constraints": [bad]}))


# ------------------------------------------------------- optional assistant

class FakeAssistant:
    name = "fake"

    def __init__(self, response=None, fail=False):
        self.response, self.fail = response or {}, fail

    def suggest(self, query, *, category, categories):
        if self.fail:
            raise TimeoutError("model timed out")
        return self.response


def test_assistant_suggestions_need_confirmation_and_cannot_override():
    sq = interpret(LAPTOP_Q)
    fake = FakeAssistant({"constraints": [
        {"attribute": "gpu_model", "op": "eq", "value": "rtx_4070"},   # already constrained by the user: ignored
        {"attribute": "refresh_hz", "op": "gte", "value": 144, "unit": "Hz"},
        {"attribute": "made_up", "op": "eq", "value": 1},               # not in schema: dropped
    ]})
    out = assist(sq, fake)
    assert one(out, "gpu_model").value == "rtx_4060"
    refresh = one(out, "refresh_hz")
    assert refresh.source == "llm" and refresh.needs_confirmation and not refresh.hard
    assert refresh not in out.hard_constraints
    assert out.interpreter.endswith("+fake(1)")


def test_assistant_can_supply_a_missing_category_then_parsing_is_deterministic():
    sq = interpret("something to run 10k in, under ₹4000")
    assert sq.category is None
    out = assist(sq, FakeAssistant({"category": "footwear.athletic.running_shoes"}))
    assert out.category == "footwear.athletic.running_shoes" and out.category_confidence == 0.6
    assert out.budget.max == Decimal("4000")


def test_assistant_failure_falls_back_to_the_deterministic_result():
    sq = interpret(LAPTOP_Q)
    out = assist(sq, FakeAssistant(fail=True))
    assert out.constraints == sq.constraints and "assistant unavailable" in out.interpreter


def test_no_assistant_is_configured_by_default():
    from app.discovery.query.assistant import configured_assistant
    assert configured_assistant() is None


# ------------------------------------------------------- API

@pytest.fixture
def client():
    from app.main import app
    return TestClient(app)


def test_interpret_endpoint_returns_query_and_schema(client):
    resp = client.post("/discover/interpret", json={"query": "Find comfortable daily running shoes under ₹5,000."})
    assert resp.status_code == 200
    body = resp.json()
    assert body["query"]["category"] == "footwear.athletic.running_shoes"
    assert "cushioning" in body["category"]["comparison"] and "ram_gb" not in body["category"]["comparison"]


def test_validate_endpoint_rejects_bad_edits(client):
    sq = interpret(LAPTOP_Q).model_dump(mode="json")
    sq["constraints"].append({"attribute": "ram_gb", "op": "gte", "value": 9999})
    resp = client.post("/discover/validate", json=sq)
    assert resp.status_code == 422 and resp.json()["detail"]["errors"]


def test_category_endpoints(client):
    cats = client.get("/discover/categories").json()["categories"]
    assert any(c["key"] == "apparel.tops.tshirt" for c in cats)
    assert client.get("/discover/categories/nope").status_code == 404
