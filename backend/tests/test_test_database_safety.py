"""
Guards for the test-database isolation in conftest.py. Pure unit tests: no
database connection is made.
"""
import os

import pytest

from tests.conftest import (
    UNCONFIGURED_SENTINEL_URL,
    UnsafeTestDatabaseError,
    assert_safe_test_database_url,
)

DEV_URL = "postgresql+psycopg2://postgres:shopdeck@localhost:5432/shopdeck"
GOOD_URL = "postgresql+psycopg2://shopdeck_test:shopdeck_test@127.0.0.1:55432/shopdeck_test"


def test_isolated_test_url_is_accepted():
    assert_safe_test_database_url(GOOD_URL, forbidden_urls=[DEV_URL])


@pytest.mark.parametrize("url, reason", [
    (DEV_URL, "_test"),                                                             # the dev DB itself
    ("postgresql+psycopg2://postgres:x@localhost:5432/shopdeck_prod", "_test"),     # wrong name
    ("sqlite:///shopdeck_test", "postgresql"),                                      # wrong engine
    ("postgresql+psycopg2://u:p@db.example.com:5432/shopdeck_test", "not local"),   # remote host
    ("not a url", "valid database URL"),
])
def test_unsafe_urls_are_rejected(url, reason):
    with pytest.raises(UnsafeTestDatabaseError, match=reason):
        assert_safe_test_database_url(url, forbidden_urls=[DEV_URL])


def test_url_identical_to_dev_server_and_database_is_rejected_even_if_named_test():
    dev_named_test = "postgresql+psycopg2://postgres:shopdeck@localhost:5432/shopdeck_test"
    with pytest.raises(UnsafeTestDatabaseError, match="same host/port/database"):
        # 127.0.0.1 vs localhost must be treated as the same server
        assert_safe_test_database_url(
            "postgresql+psycopg2://other:creds@127.0.0.1:5432/shopdeck_test", forbidden_urls=[dev_named_test]
        )


def test_app_never_sees_the_dev_database_url():
    """Whatever happens, the process-wide DATABASE_URL is either the validated
    TEST_DATABASE_URL or the unroutable sentinel, never .env's dev URL."""
    from app.config import get_settings

    effective = get_settings().database_url
    assert effective in {os.environ.get("TEST_DATABASE_URL"), UNCONFIGURED_SENTINEL_URL}
    assert effective != DEV_URL
