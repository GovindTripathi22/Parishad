"""
Parishad — Enterprise Role-Based Access Control (RBAC), Constant-Time Key Verification & Separation of Duties.

Replaces substring role matching with constant-time SHA-256 digest comparison,
removes silent admin fallback in production, enforces role scopes,
and blocks self-approval.
"""
from __future__ import annotations

import enum
import hashlib
import hmac
import logging
import os
import secrets
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional

from fastapi import Depends, Header, HTTPException, Request, status
from pydantic import BaseModel

from app.config import get_settings

logger = logging.getLogger("parishad.auth")


class Role(str, enum.Enum):
    VIEWER = "viewer"
    ENGINEER = "engineer"
    REVIEWER = "reviewer"
    AUDITOR = "auditor"
    ADMIN = "admin"


ROLE_HIERARCHY: dict[Role, int] = {
    Role.VIEWER: 1,
    Role.ENGINEER: 2,
    Role.REVIEWER: 3,
    Role.AUDITOR: 4,
    Role.ADMIN: 5,
}

ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "viewer": frozenset({"docs:read", "brain:query", "ledger:read"}),
    "engineer": frozenset(
        {"docs:read", "brain:query", "ledger:read", "check:submit", "ocr:submit"}
    ),
    "reviewer": frozenset(
        {
            "docs:read",
            "brain:query",
            "ledger:read",
            "check:submit",
            "ocr:submit",
            "approvals:read",
            "approvals:decide",
        }
    ),
    "auditor": frozenset(
        {
            "docs:read",
            "brain:query",
            "ledger:read",
            "ledger:verify",
            "ledger:export",
            "approvals:read",
            "system:sql",
            "system:verify",
        }
    ),
    "admin": frozenset({"*"}),
}


class AuthUser(BaseModel):
    user_id: str
    username: str
    role: Role
    org_id: str = "org_default"
    permissions: frozenset[str] = field(default_factory=frozenset)
    auth_method: str = "api_key"
    is_authenticated: bool = True

    model_config = {"arbitrary_types_allowed": True}

    def has_role(self, *allowed_roles: str | Role) -> bool:
        if self.role == Role.ADMIN or getattr(self.role, "value", self.role) == "admin":
            return True
        for r in allowed_roles:
            r_str = getattr(r, "value", str(r)).lower()
            if getattr(self.role, "value", str(self.role)).lower() == r_str:
                return True
        return False

    def has_permission(self, permission: str) -> bool:
        if self.role == Role.ADMIN or getattr(self.role, "value", self.role) == "admin" or "*" in self.permissions:
            return True
        return permission in self.permissions


AuthenticatedUser = AuthUser


