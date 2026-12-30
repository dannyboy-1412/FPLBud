from __future__ import annotations

import time
from typing import Any
from uuid import UUID

import httpx
import jwt
from fastapi import Depends, Header, HTTPException, Request
from jwt import PyJWKClient
from psycopg import Connection

from api.deps import ShortDb, db_conn, get_settings_dep, short_db
from api.telemetry import note_user
from fplcore.settings import Settings

_jwks_client: PyJWKClient | None = None
_jwks_retry_at = 0.0
JWKS_RETRY_SECONDS = 30


def _jwks(settings: Settings) -> PyJWKClient | None:
    global _jwks_client, _jwks_retry_at
    if _jwks_client is None:
        # One failed fetch must not turn away every sign-in until the server restarts.
        if time.monotonic() < _jwks_retry_at:
            return None
        url = settings.supabase_url.rstrip("/") + "/auth/v1/.well-known/jwks.json"
        try:
            httpx.get(url, timeout=5).raise_for_status()
            _jwks_client = PyJWKClient(url)
        except Exception:
            _jwks_retry_at = time.monotonic() + JWKS_RETRY_SECONDS
            return None
    return _jwks_client


def decode_access_token(token: str, settings: Settings) -> dict[str, Any]:
    options = {"require": ["exp", "sub"], "verify_aud": True}
    jwks = _jwks(settings)
    try:
        if jwks is not None:
            signing = jwks.get_signing_key_from_jwt(token)
            return jwt.decode(
                token,
                signing.key,
                algorithms=["ES256", "RS256", "HS256"],
                audience="authenticated",
                options=options,
            )
    except jwt.PyJWTError:
        pass
    if not settings.supabase_jwt_secret:
        raise HTTPException(status_code=401, detail="invalid token")
    try:
        return jwt.decode(
            token,
            settings.supabase_jwt_secret,
            algorithms=["HS256"],
            audience="authenticated",
            options=options,
        )
    except jwt.PyJWTError as exc:
        raise HTTPException(status_code=401, detail="invalid token") from exc


def _bearer(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, _, value = authorization.partition(" ")
    if scheme.lower() != "bearer" or not value:
        return None
    return value


def mark_super_user(request: Request, claims: dict[str, Any], settings: Settings) -> bool:
    """Note whose verified request this is, for the rate limiter.

    Super users go by the signed top-level email claim. `user_metadata` is editable by the user.
    """
    request.state.user_id = claims.get("sub")
    note_user(claims.get("sub"))
    request.state.super_user = settings.is_super_user(claims.get("email"))
    return request.state.super_user


def token_claims(
    authorization: str | None = Header(default=None),
    settings: Settings = Depends(get_settings_dep),
) -> dict[str, Any]:
    """Checked before a connection is borrowed: it may fetch signing keys from Supabase."""
    token = _bearer(authorization)
    if not token:
        raise HTTPException(status_code=401, detail="sign in required")
    return decode_access_token(token, settings)


def optional_claims(
    authorization: str | None = Header(default=None),
    settings: Settings = Depends(get_settings_dep),
) -> dict[str, Any] | None:
    try:
        return token_claims(authorization, settings)
    except HTTPException:
        return None


def _load_user(
    conn: Connection, request: Request, payload: dict[str, Any], settings: Settings
) -> dict[str, Any]:
    user_id = UUID(payload["sub"])
    row = conn.execute("select last_active_at from public.profiles where id = %s", [user_id]).fetchone()
    if row is None:
        meta = payload.get("user_metadata") or {}
        conn.execute(
            """
            insert into public.profiles (id, display_name, avatar_url)
            values (%s, %s, %s)
            on conflict (id) do nothing
            """,
            [user_id, meta.get("full_name") or meta.get("name"), meta.get("avatar_url")],
        )
    else:
        last = row["last_active_at"]
        if last is None or (time.time() - last.timestamp()) > 3600:
            conn.execute(
                "update public.profiles set last_active_at = now() where id = %s",
                [user_id],
            )
    conn.commit()
    return {"id": user_id, "claims": payload, "super_user": mark_super_user(request, payload, settings)}


def current_user(
    request: Request,
    claims: dict[str, Any] = Depends(token_claims),
    settings: Settings = Depends(get_settings_dep),
    conn: Connection = Depends(db_conn),
) -> dict[str, Any]:
    return _load_user(conn, request, claims, settings)


def optional_user(
    request: Request,
    claims: dict[str, Any] | None = Depends(optional_claims),
    settings: Settings = Depends(get_settings_dep),
    conn: Connection = Depends(db_conn),
) -> dict[str, Any] | None:
    return _load_user(conn, request, claims, settings) if claims else None


async def current_user_short(
    request: Request,
    claims: dict[str, Any] = Depends(token_claims),
    settings: Settings = Depends(get_settings_dep),
    db: ShortDb = Depends(short_db),
) -> dict[str, Any]:
    """`current_user` for routes that wait on HTTP and must not hold a connection meanwhile."""
    return await db.run(_load_user, request, claims, settings)


async def optional_user_short(
    request: Request,
    claims: dict[str, Any] | None = Depends(optional_claims),
    settings: Settings = Depends(get_settings_dep),
    db: ShortDb = Depends(short_db),
) -> dict[str, Any] | None:
    return await db.run(_load_user, request, claims, settings) if claims else None
