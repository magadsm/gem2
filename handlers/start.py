"""
Start handler for Nano Banan Pro bot.
Handles /start command and initial greeting.
"""

import logging
import time

from aiogram import Router, F
from aiogram.filters import Command, CommandStart
from aiogram.types import Message, CallbackQuery
from aiogram.fsm.context import FSMContext

from data.constants import Messages
from handlers.keyboards import get_start_keyboard, get_marketplace_keyboard
from handlers.states import OrderStates
from services.database import register_user

logger = logging.getLogger(__name__)
router = Router(name="start")


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext) -> None:
    """
    Handle /start command.
    Send welcome message and initial keyboard.
    """
    # Clear any existing state
    await state.clear()
    
    # Register user in database
    user = message.from_user
    is_new = await register_user(
        user_id=user.id,
        username=user.username,
        first_name=user.first_name,
        last_name=user.last_name,
    )
    
    if is_new:
        logger.info(f"New user registered: {user.id} (@{user.username})")
    
    await message.answer(
        Messages.WELCOME,
        reply_markup=get_start_keyboard(),
        parse_mode="HTML",
    )
    
    logger.info(f"User {message.from_user.id} started the bot")


@router.callback_query(F.data == "start_generation")
async def start_generation(callback: CallbackQuery, state: FSMContext) -> None:
    """
    Handle start generation button.
    Show marketplace selection.
    
    Initializes session_start timestamp for idempotency tracking.
    """
    # Initialize session timestamp for idempotency key generation
    # This ensures the same session produces the same idempotency_key
    await state.update_data(
        session_start=str(int(time.time())),
        # Reset order-related flags for new session
        paid=False,
        order_id=None,
        generation_started=False,
        generation_completed=False,
    )
    
    await state.set_state(OrderStates.selecting_marketplace)
    
    await callback.message.edit_text(
        Messages.SELECT_MARKETPLACE,
        reply_markup=get_marketplace_keyboard(),
        parse_mode="HTML",
    )
    
    await callback.answer()


@router.callback_query(F.data == "how_it_works")
async def show_how_it_works(callback: CallbackQuery) -> None:
    """Show information about how the bot works."""
    info_text = """
ℹ️ <b>Как работает Nano Banan Pro</b>

<b>1. Выберите маркетплейс</b>
Укажите площадку, для которой нужны фото. Мы адаптируем изображения под её требования.

<b>2. Выберите пакет</b>
• Базовый (10 фото) — 500 ₽
• Профи (15 фото) — 750 ₽
• Премиум (25 фото) — 1250 ₽

<b>3. Оплатите заказ</b>
Безопасная оплата через Telegram.

<b>4. Загрузите фото товара</b>
Одно качественное фото — и мы создадим целый набор!

<b>5. Получите результат</b>
• Фото на белом фоне
• Lifestyle-фото
• Детальные снимки
• ZIP-архив + ссылка на облако

<b>Время генерации:</b> 2-5 минут
"""
    
    await callback.message.answer(
        info_text,
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data == "support")
async def show_support(callback: CallbackQuery) -> None:
    """Show support contact information."""
    support_text = """
💬 <b>Поддержка</b>

Если у вас возникли вопросы или проблемы:

📧 Email: support@nanobanan.pro
💬 Telegram: @nanobanan_support

Мы отвечаем в течение 24 часов.
"""
    
    await callback.message.answer(
        support_text,
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data == "cancel")
async def cancel_operation(callback: CallbackQuery, state: FSMContext) -> None:
    """Cancel current operation and return to start."""
    await state.clear()
    
    await callback.message.edit_text(
        Messages.CANCEL,
        parse_mode="HTML",
    )
    
    # Send new welcome message
    await callback.message.answer(
        Messages.WELCOME,
        reply_markup=get_start_keyboard(),
        parse_mode="HTML",
    )
    
    await callback.answer("Операция отменена")


@router.callback_query(F.data == "new_order")
async def new_order(callback: CallbackQuery, state: FSMContext) -> None:
    """Start a new order with fresh session."""
    await state.clear()
    
    # Initialize session timestamp for idempotency key generation
    await state.update_data(
        session_start=str(int(time.time())),
        paid=False,
        order_id=None,
        generation_started=False,
        generation_completed=False,
    )
    
    await state.set_state(OrderStates.selecting_marketplace)
    
    await callback.message.answer(
        Messages.SELECT_MARKETPLACE,
        reply_markup=get_marketplace_keyboard(),
        parse_mode="HTML",
    )
    
    await callback.answer()


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    """Handle /help command."""
    help_text = """
📚 <b>Команды бота</b>

/start — Начать работу с ботом
/help — Показать эту справку
/cancel — Отменить текущую операцию

<b>Возможности:</b>
• Генерация фото товаров для маркетплейсов
• Автоматическая адаптация под требования площадок
• Быстрая доставка результатов

Нажмите /start для начала работы!
"""
    
    await message.answer(help_text, parse_mode="HTML")


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext) -> None:
    """Handle /cancel command."""
    current_state = await state.get_state()
    
    if current_state is None:
        await message.answer(
            "Нет активной операции для отмены.",
            parse_mode="HTML",
        )
        return
    
    await state.clear()
    
    await message.answer(
        Messages.CANCEL,
        parse_mode="HTML",
    )
    
    await message.answer(
        Messages.WELCOME,
        reply_markup=get_start_keyboard(),
        parse_mode="HTML",
    )

