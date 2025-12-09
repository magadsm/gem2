"""
Admin handler for Nano Banan Pro bot.
Provides admin panel functionality including statistics, broadcast, and observability.
"""

import asyncio
import logging
from datetime import datetime

from aiogram import Router, F, Bot
from aiogram.types import Message, CallbackQuery
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext

from config import settings
from handlers.states import AdminStates
from services.database import database, get_statistics
from services.storage import storage as storage_service, get_cleanup_stats
from services.queue import generation_queue
from services.health import check_health, get_health_message
from services.metrics import metrics, get_metrics_summary

logger = logging.getLogger(__name__)
router = Router(name="admin")


def is_admin(user_id: int) -> bool:
    """Check if user is an admin."""
    return user_id in settings.bot.admin_ids


@router.message(Command("admin"))
async def admin_command(message: Message, state: FSMContext) -> None:
    """Handle /admin command - show admin panel."""
    user_id = message.from_user.id
    
    if not is_admin(user_id):
        await message.answer("❌ У вас нет доступа к админ-панели.")
        logger.warning(f"Unauthorized admin access attempt by user {user_id}")
        return
    
    # Clear any existing state
    await state.clear()
    
    # Get queue status for display
    queue_status = generation_queue.get_status()
    
    admin_text = f"""
🔐 <b>Админ-панель</b>

👤 Ваш ID: <code>{user_id}</code>
📅 Время: {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}

<b>📊 Статистика:</b>
/admin - Эта панель
/stats - Статистика бота

<b>📢 Рассылка:</b>
/broadcast - Рассылка сообщений

<b>📁 Хранилище:</b>
/storage - Статистика хранилища
/cleanup - Запустить очистку
/delete_user_data &lt;id&gt; - Удалить данные пользователя

<b>🚦 Очередь генерации:</b>
/queue - Статус очереди
• Активных: {queue_status['active_generations']}/{queue_status['max_concurrent']}
• В очереди: {queue_status['queue_length']}/{queue_status['max_queue_size']}

<b>🔍 Наблюдаемость:</b>
/health - Статус системы
/metrics - Метрики производительности
/traces &lt;order_id&gt; - Информация о трейсе

<b>⚙️ Настройки бота:</b>
• Хранилище: {'локальное' if settings.s3.use_local else 'S3'}
• Хранение файлов: {settings.s3.retention_days} дней
• Авто-очистка: {'✅' if settings.s3.auto_cleanup else '❌'}
• Платежи: {'✅' if settings.payment.provider_token else '❌ тест'}
• Gemini API: {'✅' if settings.gemini.api_key else '❌'}
• Sentry: {'✅' if settings.observability.sentry_enabled else '❌'}
• Трейсинг: {'✅' if settings.observability.tracing_enabled else '❌'}
"""
    
    await message.answer(admin_text, parse_mode="HTML")
    logger.info(f"Admin panel accessed by user {user_id}")


@router.message(Command("stats"))
async def stats_command(message: Message) -> None:
    """Handle /stats command - show bot statistics."""
    user_id = message.from_user.id
    
    if not is_admin(user_id):
        await message.answer("❌ У вас нет доступа к этой команде.")
        return
    
    # Get statistics from database
    stats = await get_statistics()
    
    # Format marketplace statistics
    mp_lines = []
    if stats.marketplace_stats:
        for mp, count in sorted(stats.marketplace_stats.items(), key=lambda x: x[1], reverse=True):
            mp_display = {
                "wildberries": "Wildberries",
                "ozon": "Ozon",
                "yandex_market": "Яндекс.Маркет",
                "avito": "Avito",
            }.get(mp, mp)
            mp_lines.append(f"   • {mp_display}: {count} заказов")
    else:
        mp_lines.append("   • Пока нет данных")
    
    marketplace_info = "\n".join(mp_lines)
    
    stats_text = f"""
📊 <b>Статистика бота</b>

👥 <b>Пользователи:</b>
   • Всего: {stats.total_users}
   • Активных сегодня: {stats.active_users_today}

📦 <b>Заказы:</b>
   • Всего заказов: {stats.total_orders}
   • Завершённых: {stats.completed_orders}

💰 <b>Финансы:</b>
   • Общая сумма: {stats.total_revenue:,} ₽

🏪 <b>Популярные маркетплейсы:</b>
{marketplace_info}

📅 Обновлено: {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
"""
    
    await message.answer(stats_text, parse_mode="HTML")
    logger.info(f"Statistics viewed by admin {user_id}")


