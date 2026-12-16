"""User-isolated persistence helpers for conversations, messages, memories, and settings."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.ai.provider_manager import get_effective_default_model
from app.models.entities import Conversation, Memory, Message, UserSettings
from app.security.guards import contains_sensitive_pii
from app.services.memory_service import create_user_memory


def serialize_conversation(conv: Conversation) -> dict[str, Any]:
    return {
        "id": conv.id,
        "user_id": conv.user_id,
        "title": conv.title,
        "is_saved": bool(conv.is_saved),
        "summary": conv.summary or "",
        "created_at": conv.created_at,
        "updated_at": conv.updated_at,
    }


def serialize_message(msg: Message) -> dict[str, Any]:
    return {
        "id": msg.id,
        "conversation_id": msg.conversation_id,
        "user_id": msg.user_id,
        "role": msg.role,
        "content": msg.content,
        "metadata": dict(msg.metadata_json or {}),
        "created_at": msg.created_at,
    }


def serialize_memory(mem: Memory) -> dict[str, Any]:
    return {
        "id": mem.id,
        "user_id": mem.user_id,
        "category": mem.category,
        "content": mem.content,
        "source": mem.source,
        "created_at": mem.created_at,
        "updated_at": mem.updated_at,
    }


def serialize_settings(row: UserSettings) -> dict[str, Any]:
    return {
        "theme": row.theme or "dark",
        "language": row.language or "auto",
        "preferred_model": row.preferred_model or get_effective_default_model(),
        "response_style": row.response_style or "balanced",
        "memory_enabled": bool(row.memory_enabled),
        "voice_auto_speak": bool(row.voice_auto_speak),
        "voice_rate": float(row.voice_rate or 1.0),
        "voice_uri": row.voice_uri or "",
    }


def list_conversations(
    db: Session,
    user_id: int,
    *,
    search: str = "",
    saved_only: bool = False,
    page: int = 1,
    page_size: int = 25,
) -> dict[str, Any]:
    q = db.query(Conversation).filter(Conversation.user_id == user_id)
    if saved_only:
        q = q.filter(Conversation.is_saved.is_(True))
    cleaned_search = (search or "").strip()
    if cleaned_search:
        q = q.filter(Conversation.title.ilike(f"%{cleaned_search}%"))

    total = q.count()
    items = (
        q.order_by(Conversation.updated_at.desc(), Conversation.id.desc())
        .offset((max(1, page) - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return {
        "total": total,
        "items": [serialize_conversation(c) for c in items],
    }


def create_conversation(
    db: Session,
    user_id: int,
    title: str = "New Conversation",
) -> dict[str, Any]:
    conv = Conversation(
        user_id=user_id,
        title=(title or "New Conversation").strip()[:200] or "New Conversation",
    )
    db.add(conv)
    db.commit()
    db.refresh(conv)
    return serialize_conversation(conv)


def get_conversation_with_messages(
    db: Session,
    user_id: int,
    conversation_id: int,
) -> Optional[dict[str, Any]]:
    conv = (
        db.query(Conversation)
        .filter(Conversation.id == conversation_id, Conversation.user_id == user_id)
        .first()
    )
    if conv is None:
        return None
    messages = (
        db.query(Message)
        .filter(Message.conversation_id == conv.id, Message.user_id == user_id)
        .order_by(Message.id.asc())
        .all()
    )
    return {
        "conversation": serialize_conversation(conv),
        "messages": [serialize_message(m) for m in messages],
    }


def update_conversation(
    db: Session,
    user_id: int,
    conversation_id: int,
    *,
    title: Optional[str] = None,
    is_saved: Optional[bool] = None,
) -> Optional[dict[str, Any]]:
    conv = (
        db.query(Conversation)
        .filter(Conversation.id == conversation_id, Conversation.user_id == user_id)
        .first()
    )
    if conv is None:
        return None
    if title is not None:
        cleaned = title.strip()[:200]
        if cleaned:
            conv.title = cleaned
    if is_saved is not None:
        conv.is_saved = bool(is_saved)
    conv.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(conv)
    return serialize_conversation(conv)


def delete_conversation(db: Session, user_id: int, conversation_id: int) -> bool:
    conv = (
        db.query(Conversation)
        .filter(Conversation.id == conversation_id, Conversation.user_id == user_id)
        .first()
    )
    if conv is None:
        return False
    db.delete(conv)
    db.commit()
    return True


def clear_all_conversations(db: Session, user_id: int) -> int:
    count = (
        db.query(Conversation)
        .filter(Conversation.user_id == user_id)
        .delete(synchronize_session=False)
    )
    db.commit()
    return int(count or 0)


def delete_message(
    db: Session,
    user_id: int,
    conversation_id: int,
    message_id: int,
) -> bool:
    msg = (
        db.query(Message)
        .filter(
            Message.id == message_id,
            Message.conversation_id == conversation_id,
            Message.user_id == user_id,
        )
        .first()
    )
    if msg is None:
        return False
    db.delete(msg)
    db.commit()
    return True


def list_memories(db: Session, user_id: int) -> list[dict[str, Any]]:
    rows = (
        db.query(Memory)
        .filter(Memory.user_id == user_id)
        .order_by(Memory.updated_at.desc(), Memory.id.desc())
        .all()
    )
    return [serialize_memory(r) for r in rows]


def add_memory(
    db: Session,
    user_id: int,
    *,
    category: str,
    content: str,
    source: str = "user",
) -> dict[str, Any]:
    cleaned = (content or "").strip()
    if len(cleaned) < 2 or len(cleaned) > 1000:
        raise ValueError("Memory content must be between 2 and 1000 characters.")
    if source == "auto" and contains_sensitive_pii(cleaned):
        raise ValueError("Refusing to automatically store sensitive personal information.")
    row = create_user_memory(
        db=db,
        user_id=user_id,
        category=category or "preference",
        content=cleaned,
        source=source,
    )
    return serialize_memory(row)


def update_memory(
    db: Session,
    user_id: int,
    memory_id: int,
    *,
    category: Optional[str] = None,
    content: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    mem = (
        db.query(Memory)
        .filter(Memory.id == memory_id, Memory.user_id == user_id)
        .first()
    )
    if mem is None:
        return None
    if category is not None:
        mem.category = category.strip()[:40] or mem.category
    if content is not None:
        cleaned = content.strip()
        if len(cleaned) < 2 or len(cleaned) > 1000:
            raise ValueError("Memory content must be between 2 and 1000 characters.")
        mem.content = cleaned
    db.commit()
    db.refresh(mem)
    return serialize_memory(mem)


def delete_memory(db: Session, user_id: int, memory_id: int) -> bool:
    mem = (
        db.query(Memory)
        .filter(Memory.id == memory_id, Memory.user_id == user_id)
        .first()
    )
    if mem is None:
        return False
    db.delete(mem)
    db.commit()
    return True


def get_or_create_settings(db: Session, user_id: int) -> dict[str, Any]:
    row = db.query(UserSettings).filter(UserSettings.user_id == user_id).first()
    if row is None:
        row = UserSettings(
            user_id=user_id,
            preferred_model=get_effective_default_model(),
        )
        db.add(row)
        db.commit()
        db.refresh(row)
    return serialize_settings(row)


def update_settings(db: Session, user_id: int, **updates: Any) -> dict[str, Any]:
    row = db.query(UserSettings).filter(UserSettings.user_id == user_id).first()
    if row is None:
        row = UserSettings(
            user_id=user_id,
            preferred_model=get_effective_default_model(),
        )
        db.add(row)
        db.flush()

    allowed_fields = {
        "theme",
        "language",
        "preferred_model",
        "response_style",
        "memory_enabled",
        "voice_auto_speak",
        "voice_rate",
        "voice_uri",
    }
    for k, v in updates.items():
        if k in allowed_fields and v is not None:
            setattr(row, k, v)
    db.commit()
    db.refresh(row)
    return serialize_settings(row)
