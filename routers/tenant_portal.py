import json
import re
import secrets
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, ConfigDict, Field

from core.billing import (
    get_consumption_matrix,
    get_unified_wallet_info_for_tenant,
    list_packs,
    list_unified_catalog_packs,
    purchase_pack_for_tenant,
)
from core.config import (
    ALLOWED_KUNDLI_PROVIDERS,
    APP_BASE_URL,
    APP_ENV,
    ASTROALLAPI_BASE_URL,
    ASTROALLAPI_PUBLIC_URL,
    BASE_DIR,
    get_ga_measurement_id,
)
from core.db import get_conn, get_or_provision_tenant_for_sso, generate_tenant_keys
from core.google_tts import get_or_create_sample_mp3, get_voices_catalog, is_tts_configured
from core.kundli_client import validate_kundli_provider
from core.sso import (
    CHAT_LOCAL_COOKIE,
    create_local_sso_cookie_value,
    is_super_admin,
    regenerate_unified_api_key_for_tenant,
    require_portal_tenant,
    resolve_portal_tenant,
)

templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
templates.env.globals["get_ga_measurement_id"] = get_ga_measurement_id

router = APIRouter(tags=["Tenant Portal & SSR Pages"])


# ─── Schemas ──────────────────────────────────────────────────────────────────

class TenantSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    company_name: str = ""
    brand_name: str = "Astrology Consultation"
    theme_color: str = "#6d28d9"
    allowed_domains: str = "*"
    kundli_provider: Literal["astroallapi", "vedicastroapi"] = "astroallapi"
    kundli_api_key: str = ""
    default_free_enduser_credits: int = Field(2, ge=0, le=500)
    enforce_enduser_credits: bool = False


class AstrologerUpsertRequest(BaseModel):
    id: Optional[int] = None
    slug: Optional[str] = None
    name: str = Field(..., min_length=2, max_length=80)
    title: str = Field(..., min_length=2, max_length=120)
    bio: str = ""
    specialty_tags: str = ""
    custom_persona_note: str = ""
    icon_url: str = "✨"
    voice_hi: str = "hi-IN-Chirp3-HD-Achernar"
    voice_en: str = "en-IN-Chirp3-HD-Achernar"
    speaking_rate: float = Field(1.0, ge=0.75, le=1.25)
    enduser_chat_cost: int = Field(1, ge=0, le=500)
    enduser_voice_cost: int = Field(5, ge=0, le=500)
    enduser_tts_cost: int = Field(2, ge=0, le=500)
    enduser_elaborate_cost: int = Field(3, ge=0, le=500)
    allow_free_quota: bool = True
    base_users: int = Field(120, ge=0)
    base_chats: int = Field(450, ge=0)
    star_rating: float = Field(4.9, ge=1.0, le=5.0)
    reviews_count: int = Field(40, ge=0)
    testimonials_json: str = "[]"
    is_prime: bool = False
    active: bool = True
    sort_order: int = 1


class LinkRuleRequest(BaseModel):
    keywords: str = Field(..., min_length=1)
    anchor_text: str = ""
    url: str = Field(..., min_length=4)


class CtaCardRequest(BaseModel):
    trigger_keywords: str = ""
    title: str = Field(..., min_length=2)
    subtitle: str = ""
    cta_label: str = Field("Explore", min_length=1)
    target_url: str = Field(..., min_length=4)
    badge: str = "Recommended"


class PackPurchaseRequest(BaseModel):
    pack_id: str
    payment_method: str = "Sandbox Instant Pay"


class DevSandboxLoginRequest(BaseModel):
    email: str = "admin@astroallapi.com"
    name: str = "Partner Demo"


# ─── Helper Data Loader ───────────────────────────────────────────────────────