def _sha256_hex(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def constant_time_key_match(provided: str, expected: str) -> bool:
    if not provided or not expected:
        return False
    d1 = _sha256_hex(provided)
    d2 = _sha256_hex(expected)
    return hmac.compare_digest(d1, d2)


def _build_key_registry() -> dict[str, AuthUser]:
    """
    Maps SHA-256 digests of configured API keys to explicit identities.
    Never infers role from substring matching.
    """
    settings = get_settings()

    admin_key = os.getenv("PARISHAD_ADMIN_KEY", getattr(settings, "ADMIN_API_KEY", "parishad-admin-key-2026"))
    reviewer_key = os.getenv("PARISHAD_REVIEWER_KEY", getattr(settings, "REVIEWER_API_KEY", "reviewer-key"))
    engineer_key = os.getenv("PARISHAD_ENGINEER_KEY", getattr(settings, "ENGINEER_API_KEY", "engineer-key"))
    auditor_key = os.getenv("PARISHAD_AUDITOR_KEY", getattr(settings, "AUDITOR_API_KEY", "auditor-key"))
    viewer_key = os.getenv("PARISHAD_VIEWER_KEY", getattr(settings, "VIEWER_API_KEY", "viewer-key"))

    registry: dict[str, AuthUser] = {}

    # Primary keys
    keys_map = [
        (admin_key, "usr_admin_01", "admin", Role.ADMIN),
        (reviewer_key, "usr_reviewer_01", "lead_reviewer", Role.REVIEWER),
        (engineer_key, "usr_engineer_01", "staff_engineer", Role.ENGINEER),
        (auditor_key, "usr_auditor_01", "compliance_auditor", Role.AUDITOR),
        (viewer_key, "usr_viewer_01", "guest_viewer", Role.VIEWER),
        # Legacy/Standard aliases
        ("parishad-admin-key", "usr_admin_01", "admin", Role.ADMIN),
        ("parishad-reviewer-key", "usr_reviewer_01", "lead_reviewer", Role.REVIEWER),
        ("parishad-engineer-key", "usr_engineer_01", "staff_engineer", Role.ENGINEER),
        ("parishad-auditor-key", "usr_auditor_01", "compliance_auditor", Role.AUDITOR),
        ("parishad-viewer-key", "usr_viewer_01", "guest_viewer", Role.VIEWER),
    ]

    for key_val, uid, uname, r_enum in keys_map:
        if key_val:
            registry[_sha256_hex(key_val)] = AuthUser(
                user_id=uid,
                username=uname,
                role=r_enum,
                org_id="org_default",
                permissions=ROLE_PERMISSIONS[r_enum.value],
                auth_method="api_key",
            )

    return registry


def is_production_mode() -> bool:
    env = os.getenv("ENV", os.getenv("PARISHAD_ENV", os.getenv("ENVIRONMENT", "development"))).lower()
    return env == "production"


def validate_production_security() -> None:
    """Fail-closed startup guard when running in production mode."""
    if not is_production_mode():
        return
    secret_key = os.getenv("SECRET_KEY", "")
    admin_key = os.getenv("PARISHAD_ADMIN_KEY", "")
    cors = os.getenv("CORS_ORIGINS", "*")
    if not secret_key or "dev" in secret_key.lower() or len(secret_key) < 32:
        raise RuntimeError("CRITICAL: Refusing to start in production with a weak or default SECRET_KEY.")
    if not admin_key or admin_key in ("parishad-admin-key-2026", "parishad-admin-key"):
        raise RuntimeError("CRITICAL: Refusing to start in production with default PARISHAD_ADMIN_KEY.")
    if "*" in cors:
        raise RuntimeError("CRITICAL: Wildcard CORS_ORIGINS ('*') is forbidden in production.")


async def get_current_user(
    request: Request,
    x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    x_parishad_role: Optional[str] = Header(default=None, alias="X-Parishad-Role"),
    x_user_role: Optional[str] = Header(default=None, alias="X-User-Role"),
    x_user_id: Optional[str] = Header(default=None, alias="X-User-Id"),
) -> AuthUser:
    token = x_api_key
    if not token and authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()

    registry = _build_key_registry()

    if token:
        candidate_digest = _sha256_hex(token)
        for stored_digest, user in registry.items():
            if hmac.compare_digest(candidate_digest, stored_digest):
                if x_user_id and not is_production_mode():
                    return AuthUser(
                        user_id=x_user_id.strip()[:64],
                        username=user.username,
                        org_id=user.org_id,
                        role=user.role,
                        permissions=user.permissions,
                        auth_method="api_key",
                    )
                return user
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or unrecognized API key credential.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Interactive Demo Persona Header: ONLY honored outside production when explicitly sent
    role_header = x_parishad_role or x_user_role
    if not is_production_mode() and role_header:
        role_clean = role_header.strip().lower()
        matched_role = None
        for r in Role:
            if r.value == role_clean:
                matched_role = r
                break
        if matched_role:
            return AuthUser(
                user_id=(x_user_id or f"usr_{role_clean}_demo").strip()[:64],
                username=f"demo_{role_clean}",
                org_id="org_default",
                role=matched_role,
                permissions=ROLE_PERMISSIONS[role_clean],
                auth_method="demo_persona_header",
            )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Invalid role '{role_clean}'.",
        )

    # Non-production mode zero-config fallback: default to dev admin
    if not is_production_mode():
        return AuthUser(
            user_id="usr_dev_admin",
            username="dev_admin",
            role=Role.ADMIN,
            org_id="org_default",
            permissions=ROLE_PERMISSIONS["admin"],
            auth_method="dev_fallback_admin",
        )

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required. Provide X-API-Key or Authorization Bearer token.",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_optional_user(
    request: Request,
    x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    x_parishad_role: Optional[str] = Header(default=None, alias="X-Parishad-Role"),
    x_user_role: Optional[str] = Header(default=None, alias="X-User-Role"),
    x_user_id: Optional[str] = Header(default=None, alias="X-User-Id"),
) -> AuthUser:
    """Used for read-only/demo endpoints in development; still enforces auth in production."""
    try:
        return await get_current_user(request, x_api_key, authorization, x_parishad_role, x_user_role, x_user_id)
    except HTTPException:
        if is_production_mode():
            raise
        return AuthUser(
            user_id="usr_viewer_anon",
            username="guest_viewer",
            org_id="org_default",
            role=Role.VIEWER,
            permissions=ROLE_PERMISSIONS["viewer"],
            auth_method="dev_fallback_viewer",
        )


def require_role(min_role: Role | str) -> Callable:
    """Dependency factory ensuring current caller meets minimum role hierarchy requirements."""
    req_role = min_role if isinstance(min_role, Role) else Role(str(min_role).lower())

    async def _role_checker(user: AuthUser = Depends(get_current_user)) -> AuthUser:
        user_level = ROLE_HIERARCHY.get(user.role, 0)
        required_level = ROLE_HIERARCHY.get(req_role, 0)
        if user_level < required_level:
            logger.warning(
                "Access denied for user '%s' (role: %s). Requires minimum role: %s",
                user.username,
                user.role.value,
                req_role.value,
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access forbidden: requires minimum role '{req_role.value}' (caller has '{user.role.value}').",
            )
        return user

    return _role_checker


def require_roles(*allowed_roles: str | Role) -> Callable:
    allowed_set = {getattr(r, "value", str(r)).lower() for r in allowed_roles}

    async def _role_dependency(user: AuthUser = Depends(get_current_user)) -> AuthUser:
        user_role_str = user.role.value if isinstance(user.role, Role) else str(user.role).lower()
        if user_role_str == "admin":
            return user
        if user_role_str not in allowed_set:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied. Role '{user_role_str}' is not authorized; requires one of {list(allowed_set)}.",
            )
        return user

    return _role_dependency


def enforce_separation_of_duties(submitter_id: Optional[str], reviewer: Any) -> None:
    if not submitter_id or not reviewer:
        return
    rev_id = getattr(reviewer, "user_id", getattr(reviewer, "username", str(reviewer)))
    sub_clean = str(submitter_id).strip().lower()
    rev_clean = str(rev_id).strip().lower()

    if sub_clean and rev_clean and sub_clean == rev_clean:
        if sub_clean not in ("system", "anonymous", "webhook"):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Separation of duties violation: submitter cannot approve their own change request.",
            )


# Backwards-compatible aliases for existing route imports
require_admin = require_role(Role.ADMIN)
require_reviewer = require_role(Role.REVIEWER)
require_engineer = require_role(Role.ENGINEER)
require_auditor = require_role(Role.AUDITOR)
