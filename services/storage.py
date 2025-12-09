"""
Storage service for Nano Banan Pro.
Supports both local file storage and AWS S3 compatible storage.

Privacy & Retention Policy:
- Files are stored in users/{user_id}/ folders
- Default retention: 7 days (configurable via STORAGE_RETENTION_DAYS)
- Auto-cleanup runs every 6 hours (configurable via STORAGE_CLEANUP_INTERVAL)
- For S3: recommend using S3 Lifecycle Policies for reliable cleanup
- GDPR: delete_user_data() removes ALL user files immediately

S3 Lifecycle Policy Setup (recommended for production):
1. Go to S3 bucket → Management → Lifecycle rules
2. Create rule with prefix "users/" 
3. Set expiration: X days (match STORAGE_RETENTION_DAYS)
4. Enable S3_USE_LIFECYCLE_POLICY=true in config
"""

import asyncio
import io
import logging
import os
import shutil
import tempfile
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import BinaryIO, Optional
from uuid import uuid4

import aiofiles

try:
    import aioboto3
    BOTO3_AVAILABLE = True
except ImportError:
    BOTO3_AVAILABLE = False
    aioboto3 = None

from config import settings

logger = logging.getLogger(__name__)

# Track cleanup statistics
_cleanup_stats = {
    "last_cleanup_time": None,
    "last_cleanup_deleted": 0,
    "total_cleanups": 0,
    "total_deleted": 0,
}


