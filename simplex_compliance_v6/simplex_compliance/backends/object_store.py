"""MinIO/S3 object storage backend with local filesystem fallback."""
from __future__ import annotations

import io
import logging
import os
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# Default MinIO config
MINIO_ENDPOINT = os.getenv('SIMPLEX_MINIO_ENDPOINT', 'localhost:9002')
MINIO_ACCESS_KEY = os.getenv('SIMPLEX_MINIO_ACCESS_KEY', 'minioadmin')
MINIO_SECRET_KEY = os.getenv('SIMPLEX_MINIO_SECRET_KEY', 'minioadmin')
MINIO_SECURE = os.getenv('SIMPLEX_MINIO_SECURE', 'false').lower() == 'true'


class ObjectStore:
    """S3/MinIO object storage with local filesystem fallback.

    When MinIO is not available, falls back to local filesystem storage
    under a configurable root directory.
    """

    def __init__(
        self,
        endpoint: str | None = None,
        access_key: str | None = None,
        secret_key: str | None = None,
        secure: bool | None = None,
        fallback_root: str | Path | None = None,
    ):
        self._client = None
        self._fallback_root = Path(fallback_root) if fallback_root else None
        try:
            from minio import Minio
            self._client = Minio(
                endpoint or MINIO_ENDPOINT,
                access_key=access_key or MINIO_ACCESS_KEY,
                secret_key=secret_key or MINIO_SECRET_KEY,
                secure=secure if secure is not None else MINIO_SECURE,
            )
            # Quick health check
            self._client.list_buckets()
            logger.info('MinIO connected: %s', endpoint or MINIO_ENDPOINT)
        except Exception as exc:
            logger.warning('MinIO not available (%s), using filesystem fallback', exc)
            self._client = None
            if self._fallback_root is None:
                self._fallback_root = Path.cwd() / '.simplex_object_store'
            self._fallback_root.mkdir(parents=True, exist_ok=True)

    @property
    def is_minio(self) -> bool:
        return self._client is not None

    def put_file(self, bucket: str, key: str, local_path: str | Path) -> str:
        """Upload a file. Returns the storage URI."""
        local_path = Path(local_path)
        if self._client:
            self._ensure_bucket(bucket)
            self._client.fput_object(bucket, key, str(local_path))
            return f'minio://{bucket}/{key}'
        else:
            dest = self._fallback_root / bucket / key
            dest.parent.mkdir(parents=True, exist_ok=True)
            import shutil
            shutil.copy2(local_path, dest)
            return f'file://{dest}'

    def put_bytes(self, bucket: str, key: str, data: bytes, content_type: str = 'application/octet-stream') -> str:
        """Upload bytes. Returns the storage URI."""
        if self._client:
            self._ensure_bucket(bucket)
            self._client.put_object(bucket, key, io.BytesIO(data), len(data), content_type=content_type)
            return f'minio://{bucket}/{key}'
        else:
            dest = self._fallback_root / bucket / key
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            return f'file://{dest}'

    def get_bytes(self, bucket: str, key: str) -> bytes:
        """Download object as bytes."""
        if self._client:
            resp = self._client.get_object(bucket, key)
            try:
                return resp.read()
            finally:
                resp.close()
                resp.release_conn()
        else:
            return (self._fallback_root / bucket / key).read_bytes()

    def get_file(self, bucket: str, key: str, local_path: str | Path) -> Path:
        """Download object to local file."""
        local_path = Path(local_path)
        local_path.parent.mkdir(parents=True, exist_ok=True)
        if self._client:
            self._client.fget_object(bucket, key, str(local_path))
        else:
            import shutil
            shutil.copy2(self._fallback_root / bucket / key, local_path)
        return local_path

    def exists(self, bucket: str, key: str) -> bool:
        """Check if object exists."""
        if self._client:
            try:
                self._client.stat_object(bucket, key)
                return True
            except Exception:
                return False
        else:
            return (self._fallback_root / bucket / key).exists()

    def _ensure_bucket(self, bucket: str) -> None:
        if self._client and not self._client.bucket_exists(bucket):
            self._client.make_bucket(bucket)
