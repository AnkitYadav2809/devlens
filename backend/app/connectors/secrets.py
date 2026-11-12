"""Connector tokens are stored encrypted, so a database dump alone doesn't leak them."""
import base64
import hashlib
import json

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import settings


def _fernet() -> Fernet:
    material = settings.CONNECTOR_SECRET_KEY or f"devlens-connectors:{settings.JWT_SECRET}"
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(material.encode()).digest()))


def encrypt(values: dict) -> str:
    return _fernet().encrypt(json.dumps(values).encode()).decode()


def decrypt(token: str | None) -> dict:
    if not token:
        return {}
    try:
        return json.loads(_fernet().decrypt(token.encode()))
    except InvalidToken:
        # The key changed (CONNECTOR_SECRET_KEY or JWT_SECRET rotated): the token must be re-entered.
        raise ValueError("This connector's saved token can't be read any more. Enter it again.")
