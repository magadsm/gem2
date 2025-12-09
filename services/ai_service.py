"""
AI Service for image generation using Google Gemini and Nano Banana Pro.
Handles product photo generation with various styles.

Uses:
- Google Gen AI SDK (google-genai) for text analysis and native image generation
- FAL.AI Nano Banana Pro for image generation (alternative)

Supports two image generation backends:
1. Native Google (Imagen 3.0 / Gemini Image) - USE_GOOGLE_IMAGE_NATIVE=true
2. FAL.AI Nano Banana Pro - USE_GOOGLE_IMAGE_NATIVE=false (default)

Concurrency Control:
- Global semaphore limits concurrent API requests to external AI services
- Prevents 429 rate limit errors and protects against API overload
- Configurable via GEN_MAX_API_CONCURRENT setting
"""

import asyncio
import base64
import io
import logging
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Literal, Optional, Awaitable, TYPE_CHECKING

if TYPE_CHECKING:
    from typing import TypeAlias

# Progress callback signature: (current, total, stage, status)
# status: "starting" = about to generate, "completed" = just finished
ProgressCallback: "TypeAlias" = Callable[[int, int, str, str], Awaitable[None]]

import httpx
from PIL import Image

try:
    from google import genai
    from google.genai import types
    GENAI_AVAILABLE = True
except ImportError:
    GENAI_AVAILABLE = False
    genai = None
    types = None

try:
    import fal_client
    FAL_CLIENT_AVAILABLE = True
except ImportError:
    FAL_CLIENT_AVAILABLE = False
    fal_client = None

from config import settings
from data.constants import PHOTO_DISTRIBUTIONS, PhotoDistribution, MarketplaceSpec

logger = logging.getLogger(__name__)


# =============================================================================
# GLOBAL API CONCURRENCY CONTROL
# =============================================================================

class APIConcurrencyController:
    """
    Controls concurrent API requests to external AI services.
    
    Uses semaphore to limit parallel requests and prevent:
    - 429 Too Many Requests errors
    - API rate limit violations
    - Resource exhaustion
    
    Also tracks statistics for monitoring.
    """
    
    _instance = None
    _lock = asyncio.Lock()
    
    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance
    
    def __init__(self):
        if self._initialized:
            return
        
        # Get max concurrent from config (default 2 - conservative for API limits)
        self.max_concurrent = getattr(settings.generation, 'max_api_concurrent', 2)
        self._semaphore: Optional[asyncio.Semaphore] = None
        
        # Statistics
        self._stats = {
            "total_requests": 0,
            "active_requests": 0,
            "peak_concurrent": 0,
            "total_wait_time_ms": 0,
            "total_api_time_ms": 0,
            "errors_429": 0,
            "errors_other": 0,
        }
        self._stats_lock = asyncio.Lock()
        
        self._initialized = True
        logger.info(f"🔒 API concurrency controller initialized: max_concurrent={self.max_concurrent}")
    
    @property
    def semaphore(self) -> asyncio.Semaphore:
        """Lazy-initialize semaphore (must be done in event loop)."""
        if self._semaphore is None:
            self._semaphore = asyncio.Semaphore(self.max_concurrent)
        return self._semaphore
    
    async def acquire(self) -> float:
        """
        Acquire API slot. Returns wait time in milliseconds.
        """
        start_wait = time.monotonic()
        await self.semaphore.acquire()
        wait_time_ms = (time.monotonic() - start_wait) * 1000
        
        async with self._stats_lock:
            self._stats["total_requests"] += 1
            self._stats["active_requests"] += 1
            self._stats["total_wait_time_ms"] += wait_time_ms
            if self._stats["active_requests"] > self._stats["peak_concurrent"]:
                self._stats["peak_concurrent"] = self._stats["active_requests"]
        
        if wait_time_ms > 100:  # Log if waited more than 100ms
            logger.debug(f"🔒 API slot acquired after {wait_time_ms:.1f}ms wait")
        
        return wait_time_ms
    
    async def release(self, api_time_ms: float = 0, error_type: Optional[str] = None) -> None:
        """
        Release API slot.
        
        Args:
            api_time_ms: Time spent in API call (milliseconds)
            error_type: "429" for rate limit, "other" for other errors, None for success
        """
        self.semaphore.release()
        
        async with self._stats_lock:
            self._stats["active_requests"] -= 1
            self._stats["total_api_time_ms"] += api_time_ms
            if error_type == "429":
                self._stats["errors_429"] += 1
            elif error_type == "other":
                self._stats["errors_other"] += 1
    
    async def get_stats(self) -> dict:
        """Get concurrency statistics."""
        async with self._stats_lock:
            stats = self._stats.copy()
        
        stats["max_concurrent"] = self.max_concurrent
        stats["available_slots"] = self.max_concurrent - stats["active_requests"]
        
        # Calculate averages
        if stats["total_requests"] > 0:
            stats["avg_wait_time_ms"] = stats["total_wait_time_ms"] / stats["total_requests"]
            stats["avg_api_time_ms"] = stats["total_api_time_ms"] / stats["total_requests"]
        else:
            stats["avg_wait_time_ms"] = 0
            stats["avg_api_time_ms"] = 0
        
        return stats
    
    def reset_stats(self) -> None:
        """Reset statistics (for testing/monitoring intervals)."""
        self._stats = {
            "total_requests": 0,
            "active_requests": self._stats["active_requests"],  # Keep current active
            "peak_concurrent": self._stats["active_requests"],
            "total_wait_time_ms": 0,
            "total_api_time_ms": 0,
            "errors_429": 0,
            "errors_other": 0,
        }