def _get_portal_payload(tenant: Dict[str, Any], base_url: str) -> Dict[str, Any]:
    with get_conn() as conn:
        astros = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM astrologers WHERE tenant_id=? ORDER BY sort_order ASC, id ASC",
                (tenant["id"],),
            ).fetchall()
        ]
        links = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM tenant_link_rules WHERE tenant_id=? ORDER BY id DESC",
                (tenant["id"],),
            ).fetchall()
        ]
        ctas = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM tenant_cta_cards WHERE tenant_id=? ORDER BY id DESC",
                (tenant["id"],),
            ).fetchall()
        ]
        ledger = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM platform_ledger WHERE tenant_id=? ORDER BY created_at DESC LIMIT 40",
                (tenant["id"],),
            ).fetchall()
        ]
        invoices = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM platform_invoices WHERE tenant_id=? ORDER BY created_at DESC LIMIT 20",
                (tenant["id"],),
            ).fetchall()
        ]

    astro_web_base = ASTROALLAPI_BASE_URL if APP_ENV == "development" else ASTROALLAPI_PUBLIC_URL
    uw = get_unified_wallet_info_for_tenant(tenant)
    if uw:
        tenant_view = dict(tenant)
        tenant_view["cumulative_credits"] = uw["chat_spendable"]
        tenant_view["unified_wallet"] = uw
    else:
        tenant_view = tenant
    return {
        "tenant": tenant_view,
        "unified_api_key": tenant.get("unified_api_key") or tenant["public_key"],
        "is_super_admin": is_super_admin(tenant),
        "astrologers": astros,
        "link_rules": links,
        "cta_cards": ctas,
        "ledger": ledger,
        "invoices": invoices,
        "consumption_matrix": get_consumption_matrix(),
        "packs": list_unified_catalog_packs(include_api_only=True),
        "voices_hi": get_voices_catalog("hi-IN"),
        "voices_en": get_voices_catalog("en-IN"),
        "tts_configured": is_tts_configured(),
        "allowed_kundli_providers": list(ALLOWED_KUNDLI_PROVIDERS),
        "astroallapi_web_base": astro_web_base,
        "base_url": base_url,
    }


def _astroallapi_login_url(request: Request) -> str:
    base = ASTROALLAPI_BASE_URL if APP_ENV == "development" else ASTROALLAPI_PUBLIC_URL
    return f"{base}/login"


# ─── SSR Pages ────────────────────────────────────────────────────────────────

@router.get("/", response_class=HTMLResponse)
async def landing_page(request: Request):
    tenant = await resolve_portal_tenant(request)
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "tenant": tenant,
            "is_super_admin": is_super_admin(tenant),
            "matrix": get_consumption_matrix(),
            "packs": list_unified_catalog_packs(include_api_only=True),
            "astro_web_base": ASTROALLAPI_BASE_URL if APP_ENV == "development" else ASTROALLAPI_PUBLIC_URL,
            "astro_login_url": _astroallapi_login_url(request),
            "app_env": APP_ENV,
        },
    )


@router.get("/dashboard", response_class=HTMLResponse)
async def dashboard_page(request: Request):
    tenant = await resolve_portal_tenant(request)
    if not tenant:
        return templates.TemplateResponse(
            request=request,
            name="sso_gate.html",
            context={
                "astro_login_url": _astroallapi_login_url(request),
                "app_env": APP_ENV,
                "next_path": "/dashboard",
            },
        )
    base_url = str(request.base_url).rstrip("/") or APP_BASE_URL
    payload = _get_portal_payload(tenant, base_url)
    return templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context={
            **payload,
            "initial_json": json.dumps(payload),
            "app_env": APP_ENV,
        },
    )


@router.get("/docs/api", response_class=HTMLResponse)
async def api_docs_page(request: Request):
    tenant = await resolve_portal_tenant(request)
    base_url = str(request.base_url).rstrip("/") or APP_BASE_URL
    return templates.TemplateResponse(
        request=request,
        name="docs_api.html",
        context={
            "tenant": tenant,
            "is_super_admin": is_super_admin(tenant),
            "base_url": base_url,
            "matrix": get_consumption_matrix(),
        },
    )


# ─── SSO & Dev Sandbox Auth Helpers ───────────────────────────────────────────

@router.post("/portal/api/dev-sandbox-login")
def dev_sandbox_login(body: DevSandboxLoginRequest):
    if APP_ENV != "development":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"status": 403, "error": "Sandbox quick-login is disabled in production. Sign in via astroallapi.com SSO."},
        )
    email = body.email.strip().lower()
    tenant = get_or_provision_tenant_for_sso(
        sso_user_id=f"dev_{email}",
        email=email,
        name=body.name.strip() or email.split("@")[0],
        astroallapi_key="merarashifal_master_key",
    )
    cookie_val = create_local_sso_cookie_value(tenant)
    resp = JSONResponse({"status": 200, "response": {"tenant_id": tenant["id"], "email": tenant["email"]}})
    resp.set_cookie(CHAT_LOCAL_COOKIE, cookie_val, httponly=True, samesite="lax", max_age=14 * 86400, path="/")
    return resp


@router.post("/portal/api/logout")
def portal_logout():
    resp = JSONResponse({"status": 200, "response": {"logged_out": True}})
    resp.delete_cookie(CHAT_LOCAL_COOKIE, path="/")
    return resp


# ─── Tenant Portal Management JSON APIs ───────────────────────────────────────