@router.message(Command("broadcast"))
async def broadcast_command(message: Message, state: FSMContext) -> None:
    """Handle /broadcast command - start broadcast message."""
    user_id = message.from_user.id
    
    if not is_admin(user_id):
        await message.answer("❌ У вас нет доступа к этой команде.")
        return
    
    # Set state to composing broadcast
    await state.set_state(AdminStates.composing_broadcast)
    
    broadcast_text = """
📢 <b>Рассылка сообщений</b>

Отправьте текст сообщения для рассылки всем пользователям.

<b>Поддерживаемые форматы:</b>
• Текст (с HTML-форматированием)
• Фото с подписью

<i>Для отмены используйте /cancel</i>
"""
    
    await message.answer(broadcast_text, parse_mode="HTML")
    logger.info(f"Broadcast started by admin {user_id}")


@router.message(AdminStates.composing_broadcast, F.text)
async def receive_broadcast_text(message: Message, state: FSMContext) -> None:
    """Receive broadcast text message."""
    user_id = message.from_user.id
    
    if not is_admin(user_id):
        await state.clear()
        return
    
    # Handle cancel
    if message.text.startswith("/cancel"):
        await state.clear()
        await message.answer("❌ Рассылка отменена.")
        return
    
    # Save broadcast text
    await state.update_data(
        broadcast_text=message.text,
        broadcast_type="text",
    )
    await state.set_state(AdminStates.confirming_broadcast)
    
    # Get user count for preview
    user_ids = await database.get_active_user_ids()
    
    confirm_text = f"""
📢 <b>Предпросмотр рассылки</b>

<b>Текст сообщения:</b>
{message.text}

<b>Получателей:</b> {len(user_ids)} пользователей

Отправить рассылку?
• Напишите <b>ДА</b> для подтверждения
• Напишите <b>/cancel</b> для отмены
"""
    
    await message.answer(confirm_text, parse_mode="HTML")


@router.message(AdminStates.composing_broadcast, F.photo)
async def receive_broadcast_photo(message: Message, state: FSMContext) -> None:
    """Receive broadcast photo message."""
    user_id = message.from_user.id
    
    if not is_admin(user_id):
        await state.clear()
        return
    
    # Get the largest photo
    photo = message.photo[-1]
    
    # Save broadcast data
    await state.update_data(
        broadcast_photo_id=photo.file_id,
        broadcast_text=message.caption or "",
        broadcast_type="photo",
    )
    await state.set_state(AdminStates.confirming_broadcast)
    
    # Get user count for preview
    user_ids = await database.get_active_user_ids()
    
    confirm_text = f"""
📢 <b>Предпросмотр рассылки</b>

<b>Тип:</b> Фото с подписью
<b>Подпись:</b> {message.caption or "(без подписи)"}

<b>Получателей:</b> {len(user_ids)} пользователей

Отправить рассылку?
• Напишите <b>ДА</b> для подтверждения
• Напишите <b>/cancel</b> для отмены
"""
    
    await message.answer(confirm_text, parse_mode="HTML")


