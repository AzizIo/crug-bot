import re
from typing import Any

from aiogram import Bot
from aiogram.client.default import Default
from aiogram.client.session.middlewares.manager import NextRequestMiddlewareType
from aiogram.enums import ButtonStyle, ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import TelegramMethod
from aiogram.types import InlineKeyboardMarkup, ReplyKeyboardMarkup


# IDs are selected from public Telegram emoji-pack catalogs.
EMOJI_IDS = {
    "💎": "5309958691854754293",
    "🎬": "5368653135101310687",
    "🎵": "5891249688933305846",
    "🎶": "5915480455603295660",
    "📁": "5875206779196935950",
    "📈": "5350305691942788490",
    "❓": "5377316857231450742",
    "📝": "5373251851074415873",
    "💻": "5350554349074391003",
    "✅": "5920052658743283381",
    "✔️": "5206607081334906820",
    "🔥": "5312241539987020022",
    "⚡️": "5843553939672274145",
    "🎉": "5310228579009699834",
    "🏆": "5312315739842026755",
    "👑": "5357107601584693888",
    "📣": "5309984423003823246",
    "💬": "5417915203100613993",
    "🔎": "5309965701241379366",
    "📆": "5433614043006903194",
    "⭐": "5874948844935974490",
    "⭐️": "5874948844935974490",
    "🤖": "5309832892262654231",
    "💡": "5312536423851630001",
    "👀": "5357121491508928442",
    "👁": "5373076646473520062",
    "🏁": "5408906741125490282",
    "📱": "5409357944619802453",
    "⬇️": "5406745015365943482",
    "🔗": "5271604874419647061",
    "⚙️": "5341715473882955310",
    "🗑": "5445267414562389170",
    "⛔": "5260293700088511294",
    "❌": "5258226313285607065",
    "⚠️": "5258474669769497337",
    "🔔": "5458603043203327669",
    "🔄": "5375338737028841420",
    "🛡": "5251203410396458957",
    "⏸": "5359543311897998264",
    "▶️": "5264919878082509254",
    "⌛": "5386367538735104399",
    "📊": "5231200819986047254",
    "🚫": "5240241223632954241",
    "📌": "5397782960512444700",
    "🌐": "5447410659077661506",
    "ℹ️": "5334544901428229844",
    "✨": "5325547803936572038",
    "🔒": "5296369303661067030",
    "🔓": "5258514780469075716",
    "🆕": "5382357040008021292",
    "🚨": "5395695537687123235",
    "⬅️": "5877536313623711363",
    "◀️": "5877629862306385808",
    "➡️": "5416117059207572332",
    "🚀": "5445284980978621387",
    "🎁": "5199749070830197566",
    "⏳": "5451732530048802485",
    "🖼": "5375074927252621134",
    "📹": "5375309569905938163",
    "🤝": "5357080225463149588",
    "👋": "5472055112702629499",
    "😎": "5373141891321699086",
    "📤": "5433614747381538714",
    "📥": "5433811242135331842",
    "💯": "5188208446461188962",
    "❤️": "5994453058656931434",
    "👎": "5121063440311386962",
    "💰": "5350452584119279096",
    "🏠": "5807868868886009920",
    "👤": "5258362837411045098",
    "👥": "5258513401784573443",
}

_EMOJI_PATTERN = re.compile(
    "|".join(re.escape(symbol) for symbol in sorted(EMOJI_IDS, key=len, reverse=True))
)
_BUTTON_TEXT = {
    "⭐": " звёзд",
    "⭐️": " звёзд",
    "❤️": " лайков",
    "👎": " оценок",
}
_BUTTON_FALLBACK_TEXT = {
    "◀️": "Назад",
    "⬅️": "Назад",
    "➡️": "Далее",
    "▶️": "Далее",
}


def premiumize_text(text: str) -> str:
    return _EMOJI_PATTERN.sub(
        lambda match: (
            f'<tg-emoji emoji-id="{EMOJI_IDS[match.group()]}">'
            f"{match.group()}</tg-emoji>"
        ),
        text,
    )


def _plain_emoji_text(text: str) -> str:
    return _EMOJI_PATTERN.sub(
        lambda match: _BUTTON_TEXT.get(match.group(), ""), text
    ).strip()


def _buttons(markup: Any) -> list[Any]:
    if isinstance(markup, InlineKeyboardMarkup):
        return [button for row in markup.inline_keyboard for button in row]
    if isinstance(markup, ReplyKeyboardMarkup):
        return [button for row in markup.keyboard for button in row]
    return []