@router.get("/portal/api/me")
async def get_portal_state(
    request: Request,
    tenant: Dict[str, Any] = Depends(require_portal_tenant),
):
    base_url = str(request.base_url).rstrip("/") or APP_BASE_URL
    return {"status": 200, "response": _get_portal_payload(tenant, base_url)}


@router.post("/portal/api/settings")
async def update_tenant_settings(
    body: TenantSettingsUpdate,
    tenant: Dict[str, Any] = Depends(require_portal_tenant),
):
    provider = validate_kundli_provider(body.kundli_provider)
    with get_conn() as conn:
        conn.execute(
            """
            UPDATE tenants
            SET company_name=?, brand_name=?, theme_color=?, allowed_domains=?,
                kundli_provider=?, kundli_api_key=?, default_free_enduser_credits=?,
                enforce_enduser_credits=?, updated_at=datetime('now')
            WHERE id=?
            """,
            (
                body.company_name.strip(),
                body.brand_name.strip() or "Astrology Consultation",
                body.theme_color.strip() or "#6d28d9",
                body.allowed_domains.strip() or "*",
                provider,
                body.kundli_api_key.strip(),
                int(body.default_free_enduser_credits),
                1 if body.enforce_enduser_credits else 0,
                tenant["id"],
            ),
        )
        conn.commit()
        updated = dict(conn.execute("SELECT * FROM tenants WHERE id=?", (tenant["id"],)).fetchone())
    return {"status": 200, "response": updated}


@router.post("/portal/api/regenerate-keys")
async def regenerate_keys_endpoint(tenant: Dict[str, Any] = Depends(require_portal_tenant)):
    unified_key = regenerate_unified_api_key_for_tenant(tenant)
    return {
        "status": 200,
        "response": {
            "unified_api_key": unified_key,
            "public_key": unified_key,
            "secret_key": tenant["secret_key"],
        },
    }


