from .start import router as start_router
from .feed import router as feed_router
from .publish import router as publish_router
from .premium import router as premium_router
from .admin import router as admin_router
from .profiles import router as profiles_router

__all__ = [
    "start_router", "feed_router", "publish_router", "premium_router", "admin_router",
    "profiles_router",
]
