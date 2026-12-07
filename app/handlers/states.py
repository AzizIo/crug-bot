from aiogram.fsm.state import State, StatesGroup


class PublishCircle(StatesGroup):
    waiting_for_video = State()
