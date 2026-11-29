import os

# Settings require a signing key; tests never issue real tokens.
os.environ.setdefault("JWT_SECRET", "test-secret-" + "x" * 32)

# Integration tests (tests/integration) need a real PostgreSQL with pgvector. They run only when
# TEST_DATABASE_URL names one, and point the whole app at it, so a development database is
# never touched. It must be a database just for tests: they create and drop tables in it.
if os.environ.get("TEST_DATABASE_URL"):
    os.environ["DATABASE_URL"] = os.environ["TEST_DATABASE_URL"]
