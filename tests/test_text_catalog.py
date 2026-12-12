import json

from aiogram.methods import SendMessage
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app import text_catalog


def test_text_catalog_json_is_valid_complete_and_has_unique_originals():
    payload = json.loads(text_catalog.CATALOG_PATH.read_text(encoding="utf-8"))

    assert isinstance(payload.get("_instructions"), list)
    entries = payload.get("texts")
    assert isinstance(entries, list)
    assert len(entries) >= 1000

    originals = []
    for entry in entries:
        assert isinstance(entry.get("original"), str)
        assert entry["original"]
        assert isinstance(entry.get("text"), str)
        assert isinstance(entry.get("used_in"), list)
        assert entry["used_in"]
        originals.append(entry["original"])

    assert len(originals) == len(set(originals))
    assert text_catalog._REPLACEMENT_PATTERN is not None
    assert len(text_catalog._REPLACEMENTS) >= 1000
    assert all(len(entry["text"]) <= 4096 for entry in entries)

    covered_files = {
        location.rsplit(":", 1)[0]
        for entry in entries
        for location in entry["used_in"]
    }
    required_runtime_files = {
        "app/handlers/admin.py",
        "app/handlers/admin_preview.py",
        "app/handlers/bundles.py",
        "app/handlers/categories_admin.py",
        "app/handlers/feed.py",
        "app/handlers/premium.py",
        "app/handlers/profiles.py",
        "app/handlers/publish.py",
        "app/handlers/start.py",
        "app/handlers/withdrawals.py",
        "app/middleware.py",
        "app/services/admin_notifications.py",
        "app/services/content_categories.py",
        "app/services/content_notifications.py",
        "app/services/bundles.py",
        "app/services/economy.py",
        "app/services/marketplace.py",
        "app/services/reactivation.py",
        "app/services/retention.py",
        "app/services/sponsors.py",
        "app/services/star_pricing.py",
        "app/services/users.py",
        "app/services/withdrawals.py",
        "app/utils/premium_emoji.py",
        "app/utils/ui.py",
    }
    assert required_runtime_files <= covered_files


def test_catalog_no_longer_promises_disabled_creator_earnings():
    payload = json.loads(text_catalog.CATALOG_PATH.read_text(encoding="utf-8"))
    originals = {entry["original"] for entry in payload["texts"]}

    obsolete_claims = {
        "💡 За одобренный кружок начисляется ",
        "уникальный просмотр приносит 1 CC на основной баланс.",
        "<b>Станьте автором OnlyКружки и зарабатывайте на своих кружках</b>\n\n",
        "<b>Как работает доход:</b>\n",
        "• За каждый уникальный просмотр вашего кружка — <b>1 CC</b> ",
        "Доход с продажи набора #",
        "Доход от открытия контакта #",
        "Доход зачисляется в отдельную валюту VC для вывода и не попадает в баланс CC.\n",
        "📈 Всего начислено: <b>",
        "💸 Доступно к выводу: <b>",
        "</b> VC",
        " VC</b> на вывод.\n",
        "ваша доля поступит в CC.\n\n",
        "<b>Вывод заработка:</b> подайте заявку в профиле. Доступны Telegram Stars ⭐ ",
        "VC предназначены для вывода, а CC остаются внутренней валютой бота.\n\n",
        "💸 Вывести VC",
        "Награда за уникальный просмотр кружка #",
        "• За каждый одобренный и опубликованный кружок — ",
        "на основной баланс, которым можно пользоваться внутри бота.\n",
        "• С продажи полной коллекции вы получаете ",
        "%</b> цены в VC для вывода. ",
        "Новые одобренные кружки автоматически добавляются в коллекцию.\n",
        "• Можно дополнительно включить платное открытие Telegram username — ",
        "<b>Как начать:</b> заполните профиль, установите справедливую цену на наборы ",
        "и отправьте его на модерацию, а затем регулярно загружайте новые кружки. ",
        "Чем больше интересного контента, ",
        "тем больше возможностей получить просмотры и продажи.\n\n",
        "и TON 💎. Администратор проверит заявку и проведёт выплату вручную. ",
        "<b>Правила:</b> ссылки, контент с несовершеннолетними, насилие, незаконный ",
        "контент и любые материалы, нарушающие правила платформы, запрещены. ",
        "Публикации и анкеты проходят модерацию.\n\n",
        "<b>Важно:</b> создавать анкету автора и публиковать взрослый контент ",
        "можно только с 18 лет. Отправляя анкету, вы подтверждаете свой возраст ",
        "и согласие с правилами.\n\n",
        "Нажмите кнопку ниже, чтобы начать настройку профиля. ",
        "Все данные анкеты будут отправлены на модерацию одним сообщением.",
    }
    assert originals.isdisjoint(obsolete_claims)
    assert (
        "Продажи доступны покупателям, но выплаты авторам за наборы сейчас отключены. "
        "Списанные CC не зачисляются на ваш баланс.\n"
    ) in originals


    current_creator_copy = {
        "Создай анкету, публикуй кружки и собери их в коллекцию. Цена набора — на твой выбор.\n",
        "После одобрения кружок появится в ленте.\n\n",
        "💼 За каждый одобренный кружок начисляется разовый бонус 6 CC. Начисления за просмотры и выплаты авторам за продажи отключены.\n",
        "Старый баланс VC сохраняется. Выплаты авторам временно отключены.\n\n",
        "Доступно только с 18 лет. Материалы с несовершеннолетними, незаконный контент и насилие запрещены. Публикации проходят модерацию.",
    }
    assert current_creator_copy <= originals


