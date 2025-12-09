"""
Image generation handler for Nano Banan Pro bot.
Handles AI-powered image generation and delivery.

Enhanced with:
- Distributed tracing by order_id
- Sentry error tracking
- Structured logging
"""

import asyncio
import logging
import os
import shutil
from pathlib import Path
from typing import Optional

from aiogram import Router, F, Bot
from aiogram.types import Message, CallbackQuery, FSInputFile
from aiogram.fsm.context import FSMContext

from config import settings
from data.constants import (
    Messages,
    MARKETPLACES,
    PACKAGES,
    get_marketplace_spec,
    MarketplaceName,
)
from handlers.keyboards import get_result_keyboard, get_feedback_keyboard
from handlers.states import OrderStates
from services.ai_service import GeminiAIService, GenerationResult
from services.image_processor import ImageProcessor
from services.storage import StorageService, schedule_deletion_after_download
from services.database import (
    update_order_status,
    acquire_generation_lock,
    release_generation_lock,
    get_order_archive_key,
    is_generation_in_progress,
    database,
)
from services.queue import generation_queue, GenerationContext, QueuePriority
from services.tracing import (
    tracing,
    trace_context,
    traced,
    SpanKind,
    SpanStatus,
    log_with_trace,
)

logger = logging.getLogger(__name__)
router = Router(name="generation")

# Initialize services
image_processor = ImageProcessor()
storage_service = StorageService()


async def _notify_queue_position(message: Message, position: int, total: int) -> None:
    """Send queue position update to user."""
    try:
        await message.answer(
            f"⏳ <b>Очередь генерации</b>\n\n"
            f"Ваша позиция: <b>{position}</b> из {total}\n"
            f"Ожидайте, генерация начнётся автоматически...",
            parse_mode="HTML",
        )
    except Exception as e:
        logger.warning(f"Failed to send queue position update: {e}")


async def _deliver_existing_archive(
    message: Message,
    state: FSMContext,
    bot: Bot,
    archive_key: str,
    data: dict,
) -> None:
    """
    Deliver existing archive to user instead of regenerating.
    Called when idempotency check finds completed generation.
    """
    user_id = message.from_user.id
    
    try:
        # Get download URL for existing archive
        download_url = await storage_service.get_download_url(archive_key)
        
        # Get order info for display
        order = await database.get_order(data.get("order_id", ""))
        photo_count = order.get("photo_count", 10) if order else 10
        marketplace_display = data.get("marketplace_display", "маркетплейс")
        
        # Send completion message with existing archive
        await message.answer(
            f"✅ <b>Ваш заказ уже готов!</b>\n\n"
            f"📦 Изображений: {photo_count}\n"
            f"📎 Скачать: {download_url}\n\n"
            f"<i>Архив был создан ранее для этого заказа.</i>",
            parse_mode="HTML",
        )
        
        # Send ZIP file directly if using local storage
        if settings.s3.use_local:
            zip_path = storage_service.get_local_path(archive_key)
            if zip_path.exists():
                await bot.send_document(
                    chat_id=message.chat.id,
                    document=FSInputFile(zip_path),
                    caption="📁 Ваш архив с фотографиями (из предыдущей генерации)",
                )
        
        # Mark as completed in state
        await state.update_data(
            generation_started=True,
            generation_completed=True,
            delivery_storage_key=archive_key,
            delivery_download_url=download_url,
        )
        
        await state.set_state(OrderStates.completed)
        
        logger.info(f"Delivered existing archive {archive_key} to user {user_id}")
        
    except Exception as e:
        logger.error(f"Failed to deliver existing archive {archive_key}: {e}")
        await message.answer(
            "⚠️ Не удалось получить ранее созданный архив.\n"
            "Попробуйте начать новый заказ с /start",
            parse_mode="HTML",
        )


