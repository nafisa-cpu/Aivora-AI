from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.models.entities import Memory, User
from app.schemas.api_schemas import MemoryCreateRequest, MemoryOut, MemoryUpdateRequest
from app.security.auth import get_current_user
from app.services.memory_service import create_user_memory

router = APIRouter(prefix="/memories", tags=["Memories"])


@router.get("")
def list_memories(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    items = (
        db.query(Memory)
        .filter(Memory.user_id == current_user.id)
        .order_by(Memory.updated_at.desc())
        .all()
    )
    return {"items": [MemoryOut.model_validate(m) for m in items]}


@router.post("", response_model=MemoryOut)
def create_memory(
    payload: MemoryCreateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    mem = create_user_memory(
        db=db,
        user_id=current_user.id,
        category=payload.category,
        content=payload.content,
        source="user",
    )
    return mem


@router.patch("/{memory_id}", response_model=MemoryOut)
def update_memory(
    memory_id: int,
    payload: MemoryUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    mem = (
        db.query(Memory)
        .filter(Memory.id == memory_id, Memory.user_id == current_user.id)
        .first()
    )
    if not mem:
        raise HTTPException(status_code=404, detail="Memory not found.")

    if payload.category is not None:
        mem.category = payload.category.strip()[:40] or mem.category
    if payload.content is not None:
        cleaned = payload.content.strip()
        if len(cleaned) < 2:
            raise HTTPException(status_code=400, detail="Memory content must be at least 2 characters.")
        mem.content = cleaned
    db.commit()
    db.refresh(mem)
    return mem


@router.delete("/{memory_id}")
def delete_memory(
    memory_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    mem = (
        db.query(Memory)
        .filter(Memory.id == memory_id, Memory.user_id == current_user.id)
        .first()
    )
    if not mem:
        raise HTTPException(status_code=404, detail="Memory not found.")
    db.delete(mem)
    db.commit()
    return {"message": "Memory deleted."}
