import hashlib
import hmac
import json
import sqlite3
import time
import urllib.parse
from pathlib import Path
from typing import Any, Dict, Optional

import httpx
from fastapi import HTTPException, Request, status

from core.config import (
    ADMIN_EMAILS,
    APP_SECRET_KEY,
    ASTROALLAPI_BASE_URL,
    ASTROALLAPI_DB_PATH,
)
from core.db import get_conn, get_or_provision_tenant_for_sso

ASTRO_SESSION_COOKIE = "astro_session"
CHAT_LOCAL_COOKIE = "chat_sso_token"


def _sign_payload(payload: Dict[str, Any]) -> str:
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    sig = hmac.new(APP_SECRET_KEY.encode("utf-8"), raw, hashlib.sha256).hexdigest()
    import base64

    b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return f"{b64}.{sig}"


def verify_signed_token(token: str) -> Optional[Dict[str, Any]]:
    if not token or "." not in token:
        return None
    try:
        import base64

        b64, sig = token.split(".", 1)
        pad = "=" * ((4 - len(b64) % 4) % 4)
        raw = base64.urlsafe_b64decode((b64 + pad).encode("ascii"))
        expected = hmac.new(APP_SECRET_KEY.encode("utf-8"), raw, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return None
        data = json.loads(raw.decode("utf-8"))
        if data.get("exp") and time.time() > float(data["exp"]):
            return None
        return data
    except Exception:
        return None


def create_local_sso_cookie_value(tenant: Dict[str, Any], days: int = 14) -> str:
    return _sign_payload(
        {
            "tenant_id": tenant["id"],
            "sso_user_id": tenant.get("sso_user_id") or "",
            "email": tenant.get("email") or "",
            "exp": int(time.time()) + days * 86400,
        }
    )


def _lookup_astroallapi_user_in_db(session_token: str) -> Optional[Dict[str, Any]]:
    db_file = Path(ASTROALLAPI_DB_PATH)
    if not session_token or not db_file.exists():
        return None
    try:
        from datetime import datetime

        uri = f"file:{db_file.as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            sess = conn.execute(
                "SELECT * FROM sessions WHERE token=?", (session_token,)
            ).fetchone()
            if not sess:
                return None
            if datetime.fromisoformat(sess["expires_at"]) < datetime.now():
                return None
            user = conn.execute(
                "SELECT * FROM users WHERE id=?", (sess["user_id"],)
            ).fetchone()
            if not user or not user["is_active"]:
                return None
            return dict(user)
        finally:
            conn.close()
    except Exception:
        return None


def _lookup_astroallapi_user_by_api_key(api_key: str) -> Optional[Dict[str, Any]]:
    db_file = Path(ASTROALLAPI_DB_PATH)
    if not api_key or not db_file.exists():
        return None
    try:
        uri = f"file:{db_file.as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            user = conn.execute(
                "SELECT * FROM users WHERE api_key=? AND is_active=1", (api_key,)
            ).fetchone()
            return dict(user) if user else None
        finally:
            conn.close()
    except Exception:
        return None


def _lookup_astroallapi_user_by_id(user_id: str) -> Optional[Dict[str, Any]]:
    db_file = Path(ASTROALLAPI_DB_PATH)
    if not user_id or not db_file.exists():
        return None
    try:
        uri = f"file:{db_file.as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            user = conn.execute(
                "SELECT * FROM users WHERE id=? AND is_active=1", (user_id,)
            ).fetchone()
            return dict(user) if user else None
        finally:
            conn.close()
    except Exception:
        return None


def regenerate_unified_api_key_for_tenant(tenant: Dict[str, Any]) -> str:
    """Rotate the unified `ask_...` API key in users.db (if linked) and sync tenants.unified_api_key."""
    import uuid

    new_key = "ask_" + uuid.uuid4().hex
    sso_uid = (tenant.get("sso_user_id") or "").strip()
    db_file = Path(ASTROALLAPI_DB_PATH)
    if sso_uid and db_file.exists():
        try:
            conn_u = sqlite3.connect(str(db_file), timeout=5.0)
            try:
                cur = conn_u.execute("UPDATE users SET api_key=? WHERE id=?", (new_key, sso_uid))
                conn_u.commit()
                if cur.rowcount == 0:
                    pass
            finally:
                conn_u.close()
        except Exception:
            pass
    with get_conn() as conn:
        if tenant.get("kundli_provider", "astroallapi") == "astroallapi":
            conn.execute(
                "UPDATE tenants SET unified_api_key=?, kundli_api_key=?, updated_at=datetime('now') WHERE id=?",
                (new_key, new_key, tenant["id"]),
            )
        else:
            conn.execute(
                "UPDATE tenants SET unified_api_key=?, updated_at=datetime('now') WHERE id=?",
                (new_key, tenant["id"]),
            )
        conn.commit()
    return new_key


async def _lookup_astroallapi_user_via_http(session_token: str) -> Optional[Dict[str, Any]]:
    if not session_token or not ASTROALLAPI_BASE_URL:
        return None
    try:
        async with httpx.AsyncClient(timeout=4.0) as client:
            res = await client.get(
                f"{ASTROALLAPI_BASE_URL}/api/auth/me",
                cookies={ASTRO_SESSION_COOKIE: session_token},
            )
            if res.status_code != 200:
                return None
            data = res.json().get("response", {})
            if data.get("authenticated") and data.get("user_id"):
                return {
                    "id": data["user_id"],
                    "email": data.get("email", ""),
                    "name": data.get("name", ""),
                    "api_key": data.get("api_key", ""),
                    "company_name": "",
                }
    except Exception:
        return None
    return None


