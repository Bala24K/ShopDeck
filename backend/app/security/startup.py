"""Startup-time security checks."""
from __future__ import annotations

from app.config import Settings

DEFAULT_DEV_JWT_SECRET = "shopdeck-enterprise-rnd-secret-key-2026"
MIN_SECRET_LENGTH = 32


class InsecureConfigurationError(RuntimeError):
    pass


def validate_security_settings(settings: Settings) -> None:
    """Outside development, refuse to start with a guessable JWT secret:
    anyone who knows the default (it is in the repository) could mint admin
    tokens."""
    if settings.app_env.lower() == "development":
        return
    secret = settings.jwt_secret_key or ""
    if secret == DEFAULT_DEV_JWT_SECRET or len(secret) < MIN_SECRET_LENGTH:
        raise InsecureConfigurationError(
            f"APP_ENV={settings.app_env!r} requires JWT_SECRET_KEY to be set to a random value of at least "
            f"{MIN_SECRET_LENGTH} characters (e.g. `python -c \"import secrets; print(secrets.token_urlsafe(48))\"`)."
        )


SELF_REGISTRATION_ROLE = "user"  # the only role /auth/register can create


def auth_enforced(settings: Settings) -> bool:
    """True when every user-data request must carry a valid token. The
    anonymous default-user fallback exists only for local development, and
    only when AUTH_REQUIRED is off; any other APP_ENV always enforces."""
    return bool(settings.auth_required) or settings.app_env.lower() != "development"