@router.post("/portal/api/astrologers")
async def upsert_astrologer(
    body: AstrologerUpsertRequest,
    tenant: Dict[str, Any] = Depends(require_portal_tenant),
):
    slug = (body.slug or re.sub(r"[^a-z0-9]+", "-", body.name.lower()).strip("-")) or f"astro-{secrets.token_hex(3)}"
    try:
        json.loads(body.testimonials_json or "[]")
        t_json = body.testimonials_json or "[]"
    except Exception:
        t_json = "[]"

    with get_conn() as conn:
        if body.id:
            existing = conn.execute(
                "SELECT id FROM astrologers WHERE id=? AND tenant_id=?",
                (body.id, tenant["id"]),
            ).fetchone()
            if not existing:
                raise HTTPException(status_code=404, detail={"status": 404, "error": "Astrologer not found."})
            conn.execute(
                """
                UPDATE astrologers
                SET slug=?, name=?, title=?, bio=?, specialty_tags=?, custom_persona_note=?,
                    icon_url=?, voice_hi=?, voice_en=?, speaking_rate=?,
                    enduser_chat_cost=?, enduser_voice_cost=?, enduser_tts_cost=?, enduser_elaborate_cost=?,
                    allow_free_quota=?, base_users=?, base_chats=?, star_rating=?, reviews_count=?,
                    testimonials_json=?, is_prime=?, active=?, sort_order=?
                WHERE id=? AND tenant_id=?
                """,
                (
                    slug, body.name.strip(), body.title.strip(), body.bio.strip(),
                    body.specialty_tags.strip(), body.custom_persona_note.strip(),
                    body.icon_url.strip() or "✨", body.voice_hi.strip(), body.voice_en.strip(),
                    float(body.speaking_rate), int(body.enduser_chat_cost), int(body.enduser_voice_cost),
                    int(body.enduser_tts_cost), int(body.enduser_elaborate_cost),
                    1 if body.allow_free_quota else 0, int(body.base_users), int(body.base_chats),
                    float(body.star_rating), int(body.reviews_count), t_json,
                    1 if body.is_prime else 0, 1 if body.active else 0, int(body.sort_order),
                    body.id, tenant["id"],
                ),
            )
            aid = body.id
        else:
            # Ensure slug unique per tenant
            dup = conn.execute(
                "SELECT id FROM astrologers WHERE tenant_id=? AND slug=?",
                (tenant["id"], slug),
            ).fetchone()
            if dup:
                slug = f"{slug}-{secrets.token_hex(2)}"
            cur = conn.execute(
                """
                INSERT INTO astrologers (
                    tenant_id, slug, name, title, bio, specialty_tags, custom_persona_note,
                    icon_url, voice_hi, voice_en, speaking_rate,
                    enduser_chat_cost, enduser_voice_cost, enduser_tts_cost, enduser_elaborate_cost,
                    allow_free_quota, base_users, base_chats, star_rating, reviews_count,
                    testimonials_json, is_prime, active, sort_order
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tenant["id"], slug, body.name.strip(), body.title.strip(), body.bio.strip(),
                    body.specialty_tags.strip(), body.custom_persona_note.strip(),
                    body.icon_url.strip() or "✨", body.voice_hi.strip(), body.voice_en.strip(),
                    float(body.speaking_rate), int(body.enduser_chat_cost), int(body.enduser_voice_cost),
                    int(body.enduser_tts_cost), int(body.enduser_elaborate_cost),
                    1 if body.allow_free_quota else 0, int(body.base_users), int(body.base_chats),
                    float(body.star_rating), int(body.reviews_count), t_json,
                    1 if body.is_prime else 0, 1 if body.active else 0, int(body.sort_order),
                ),
            )
            aid = cur.lastrowid
        conn.commit()
        row = dict(conn.execute("SELECT * FROM astrologers WHERE id=?", (aid,)).fetchone())
    return {"status": 200, "response": row}


@router.delete("/portal/api/astrologers/{astro_id}")
async def delete_astrologer(
    astro_id: int,
    tenant: Dict[str, Any] = Depends(require_portal_tenant),
):
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM astrologers WHERE id=? AND tenant_id=?", (astro_id, tenant["id"]))
        conn.commit()
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail={"status": 404, "error": "Astrologer not found."})
    return {"status": 200, "response": {"deleted": True}}


@router.get("/portal/api/voice-sample")
async def portal_voice_sample(
    voice: str = Query(..., min_length=5),
    rate: float = Query(1.0, ge=0.75, le=1.25),
    tenant: Dict[str, Any] = Depends(require_portal_tenant),
):
    if not is_tts_configured():
        raise HTTPException(status_code=503, detail={"status": 503, "error": "Google Cloud TTS not configured."})
    sample_path = await get_or_create_sample_mp3(voice, speaking_rate=rate)
    return FileResponse(str(sample_path), media_type="audio/mpeg", filename=sample_path.name)


@router.post("/portal/api/links")
async def add_link_rule(
    body: LinkRuleRequest,
    tenant: Dict[str, Any] = Depends(require_portal_tenant),
):
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO tenant_link_rules (tenant_id, keywords, anchor_text, url, active) VALUES (?, ?, ?, ?, 1)",
            (tenant["id"], body.keywords.strip(), body.anchor_text.strip(), body.url.strip()),
        )
        conn.commit()
        row = dict(conn.execute("SELECT * FROM tenant_link_rules WHERE id=?", (cur.lastrowid,)).fetchone())
    return {"status": 200, "response": row}


@router.delete("/portal/api/links/{rule_id}")
async def delete_link_rule(
    rule_id: int,
    tenant: Dict[str, Any] = Depends(require_portal_tenant),
):
    with get_conn() as conn:
        conn.execute("DELETE FROM tenant_link_rules WHERE id=? AND tenant_id=?", (rule_id, tenant["id"]))
        conn.commit()
    return {"status": 200, "response": {"deleted": True}}


@router.post("/portal/api/ctas")
async def add_cta_card(
    body: CtaCardRequest,
    tenant: Dict[str, Any] = Depends(require_portal_tenant),
):
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO tenant_cta_cards (tenant_id, trigger_keywords, title, subtitle, cta_label, target_url, badge, active)
            VALUES (?, ?, ?, ?, ?, ?, ?, 1)
            """,
            (
                tenant["id"],
                body.trigger_keywords.strip(),
                body.title.strip(),
                body.subtitle.strip(),
                body.cta_label.strip(),
                body.target_url.strip(),
                body.badge.strip() or "Recommended",
            ),
        )
        conn.commit()
        row = dict(conn.execute("SELECT * FROM tenant_cta_cards WHERE id=?", (cur.lastrowid,)).fetchone())
    return {"status": 200, "response": row}


@router.delete("/portal/api/ctas/{cta_id}")
async def delete_cta_card(
    cta_id: int,
    tenant: Dict[str, Any] = Depends(require_portal_tenant),
):
    with get_conn() as conn:
        conn.execute("DELETE FROM tenant_cta_cards WHERE id=? AND tenant_id=?", (cta_id, tenant["id"]))
        conn.commit()
    return {"status": 200, "response": {"deleted": True}}


@router.post("/portal/api/purchase-pack")
async def tenant_purchase_pack(
    body: PackPurchaseRequest,
    tenant: Dict[str, Any] = Depends(require_portal_tenant),
):
    res = purchase_pack_for_tenant(tenant["id"], body.pack_id, payment_method=body.payment_method)
    return {"status": 200, "response": res}
