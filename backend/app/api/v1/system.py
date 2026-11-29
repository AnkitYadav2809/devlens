import logging
import time

import httpx
from fastapi import APIRouter, Depends
from redis.exceptions import RedisError

from app.auth.dependencies import CurrentUser, get_current_user
from app.core import jobs
from app.core.config import settings
from app.media import ocr, stt, tts

logger = logging.getLogger("devlens")

router = APIRouter(prefix="/system", tags=["system"])

# The model's details only change when .env does; ask Ollama once in a while.
MODEL_INFO_TTL_SECONDS = 300
_model_info: tuple[float, dict] | None = None


def is_remote_model(name: str) -> bool:
    """Ollama's cloud models ("gpt-oss:120b-cloud") run on Ollama's servers, not this machine."""
    return name.endswith("-cloud") or name.endswith(":cloud")


async def model_info() -> dict:
    global _model_info
    if _model_info and time.monotonic() - _model_info[0] < MODEL_INFO_TTL_SECONDS:
        return _model_info[1]
    info: dict = {"reachable": False, "context_length": None, "parameters": None}
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            res = await client.post(f"{settings.OLLAMA_BASE_URL}/api/show", json={"model": settings.OLLAMA_MODEL})
            res.raise_for_status()
            data = res.json()
        model = data.get("model_info") or {}
        info = {
            "reachable": True,
            "context_length": next((v for k, v in model.items() if k.endswith(".context_length")), None),
            "parameters": (data.get("details") or {}).get("parameter_size"),
        }
    except (httpx.HTTPError, ValueError):
        pass
    _model_info = (time.monotonic(), info)
    return info


@router.get("/status")
async def system_status(user: CurrentUser = Depends(get_current_user)) -> dict:
    try:
        worker = await jobs.worker_alive()
    except (RedisError, OSError):
        worker = False
    info = await model_info()
    return {
        "worker": worker,
        # Screenshots can be attached to questions only when the OCR engine is installed.
        "ocr": ocr.available(),
        # Voice input (speech to text) and spoken answers (text to speech).
        "stt": stt.available(),
        "tts": tts.available(),
        "model": {
            "name": settings.OLLAMA_MODEL,
            "remote": is_remote_model(settings.OLLAMA_MODEL),
            "num_ctx": settings.OLLAMA_NUM_CTX,
            **info,
        },
    }
