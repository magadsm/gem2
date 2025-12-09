"""
Constants and specifications for Nano Banan Pro.
Contains marketplace specs, pricing packages, and validation thresholds.
"""

from dataclasses import dataclass
from typing import Optional
from enum import Enum


class MarketplaceName(str, Enum):
    """Supported marketplaces."""
    WILDBERRIES = "wildberries"
    OZON = "ozon"
    YANDEX_MARKET = "yandex_market"
    AVITO = "avito"


@dataclass(frozen=True)
class MarketplaceSpec:
    """Marketplace image specifications."""
    
    name: str
    display_name: str
    ratio: tuple[int, int]  # width:height
    target_width: int
    target_height: int
    max_file_size_mb: int
    background_types: list[str]
    description: str


@dataclass(frozen=True)
class Package:
    """Pricing package."""
    
    name: str
    display_name: str
    photo_count: int
    price_rub: int
    description: str
    features: list[str]


# Marketplace Specifications
MARKETPLACES: dict[str, MarketplaceSpec] = {
    MarketplaceName.WILDBERRIES: MarketplaceSpec(
        name="wildberries",
        display_name="Wildberries",
        ratio=(3, 4),
        target_width=900,
        target_height=1200,
        max_file_size_mb=10,
        background_types=["white", "lifestyle"],
        description="Вертикальный формат 3:4, белый или стилизованный фон"
    ),
    MarketplaceName.OZON: MarketplaceSpec(
        name="ozon",
        display_name="Ozon",
        ratio=(3, 4),
        target_width=900,
        target_height=1200,
        max_file_size_mb=10,
        background_types=["white", "grey", "lifestyle"],
        description="Формат 3:4, допускается серый/белый/lifestyle фон"
    ),
    MarketplaceName.YANDEX_MARKET: MarketplaceSpec(
        name="yandex_market",
        display_name="Яндекс.Маркет",
        ratio=(3, 4),  # Primary ratio
        target_width=1080,
        target_height=1440,
        max_file_size_mb=10,
        background_types=["white", "lifestyle"],
        description="Формат 3:4 или 1:1, высокое разрешение"
    ),
    MarketplaceName.AVITO: MarketplaceSpec(
        name="avito",
        display_name="Avito",
        ratio=(4, 3),  # Horizontal
        target_width=1600,
        target_height=1200,
        max_file_size_mb=10,
        background_types=["white", "lifestyle", "natural"],
        description="Горизонтальный формат 4:3"
    ),
}


# Pricing Packages
PACKAGES: dict[str, Package] = {
    "basic": Package(
        name="basic",
        display_name="Базовый",
        photo_count=1,
        price_rub=500,
        description="Идеально для начала продаж",
        features=[
            "1 фото на белом фоне",
            "Адаптация под маркетплейс",
        ]
    ),
    "pro": Package(
        name="pro",
        display_name="Профи",
        photo_count=2,
        price_rub=750,
        description="Оптимальный выбор для роста",
        features=[
            "1 фото на белом фоне",
            "1 lifestyle фото",
            "Адаптация под маркетплейс",
            "Приоритетная генерация",
        ]
    ),
    "premium": Package(
        name="premium",
        display_name="Премиум",
        photo_count=3,
        price_rub=1250,
        description="Максимум для профессионалов",
        features=[
            "1 фото на белом фоне",
            "1 lifestyle фото",
            "1 детальное фото",
            "Адаптация под маркетплейс",
            "Приоритетная генерация",
            "Дополнительные ракурсы",
        ]
    ),
}


# Validation Thresholds
class ValidationThresholds:
    """Image validation thresholds."""
    
    MIN_RESOLUTION: int = 500  # Minimum pixels on any side
    MAX_FILE_SIZE_MB: int = 10
    MIN_FILE_SIZE_KB: int = 0  # Ограничение убрано (было 100)
    BLUR_THRESHOLD: float = 50.0  # Laplacian variance threshold
    MIN_BRIGHTNESS: float = 0.1  # Minimum mean brightness (0-1)
    MAX_BRIGHTNESS: float = 0.9  # Maximum mean brightness (0-1)
    ALLOWED_FORMATS: tuple[str, ...] = (".jpg", ".jpeg", ".png", ".webp")


# Generation Photo Types Distribution
@dataclass(frozen=True)
class PhotoDistribution:
    """Photo type distribution for a package."""
    
    white_background: int
    lifestyle: int
    detail_macro: int


PHOTO_DISTRIBUTIONS: dict[str, PhotoDistribution] = {
    "basic": PhotoDistribution(white_background=1, lifestyle=0, detail_macro=0),
    "pro": PhotoDistribution(white_background=1, lifestyle=1, detail_macro=0),
    "premium": PhotoDistribution(white_background=1, lifestyle=1, detail_macro=1),
}