# Global instance
api_concurrency = APIConcurrencyController()


class APISlot:
    """
    Context manager for API slot acquisition.
    
    Usage:
        async with APISlot() as slot:
            # Make API call
            result = await api.generate(...)
        # Slot automatically released
    """
    
    def __init__(self):
        self.wait_time_ms = 0.0
        self.start_time = 0.0
        self.error_type: Optional[str] = None
    
    async def __aenter__(self):
        self.wait_time_ms = await api_concurrency.acquire()
        self.start_time = time.monotonic()
        return self
    
    async def __aexit__(self, exc_type, exc_val, exc_tb):
        api_time_ms = (time.monotonic() - self.start_time) * 1000
        
        # Detect error type from exception
        error_type = None
        if exc_type is not None:
            error_str = str(exc_val) if exc_val else ""
            if "429" in error_str or "RESOURCE_EXHAUSTED" in error_str:
                error_type = "429"
            else:
                error_type = "other"
        
        await api_concurrency.release(api_time_ms, error_type)
        return False  # Don't suppress exceptions


# =============================================================================
# ERROR TYPES
# =============================================================================

# Error types for special handling
class QuotaExceededError(Exception):
    """Raised when API quota is exceeded."""
    def __init__(self, message: str, retry_delay: float = 30.0, model: str = ""):
        super().__init__(message)
        self.retry_delay = retry_delay
        self.model = model
        self.original_message = message


def parse_retry_delay(error_message: str) -> float:
    """Parse retry delay from error message."""
    # Try to extract "Please retry in X.XXs" or "retryDelay': 'Xs'"
    patterns = [
        r"retry in (\d+\.?\d*)s",
        r"retryDelay['\"]:\s*['\"](\d+)s",
        r"(\d+\.?\d*)\s*seconds?",
    ]
    
    for pattern in patterns:
        match = re.search(pattern, error_message, re.IGNORECASE)
        if match:
            return float(match.group(1))
    
    # Default retry delay
    return 30.0


@dataclass
class GenerationResult:
    """Result of image generation."""
    
    success: bool
    image: Optional[Image.Image] = None
    image_bytes: Optional[bytes] = None
    error_message: Optional[str] = None
    generation_type: str = ""
    prompt_used: str = ""