@router.message(AdminStates.confirming_broadcast)
async def confirm_broadcast(message: Message, state: FSMContext, bot: Bot) -> None:
    """Confirm and send broadcast."""
    user_id = message.from_user.id
    
    if not is_admin(user_id):
        await state.clear()
        return
    
    # Handle cancel
    if message.text.lower() == "/cancel" or message.text.lower() == "нет":
        await state.clear()
        await message.answer("❌ Рассылка отменена.")
        return
    
    # Check confirmation
    if message.text.lower() not in ["да", "yes", "ок", "ok"]:
        await message.answer(
            "⚠️ Напишите <b>ДА</b> для подтверждения или <b>/cancel</b> для отмены.",
            parse_mode="HTML",
        )
        return
    
    # Get broadcast data
    data = await state.get_data()
    broadcast_type = data.get("broadcast_type")
    broadcast_text = data.get("broadcast_text", "")
    broadcast_photo_id = data.get("broadcast_photo_id")
    
    # Clear state before sending
    await state.clear()
    
    # Get all user IDs
    user_ids = await database.get_active_user_ids()
    
    if not user_ids:
        await message.answer("⚠️ Нет пользователей для рассылки.")
        return
    
    # Start sending
    await message.answer(f"⏳ Начинаю рассылку {len(user_ids)} пользователям...")
    
    success_count = 0
    failed_count = 0
    blocked_count = 0
    
    for target_user_id in user_ids:
        try:
            if broadcast_type == "photo" and broadcast_photo_id:
                await bot.send_photo(
                    chat_id=target_user_id,
                    photo=broadcast_photo_id,
                    caption=broadcast_text,
                    parse_mode="HTML",
                )
            else:
                await bot.send_message(
                    chat_id=target_user_id,
                    text=broadcast_text,
                    parse_mode="HTML",
                )
            
            success_count += 1
            
            # Small delay to avoid rate limits
            await asyncio.sleep(0.05)
            
        except Exception as e:
            error_msg = str(e).lower()
            if "blocked" in error_msg or "deactivated" in error_msg:
                blocked_count += 1
                # Mark user as blocked
                await database.set_user_blocked(target_user_id, True)
            else:
                failed_count += 1
                logger.error(f"Failed to send broadcast to {target_user_id}: {e}")
    
    # Send results
    result_text = f"""
✅ <b>Рассылка завершена!</b>

📊 <b>Результаты:</b>
   • Успешно: {success_count}
   • Заблокировали бота: {blocked_count}
   • Ошибки: {failed_count}
   • Всего: {len(user_ids)}
"""
    
    await message.answer(result_text, parse_mode="HTML")
    logger.info(f"Broadcast completed by admin {user_id}: {success_count} success, {blocked_count} blocked, {failed_count} failed")


@router.message(Command("cancel"), AdminStates.composing_broadcast)
@router.message(Command("cancel"), AdminStates.confirming_broadcast)
async def cancel_broadcast(message: Message, state: FSMContext) -> None:
    """Cancel broadcast operation."""
    await state.clear()
    await message.answer("❌ Рассылка отменена.")


# ==================== STORAGE MANAGEMENT ====================

@router.message(Command("storage"))
async def storage_command(message: Message) -> None:
    """Handle /storage command - show storage statistics."""
    user_id = message.from_user.id
    
    if not is_admin(user_id):
        await message.answer("❌ У вас нет доступа к этой команде.")
        return
    
    await message.answer("⏳ Получаю статистику хранилища...")
    
    try:
        stats = await storage_service.get_storage_stats()
        cleanup_stats = get_cleanup_stats()
        
        # Determine cleanup method for display
        if stats['storage_type'] == 's3' and settings.s3.use_lifecycle_policy:
            cleanup_method = "S3 Lifecycle Policy ✓"
            cleanup_status = "⚙️ через политику S3"
        else:
            cleanup_status = '✅ включена' if settings.s3.auto_cleanup else '❌ выключена'
            cleanup_method = f"Бот (каждые {settings.s3.cleanup_interval_hours} ч.)"
        
        # Format cleanup history
        if cleanup_stats["last_cleanup_time"]:
            last_cleanup_info = (
                f"• Последняя очистка: {cleanup_stats['last_cleanup_time_str']}\n"
                f"• Прошло времени: {cleanup_stats['hours_since_cleanup']} ч.\n"
                f"• Удалено в прошлый раз: {cleanup_stats['last_cleanup_deleted']} файлов\n"
                f"• Всего очисток: {cleanup_stats['total_cleanups']}\n"
                f"• Всего удалено файлов: {cleanup_stats['total_deleted']}"
            )
        else:
            last_cleanup_info = "• Очистка ещё не выполнялась"
        
        storage_text = f"""
📁 <b>Статистика хранилища</b>

<b>Тип:</b> {stats['storage_type'].upper()}
<b>Файлов:</b> {stats['total_files']}
<b>Размер:</b> {stats['total_size_mb']} MB
<b>Пользователей с файлами:</b> {stats['users_count']}

<b>Политика хранения:</b>
• Срок хранения: {settings.s3.retention_days} дней
• Авто-очистка: {cleanup_status}
• Метод очистки: {cleanup_method}

<b>📊 История очисток:</b>
{last_cleanup_info}

<b>Команды:</b>
• /cleanup — Запустить очистку вручную
• /delete_user_data &lt;user_id&gt; — Удалить данные пользователя

📅 {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
"""
        await message.answer(storage_text, parse_mode="HTML")
        
    except Exception as e:
        logger.error(f"Failed to get storage stats: {e}")
        await message.answer(f"❌ Ошибка получения статистики: {e}")


