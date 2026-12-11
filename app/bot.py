import os
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage, SimpleEventIsolation
from aiogram.fsm.storage.redis import RedisStorage
from dotenv import load_dotenv

from app.utils.premium_emoji import premium_emoji_middleware
from app.text_catalog import text_catalog_middleware

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN не настроен. Укажите токен бота в переменных окружения.")
REDIS_URL = os.getenv("REDIS_URL") or "redis://redis:6379/0"

try:
    storage = RedisStorage.from_url(REDIS_URL)
    event_isolation = storage.create_isolation()
except Exception:
    storage = MemoryStorage()
    event_isolation = SimpleEventIsolation()

bot = Bot(
    token=BOT_TOKEN,
    default=DefaultBotProperties(parse_mode=ParseMode.HTML),
)
# Localizable text is rewritten first; premium emoji formatting is applied afterwards.
bot.session.middleware.register(text_catalog_middleware)
bot.session.middleware.register(premium_emoji_middleware)
dp = Dispatcher(storage=storage, events_isolation=event_isolation)
