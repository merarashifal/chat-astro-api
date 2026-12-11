import json
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from core.billing import (
    admin_grant_credits,
    delete_pack,
    get_consumption_matrix,
    list_packs,
    update_consumption_matrix,
    upsert_pack,
)
from core.config import APP_ENV, ASTROALLAPI_BASE_URL, ASTROALLAPI_PUBLIC_URL, BASE_DIR, get_ga_measurement_id
from core.db import get_conn
from core.google_tts import (
    get_service_account,
    get_voice_audit,
    get_voices_catalog,
    is_tts_configured,
    save_service_account_json,
    sync_voices_catalog,
)
from core.sso import is_super_admin, require_super_admin, resolve_portal_tenant

templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
templates.env.globals["get_ga_measurement_id"] = get_ga_measurement_id
router = APIRouter(tags=["Platform Super Admin"])


class MatrixRowInput(BaseModel):
    action_key: str
    credits_cost: int = Field(..., ge=0, le=1000)
    label: str = ""
    description: str = ""


class MatrixUpdateRequest(BaseModel):
    items: List[MatrixRowInput]


class PackUpsertRequest(BaseModel):
    id: Optional[str] = None
    name: str = Field(..., min_length=2)
    credits: int = Field(..., ge=1)
    price_inr: float = Field(..., ge=0)
    price_usd: float = Field(..., ge=0)
    validity_days: int = Field(365, ge=1)
    badge: str = ""
    active: bool = True
    sort_order: int = 10


class TenantCreditGrantRequest(BaseModel):
    credits_delta: int
    note: str = "Super Admin balance adjustment"


class TtsCredentialsRequest(BaseModel):
    service_account_json: str


def _get_admin_overview() -> Dict[str, Any]:
    with get_conn() as conn:
        tenants = [
            dict(r)
            for r in conn.execute(
                "SELECT id, email, name, company_name, kundli_provider, cumulative_credits, credits_expires_at, is_active, created_at FROM tenants ORDER BY created_at DESC LIMIT 100"
            ).fetchall()
        ]
        recent_ledger = [
            dict(r)
            for r in conn.execute(
                "SELECT l.*, t.email AS tenant_email FROM platform_ledger l LEFT JOIN tenants t ON t.id = l.tenant_id ORDER BY l.created_at DESC LIMIT 40"
            ).fetchall()
        ]
    sa = get_service_account()
    return {
        "consumption_matrix": get_consumption_matrix(),
        "packs": list_packs(active_only=False),
        "tenants": tenants,
        "recent_ledger": recent_ledger,
        "tts": {
            "configured": is_tts_configured(),
            "client_email": sa.get("client_email") if sa else "",
            "project_id": sa.get("project_id") if sa else "",
            "audit": get_voice_audit(),
            "catalog_count": len(get_voices_catalog()),
        },
    }


@router.get("/admin", response_class=HTMLResponse)
async def admin_page(request: Request):
    tenant = await resolve_portal_tenant(request)
    if not tenant:
        base = ASTROALLAPI_BASE_URL if APP_ENV == "development" else ASTROALLAPI_PUBLIC_URL
        return templates.TemplateResponse(
            request=request,
            name="sso_gate.html",
            context={"astro_login_url": f"{base}/login", "app_env": APP_ENV, "next_path": "/admin"},
        )
    if not is_super_admin(tenant):
        return HTMLResponse(
            content="""<!DOCTYPE html><html><body style="background:#090d16;color:#f8fafc;font-family:system-ui;display:flex;align-items:center;justify-content:center;min-height:100vh;">
            <div style="background:#111827;border:1px solid #334155;border-radius:16px;padding:32px;max-width:460px;text-align:center;">
              <h2 style="margin:0 0 8px;">Super Admin Access Required</h2>
              <p style="color:#94a3b8;font-size:14px;">Signed in as <b>""" + (tenant.get("email") or "unknown") + """</b>, which is not in <code>ADMIN_EMAILS</code>.</p>
              <a href="/dashboard" style="display:inline-block;margin-top:16px;background:#7c3aed;color:#fff;padding:10px 20px;border-radius:10px;text-decoration:none;">Go to Partner Dashboard</a>
            </div></body></html>""",
            status_code=403,
        )
    overview = _get_admin_overview()
    return templates.TemplateResponse(
        request=request,
        name="admin.html",
        context={
            "tenant": tenant,
            "is_super_admin": True,
            "overview_json": json.dumps(overview),
            **overview,
        },
    )


@router.get("/admin/api/overview")
async def admin_overview_api(admin: Dict[str, Any] = Depends(require_super_admin)):
    return {"status": 200, "response": _get_admin_overview()}


@router.post("/admin/api/matrix")
async def admin_update_matrix(
    body: MatrixUpdateRequest,
    admin: Dict[str, Any] = Depends(require_super_admin),
):
    updated = update_consumption_matrix(
        [i.model_dump() for i in body.items],
        updated_by=admin.get("email") or admin["id"],
    )
    return {"status": 200, "response": {"consumption_matrix": updated}}


@router.post("/admin/api/packs")
async def admin_upsert_pack(
    body: PackUpsertRequest,
    admin: Dict[str, Any] = Depends(require_super_admin),
):
    pack = upsert_pack(body.model_dump())
    return {"status": 200, "response": {"pack": pack, "packs": list_packs(active_only=False)}}


@router.delete("/admin/api/packs/{pack_id}")
async def admin_delete_pack(
    pack_id: str,
    admin: Dict[str, Any] = Depends(require_super_admin),
):
    if not delete_pack(pack_id):
        raise HTTPException(status_code=404, detail={"status": 404, "error": "Pack not found."})
    return {"status": 200, "response": {"deleted": True, "packs": list_packs(active_only=False)}}


@router.post("/admin/api/tenants/{tenant_id}/credits")
async def admin_adjust_tenant_credits(
    tenant_id: str,
    body: TenantCreditGrantRequest,
    admin: Dict[str, Any] = Depends(require_super_admin),
):
    bal = admin_grant_credits(tenant_id, body.credits_delta, note=body.note)
    return {"status": 200, "response": {"tenant_id": tenant_id, "cumulative_credits": bal}}


@router.post("/admin/api/tts/credentials")
async def admin_save_tts_credentials(
    body: TtsCredentialsRequest,
    admin: Dict[str, Any] = Depends(require_super_admin),
):
    ok, msg = save_service_account_json(body.service_account_json)
    if not ok:
        raise HTTPException(status_code=400, detail={"status": 400, "error": msg})
    return {"status": 200, "response": {"message": msg}}


@router.post("/admin/api/tts/sync-voices")
async def admin_sync_google_voices(admin: Dict[str, Any] = Depends(require_super_admin)):
    res = await sync_voices_catalog()
    return {"status": 200, "response": res}