@router.message(Command("cleanup"))
async def cleanup_command(message: Message) -> None:
    """Handle /cleanup command - run manual storage cleanup."""
    user_id = message.from_user.id
    
    if not is_admin(user_id):
        await message.answer("❌ У вас нет доступа к этой команде.")
        return
    
    await message.answer(
        f"🗑️ Запускаю очистку файлов старше {settings.s3.retention_days} дней...\n"
        f"(временные файлы: старше 1 дня)"
    )
    
    try:
        results = await storage_service.run_cleanup()
        cleanup_stats = get_cleanup_stats()
        
        if results.get("skipped_s3_lifecycle"):
            result_text = """
⚙️ <b>Очистка через S3 Lifecycle Policy</b>

Включена очистка через политики жизненного цикла S3.
Удаление старых файлов происходит автоматически на стороне S3.

<b>Как настроить S3 Lifecycle Policy:</b>
1. Откройте бакет в консоли S3
2. Management → Lifecycle rules → Create rule
3. Prefix: <code>users/</code>
4. Expiration: установите количество дней
5. Также создайте правило для <code>temp/</code> (1 день)

ℹ️ Рекомендуется для production - работает даже когда бот выключен.
"""
        else:
            result_text = f"""
🗑️ <b>Очистка завершена</b>

<b>Результат:</b>
• Удалено файлов: {results['deleted_files']}
• Время очистки: {results.get('cleanup_time', 'N/A')}

<b>Всего за всё время:</b>
• Очисток выполнено: {cleanup_stats['total_cleanups']}
• Файлов удалено: {cleanup_stats['total_deleted']}

"""
            if results["errors"]:
                result_text += "<b>⚠️ Ошибки:</b>\n"
                for error in results["errors"][:5]:  # Show first 5 errors
                    result_text += f"• {error}\n"
            else:
                result_text += "✅ Без ошибок"
        
        await message.answer(result_text, parse_mode="HTML")
        logger.info(f"Manual cleanup by admin {user_id}: {results['deleted_files']} files deleted")
        
    except Exception as e:
        logger.error(f"Manual cleanup failed: {e}")
        await message.answer(f"❌ Ошибка очистки: {e}")


@router.message(Command("delete_user_data"))
async def delete_user_data_command(message: Message) -> None:
    """Handle /delete_user_data <user_id> - delete all data for a user (GDPR)."""
    user_id = message.from_user.id
    
    if not is_admin(user_id):
        await message.answer("❌ У вас нет доступа к этой команде.")
        return
    
    # Parse target user ID
    parts = message.text.split()
    if len(parts) < 2:
        await message.answer(
            "⚠️ <b>Использование:</b>\n"
            "/delete_user_data &lt;user_id&gt;\n\n"
            "Например: /delete_user_data 123456789",
            parse_mode="HTML",
        )
        return
    
    try:
        target_user_id = int(parts[1])
    except ValueError:
        await message.answer("❌ Неверный формат user_id. Укажите число.")
        return
    
    await message.answer(f"🗑️ Удаляю данные пользователя {target_user_id}...")
    
    try:
        # Delete from storage
        deleted_files = await storage_service.delete_user_data(target_user_id)
        
        # Also delete from database (user record, orders, etc.)
        await database.delete_user_data(target_user_id)
        
        result_text = f"""
🗑️ <b>Данные пользователя удалены</b>

<b>User ID:</b> <code>{target_user_id}</code>
<b>Удалено файлов:</b> {deleted_files}
<b>Записи из БД:</b> удалены

✅ GDPR-запрос выполнен
📅 {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
"""
        await message.answer(result_text, parse_mode="HTML")
        logger.info(f"User data deleted by admin {user_id}: target={target_user_id}, files={deleted_files}")
        
    except Exception as e:
        logger.error(f"Failed to delete user data for {target_user_id}: {e}")
        await message.answer(f"❌ Ошибка удаления данных: {e}")


# ==================== QUEUE MANAGEMENT ====================

