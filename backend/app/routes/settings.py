from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.ai.provider_manager import get_effective_default_model
from app.database.session import get_db
from app.models.entities import User, UserSettings
from app.schemas.api_schemas import SettingsSchema
from app.security.auth import get_current_user

router = APIRouter(prefix="/settings", tags=["Settings"])


def _get_or_create_settings(db: Session, user_id: int) -> UserSettings:
    row = db.query(UserSettings).filter(UserSettings.user_id == user_id).first()
    if not row:
        row = UserSettings(
            user_id=user_id,
            preferred_model=get_effective_default_model(),
        )
        db.add(row)
        db.commit()
        db.refresh(row)
    return row


@router.get("", response_model=SettingsSchema)
def get_user_settings(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return _get_or_create_settings(db, current_user.id)


@router.put("", response_model=SettingsSchema)
def update_user_settings(
    payload: SettingsSchema,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    row = _get_or_create_settings(db, current_user.id)
    for field, value in payload.model_dump().items():
        setattr(row, field, value)
    db.commit()
    db.refresh(row)
    return row
