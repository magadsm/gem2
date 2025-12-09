"""
Image processing service for Nano Banan Pro.
Handles resizing, cropping, and padding for marketplace specifications.
"""

import io
from pathlib import Path
from typing import Literal, Optional

from PIL import Image, ImageOps

from data.constants import MARKETPLACES, MarketplaceSpec, MarketplaceName


class ImageProcessor:
    """
    Image processor for marketplace-specific adaptations.
    
    Handles:
    - Resizing to target dimensions
    - Aspect ratio cropping/padding
    - Background color application
    - Quality optimization
    """
    
    def __init__(self, default_background_color: tuple[int, int, int] = (255, 255, 255)):
        """
        Initialize image processor.
        
        Args:
            default_background_color: RGB tuple for padding background (default white)
        """
        self.default_background_color = default_background_color
    
    def adapt_for_marketplace(
        self,
        image_path: str | Path,
        marketplace_name: str,
        output_path: Optional[str | Path] = None,
        method: Literal["crop", "pad", "stretch"] = "pad",
        background_color: Optional[tuple[int, int, int]] = None,
        quality: int = 95,
    ) -> Image.Image:
        """
        Adapt image for specific marketplace specifications.
        
        Args:
            image_path: Path to source image
            marketplace_name: Target marketplace name
            output_path: Optional path to save processed image
            method: Resize method - 'crop', 'pad', or 'stretch'
            background_color: Optional background color for padding
            quality: JPEG quality (1-100)
            
        Returns:
            Processed PIL Image
        """
        # Get marketplace spec
        spec = self._get_marketplace_spec(marketplace_name)
        if spec is None:
            raise ValueError(f"Unknown marketplace: {marketplace_name}")
        
        # Load image
        image = Image.open(image_path)
        
        # Convert to RGB if necessary
        if image.mode in ("RGBA", "P"):
            bg_color = background_color or self.default_background_color
            background = Image.new("RGB", image.size, bg_color)
            if image.mode == "RGBA":
                background.paste(image, mask=image.split()[3])
            else:
                image = image.convert("RGBA")
                background.paste(image, mask=image.split()[3] if len(image.split()) > 3 else None)
            image = background
        elif image.mode != "RGB":
            image = image.convert("RGB")
        
        # Process based on method
        target_size = (spec.target_width, spec.target_height)
        
        if method == "crop":
            processed = self._resize_and_crop(image, target_size)
        elif method == "pad":
            bg_color = background_color or self.default_background_color
            processed = self._resize_and_pad(image, target_size, bg_color)
        else:  # stretch
            processed = image.resize(target_size, Image.Resampling.LANCZOS)
        
        # Save if output path provided
        if output_path:
            output_path = Path(output_path)
            self._save_image(processed, output_path, quality, spec.max_file_size_mb)
        
        return processed
    
    def _get_marketplace_spec(self, marketplace_name: str) -> Optional[MarketplaceSpec]:
        """Get marketplace specification by name."""
        # Try direct lookup
        if marketplace_name in MARKETPLACES:
            return MARKETPLACES[marketplace_name]
        
        # Try enum lookup
        try:
            enum_key = MarketplaceName(marketplace_name)
            return MARKETPLACES.get(enum_key)
        except ValueError:
            pass
        
        # Try case-insensitive lookup
        for key, spec in MARKETPLACES.items():
            if isinstance(key, MarketplaceName):
                if key.value.lower() == marketplace_name.lower():
                    return spec
            elif str(key).lower() == marketplace_name.lower():
                return spec
        
        return None
    
    def _resize_and_crop(
        self,
        image: Image.Image,
        target_size: tuple[int, int],
    ) -> Image.Image:
        """
        Resize image to fill target size and crop excess.
        Centers the crop on the image.
        
        Args:
            image: Source PIL Image
            target_size: Target (width, height)
            
        Returns:
            Cropped PIL Image
        """
        target_width, target_height = target_size
        target_ratio = target_width / target_height
        
        img_width, img_height = image.size
        img_ratio = img_width / img_height
        
        # Determine scaling
        if img_ratio > target_ratio:
            # Image is wider - fit height, crop width
            new_height = target_height
            new_width = int(img_ratio * target_height)
        else:
            # Image is taller - fit width, crop height
            new_width = target_width
            new_height = int(target_width / img_ratio)
        
        # Resize
        resized = image.resize((new_width, new_height), Image.Resampling.LANCZOS)
        
        # Center crop
        left = (new_width - target_width) // 2
        top = (new_height - target_height) // 2
        right = left + target_width
        bottom = top + target_height
        
        cropped = resized.crop((left, top, right, bottom))
        
        return cropped
    
    def _resize_and_pad(
        self,
        image: Image.Image,
        target_size: tuple[int, int],
        background_color: tuple[int, int, int],
    ) -> Image.Image:
        """
        Resize image to fit within target size and pad with background.
        
        Args:
            image: Source PIL Image
            target_size: Target (width, height)
            background_color: RGB background color for padding
            
        Returns:
            Padded PIL Image
        """
        target_width, target_height = target_size
        
        # Use ImageOps.contain for fitting
        fitted = ImageOps.contain(image, target_size, Image.Resampling.LANCZOS)
        
        # Create background and paste centered
        background = Image.new("RGB", target_size, background_color)
        
        paste_x = (target_width - fitted.width) // 2
        paste_y = (target_height - fitted.height) // 2
        
        background.paste(fitted, (paste_x, paste_y))
        
        return background
    
    def _save_image(
        self,
        image: Image.Image,
        output_path: Path,
        quality: int,
        max_size_mb: int,
    ) -> None:
        """
        Save image with quality optimization to meet size constraints.
        
        Args:
            image: PIL Image to save
            output_path: Output file path
            quality: Initial JPEG quality
            max_size_mb: Maximum file size in MB
        """
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        
        # Determine format from extension
        suffix = output_path.suffix.lower()
        format_map = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WEBP"}
        img_format = format_map.get(suffix, "JPEG")
        
        max_size_bytes = max_size_mb * 1024 * 1024
        
        # Try saving with decreasing quality until size constraint met
        current_quality = quality
        while current_quality >= 50:
            buffer = io.BytesIO()
            
            if img_format == "JPEG":
                image.save(buffer, format=img_format, quality=current_quality, optimize=True)
            elif img_format == "PNG":
                image.save(buffer, format=img_format, optimize=True)
            else:
                image.save(buffer, format=img_format, quality=current_quality)
            
            if buffer.tell() <= max_size_bytes:
                # Size OK, save to file
                with open(output_path, "wb") as f:
                    f.write(buffer.getvalue())
                return
            
            current_quality -= 5
        
        # If still too large, save anyway with lowest quality
        if img_format == "JPEG":
            image.save(output_path, format=img_format, quality=50, optimize=True)
        else:
            image.save(output_path, format=img_format)
    
    def create_thumbnail(
        self,
        image_path: str | Path,
        max_size: tuple[int, int] = (300, 300),
        output_path: Optional[str | Path] = None,
    ) -> Image.Image:
        """
        Create thumbnail for preview.
        
        Args:
            image_path: Path to source image
            max_size: Maximum thumbnail dimensions
            output_path: Optional path to save thumbnail
            
        Returns:
            Thumbnail PIL Image
        """
        image = Image.open(image_path)
        
        if image.mode != "RGB":
            image = image.convert("RGB")
        
        image.thumbnail(max_size, Image.Resampling.LANCZOS)
        
        if output_path:
            image.save(output_path, quality=85)
        
        return image
    
    def batch_adapt(
        self,
        image_paths: list[str | Path],
        marketplace_name: str,
        output_dir: str | Path,
        method: Literal["crop", "pad", "stretch"] = "pad",
    ) -> list[Path]:
        """
        Batch process multiple images for a marketplace.
        
        Args:
            image_paths: List of source image paths
            marketplace_name: Target marketplace
            output_dir: Output directory for processed images
            method: Resize method
            
        Returns:
            List of output file paths
        """
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        
        output_paths = []
        for i, image_path in enumerate(image_paths):
            image_path = Path(image_path)
            output_path = output_dir / f"{image_path.stem}_adapted_{i}{image_path.suffix}"
            
            self.adapt_for_marketplace(
                image_path,
                marketplace_name,
                output_path,
                method,
            )
            output_paths.append(output_path)
        
        return output_paths


# Singleton instance
processor = ImageProcessor()


def adapt_for_marketplace(
    image_path: str | Path,
    marketplace_name: str,
    output_path: Optional[str | Path] = None,
    method: Literal["crop", "pad", "stretch"] = "pad",
) -> Image.Image:
    """
    Convenience function to adapt image for marketplace.
    
    Args:
        image_path: Path to source image
        marketplace_name: Target marketplace name
        output_path: Optional path to save processed image
        method: Resize method
        
    Returns:
        Processed PIL Image
    """
    return processor.adapt_for_marketplace(image_path, marketplace_name, output_path, method)

