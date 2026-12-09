import asyncio

from app.bot import bot, dp
from app.handlers import (
    admin_router,
    author_bundles_router,
    categories_admin_router,
    feed_router,
    premium_router,
    profiles_router,
    publish_router,
    start_router,
)
from app.middleware import (
    BlockedUserMiddleware,
    PublishNavigationMiddleware,
    RequiredSponsorsMiddleware,
)


def setup_routers():
    dp.include_routers(
        start_router,
        feed_router,
        profiles_router,
        author_bundles_router,
        publish_router,
        premium_router,
        categories_admin_router,
        admin_router,
    )
    dp.message.outer_middleware(BlockedUserMiddleware())
    dp.callback_query.outer_middleware(BlockedUserMiddleware())
    dp.message.outer_middleware(PublishNavigationMiddleware())
    dp.callback_query.outer_middleware(PublishNavigationMiddleware())
    dp.message.outer_middleware(RequiredSponsorsMiddleware())
    dp.callback_query.outer_middleware(RequiredSponsorsMiddleware())


async def main():
    setup_routers()
    await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())


if __name__ == "__main__":
    asyncio.run(main())