async def start_generation(message: Message, state: FSMContext, bot: Bot) -> None:
    """
    Start the image generation process.
    Called after successful photo validation.
    
    Implements idempotency via database-level locking:
    - Checks for existing archive (completed generation)
    - Acquires generation lock in database
    - Prevents concurrent generation for same order
    """
    # Get state data first for idempotency check
    data = await state.get_data()
    user_id = message.from_user.id
    order_id = data.get("order_id", f"temp_{user_id}_{int(asyncio.get_event_loop().time())}")
    marketplace_key = data.get("marketplace")
    package_key = data.get("package")
    
    # ===== CREATE TRACE CONTEXT =====
    # All operations for this generation will be tracked under this trace
    async with trace_context(
        order_id=order_id,
        user_id=user_id,
        marketplace=marketplace_key,
        package=package_key,
    ) as trace:
        log_with_trace("info", f"Starting generation for order {order_id}")
        
        # ===== IDEMPOTENCY CHECK 1: FSM State =====
        # Quick check via FSM state (may be stale, but fast)
        if data.get("generation_started"):
            if data.get("generation_completed"):
                log_with_trace("warning", "Generation already completed (FSM), skipping")
                await message.answer(
                    "✅ Генерация для этого заказа уже завершена.\n"
                    "Результаты были отправлены ранее.",
                    parse_mode="HTML",
                )
            else:
                log_with_trace("warning", "Generation already in progress (FSM), skipping")
                await message.answer(
                    "⏳ Генерация уже запущена. Пожалуйста, дождитесь завершения.",
                    parse_mode="HTML",
                )
            return
        
        # ===== IDEMPOTENCY CHECK 2: Check for existing archive =====
        # If archive already exists, deliver it instead of regenerating
        if order_id and not order_id.startswith("temp_"):
            existing_archive = await get_order_archive_key(order_id)
            if existing_archive:
                log_with_trace(
                    "info",
                    f"Found existing archive for order {order_id}: {existing_archive}"
                )
                await _deliver_existing_archive(message, state, bot, existing_archive, data)
                return
        
        # ===== IDEMPOTENCY CHECK 3: Database-level lock =====
        # This is the authoritative check - prevents race conditions
        if order_id and not order_id.startswith("temp_"):
            lock_acquired = await acquire_generation_lock(order_id)
            if not lock_acquired:
                # Check if it's in progress or completed
                if await is_generation_in_progress(order_id):
                    log_with_trace("warning", "Generation already in progress (DB), skipping")
                    await message.answer(
                        "⏳ Генерация уже запущена. Пожалуйста, дождитесь завершения.",
                        parse_mode="HTML",
                    )
                else:
                    log_with_trace("warning", "Generation lock not acquired (DB), order may be completed")
                    # Try to get the archive
                    archive_key = await get_order_archive_key(order_id)
                    if archive_key:
                        await _deliver_existing_archive(message, state, bot, archive_key, data)
                    else:
                        await message.answer(
                            "✅ Этот заказ уже обработан.\n"
                            "Для нового заказа начните с /start",
                            parse_mode="HTML",
                        )
                return
            
            log_with_trace("info", f"Generation lock acquired for order {order_id}")
        
        # Mark generation as started in FSM state
        await state.update_data(generation_started=True)
        # =============================
        
        await state.set_state(OrderStates.generating)
        
        photo_count = data.get("photo_count", 10)
        source_file_path = data.get("source_file_path")
        product_description = data.get("product_description")
        
        # Get marketplace spec
        marketplace_spec = get_marketplace_spec(marketplace_key)
        if not marketplace_spec:
            log_with_trace("error", f"Invalid marketplace: {marketplace_key}")
            await state.update_data(generation_started=False)
            await message.answer(Messages.ERROR_GENERAL, parse_mode="HTML")
            return
        
        # ===== QUEUE / RATE LIMITING =====
        # Track if we sent queue notification to avoid spam
        queue_notified = False
        
        async def on_queue_position(position: int, total: int) -> None:
            nonlocal queue_notified
            if not queue_notified:
                log_with_trace("info", f"User queued at position {position}/{total}")
                await _notify_queue_position(message, position, total)
                queue_notified = True
        
        # Start queue span
        tracing.start_span("queue_wait", SpanKind.SYSTEM, order_id=order_id)
        
        # Determine queue priority based on package (premium packages get higher priority)
        queue_priority = QueuePriority.NORMAL
        if package_key == "premium":
            queue_priority = QueuePriority.HIGH
        elif package_key == "pro":
            queue_priority = QueuePriority.NORMAL
        else:  # basic
            queue_priority = QueuePriority.NORMAL
        
        # Try to acquire generation slot with priority
        async with GenerationContext(
            user_id,
            order_id,
            priority=queue_priority,
            on_position_update=on_queue_position,
            metadata={
                "package": package_key,
                "marketplace": marketplace_key,
            },
        ) as ctx:
            tracing.finish_span(
                SpanStatus.OK if ctx.acquired else SpanStatus.CANCELLED,
                None if ctx.acquired else ctx.message,
            )
            
            if not ctx.acquired:
                # Failed to get slot (queue full, timeout, etc.)
                log_with_trace("warning", f"Queue acquisition failed: {ctx.message}")
                await state.update_data(generation_started=False)
                await state.set_state(OrderStates.awaiting_photo)
                await message.answer(
                    f"⚠️ {ctx.message}\n\n"
                    "Вы можете попробовать снова через несколько минут.",
                    parse_mode="HTML",
                )
                return
            
            # Got the slot, proceed with generation
            log_with_trace("info", "Generation slot acquired")
            
            if queue_notified:
                await message.answer(
                    "✅ Ваша очередь подошла! Начинаю генерацию...",
                    parse_mode="HTML",
                )
            
            # Send generation started message
            await message.answer(
                Messages.GENERATION_STARTED.format(
                    count=photo_count,
                    marketplace=marketplace_spec.display_name,
                ),
                parse_mode="HTML",
            )
            
            # Track if generation succeeded for lock release
            generation_success = False
            archive_storage_key = None
            
            try:
                # Start generation span
                tracing.start_span(
                    "generate_images",
                    SpanKind.GENERATION,
                    order_id=order_id,
                    photo_count=photo_count,
                    marketplace=marketplace_key,
                )
                
                # Initialize AI service
                ai_service = GeminiAIService()
                
                # Generate images
                results = await _generate_with_progress(
                    message,
                    ai_service,
                    source_file_path,
                    package_key,
                    marketplace_spec,
                    product_description,
                )
                
                successful_count = sum(1 for r in results if r.success)
                tracing.finish_span(SpanStatus.OK)
                log_with_trace(
                    "info",
                    f"Generated {successful_count}/{len(results)} images",
                )
                
                # Process and adapt images for marketplace
                tracing.start_span("process_images", SpanKind.SYSTEM)
                processed_images = await _process_generated_images(
                    results,
                    marketplace_spec,
                )
                tracing.finish_span(SpanStatus.OK)
                
                # Create archive and deliver
                tracing.start_span("deliver_results", SpanKind.STORAGE)
                archive_storage_key = await _deliver_results(
                    message,
                    state,
                    bot,
                    processed_images,
                    marketplace_spec,
                    data,
                )
                tracing.finish_span(SpanStatus.OK)
                
                generation_success = True
                log_with_trace("info", f"Order {order_id} completed successfully")
                
            except Exception as e:
                # Record error in trace
                tracing.record_error(e, "generation", trace, order_id=order_id)
                
                logger.error(f"Generation failed: {e}")
                await message.answer(
                    f"❌ Ошибка генерации: {str(e)}\n\n"
                    "Пожалуйста, попробуйте ещё раз или обратитесь в поддержку.",
                    parse_mode="HTML",
                )
                # Reset generation flag on error to allow retry
                await state.update_data(generation_started=False)
                await state.set_state(OrderStates.awaiting_photo)
            
            finally:
                # ===== RELEASE DATABASE LOCK =====
                # Always release the lock, recording success/failure
                if order_id and not order_id.startswith("temp_"):
                    await release_generation_lock(
                        order_id,
                        success=generation_success,
                        archive_storage_key=archive_storage_key,
                    )
                    log_with_trace(
                        "info",
                        f"Released generation lock for order {order_id} (success={generation_success})"
                    )
                # =================================
                
                # Cleanup temp files
                temp_dir = data.get("source_temp_dir")
                if temp_dir and os.path.exists(temp_dir):
                    try:
                        shutil.rmtree(temp_dir)
                    except Exception as e:
                        logger.warning(f"Failed to cleanup temp dir: {e}")


