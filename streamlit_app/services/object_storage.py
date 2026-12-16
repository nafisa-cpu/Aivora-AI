"""Persistent object storage adapter (Supabase Storage REST API + PostgreSQL/SQLite BYTEA fallback)."""

from __future__ import annotations

from datetime import datetime, timezone
import logging
import os
from pathlib import Path
from typing import Optional
from urllib.parse import quote

import httpx
from sqlalchemy import DateTime, ForeignKey, Index, Integer, LargeBinary, String, UniqueConstraint
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.database.session import Base
from app.security.guards import sanitize_filename

logger = logging.getLogger("aivora.streamlit.storage")

_PLACEHOLDERS = {
    "",
    "your_supabase_url",
    "your_supabase_service_role_key",
    "replace_me",
}


class StoredObjectBlob(Base):
    """Database-backed persistent binary storage (BYTEA in PostgreSQL, BLOB in SQLite)."""

    __tablename__ = "aivora_object_blobs"
    __table_args__ = (
        UniqueConstraint("user_id", "resource_type", "resource_id", name="uq_aivora_blob_owner_res"),
        Index("ix_aivora_blob_lookup", "user_id", "resource_type", "resource_id"),
        {"extend_existing": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    resource_type: Mapped[str] = mapped_column(String(32), nullable=False)  # document | image | generated_file
    resource_id: Mapped[int] = mapped_column(Integer, nullable=False)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(120), nullable=False)
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False)
    object_key: Mapped[str] = mapped_column(String(512), default="", nullable=False)
    data: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )


def _get_supabase_config() -> tuple[str, str, str]:
    url = (os.environ.get("SUPABASE_URL") or "").strip().rstrip("/")
    key = (os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or "").strip()
    bucket = (os.environ.get("SUPABASE_STORAGE_BUCKET") or "aivora-files").strip()
    if (
        not url
        or not key
        or url.lower() in _PLACEHOLDERS
        or key.lower() in _PLACEHOLDERS
        or not url.startswith(("https://", "http://"))
    ):
        return "", "", bucket
    return url, key, bucket


def get_object_storage_mode() -> str:
    url, key, _bucket = _get_supabase_config()
    db_url = (os.environ.get("DATABASE_URL") or "").strip().lower()
    if url and key:
        return "supabase_storage+db"
    if db_url.startswith("postgresql"):
        return "postgresql_bytea"
    return "sqlite_blob"


def _build_object_key(user_id: int, resource_type: str, resource_id: int, filename: str) -> str:
    safe_fn = sanitize_filename(filename or "file.bin")
    return f"user_{user_id}/{resource_type}/{resource_id}_{safe_fn}"


def _supabase_upload(url: str, key: str, bucket: str, obj_key: str, raw_bytes: bytes, mime_type: str) -> bool:
    endpoint = f"{url}/storage/v1/object/{quote(bucket)}/{quote(obj_key, safe='/')}"
    headers = {
        "Authorization": f"Bearer {key}",
        "apikey": key,
        "Content-Type": mime_type or "application/octet-stream",
        "x-upsert": "true",
    }
    try:
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(endpoint, headers=headers, content=raw_bytes)
        return 200 <= resp.status_code < 300
    except Exception as exc:
        logger.warning("Supabase Storage upload fell back to DB blob (%s)", type(exc).__name__)
        return False


def _supabase_download(url: str, key: str, bucket: str, obj_key: str) -> Optional[bytes]:
    endpoint = f"{url}/storage/v1/object/{quote(bucket)}/{quote(obj_key, safe='/')}"
    headers = {"Authorization": f"Bearer {key}", "apikey": key}
    try:
        with httpx.Client(timeout=30.0) as client:
            resp = client.get(endpoint, headers=headers)
        if resp.status_code == 200 and resp.content:
            return resp.content
    except Exception:
        pass
    return None


def _supabase_delete(url: str, key: str, bucket: str, obj_key: str) -> None:
    if not obj_key:
        return
    endpoint = f"{url}/storage/v1/object/{quote(bucket)}/{quote(obj_key, safe='/')}"
    headers = {"Authorization": f"Bearer {key}", "apikey": key}
    try:
        with httpx.Client(timeout=15.0) as client:
            client.delete(endpoint, headers=headers)
    except Exception:
        pass


