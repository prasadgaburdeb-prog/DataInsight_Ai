"""Local authentication, password hashing, bearer token management, and audit logging."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
import hashlib
import hmac
import re
import secrets
from typing import Any

from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.services.database import (
    AuditLogRecord,
    AuthTokenRecord,
    DatasetSessionRecord,
    UserRecord,
    ensure_utc,
    utc_now,
)

_PBKDF2_ALGORITHM = "sha256"
_PBKDF2_ITERATIONS = 200_000
_SALT_BYTES = 16
_USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,64}$")
_MIN_PASSWORD_LEN = 8
_MAX_PASSWORD_LEN = 128
_MAX_AUDIT_DETAIL_LEN = 500


class AuthError(Exception):
    """Base authentication/authorization error with stable HTTP status and code."""

    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.error_code = code
        self.message = message
        self.status_code = status_code


class AuthValidationError(AuthError):
    """Raised when username or password fails validation."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(code=code, message=message, status_code=400)


class UsernameTakenError(AuthError):
    """Raised when registering a username that already exists."""

    def __init__(self, message: str = "Username is already taken.") -> None:
        super().__init__(code="USERNAME_TAKEN", message=message, status_code=409)


class InvalidCredentialsError(AuthError):
    """Raised when login credentials are invalid."""

    def __init__(self, message: str = "Invalid username or password.") -> None:
        super().__init__(code="INVALID_CREDENTIALS", message=message, status_code=401)


class AuthenticationRequiredError(AuthError):
    """Raised when a protected route is accessed without a valid Bearer token."""

    def __init__(self, message: str = "Authentication required. Provide a valid Bearer token.") -> None:
        super().__init__(code="AUTH_REQUIRED", message=message, status_code=401)


class AdminForbiddenError(AuthError):
    """Raised when a non-admin user attempts to access an admin-only endpoint."""

    def __init__(self, message: str = "Administrator privileges are required for this action.") -> None:
        super().__init__(code="FORBIDDEN", message=message, status_code=403)


@dataclass(frozen=True)
class AuthUser:
    """Public authenticated user identity (never includes password hashes)."""

    id: int
    username: str
    role: str = "user"


def hash_password(password: str) -> str:
    """Hash a plaintext password using PBKDF2-HMAC-SHA256 with a per-user 16-byte random salt."""
    salt = secrets.token_bytes(_SALT_BYTES)
    derived = hashlib.pbkdf2_hmac(
        _PBKDF2_ALGORITHM,
        password.encode("utf-8"),
        salt,
        _PBKDF2_ITERATIONS,
    )
    return f"pbkdf2_sha256${_PBKDF2_ITERATIONS}${salt.hex()}${derived.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a plaintext password against a stored PBKDF2 hash in constant time."""
    try:
        scheme, raw_iterations, salt_hex, expected_hex = stored_hash.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        iterations = int(raw_iterations)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(expected_hex)
    except (ValueError, TypeError):
        return False

    derived = hashlib.pbkdf2_hmac(
        _PBKDF2_ALGORITHM,
        password.encode("utf-8"),
        salt,
        iterations,
    )
    return hmac.compare_digest(derived, expected)


