import re
from sqlalchemy.orm import Session

from app.models.entities import Conversation, Memory, Message
from app.security.guards import contains_sensitive_pii


def get_relevant_memories(db: Session, user_id: int, query: str, limit: int = 8) -> list[Memory]:
    memories = (
        db.query(Memory)
        .filter(Memory.user_id == user_id)
        .order_by(Memory.updated_at.desc())
        .all()
    )
    if not memories:
        return []

    query_tokens = set(re.findall(r"[a-zA-Z0-9_]+", (query or "").lower()))

    def score(mem: Memory) -> tuple[int, int]:
        mem_tokens = set(re.findall(r"[a-zA-Z0-9_]+", (mem.content or "").lower()))
        overlap = len(query_tokens & mem_tokens)
        is_pref = 1 if mem.category == "preference" else 0
        return (overlap + is_pref, mem.id)

    ranked = sorted(memories, key=score, reverse=True)
    return ranked[:limit]


def create_user_memory(
    db: Session,
    user_id: int,
    category: str,
    content: str,
    source: str = "user",
) -> Memory:
    if source == "auto" and contains_sensitive_pii(content):
        raise ValueError("Refusing to automatically store sensitive personal information.")

    mem = Memory(
        user_id=user_id,
        category=category.strip()[:40] or "preference",
        content=content.strip(),
        source=source,
    )
    db.add(mem)
    db.commit()
    db.refresh(mem)
    return mem


def update_conversation_summary_if_needed(
    db: Session,
    conversation: Conversation,
    keep_recent: int = 14,
) -> None:
    """Create a deterministic compact summary of older turns when a chat exceeds keep_recent."""
    messages = (
        db.query(Message)
        .filter(Message.conversation_id == conversation.id)
        .order_by(Message.id.asc())
        .all()
    )
    if len(messages) <= keep_recent:
        return

    older = messages[:-keep_recent]
    snippets = []
    for msg in older[-10:]:
        prefix = "User" if msg.role == "user" else "Aivora"
        cleaned = " ".join((msg.content or "").split())[:160]
        if cleaned and not contains_sensitive_pii(cleaned):
            snippets.append(f"{prefix}: {cleaned}")

    if snippets:
        conversation.summary = " | ".join(snippets)[:1500]
        db.commit()
