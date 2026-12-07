# Premium Telegram Video Circles Bot

## Features
- Watch, publish, and rate video circles
- Favorites and recommendations
- Internal currency and Premium subscription
- Author rewards and statistics
- Admin panel, pre-publication moderation, and complaint review

## Stack
- Python 3.12+, aiogram 3, PostgreSQL, SQLAlchemy 2, Alembic, Redis, Docker

## Быстрый запуск
1. Создайте на сервере `.env` на основе `.env.example`: `cp .env.example .env`.
2. Заполните `BOT_TOKEN`, `ADMIN_IDS` и `POSTGRES_PASSWORD`. Установите такой же пароль
   в `DATABASE_URL` (URL-кодируйте спецсимволы в пароле).
3. Запустите: `docker compose up -d --build`.
4. Миграции применяются автоматически перед запуском бота.

Файл `.env` намеренно исключён из Git и Docker-образа. Секреты нужно задать отдельно
на сервере; если `.env` уже размещён на сервере, сохраните его перед обновлением.
PostgreSQL и Redis доступны только внутри Docker-сети, без открытых host-портов.

### Обновление установленного проекта
Из каталога клона выполните `git pull && docker compose up -d --build`.

## Основные команды
- `/start` — регистрация и главное меню
- `/admin` — панель администратора (Telegram ID из `ADMIN_IDS`)

### Модерация и жалобы
Новые кружки попадают в закрытую очередь `🎬 Модерация` и не видны в ленте,
пока администратор не откроет видео и не одобрит публикацию. В карточке кружка
читатель может отправить жалобу с указанием причины. Администратор рассматривает
жалобы в отдельной очереди, после чего оставляет кружок в ленте или удаляет его.
При публикации отправляется только видеокружок: описание и выбор категории не требуются.

## Кнопки и эмодзи
Основные разделы (`Смотреть кружки`, `Профиль`, `Premium`, `Избранное`,
`Публикация`, `Бонус`) доступны в постоянной нижней клавиатуре Telegram.
Популярное и приглашения открываются отдельными сообщениями с inline-кнопками.
Стили `primary` (синий), `success` (зелёный) и `danger` (красный) применяются
только к действиям, где цвет помогает отличить навигацию, подтверждение и отказ.

## Запуск
Сервисы PostgreSQL и Redis запускаются через Docker Compose:
`docker compose up -d --build`

## Project Structure
- `app/models/` — SQLAlchemy models
- `app/handlers/` — Telegram handlers
- `app/services/` — Business logic
- `app/utils/` — Utilities
- `app/schemas/` — Pydantic schemas
- `app/admin/` — Admin panel logic
- `migrations/` — Alembic migrations
- `tests/` — Tests

## License
Proprietary