def test_short_words_are_replaced_only_as_whole_words(monkeypatch):
    replacements = {
        "Да": "Конечно",
        "Нет доступа": "⛔ Доступ закрыт",
    }
    monkeypatch.setattr(text_catalog, "_REPLACEMENTS", replacements)
    monkeypatch.setattr(
        text_catalog,
        "_REPLACEMENT_PATTERN",
        text_catalog._build_pattern(replacements),
    )

    assert text_catalog.render_text("Да, продолжить?") == "Конечно, продолжить?"
    assert text_catalog.render_text("Далее ➡️") == "Далее ➡️"
    assert text_catalog.render_text("Нет доступа к разделу") == "⛔ Доступ закрыт к разделу"


def test_catalog_translates_message_and_inline_keyboard(monkeypatch):
    replacements = {
        "Открыть профиль": "Мой профиль",
        "Сначала откройте /start": "Нажмите /start",
    }
    monkeypatch.setattr(text_catalog, "_REPLACEMENTS", replacements)
    monkeypatch.setattr(
        text_catalog,
        "_REPLACEMENT_PATTERN",
        text_catalog._build_pattern(replacements),
    )
    monkeypatch.setattr(
        text_catalog,
        "_CATALOG_SIGNATURE",
        text_catalog._file_signature(),
    )

    method = SendMessage(
        chat_id=123,
        text="Сначала откройте /start, чтобы продолжить.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(
                text="Открыть профиль",
                callback_data="profile",
            )
        ]]),
    )

    assert text_catalog.apply_text_catalog(method) is True
    assert method.text == "Нажмите /start, чтобы продолжить."
    assert method.reply_markup.inline_keyboard[0][0].text == "Мой профиль"
    assert method.reply_markup.inline_keyboard[0][0].callback_data == "profile"


def test_catalog_reloads_after_file_edit(tmp_path, monkeypatch):
    path = tmp_path / "texts.json"
    path.write_text(
        json.dumps({"texts": [{"original": "Hello", "text": "Hi there"}]}),
        encoding="utf-8",
    )
    monkeypatch.setattr(text_catalog, "CATALOG_PATH", path)
    monkeypatch.setattr(text_catalog, "_CATALOG_SIGNATURE", None)

    first = SendMessage(chat_id=123, text="Hello")
    text_catalog.apply_text_catalog(first)
    assert first.text == "Hi there"

    path.write_text(
        json.dumps({"texts": [{"original": "Hello", "text": "Welcome"}]}),
        encoding="utf-8",
    )
    second = SendMessage(chat_id=123, text="Hello")
    text_catalog.apply_text_catalog(second)
    assert second.text == "Welcome"



def test_runtime_catalog_contains_truthful_creator_approval_bonus_copy():
    payload = json.loads(text_catalog.CATALOG_PATH.read_text(encoding="utf-8"))
    originals = {entry["original"] for entry in payload["texts"]}

    assert (
        "💡 За одобренный кружок начисляется разовый бонус 6 CC. "
        "Начисления за просмотры и выплаты авторам за продажи отключены. "
        "Покупки наборов и открытие контактов доступны; выручка остаётся проекту."
    ) in originals
    assert (
        "💼 За каждый одобренный кружок начисляется разовый бонус 6 CC. "
        "Начисления за просмотры и выплаты авторам за продажи отключены.\n"
    ) in originals



def test_catalog_emoji_aliases_are_rendered_as_telegram_custom_emoji():
    import re

    from app.utils.premium_emoji import EMOJI_IDS, premiumize_text

    rendered = premiumize_text("📦 Коллекция · 💸 Выплата · ⚠️ Важно · 📝️ Название")
    ids = re.findall(r'<tg-emoji emoji-id="(\d+)">', rendered)
    assert ids == [
        EMOJI_IDS["📁"],
        EMOJI_IDS["💰"],
        EMOJI_IDS["⚠️"],
        EMOJI_IDS["📝"],
    ]
