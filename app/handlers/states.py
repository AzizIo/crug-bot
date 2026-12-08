from aiogram.fsm.state import State, StatesGroup


class PublishCircle(StatesGroup):
    waiting_for_video = State()


class PublishCustomPrice(StatesGroup):
    waiting_for_price = State()


class AdminBulkAddCircles(StatesGroup):
    waiting_for_video = State()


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


class AdminCircleRejectReason(StatesGroup):
    waiting_for_reason = State()


class AdminCircleDeleteConfirmation(StatesGroup):
    waiting_for_confirmation = State()


class CreatorProfileEdit(StatesGroup):
    nickname = State()
    description = State()
    photo = State()
    collection_price = State()


class ProfileFeed(StatesGroup):
    browsing = State()
