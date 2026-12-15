#!/usr/bin/env python3
"""Safely activate TgSuperstars payouts after the partner account is funded.

This script performs read-only GET /me and GET /products checks first. It never
creates a paid order. Only after the key, account and minimum-order balance
have been verified does it update the local .env and recreate the bot service.
"""
from __future__ import annotations

import getpass
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import (
    HTTPRedirectHandler,
    Request,
    build_opener,
    HTTPSHandler,
)

API_BASE_URL = "https://pay.tgsuperstars.com/api/partner/v1"
DEFAULT_MIN_STARS = 200
MAX_STARS_PER_ORDER = 50_000


class ActivationError(RuntimeError):
    """A safe, user-displayable activation failure."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def minimum_payout_stars(env_text: str) -> int:
    """Read the deployment minimum while enforcing the product's 200-Star floor."""
    configured = DEFAULT_MIN_STARS
    for line in env_text.splitlines():
        match = re.match(r"^\s*(?:export\s+)?CREATOR_PAYOUT_MIN_STARS\s*=\s*(.*?)\s*$", line)
        if match:
            raw = match.group(1).strip().strip("\"'")
            try:
                configured = int(raw)
            except ValueError as exc:
                raise ActivationError("CREATOR_PAYOUT_MIN_STARS в .env должен быть целым числом.") from exc
            break
    if not 1 <= configured <= MAX_STARS_PER_ORDER:
        raise ActivationError(
            f"CREATOR_PAYOUT_MIN_STARS должен быть от 1 до {MAX_STARS_PER_ORDER}."
        )
    return max(DEFAULT_MIN_STARS, configured)


def minimum_star_unit_price(products: dict) -> Decimal:
    """Read the current Stars unit price from TgSuperstars GET /products."""
    stars = products.get("stars")
    if not isinstance(stars, dict) or stars.get("unavailable") is True:
        raise ActivationError("TgSuperstars сейчас не возвращает доступную цену Stars.")
    raw = stars.get("price_per_star")
    if raw is not None:
        divisor = Decimal("1")
    else:
        raw = stars.get("price_per_1000")
        divisor = Decimal("1000")
    try:
        price = Decimal(str(raw)) / divisor
    except (InvalidOperation, TypeError, ValueError, ZeroDivisionError) as exc:
        raise ActivationError("Не удалось прочитать цену Stars из GET /products.") from exc
    if not price.is_finite() or price <= 0:
        raise ActivationError("TgSuperstars вернул некорректную цену Stars.")
    return price


def update_env_text(existing: str, values: dict[str, str]) -> str:
    """Replace each requested dotenv key once, preserving unrelated lines."""
    output: list[str] = []
    seen: set[str] = set()
    patterns = {
        key: re.compile(rf"^\s*(?:export\s+)?{re.escape(key)}\s*=")
        for key in values
    }
    for line in existing.splitlines():
        matching = next((key for key, pattern in patterns.items() if pattern.match(line)), None)
        if matching is None:
            output.append(line)
            continue
        if matching not in seen:
            output.append(f"{matching}={values[matching]}")
            seen.add(matching)
        # Duplicate definitions are removed so the active value is unambiguous.
    for key, value in values.items():
        if key not in seen:
            output.append(f"{key}={value}")
    return "\n".join(output).rstrip("\n") + "\n"


def _safe_error_code(body: bytes) -> str | None:
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    detail = payload.get("detail")
    code = detail.get("code") if isinstance(detail, dict) else payload.get("code")
    return code if isinstance(code, str) and re.fullmatch(r"[a-z0-9_]{1,48}", code) else None


def _get_json(path: str, api_key: str) -> dict:
    request = Request(
        f"{API_BASE_URL}/{path.lstrip('/')}",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
        },
        method="GET",
    )
    opener = build_opener(
        _NoRedirect(),
        HTTPSHandler(context=ssl.create_default_context()),
    )
    try:
        with opener.open(request, timeout=15) as response:
            if not 200 <= response.status < 300:
                raise ActivationError(f"TgSuperstars вернул HTTP {response.status} на GET /{path}.")
            raw = response.read(1_000_001)
    except HTTPError as exc:
        code = _safe_error_code(exc.read(1_000_000))
        suffix = f" ({code})" if code else ""
        raise ActivationError(
            f"Проверка TgSuperstars не прошла: HTTP {exc.code}{suffix}. "
            "Проверь ключ, активацию партнёрского аккаунта и IP-whitelist."
        ) from None
    except (URLError, TimeoutError, ssl.SSLError):
        raise ActivationError(
            "Не удалось безопасно связаться с TgSuperstars. Проверь интернет, DNS и доступ сервера."
        ) from None
    if len(raw) > 1_000_000:
        raise ActivationError(f"TgSuperstars вернул слишком большой ответ на GET /{path}.")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ActivationError(f"TgSuperstars вернул некорректный JSON на GET /{path}.") from None
    if not isinstance(payload, dict):
        raise ActivationError(f"TgSuperstars вернул неожиданный формат на GET /{path}.")
    return payload


