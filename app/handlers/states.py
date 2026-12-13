from aiogram.fsm.state import State, StatesGroup


class PublishCircle(StatesGroup):
    waiting_for_video = State()
    confirming = State()


class AdminCategory(StatesGroup):
    creating_name = State()
    creating_description = State()
    creating_emoji = State()
    editing_name = State()
    editing_description = State()
    editing_emoji = State()
    changing_order = State()


class AdminBulkAddCircles(StatesGroup):
    waiting_for_video = State()


class AdminCircleAuthor(StatesGroup):
    waiting_for_username = State()


class AdminCircleSearch(StatesGroup):
    waiting_for_id = State()


class AdminCampaign(StatesGroup):
    waiting_for_content = State()
    waiting_for_button_url = State()
    confirming = State()


class AdminAdvertisingTask(StatesGroup):
    waiting_for_code = State()
    waiting_for_title = State()
    waiting_for_description = State()
    waiting_for_channel = State()
    waiting_for_url = State()
    waiting_for_reward = State()


class AdminSponsor(StatesGroup):
    waiting_for_channel = State()


class AdminUserSearch(StatesGroup):
    waiting_for_query = State()


class AdminBalanceChange(StatesGroup):
    waiting_for_amount = State()
    waiting_for_reason = State()


class AdminStarPricing(StatesGroup):
    waiting_for_value = State()


class AdminCoinPackAmount(StatesGroup):
    waiting_for_value = State()


class CustomCoinPurchase(StatesGroup):
    waiting_for_amount = State()


class AdminCircleRejectReason(StatesGroup):
    waiting_for_reason = State()


class AdminCircleDeleteConfirmation(StatesGroup):
    waiting_for_confirmation = State()


class CreatorProfileEdit(StatesGroup):
    nickname = State()
    description = State()
    photo = State()


class CreatorBundle(StatesGroup):
    name = State()
    description = State()
    cover = State()
    circles = State()
    price = State()
    edit_name = State()
    edit_description = State()
    edit_cover = State()
    edit_price = State()


class ProfileFeed(StatesGroup):
    browsing = State()


class CreatorOnboarding(StatesGroup):
    photo = State()
    description = State()
    nickname = State()
    price = State()


class CreatorWithdrawalFlow(StatesGroup):
    amount = State()
    details = State()
