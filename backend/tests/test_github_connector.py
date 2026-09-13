import json
from pathlib import Path

from app.parsers.base import ParsedAvailability
from app.parsers.github_connector import _normalize, _safe_normalize, _parse_owner_and_repo

FIXTURES = Path(__file__).parent / "fixtures"


def _load_fixture():
    return json.loads((FIXTURES / "github_repos.json").read_text())


def test_normalize_active_repo():
    raw = _load_fixture()[0]
    product = _normalize(raw)

    assert product.name == "acme-labs/widget-forge"
    assert product.source_id == "501"
    assert product.price is None
    assert product.brand == "acme-labs"
    assert product.availability == ParsedAvailability.IN_STOCK
    assert product.product_url == "https://github.com/acme-labs/widget-forge"
    assert product.raw_attributes["stars"] == 1240
    assert product.raw_attributes["kind"] == "repo"


def test_normalize_puts_language_first_in_tags():
    raw = _load_fixture()[0]
    product = _normalize(raw)
    assert product.tags[0] == "TypeScript"
    assert "widgets" in product.tags


def test_normalize_archived_repo_is_out_of_stock():
    """Repos don't have "stock" — availability is repurposed to mean
    actively-maintained vs. archived, so an archived repo should read as
    out_of_stock rather than the meaningless default of unknown."""
    raw = _load_fixture()[1]
    product = _normalize(raw)
    assert product.availability == ParsedAvailability.OUT_OF_STOCK
    assert product.raw_attributes["archived"] is True


def test_malformed_repo_degrades_gracefully_not_crash():
    raw = _load_fixture()[2]
    product = _safe_normalize(raw)
    assert product is None  # missing html_url + malformed owner — should skip, not crash


def test_parse_owner_and_repo_owner_only():
    owner, repo = _parse_owner_and_repo("https://github.com/anthropics")
    assert owner == "anthropics"
    assert repo is None


def test_parse_owner_and_repo_with_repo():
    owner, repo = _parse_owner_and_repo("https://github.com/anthropics/claude-code")
    assert owner == "anthropics"
    assert repo == "claude-code"