async def resolve_portal_tenant(request: Request) -> Optional[Dict[str, Any]]:
    """
    Resolve currently logged-in Tenant via:
    1. Shared AstroAllAPI `astro_session` cookie (true cross-subdomain SSO on .astroallapi.com / localhost)
    2. Signed local `chat_sso_token` cookie (for standalone admin/sandbox login)
    """
    astro_token = request.cookies.get(ASTRO_SESSION_COOKIE)
    if astro_token:
        user = _lookup_astroallapi_user_in_db(astro_token)
        if not user:
            user = await _lookup_astroallapi_user_via_http(astro_token)
        if user:
            tenant = get_or_provision_tenant_for_sso(
                sso_user_id=user["id"],
                email=user.get("email", ""),
                name=user.get("name", ""),
                astroallapi_key=user.get("api_key", ""),
                company_name=user.get("company_name", ""),
            )
            tenant["api_credit_balance"] = round(float(user.get("credit_balance") or 0.0), 2)
            tenant["api_plan_id"] = user.get("plan_id") or "free"
            tenant["unified_api_key"] = tenant.get("unified_api_key") or user.get("api_key") or tenant["public_key"]
            return tenant

    local_token = request.cookies.get(CHAT_LOCAL_COOKIE)
    if local_token:
        payload = verify_signed_token(local_token)
        if payload and payload.get("tenant_id"):
            with get_conn() as conn:
                row = conn.execute(
                    "SELECT * FROM tenants WHERE id=? AND is_active=1",
                    (payload["tenant_id"],),
                ).fetchone()
                if row:
                    tenant = dict(row)
                    linked_user = _lookup_astroallapi_user_by_id(tenant.get("sso_user_id") or "")
                    tenant["api_credit_balance"] = round(float(linked_user.get("credit_balance") or 0.0), 2) if linked_user else 0.0
                    tenant["api_plan_id"] = (linked_user.get("plan_id") or "free") if linked_user else "free"
                    tenant["unified_api_key"] = (
                        (linked_user.get("api_key") if linked_user else "")
                        or tenant.get("unified_api_key")
                        or tenant["public_key"]
                    )
                    return tenant
    return None


async def require_portal_tenant(request: Request) -> Dict[str, Any]:
    tenant = await resolve_portal_tenant(request)
    if not tenant:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"status": 401, "error": "Please sign in with your AstroAllAPI account to access the portal."},
        )
    return tenant


def is_super_admin(tenant: Optional[Dict[str, Any]]) -> bool:
    if not tenant:
        return False
    email = (tenant.get("email") or "").strip().lower()
    return bool(email and email in ADMIN_EMAILS)


async def require_super_admin(request: Request) -> Dict[str, Any]:
    tenant = await require_portal_tenant(request)
    if not is_super_admin(tenant):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"status": 403, "error": "Super Admin privileges required."},
        )
    return tenant


def _origin_matches_allowed(origin_or_ref: str, allowed_csv: str) -> bool:
    allowed = [a.strip().lower() for a in (allowed_csv or "*").split(",") if a.strip()]
    if not allowed or "*" in allowed:
        return True
    if not origin_or_ref:
        return False
    parsed = urllib.parse.urlparse(origin_or_ref)
    host = (parsed.hostname or origin_or_ref).lower()
    for pattern in allowed:
        p = pattern.replace("https://", "").replace("http://", "").split("/")[0].split(":")[0]
        if host == p or (p.startswith("*.") and (host == p[2:] or host.endswith("." + p[2:]))):
            return True
    return False


def resolve_api_tenant(
    request: Request,
    x_api_key: Optional[str] = None,
    authorization: Optional[str] = None,
    query_key: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Authenticate unified AstroAllAPI key (`ask_...`), legacy publishable key (`pk_live_...`),
    or server secret key (`sk_live_...`). Single-key design: `ask_...` works across both products.
    """
    key = (x_api_key or query_key or "").strip()
    if not key and authorization and authorization.lower().startswith("bearer "):
        key = authorization[7:].strip()

    if not key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"status": 401, "error": "Missing API key. Pass x-api-key header, Bearer token, or api_key query parameter."},
        )

    # First check users.db when key matches AstroAllAPI format or exists in SSO users.db so key rotations sync live
    sso_user = _lookup_astroallapi_user_by_api_key(key)
    if sso_user:
        tenant = get_or_provision_tenant_for_sso(
            sso_user_id=sso_user["id"],
            email=sso_user.get("email", ""),
            name=sso_user.get("name", ""),
            astroallapi_key=sso_user.get("api_key", ""),
            company_name=sso_user.get("company_name", ""),
        )
        if not tenant.get("is_active"):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={"status": 401, "error": "Tenant account is inactive."},
            )
    else:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM tenants WHERE (unified_api_key=? OR public_key=? OR secret_key=?) AND is_active=1",
                (key, key, key),
            ).fetchone()
        if not row:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={"status": 401, "error": "Invalid or inactive API key. Sign in at astroallapi.com to copy your unified key."},
            )
        tenant = dict(row)

    is_secret = (key == tenant["secret_key"])
    is_unified = (key == (tenant.get("unified_api_key") or ""))
    if not is_secret:
        origin = request.headers.get("origin") or request.headers.get("referer") or ""
        if origin and not _origin_matches_allowed(origin, tenant.get("allowed_domains", "*")):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={"status": 403, "error": f"Origin '{origin}' is not in tenant allowed_domains."},
            )
    request.state.tenant = tenant
    request.state.auth_mode = "secret" if is_secret else ("unified" if is_unified else "public")
    return tenant
