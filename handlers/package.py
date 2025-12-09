"""
Package selection handler for Nano Banan Pro bot.
"""

import logging

from aiogram import Router, F
from aiogram.types import CallbackQuery
from aiogram.fsm.context import FSMContext

from data.constants import Messages, PACKAGES, get_package_by_name, get_marketplace_spec
from handlers.keyboards import get_payment_keyboard, get_package_keyboard
from handlers.states import OrderStates

logger = logging.getLogger(__name__)
router = Router(name="package")


@router.callback_query(
    OrderStates.selecting_package,
    F.data.startswith("package:")
)
async def select_package(callback: CallbackQuery, state: FSMContext) -> None:
    """
    Handle package selection.
    Save selection and show payment options.
    """
    package_key = callback.data.split(":")[1]
    
    # Get package info
    package = get_package_by_name(package_key)
    if not package:
        await callback.answer("Неизвестный пакет", show_alert=True)
        return
    
    # Get state data
    data = await state.get_data()
    marketplace = data.get("marketplace")
    marketplace_display = data.get("marketplace_display", "")
    
    if not marketplace:
        await callback.answer("Сначала выберите маркетплейс", show_alert=True)
        await state.set_state(OrderStates.selecting_marketplace)
        return
    
    # Save package to state
    await state.update_data(
        package=package_key,
        package_display=package.display_name,
        photo_count=package.photo_count,
        price=package.price_rub,
    )
    
    # Move to payment state
    await state.set_state(OrderStates.awaiting_payment)
    
    # Format payment message
    confirmation = Messages.PACKAGE_SELECTED.format(
        package=package.display_name,
        count=package.photo_count,
        price=package.price_rub,
    )
    
    payment_message = Messages.PAYMENT_INVOICE.format(
        marketplace=marketplace_display,
        package=package.display_name,
        count=package.photo_count,
        price=package.price_rub,
    )
    
    await callback.message.edit_text(
        f"{confirmation}\n\n{payment_message}",
        reply_markup=get_payment_keyboard(marketplace, package_key, package.price_rub),
        parse_mode="HTML",
    )
    
    await callback.answer(f"Выбран пакет {package.display_name}")
    logger.info(f"User {callback.from_user.id} selected package: {package_key}")


@router.callback_query(F.data == "back_to_package")
async def back_to_package(callback: CallbackQuery, state: FSMContext) -> None:
    """Go back to package selection."""
    data = await state.get_data()
    marketplace_display = data.get("marketplace_display", "")
    
    await state.set_state(OrderStates.selecting_package)
    
    from data.constants import format_packages_info
    packages_info = format_packages_info()
    
    await callback.message.edit_text(
        f"✅ Выбран маркетплейс: <b>{marketplace_display}</b>\n\n"
        f"{Messages.SELECT_PACKAGE.format(packages_info=packages_info)}",
        reply_markup=get_package_keyboard(),
        parse_mode="HTML",
    )
    
    await callback.answer()