async def _generate_with_progress(
    message: Message,
    ai_service: GeminiAIService,
    source_file_path: str,
    package_key: str,
    marketplace_spec,
    product_description: Optional[str],
) -> list[GenerationResult]:
    """Generate images with real-time progress updates."""
    package = PACKAGES.get(package_key)
    total_count = package.photo_count if package else 10
    
    # Get user_id for error tracking
    user_id = message.from_user.id if message.from_user else None
    
    # Build initial progress message with plan
    from data.constants import PHOTO_DISTRIBUTIONS
    distribution = PHOTO_DISTRIBUTIONS.get(package_key)
    
    plan_parts = []
    if distribution:
        if distribution.white_background > 0:
            plan_parts.append(f"• белый фон: {distribution.white_background}")
        if distribution.lifestyle > 0:
            plan_parts.append(f"• lifestyle: {distribution.lifestyle}")
        if distribution.detail_macro > 0:
            plan_parts.append(f"• детали: {distribution.detail_macro}")
    
    plan_text = "\n".join(plan_parts) if plan_parts else f"• {total_count} фото"
    
    initial_text = (
        f"🔄 <b>Генерация изображений</b>\n\n"
        f"📋 <b>План:</b>\n{plan_text}\n\n"
        f"⏳ Подготовка к генерации..."
    )
    
    progress_message = await message.answer(initial_text, parse_mode="HTML")
    
    # Track state for progress updates
    completed_count = 0
    completed_types: dict[str, int] = {"белый фон": 0, "lifestyle": 0, "детали": 0}
    last_update_text = initial_text
    
    async def update_progress(current: int, total: int, stage: str, status: str) -> None:
        """Update progress message before/after each generated image."""
        nonlocal last_update_text, completed_count, completed_types
        
        # Build progress bar
        filled = "▓" * completed_count
        empty = "░" * (total - completed_count)
        progress_bar = f"[{filled}{empty}]"
        
        # Build status line based on what's happening
        if status == "starting":
            # About to generate this image
            status_emoji = "⏳"
            status_text = f"Генерирую: <b>{stage}</b> ({current + 1} из {total})..."
        elif status == "completed":
            # Just finished successfully
            completed_count = current
            completed_types[stage] = completed_types.get(stage, 0) + 1
            status_emoji = "✅"
            status_text = f"Готово: <b>{stage}</b> ({current}/{total})"
        else:  # failed
            completed_count = current  # Still counts as processed
            status_emoji = "⚠️"
            status_text = f"Ошибка: {stage} ({current}/{total})"
        
        # Build completed summary
        completed_parts = []
        for type_name, count in completed_types.items():
            if count > 0:
                completed_parts.append(f"✅ {type_name}: {count}")
        completed_summary = "\n".join(completed_parts) if completed_parts else ""
        
        # Format full message
        new_text = (
            f"🔄 <b>Генерация изображений</b>\n\n"
            f"📊 Прогресс: {completed_count}/{total}\n"
            f"{progress_bar}\n\n"
            f"{status_emoji} {status_text}"
        )
        
        if completed_summary and status != "starting":
            new_text += f"\n\n<b>Готово:</b>\n{completed_summary}"
        
        # Only update if text changed (avoid Telegram API errors)
        if new_text != last_update_text:
            try:
                await progress_message.edit_text(new_text, parse_mode="HTML")
                last_update_text = new_text
                logger.info(f"Progress updated: {completed_count}/{total} - {status} ({stage})")
            except Exception as e:
                # Log at info level to see if rate limiting is happening
                logger.info(f"Progress update skipped: {e}")
    
    # Generate all photos with progress callback
    results = await ai_service.generate_product_photos(
        source_image_path=source_file_path,
        package_name=package_key,
        marketplace_spec=marketplace_spec,
        product_description=product_description,
        user_id=user_id,
        progress_callback=update_progress,
    )
    
    # Final progress update
    successful_count = sum(1 for r in results if r.success)
    failed_count = total_count - successful_count
    
    # Build final completed summary
    final_parts = []
    for type_name, count in completed_types.items():
        if count > 0:
            final_parts.append(f"✅ {type_name}: {count}")
    final_summary = "\n".join(final_parts) if final_parts else ""
    
    if failed_count > 0:
        final_text = (
            f"🎉 <b>Генерация завершена!</b>\n\n"
            f"📊 Результат: {successful_count}/{total_count}\n"
            f"⚠️ Не удалось сгенерировать: {failed_count}\n\n"
            f"<b>Создано:</b>\n{final_summary}"
        )
    else:
        final_text = (
            f"🎉 <b>Генерация завершена!</b>\n\n"
            f"📊 Результат: {successful_count}/{total_count} ✅\n\n"
            f"<b>Создано:</b>\n{final_summary}"
        )
    
    try:
        await progress_message.edit_text(final_text, parse_mode="HTML")
    except Exception:
        pass  # Ignore final update errors
    
    return results


