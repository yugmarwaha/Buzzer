from __future__ import annotations

import asyncio
import base64
import threading
import uuid
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Literal

import structlog
from jose import jwk, jwt
from jose.backends.base import Key
from passlib.context import CryptContext
from sqlalchemy import insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..database import AsyncSessionLocal
from ..models.user import User

logger = structlog.get_logger()

pwd_context = CryptContext(schemes=["bcrypt"], bcrypt__rounds=12, deprecated="auto")

TokenType = Literal["access", "refresh", "temp"]

# ---------------------------------------------------------------------------
# Password helpers
# ---------------------------------------------------------------------------


def hash_password(plain: str) -> str:
    return pwd_context.hash(plain)


def verify_password(plain: str, hashed: str) -> bool:
    return pwd_context.verify(plain, hashed)


# ---------------------------------------------------------------------------
# Key helpers — auto-generate in-memory keys when env vars are absent
#               (convenient for development; tokens won't survive restart)
# ---------------------------------------------------------------------------

_auto_private_key: str | None = None
_auto_public_key: str | None = None


_key_lock = threading.Lock()


def _ensure_auto_keys() -> None:
    # Concurrent guest signers must share a single development key pair.
    with _key_lock:
        _initialize_auto_keys()


def _initialize_auto_keys() -> None:
    global _auto_private_key, _auto_public_key
    if _auto_private_key is not None:
        return
    logger.warning(
        "jwt_keys_not_configured",
        msg="JWT_PRIVATE_KEY/JWT_PUBLIC_KEY not set — generating ephemeral keys. "
        "Tokens will be invalidated on restart. "
        "Run `python scripts/generate_keys.py` and add keys to .env for persistence.",
    )
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    _auto_private_key = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    _auto_public_key = (
        key.public_key()
        .public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode()
    )


def _private_key() -> str:
    if settings.JWT_PRIVATE_KEY:
        try:
            return base64.b64decode(settings.JWT_PRIVATE_KEY).decode()
        except Exception:
            pass  # fall through to auto-key
    _ensure_auto_keys()
    return _auto_private_key  # type: ignore[return-value]


def _public_key() -> str:
    if settings.JWT_PUBLIC_KEY:
        try:
            return base64.b64decode(settings.JWT_PUBLIC_KEY).decode()
        except Exception:
            pass  # fall through to auto-key
    _ensure_auto_keys()
    return _auto_public_key  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# Token creation
# ---------------------------------------------------------------------------


@lru_cache(maxsize=1)
def _signing_key(pem: str) -> Key:
    """Reuse the validated RS256 key per worker. A changed PEM replaces it."""
    return jwk.construct(pem, algorithm="RS256")


def _make_token(user_id: str, token_type: TokenType, expires_delta: timedelta) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": user_id,
        "token_type": token_type,
        "iat": now,
        "exp": now + expires_delta,
    }
    return jwt.encode(payload, _signing_key(_private_key()), algorithm="RS256")


def create_access_token(user_id: str, role: str) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": user_id,
        "role": role,
        "token_type": "access",
        "iat": now,
        "exp": now + timedelta(hours=2),
    }
    return jwt.encode(payload, _signing_key(_private_key()), algorithm="RS256")


def create_refresh_token(user_id: str) -> str:
    return _make_token(user_id, "refresh", timedelta(days=7))


def create_temp_token(user_id: str) -> str:
    return _make_token(user_id, "temp", timedelta(minutes=15))


# ---------------------------------------------------------------------------
# Token verification
# ---------------------------------------------------------------------------


def decode_token(token: str) -> dict:
    """Decode and verify a JWT. Raises JWTError on failure."""
    return jwt.decode(token, _public_key(), algorithms=["RS256"])


# ---------------------------------------------------------------------------
# User lookup helpers
# ---------------------------------------------------------------------------


async def get_user_by_username(db: AsyncSession, username: str) -> User | None:
    result = await db.execute(select(User).where(User.username == username.lower()))
    return result.scalar_one_or_none()


async def get_user_by_id(db: AsyncSession, user_id: str) -> User | None:
    return await db.get(User, user_id)


async def get_or_create_user_by_netid(
    db: AsyncSession, netid: str, email: str | None
) -> User:
    """
    Look up a user by netid; create a new USER record if not found.
    Called from both the OAuth2 callback and the dev login fallback.
    """
    result = await db.execute(select(User).where(User.netid == netid))
    user = result.scalar_one_or_none()

    if user:
        user.last_login = datetime.now(timezone.utc)
        await db.flush()
        return user

    user = User(
        id=str(uuid.uuid4()),
        netid=netid,
        email=email,
        role="USER",
    )
    db.add(user)
    await db.flush()
    logger.info("user_created_via_oauth2", netid=netid)
    return user


# A bulk INSERT is safe only for fresh addresses. On a uniqueness conflict
# roll the entire batch back and let each request run the normal role check.
_pending_guests: dict[
    asyncio.AbstractEventLoop, tuple[list[User], asyncio.Task[bool]]
] = {}


async def _insert_guests(users: list[User]) -> bool:
    loop = asyncio.get_running_loop()
    try:
        await asyncio.sleep(0.002)
    finally:
        if loop in _pending_guests and _pending_guests[loop][0] is users:
            del _pending_guests[loop]
    if len(users) == 1:
        return False
    try:
        async with AsyncSessionLocal.begin() as batch:
            await batch.execute(
                insert(User.__table__),
                [
                    {
                        "id": u.id,
                        "email": u.email,
                        "display_name": u.display_name,
                        "role": u.role,
                    }
                    for u in users
                ],
            )
    except IntegrityError:
        return False
    return True


async def join_guest(db: AsyncSession, display_name: str, email: str) -> User:
    """Return only a committed identity, including when another caller disconnects."""
    loop = asyncio.get_running_loop()
    user = User(
        id=str(uuid.uuid4()),
        email=email.lower(),
        display_name=display_name,
        role="GUEST",
    )
    if loop not in _pending_guests:
        users: list[User] = []
        _pending_guests[loop] = users, asyncio.create_task(_insert_guests(users))
    users, task = _pending_guests[loop]
    users.append(user)
    if len(users) == 64:
        del _pending_guests[loop]
    if await asyncio.shield(task):
        return user
    existing = await create_guest_user(db, display_name, email)
    await db.commit()
    return existing


async def create_guest_user(db: AsyncSession, display_name: str, email: str) -> User:
    """
    Create or reactivate a GUEST user by email.
    If the email belongs to an existing GUEST, update their display name (rejoin).
    If the email belongs to a non-GUEST account, raise ValueError.
    """
    email = email.lower()
    result = await db.execute(select(User).where(User.email == email))
    existing = result.scalar_one_or_none()

    if existing:
        if existing.role != "GUEST":
            raise ValueError(
                "This email is already associated with an account. Please sign in instead."
            )
        existing.display_name = display_name
        existing.last_login = datetime.now(timezone.utc)
        await db.flush()
        return existing

    user = User(
        id=str(uuid.uuid4()),
        email=email,
        display_name=display_name,
        role="GUEST",
    )
    db.add(user)
    await db.flush()
    logger.info("guest_user_created", email=email)
    return user


async def authenticate_local(
    db: AsyncSession, username: str, password: str
) -> User | None:
    """Verify username/password for Admin and local accounts."""
    user = await get_user_by_username(db, username)
    if not user or not user.password_hash:
        return None
    if not verify_password(password, user.password_hash):
        logger.warning("login_failed", username=username)
        return None
    user.last_login = datetime.now(timezone.utc)
    await db.flush()
    return user
