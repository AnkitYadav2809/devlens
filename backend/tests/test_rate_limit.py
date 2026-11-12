import fakeredis
import pytest
from fastapi import HTTPException
from redis.exceptions import ConnectionError

from app.core import rate_limit


@pytest.fixture
def redis(monkeypatch):
    client = fakeredis.FakeAsyncRedis()
    monkeypatch.setattr(rate_limit, "get_redis", lambda: client)
    return client


async def test_allows_up_to_limit_then_blocks(redis):
    for _ in range(3):
        await rate_limit.check_rate_limit("k", limit=3)
    with pytest.raises(HTTPException) as exc:
        await rate_limit.check_rate_limit("k", limit=3)
    assert exc.value.status_code == 429


async def test_keys_are_independent(redis):
    await rate_limit.check_rate_limit("a", limit=1)
    await rate_limit.check_rate_limit("b", limit=1)


async def test_fails_closed_when_redis_is_down(monkeypatch):
    class Down:
        async def eval(self, *args):
            raise ConnectionError("down")
    monkeypatch.setattr(rate_limit, "get_redis", lambda: Down())
    with pytest.raises(HTTPException) as exc:
        await rate_limit.check_rate_limit("k", limit=1)
    assert exc.value.status_code == 503