# Bot Messages (Russian)
class Messages:
    """User-facing messages in Russian."""
    
    WELCOME = """
🍌 <b>Добро пожаловать в Nano Banan Pro!</b>

Я помогу создать профессиональные фотографии товаров для маркетплейсов.

<b>Как это работает:</b>
1️⃣ Выберите маркетплейс
2️⃣ Выберите пакет фотографий
3️⃣ Оплатите заказ
4️⃣ Загрузите фото товара
5️⃣ Получите готовый набор!

Нажмите кнопку ниже, чтобы начать 👇
"""
    
    SELECT_MARKETPLACE = """
🏪 <b>Выберите маркетплейс</b>

Фотографии будут адаптированы под требования выбранной площадки.
"""
    
    MARKETPLACE_SELECTED = "✅ Выбран маркетплейс: <b>{marketplace}</b>"
    
    SELECT_PACKAGE = """
📦 <b>Выберите пакет</b>

{packages_info}
"""
    
    PACKAGE_SELECTED = "✅ Выбран пакет: <b>{package}</b> ({count} фото, {price} ₽)"
    
    PAYMENT_INVOICE = """
💳 <b>Оплата заказа</b>

Маркетплейс: {marketplace}
Пакет: {package}
Количество фото: {count}

<b>Сумма к оплате: {price} ₽</b>
"""
    
    PAYMENT_SUCCESS = """
✅ <b>Оплата успешна!</b>

Теперь загрузите фотографию вашего товара.
"""
    
    UPLOAD_PHOTO = """
📸 <b>Загрузите фото товара</b>

<b>Требования к фото:</b>
• Разрешение: минимум 500×500 px
• Формат: JPG, PNG, WEBP
• Размер: до 10 МБ
• Фото должно быть чётким, без размытия

💡 <i>Совет: отправьте фото как документ для сохранения качества</i>

Также вы можете добавить текстовое описание товара (опционально).
"""
    
    PHOTO_RECEIVED = "📥 Фото получено! Начинаем генерацию..."
    
    VALIDATION_FAILED = """
❌ <b>Фото не прошло проверку</b>

{error}

Пожалуйста, загрузите другое фото.
"""
    
    VALIDATION_SUCCESS = "✅ Фото загружено!"
    
    GENERATION_STARTED = """
⏳ <b>Генерация началась...</b>

Создаём {count} профессиональных фотографий для {marketplace}.

Это займёт несколько минут. Мы уведомим вас, когда всё будет готово!
"""
    
    GENERATION_PROGRESS = "🔄 Генерация: {current}/{total} фото..."
    
    GENERATION_COMPLETE = """
🎉 <b>Генерация завершена!</b>

✅ Создано {count} фотографий для {marketplace}

📁 Архив с фотографиями готов к скачиванию.
☁️ Ссылка на облако: {cloud_link}

Спасибо за использование Nano Banan Pro! 🍌
"""
    
    FEEDBACK_REQUEST = """
⭐ <b>Оцените качество</b>

Насколько вы довольны результатом? Ваш отзыв поможет нам стать лучше!
"""
    
    FEEDBACK_THANKS = "🙏 Спасибо за оценку! Будем рады видеть вас снова!"
    
    ERROR_GENERAL = "❌ Произошла ошибка. Пожалуйста, попробуйте позже или обратитесь в поддержку."
    
    CANCEL = "❌ Операция отменена. Используйте /start для начала."


# Validation Error Messages
class ValidationErrors:
    """Validation error messages."""
    
    RESOLUTION_TOO_LOW = "Разрешение слишком низкое (минимум 500×500 px)"
    IMAGE_TOO_BLURRY = "Изображение слишком размытое"
    TOO_DARK = "Изображение слишком тёмное"
    TOO_BRIGHT = "Изображение слишком яркое (пересвечено)"
    FILE_TOO_SMALL = "Файл слишком маленький"  # Не используется
    FILE_TOO_LARGE = "Файл слишком большой (максимум 10 МБ)"
    INVALID_FORMAT = "Неподдерживаемый формат. Используйте JPG, PNG или WEBP"


def get_marketplace_spec(name: str) -> Optional[MarketplaceSpec]:
    """Get marketplace specification by name."""
    return MARKETPLACES.get(name) or MARKETPLACES.get(MarketplaceName(name))


def get_package_by_name(name: str) -> Optional[Package]:
    """Get package by name."""
    return PACKAGES.get(name)


def format_packages_info() -> str:
    """Format packages information for display."""
    lines = []
    for pkg in PACKAGES.values():
        features_text = "\n".join(f"   • {f}" for f in pkg.features[:3])
        lines.append(
            f"<b>{pkg.display_name}</b> — {pkg.photo_count} фото, {pkg.price_rub} ₽\n"
            f"{features_text}"
        )
    return "\n\n".join(lines)