def _infer_button_style(button: Any) -> ButtonStyle | None:
    if getattr(button, "style", None) is not None:
        return None

    label = (getattr(button, "text", "") or "").casefold()
    callback = (getattr(button, "callback_data", None) or "").casefold()

    danger_labels = (
        "удалить", "удалени", "отклонить", "отмена", "отменить", "отключить",
        "отключение", "выключ", "заблокировать", "блокиров", "списать",
        "отозвать", "запретить", "убрать", "возврат",
    )
    success_labels = (
        "одобрить", "подтвердить", "купить", "пополнить", "заработать",
        "получить", "начислить", "оплатить", "опубликовать", "создать",
        "добавить", "сохранить", "отправить", "включить", "вывести",
        "выплата выполнена",
    )
    primary_labels = (
        "меню", "назад", "в профиль", "к профилю", "в панель", "к очереди",
        "к списку", "следующий", "следующая", "предыдущий", "предыдущие",
        "смотреть", "открыть", "профиль", "баланс", "пригласить", "настройки",
        "история", "аналитика", "статистика", "управление", "очередь",
        "анкеты", "кружки", "в раздел", "поделиться", "обновить", "страница",
        "магазин", "категории", "список", "проверить", "показать", "найти",
    )

    if any(word in label for word in danger_labels):
        return ButtonStyle.DANGER
    if any(word in label for word in success_labels):
        return ButtonStyle.SUCCESS

    danger_actions = (
        "delete", "remove", "block", "ban", "reject", "decline",
        "cancel", "disable", "deactivate", "complain", "refund",
    )
    success_actions = (
        "approve", "confirm", "purchase", "buy", "pay", "publish",
        "send", "save", "create", "add", "activate", "claim", "earn",
        "enable", "paid",
    )
    primary_actions = (
        "menu", "back", "feed", "profile", "referral", "balance",
        "settings", "page", "list", "queue", "stats", "preview",
        "history", "coins", "premium", "category", "group", "audit",
    )

    if any(action in callback for action in danger_actions):
        return ButtonStyle.DANGER
    if any(action in callback for action in success_actions):
        return ButtonStyle.SUCCESS
    if any(word in label for word in primary_labels):
        return ButtonStyle.PRIMARY
    if any(action in callback for action in primary_actions):
        return ButtonStyle.PRIMARY
    return None


def _apply_semantic_button_styles(markup: Any) -> bool:
    changed = False
    for button in _buttons(markup):
        style = _infer_button_style(button)
        if style is not None:
            button.style = style
            changed = True
    return changed


def premiumize_markup(markup: Any) -> tuple[Any, bool]:
    if not isinstance(markup, (InlineKeyboardMarkup, ReplyKeyboardMarkup)):
        return markup, False

    updated = markup.model_copy(deep=True)
    changed = _apply_semantic_button_styles(updated)
    for button in _buttons(updated):
        text = button.text
        first = _EMOJI_PATTERN.search(text)
        if first and not button.icon_custom_emoji_id:
            button.icon_custom_emoji_id = EMOJI_IDS[first.group()]
            changed = True
        if first:
            strip_first = not button.icon_custom_emoji_id or (
                button.icon_custom_emoji_id == EMOJI_IDS[first.group()]
            )

            def replace(match: re.Match[str]) -> str:
                if strip_first and match.span() == first.span():
                    return ""
                return _BUTTON_TEXT.get(match.group(), "")

            cleaned_text = _EMOJI_PATTERN.sub(replace, text)
            if cleaned_text != text:
                button.text = (
                    cleaned_text.strip()
                    or _BUTTON_FALLBACK_TEXT.get(first.group(), text)
                )
                changed = True
    return updated, changed


def plain_markup(markup: Any) -> Any:
    if not isinstance(markup, (InlineKeyboardMarkup, ReplyKeyboardMarkup)):
        return markup
    updated = markup.model_copy(deep=True)
    for button in _buttons(updated):
        button.icon_custom_emoji_id = None
    _apply_semantic_button_styles(updated)
    return updated


async def premium_emoji_middleware(
    make_request: NextRequestMiddlewareType[Any],
    bot: Bot,
    method: TelegramMethod[Any],
) -> Any:
    original_texts: dict[str, str] = {}
    transformed = False
    parse_mode = getattr(method, "parse_mode", None)
    if isinstance(parse_mode, Default):
        parse_mode = bot.default[parse_mode.name]

    text_fields = ("text", "caption")
    if parse_mode == ParseMode.HTML:
        for field in text_fields:
            value = getattr(method, field, None)
            if isinstance(value, str):
                converted = premiumize_text(value)
                if converted != value:
                    original_texts[field] = value
                    setattr(method, field, converted)
                    transformed = True
    elif "text" in type(method).model_fields:
        value = getattr(method, "text", None)
        if isinstance(value, str):
            cleaned = _plain_emoji_text(value)
            if cleaned != value:
                original_texts["text"] = value
                setattr(method, "text", cleaned)
                transformed = True

    original_markup = getattr(method, "reply_markup", None)
    markup, markup_changed = premiumize_markup(original_markup)
    if markup_changed:
        method.reply_markup = markup
        transformed = True

    try:
        return await make_request(bot, method)
    except TelegramBadRequest as exc:
        message = exc.message.lower()
        if not transformed or not any(token in message for token in ("emoji", "entity")):
            raise

        for field, value in original_texts.items():
            setattr(method, field, value)
        if markup_changed:
            method.reply_markup = plain_markup(original_markup)
        return await make_request(bot, method)
