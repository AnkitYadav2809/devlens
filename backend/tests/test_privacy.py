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
