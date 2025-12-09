"""
Payment handler for Nano Banan Pro bot.
Handles Telegram Payments API integration.
"""

import logging

from aiogram import Router, F, Bot
from aiogram.types import (
    CallbackQuery,
    Message,
    LabeledPrice,
    PreCheckoutQuery,
    ContentType,
)
from aiogram.fsm.context import FSMContext

from config import settings
from data.constants import Messages, PACKAGES
from handlers.keyboards import get_upload_keyboard
from handlers.states import OrderStates
from services.database import (
    create_order,
    get_active_order_for_user,
    get_order_by_idempotency_key,
)

logger = logging.getLogger(__name__)
router = Router(name="payment")


@router.callback_query(
    OrderStates.awaiting_payment,
    F.data.startswith("pay:")
)
async def process_payment(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    """
    Process payment request.
    STUB: Payment is automatically successful (real payment disabled).
    """
    # ===== IDEMPOTENCY CHECK =====
    # Prevent double payment if already paid or processing
    data = await state.get_data()
    if data.get("paid"):
        await callback.answer("✅ Оплата уже проведена", show_alert=True)
        return
    
    if data.get("payment_processing"):
        await callback.answer("⏳ Платёж обрабатывается...", show_alert=True)
        return
    
    # Mark as processing to prevent double clicks
    await state.update_data(payment_processing=True)
    # =============================
    
    parts = callback.data.split(":")
    if len(parts) < 3:
        await state.update_data(payment_processing=False)
        await callback.answer("Ошибка данных платежа", show_alert=True)
        return
    
    marketplace = parts[1]
    package_key = parts[2]
    
    # Get package info
    package = PACKAGES.get(package_key)
    if not package:
        await state.update_data(payment_processing=False)
        await callback.answer("Пакет не найден", show_alert=True)
        return
    
    marketplace_display = data.get("marketplace_display", marketplace)
    
    # ===========================================
    # STUB: Оплата автоматически проходит успешно
    # ===========================================
    logger.info(f"STUB: Симуляция успешной оплаты для пользователя {callback.from_user.id}")
    logger.info(f"STUB: Пакет: {package.display_name}, Цена: {package.price_rub} руб.")
    
    await callback.answer("✅ Оплата успешно проведена (тестовый режим)", show_alert=True)
    await _handle_successful_payment(callback.message, state, callback.from_user.id)
    return
    
    # ===========================================
    # ЗАКОММЕНТИРОВАНО: Реальная логика оплаты
    # ===========================================
    # # Check if payment provider token is configured
    # if not settings.payment.provider_token:
    #     # Simulate successful payment for testing
    #     await callback.answer("Тестовый режим: оплата симулирована", show_alert=True)
    #     await _handle_successful_payment(callback.message, state, callback.from_user.id)
    #     return
    # 
    # # Create invoice
    # prices = [
    #     LabeledPrice(
    #         label=f"{package.display_name} ({package.photo_count} фото)",
    #         amount=package.price_rub * 100,  # Amount in kopecks
    #     )
    # ]
    # 
    # # Send invoice
    # await state.set_state(OrderStates.processing_payment)
    # 
    # try:
    #     await bot.send_invoice(
    #         chat_id=callback.message.chat.id,
    #         title=f"Nano Banan Pro — {package.display_name}",
    #         description=(
    #             f"Генерация {package.photo_count} фотографий товара для {marketplace_display}.\n"
    #             f"Включает: фото на белом фоне, lifestyle-фото, детальные снимки."
    #         ),
    #         payload=f"nano_banan:{marketplace}:{package_key}:{callback.from_user.id}",
    #         provider_token=settings.payment.provider_token,
    #         currency=settings.payment.currency,
    #         prices=prices,
    #         start_parameter=f"pay_{package_key}",
    #         photo_url="https://example.com/nano_banan_logo.png",  # Replace with actual logo
    #         photo_width=512,
    #         photo_height=512,
    #         need_name=False,
    #         need_phone_number=False,
    #         need_email=False,
    #         need_shipping_address=False,
    #         is_flexible=False,
    #     )
    #     
    #     await callback.answer()
    #     logger.info(f"Invoice sent to user {callback.from_user.id}")
    #     
    # except Exception as e:
    #     logger.error(f"Failed to send invoice: {e}")
    #     await callback.answer(
    #         "Ошибка создания счёта. Попробуйте позже.",
    #         show_alert=True,
    #     )
    #     await state.set_state(OrderStates.awaiting_payment)


# ===========================================
# ЗАКОММЕНТИРОВАНО: Обработчик pre-checkout (не используется в тестовом режиме)
# ===========================================
# @router.pre_checkout_query()
# async def process_pre_checkout(pre_checkout_query: PreCheckoutQuery, bot: Bot) -> None:
#     """
#     Handle pre-checkout query.
#     Validate the order before payment is processed.
#     """
#     # Parse payload
#     payload = pre_checkout_query.invoice_payload
#     parts = payload.split(":")
#     
#     if len(parts) < 4 or parts[0] != "nano_banan":
#         await bot.answer_pre_checkout_query(
#             pre_checkout_query.id,
#             ok=False,
#             error_message="Некорректные данные заказа",
#         )
#         return
#     
#     marketplace, package_key, user_id = parts[1], parts[2], parts[3]
#     
#     # Validate package exists
#     if package_key not in PACKAGES:
#         await bot.answer_pre_checkout_query(
#             pre_checkout_query.id,
#             ok=False,
#             error_message="Выбранный пакет недоступен",
#         )
#         return
#     
#     # All good, approve the checkout
#     await bot.answer_pre_checkout_query(pre_checkout_query.id, ok=True)
#     logger.info(f"Pre-checkout approved for user {user_id}")


# ===========================================
# ЗАКОММЕНТИРОВАНО: Обработчик successful_payment (не используется в тестовом режиме)
# ===========================================
# @router.message(F.content_type == ContentType.SUCCESSFUL_PAYMENT)
# async def process_successful_payment(message: Message, state: FSMContext) -> None:
#     """
#     Handle successful payment.
#     Move to photo upload stage.
#     """
#     payment = message.successful_payment
#     
#     # Parse payload
#     payload = payment.invoice_payload
#     parts = payload.split(":")
#     
#     if len(parts) >= 4:
#         marketplace, package_key = parts[1], parts[2]
#         
#         # Update state with payment info
#         await state.update_data(
#             payment_id=payment.telegram_payment_charge_id,
#             payment_provider_id=payment.provider_payment_charge_id,
#             paid=True,
#         )
#     
#     await _handle_successful_payment(message, state, message.from_user.id)


async def _handle_successful_payment(
    message: Message,
    state: FSMContext,
    user_id: int,
) -> None:
    """
    Internal handler for successful payment (real or simulated).
    STUB: В тестовом режиме баланс автоматически пополняется.
    
    Implements idempotency:
    - Checks for existing order with same idempotency_key
    - Checks for active (non-completed) orders for the user
    - Returns existing order instead of creating duplicate
    """
    # Get current state data for order info
    data = await state.get_data()
    
    # ===== IDEMPOTENCY CHECK 1: Check FSM state =====
    # If order already exists for this session, don't create another
    existing_order_id = data.get("order_id")
    if existing_order_id and data.get("paid"):
        logger.warning(f"Attempted duplicate payment for existing order {existing_order_id}")
        await state.update_data(payment_processing=False)
        return
    
    # ===== IDEMPOTENCY CHECK 2: Generate and check idempotency key =====
    # Key is based on user + marketplace + package + session timestamp
    marketplace = data.get("marketplace", "unknown")
    package_key = data.get("package", "basic")
    session_start = data.get("session_start")
    
    if session_start:
        idempotency_key = f"{user_id}_{marketplace}_{package_key}_{session_start}"
        
        # Check if order with this key already exists
        existing_order = await get_order_by_idempotency_key(idempotency_key)
        if existing_order:
            order_id = existing_order["order_id"]
            logger.warning(
                f"Order already exists for idempotency_key {idempotency_key}: {order_id}"
            )
            
            # Restore existing order to state
            await state.update_data(
                paid=True,
                payment_processing=False,
                order_id=order_id,
                generation_started=existing_order.get("generation_status") == "in_progress",
                generation_completed=existing_order.get("generation_status") == "completed",
            )
            
            # If order is completed, inform user
            if existing_order.get("status") == "completed":
                await message.answer(
                    "✅ Этот заказ уже выполнен. Результаты были отправлены ранее.\n"
                    "Для нового заказа нажмите /start",
                    parse_mode="HTML",
                )
                return
            
            # Order exists but not completed - continue with upload
            await state.set_state(OrderStates.awaiting_photo)
            await message.answer(
                "✅ Заказ уже оплачен. Загрузите фото товара.",
                parse_mode="HTML",
            )
            await message.answer(
                Messages.UPLOAD_PHOTO,
                reply_markup=get_upload_keyboard(),
                parse_mode="HTML",
            )
            return
    else:
        # No session_start - generate new one
        import time
        session_start = str(int(time.time()))
        await state.update_data(session_start=session_start)
        idempotency_key = f"{user_id}_{marketplace}_{package_key}_{session_start}"
    
    # ===== IDEMPOTENCY CHECK 3: Check for active orders =====
    # Prevent creating new order if user has an active one
    active_order = await get_active_order_for_user(user_id)
    if active_order:
        active_order_id = active_order["order_id"]
        active_status = active_order.get("status", "unknown")
        
        # If there's an active order that's generating, don't allow new payment
        if active_order.get("generation_status") == "in_progress":
            logger.warning(
                f"User {user_id} has order {active_order_id} with generation in progress"
            )
            await state.update_data(payment_processing=False)
            await message.answer(
                "⏳ У вас уже есть заказ в процессе генерации.\n"
                "Дождитесь его завершения.",
                parse_mode="HTML",
            )
            return
        
        # If order is paid but not started generating, restore it
        if active_status == "paid" and active_order.get("generation_status") != "completed":
            logger.info(
                f"Restoring existing paid order {active_order_id} for user {user_id}"
            )
            await state.update_data(
                paid=True,
                payment_processing=False,
                order_id=active_order_id,
                marketplace=active_order.get("marketplace"),
                package=active_order.get("package"),
                generation_started=False,
                generation_completed=False,
            )
            await state.set_state(OrderStates.awaiting_photo)
            await message.answer(
                "✅ У вас есть оплаченный заказ. Загрузите фото товара.",
                parse_mode="HTML",
            )
            await message.answer(
                Messages.UPLOAD_PHOTO,
                reply_markup=get_upload_keyboard(),
                parse_mode="HTML",
            )
            return
    # =============================
    
    # Get package details
    package = PACKAGES.get(package_key)
    if package:
        photo_count = package.photo_count
        price = package.price_rub
    else:
        photo_count = 10
        price = 500
    
    # Create order in database with idempotency key
    order_id = await create_order(
        user_id=user_id,
        marketplace=marketplace,
        package=package_key,
        photo_count=photo_count,
        price=price,
        idempotency_key=idempotency_key,
    )
    
    # Move to upload state
    await state.set_state(OrderStates.awaiting_photo)
    
    # STUB: Симуляция пополнения баланса и успешной оплаты
    # Clear processing flag, set paid flag
    await state.update_data(
        paid=True,
        payment_processing=False,
        payment_id="STUB_PAYMENT_" + str(user_id),
        payment_provider_id="STUB_PROVIDER_ID",
        order_id=order_id,
        generation_started=False,  # Reset for new order
        generation_completed=False,
    )
    
    # Send success message and upload instructions
    await message.answer(
        Messages.PAYMENT_SUCCESS,
        parse_mode="HTML",
    )
    
    await message.answer(
        Messages.UPLOAD_PHOTO,
        reply_markup=get_upload_keyboard(),
        parse_mode="HTML",
    )
    
    logger.info(f"STUB: Payment successful for user {user_id}, order {order_id} (test mode - balance topped up)")


@router.callback_query(F.data == "cancel_order")
async def cancel_order(callback: CallbackQuery, state: FSMContext) -> None:
    """Cancel order (after payment, offer refund info)."""
    data = await state.get_data()
    paid = data.get("paid", False)
    
    if paid:
        await callback.message.answer(
            "⚠️ <b>Отмена оплаченного заказа</b>\n\n"
            "Если вы хотите отменить оплаченный заказ, "
            "свяжитесь с поддержкой для возврата средств.\n\n"
            "💬 Telegram: @nanobanan_support",
            parse_mode="HTML",
        )
    
    await state.clear()
    
    from handlers.keyboards import get_start_keyboard
    await callback.message.answer(
        Messages.CANCEL,
        parse_mode="HTML",
    )
    
    await callback.message.answer(
        Messages.WELCOME,
        reply_markup=get_start_keyboard(),
        parse_mode="HTML",
    )
    
    await callback.answer("Заказ отменён")

