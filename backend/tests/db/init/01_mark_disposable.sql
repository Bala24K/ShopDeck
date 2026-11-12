-- Marks this database as safe for the test suite to wipe.
-- backend/tests/conftest.py refuses to run schema resets, migrations or
-- TRUNCATE against any database that does not carry exactly this comment.
COMMENT ON DATABASE shopdeck_test IS 'shopdeck-disposable-test-db';
