"""Handlers module for Nano Banan Pro bot."""

from handlers.start import router as start_router
from handlers.marketplace import router as marketplace_router
from handlers.package import router as package_router
from handlers.payment import router as payment_router
from handlers.upload import router as upload_router
from handlers.generation import router as generation_router
from handlers.feedback import router as feedback_router
from handlers.admin import router as admin_router

__all__ = [
    "start_router",
    "marketplace_router",
    "package_router",
    "payment_router",
    "upload_router",
    "generation_router",
    "feedback_router",
    "admin_router",
]

