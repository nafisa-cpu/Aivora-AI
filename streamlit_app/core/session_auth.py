"""Authentication, guest provisioning, and strict user-session isolation for AIVORA Streamlit."""

from __future__ import annotations

from pathlib import Path
import re
import secrets
import shutil
from typing import Any, Optional
import uuid

from sqlalchemy import or_
from sqlalchemy.orm import Session
import streamlit as st

from app.ai.provider_manager import get_effective_default_model
from app.config import get_settings
from app.database.session import SessionLocal
from app.models.entities import User, UserSession, UserSettings
from app.security.auth import (
    create_access_token,
    decode_and_verify_token,
    hash_password,
    verify_password,
)

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_USERNAME_RE = re.compile(r"^[a-zA-Z0-9_.-]{3,50}$")


class AuthServiceError(Exception):
    """User-safe authentication/profile error."""


def serialize_user(user: User) -> dict[str, Any]:
    is_guest = bool(
        (user.username or "").startswith("guest_")
        and (user.email or "").endswith("@local.aivora")
    )
    return {
        "id": user.id,
        "username": user.username,
        "email": user.email,
        "full_name": user.full_name,
        "is_guest": is_guest,
    }


def provision_guest_session(db: Session) -> tuple[str, dict[str, Any]]:
    """Create an isolated guest user with default settings and active JWT session."""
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
    return token, serialize_user(guest)


def register_account(
    db: Session,
    *,
    username: str,
    email: str,
    full_name: str,
    password: str,
) -> tuple[str, dict[str, Any]]:
    clean_user = (username or "").strip()
    clean_email = (email or "").strip().lower()
    clean_name = (full_name or "").strip() or clean_user

    if not _USERNAME_RE.match(clean_user):
        raise AuthServiceError("Username must be 3-50 characters (letters, digits, _, ., -).")
    if not _EMAIL_RE.match(clean_email):
        raise AuthServiceError("Please enter a valid email address.")
    if len(password or "") < 8:
        raise AuthServiceError("Password must be at least 8 characters long.")

    existing = (
        db.query(User)
        .filter(or_(User.username == clean_user, User.email == clean_email))
        .first()
    )
    if existing is not None:
        raise AuthServiceError("An account with that username or email already exists.")

    user = User(
        username=clean_user,
        email=clean_email,
        full_name=clean_name[:120],
        password_hash=hash_password(password),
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
    return token, serialize_user(user)


def login_account(
    db: Session,
    *,
    identifier: str,
    password: str,
) -> tuple[str, dict[str, Any]]:
    ident = (identifier or "").strip()
    if not ident or not password:
        raise AuthServiceError("Please enter both username/email and password.")

    user = (
        db.query(User)
        .filter(or_(User.username == ident, User.email == ident.lower()))
        .first()
    )
    if user is None or not verify_password(password, user.password_hash):
        raise AuthServiceError("Invalid username/email or password.")

    token = create_access_token(user.id, db)
    return token, serialize_user(user)


def resolve_user_from_token(db: Session, token: str) -> Optional[User]:
    if not token:
        return None
    try:
        user, _session = decode_and_verify_token(token, db)
        return user
    except Exception:
        return None


def revoke_session_token(db: Session, token: str) -> bool:
    if not token:
        return False
    try:
        _, session_row = decode_and_verify_token(token, db)
        session_row.revoked = True
        db.commit()
        return True
    except Exception:
        return False


def update_profile(db: Session, user_id: int, full_name: str) -> dict[str, Any]:
    clean_name = (full_name or "").strip()
    if len(clean_name) < 1 or len(clean_name) > 120:
        raise AuthServiceError("Full name must be between 1 and 120 characters.")
    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        raise AuthServiceError("Account not found.")
    user.full_name = clean_name
    db.commit()
    db.refresh(user)
    return serialize_user(user)


def delete_account(db: Session, user_id: int, password: str = "") -> None:
    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        raise AuthServiceError("Account not found.")
    is_guest = serialize_user(user)["is_guest"]
    if not is_guest and not verify_password(password or "", user.password_hash):
        raise AuthServiceError("Incorrect password.")

    settings = get_settings()
    user_upload_dir = Path(settings.UPLOAD_DIR).resolve() / f"user_{user.id}"
    if user_upload_dir.exists():
        shutil.rmtree(user_upload_dir, ignore_errors=True)

    try:
        from services.object_storage import delete_all_user_objects

        delete_all_user_objects(db, user.id)
    except Exception:
        pass

    db.delete(user)
    db.commit()


def _get_cookie_manager():
    """Lazily initialize optional cookie manager without breaking headless AppTest runs."""
    try:
        import extra_streamlit_components as stx

        if "_aivora_cookie_mgr" not in st.session_state:
            st.session_state["_aivora_cookie_mgr"] = stx.CookieManager(key="aivora_cookies")
        return st.session_state["_aivora_cookie_mgr"]
    except Exception:
        return None


def _read_cookie_token(cookie_mgr) -> str:
    # Prefer synchronous HTTP request cookies in Streamlit >= 1.37 so browser refresh preserves user/guest identity immediately.
    try:
        ctx_cookies = getattr(getattr(st, "context", None), "cookies", None)
        if ctx_cookies is not None:
            raw_tok = ctx_cookies.get("aivora_token")
            if raw_tok and str(raw_tok).strip():
                return str(raw_tok).strip()
    except Exception:
        pass

    if cookie_mgr is None:
        return ""
    try:
        val = cookie_mgr.get("aivora_token")
        return str(val or "").strip()
    except Exception:
        return ""


def _write_cookie_token(cookie_mgr, token: str) -> None:
    if cookie_mgr is None:
        return
    try:
        if token:
            cookie_mgr.set("aivora_token", token, key="set_aivora_tok")
        else:
            cookie_mgr.delete("aivora_token", key="del_aivora_tok")
    except Exception:
        pass


def set_session_auth(token: str, user_dict: dict[str, Any], *, sync_cookie: bool = True) -> None:
    st.session_state["auth_token"] = token
    st.session_state["current_user"] = user_dict
    if sync_cookie:
        _write_cookie_token(_get_cookie_manager(), token)


def ensure_active_user(*, use_cookies: bool = True) -> dict[str, Any]:
    """Ensure the Streamlit session holds a valid authenticated user (auto-guest fallback)."""
    token = str(st.session_state.get("auth_token") or "").strip()
    cookie_mgr = _get_cookie_manager() if use_cookies else None

    if not token and cookie_mgr is not None:
        token = _read_cookie_token(cookie_mgr)

    with SessionLocal() as db:
        if token:
            user = resolve_user_from_token(db, token)
            if user is not None:
                user_dict = serialize_user(user)
                st.session_state["auth_token"] = token
                st.session_state["current_user"] = user_dict
                return user_dict

        new_token, user_dict = provision_guest_session(db)
        set_session_auth(new_token, user_dict, sync_cookie=use_cookies)
        return user_dict
