"""
Feedback handler for Nano Banan Pro bot.
Handles user ratings and feedback collection.
"""

import logging
from datetime import datetime

from aiogram import Router, F
from aiogram.types import CallbackQuery, Message
from aiogram.fsm.context import FSMContext

from data.constants import Messages
from handlers.keyboards import get_start_keyboard
from handlers.states import OrderStates

logger = logging.getLogger(__name__)
router = Router(name="feedback")


@router.callback_query(
    OrderStates.awaiting_feedback,
    F.data.startswith("rating:")
)
async def receive_rating(callback: CallbackQuery, state: FSMContext) -> None:
    """
    Handle rating selection.
    Save feedback and complete order.
    """
    rating = int(callback.data.split(":")[1])
    
    # Get state data
    data = await state.get_data()
    
    # Log feedback
    feedback_data = {
        "user_id": callback.from_user.id,
        "rating": rating,
        "timestamp": datetime.now().isoformat(),
        "marketplace": data.get("marketplace"),
        "package": data.get("package"),
        "delivered_count": data.get("delivered_count"),
    }
    
    logger.info(f"Feedback received: {feedback_data}")
    
    # Save rating to state (could be saved to DB)
    await state.update_data(
        rating=rating,
        feedback_timestamp=datetime.now().isoformat(),
    )
    
    # Complete order
    await state.set_state(OrderStates.completed)
    
    # Format response based on rating
    if rating >= 4:
        response = (
            f"🎉 <b>Спасибо за высокую оценку ({rating}⭐)!</b>\n\n"
            "Мы рады, что результат вам понравился! "
            "Будем рады видеть вас снова."
        )
    elif rating == 3:
        response = (
            f"🙏 <b>Спасибо за оценку ({rating}⭐)!</b>\n\n"
            "Мы постоянно работаем над улучшением качества. "
            "Ваш отзыв поможет нам стать лучше!"
        )
    else:
        response = (
            f"😔 <b>Спасибо за честную оценку ({rating}⭐).</b>\n\n"
            "Нам жаль, что результат не оправдал ожиданий. "
            "Если хотите, напишите нам — мы постараемся помочь!\n\n"
            "💬 @nanobanan_support"
        )
    
    await callback.message.edit_text(response, parse_mode="HTML")
    
    # Offer new order
    await callback.message.answer(
        "🍌 Хотите создать ещё фотографии?",
        reply_markup=get_start_keyboard(),
        parse_mode="HTML",
    )
    
    await callback.answer(f"Спасибо за оценку: {rating}⭐")
    
    # Clear state after some time
    await state.clear()


@router.callback_query(
    OrderStates.awaiting_feedback,
    F.data == "skip_feedback"
)
async def skip_feedback(callback: CallbackQuery, state: FSMContext) -> None:
    """Skip feedback and complete order."""
    await state.set_state(OrderStates.completed)
    
    await callback.message.edit_text(
        Messages.FEEDBACK_THANKS,
        parse_mode="HTML",
    )
    
    await callback.message.answer(
        "🍌 Хотите создать ещё фотографии?",
        reply_markup=get_start_keyboard(),
        parse_mode="HTML",
    )
    
    await callback.answer()
    await state.clear()


@router.message(
    OrderStates.awaiting_feedback,
    F.text
)
async def receive_text_feedback(message: Message, state: FSMContext) -> None:
    """Handle text feedback (additional comments)."""
    feedback_text = message.text.strip()
    
    if len(feedback_text) > 1000:
        await message.answer(
            "⚠️ Отзыв слишком длинный. Пожалуйста, сократите до 1000 символов.",
            parse_mode="HTML",
        )
        return
    
    # Get state data
    data = await state.get_data()
    
    # Log text feedback
    logger.info(
        f"Text feedback from user {message.from_user.id}: "
        f"{feedback_text[:100]}... "
        f"(marketplace: {data.get('marketplace')}, package: {data.get('package')})"
    )
    
    await state.update_data(
        feedback_text=feedback_text,
    )
    
    await message.answer(
        "📝 Спасибо за ваш отзыв! Мы обязательно его учтём.\n\n"
        "Теперь оцените результат по шкале от 1 до 5:",
        parse_mode="HTML",
    )