@router.message(Command("queue"))
async def queue_command(message: Message) -> None:
    """Handle /queue command - show generation queue status."""
    user_id = message.from_user.id
    
    if not is_admin(user_id):
        await message.answer("❌ У вас нет доступа к этой команде.")
        return
    
    status = generation_queue.get_status()
    stats = status["stats"]
    metrics = status.get("metrics", {})
    
    # Format active users
    active_users_str = ", ".join(
        f"<code>{uid}</code>" for uid in status["active_users"]
    ) if status["active_users"] else "нет"
    
    # Format queue by priority
    priority_str = ""
    if status.get("queue_by_priority"):
        priority_parts = [f"{p}: {c}" for p, c in status["queue_by_priority"].items()]
        priority_str = f"\n• По приоритетам: {', '.join(priority_parts)}"
    
    # Shutdown status
    shutdown_str = "⚠️ <b>ОСТАНОВКА</b>" if status.get("shutting_down") else ""
    
    queue_text = f"""
🚦 <b>Очередь генерации</b> {shutdown_str}

<b>Текущее состояние:</b>
• Активных генераций: {status['active_generations']}/{status['max_concurrent']}
• В очереди: {status['queue_length']}/{status['max_queue_size']}{priority_str}
• Активные пользователи: {active_users_str}

<b>Статистика (с запуска):</b>
• Обработано: {stats['total_processed']}
• Поставлено в очередь: {stats['total_queued']}
• Отклонено (очередь полна): {stats['total_rejected']}
• Таймаутов: {stats['total_timeouts']}

<b>Метрики производительности:</b>
• Среднее время ожидания: {metrics.get('avg_wait_time_ms', 0):.0f} мс
• Макс. время ожидания: {metrics.get('max_wait_time_ms', 0):.0f} мс
• Среднее время обработки: {metrics.get('avg_processing_time_ms', 0):.0f} мс
• Отменено: {metrics.get('total_cancelled', 0)}

<b>Лимиты:</b>
• Глобальный лимит: {settings.generation.max_concurrent_global}
• Лимит на пользователя: {settings.generation.max_concurrent_per_user}
• Лимит API запросов: {settings.generation.max_api_concurrent}
• Макс. размер очереди: {settings.generation.max_queue_size}
• Таймаут очереди: {settings.generation.queue_timeout_seconds} сек.
• Кулдаун пользователя: {settings.generation.user_cooldown_seconds} сек.

<b>Команды:</b>
• /queue_metrics — Детальные метрики
• /queue_shutdown — Graceful shutdown

📅 {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
"""
    
    await message.answer(queue_text, parse_mode="HTML")
    logger.info(f"Queue status viewed by admin {user_id}")


@router.message(Command("queue_metrics"))
async def queue_metrics_command(message: Message) -> None:
    """Handle /queue_metrics command - show detailed queue and API metrics."""
    user_id = message.from_user.id
    
    if not is_admin(user_id):
        await message.answer("❌ У вас нет доступа к этой команде.")
        return
    
    # Get queue metrics
    queue_status = generation_queue.get_status()
    queue_metrics = queue_status.get("metrics", {})
    
    # Try to get API concurrency metrics
    api_metrics = {}
    try:
        from services.ai_service import api_concurrency
        api_metrics = await api_concurrency.get_stats()
    except Exception as e:
        api_metrics = {"error": str(e)}
    
    # Format processed by priority
    priority_breakdown = ""
    if queue_metrics.get("processed_by_priority"):
        parts = [f"  • {p}: {c}" for p, c in queue_metrics["processed_by_priority"].items()]
        priority_breakdown = "\n".join(parts) if parts else "  нет данных"
    else:
        priority_breakdown = "  нет данных"
    
    metrics_text = f"""
📊 <b>Детальные метрики очередей</b>

<b>🚦 Очередь генерации:</b>
• Всего обработано: {queue_metrics.get('total_processed', 0)}
• Поставлено в очередь: {queue_metrics.get('total_queued', 0)}
• Отклонено: {queue_metrics.get('total_rejected', 0)}
• Таймаутов: {queue_metrics.get('total_timeouts', 0)}
• Отменено: {queue_metrics.get('total_cancelled', 0)}

<b>⏱ Время ожидания в очереди:</b>
• Среднее: {queue_metrics.get('avg_wait_time_ms', 0):.0f} мс
• Максимальное: {queue_metrics.get('max_wait_time_ms', 0):.0f} мс

<b>⏱ Время обработки:</b>
• Среднее: {queue_metrics.get('avg_processing_time_ms', 0):.0f} мс
• Максимальное: {queue_metrics.get('max_processing_time_ms', 0):.0f} мс

<b>📈 По приоритетам:</b>
{priority_breakdown}

<b>🔌 API Concurrency:</b>
"""
    
    if api_metrics.get("error"):
        metrics_text += f"• Ошибка: {api_metrics['error']}"
    else:
        metrics_text += f"""• Макс. параллельных: {api_metrics.get('max_concurrent', 'N/A')}
• Активных сейчас: {api_metrics.get('active_requests', 'N/A')}
• Свободных слотов: {api_metrics.get('available_slots', 'N/A')}
• Пик нагрузки: {api_metrics.get('peak_concurrent', 'N/A')}
• Всего запросов: {api_metrics.get('total_requests', 'N/A')}
• Ошибок 429: {api_metrics.get('errors_429', 'N/A')}
• Других ошибок: {api_metrics.get('errors_other', 'N/A')}
• Среднее ожидание слота: {api_metrics.get('avg_wait_time_ms', 0):.0f} мс
• Среднее время API: {api_metrics.get('avg_api_time_ms', 0):.0f} мс"""
    
    metrics_text += f"""

📅 {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
"""
    
    await message.answer(metrics_text, parse_mode="HTML")
    logger.info(f"Queue metrics viewed by admin {user_id}")


