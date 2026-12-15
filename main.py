from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles

from core.billing import get_consumption_matrix, list_unified_catalog_packs
from core.config import APP_ENV, BASE_DIR, ALLOWED_KUNDLI_PROVIDERS
from core.db import init_db
from core.google_tts import is_tts_configured
from core.seo import build_chat_llms_txt, build_chat_robots_txt, build_chat_sitemap_xml
from routers.admin_portal import router as admin_router
from routers.public_v1 import router as public_v1_router
from routers.tenant_portal import router as tenant_router

init_db()

app = FastAPI(
    title="AstroAllAPI Chat & Voice SaaS",
    description="Commercial Multi-Tenant AI Astrology Text & Voice Consultation API + SDK Platform (chat.astroallapi.com)",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

sdk_dir = BASE_DIR / "sdk"
sdk_dir.mkdir(parents=True, exist_ok=True)

app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
app.mount("/sdk", StaticFiles(directory=str(sdk_dir)), name="sdk")

app.include_router(public_v1_router)
app.include_router(tenant_router)
app.include_router(admin_router)


@app.middleware("http")
async def seo_noindex_private_routes(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path
    if any(path.startswith(p) for p in ("/dashboard", "/admin", "/portal/", "/v1/", "/sso")):
        response.headers.setdefault("X-Robots-Tag", "noindex, nofollow, noarchive")
    return response


@app.get("/robots.txt", include_in_schema=False)
def chat_robots_txt():
    return PlainTextResponse(
        content=build_chat_robots_txt(),
        headers={"Cache-Control": "public, max-age=3600"},
    )


@app.get("/sitemap.xml", include_in_schema=False)
def chat_sitemap_xml():
    return Response(
        content=build_chat_sitemap_xml(),
        media_type="application/xml; charset=utf-8",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@app.get("/llms.txt", include_in_schema=False)
def chat_llms_txt():
    return PlainTextResponse(
        content=build_chat_llms_txt(
            full=False,
            matrix=get_consumption_matrix(),
            packs=list_unified_catalog_packs(include_api_only=True),
        ),
        media_type="text/plain; charset=utf-8",
        headers={"Cache-Control": "public, max-age=1800"},
    )


@app.get("/llms-full.txt", include_in_schema=False)
def chat_llms_full_txt():
    return PlainTextResponse(
        content=build_chat_llms_txt(
            full=True,
            matrix=get_consumption_matrix(),
            packs=list_unified_catalog_packs(include_api_only=True),
        ),
        media_type="text/plain; charset=utf-8",
        headers={"Cache-Control": "public, max-age=1800"},
    )


@app.get("/health", tags=["System"])
def health_check():
    return {
        "status": "ok",
        "service": "chat.astroallapi.com",
        "env": APP_ENV,
        "tts_configured": is_tts_configured(),
        "allowed_kundli_providers": list(ALLOWED_KUNDLI_PROVIDERS),
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="127.0.0.1", port=8001, reload=True)
