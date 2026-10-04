"""
Audit logging service for security, compliance, and enterprise observability.
Sanitizes all payload details before persisting: redacting sensitive credentials,
API tokens, and proprietary document raw text.
"""
from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session
from app.models.audit import AuditLog

logger = logging.getLogger("shopdeck.audit")

SENSITIVE_KEYS = {
    "api_key", "password", "token", "secret", "authorization",
    "access_token", "private_key", "content", "raw_content", "text", "body"
}


def sanitize_details(details: dict[str, Any] | None) -> dict[str, Any]:
    """
    Recursively scrubs sensitive keys from audit log dictionaries.
    Replaces sensitive text with summary representations (e.g. length/hash).
    """
    if not details:
        return {}

    sanitized: dict[str, Any] = {}
    for k, v in details.items():
        k_lower = str(k).lower()
        if any(s in k_lower for s in SENSITIVE_KEYS):
            if isinstance(v, str):
                sanitized[k] = f"[REDACTED_LENGTH_{len(v)}]"
            else:
                sanitized[k] = "[REDACTED]"
        elif isinstance(v, dict):
            sanitized[k] = sanitize_details(v)
        elif isinstance(v, list):
            sanitized[k] = [
                sanitize_details(item) if isinstance(item, dict) else item
                for item in v[:50]  # Cap list logging
            ]
        else:
            sanitized[k] = v

    return sanitized


def log_audit_event(
    db: Session,
    *,
    action: str,
    resource_type: str,
    resource_id: str | None = None,
    user_id: UUID | None = None,
    details: dict[str, Any] | None = None,
    ip_address: str | None = None,
) -> AuditLog:
    """
    Persists a sanitized audit log entry.
    """
    safe_details = sanitize_details(details)

    audit_entry = AuditLog(
        user_id=user_id,
        action=action.upper(),
        resource_type=resource_type.lower(),
        resource_id=str(resource_id) if resource_id else None,
        details=safe_details,
        ip_address=ip_address,
    )
    db.add(audit_entry)
    try:
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.error("Failed to commit audit log entry: %s", exc)

    logger.info("AUDIT: [%s] resource=%s/%s user=%s", action, resource_type, resource_id, user_id)
    return audit_entry