@router.message(Command("queue_shutdown"))
async def queue_shutdown_command(message: Message) -> None:
    """Handle /queue_shutdown command - initiate graceful shutdown of generation queue."""
    user_id = message.from_user.id
    
    if not is_admin(user_id):
        await message.answer("❌ У вас нет доступа к этой команде.")
        return
    
    # Check current status first
    status = generation_queue.get_status()
    
    if status.get("shutting_down"):
        await message.answer(
            "⚠️ <b>Очередь уже в режиме остановки</b>\n\n"
            f"Активных генераций: {status['active_generations']}\n"
            "Дождитесь завершения или перезапустите бота.",
            parse_mode="HTML",
        )
        return
    
    await message.answer(
        f"⏳ <b>Начинаю graceful shutdown...</b>\n\n"
        f"• В очереди: {status['queue_length']} (будут отменены)\n"
        f"• Активных: {status['active_generations']} (ждём завершения)\n"
        f"• Таймаут: {settings.generation.shutdown_timeout_seconds} сек.",
        parse_mode="HTML",
    )
    
    # Run shutdown
    try:
        result = await generation_queue.shutdown(
            timeout=settings.generation.shutdown_timeout_seconds
        )
        
        result_text = f"""
✅ <b>Graceful shutdown завершён</b>

<b>Результат:</b>
• Отменено в очереди: {result['cancelled_queued']}
• Было активных: {result['active_at_shutdown']}
• Осталось активных: {result['remaining_active']}
• Время остановки: {result['shutdown_time_seconds']} сек.

⚠️ <b>Очередь остановлена!</b>
Новые генерации не принимаются.
Для возобновления работы перезапустите бота.

📅 {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
"""
        await message.answer(result_text, parse_mode="HTML")
        logger.warning(f"Queue shutdown by admin {user_id}: {result}")
        
    except Exception as e:
        logger.error(f"Queue shutdown failed: {e}")
        await message.answer(f"❌ Ошибка при остановке: {e}")


# ==================== OBSERVABILITY COMMANDS ====================

@router.message(Command("health"))
async def health_command(message: Message) -> None:
    """Handle /health command - show system health status."""
    user_id = message.from_user.id
    
    if not is_admin(user_id):
        await message.answer("❌ У вас нет доступа к этой команде.")
        return
    
    await message.answer("🔍 Проверяю состояние системы...")
    
    try:
        health_msg = await get_health_message()
        await message.answer(health_msg, parse_mode="HTML")
        logger.info(f"Health check by admin {user_id}")
    except Exception as e:
        logger.error(f"Health check failed: {e}")
        await message.answer(f"❌ Ошибка проверки: {e}")


