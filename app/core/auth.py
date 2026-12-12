"""JWT verification (monolith: app/core/auth.py validated Supabase tokens over the network).

Keycloak/OIDC tokens are verified locally against the JWKS. Istio validates them too;
services never trust the network alone. Function names match the monolith.
"""

import asyncio
from dataclasses import dataclass, field

import jwt
from fastapi import Depends, Header, HTTPException, status
from jwt import PyJWKClient

from app.core.config import Settings, get_settings

ALGORITHMS = ["RS256", "ES256"]
_jwks_clients: dict[str, PyJWKClient] = {}


@dataclass(frozen=True)
class Principal:
    subject: str
    plan: str = "free"
    roles: frozenset[str] = field(default_factory=frozenset)

    @property
    def is_admin(self) -> bool:
        return "admin" in self.roles


def decode_token(token: str, key: object, settings: Settings) -> Principal:
    options = {"verify_aud": bool(settings.oidc_audience)}
    claims = jwt.decode(
        token,
        key,
        algorithms=ALGORITHMS,
        issuer=settings.oidc_issuer,
        audience=settings.oidc_audience,
        options=options,
    )
    roles = frozenset(claims.get("realm_access", {}).get("roles", []))
    return Principal(subject=claims["sub"], plan=claims.get("plan", "free"), roles=roles)


async def get_current_user(
    authorization: str | None = Header(default=None), settings: Settings = Depends(get_settings)
) -> Principal:
    if not settings.auth_enabled:  # development only; Settings refuses this elsewhere
        return Principal("dev", "pro", frozenset({"admin"}))
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Missing bearer token")
    token = authorization.removeprefix("Bearer ").strip()
    url = settings.oidc_jwks_url or ""
    client = _jwks_clients.setdefault(url, PyJWKClient(url))
    try:
        signing_key = await asyncio.to_thread(client.get_signing_key_from_jwt, token)
        return decode_token(token, signing_key.key, settings)
    except jwt.PyJWTError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired token") from exc


async def require_not_free(principal: Principal = Depends(get_current_user)) -> Principal:
    if principal.plan == "free" and not principal.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Upgrade required")
    return principal


async def require_admin(principal: Principal = Depends(get_current_user)) -> Principal:
    if not principal.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Admin access required")
    return principal
