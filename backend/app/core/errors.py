import logging
import uuid

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

logger = logging.getLogger("devlens")


def register_error_handlers(app: FastAPI) -> None:
    """Return generic errors so DB/model failures never echo user input."""

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError):
        # Report only field locations, never the submitted values.
        fields = [".".join(str(p) for p in e["loc"]) for e in exc.errors()]
        return JSONResponse(
            status_code=422,
            content={"detail": "Invalid request", "fields": fields},
        )

    @app.exception_handler(Exception)
    async def unhandled_error(_: Request, exc: Exception):
        error_id = uuid.uuid4().hex
        # Log the exception type only; messages may contain sensitive input.
        logger.error("Unhandled error %s: %s", error_id, type(exc).__name__)
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal error", "error_id": error_id},
        )
