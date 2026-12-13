from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    DATABASE_URL: str = "postgresql+psycopg://devlens:devlens@localhost:5432/devlens"
    REDIS_URL: str = "redis://localhost:6379/0"

    OLLAMA_BASE_URL: str = "http://localhost:11434"
    OLLAMA_MODEL: str = "qwen2.5:7b"
    OLLAMA_EMBED_MODEL: str = "nomic-embed-text"
    EMBEDDING_DIM: int = 768
    # Ollama defaults to a 4096-token window and silently cuts off the start of longer
    # prompts (the instructions), so set it explicitly. Larger windows use more RAM.
    OLLAMA_NUM_CTX: int = 8192
    # Most evidence put in one prompt, in tokens, whatever the window allows. On a CPU the model
    # reads roughly 10-25 tokens a second, so this bounds the wait; raise it with a GPU.
    EVIDENCE_TOKEN_BUDGET: int = 3000
    # Bounds one generation, not the wait for a turn at the model (MODEL_QUEUE_TIMEOUT_SECONDS).
    MODEL_TIMEOUT_SECONDS: float = 120
    # Model calls at once across the API and the worker; match Ollama's OLLAMA_NUM_PARALLEL.
    # Interactive calls go before background jobs. 0 turns the shared queue off.
    MODEL_CONCURRENCY: int = Field(default=1, ge=0, le=32)
    MODEL_QUEUE_TIMEOUT_SECONDS: float = 600
    # Retries when Ollama is unreachable or erroring before anything was generated.
    MODEL_RETRIES: int = Field(default=2, ge=0, le=5)
    # A model per kind of call; empty uses OLLAMA_MODEL. chat: project chat. analysis: debug
    # reports. claim: checking each cause against its evidence. plan: the agent's next step.
    # extract: timelines, digests and postmortem drafts in the background.
    OLLAMA_MODEL_CHAT: str = ""
    OLLAMA_MODEL_ANALYSIS: str = ""
    OLLAMA_MODEL_CLAIM: str = ""
    OLLAMA_MODEL_PLAN: str = ""
    OLLAMA_MODEL_EXTRACT: str = ""
    # Tools the investigation agent may choose itself, after its opening search. Each is a
    # model call, about 15-30 s on a CPU.
    AGENT_MAX_STEPS: int = 3
    # Jobs the worker runs at once. Model calls still take turns (MODEL_CONCURRENCY, people before
    # background jobs), so this mostly lets a debug run start while a long sync or digest runs.
    WORKER_MAX_JOBS: int = 4
    # Debug analyses and investigations run in the worker, so an API restart doesn't stop them and
    # people can re-attach to their progress. false runs them in the API process (no worker needed).
    DEBUG_RUNS_IN_WORKER: bool = True

    # Logs: "text" for a terminal, "json" (one object per line) for a log collector.
    LOG_LEVEL: str = "INFO"
    LOG_FORMAT: str = Field(default="text", pattern="^(text|json)$")
    # OpenTelemetry collector (OTLP over HTTP), e.g. http://lgtm:4318. Empty turns tracing off.
    OTEL_EXPORTER_OTLP_ENDPOINT: str = ""

    RATE_LIMIT_PER_MINUTE: int = 10
    LOGIN_RATE_LIMIT_PER_MINUTE: int = 5

    # Anyone who can reach the server may create an account. Turn off once the team has signed up:
    # then only people with a pending project invite can register (with the invited address).
    ALLOW_REGISTRATION: bool = True

    # No default: a guessable signing key would let anyone mint tokens.
    JWT_SECRET: str = Field(min_length=32)
    # Short-lived: sessions continue through the refresh token, which can be revoked.
    ACCESS_TOKEN_TTL_MINUTES: int = 15
    # Sliding: each refresh issues a new token valid this long.
    REFRESH_TOKEN_TTL_DAYS: int = 30
    # Two tabs refreshing at once both present the same token; that isn't theft.
    REFRESH_REUSE_GRACE_SECONDS: int = 30
    # Send the refresh cookie over HTTPS only. Turn on in any deployment that isn't localhost.
    COOKIE_SECURE: bool = False

    # spaCy refuses texts over 1,000,000 characters, so keep uploads under that.
    IMPORT_MAX_BYTES: int = Field(default=1_000_000, le=1_000_000)
    # PDF and Office files (uploads and Drive): they're mostly not text, so they may be bigger.
    DOCUMENT_MAX_BYTES: int = Field(default=25_000_000, le=100_000_000)
    IMPORT_PREVIEW_TTL_HOURS: int = 24

    # Screenshots and other images read by OCR (app/media/). The reader runs in a child process
    # with these limits; ONNX Runtime reserves a lot of address space, hence the memory cap.
    IMAGE_MAX_BYTES: int = Field(default=10_000_000, le=50_000_000)
    OCR_TIMEOUT_SECONDS: float = 60
    OCR_MEMORY_BYTES: int = 3_000_000_000
    OCR_THREADS: int = Field(default=4, ge=1, le=32)
    # Lines read with less confidence are left out of the text and painted over in the preview.
    OCR_MIN_SCORE: float = Field(default=0.5, ge=0, le=1)

    # Voice (app/media/). Recordings are decoded in a limited child process and never stored.
    AUDIO_MAX_BYTES: int = Field(default=10_000_000, le=50_000_000)
    AUDIO_MAX_SECONDS: int = Field(default=120, ge=5, le=600)
    # faster-whisper model: tiny, base, small, medium, large-v3, distil-large-v3, or a local
    # folder. Downloaded once on first use into STT_MODEL_DIR (empty: the Hugging Face cache).
    STT_MODEL: str = "small"
    STT_MODEL_DIR: str = ""
    # "en" keeps transcripts in the language the Privacy Gateway's name detector reads; empty
    # lets Whisper detect it.
    STT_LANGUAGE: str = "en"
    STT_THREADS: int = Field(default=4, ge=1, le=32)
    # 1 is greedy decoding: much faster on a CPU, slightly less accurate than 5.
    STT_BEAM_SIZE: int = Field(default=1, ge=1, le=10)
    # Piper voice model (.onnx, with its .onnx.json next to it). Empty turns spoken answers off.
    PIPER_VOICE: str = ""
    # Most characters spoken per request; the app sends one sentence at a time.
    TTS_MAX_CHARS: int = Field(default=600, ge=50, le=5000)
    CHECKPOINT_RETENTION_HOURS: int = 24

    # Links in emails point here.
    FRONTEND_URL: str = "http://localhost:5173"
    PASSWORD_RESET_TTL_MINUTES: int = 30
    INVITE_TTL_DAYS: int = 7
    # Leave SMTP_HOST empty in development: emails are then written to the server log instead.
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USERNAME: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_FROM: str = "DevLens <no-reply@localhost>"
    SMTP_STARTTLS: bool = True

    # Keys the stored hashes of chat participants' names (so names typed later are still
    # redacted). Its own secret: rotating JWT_SECRET doesn't affect it. Empty falls back to a key
    # derived from JWT_SECRET, as before it existed; hashes made that way keep matching after
    # it's set, as long as JWT_SECRET stays the same.
    NAME_HASH_KEY: str = ""

    # Connectors. Tokens are encrypted with this key; when empty it's derived from JWT_SECRET,
    # so rotating JWT_SECRET then means re-entering every connector's token.
    CONNECTOR_SECRET_KEY: str = ""
    # Debug run checkpoints are encrypted with this key; when empty it's derived from JWT_SECRET.
    # Changing it only means runs saved before the change can't be resumed.
    CHECKPOINT_SECRET_KEY: str = ""
    # Connectors with auto-sync on are synced this often.
    CONNECTOR_SYNC_MINUTES: int = Field(default=60, ge=15)
    # How far back the first Slack sync reads.
    SLACK_BACKFILL_DAYS: int = Field(default=30, ge=1, le=365)
    # Folders on this server that "Code folder" connectors may read, separated by commas.
    # Empty disables them: anyone who can create a connector could otherwise read any file here.
    CODE_ROOTS: str = ""
    # Code indexing limits: files per repository, and the largest file read.
    CODE_MAX_FILES: int = 3000
    CODE_MAX_FILE_BYTES: int = 200_000

    # "Connect with…" sign-in for connectors. Each provider's button appears once its app is set
    # up here (see README → Connect buttons). Pasting a token works either way.
    # Providers send people back to {OAUTH_REDIRECT_BASE}/api/v1/oauth/<provider>/callback; it
    # defaults to FRONTEND_URL. Slack only accepts https: SLACK_REDIRECT_BASE (e.g. a tunnel)
    # overrides the base for Slack alone, so the other providers can stay on http://localhost.
    OAUTH_REDIRECT_BASE: str = ""
    SLACK_REDIRECT_BASE: str = ""
    # A GitHub App: its URL name (github.com/apps/<slug>), id, OAuth client and private key file.
    GITHUB_APP_SLUG: str = ""
    GITHUB_APP_ID: str = ""
    GITHUB_APP_CLIENT_ID: str = ""
    GITHUB_APP_CLIENT_SECRET: str = ""
    GITHUB_APP_PRIVATE_KEY_PATH: str = ""
    SLACK_CLIENT_ID: str = ""
    SLACK_CLIENT_SECRET: str = ""
    # An Atlassian OAuth 2.0 (3LO) app with Jira read scopes.
    ATLASSIAN_CLIENT_ID: str = ""
    ATLASSIAN_CLIENT_SECRET: str = ""
    # A Google Cloud OAuth client (Web application) with the Drive API enabled.
    GOOGLE_CLIENT_ID: str = ""
    GOOGLE_CLIENT_SECRET: str = ""

    # Weekly digest: sent on this weekday (0 = Monday) from this hour, in this time zone.
    DIGEST_WEEKDAY: int = Field(default=0, ge=0, le=6)
    DIGEST_HOUR: int = Field(default=9, ge=0, le=23)
    DIGEST_TIMEZONE: str = "UTC"


settings = Settings()