def _write_env_atomically(env_path: Path, content: str) -> Path:
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    backup = env_path.with_name(f".env.before-tgsuperstars-{timestamp}.backup")
    suffix = 1
    while backup.exists():
        backup = env_path.with_name(f".env.before-tgsuperstars-{timestamp}-{suffix}.backup")
        suffix += 1
    shutil.copy2(env_path, backup)
    backup.chmod(0o600)

    fd, temporary_name = tempfile.mkstemp(prefix=".env.activation-", dir=str(env_path.parent))
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.chmod(0o600)
        os.replace(temporary, env_path)
        env_path.chmod(0o600)
    finally:
        if temporary.exists():
            temporary.unlink()
    return backup


def _restore_env(env_path: Path, backup: Path) -> None:
    shutil.copy2(backup, env_path)
    env_path.chmod(0o600)


def activate() -> int:
    root = Path(__file__).resolve().parents[1]
    env_path = root / ".env"
    if not env_path.is_file() or env_path.is_symlink():
        raise ActivationError("Не найден обычный файл .env. Запусти скрипт из репозитория на VPS.")
    existing = env_path.read_text(encoding="utf-8")
    minimum_stars = minimum_payout_stars(existing)

    api_key = getpass.getpass("Вставь TgSuperstars API key (ввод скрыт): ").strip()
    if not re.fullmatch(r"pk_live_[A-Za-z0-9._~-]{8,}", api_key):
        raise ActivationError("Ключ должен иметь формат pk_live_…; настройки не изменены.")

    print("Проверяю API-ключ и статус партнёрского аккаунта (без создания заказа)…")
    me = _get_json("me", api_key)
    if str(me.get("status", "")).lower() != "active":
        raise ActivationError(
            "Партнёрский аккаунт не активен. Пополни баланс и дождись активации; .env не изменён."
        )
    try:
        balance = Decimal(str(me.get("balance")))
    except (InvalidOperation, TypeError, ValueError):
        raise ActivationError("GET /me не вернул корректный USD-баланс; .env не изменён.") from None
    if not balance.is_finite() or balance < 0:
        raise ActivationError("GET /me вернул некорректный USD-баланс; .env не изменён.")

    products = _get_json("products", api_key)
    unit_price = minimum_star_unit_price(products)
    minimum_cost = unit_price * minimum_stars
    if balance < minimum_cost:
        raise ActivationError(
            f"Баланс партнёра {balance:.2f} USDT меньше ориентировочной цены "
            f"{minimum_stars} Stars ({minimum_cost:.4f} USDT). Пополни баланс; .env не изменён."
        )

    print(f"Аккаунт: active · баланс: {balance:.2f} USDT")
    print(
        f"Минимальная выплата KRUGIO: {minimum_stars} Stars · "
        f"текущая ориентировочная себестоимость: {minimum_cost:.4f} USDT"
    )
    print("Проверка выполнена. Платный заказ не создавался.")

    values = {
        "CREATOR_SHARE_PERCENT": "40",
        "CREATOR_EARNINGS_ENABLED": "true",
        "CREATOR_PAYOUT_MODE": "tgsuperstars",
        "CREATOR_PAYOUTS_ENABLED": "true",
        "CREATOR_PAYOUT_MIN_STARS": str(minimum_stars),
        "PAYOUT_PROVIDER": "tgsuperstars",
        "PAYOUT_API_BASE_URL": API_BASE_URL,
        "PAYOUT_API_KEY": api_key,
        "PAYOUT_HTTP_TIMEOUT_SECONDS": "15",
    }
    backup = _write_env_atomically(env_path, update_env_text(existing, values))
    print(f"Резервная копия настроек: {backup.name}")

    try:
        subprocess.run(
            ["docker", "compose", "up", "-d", "--no-deps", "--force-recreate", "bot"],
            cwd=root,
            check=True,
        )
        time.sleep(2)
        status = subprocess.run(
            ["docker", "compose", "ps", "--status", "running", "-q", "bot"],
            cwd=root,
            check=True,
            capture_output=True,
            text=True,
        )
        if not status.stdout.strip():
            raise ActivationError("Контейнер bot не перешёл в состояние running.")
    except (subprocess.CalledProcessError, FileNotFoundError, ActivationError) as exc:
        _restore_env(env_path, backup)
        try:
            subprocess.run(
                ["docker", "compose", "up", "-d", "--no-deps", "--force-recreate", "bot"],
                cwd=root,
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except (FileNotFoundError, OSError):
            pass
        raise ActivationError(
            "Не удалось запустить бота с API-настройками. Старый .env восстановлен; "
            "режим ручных выплат сохранён. Проверь Docker Compose и логи."
        ) from exc

    print("Готово: API проверен, настройки сохранены, контейнер bot пересоздан.")
    print("Автоматические выплаты включены. Вебхук не нужен: бот сверяет статусы через API.")
    print("Проверь работу: docker compose logs --tail=80 bot")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(activate())
    except ActivationError as exc:
        print(f"ОШИБКА: {exc}", file=sys.stderr)
        raise SystemExit(1)
