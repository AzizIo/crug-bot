from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.transaction import Transaction
from app.models.user import User
from app.models.videocircle import VideoCircle
from app.services.economy import change_balance, lock_user_balances
from app.services.users import configured_reward, reward_referrer_for_first_publication


async def lock_author_for_moderation(
    session: AsyncSession,
    author_id: int,
) -> User | None:
    """Lock an author and their inviter in ascending ID order.

    Bundle purchases lock buyer and author rows in ascending order too. Taking
    both rows before locking a circle prevents a moderation/purchase race and
    avoids inverting the inviter/author lock order during referral rewards.
    """
    snapshot = await session.scalar(
        select(User)
        .where(User.id == author_id)
        .execution_options(populate_existing=True)
    )
    if snapshot is None:
        return None

    user_ids = [author_id]
    if snapshot.referrer_id is not None:
        user_ids.append(snapshot.referrer_id)
    locked_users = await lock_user_balances(session, user_ids)
    users_by_id = {user.id: user for user in locked_users}
    author = users_by_id.get(author_id)
    if author is None:
        return None
    if author.referrer_id != snapshot.referrer_id:
        raise RuntimeError("Referral relationship changed while locking moderation users")
    return author


async def award_circle_approval_rewards(
    session: AsyncSession,
    circle: VideoCircle,
    author: User | None,
) -> tuple[int, int | None, int]:
    """Apply one-time creator and first-publication referral rewards atomically.

    Returns the creator reward actually granted, the referrer's Telegram ID
    (only when a referral reward was newly granted), and that referral amount.
    """
    if author is None:
        return 0, None, 0

    # Serialize approvals for one author before inspecting the idempotency
    # transaction. Otherwise two admins can both observe no reward and the
    # second call may report a reward that change_balance did not credit.
    locked_author = await lock_author_for_moderation(session, author.id)
    if locked_author is None:
        return 0, None, 0

    creator_key = f"circle-approval-reward:{circle.id}"
    existing_creator_reward = await session.scalar(
        select(Transaction.id).where(Transaction.idempotency_key == creator_key)
    )
    creator_reward = 0
    if existing_creator_reward is None:
        creator_reward = 6
        await change_balance(
            session,
            locked_author,
            creator_reward,
            "circle_approval_reward",
            f"Награда за одобрение кружка #{circle.id}",
            idempotency_key=creator_key,
        )

    referrer_id = locked_author.referrer_id
    referral_rewarded = await reward_referrer_for_first_publication(
        session,
        locked_author.id,
    )
    if not referral_rewarded or referrer_id is None:
        return creator_reward, None, 0

    inviter_telegram_id = await session.scalar(
        select(User.telegram_id).where(User.id == referrer_id)
    )
    referral_reward = configured_reward("REFERRAL_BONUS_CC", 3)
    return creator_reward, inviter_telegram_id, referral_reward
