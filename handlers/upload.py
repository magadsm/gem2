"""
Photo upload handler for Nano Banan Pro bot.
Handles photo upload and passes it straight to generation.
"""

import logging
import os
import tempfile
from pathlib import Path

from aiogram import Router, F, Bot
from aiogram.types import Message, CallbackQuery, ContentType
from aiogram.fsm.context import FSMContext
from aiogram.utils.text_decorations import html_decoration as html

from data.constants import Messages
from handlers.keyboards import (
    get_validation_retry_keyboard,
    get_skip_description_keyboard,
    get_cancel_keyboard,
)
from handlers.states import OrderStates
from services.validator import validator
from services.database import (
    is_generation_in_progress,
    get_order_archive_key,
    database,
)

logger = logging.getLogger(__name__)
router = Router(name="upload")

@router.callback_query(
    OrderStates.awaiting_photo,
    F.data == "add_description"
)
async def request_description(callback: CallbackQuery, state: FSMContext) -> None:
    """Request product description before photo."""
    await state.set_state(OrderStates.awaiting_description)
    
    await callback.message.answer(
        "📝 <b>Введите описание товара</b>\n\n"
        "Опишите товар в нескольких словах. "
        "Это поможет создать более точные фотографии.\n\n"
        "<i>Например: \"Красная кожаная сумка\" или \"Детский конструктор LEGO\"</i>",
        reply_markup=get_skip_description_keyboard(),
        parse_mode="HTML",
    )
    
    await callback.answer()


@router.callback_query(F.data == "skip_description")
async def skip_description(callback: CallbackQuery, state: FSMContext) -> None:
    """Skip description and proceed to photo upload."""
    await state.set_state(OrderStates.awaiting_photo)
    await state.update_data(product_description=None)
    
    await callback.message.edit_text(
        Messages.UPLOAD_PHOTO,
        parse_mode="HTML",
    )
    
    await callback.answer("Описание пропущено")


@router.message(
    OrderStates.awaiting_description,
    F.text
)
async def receive_description(message: Message, state: FSMContext) -> None:
    """Receive product description."""
    description = message.text.strip()
    
    if len(description) > 500:
        await message.answer(
            "⚠️ Описание слишком длинное (максимум 500 символов). "
            "Попробуйте сократить.",
            parse_mode="HTML",
        )
        return
    
    await state.update_data(product_description=description)
    await state.set_state(OrderStates.awaiting_photo)
    
    await message.answer(
        f"✅ Описание сохранено: <i>{description}</i>\n\n"
        f"{Messages.UPLOAD_PHOTO}",
        parse_mode="HTML",
    )


@router.message(
    OrderStates.awaiting_description,
    F.photo
)
async def receive_photo_with_caption(
    message: Message,
    state: FSMContext,
    bot: Bot,
) -> None:
    """
    Allow sending photo with caption while bot waits for description.
    Caption is saved as product description and photo is processed.
    """
    caption = (message.caption or "").strip()
    if not caption:
        await message.answer(
            "Добавьте описание в подпись к фото или отправьте текст отдельно.",
            parse_mode="HTML",
        )
        return
    
    # Validate and save caption
    if not await _apply_caption_description(message, state):
        return
    
    await message.answer(
        "✅ Описание из подписи сохранено. Обрабатываем фото...",
        parse_mode="HTML",
    )
    
    photo = message.photo[-1]
    await _process_uploaded_file(message, state, bot, photo.file_id, photo.file_unique_id)


@router.message(
    OrderStates.awaiting_description,
    F.document
)
async def receive_document_with_caption(
    message: Message,
    state: FSMContext,
    bot: Bot,
) -> None:
    """
    Allow sending document with caption while bot waits for description.
    Caption is saved as product description and photo is processed.
    """
    caption = (message.caption or "").strip()
    if not caption:
        await message.answer(
            "Добавьте описание в подпись к файлу или отправьте текст отдельно.",
            parse_mode="HTML",
        )
        return
    
    # Validate and save caption
    if not await _apply_caption_description(message, state):
        return
    
    document = message.document
    
    # Check if it's an image
    mime_type = document.mime_type or ""
    if not mime_type.startswith("image/"):
        await message.answer(
            "⚠️ Пожалуйста, загрузите изображение (JPG, PNG, WEBP).",
            parse_mode="HTML",
        )
        return
    
    # Check file size
    if document.file_size > 10 * 1024 * 1024:  # 10 MB
        await message.answer(
            "⚠️ Файл слишком большой (максимум 10 МБ).",
            parse_mode="HTML",
        )
        return
    
    await message.answer(Messages.PHOTO_RECEIVED, parse_mode="HTML")
    
    await _process_uploaded_file(
        message, state, bot,
        document.file_id,
        document.file_unique_id,
        document.file_name,
    )


