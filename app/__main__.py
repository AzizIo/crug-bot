import asyncio
import logging

from app.db import AsyncSessionLocal
from app.bot import bot, dp
from app.handlers import (
    admin_router,
    author_bundles_router,
    categories_admin_router,
    coin_checks_router,
    creator_finance_router,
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
    PublishNavigationMiddleware,
    RequiredSponsorsMiddleware,
)
from app.services.creator_revenue import run_creator_stars_payout_scheduler
from app.services.economy import expire_due_coin_check_credits
from app.services.reactivation import run_reactivation_scheduler
from app.services.content_notifications import run_content_notification_scheduler
from app.services.sponsor_notifications import run_sponsor_notification_scheduler
from app.services.advertising_task_notifications import run_advertising_task_notification_scheduler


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
        creator_finance_router,
        coin_checks_router,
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


logger = logging.getLogger(__name__)


async def run_coin_check_expiration_scheduler():
    """Expire promotional check credits once per minute; balance operations also enforce expiry."""
    while True:
        try:
            async with AsyncSessionLocal() as session:
                expired = await expire_due_coin_check_credits(session)
                await session.commit()
                if expired:
                    logger.info("Expired %s unused promotional Circle Coin", expired)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Coin-check expiration scheduler failed")
        await asyncio.sleep(60)


async def main():
    setup_routers()
    reactivation_task = asyncio.create_task(
        run_reactivation_scheduler(bot),
        name="circle-nova-reactivation",
    )
    content_notification_task = asyncio.create_task(
        run_content_notification_scheduler(bot),
        name="circle-nova-content-notifications",
    )
    sponsor_notification_task = asyncio.create_task(
        run_sponsor_notification_scheduler(bot),
        name="krugio-sponsor-notifications",
    )
    advertising_task_notification_task = asyncio.create_task(
        run_advertising_task_notification_scheduler(bot),
        name="krugio-advertising-task-notifications",
    )
    creator_payout_task = asyncio.create_task(
        run_creator_stars_payout_scheduler(),
        name="krugio-creator-stars-payouts",
    )
    coin_expiration_task = asyncio.create_task(
        run_coin_check_expiration_scheduler(),
        name="circle-nova-coin-check-expiration",
    )
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        reactivation_task.cancel()
        content_notification_task.cancel()
        sponsor_notification_task.cancel()
        advertising_task_notification_task.cancel()
        creator_payout_task.cancel()
        coin_expiration_task.cancel()
        try:
            await reactivation_task
        except asyncio.CancelledError:
            pass
        try:
            await content_notification_task
        except asyncio.CancelledError:
            pass
        try:
            await sponsor_notification_task
        except asyncio.CancelledError:
            pass
        try:
            await advertising_task_notification_task
        except asyncio.CancelledError:
            pass
        try:
            await creator_payout_task
        except asyncio.CancelledError:
            pass
        try:
            await coin_expiration_task
        except asyncio.CancelledError:
            pass


if __name__ == "__main__":
    asyncio.run(main())
