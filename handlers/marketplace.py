"""
Marketplace selection handler for Nano Banan Pro bot.
"""

import logging

from aiogram import Router, F
from aiogram.types import CallbackQuery
from aiogram.fsm.context import FSMContext

from data.constants import Messages, MARKETPLACES, get_marketplace_spec, format_packages_info
from handlers.keyboards import get_package_keyboard, get_marketplace_keyboard
from handlers.states import OrderStates

logger = logging.getLogger(__name__)
router = Router(name="marketplace")


@router.callback_query(
    OrderStates.selecting_marketplace,
    F.data.startswith("marketplace:")
)
async def select_marketplace(callback: CallbackQuery, state: FSMContext) -> None:
    """
    Handle marketplace selection.
    Save selection and show package options.
    """
    marketplace_key = callback.data.split(":")[1]
    
    # Get marketplace spec
    spec = get_marketplace_spec(marketplace_key)
    if not spec:
        await callback.answer("Неизвестный маркетплейс", show_alert=True)
        return
    
    # Save to state
    await state.update_data(
        marketplace=marketplace_key,
        marketplace_display=spec.display_name,
    )
    
    # Move to package selection
    await state.set_state(OrderStates.selecting_package)
    
    # Format message
    confirmation = Messages.MARKETPLACE_SELECTED.format(marketplace=spec.display_name)
    packages_info = format_packages_info()
    package_message = Messages.SELECT_PACKAGE.format(packages_info=packages_info)
    
    await callback.message.edit_text(
        f"{confirmation}\n\n{package_message}",
        reply_markup=get_package_keyboard(),
        parse_mode="HTML",
    )
    
    await callback.answer(f"Выбран {spec.display_name}")
    logger.info(f"User {callback.from_user.id} selected marketplace: {marketplace_key}")


@router.callback_query(F.data == "back_to_marketplace")
async def back_to_marketplace(callback: CallbackQuery, state: FSMContext) -> None:
    """Go back to marketplace selection."""
    await state.set_state(OrderStates.selecting_marketplace)
    
    await callback.message.edit_text(
        Messages.SELECT_MARKETPLACE,
        reply_markup=get_marketplace_keyboard(),
        parse_mode="HTML",
    )
    
    await callback.answer()

