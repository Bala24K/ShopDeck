"""
Authentication and Authorization endpoints (Registration, Login, Token generation).
"""
from __future__ import annotations

from datetime import timedelta
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database.session import get_db
from app.models.user import User
from app.security.auth import (
    create_access_token,
    get_current_user_optional,
    hash_password,
    verify_password,
)
from app.security.startup import SELF_REGISTRATION_ROLE, auth_enforced
from app.services.audit_service import log_audit_event

settings = get_settings()
router = APIRouter(prefix="/auth", tags=["auth"])


class RegisterRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=255)
    password: str = Field(..., min_length=8, max_length=128)
    # Accepted only so old clients that send role="user" keep working. The
    # role is never taken from the request: every self-registered account
    # is "user"; anything else is refused with 403.
    role: str | None = None


class LoginRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=255)
    password: str = Field(..., min_length=6)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user_id: str
    email: str
    role: str


@router.post("/register", response_model=TokenResponse)
def register_user(payload: RegisterRequest, db: Session = Depends(get_db)):
    """Registers a new account with role "user" and returns a JWT. Roles are
    never self-assigned; an administrator grants them with
    `python -m app.security.set_role`."""
    if payload.role not in (None, SELF_REGISTRATION_ROLE):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Roles can't be chosen at registration; every new account is a 'user'.",
        )
    existing = db.query(User).filter(User.email == payload.email).first()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A user with this email already exists",
        )

    user = User(
        email=payload.email,
        hashed_password=hash_password(payload.password),
        role=SELF_REGISTRATION_ROLE,
    )
    db.add(user)
    db.commit()
    db.refresh(user)

    log_audit_event(
        db,
        action="USER_REGISTER",
        resource_type="user",
        resource_id=str(user.id),
        user_id=user.id,
        details={"email": user.email, "role": user.role},
    )

    token = create_access_token({"sub": str(user.id), "role": user.role})
    return TokenResponse(
        access_token=token,
        token_type="bearer",
        user_id=str(user.id),
        email=user.email,
        role=user.role,
    )


@router.post("/login", response_model=TokenResponse)
def login_user(payload: LoginRequest, db: Session = Depends(get_db)):
    """Authenticates credentials and returns JWT bearer token."""
    user = db.query(User).filter(User.email == payload.email).first()
    if not user or not verify_password(payload.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )

    log_audit_event(
        db,
        action="USER_LOGIN",
        resource_type="user",
        resource_id=str(user.id),
        user_id=user.id,
        details={"email": user.email},
    )

    token = create_access_token({"sub": str(user.id), "role": user.role})
    return TokenResponse(
        access_token=token,
        token_type="bearer",
        user_id=str(user.id),
        email=user.email,
        role=user.role,
    )


@router.get("/config")
def auth_config():
    """Public: tells the frontend whether it must sign in before using the app."""
    return {"auth_required": auth_enforced(settings)}


@router.get("/me")
def get_me(current_user: User = Depends(get_current_user_optional)):
    """Returns profile and role of authenticated user."""
    return {
        "id": str(current_user.id),
        "email": current_user.email,
        "role": getattr(current_user, "role", "user"),
        "created_at": current_user.created_at.isoformat(),
    }
