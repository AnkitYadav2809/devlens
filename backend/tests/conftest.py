import os

# Settings require a signing key; tests never issue real tokens.
os.environ.setdefault("JWT_SECRET", "test-secret-" + "x" * 32)
