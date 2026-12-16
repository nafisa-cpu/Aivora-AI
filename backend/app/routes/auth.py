import secrets
import shutil
import uuid
from pathlib import Path
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.ai.provider_manager import get_effective_default_model
from app.config import get_settings
from app.database.session import get_db
from app.models.entities import User, UserSettings
from app.schemas.api_schemas import (
    AuthResponse,
    DeleteAccountRequest,
    LoginRequest,
    ProfileUpdateRequest,
    RegisterRequest,
    UserOut,
)
from app.security.auth import (
    create_access_token,
    get_current_user,
    get_current_user_and_session,
    hash_password,
    verify_password,
)
from app.security.guards import enforce_rate_limit

router = APIRouter(prefix="/auth", tags=["Authentication"], dependencies=[Depends(enforce_rate_limit)])


@router.post("/register", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
def register(payload: RegisterRequest, db: Session = Depends(get_db)):
    existing = (
        db.query(User)
        .filter(or_(User.username == payload.username, User.email == payload.email))
        .first()
    )
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A user with that username or email already exists.",
        )

    user = User(
        username=payload.username,
        email=payload.email,
        full_name=payload.full_name.strip(),
        password_hash=hash_password(payload.password),
    )
    db.add(user)
    db.flush()

    settings = UserSettings(
        user_id=user.id,
        preferred_model=get_effective_default_model(),
    )
    db.add(settings)
    db.commit()
    db.refresh(user)

    token = create_access_token(user.id, db)
    return AuthResponse(access_token=token, user=UserOut.model_validate(user))


@router.post("/guest", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
def create_guest_session(db: Session = Depends(get_db)):
    """Provision an isolated browser-local session so visitors can chat directly without blocking on a login screen."""
    suffix = uuid.uuid4().hex[:10]
    guest = User(
        username=f"guest_{suffix}",
        email=f"guest_{suffix}@local.aivora",
        full_name="AIVORA Explorer",
        password_hash=hash_password(secrets.token_urlsafe(24)),
    )
    db.add(guest)
    db.flush()

    settings = UserSettings(
        user_id=guest.id,
        preferred_model=get_effective_default_model(),
    )
    db.add(settings)
    db.commit()
    db.refresh(guest)

    token = create_access_token(guest.id, db)
    return AuthResponse(access_token=token, user=UserOut.model_validate(guest))


@router.post("/login", response_model=AuthResponse)
def login(payload: LoginRequest, db: Session = Depends(get_db)):
    ident = payload.identifier.strip()
    user = (
        db.query(User)
        .filter(or_(User.username == ident, User.email == ident.lower()))
        .first()
    )
    if not user or not verify_password(payload.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username/email or password.",
        )

    token = create_access_token(user.id, db)
    return AuthResponse(access_token=token, user=UserOut.model_validate(user))


@router.post("/guest", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
def create_guest_session(db: Session = Depends(get_db)):
    """Provision an isolated browser-local session so visitors can chat directly without blocking on a login screen."""
    suffix = uuid.uuid4().hex[:10]
    guest = User(
        username=f"guest_{suffix}",
        email=f"guest_{suffix}@local.aivora",
        full_name="AIVORA Explorer",
        password_hash=hash_password(secrets.token_urlsafe(24)),
    )
    db.add(guest)
    db.flush()

    settings = UserSettings(
        user_id=guest.id,
        preferred_model=get_effective_default_model(),
    )
    db.add(settings)
    db.commit()
    db.refresh(guest)

    token = create_access_token(guest.id, db)
    return AuthResponse(access_token=token, user=UserOut.model_validate(guest))


@router.post("/logout")
def logout(
    pair=Depends(get_current_user_and_session),
    db: Session = Depends(get_db),
):
    _, session_row = pair
    session_row.revoked = True
    db.commit()
    return {"message": "Logged out successfully."}


@router.get("/me", response_model=UserOut)
def get_me(current_user: User = Depends(get_current_user)):
    return current_user


@router.patch("/profile", response_model=UserOut)
def update_profile(
    payload: ProfileUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    current_user.full_name = payload.full_name.strip()
    db.commit()
    db.refresh(current_user)
    return current_user


@router.delete("/account")
def delete_account(
    payload: DeleteAccountRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not verify_password(payload.password, current_user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Incorrect password.",
        )

    settings = get_settings()
    user_upload_dir = Path(settings.UPLOAD_DIR).resolve() / f"user_{current_user.id}"
    if user_upload_dir.exists():
        shutil.rmtree(user_upload_dir, ignore_errors=True)

    db.delete(current_user)
    db.commit()
    return {"message": "Account and all associated data deleted permanently."}