@router.message(
    OrderStates.awaiting_photo,
    F.photo
)
async def receive_photo(message: Message, state: FSMContext, bot: Bot) -> None:
    """
    Handle photo upload (compressed by Telegram).
    Recommend sending as document for better quality.
    """
    caption = (message.caption or "").strip()
    # If caption contains description, save it
    if not await _apply_caption_description(message, state):
        return
    if caption:
        await message.answer(
            f"✅ Описание сохранено: <i>{html.quote(caption)}</i>\n"
            f"Используем его в генерации.",
            parse_mode="HTML",
        )
    
    await message.answer(
        "💡 <b>Совет:</b> Для лучшего качества отправьте фото как документ (файл).\n\n"
        "Обрабатываем загруженное фото...",
        parse_mode="HTML",
    )
    
    # Get largest photo size
    photo = message.photo[-1]
    
    # Download photo
    await _process_uploaded_file(message, state, bot, photo.file_id, photo.file_unique_id)


@router.message(
    OrderStates.awaiting_photo,
    F.document
)
async def receive_document(message: Message, state: FSMContext, bot: Bot) -> None:
    """Handle document upload (original quality)."""
    document = message.document
    caption = (message.caption or "").strip()
    
    # If caption contains description, save it
    if not await _apply_caption_description(message, state):
        return
    if caption:
        await message.answer(
            f"✅ Описание сохранено: <i>{html.quote(caption)}</i>\n"
            f"Используем его в генерации.",
            parse_mode="HTML",
        )
    
    # Check if it's an image
    mime_type = document.mime_type or ""
    if not mime_type.startswith("image/"):
        await message.answer(
            "⚠️ Пожалуйста, загрузите изображение (JPG, PNG, WEBP).",
            parse_mode="HTML",
        )
        return
    
    # Check file size
    if document.file_size > 10 * 1024 * 1024:  # 10 MB
        await message.answer(
            "⚠️ Файл слишком большой (максимум 10 МБ).",
            parse_mode="HTML",
        )
        return
    
    await message.answer(Messages.PHOTO_RECEIVED, parse_mode="HTML")
    
    await _process_uploaded_file(
        message, state, bot,
        document.file_id,
        document.file_unique_id,
        document.file_name,
    )


