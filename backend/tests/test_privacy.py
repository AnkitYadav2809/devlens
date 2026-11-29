import pytest

from app.privacy import service
from app.privacy.service import sanitize


@pytest.mark.parametrize("secret, label", [
    ("AKIAABCDEFGHIJKLMNOP", "AWS_ACCESS_KEY"),
    ("ghp_" + "a" * 36, "GITHUB_TOKEN"),
    ("postgresql://admin:hunter2@db.internal:5432/app", "CONNECTION_STRING"),
    ("password=SuperSecret123", "ASSIGNED_SECRET"),
    ("Authorization: Bearer abcdefghijklmnop1234", "BEARER_TOKEN"),
    ("sk_live_" + "51Hx8ZqLkT9vB2nRwYp4Ma", "STRIPE_KEY"),
    ("rk_test_" + "4eC39HqLyjWDarjtT1zdp7dc", "STRIPE_KEY"),
    ("whsec_" + "abcdefghijklmnopqrstuvwx1234", "STRIPE_WEBHOOK_SECRET"),
])
def test_secrets_are_redacted(secret, label):
    result = sanitize(f"error near {secret} in config", detect_pii=False)
    assert secret not in result.text
    assert f"<{label}>" in result.text


def test_private_key_block_is_redacted():
    key = "-----BEGIN RSA PRIVATE KEY-----\nMIIEow\nabc\n-----END RSA PRIVATE KEY-----"
    result = sanitize(f"key:\n{key}\nend", detect_pii=False)
    assert "MIIEow" not in result.text
    assert "<PRIVATE_KEY>" in result.text


def test_findings_hold_no_original_values():
    result = sanitize("token ghp_" + "b" * 36, detect_pii=False)
    assert all(not hasattr(f, "value") for f in result.findings)


def test_clean_text_is_unchanged():
    text = "TypeError: cannot read property 'map' of undefined"
    assert sanitize(text, detect_pii=False).text == text


def test_known_names_get_stable_labels_and_shared_parts_are_generic():
    text = "Sooraj Ghosh said sooraj fixed it; ask Sooraj Rao or Ghosh"
    result = sanitize(text, detect_pii=False, known_names=["Sooraj Ghosh", "Sooraj Rao"])
    assert result.text == "<PERSON_1> said <PERSON> fixed it; ask <PERSON_2> or <PERSON_1>"


def test_honorifics_and_short_parts_are_not_redacted_alone():
    result = sanitize("Sir, ping Vijay EZ. EZ team agrees", detect_pii=False, known_names=["Bhavya Sir", "Vijay EZ"])
    assert result.text == "Sir, ping <PERSON_2>. EZ team agrees"


@pytest.mark.parametrize("phone", ["+91 98765 43210", "+1 415-555-0132", "9876543210", "98765-43210"])
def test_phone_numbers_are_redacted(phone, monkeypatch):
    monkeypatch.setattr(service, "_detect_pii", lambda text: [])
    assert sanitize(f"call {phone} now").text == "call <PHONE_NUMBER> now"


def test_lowercase_ner_names_are_ignored_and_known_names_win(monkeypatch):
    class R:
        def __init__(self, entity_type, start, end):
            self.entity_type, self.start, self.end = entity_type, start, end

    text = "bhej do bhai, Vikash Kumar free ho"
    hits = [R("PERSON", 0, 7), R("PERSON", 14, 34), R("LOCATION", 8, 12)]
    monkeypatch.setattr(service, "_analyzer", lambda: type("A", (), {"analyze": lambda self, **kw: hits})())
    result = sanitize(text, known_names=["Vikash Kumar"])
    assert result.text == "bhej do bhai, <PERSON_1> free ho"


def test_known_name_inside_an_email_does_not_shrink_the_email_redaction(monkeypatch):
    text = "write to alice.smith@example.com today"
    email = type("R", (), {"entity_type": "EMAIL_ADDRESS", "start": 9, "end": 32})()
    monkeypatch.setattr(service, "_analyzer", lambda: type("A", (), {"analyze": lambda self, **kw: [email]})())
    result = sanitize(text, known_names=["alice"])
    assert result.text == "write to <EMAIL_ADDRESS> today"


def test_hashed_names_redact_typed_text_without_storing_names():
    hashes = set(service.name_hashes(["bob", "Sooraj Ghosh"]))
    assert all("bob" not in h and "sooraj" not in h for h in hashes)
    result = sanitize("On-call (bob) paged sooraj ghosh, then Ghosh fixed it", detect_pii=False, known_name_hashes=hashes)
    assert result.text == "On-call (<PERSON>) paged <PERSON>, then <PERSON> fixed it"