def hash_token(raw_token: str) -> str:
    """Compute the SHA-256 hex digest of a raw bearer token for database storage."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _validate_username(raw_username: str) -> str:
    username = (raw_username or "").strip()
    if not _USERNAME_RE.match(username):
        raise AuthValidationError(
            "INVALID_USERNAME",
            "Username must be 3-64 characters and contain only letters, digits, '.', '_', or '-'.",
        )
    return username


def _validate_password(raw_password: str) -> str:
    if not isinstance(raw_password, str) or len(raw_password) < _MIN_PASSWORD_LEN:
        raise AuthValidationError(
            "INVALID_PASSWORD",
            f"Password must be at least {_MIN_PASSWORD_LEN} characters long.",
        )
    if len(raw_password) > _MAX_PASSWORD_LEN:
        raise AuthValidationError(
            "INVALID_PASSWORD",
            f"Password must be at most {_MAX_PASSWORD_LEN} characters long.",
        )
    return raw_password


class AuthService:
    """Manages user registration, login, hashed Bearer tokens, and security audit logs."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        token_ttl_hours: int = 24,
        admin_usernames: frozenset[str] | set[str] | None = None,
    ) -> None:
        if token_ttl_hours < 1:
            raise ValueError("token_ttl_hours must be >= 1.")
        self._session_factory = session_factory
        self._token_ttl_hours = token_ttl_hours
        self._admin_usernames: frozenset[str] = frozenset(
            name.strip().lower() for name in (admin_usernames or ()) if name and name.strip()
        )

    def _resolve_role(self, username: str) -> str:
        return "admin" if username.strip().lower() in self._admin_usernames else "user"

    def _issue_token_in_tx(self, db: Session, user_id: int) -> str:
        raw_token = secrets.token_urlsafe(32)
        now = utc_now()
        token_record = AuthTokenRecord(
            user_id=user_id,
            token_hash=hash_token(raw_token),
            created_at=now,
            expires_at=now + timedelta(hours=self._token_ttl_hours),
            revoked_at=None,
        )
        db.add(token_record)
        return raw_token

    def register(self, username: str, password: str) -> tuple[AuthUser, str]:
        """Register a new user account and issue an initial Bearer token."""
        clean_username = _validate_username(username)
        valid_password = _validate_password(password)
        pw_hash = hash_password(valid_password)

        with self._session_factory() as db:
            existing = db.scalar(
                select(UserRecord).where(func.lower(UserRecord.username) == clean_username.lower())
            )
            if existing is not None:
                raise UsernameTakenError()

            user_record = UserRecord(
                username=clean_username,
                password_hash=pw_hash,
                role=self._resolve_role(clean_username),
                created_at=utc_now(),
            )
            db.add(user_record)
            db.flush()

            raw_token = self._issue_token_in_tx(db, user_record.id)
            db.add(
                AuditLogRecord(
                    user_id=user_record.id,
                    action="auth_register",
                    session_id=None,
                    status="ok",
                    detail="User account registered.",
                    created_at=utc_now(),
                )
            )
            db.commit()
            return AuthUser(id=user_record.id, username=user_record.username, role=user_record.role), raw_token

    def login(self, username: str, password: str) -> tuple[AuthUser, str]:
        """Verify credentials and issue a new Bearer token."""
        clean_username = (username or "").strip()
        if not clean_username or not isinstance(password, str) or not password:
            raise InvalidCredentialsError()

        with self._session_factory() as db:
            user_record = db.scalar(
                select(UserRecord).where(func.lower(UserRecord.username) == clean_username.lower())
            )
            if user_record is None or not verify_password(password, user_record.password_hash):
                if user_record is not None:
                    db.add(
                        AuditLogRecord(
                            user_id=user_record.id,
                            action="auth_login",
                            session_id=None,
                            status="denied",
                            detail="Invalid credentials.",
                            created_at=utc_now(),
                        )
                    )
                    db.commit()
                raise InvalidCredentialsError()

            expected_role = self._resolve_role(user_record.username)
            if user_record.role != expected_role:
                user_record.role = expected_role

            raw_token = self._issue_token_in_tx(db, user_record.id)
            db.add(
                AuditLogRecord(
                    user_id=user_record.id,
                    action="auth_login",
                    session_id=None,
                    status="ok",
                    detail="User authenticated.",
                    created_at=utc_now(),
                )
            )
            db.commit()
            return AuthUser(id=user_record.id, username=user_record.username, role=user_record.role), raw_token

    def authenticate_token(self, raw_token: str) -> AuthUser | None:
        """Validate a raw Bearer token against its stored SHA-256 hash, expiry, and revocation."""
        if not raw_token or not isinstance(raw_token, str):
            return None
        digest = hash_token(raw_token)
        now = utc_now()

        with self._session_factory() as db:
            row = db.execute(
                select(AuthTokenRecord, UserRecord)
                .join(UserRecord, AuthTokenRecord.user_id == UserRecord.id)
                .where(AuthTokenRecord.token_hash == digest)
            ).first()
            if row is None:
                return None

            token_record, user_record = row
            if token_record.revoked_at is not None:
                return None
            if ensure_utc(token_record.expires_at) <= now:
                return None

            return AuthUser(
                id=user_record.id,
                username=user_record.username,
                role=user_record.role or "user",
            )

    def logout(self, raw_token: str) -> bool:
        """Revoke the provided Bearer token so it can no longer authenticate requests."""
        if not raw_token or not isinstance(raw_token, str):
            return False
        digest = hash_token(raw_token)
        now = utc_now()

        with self._session_factory() as db:
            token_record = db.scalar(
                select(AuthTokenRecord).where(AuthTokenRecord.token_hash == digest)
            )
            if token_record is None:
                return False
            if token_record.revoked_at is None:
                token_record.revoked_at = now
                db.add(
                    AuditLogRecord(
                        user_id=token_record.user_id,
                        action="auth_logout",
                        session_id=None,
                        status="ok",
                        detail="Bearer token revoked.",
                        created_at=now,
                    )
                )
                db.commit()
            return True

    def log_audit(
        self,
        action: str,
        *,
        user_id: int | None = None,
        session_id: str | None = None,
        status: str = "ok",
        detail: str | None = None,
    ) -> None:
        """Record a safe, non-sensitive audit entry (never pass secrets or raw data rows)."""
        safe_detail = detail[:_MAX_AUDIT_DETAIL_LEN] if isinstance(detail, str) else None
        with self._session_factory() as db:
            db.add(
                AuditLogRecord(
                    user_id=user_id,
                    action=action[:64],
                    session_id=session_id[:64] if isinstance(session_id, str) else None,
                    status=status[:32],
                    detail=safe_detail,
                    created_at=utc_now(),
                )
            )
            db.commit()

    def list_audit_logs(self, user_id: int, limit: int = 50) -> list[dict[str, Any]]:
        """Return recent audit logs belonging strictly to ``user_id``."""
        bounded_limit = max(1, min(int(limit), 200))
        with self._session_factory() as db:
            records = db.scalars(
                select(AuditLogRecord)
                .where(AuditLogRecord.user_id == user_id)
                .order_by(desc(AuditLogRecord.created_at), desc(AuditLogRecord.id))
                .limit(bounded_limit)
            ).all()

            return [
                {
                    "id": rec.id,
                    "action": rec.action,
                    "session_id": rec.session_id,
                    "status": rec.status,
                    "detail": rec.detail,
                    "created_at": ensure_utc(rec.created_at).isoformat(),
                }
                for rec in records
            ]

    def list_all_audit_logs(self, limit: int = 100) -> list[dict[str, Any]]:
        """Return recent system-wide audit logs with associated usernames (admin-only)."""
        bounded_limit = max(1, min(int(limit), 500))
        with self._session_factory() as db:
            rows = db.execute(
                select(AuditLogRecord, UserRecord.username)
                .outerjoin(UserRecord, AuditLogRecord.user_id == UserRecord.id)
                .order_by(desc(AuditLogRecord.created_at), desc(AuditLogRecord.id))
                .limit(bounded_limit)
            ).all()

            return [
                {
                    "id": rec.id,
                    "action": rec.action,
                    "session_id": rec.session_id,
                    "status": rec.status,
                    "detail": rec.detail,
                    "created_at": ensure_utc(rec.created_at).isoformat(),
                    "username": username,
                }
                for rec, username in rows
            ]

    def list_users_summary(self) -> list[dict[str, Any]]:
        """Return registered users and their active non-expired session counts (admin-only)."""
        now = utc_now()
        with self._session_factory() as db:
            users = db.scalars(select(UserRecord).order_by(UserRecord.id)).all()
            sessions = db.execute(
                select(DatasetSessionRecord.owner_id, DatasetSessionRecord.expires_at)
            ).all()

            counts_by_user: dict[int, int] = {}
            for owner_id, expires_at in sessions:
                if expires_at is not None and ensure_utc(expires_at) > now:
                    counts_by_user[owner_id] = counts_by_user.get(owner_id, 0) + 1

            return [
                {
                    "id": user.id,
                    "username": user.username,
                    "role": user.role or "user",
                    "session_count": counts_by_user.get(user.id, 0),
                    "created_at": ensure_utc(user.created_at).isoformat(),
                }
                for user in users
            ]