async def _process_uploaded_file(
    message: Message,
    state: FSMContext,
    bot: Bot,
    file_id: str,
    file_unique_id: str,
    original_filename: str = None,
) -> None:
    """
    Process uploaded file - download and forward to generation.
    
    Implements idempotency via:
    - FSM state checks (fast, but may be stale)
    - Database-level checks (authoritative)
    - File uniqueness checks (prevent same photo re-upload)
    """
    
    # ===== IDEMPOTENCY CHECK 1: FSM State (fast) =====
    data = await state.get_data()
    order_id = data.get("order_id")
    
    # Check if generation is already in progress or completed for this order
    if data.get("generation_started") and not data.get("generation_completed"):
        await message.answer(
            "⏳ Генерация уже запущена. Пожалуйста, дождитесь завершения.",
            parse_mode="HTML",
        )
        return
    
    if data.get("generation_completed"):
        await message.answer(
            "✅ Генерация для этого заказа уже завершена.\n"
            "Для нового заказа начните с /start",
            parse_mode="HTML",
        )
        return
    
    # ===== IDEMPOTENCY CHECK 2: Database (authoritative) =====
    if order_id and not order_id.startswith("temp_"):
        # Check if generation is in progress via DB
        if await is_generation_in_progress(order_id):
            logger.warning(f"Upload rejected: generation in progress for order {order_id}")
            await message.answer(
                "⏳ Генерация уже запущена. Пожалуйста, дождитесь завершения.",
                parse_mode="HTML",
            )
            return
        
        # Check if archive already exists (completed order)
        archive_key = await get_order_archive_key(order_id)
        if archive_key:
            logger.warning(f"Upload rejected: order {order_id} already has archive {archive_key}")
            await message.answer(
                "✅ Генерация для этого заказа уже завершена.\n"
                "Для нового заказа начните с /start",
                parse_mode="HTML",
            )
            # Update FSM state to reflect completion
            await state.update_data(generation_completed=True)
            return
    
    # ===== IDEMPOTENCY CHECK 3: File uniqueness =====
    # Check for duplicate file upload (same file_unique_id)
    last_file_unique_id = data.get("source_file_unique_id")
    if last_file_unique_id == file_unique_id:
        await message.answer(
            "⚠️ Это фото уже загружено. Отправьте другое фото или дождитесь завершения генерации.",
            parse_mode="HTML",
        )
        return
    
    # Mark that we're processing this file
    await state.update_data(
        upload_processing=True,
        source_file_unique_id=file_unique_id,
    )
    # =============================
    
    await state.set_state(OrderStates.validating_photo)
    
    # Download file
    file = await bot.get_file(file_id)
    
    # Create temp file
    suffix = Path(original_filename).suffix if original_filename else ".jpg"
    if not suffix:
        suffix = ".jpg"
    
    temp_dir = tempfile.mkdtemp(prefix="nano_banan_")
    temp_path = Path(temp_dir) / f"source{suffix}"
    
    try:
        await bot.download_file(file.file_path, temp_path)
        
        # Collect basic image info (non-blocking for generation)
        image_info = validator.get_image_info(temp_path)
        width = image_info.get("width") if isinstance(image_info, dict) else None
        height = image_info.get("height") if isinstance(image_info, dict) else None
        file_size_kb = image_info.get("file_size_kb") if isinstance(image_info, dict) else None
        
        info_parts = []
        if width and height:
            info_parts.append(f"📐 Размер: {width}×{height} px")
        if file_size_kb is not None:
            info_parts.append(f"📁 Файл: {file_size_kb:.1f} КБ")
        
        info_text = "\n".join(info_parts)
        
        await message.answer(
            "✅ Фото получено! Начинаю генерацию...",
            parse_mode="HTML",
        )
        if info_text:
            await message.answer(info_text, parse_mode="HTML")
        
        # Save file info to state
        await state.update_data(
            source_file_path=str(temp_path),
            source_temp_dir=temp_dir,
            source_file_id=file_id,
            source_file_unique_id=file_unique_id,
            image_width=width or 0,
            image_height=height or 0,
        )
        
        # Trigger generation
        from handlers.generation import start_generation
        await start_generation(message, state, bot)
        
    except Exception as e:
        logger.error(f"Error processing uploaded file: {e}")
        await state.set_state(OrderStates.awaiting_photo)
        
        # Reset upload processing flag on error
        await state.update_data(upload_processing=False)
        
        await message.answer(
            Messages.ERROR_GENERAL,
            reply_markup=get_validation_retry_keyboard(),
            parse_mode="HTML",
        )
        
        _cleanup_temp(temp_dir)


@router.callback_query(F.data == "retry_upload")
async def retry_upload(callback: CallbackQuery, state: FSMContext) -> None:
    """Retry photo upload after validation failure."""
    await state.set_state(OrderStates.awaiting_photo)
    
    await callback.message.edit_text(
        Messages.UPLOAD_PHOTO,
        parse_mode="HTML",
    )
    
    await callback.answer()


def _cleanup_temp(temp_dir: str) -> None:
    """Clean up temporary directory."""
    try:
        import shutil
        if os.path.exists(temp_dir):
            shutil.rmtree(temp_dir)
    except Exception as e:
        logger.warning(f"Failed to cleanup temp dir {temp_dir}: {e}")


async def _apply_caption_description(message: Message, state: FSMContext) -> bool:
    """
    Save caption as description if provided.
    
    Returns:
        bool: True if processing can continue, False if validation failed.
    """
    caption = (message.caption or "").strip()
    if not caption:
        return True
    
    if len(caption) > 500:
        await message.answer(
            "⚠️ Описание слишком длинное (максимум 500 символов). "
            "Попробуйте сократить.",
            parse_mode="HTML",
        )
        return False
    
    await state.update_data(product_description=caption)
    return True

