"""
Keyboard builders for Nano Banan Pro bot.
Contains all inline and reply keyboards.
"""

from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardRemove,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder, ReplyKeyboardBuilder

from data.constants import MARKETPLACES, PACKAGES, MarketplaceName


def get_start_keyboard() -> InlineKeyboardMarkup:
    """Get start menu keyboard."""
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(
            text="🚀 Начать генерацию",
            callback_data="start_generation"
        )
    )
    builder.row(
        InlineKeyboardButton(
            text="ℹ️ Как это работает",
            callback_data="how_it_works"
        ),
        InlineKeyboardButton(
            text="💬 Поддержка",
            callback_data="support"
        )
    )
    return builder.as_markup()


def get_marketplace_keyboard() -> InlineKeyboardMarkup:
    """Get marketplace selection keyboard."""
    builder = InlineKeyboardBuilder()
    
    marketplace_buttons = [
        ("🟣 Wildberries", MarketplaceName.WILDBERRIES.value),
        ("🔵 Ozon", MarketplaceName.OZON.value),
        ("🟡 Яндекс.Маркет", MarketplaceName.YANDEX_MARKET.value),
        ("🟢 Avito", MarketplaceName.AVITO.value),
    ]
    
    for text, callback in marketplace_buttons:
        builder.row(
            InlineKeyboardButton(
                text=text,
                callback_data=f"marketplace:{callback}"
            )
        )
    
    builder.row(
        InlineKeyboardButton(
            text="❌ Отмена",
            callback_data="cancel"
        )
    )
    
    return builder.as_markup()


def get_package_keyboard() -> InlineKeyboardMarkup:
    """Get package selection keyboard."""
    builder = InlineKeyboardBuilder()
    
    for pkg_key, pkg in PACKAGES.items():
        builder.row(
            InlineKeyboardButton(
                text=f"📦 {pkg.display_name} — {pkg.photo_count} фото, {pkg.price_rub} ₽",
                callback_data=f"package:{pkg_key}"
            )
        )
    
    builder.row(
        InlineKeyboardButton(
            text="⬅️ Назад",
            callback_data="back_to_marketplace"
        ),
        InlineKeyboardButton(
            text="❌ Отмена",
            callback_data="cancel"
        )
    )
    
    return builder.as_markup()


def get_payment_keyboard(
    marketplace: str,
    package: str,
    price: int,
) -> InlineKeyboardMarkup:
    """Get payment confirmation keyboard."""
    builder = InlineKeyboardBuilder()
    
    builder.row(
        InlineKeyboardButton(
            text=f"💳 Оплатить {price} ₽",
            callback_data=f"pay:{marketplace}:{package}"
        )
    )
    builder.row(
        InlineKeyboardButton(
            text="⬅️ Назад",
            callback_data="back_to_package"
        ),
        InlineKeyboardButton(
            text="❌ Отмена",
            callback_data="cancel"
        )
    )
    
    return builder.as_markup()


def get_upload_keyboard() -> InlineKeyboardMarkup:
    """Get photo upload prompt keyboard."""
    builder = InlineKeyboardBuilder()
    
    builder.row(
        InlineKeyboardButton(
            text="📝 Добавить описание",
            callback_data="add_description"
        )
    )
    builder.row(
        InlineKeyboardButton(
            text="❌ Отменить заказ",
            callback_data="cancel_order"
        )
    )
    
    return builder.as_markup()


def get_skip_description_keyboard() -> InlineKeyboardMarkup:
    """Get keyboard for skipping description."""
    builder = InlineKeyboardBuilder()
    
    builder.row(
        InlineKeyboardButton(
            text="⏩ Пропустить описание",
            callback_data="skip_description"
        )
    )
    
    return builder.as_markup()


def get_validation_retry_keyboard() -> InlineKeyboardMarkup:
    """Get keyboard for retry after validation failure."""
    builder = InlineKeyboardBuilder()
    
    builder.row(
        InlineKeyboardButton(
            text="📸 Загрузить другое фото",
            callback_data="retry_upload"
        )
    )
    builder.row(
        InlineKeyboardButton(
            text="❌ Отменить заказ",
            callback_data="cancel_order"
        )
    )
    
    return builder.as_markup()


def get_feedback_keyboard() -> InlineKeyboardMarkup:
    """Get feedback rating keyboard."""
    builder = InlineKeyboardBuilder()
    
    # Star ratings
    stars = ["⭐", "⭐⭐", "⭐⭐⭐", "⭐⭐⭐⭐", "⭐⭐⭐⭐⭐"]
    
    for i, star_text in enumerate(stars, 1):
        builder.add(
            InlineKeyboardButton(
                text=str(i),
                callback_data=f"rating:{i}"
            )
        )
    
    builder.adjust(5)  # All in one row
    
    builder.row(
        InlineKeyboardButton(
            text="⏩ Пропустить",
            callback_data="skip_feedback"
        )
    )
    
    return builder.as_markup()


def get_result_keyboard(cloud_link: str) -> InlineKeyboardMarkup:
    """Get result delivery keyboard."""
    builder = InlineKeyboardBuilder()
    
    builder.row(
        InlineKeyboardButton(
            text="☁️ Скачать из облака",
            url=cloud_link
        )
    )
    builder.row(
        InlineKeyboardButton(
            text="🔄 Новый заказ",
            callback_data="new_order"
        )
    )
    
    return builder.as_markup()


def get_cancel_keyboard() -> InlineKeyboardMarkup:
    """Simple cancel keyboard."""
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(
            text="❌ Отмена",
            callback_data="cancel"
        )
    )
    return builder.as_markup()


def get_confirm_cancel_keyboard() -> InlineKeyboardMarkup:
    """Confirm cancellation keyboard."""
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(
            text="✅ Да, отменить",
            callback_data="confirm_cancel"
        ),
        InlineKeyboardButton(
            text="❌ Нет, продолжить",
            callback_data="continue_order"
        )
    )
    return builder.as_markup()


def remove_keyboard() -> ReplyKeyboardRemove:
    """Remove reply keyboard."""
    return ReplyKeyboardRemove()

