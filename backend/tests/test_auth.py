from datetime import datetime, timedelta, timezone

import jwt
import pytest

from app.auth import security
from app.core.config import settings


def test_password_round_trip():
    h = security.hash_password("correct horse battery")
    assert security.verify_password("correct horse battery", h)
    assert not security.verify_password("wrong password!!", h)


def test_unknown_user_never_verifies():
    assert not security.verify_password("devlens-dummy-password", None)


def test_token_round_trip():
    assert security.decode_access_token(security.create_access_token("u1"))[0] == "u1"


def _token(**overrides):
    now = datetime.now(timezone.utc)
    claims = {"sub": "u1", "type": "access", "iat": now, "exp": now + timedelta(minutes=5), **overrides}
    return jwt.encode(claims, settings.JWT_SECRET, algorithm="HS256")


def test_rejects_expired_wrong_type_and_tampered_tokens():
    assert security.decode_access_token(_token(exp=datetime.now(timezone.utc) - timedelta(seconds=1))) is None
    assert security.decode_access_token(_token(type="refresh")) is None
    assert security.decode_access_token(_token()[:-2] + "xx") is None
    forged = jwt.encode({"sub": "u1", "type": "access", "iat": 0, "exp": 9999999999}, "other-key" * 5, algorithm="HS256")
    assert security.decode_access_token(forged) is None


def test_link_tokens_are_random_and_stored_hashed():
    token, token_hash = security.new_link_token()
    assert token not in token_hash
    assert security.hash_link_token(token) == token_hash
    assert security.new_link_token()[0] != token


async def test_closed_registration_only_admits_invited_addresses(monkeypatch):
    from fastapi import HTTPException

    from app.api.v1 import auth as auth_api

    monkeypatch.setattr(auth_api.settings, "ALLOW_REGISTRATION", False)

    async def no_limit(*a, **k):
        return None

    async def invited(email):
        return email == "invited@example.com"

    monkeypatch.setattr(auth_api, "check_rate_limit", no_limit)
    monkeypatch.setattr(auth_api, "_has_open_invite", invited)
    with pytest.raises(HTTPException) as exc:
        await auth_api.register(auth_api.Credentials(email="stranger@example.com", password="x" * 12), None)
    assert exc.value.status_code == 403
    assert (await auth_api.auth_config()) == {"registration_open": False}
