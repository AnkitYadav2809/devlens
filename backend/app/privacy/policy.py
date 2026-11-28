import re
from dataclasses import dataclass


@dataclass(frozen=True)
class SecretPattern:
    name: str
    regex: re.Pattern[str]


# Deterministic credential detectors. Add patterns here, with tests, as new formats show up.
SECRET_PATTERNS: list[SecretPattern] = [
    SecretPattern("PRIVATE_KEY", re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S)),
    SecretPattern("AWS_ACCESS_KEY", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    SecretPattern("GITHUB_TOKEN", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b")),
    SecretPattern("SLACK_TOKEN", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b")),
    SecretPattern("OPENAI_KEY", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")),
    # Stripe secret and restricted keys (publishable pk_ keys are public by design), and webhook signing secrets.
    SecretPattern("STRIPE_KEY", re.compile(r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}\b")),
    SecretPattern("STRIPE_WEBHOOK_SECRET", re.compile(r"\bwhsec_[A-Za-z0-9]{20,}\b")),
    SecretPattern("JWT", re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b")),
    SecretPattern("CONNECTION_STRING", re.compile(
        r"\b[a-z][a-z0-9+.-]*://[^\s:/@]+:[^\s@]+@[^\s]+", re.I)),
    SecretPattern("BEARER_TOKEN", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{16,}")),
    SecretPattern("ASSIGNED_SECRET", re.compile(
        r"(?i)\b(?:password|passwd|pwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token)"
        r"\s*[:=]\s*['\"]?[^\s'\"]{6,}")),
]

# Deterministic PII detectors, run alongside Presidio. Its phone recognizer only knows a few
# regions and misses formats like "+91 98765 43210".
PII_PATTERNS: list[SecretPattern] = [
    SecretPattern("PHONE_NUMBER", re.compile(r"(?<![\w+])\+\d{1,3}[\s-]?\(?\d{2,5}\)?(?:[\s-]?\d{2,5}){1,3}\b")),
    # Indian mobile numbers written without the country code.
    SecretPattern("PHONE_NUMBER", re.compile(r"(?<![\w+])[6-9]\d{4}[\s-]?\d{5}\b")),
]

# Presidio entities to redact.
PII_ENTITIES: list[str] = [
    "PERSON",
    "EMAIL_ADDRESS",
    "PHONE_NUMBER",
    "CREDIT_CARD",
    "IBAN_CODE",
    "IP_ADDRESS",
    "US_SSN",
    "LOCATION",
]

PII_SCORE_THRESHOLD = 0.5

# spaCy labels lowercase words as names or places far too often, especially in romanized
# Hindi and other non-English chat ("kya", "bhej do"). Lowercase hits for these are dropped;
# real participants are still caught by known-name matching.
CASE_SENSITIVE_ENTITIES = {"PERSON", "LOCATION"}

# Words in a participant's display name that are not part of their identity, so they are
# not redacted on their own ("Bhavya Pruthi Sir" redacts "Bhavya" and "Pruthi", not "Sir").
NAME_STOPWORDS = {
    "sir", "madam", "maam", "mam", "ji", "bhai", "didi", "mr", "mrs", "ms", "miss", "dr",
    "the", "and", "team", "admin",
}
NAME_PART_MIN_LENGTH = 3
