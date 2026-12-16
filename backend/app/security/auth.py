from datetime import datetime, timedelta, timezone
import uuid
import bcrypt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import jwt
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database.session import get_db
from app.models.entities import User, UserSession

bearer_scheme = HTTPBearer(auto_error=False)


def hash_password(password: str) -> str:
    salt = bcrypt.gensalt(rounds=12)
    return bcrypt.hashpw(password.encode("utf-8"), salt).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except Exception:
        return False


def create_access_token(user_id: int, db: Session) -> str:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    jti = uuid.uuid4().hex

    session_row = UserSession(
        user_id=user_id,
        jti=jti,
        expires_at=expires_at,
        revoked=False,
    )
    db.add(session_row)
    db.commit()

    payload = {
        "sub": str(user_id),
        "jti": jti,
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    return jwt.encode(payload, settings.effective_secret_key, algorithm="HS256")


def decode_and_verify_token(token: str, db: Session) -> tuple[User, UserSession]:
    settings = get_settings()
    try:
        payload = jwt.decode(token, settings.effective_secret_key, algorithms=["HS256"])
        user_id = int(payload.get("sub", "0"))
        jti = payload.get("jti", "")
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired authentication token.",
        )

    session_row = (
        db.query(UserSession)
        .filter(UserSession.jti == jti, UserSession.user_id == user_id)
        .first()
    )
    if not session_row or session_row.revoked:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session has expired or been logged out.",
        )

    exp = session_row.expires_at
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    if exp < datetime.now(timezone.utc):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session has expired. Please sign in again.",
        )

    user = db.query(User).filter(User.id == user_id, User.is_active.is_(True)).first()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User account not found or inactive.",
        )
    return user, session_row


def get_current_user_and_session(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> tuple[User, UserSession]:
    if not credentials or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )
    return decode_and_verify_token(credentials.credentials, db)


def get_current_user(
    pair: tuple[User, UserSession] = Depends(get_current_user_and_session),
) -> User:
    return pair[0]
