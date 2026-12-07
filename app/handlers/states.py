from aiogram.fsm.state import State, StatesGroup


class PublishCircle(StatesGroup):
    waiting_for_video = State()


class AdminBulkAddCircles(StatesGroup):
    waiting_for_video = State()


class AdminCampaign(StatesGroup):
    waiting_for_content = State()
    waiting_for_button_url = State()
    confirming = State()


class AdminSponsor(StatesGroup):
    waiting_for_channel = State()
