import asyncio

from app.bot import bot, dp
from app.handlers import admin_router, feed_router, premium_router, publish_router, start_router
from app.middleware import BlockedUserMiddleware


def setup_routers():
    dp.include_routers(start_router, feed_router, publish_router, premium_router, admin_router)
    dp.message.middleware(BlockedUserMiddleware())
    dp.callback_query.middleware(BlockedUserMiddleware())


async def main():
    setup_routers()
    await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())


if __name__ == "__main__":
    asyncio.run(main())