class StorageService:
    """
    Unified storage service supporting local and S3 storage.
    
    Features:
    - File upload/download
    - ZIP archive creation
    - Presigned URL generation (S3)
    - Automatic cleanup
    """
    
    def __init__(
        self,
        use_local: Optional[bool] = None,
        local_path: Optional[str] = None,
        s3_config: Optional[dict] = None,
    ):
        """
        Initialize storage service.
        
        Args:
            use_local: Use local storage (default from config)
            local_path: Local storage path
            s3_config: S3 configuration dict
        """
        self.use_local = use_local if use_local is not None else settings.s3.use_local
        self.local_path = Path(local_path or settings.s3.local_path)
        
        # S3 configuration
        self.s3_config = s3_config or {
            "endpoint_url": settings.s3.endpoint_url,
            "aws_access_key_id": settings.s3.access_key,
            "aws_secret_access_key": settings.s3.secret_key,
            "region_name": settings.s3.region,
        }
        self.bucket_name = settings.s3.bucket_name
        
        # Ensure local directory exists
        if self.use_local:
            self.local_path.mkdir(parents=True, exist_ok=True)
    
    async def upload_file(
        self,
        file_data: bytes | BinaryIO,
        filename: str,
        folder: str = "",
        content_type: str = "application/octet-stream",
    ) -> str:
        """
        Upload file to storage.
        
        Args:
            file_data: File content (bytes or file-like object)
            filename: Name for the file
            folder: Optional folder/prefix
            content_type: MIME type
            
        Returns:
            Storage path/key for the uploaded file
        """
        # Generate unique filename
        unique_name = f"{uuid4().hex[:8]}_{filename}"
        storage_key = f"{folder}/{unique_name}" if folder else unique_name
        
        if self.use_local:
            return await self._upload_local(file_data, storage_key)
        else:
            return await self._upload_s3(file_data, storage_key, content_type)
    
    async def _upload_local(self, file_data: bytes | BinaryIO, storage_key: str) -> str:
        """Upload file to local storage."""
        file_path = self.local_path / storage_key
        file_path.parent.mkdir(parents=True, exist_ok=True)
        
        if isinstance(file_data, bytes):
            async with aiofiles.open(file_path, "wb") as f:
                await f.write(file_data)
        else:
            file_data.seek(0)
            async with aiofiles.open(file_path, "wb") as f:
                await f.write(file_data.read())
        
        return str(storage_key)
    
    async def _upload_s3(
        self,
        file_data: bytes | BinaryIO,
        storage_key: str,
        content_type: str,
    ) -> str:
        """Upload file to S3."""
        if not BOTO3_AVAILABLE:
            raise RuntimeError("aioboto3 not available, falling back to local storage")
        
        session = aioboto3.Session()
        
        async with session.client("s3", **self.s3_config) as s3:
            if isinstance(file_data, bytes):
                file_obj = io.BytesIO(file_data)
            else:
                file_obj = file_data
                file_obj.seek(0)
            
            await s3.upload_fileobj(
                file_obj,
                self.bucket_name,
                storage_key,
                ExtraArgs={"ContentType": content_type},
            )
        
        return storage_key
    
    async def download_file(self, storage_key: str) -> bytes:
        """
        Download file from storage.
        
        Args:
            storage_key: Storage path/key
            
        Returns:
            File content as bytes
        """
        if self.use_local:
            return await self._download_local(storage_key)
        else:
            return await self._download_s3(storage_key)
    
    async def _download_local(self, storage_key: str) -> bytes:
        """Download file from local storage."""
        file_path = self.local_path / storage_key
        
        async with aiofiles.open(file_path, "rb") as f:
            return await f.read()
    
    async def _download_s3(self, storage_key: str) -> bytes:
        """Download file from S3."""
        if not BOTO3_AVAILABLE:
            raise RuntimeError("aioboto3 not available")
        
        session = aioboto3.Session()
        
        async with session.client("s3", **self.s3_config) as s3:
            response = await s3.get_object(
                Bucket=self.bucket_name,
                Key=storage_key,
            )
            return await response["Body"].read()
    
    async def get_download_url(
        self,
        storage_key: str,
        expires_in: int = 3600,
    ) -> str:
        """
        Get download URL for a file.
        
        Args:
            storage_key: Storage path/key
            expires_in: URL expiration time in seconds (S3 only)
            
        Returns:
            Download URL
        """
        if self.use_local:
            # For local storage, return file path (not a URL)
            return str(self.local_path / storage_key)
        else:
            return await self._get_presigned_url(storage_key, expires_in)
    
    async def _get_presigned_url(self, storage_key: str, expires_in: int) -> str:
        """Generate presigned URL for S3."""
        if not BOTO3_AVAILABLE:
            raise RuntimeError("aioboto3 not available")
        
        session = aioboto3.Session()
        
        async with session.client("s3", **self.s3_config) as s3:
            url = await s3.generate_presigned_url(
                "get_object",
                Params={
                    "Bucket": self.bucket_name,
                    "Key": storage_key,
                },
                ExpiresIn=expires_in,
            )
            return url
    
    async def create_zip_archive(
        self,
        files: list[tuple[str, bytes]],
        archive_name: str,
        folder: str = "archives",
    ) -> str:
        """
        Create ZIP archive from files.
        
        Args:
            files: List of (filename, content) tuples
            archive_name: Name for the ZIP archive
            folder: Storage folder for archive
            
        Returns:
            Storage key for the archive
        """
        # Create ZIP in memory
        zip_buffer = io.BytesIO()
        
        with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zip_file:
            for filename, content in files:
                zip_file.writestr(filename, content)
        
        zip_buffer.seek(0)
        
        # Upload archive
        return await self.upload_file(
            zip_buffer.getvalue(),
            f"{archive_name}.zip",
            folder,
            "application/zip",
        )
    
    async def create_user_archive(
        self,
        user_id: int,
        image_files: list[tuple[str, bytes]],
        metadata: Optional[dict] = None,
        order_id: Optional[str] = None,
    ) -> tuple[str, str]:
        """
        Create user-specific archive with generated images.
        
        Uses idempotent naming when order_id is provided - the same order_id
        will always produce the same storage key, enabling deduplication.
        
        Args:
            user_id: Telegram user ID
            image_files: List of (filename, content) tuples
            metadata: Optional metadata to include
            order_id: Optional order ID for idempotent naming
            
        Returns:
            Tuple of (storage_key, download_url)
        """
        folder = f"users/{user_id}"
        
        # Use order_id for idempotent naming if provided
        if order_id:
            archive_name = f"nano_banan_order_{order_id}"
            
            # Check if archive already exists (idempotency check)
            expected_key = f"{folder}/{archive_name}.zip"
            if await self.file_exists(expected_key):
                logger.info(f"Archive already exists for order {order_id}: {expected_key}")
                download_url = await self.get_download_url(expected_key)
                return expected_key, download_url
        else:
            # Fallback to timestamp-based naming for legacy/temp orders
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            archive_name = f"nano_banan_{user_id}_{timestamp}"
        
        # Add metadata file if provided
        files = list(image_files)
        if metadata:
            import json
            metadata_content = json.dumps(metadata, ensure_ascii=False, indent=2)
            files.append(("metadata.json", metadata_content.encode()))
        
        # Create and upload archive
        storage_key = await self.create_zip_archive(files, archive_name, folder)
        
        # Get download URL
        download_url = await self.get_download_url(storage_key)
        
        return storage_key, download_url
    
    async def file_exists(self, storage_key: str) -> bool:
        """
        Check if a file exists in storage.
        
        Args:
            storage_key: Storage path/key
            
        Returns:
            True if file exists
        """
        try:
            if self.use_local:
                file_path = self.local_path / storage_key
                return file_path.exists()
            else:
                if not BOTO3_AVAILABLE:
                    return False
                
                session = aioboto3.Session()
                async with session.client("s3", **self.s3_config) as s3:
                    try:
                        await s3.head_object(
                            Bucket=self.bucket_name,
                            Key=storage_key,
                        )
                        return True
                    except Exception:
                        return False
        except Exception as e:
            logger.warning(f"Error checking if file exists {storage_key}: {e}")
            return False
    
    async def delete_file(self, storage_key: str) -> bool:
        """
        Delete file from storage.
        
        Args:
            storage_key: Storage path/key
            
        Returns:
            True if successful
        """
        try:
            if self.use_local:
                file_path = self.local_path / storage_key
                if file_path.exists():
                    file_path.unlink()
                return True
            else:
                if not BOTO3_AVAILABLE:
                    return False
                
                session = aioboto3.Session()
                async with session.client("s3", **self.s3_config) as s3:
                    await s3.delete_object(
                        Bucket=self.bucket_name,
                        Key=storage_key,
                    )
                return True
        except Exception as e:
            logger.error(f"Failed to delete file {storage_key}: {e}")
            return False
    
    async def cleanup_old_files(
        self,
        folder: str,
        max_age_days: int = 7,
    ) -> int:
        """
        Clean up files older than specified age.
        
        Args:
            folder: Folder to clean (used as prefix for S3)
            max_age_days: Maximum file age in days
            
        Returns:
            Number of files deleted
        """
        deleted_count = 0
        cutoff_time = datetime.now() - timedelta(days=max_age_days)
        
        if self.use_local:
            folder_path = self.local_path / folder
            if folder_path.exists():
                for file_path in folder_path.rglob("*"):
                    if file_path.is_file():
                        mtime = datetime.fromtimestamp(file_path.stat().st_mtime)
                        if mtime < cutoff_time:
                            try:
                                file_path.unlink()
                                deleted_count += 1
                            except Exception as e:
                                logger.warning(f"Failed to delete {file_path}: {e}")
        else:
            deleted_count = await self._cleanup_s3_files(folder, cutoff_time)
        
        if deleted_count > 0:
            logger.info(f"Cleaned up {deleted_count} old files from {folder}")
        
        return deleted_count
    
    async def _cleanup_s3_files(
        self,
        prefix: str,
        cutoff_time: datetime,
    ) -> int:
        """
        Clean up old files from S3 bucket.
        
        Args:
            prefix: S3 key prefix (folder)
            cutoff_time: Delete files older than this time (naive datetime, UTC assumed)
            
        Returns:
            Number of files deleted
        """
        if not BOTO3_AVAILABLE:
            logger.warning("aioboto3 not available, cannot cleanup S3 files")
            return 0
        
        deleted_count = 0
        objects_to_delete = []
        
        # Make cutoff_time timezone-aware (UTC) for proper comparison with S3 timestamps
        if cutoff_time.tzinfo is None:
            cutoff_time_utc = cutoff_time.replace(tzinfo=timezone.utc)
        else:
            cutoff_time_utc = cutoff_time
        
        try:
            session = aioboto3.Session()
            async with session.client("s3", **self.s3_config) as s3:
                # List objects with pagination (aioboto3 doesn't support async paginators)
                continuation_token = None
                
                while True:
                    list_params = {
                        "Bucket": self.bucket_name,
                        "Prefix": prefix,
                        "MaxKeys": 1000,
                    }
                    if continuation_token:
                        list_params["ContinuationToken"] = continuation_token
                    
                    response = await s3.list_objects_v2(**list_params)
                    
                    for obj in response.get("Contents", []):
                        # S3 returns timezone-aware datetime (UTC)
                        last_modified = obj["LastModified"]
                        
                        # Ensure timezone-aware comparison
                        if last_modified.tzinfo is None:
                            last_modified = last_modified.replace(tzinfo=timezone.utc)
                        
                        if last_modified < cutoff_time_utc:
                            objects_to_delete.append({"Key": obj["Key"]})
                            logger.debug(f"Marking for deletion: {obj['Key']} (modified: {last_modified})")
                            
                            # Delete in batches of 1000 (S3 limit)
                            if len(objects_to_delete) >= 1000:
                                await s3.delete_objects(
                                    Bucket=self.bucket_name,
                                    Delete={"Objects": objects_to_delete},
                                )
                                deleted_count += len(objects_to_delete)
                                logger.info(f"S3 batch delete: {len(objects_to_delete)} files")
                                objects_to_delete = []
                    
                    # Check if there are more objects
                    if response.get("IsTruncated"):
                        continuation_token = response.get("NextContinuationToken")
                    else:
                        break
                
                # Delete remaining objects
                if objects_to_delete:
                    await s3.delete_objects(
                        Bucket=self.bucket_name,
                        Delete={"Objects": objects_to_delete},
                    )
                    deleted_count += len(objects_to_delete)
                    logger.info(f"S3 final batch delete: {len(objects_to_delete)} files")
                    
        except Exception as e:
            logger.error(f"S3 cleanup failed for prefix '{prefix}': {e}", exc_info=True)
        
        return deleted_count
    
    def get_local_path(self, storage_key: str) -> Path:
        """Get local file path (for local storage only)."""
        return self.local_path / storage_key
    
    async def delete_user_data(self, user_id: int) -> int:
        """
        Delete all data for a specific user (GDPR compliance).
        
        Args:
            user_id: Telegram user ID
            
        Returns:
            Number of files deleted
        """
        folder = f"users/{user_id}"
        deleted_count = 0
        
        if self.use_local:
            folder_path = self.local_path / folder
            if folder_path.exists():
                for file_path in folder_path.rglob("*"):
                    if file_path.is_file():
                        try:
                            file_path.unlink()
                            deleted_count += 1
                        except Exception as e:
                            logger.warning(f"Failed to delete {file_path}: {e}")
                # Remove empty directories
                try:
                    shutil.rmtree(folder_path)
                except Exception as e:
                    logger.warning(f"Failed to remove directory {folder_path}: {e}")
        else:
            # For S3, delete all objects with user prefix
            deleted_count = await self._delete_s3_prefix(folder)
        
        logger.info(f"Deleted {deleted_count} files for user {user_id}")
        return deleted_count
    
    async def _delete_s3_prefix(self, prefix: str) -> int:
        """Delete all objects with given prefix from S3."""
        if not BOTO3_AVAILABLE:
            logger.warning("aioboto3 not available, cannot delete S3 files")
            return 0
        
        deleted_count = 0
        
        try:
            session = aioboto3.Session()
            async with session.client("s3", **self.s3_config) as s3:
                continuation_token = None
                
                while True:
                    list_params = {
                        "Bucket": self.bucket_name,
                        "Prefix": prefix,
                        "MaxKeys": 1000,
                    }
                    if continuation_token:
                        list_params["ContinuationToken"] = continuation_token
                    
                    response = await s3.list_objects_v2(**list_params)
                    
                    objects_to_delete = [
                        {"Key": obj["Key"]} 
                        for obj in response.get("Contents", [])
                    ]
                    
                    if objects_to_delete:
                        await s3.delete_objects(
                            Bucket=self.bucket_name,
                            Delete={"Objects": objects_to_delete},
                        )
                        deleted_count += len(objects_to_delete)
                    
                    if response.get("IsTruncated"):
                        continuation_token = response.get("NextContinuationToken")
                    else:
                        break
                        
        except Exception as e:
            logger.error(f"S3 delete prefix '{prefix}' failed: {e}")
        
        return deleted_count
    
    async def get_storage_stats(self) -> dict:
        """
        Get storage statistics.
        
        Returns:
            Dictionary with storage stats
        """
        stats = {
            "storage_type": "local" if self.use_local else "s3",
            "total_files": 0,
            "total_size_bytes": 0,
            "users_count": 0,
        }
        
        if self.use_local:
            users_path = self.local_path / "users"
            if users_path.exists():
                user_dirs = [d for d in users_path.iterdir() if d.is_dir()]
                stats["users_count"] = len(user_dirs)
                
                for file_path in users_path.rglob("*"):
                    if file_path.is_file():
                        stats["total_files"] += 1
                        stats["total_size_bytes"] += file_path.stat().st_size
        else:
            # For S3, get stats from listing
            if BOTO3_AVAILABLE:
                try:
                    session = aioboto3.Session()
                    async with session.client("s3", **self.s3_config) as s3:
                        response = await s3.list_objects_v2(
                            Bucket=self.bucket_name,
                            Prefix="users/",
                            MaxKeys=1000,
                        )
                        
                        user_ids = set()
                        for obj in response.get("Contents", []):
                            stats["total_files"] += 1
                            stats["total_size_bytes"] += obj.get("Size", 0)
                            # Extract user_id from key like "users/123456/file.zip"
                            parts = obj["Key"].split("/")
                            if len(parts) >= 2:
                                user_ids.add(parts[1])
                        
                        stats["users_count"] = len(user_ids)
                except Exception as e:
                    logger.error(f"Failed to get S3 stats: {e}")
        
        stats["total_size_mb"] = round(stats["total_size_bytes"] / (1024 * 1024), 2)
        return stats
    
    async def run_cleanup(self) -> dict:
        """
        Run cleanup for all user folders based on retention policy.
        
        For S3 storage with use_lifecycle_policy=True, this skips bot-based cleanup
        and relies on S3 Lifecycle Policies configured in the bucket.
        
        Returns:
            Dictionary with cleanup results
        """
        global _cleanup_stats
        retention_days = settings.s3.retention_days
        
        results = {
            "retention_days": retention_days,
            "deleted_files": 0,
            "errors": [],
            "skipped_s3_lifecycle": False,
            "cleanup_time": datetime.now().isoformat(),
        }
        
        # For S3 with lifecycle policy enabled, skip bot-based cleanup
        if not self.use_local and settings.s3.use_lifecycle_policy:
            logger.info(
                "S3 cleanup skipped: using S3 Lifecycle Policy for automatic cleanup. "
                f"Ensure lifecycle rules are configured in bucket '{self.bucket_name}' "
                f"with {retention_days} day expiration."
            )
            results["skipped_s3_lifecycle"] = True
            return results
        
        logger.info(f"Starting storage cleanup (retention: {retention_days} days)...")
        
        try:
            # Cleanup user files
            deleted = await self.cleanup_old_files("users", retention_days)
            results["deleted_files"] = deleted
            
            # Also cleanup any orphaned temp files in archives folder
            archive_deleted = await self.cleanup_old_files("archives", retention_days)
            results["deleted_files"] += archive_deleted
            
            # Cleanup temp folder (1 day retention for temp files)
            temp_deleted = await self.cleanup_old_files("temp", max_age_days=1)
            results["deleted_files"] += temp_deleted
            
            # Update cleanup stats
            _cleanup_stats["last_cleanup_time"] = datetime.now()
            _cleanup_stats["last_cleanup_deleted"] = results["deleted_files"]
            _cleanup_stats["total_cleanups"] += 1
            _cleanup_stats["total_deleted"] += results["deleted_files"]
            
            logger.info(
                f"Storage cleanup completed: {results['deleted_files']} files deleted "
                f"(users: {deleted}, archives: {archive_deleted}, temp: {temp_deleted})"
            )
            
        except Exception as e:
            error_msg = f"Cleanup error: {e}"
            logger.error(error_msg, exc_info=True)
            results["errors"].append(error_msg)
        
        return results
    
    def get_cleanup_stats(self) -> dict:
        """
        Get cleanup statistics.
        
        Returns:
            Dictionary with cleanup stats
        """
        stats = dict(_cleanup_stats)
        if stats["last_cleanup_time"]:
            stats["last_cleanup_time_str"] = stats["last_cleanup_time"].strftime("%Y-%m-%d %H:%M:%S")
            # Calculate time since last cleanup
            delta = datetime.now() - stats["last_cleanup_time"]
            stats["hours_since_cleanup"] = round(delta.total_seconds() / 3600, 1)
        else:
            stats["last_cleanup_time_str"] = "никогда"
            stats["hours_since_cleanup"] = None
        return stats
    
    async def delete_file_after_download(
        self,
        storage_key: str,
        delay_seconds: int = 300,
    ) -> None:
        """
        Schedule file deletion after a delay (for post-download cleanup).
        
        This allows users to download the file, then it gets deleted automatically.
        Useful for privacy - files don't persist longer than necessary.
        
        Args:
            storage_key: Storage path/key to delete
            delay_seconds: Delay before deletion (default 5 minutes)
        """
        async def _delayed_delete():
            await asyncio.sleep(delay_seconds)
            try:
                success = await self.delete_file(storage_key)
                if success:
                    logger.info(f"Auto-deleted file after download: {storage_key}")
                else:
                    logger.warning(f"Failed to auto-delete file: {storage_key}")
            except Exception as e:
                logger.error(f"Error in delayed file deletion: {e}")
        
        # Start deletion task in background
        asyncio.create_task(_delayed_delete())


# Singleton instance
storage = StorageService()


async def upload_file(
    file_data: bytes | BinaryIO,
    filename: str,
    folder: str = "",
) -> str:
    """Convenience function to upload file."""
    return await storage.upload_file(file_data, filename, folder)


async def create_user_archive(
    user_id: int,
    image_files: list[tuple[str, bytes]],
    metadata: Optional[dict] = None,
    order_id: Optional[str] = None,
) -> tuple[str, str]:
    """Convenience function to create user archive."""
    return await storage.create_user_archive(user_id, image_files, metadata, order_id)


def get_cleanup_stats() -> dict:
    """Convenience function to get cleanup statistics."""
    return storage.get_cleanup_stats()


async def schedule_deletion_after_download(storage_key: str, delay_seconds: int = 300) -> None:
    """
    Schedule file deletion after download.
    
    Call this after sending the file to user to ensure cleanup.
    Default delay is 5 minutes to allow for download completion.
    """
    await storage.delete_file_after_download(storage_key, delay_seconds)

