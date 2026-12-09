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
    withdrawals_router,
)
from app.middleware import (
    ActivityTrackingMiddleware,
    BlockedUserMiddleware,
    MonetizationDisabledMiddleware,
    PublishNavigationMiddleware,
    RequiredSponsorsMiddleware,
)
from app.services.reactivation import run_reactivation_scheduler


def setup_routers():
    dp.include_routers(
        start_router,
        feed_router,
        profiles_router,
        author_bundles_router,
        publish_router,
        premium_router,
        categories_admin_router,
        withdrawals_router,
        admin_router,
    )
    dp.message.outer_middleware(BlockedUserMiddleware())
    dp.callback_query.outer_middleware(BlockedUserMiddleware())
    dp.message.outer_middleware(ActivityTrackingMiddleware())
    dp.callback_query.outer_middleware(ActivityTrackingMiddleware())
    dp.message.outer_middleware(PublishNavigationMiddleware())
    dp.callback_query.outer_middleware(PublishNavigationMiddleware())
    dp.message.outer_middleware(RequiredSponsorsMiddleware())
    dp.callback_query.outer_middleware(RequiredSponsorsMiddleware())
    for feature_router in (profiles_router, author_bundles_router, premium_router):
        feature_router.message.outer_middleware(MonetizationDisabledMiddleware())
        feature_router.callback_query.outer_middleware(MonetizationDisabledMiddleware())


async def main():
    setup_routers()
    reactivation_task = asyncio.create_task(
        run_reactivation_scheduler(bot),
        name="circle-nova-reactivation",
    )
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        reactivation_task.cancel()
        try:
            await reactivation_task
        except asyncio.CancelledError:
            pass


if __name__ == "__main__":
    asyncio.run(main())