def test_hashed_names_ignore_partial_words():
    hashes = set(service.name_hashes(["bob"]))
    assert sanitize("bobcat and kebob", detect_pii=False, known_name_hashes=hashes).text == "bobcat and kebob"


import pytest as _pytest

from app.privacy.service import sanitize as _sanitize


@_pytest.mark.parametrize("text, label", [
    ("key AIzaSyD3x9Qk2LmN8pRt5VwXyZ1aBcDeFgHiJkL", "GOOGLE_API_KEY"),
    ("token glpat-xY9kL2mN8pQr5tVw3zAb", "GITLAB_TOKEN"),
    ("use hf_AbCdEfGhIjKlMnOpQrStUvWxYz0123456789", "HUGGINGFACE_TOKEN"),
    ("NPM_TOKEN npm_a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8", "NPM_TOKEN"),
    ("AccountName=x;AccountKey=q8Zr0Lw3Kp9Xv2Nb7Ty5Ms1Qd4Fh6Jc==;", "AZURE_KEY"),
    ("https://acct.blob.core.windows.net/c?sv=2022&sig=q8Zr0Lw3Kp9Xv2Nb7Ty5Ms1Qd4Fh6Jc%3D", "AZURE_KEY"),
    ('"private_key_id": "3f1c9a7b2e4d6f8a0b1c3d5e7f9a1b3c5d7e9f01"', "GCP_SERVICE_ACCOUNT"),
    ("SG.aBcDeFgHiJkLmNoPqRsTuV.wXyZ0123456789aBcDeFgHiJkLmNoPqRsTuVwXyZ012", "SENDGRID_KEY"),
    ("bot 123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw8", "TELEGRAM_BOT_TOKEN"),
    ("client_secret: Zx81kqP0vLm2Nw7Rt", "ASSIGNED_SECRET"),
    ('{"api_key": "k9Xq2Lm8Np4Rt7Vw"}', "ASSIGNED_SECRET"),
    ("export DEPLOY_HOOK=Q7mK2vX9pL4nR8tZ3wB6yD1fH5jC0sGa", "POSSIBLE_SECRET"),
])
def test_more_credential_formats_are_redacted(text, label):
    out = _sanitize(text, detect_pii=False).text
    assert f"<{label}>" in out, out


@_pytest.mark.parametrize("text", [
    "deployed 3f2ddbf5a1c4e8b7d9a0123456789abcdef01234 to prod",
    "digest e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    "request 123e4567-e89b-12d3-a456-426614174000 failed",
    "at /srv/app/services/payments/checkout_handler_v2.py line 3",
    "see docs/BRS/Phase-0-Foundation/overview.md first",
    "migration e47a2c8f91b3_workspace_scoped_brand_setups ran",
    "call get_user_account_settings_from_database2 now",
    "pod checkout-api-7d9f8b6c5-x2k4p restarted",
    "api_key = settings.API_KEY",
    "secret = os.environ['APP_SECRET']",
    "credentials = service_account.Credentials.from_service_account_info(info)",
])
def test_identifiers_and_code_stay_readable(text):
    assert _sanitize(text, detect_pii=False).text == text


def test_name_hash_key_is_independent_of_jwt_secret_and_old_hashes_still_match(monkeypatch):
    from app.privacy import service

    monkeypatch.setattr(service.settings, "NAME_HASH_KEY", "")
    monkeypatch.setattr(service.settings, "JWT_SECRET", "jwt-one-" + "x" * 32)
    legacy = set(service.name_hashes(["Priya Raman"]))  # stored before NAME_HASH_KEY existed

    monkeypatch.setattr(service.settings, "NAME_HASH_KEY", "name-key-" + "y" * 32)
    current = set(service.name_hashes(["Arjun Mehta"]))
    assert not current & legacy
    text = "priya said arjun pushed the fix"
    redacted = service.sanitize(text, detect_pii=False, known_name_hashes=legacy | current).text
    assert redacted == "<PERSON> said <PERSON> pushed the fix"

    # Rotating JWT_SECRET no longer breaks names hashed with NAME_HASH_KEY.
    monkeypatch.setattr(service.settings, "JWT_SECRET", "jwt-two-" + "z" * 32)
    redacted = service.sanitize(text, detect_pii=False, known_name_hashes=legacy | current).text
    assert redacted == "priya said <PERSON> pushed the fix"


def test_emails_are_redacted_even_without_the_name_model():
    from app.privacy.service import sanitize

    text = '# Maintainer: priya.raman@acme.io\nSUPPORT = "help+billing@acme.co.uk"'
    out = sanitize(text, detect_names=False).text
    assert "acme" not in out and out.count("<EMAIL_ADDRESS>") == 2