def save_persistent_object(
    db: Session,
    *,
    user_id: int,
    resource_type: str,
    resource_id: int,
    filename: str,
    mime_type: str,
    raw_bytes: bytes,
) -> StoredObjectBlob:
    """Persist binary payload externally (Supabase Storage if configured) or in DB BYTEA/BLOB."""
    obj_key = _build_object_key(user_id, resource_type, resource_id, filename)
    sb_url, sb_key, sb_bucket = _get_supabase_config()
    stored_external = False
    if sb_url and sb_key:
        stored_external = _supabase_upload(sb_url, sb_key, sb_bucket, obj_key, raw_bytes, mime_type)

    existing = (
        db.query(StoredObjectBlob)
        .filter(
            StoredObjectBlob.user_id == user_id,
            StoredObjectBlob.resource_type == resource_type,
            StoredObjectBlob.resource_id == resource_id,
        )
        .first()
    )
    payload_bytes = None if stored_external else raw_bytes
    if existing is not None:
        existing.filename = sanitize_filename(filename)
        existing.mime_type = mime_type or "application/octet-stream"
        existing.byte_size = len(raw_bytes)
        existing.object_key = obj_key if stored_external else ""
        existing.data = payload_bytes
        row = existing
    else:
        row = StoredObjectBlob(
            user_id=user_id,
            resource_type=resource_type,
            resource_id=resource_id,
            filename=sanitize_filename(filename),
            mime_type=mime_type or "application/octet-stream",
            byte_size=len(raw_bytes),
            object_key=obj_key if stored_external else "",
            data=payload_bytes,
        )
        db.add(row)
    db.commit()
    db.refresh(row)
    return row


def load_persistent_object(
    db: Session,
    *,
    user_id: int,
    resource_type: str,
    resource_id: int,
    restore_disk_path: Optional[str] = None,
) -> Optional[bytes]:
    """Load user-owned object bytes from Supabase Storage or DB blob, optionally restoring local disk cache."""
    row = (
        db.query(StoredObjectBlob)
        .filter(
            StoredObjectBlob.user_id == user_id,
            StoredObjectBlob.resource_type == resource_type,
            StoredObjectBlob.resource_id == resource_id,
        )
        .first()
    )
    if row is None:
        return None

    raw_bytes: Optional[bytes] = None
    if row.object_key:
        sb_url, sb_key, sb_bucket = _get_supabase_config()
        if sb_url and sb_key:
            raw_bytes = _supabase_download(sb_url, sb_key, sb_bucket, row.object_key)
    if raw_bytes is None and row.data is not None:
        raw_bytes = bytes(row.data)

    if raw_bytes is not None and restore_disk_path:
        try:
            target = Path(restore_disk_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw_bytes)
        except Exception:
            pass
    return raw_bytes


def delete_persistent_object(
    db: Session,
    *,
    user_id: int,
    resource_type: str,
    resource_id: int,
) -> bool:
    row = (
        db.query(StoredObjectBlob)
        .filter(
            StoredObjectBlob.user_id == user_id,
            StoredObjectBlob.resource_type == resource_type,
            StoredObjectBlob.resource_id == resource_id,
        )
        .first()
    )
    if row is None:
        return False
    if row.object_key:
        sb_url, sb_key, sb_bucket = _get_supabase_config()
        if sb_url and sb_key:
            _supabase_delete(sb_url, sb_key, sb_bucket, row.object_key)
    db.delete(row)
    db.commit()
    return True


def delete_all_user_objects(db: Session, user_id: int) -> int:
    rows = db.query(StoredObjectBlob).filter(StoredObjectBlob.user_id == user_id).all()
    sb_url, sb_key, sb_bucket = _get_supabase_config()
    for r in rows:
        if r.object_key and sb_url and sb_key:
            _supabase_delete(sb_url, sb_key, sb_bucket, r.object_key)
    count = (
        db.query(StoredObjectBlob)
        .filter(StoredObjectBlob.user_id == user_id)
        .delete(synchronize_session=False)
    )
    db.commit()
    return int(count or 0)
