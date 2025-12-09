"""
Image validation service for Nano Banan Pro.
Implements quality checks: resolution, blur detection, brightness, file size.
"""

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import cv2
import numpy as np
from PIL import Image

from data.constants import ValidationThresholds, ValidationErrors


@dataclass
class ValidationResult:
    """Result of image validation."""
    
    is_valid: bool
    error_message: Optional[str] = None
    width: int = 0
    height: int = 0
    file_size_kb: float = 0
    blur_score: float = 0
    brightness: float = 0
    
    @property
    def details(self) -> dict:
        """Get validation details as dictionary."""
        return {
            "is_valid": self.is_valid,
            "error_message": self.error_message,
            "width": self.width,
            "height": self.height,
            "file_size_kb": self.file_size_kb,
            "blur_score": self.blur_score,
            "brightness": self.brightness,
        }


class ImageValidator:
    """
    Image quality validator.
    
    Performs the following checks:
    - Resolution (minimum 500x500 px)
    - Blur detection using Laplacian variance
    - Brightness analysis
    - File size validation
    - Format validation
    """
    
    def __init__(
        self,
        min_resolution: int = ValidationThresholds.MIN_RESOLUTION,
        blur_threshold: float = ValidationThresholds.BLUR_THRESHOLD,
        min_brightness: float = ValidationThresholds.MIN_BRIGHTNESS,
        max_brightness: float = ValidationThresholds.MAX_BRIGHTNESS,
        min_file_size_kb: int = ValidationThresholds.MIN_FILE_SIZE_KB,
        max_file_size_mb: int = ValidationThresholds.MAX_FILE_SIZE_MB,
    ):
        self.min_resolution = min_resolution
        self.blur_threshold = blur_threshold
        self.min_brightness = min_brightness
        self.max_brightness = max_brightness
        self.min_file_size_kb = min_file_size_kb
        self.max_file_size_mb = max_file_size_mb
    
    def validate_source_photo(self, photo_path: str | Path) -> ValidationResult:
        """
        Validate source photo for all quality requirements.
        
        Args:
            photo_path: Path to the image file
            
        Returns:
            ValidationResult with validation status and details
        """
        photo_path = Path(photo_path)
        
        # Check file exists
        if not photo_path.exists():
            return ValidationResult(
                is_valid=False,
                error_message="Файл не найден"
            )
        
        # Check file format
        if photo_path.suffix.lower() not in ValidationThresholds.ALLOWED_FORMATS:
            return ValidationResult(
                is_valid=False,
                error_message=ValidationErrors.INVALID_FORMAT
            )
        
        # Check file size
        file_size_result = self._validate_file_size(photo_path)
        if not file_size_result.is_valid:
            return file_size_result
        
        file_size_kb = file_size_result.file_size_kb
        
        # Load image with OpenCV
        try:
            image = cv2.imread(str(photo_path))
            if image is None:
                return ValidationResult(
                    is_valid=False,
                    error_message=ValidationErrors.INVALID_FORMAT
                )
        except Exception as e:
            return ValidationResult(
                is_valid=False,
                error_message=f"Ошибка чтения файла: {str(e)}"
            )
        
        height, width = image.shape[:2]
        
        # Check resolution
        resolution_result = self._validate_resolution(width, height)
        if not resolution_result.is_valid:
            resolution_result.file_size_kb = file_size_kb
            return resolution_result
        
        # Check blur
        blur_score = self._calculate_blur_score(image)
        if blur_score < self.blur_threshold:
            return ValidationResult(
                is_valid=False,
                error_message=ValidationErrors.IMAGE_TOO_BLURRY,
                width=width,
                height=height,
                file_size_kb=file_size_kb,
                blur_score=blur_score,
            )
        
        # Check brightness
        brightness = self._calculate_brightness(image)
        if brightness < self.min_brightness:
            return ValidationResult(
                is_valid=False,
                error_message=ValidationErrors.TOO_DARK,
                width=width,
                height=height,
                file_size_kb=file_size_kb,
                blur_score=blur_score,
                brightness=brightness,
            )
        
        if brightness > self.max_brightness:
            return ValidationResult(
                is_valid=False,
                error_message=ValidationErrors.TOO_BRIGHT,
                width=width,
                height=height,
                file_size_kb=file_size_kb,
                blur_score=blur_score,
                brightness=brightness,
            )
        
        # All checks passed
        return ValidationResult(
            is_valid=True,
            width=width,
            height=height,
            file_size_kb=file_size_kb,
            blur_score=blur_score,
            brightness=brightness,
        )
    
    def _validate_file_size(self, photo_path: Path) -> ValidationResult:
        """Validate file size is within acceptable range."""
        file_size_bytes = os.path.getsize(photo_path)
        file_size_kb = file_size_bytes / 1024
        file_size_mb = file_size_kb / 1024
        
        if file_size_kb < self.min_file_size_kb:
            return ValidationResult(
                is_valid=False,
                error_message=ValidationErrors.FILE_TOO_SMALL,
                file_size_kb=file_size_kb,
            )
        
        if file_size_mb > self.max_file_size_mb:
            return ValidationResult(
                is_valid=False,
                error_message=ValidationErrors.FILE_TOO_LARGE,
                file_size_kb=file_size_kb,
            )
        
        return ValidationResult(is_valid=True, file_size_kb=file_size_kb)
    
    def _validate_resolution(self, width: int, height: int) -> ValidationResult:
        """Validate image resolution meets minimum requirements."""
        if width < self.min_resolution or height < self.min_resolution:
            return ValidationResult(
                is_valid=False,
                error_message=ValidationErrors.RESOLUTION_TOO_LOW,
                width=width,
                height=height,
            )
        
        return ValidationResult(is_valid=True, width=width, height=height)
    
    def _calculate_blur_score(self, image: np.ndarray) -> float:
        """
        Calculate blur score using Laplacian variance.
        
        Higher values indicate sharper images.
        Threshold of 50 is used to detect blurry images.
        
        Args:
            image: OpenCV image (BGR format)
            
        Returns:
            Blur score (Laplacian variance)
        """
        # Convert to grayscale
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        
        # Calculate Laplacian variance
        laplacian = cv2.Laplacian(gray, cv2.CV_64F)
        variance = laplacian.var()
        
        return float(variance)
    
    def _calculate_brightness(self, image: np.ndarray) -> float:
        """
        Calculate mean brightness of the image.
        
        Args:
            image: OpenCV image (BGR format)
            
        Returns:
            Mean brightness normalized to 0-1 range
        """
        # Convert to grayscale
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        
        # Calculate mean brightness (0-255) and normalize to 0-1
        mean_brightness = np.mean(gray) / 255.0
        
        return float(mean_brightness)
    
    def get_image_info(self, photo_path: str | Path) -> dict:
        """
        Get basic image information without full validation.
        
        Args:
            photo_path: Path to the image file
            
        Returns:
            Dictionary with image info
        """
        photo_path = Path(photo_path)
        
        try:
            with Image.open(photo_path) as img:
                return {
                    "width": img.width,
                    "height": img.height,
                    "format": img.format,
                    "mode": img.mode,
                    "file_size_kb": os.path.getsize(photo_path) / 1024,
                }
        except Exception as e:
            return {"error": str(e)}


# Singleton instance for convenience
validator = ImageValidator()


def validate_source_photo(photo_path: str | Path) -> ValidationResult:
    """
    Convenience function to validate source photo.
    
    Args:
        photo_path: Path to the image file
        
    Returns:
        ValidationResult with validation status and details
    """
    return validator.validate_source_photo(photo_path)

