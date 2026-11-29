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
    SecretPattern("GOOGLE_API_KEY", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    SecretPattern("GITLAB_TOKEN", re.compile(r"\bgl(?:pat|ptt|dt|rt|soat|ffct|cbt|imt|agent)-[0-9A-Za-z_-]{20,}\b")),
    SecretPattern("HUGGINGFACE_TOKEN", re.compile(r"\bhf_[A-Za-z0-9]{30,}\b")),
    SecretPattern("NPM_TOKEN", re.compile(r"\bnpm_[A-Za-z0-9]{36}\b")),
    SecretPattern("SENDGRID_KEY", re.compile(r"\bSG\.[A-Za-z0-9_-]{20,24}\.[A-Za-z0-9_-]{40,46}\b")),
    SecretPattern("TELEGRAM_BOT_TOKEN", re.compile(r"\b\d{8,10}:AA[0-9A-Za-z_-]{33}\b")),
    SecretPattern("DIGITALOCEAN_TOKEN", re.compile(r"\bdo[por]_v1_[a-f0-9]{64}\b")),
    # Azure storage and Service Bus connection strings, and SAS signatures in URLs.
    SecretPattern("AZURE_KEY", re.compile(
        r"(?i)\b(?:AccountKey|SharedAccessKey|SharedAccessSignature)=[A-Za-z0-9+/%=]{16,}|(?<=[?&])sig=[A-Za-z0-9+/%=]{20,}")),
    # Google Cloud service-account files (the private key itself is caught as PRIVATE_KEY).
    SecretPattern("GCP_SERVICE_ACCOUNT", re.compile(r"\"private_key_id\"\s*:\s*\"[0-9a-f]{20,}\"")),
    SecretPattern("ASSIGNED_SECRET", re.compile(
        r"(?i)\b(?:password|passwd|pwd|secret|client[_-]?secret|secret[_-]?key|api[_-]?key|apikey|"
        r"access[_-]?key(?:[_-]?id)?|private[_-]?key|access[_-]?token|auth[_-]?token|refresh[_-]?token|"
        r"_?authtoken|passphrase)"
        # Not code that names where the secret comes from: settings.API_KEY, os.environ[...], load_key(...).
        r"['\"]?\s*[:=]\s*['\"]?(?![A-Za-z_][\w]*\s*[.(\[])[^\s'\";,]{6,}")),
]

# Random-looking tokens no specific pattern knows (a webhook secret, an internal API key):
# long, letters mixed with digits, and close to random. Commit SHAs, UUIDs, SHA-256 hex, paths
# and identifiers are left alone; see privacy.service._detect_high_entropy.
ENTROPY_MIN_LENGTH = 24
ENTROPY_MIN_BITS = 4.0
ENTROPY_CANDIDATE = re.compile(r"(?<![\w/.+-])[A-Za-z0-9+/_-]{%d,}={0,2}(?![\w/.+=-])" % ENTROPY_MIN_LENGTH)

# Deterministic PII detectors, run alongside Presidio. Its phone recognizer only knows a few
# regions and misses formats like "+91 98765 43210".
PII_PATTERNS: list[SecretPattern] = [
    # Emails, also where the name-guessing model is off (code, CI logs): it used to be the only
    # email detector, so emails in code went unredacted.
    SecretPattern("EMAIL_ADDRESS", re.compile(r"(?<![\w.%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b")),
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