@router.message(Command("metrics"))
async def metrics_command(message: Message) -> None:
    """Handle /metrics command - show performance metrics."""
    user_id = message.from_user.id
    
    if not is_admin(user_id):
        await message.answer("❌ У вас нет доступа к этой команде.")
        return
    
    try:
        summary = get_metrics_summary()
        
        handlers = summary.get("handlers", {})
        generation = summary.get("generation", {})
        queue_metrics = summary.get("queue", {})
        
        # Format percentiles nicely
        def fmt_ms(val):
            if val is None:
                return "—"
            return f"{val:.0f}ms"
        
        metrics_text = f"""
📈 <b>Метрики производительности</b>

<b>🔄 Обработчики:</b>
• Всего запросов: {handlers.get('total_requests', 0):,}
• Ошибок: {handlers.get('total_errors', 0):,}
• Error rate: {handlers.get('error_rate', 0):.2f}%
• Среднее время: {fmt_ms(handlers.get('avg_duration_ms'))}
• P95: {fmt_ms(handlers.get('p95_duration_ms'))}

<b>🎨 Генерация:</b>
• Всего генераций: {generation.get('total', 0):,}
• Ошибок: {generation.get('errors', 0):,}
• Среднее время: {fmt_ms(generation.get('avg_duration_ms'))}
• P95: {fmt_ms(generation.get('p95_duration_ms'))}

<b>🚦 Очередь:</b>
• Текущий размер: {queue_metrics.get('current_size', 0)}
• Активных генераций: {queue_metrics.get('active_generations', 0)}
• Среднее ожидание: {fmt_ms(queue_metrics.get('avg_wait_time_ms'))}

<b>⚠️ Ошибки квоты:</b> {summary.get('quota_errors', 0)}
<b>👥 Активных пользователей:</b> {summary.get('active_users_count', 0)}
<b>🔴 Ошибок за час:</b> {summary.get('recent_errors_1h', 0)}

📅 {summary.get('timestamp', datetime.now().isoformat())[:19]}
"""
        await message.answer(metrics_text, parse_mode="HTML")
        logger.info(f"Metrics viewed by admin {user_id}")
        
    except Exception as e:
        logger.error(f"Failed to get metrics: {e}")
        await message.answer(f"❌ Ошибка получения метрик: {e}")


@router.message(Command("traces"))
async def traces_command(message: Message) -> None:
    """Handle /traces <order_id> command - show trace information for an order."""
    user_id = message.from_user.id
    
    if not is_admin(user_id):
        await message.answer("❌ У вас нет доступа к этой команде.")
        return
    
    # Parse order_id from command
    parts = message.text.split()
    if len(parts) < 2:
        await message.answer(
            "⚠️ <b>Использование:</b>\n"
            "/traces &lt;order_id&gt;\n\n"
            "Например: /traces order_123456",
            parse_mode="HTML",
        )
        return
    
    order_id = parts[1]
    
    try:
        from services.tracing import tracing
        
        trace = tracing.get_trace_by_order(order_id)
        
        if not trace:
            await message.answer(
                f"❌ Трейс для заказа <code>{order_id}</code> не найден.\n\n"
                "Возможно, трейс уже был очищен или заказ не существует.",
                parse_mode="HTML",
            )
            return
        
        # Format trace information
        summary = trace.get_summary()
        
        # Format spans
        span_lines = []
        for span in trace.spans[-10:]:  # Last 10 spans
            status_emoji = "✅" if span.status.value == "ok" else "❌"
            duration = f" ({span.duration_ms:.0f}ms)" if span.duration_ms else ""
            span_lines.append(f"   {status_emoji} {span.name}{duration}")
        
        spans_text = "\n".join(span_lines) if span_lines else "   нет"
        
        trace_text = f"""
🔍 <b>Трейс заказа</b>

<b>Order ID:</b> <code>{trace.order_id}</code>
<b>Trace ID:</b> <code>{trace.trace_id[:16]}...</code>
<b>User ID:</b> <code>{trace.user_id}</code>
<b>Marketplace:</b> {trace.marketplace or "—"}
<b>Package:</b> {trace.package or "—"}
<b>Создан:</b> {trace.created_at[:19]}

<b>Статистика:</b>
• Операций: {summary.get('span_count', 0)}
• Есть ошибки: {'да' if summary.get('has_errors') else 'нет'}
• Общее время: {summary.get('total_duration_ms', 0):.0f}ms

<b>Последние операции:</b>
{spans_text}
"""
        await message.answer(trace_text, parse_mode="HTML")
        logger.info(f"Trace {order_id} viewed by admin {user_id}")
        
    except Exception as e:
        logger.error(f"Failed to get trace for {order_id}: {e}")
        await message.answer(f"❌ Ошибка получения трейса: {e}")
