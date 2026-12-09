import os


def monetization_enabled() -> bool:
    """Whether money-related features are enabled for users.

    Docker Compose defaults this to false for the launch. The true fallback
    preserves the previous behavior for direct local/test execution when
    the feature flag is not explicitly provided.
    """
    raw = os.getenv("MONETIZATION_ENABLED")
    if raw is None:
        return True
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def monetization_disabled_message() -> str:
    return (
        "Профили, покупки и заработок временно отключены. "
        "Сейчас доступны просмотр и публикация кружков."
    )
