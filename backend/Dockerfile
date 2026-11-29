# DevLens backend: one image for the API (uvicorn) and the background worker (arq).
# Works on x86_64 and arm64 (e.g. Oracle Cloud's free Ampere VMs).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# libgl1/libglib2.0-0: OpenCV (OCR). libgomp1: ONNX Runtime and CTranslate2 (OCR, speech).
# git: the code-folder connector reads git history. curl: health checks and the voice download.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 libgomp1 git curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Dependencies first, so code changes don't reinstall them. The lock includes spaCy's
# en_core_web_lg model (Presidio's name detector).
COPY requirements.lock.txt requirements-observability.txt ./
RUN pip install -r requirements.lock.txt -r requirements-observability.txt

# A Piper voice for spoken answers (~60 MB). Override PIPER_VOICE_PATH to choose another from
# https://huggingface.co/rhasspy/piper-voices, or set PIPER_VOICE= at runtime to turn speech off.
ARG PIPER_VOICE_PATH=en/en_US/lessac/medium/en_US-lessac-medium
RUN mkdir -p /opt/piper \
    && name="$(basename "$PIPER_VOICE_PATH")" \
    && curl -fsSL -o "/opt/piper/$name.onnx" "https://huggingface.co/rhasspy/piper-voices/resolve/main/$PIPER_VOICE_PATH.onnx" \
    && curl -fsSL -o "/opt/piper/$name.onnx.json" "https://huggingface.co/rhasspy/piper-voices/resolve/main/$PIPER_VOICE_PATH.onnx.json" \
    && ln -s "/opt/piper/$name.onnx" /opt/piper/voice.onnx \
    && ln -s "/opt/piper/$name.onnx.json" /opt/piper/voice.onnx.json

# Run as an unprivileged user. The Whisper model downloads into HF_HOME on first use
# (mount a volume there so it's kept across restarts).
RUN useradd --create-home --uid 10001 app
ENV HF_HOME=/home/app/.cache/huggingface \
    PIPER_VOICE=/opt/piper/voice.onnx
COPY --chown=app:app alembic.ini ./
COPY --chown=app:app alembic ./alembic
COPY --chown=app:app app ./app
USER app

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=90s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/health || exit 1

# One process: running debug analyses and the LangGraph checkpointer live in it. The proxy in
# front (Caddy) is trusted for the client address and scheme.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips=*"]