class GeminiAIService:
    """
    AI service for generating product images using Google Gemini and Nano Banana Pro.
    
    Uses:
    - Google Gen AI SDK for text analysis and prompt enhancement
    - FAL.AI Nano Banana Pro for image generation
    
    Supports:
    - White background product shots
    - Lifestyle/contextual shots
    - Detail/macro shots
    """
    
    # Generation type prompts
    STYLE_PROMPTS = {
        "white_background": """
Create a professional e-commerce product photograph with the following requirements:
- Pure white background (#FFFFFF)
- Product centered in frame
- Soft, even lighting with no harsh shadows
- High-end commercial photography style
- Product takes up 70-80% of the frame
- Clean, minimalist presentation
- Professional studio lighting setup
- Sharp focus on the entire product
""",
        "lifestyle": """
Create a lifestyle product photograph showing the product in use or in context:
- Natural, aesthetically pleasing environment
- Product integrated into a realistic scene
- Warm, inviting lighting
- Modern interior or outdoor setting as appropriate
- Product should be the clear focal point
- High-quality editorial style photography
- Subtle depth of field to highlight the product
""",
        "detail_macro": """
Create a detailed close-up/macro photograph of the product:
- Focus on texture, material quality, and craftsmanship
- Extreme close-up showing fine details
- Professional macro photography style
- Highlight unique features and quality
- Sharp focus with artistic blur on non-essential areas
- Showcase premium materials and construction
""",
    }
    
    def __init__(self, api_key: Optional[str] = None):
        """
        Initialize Gemini AI service.
        
        Args:
            api_key: Google API key (uses config if not provided)
        """
        if not GENAI_AVAILABLE:
            raise RuntimeError("google-genai package not installed. Install with: pip install google-genai")
        
        self.api_key = api_key or settings.gemini.api_key
        if not self.api_key:
            raise ValueError("Gemini API key not configured")
        
        # Initialize the client with API key
        self.client = genai.Client(api_key=self.api_key)
        
        # Model names from config
        self.text_model = settings.gemini.model_name  # gemini-2.5-flash for text analysis
        self.image_model = settings.gemini.image_model  # gemini-3-pro-image-preview (Nano Banana Pro)
        self.image_size = settings.gemini.image_size  # 1K or 2K
        
        logger.info(f"🎨 Using Gemini Image Generation: {self.image_model} (Nano Banana Pro)")
        logger.info(f"📐 Image size: {self.image_size}")
    
    async def generate_product_photos(
        self,
        source_image_path: str | Path,
        package_name: str,
        marketplace_spec: MarketplaceSpec,
        product_description: Optional[str] = None,
        category: Optional[str] = None,
        user_id: Optional[int] = None,
        progress_callback: Optional[Callable[[int, int, str, str], Awaitable[None]]] = None,
    ) -> list[GenerationResult]:
        """
        Generate a full set of product photos based on package.
        
        Args:
            source_image_path: Path to source product image
            package_name: Package name (basic, pro, premium)
            marketplace_spec: Target marketplace specifications
            product_description: Optional product description
            category: Optional product category
            user_id: User ID for error tracking
            progress_callback: Async callback(current, total, stage, status) called before/after each image
                               status: "starting" | "completed" | "failed"
            
        Returns:
            List of GenerationResult objects
        """
        distribution = PHOTO_DISTRIBUTIONS.get(package_name)
        if not distribution:
            distribution = PHOTO_DISTRIBUTIONS["basic"]
        
        results = []
        total_count = distribution.white_background + distribution.lifestyle + distribution.detail_macro
        current_count = 0
        
        # Generate white background shots
        if distribution.white_background > 0:
            white_bg_results = await self._generate_batch(
                source_image_path,
                "white_background",
                distribution.white_background,
                marketplace_spec,
                product_description,
                category,
                user_id,
                progress_callback,
                current_count,
                total_count,
            )
            results.extend(white_bg_results)
            current_count += distribution.white_background
        
        # Generate lifestyle shots
        if distribution.lifestyle > 0:
            lifestyle_results = await self._generate_batch(
                source_image_path,
                "lifestyle",
                distribution.lifestyle,
                marketplace_spec,
                product_description,
                category,
                user_id,
                progress_callback,
                current_count,
                total_count,
            )
            results.extend(lifestyle_results)
            current_count += distribution.lifestyle
        
        # Generate detail/macro shots
        if distribution.detail_macro > 0:
            detail_results = await self._generate_batch(
                source_image_path,
                "detail_macro",
                distribution.detail_macro,
                marketplace_spec,
                product_description,
                category,
                user_id,
                progress_callback,
                current_count,
                total_count,
            )
            results.extend(detail_results)
        
        return results
    
    async def _generate_batch(
        self,
        source_image_path: str | Path,
        generation_type: Literal["white_background", "lifestyle", "detail_macro"],
        count: int,
        marketplace_spec: MarketplaceSpec,
        product_description: Optional[str] = None,
        category: Optional[str] = None,
        user_id: Optional[int] = None,
        progress_callback: Optional[Callable[[int, int, str, str], Awaitable[None]]] = None,
        current_offset: int = 0,
        total_count: int = 0,
    ) -> list[GenerationResult]:
        """Generate a batch of images of a specific type."""
        results = []
        
        # Map generation type to Russian display name
        type_display = {
            "white_background": "белый фон",
            "lifestyle": "lifestyle",
            "detail_macro": "детали",
        }.get(generation_type, generation_type)
        
        for i in range(count):
            current = current_offset + i + 1
            
            # Notify: starting generation of this image
            if progress_callback:
                await progress_callback(current - 1, total_count, type_display, "starting")
            
            try:
                result = await self._generate_single(
                    source_image_path,
                    generation_type,
                    marketplace_spec,
                    product_description,
                    category,
                    variation_index=i,
                    user_id=user_id,
                )
                results.append(result)
                
                # Notify: completed generation
                if progress_callback:
                    status = "completed" if result.success else "failed"
                    await progress_callback(current, total_count, type_display, status)
                    
            except Exception as e:
                logger.error(f"Generation failed for {generation_type} #{i}: {e}")
                results.append(GenerationResult(
                    success=False,
                    error_message=str(e),
                    generation_type=generation_type,
                ))
                
                # Notify: failed generation
                if progress_callback:
                    await progress_callback(current, total_count, type_display, "failed")
            
            # Small delay between generations to avoid rate limiting
            await asyncio.sleep(1)
        
        return results
    
    async def _generate_single(
        self,
        source_image_path: str | Path,
        generation_type: str,
        marketplace_spec: MarketplaceSpec,
        product_description: Optional[str] = None,
        category: Optional[str] = None,
        variation_index: int = 0,
        user_id: Optional[int] = None,
    ) -> GenerationResult:
        """Generate a single image using Gemini Nano Banana Pro (gemini-3-pro-image-preview)."""
        # Load source image
        source_image = Image.open(source_image_path)
        
        try:
            # Build detailed prompt for image generation
            prompt = self._build_detailed_prompt(
                generation_type,
                marketplace_spec,
                product_description,
                category,
                variation_index,
            )
            
            # Convert image to bytes for API
            buffered = io.BytesIO()
            source_image.save(buffered, format="JPEG")
            buffered.seek(0)
            image_bytes = buffered.getvalue()
            
            # Generate image using Gemini Nano Banana Pro
            logger.info(f"🎨 Generating {generation_type} image #{variation_index + 1}...")
            
            gen_result = await self._generate_with_nano_banana_pro(
                prompt=prompt,
                source_image_bytes=image_bytes,
                marketplace_spec=marketplace_spec,
                user_id=user_id,
            )
            
            if gen_result:
                return GenerationResult(
                    success=True,
                    image=gen_result["image"],
                    image_bytes=gen_result["bytes"],
                    generation_type=generation_type,
                    prompt_used=prompt[:500],
                )
            else:
                raise ValueError("Image generation returned no result")
                    
        except Exception as e:
            logger.error(f"Generation error: {e}")
            # Use fallback on error
            return await self._fallback_generation(
                source_image,
                generation_type,
                marketplace_spec,
                prompt,
            )
    
    async def _generate_with_nano_banana_pro(
        self,
        prompt: str,
        source_image_bytes: bytes,
        marketplace_spec: MarketplaceSpec,
        max_retries: int = 3,
        user_id: Optional[int] = None,
    ) -> Optional[dict]:
        """
        Generate image using Gemini Nano Banana Pro (gemini-3-pro-image-preview).
        
        This model supports multimodal input (text + image) and generates images via streaming.
        Includes automatic retry logic for quota errors (429).
        Uses global API concurrency control to prevent rate limiting.
        
        Args:
            prompt: Image generation prompt
            source_image_bytes: Source image as bytes
            marketplace_spec: Target marketplace specifications
            max_retries: Maximum number of retries for quota errors
            user_id: User ID for error notification context
            
        Returns:
            Dict with 'image' (PIL.Image) and 'bytes' keys, or None on failure
        """
        last_error = None
        
        for attempt in range(max_retries + 1):
            # Use API concurrency control - limits parallel requests to external API
            async with APISlot() as slot:
                try:
                    if attempt > 0:
                        logger.info(f"🔄 Retry attempt {attempt}/{max_retries}...")
                    
                    if slot.wait_time_ms > 100:
                        logger.info(f"🔒 API slot acquired after {slot.wait_time_ms:.0f}ms queue wait")
                    
                    logger.info(f"🍌 Generating with Nano Banana Pro ({self.image_model})...")
                    
                    # Prepare content parts: text prompt + source image
                    contents = [
                        types.Content(
                            role="user",
                            parts=[
                                types.Part.from_text(text=prompt),
                                types.Part.from_bytes(
                                    data=source_image_bytes,
                                    mime_type="image/jpeg"
                                ),
                            ],
                        ),
                    ]
                    
                    # Configure generation with response modalities for IMAGE and TEXT
                    generate_content_config = types.GenerateContentConfig(
                        response_modalities=[
                            "IMAGE",
                            "TEXT",
                        ],
                        image_config=types.ImageConfig(
                            image_size=self.image_size,  # "1K" or "2K"
                        ),
                        # Optional: Add Google Search tool for better context
                        # tools=[types.Tool(googleSearch=types.GoogleSearch())],
                    )
                    
                    # Generate content with streaming (run in thread to not block)
                    generated_image_bytes = None
                    text_response = []
                    file_index = 0
                    
                    # Run synchronous streaming in a thread
                    def _stream_generate():
                        nonlocal generated_image_bytes, text_response, file_index
                        for chunk in self.client.models.generate_content_stream(
                            model=self.image_model,
                            contents=contents,
                            config=generate_content_config,
                        ):
                            if (
                                chunk.candidates is None
                                or chunk.candidates[0].content is None
                                or chunk.candidates[0].content.parts is None
                            ):
                                continue
                            
                            # Process each part in the chunk
                            for part in chunk.candidates[0].content.parts:
                                # Check for inline image data
                                if part.inline_data and part.inline_data.data:
                                    inline_data = part.inline_data
                                    generated_image_bytes = inline_data.data
                                    logger.info(f"✅ Received image data (mime: {inline_data.mime_type})")
                                    file_index += 1
                                
                                # Check for text response
                                elif hasattr(part, 'text') and part.text:
                                    text_response.append(part.text)
                    
                    await asyncio.to_thread(_stream_generate)
                    
                    if generated_image_bytes:
                        # Convert to PIL Image
                        pil_image = Image.open(io.BytesIO(generated_image_bytes))
                        
                        if text_response:
                            logger.info(f"📝 Model response: {''.join(text_response)[:200]}...")
                        
                        logger.info("✅ Nano Banana Pro generation successful")
                        return {
                            "image": pil_image,
                            "bytes": generated_image_bytes,
                        }
                    else:
                        logger.warning("⚠️ No image data in response")
                        return None
                        
                except Exception as e:
                    error_str = str(e)
                    last_error = e
                    
                    # Check for quota exceeded error (429)
                    if "429" in error_str or "RESOURCE_EXHAUSTED" in error_str:
                        retry_delay = parse_retry_delay(error_str)
                        
                        logger.warning(
                            f"⚠️ Quota exceeded (attempt {attempt + 1}/{max_retries + 1}). "
                            f"Retry in {retry_delay:.1f}s..."
                        )
                        
                        # Notify admins on first quota error occurrence
                        if attempt == 0:
                            try:
                                from services.notifications import notify_quota_error
                                from services.tracing import get_current_trace, get_current_order_id
                                
                                trace = get_current_trace()
                                await notify_quota_error(
                                    model=self.image_model,
                                    retry_delay=retry_delay,
                                    error_message=error_str,
                                    user_id=user_id,
                                    order_id=get_current_order_id(),
                                    trace_id=trace.trace_id if trace else None,
                                )
                            except Exception as notify_err:
                                logger.error(f"Failed to send admin notification: {notify_err}")
                        
                        # Retry if we have attempts left (continue happens outside APISlot context)
                        if attempt < max_retries:
                            await asyncio.sleep(retry_delay)
                            continue
                        else:
                            # Raise special error for quota exceeded after all retries
                            raise QuotaExceededError(
                                message=f"Quota exceeded after {max_retries + 1} attempts",
                                retry_delay=retry_delay,
                                model=self.image_model,
                            )
                    
                    # For other errors, log and raise immediately
                    logger.error(f"❌ Nano Banana Pro generation error: {e}")
                    
                    # Notify admins about non-quota errors
                    try:
                        from services.notifications import notify_generation_error
                        from services.tracing import get_current_trace, get_current_order_id
                        
                        trace = get_current_trace()
                        await notify_generation_error(
                            error=e,
                            generation_type="nano_banana_pro",
                            user_id=user_id,
                            order_id=get_current_order_id(),
                            trace_id=trace.trace_id if trace else None,
                        )
                    except Exception as notify_err:
                        logger.error(f"Failed to send admin notification: {notify_err}")
                    
                    raise
        
        # Should not reach here, but just in case
        if last_error:
            raise last_error
        return None
    
    def _build_detailed_prompt(
        self,
        generation_type: str,
        marketplace_spec: MarketplaceSpec,
        product_description: Optional[str],
        category: Optional[str],
        variation_index: int,
    ) -> str:
        """
        Build detailed prompt for Nano Banana Pro image generation.
        
        Args:
            generation_type: Type of photo (white_background, lifestyle, detail_macro)
            marketplace_spec: Target marketplace specifications
            product_description: Optional product description
            category: Optional product category
            variation_index: Variation number for uniqueness
            
        Returns:
            Detailed prompt string
        """
        base_style = self.STYLE_PROMPTS.get(generation_type, "")
        
        prompt_parts = [
            f"Generate a professional e-commerce product photograph for {marketplace_spec.display_name} marketplace.",
            "",
            "STYLE REQUIREMENTS:",
            base_style,
            "",
            f"TECHNICAL SPECIFICATIONS:",
            f"- Target aspect ratio: {marketplace_spec.ratio[0]}:{marketplace_spec.ratio[1]}",
            f"- Target resolution: {marketplace_spec.target_width}x{marketplace_spec.target_height}",
            f"- High quality, suitable for online marketplace",
            "",
        ]
        
        if product_description:
            prompt_parts.extend([
                f"PRODUCT DESCRIPTION:",
                f"{product_description}",
                "",
            ])
        
        if category:
            prompt_parts.extend([
                f"PRODUCT CATEGORY: {category}",
                "",
            ])
        
        prompt_parts.extend([
            f"VARIATION: #{variation_index + 1}",
            "Create a UNIQUE composition by varying:",
            "- Camera angle and perspective",
            "- Lighting direction and intensity",
            "- Composition and framing",
            f"- Context and environment (for {generation_type} style)",
            "",
            "Generate a photorealistic, professional e-commerce image based on the provided source image.",
        ])
        
        return "\n".join(prompt_parts)
    
    async def _fallback_generation(
        self,
        source_image: Image.Image,
        generation_type: str,
        marketplace_spec: MarketplaceSpec,
        prompt: str,
    ) -> GenerationResult:
        """
        Fallback generation when AI image generation fails.
        Returns processed source image with applied transformations.
        """
        from services.image_processor import processor
        
        # Apply basic processing
        processed = source_image.copy()
        
        # Ensure RGB mode
        if processed.mode != "RGB":
            processed = processed.convert("RGB")
        
        # Resize to marketplace spec
        target_size = (marketplace_spec.target_width, marketplace_spec.target_height)
        processed = processor._resize_and_pad(
            processed,
            target_size,
            (255, 255, 255) if generation_type == "white_background" else (245, 245, 245),
        )
        
        # Convert to bytes
        output_buffer = io.BytesIO()
        processed.save(output_buffer, format="JPEG", quality=95)
        image_bytes = output_buffer.getvalue()
        
        return GenerationResult(
            success=True,
            image=processed,
            image_bytes=image_bytes,
            generation_type=generation_type,
            prompt_used=f"[Fallback] {prompt[:200]}",
        )
    
    
    
    async def analyze_product(
        self,
        image_path: str | Path,
    ) -> dict:
        """
        Analyze product image to extract information.
        
        Args:
            image_path: Path to product image
            
        Returns:
            Dictionary with product analysis
        """
        image = Image.open(image_path)
        
        buffered = io.BytesIO()
        image.save(buffered, format="JPEG")
        buffered.seek(0)
        image_bytes = buffered.getvalue()
        
        prompt = """
Analyze this product image and provide:
1. Product type/category
2. Key features visible
3. Material/texture assessment
4. Color palette
5. Suggested lifestyle contexts for photography
6. Quality assessment of the source image

Respond in JSON format with keys: category, features, materials, colors, lifestyle_contexts, quality_score (1-10)
"""
        
        try:
            image_part = types.Part.from_bytes(
                data=image_bytes,
                mime_type="image/jpeg"
            )
            
            response = await asyncio.to_thread(
                self.client.models.generate_content,
                model=self.text_model,
                contents=[image_part, prompt],
            )
            
            return {
                "analysis": response.text,
                "success": True,
            }
        except Exception as e:
            logger.error(f"Product analysis failed: {e}")
            return {
                "analysis": None,
                "success": False,
                "error": str(e),
            }


# Factory function
def create_ai_service(api_key: Optional[str] = None) -> GeminiAIService:
    """Create AI service instance."""
    return GeminiAIService(api_key)
