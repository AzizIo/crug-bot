import importlib

import pytest
from aiogram.fsm.storage.redis import RedisEventIsolation


@pytest.mark.asyncio
async def test_dispatcher_serializes_fsm_events_with_redis(monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "123456:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi")
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")

    module = importlib.reload(importlib.import_module("app.bot"))
    try:
        assert isinstance(module.dp.fsm.events_isolation, RedisEventIsolation)
    finally:
        await module.dp.fsm.close()
        await module.bot.session.close()