async def _process_generated_images(
    results: list[GenerationResult],
    marketplace_spec,
) -> list[tuple[str, bytes]]:
    """Process and adapt generated images for marketplace."""
    processed_images = []
    
    for i, result in enumerate(results):
        if not result.success or not result.image_bytes:
            continue
        
        # Create filename
        filename = f"{result.generation_type}_{i+1:02d}.jpg"
        
        # Add to list (already in correct format from AI service)
        processed_images.append((filename, result.image_bytes))
    
    return processed_images


async def _deliver_results(
    message: Message,
    state: FSMContext,
    bot: Bot,
    images: list[tuple[str, bytes]],
    marketplace_spec,
    data: dict,
) -> Optional[str]:
    """
    Deliver generated images to user.
    
    Returns:
        Storage key for the archive (for idempotency tracking)
    """
    await state.set_state(OrderStates.delivering)
    
    user_id = message.from_user.id
    
    if not images:
        await message.answer(
            "⚠️ Не удалось сгенерировать изображения. "
            "Пожалуйста, попробуйте с другим фото.",
            parse_mode="HTML",
        )
        await state.set_state(OrderStates.awaiting_photo)
        return None
    
    # Get order_id for archive naming
    order_id = data.get("order_id")
    
    # Create metadata
    metadata = {
        "user_id": user_id,
        "order_id": order_id,
        "marketplace": marketplace_spec.name,
        "package": data.get("package"),
        "photo_count": len(images),
        "product_description": data.get("product_description"),
    }
    
    # Create and upload archive
    storage_key, download_url = await storage_service.create_user_archive(
        user_id=user_id,
        image_files=images,
        metadata=metadata,
        order_id=order_id,  # Pass order_id for idempotent naming
    )
    
    # Send completion message
    await message.answer(
        Messages.GENERATION_COMPLETE.format(
            count=len(images),
            marketplace=marketplace_spec.display_name,
            cloud_link=download_url,
        ),
        parse_mode="HTML",
    )
    
    # Send ZIP file directly if using local storage
    if settings.s3.use_local:
        zip_path = storage_service.get_local_path(storage_key)
        if zip_path.exists():
            await bot.send_document(
                chat_id=message.chat.id,
                document=FSInputFile(zip_path),
                caption="📁 Ваш архив с фотографиями",
            )
    
    # Schedule deletion after download (privacy - don't keep files longer than needed)
    # Note: Regular cleanup also runs based on retention_days setting
    delete_delay = settings.s3.delete_after_download_minutes
    if delete_delay > 0:
        await schedule_deletion_after_download(storage_key, delay_seconds=delete_delay * 60)
        logger.info(f"Scheduled deletion of {storage_key} in {delete_delay} minutes")
    
    # Send preview gallery (first 5 images)
    preview_count = min(5, len(images))
    if preview_count > 0:
        await message.answer("📸 <b>Превью:</b>", parse_mode="HTML")
        
        from aiogram.types import BufferedInputFile
        
        for filename, image_bytes in images[:preview_count]:
            try:
                input_file = BufferedInputFile(image_bytes, filename=filename)
                await bot.send_photo(
                    chat_id=message.chat.id,
                    photo=input_file,
                    caption=filename,
                )
                await asyncio.sleep(0.3)  # Prevent flooding
            except Exception as e:
                logger.warning(f"Failed to send preview {filename}: {e}")
    
    # Save delivery info and mark generation as completed
    await state.update_data(
        delivery_storage_key=storage_key,
        delivery_download_url=download_url,
        delivered_count=len(images),
        generation_completed=True,  # Mark as completed to prevent duplicates
    )
    
    # Note: Order status is updated via release_generation_lock in finally block
    logger.info(f"Order {order_id} results delivered, archive: {storage_key}")
    
    # Request feedback
    await state.set_state(OrderStates.awaiting_feedback)
    
    await message.answer(
        Messages.FEEDBACK_REQUEST,
        reply_markup=get_feedback_keyboard(),
        parse_mode="HTML",
    )
    
    return storage_key

