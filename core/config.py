import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

APP_ENV = os.getenv("APP_ENV", "development").strip().lower()
APP_BASE_URL = os.getenv("APP_BASE_URL", "http://127.0.0.1:8001").rstrip("/")
APP_SECRET_KEY = os.getenv("APP_SECRET_KEY", "dev-secret-change-me-in-production")

ASTROALLAPI_BASE_URL = os.getenv("ASTROALLAPI_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
ASTROALLAPI_PUBLIC_URL = os.getenv("ASTROALLAPI_PUBLIC_URL", "https://astroallapi.com").rstrip("/")
ASTROALLAPI_DB_PATH = os.getenv("ASTROALLAPI_DB_PATH", "D:/vedic-astro-api/users.db")

ADMIN_EMAILS = {
    e.strip().lower()
    for e in os.getenv("ADMIN_EMAILS", "admin@astroallapi.com").split(",")
    if e.strip()
}

VEDICASTROAPI_BASE_URL = os.getenv("VEDICASTROAPI_BASE_URL", "https://api.vedicastroapi.com/v3-json").rstrip("/")

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_DEFAULT_MODEL = os.getenv("GEMINI_DEFAULT_MODEL", "gemini-flash-lite-latest").strip() or "gemini-flash-lite-latest"

GOOGLE_TTS_SERVICE_ACCOUNT_PATH = os.getenv("GOOGLE_TTS_SERVICE_ACCOUNT_PATH", str(BASE_DIR / ".private" / "gcloud-tts-sa.json")).strip()
GOOGLE_TTS_SERVICE_ACCOUNT_JSON = os.getenv("GOOGLE_TTS_SERVICE_ACCOUNT_JSON", "").strip()
OUTBOUND_PROXY_URL = os.getenv("OUTBOUND_PROXY_URL", "").strip() or None

DB_PATH = Path(os.getenv("CHAT_SAAS_DB_PATH", str(BASE_DIR / "chat_saas.db")))
STATIC_DIR = BASE_DIR / "static"
SAMPLES_DIR = STATIC_DIR / "voice-samples"
MEDIA_DIR = STATIC_DIR / "media"
PRIVATE_DIR = BASE_DIR / ".private"

# Strictly ONLY AstroAllAPI.com or VedicAstroAPI.com (no json_passthrough or arbitrary third-party providers)
ALLOWED_KUNDLI_PROVIDERS = ("astroallapi", "vedicastroapi")

for _d in (STATIC_DIR, SAMPLES_DIR, MEDIA_DIR, PRIVATE_DIR):
    _d.mkdir(parents=True, exist_ok=True)


def get_ga_measurement_id() -> str:
    import re
    import sqlite3

    pat = re.compile(r"^(G|GT)-[A-Z0-9]{4,20}$")
    env_val = os.getenv("GA_MEASUREMENT_ID", "").strip().upper()
    if env_val and pat.match(env_val):
        return env_val
    try:
        db_p = Path(ASTROALLAPI_DB_PATH)
        if db_p.exists():
            conn = sqlite3.connect(str(db_p), timeout=2.0)
            try:
                row = conn.execute(
                    "SELECT value FROM billing_settings WHERE key='ga_measurement_id'"
                ).fetchone()
                if row and row[0]:
                    db_val = str(row[0]).strip().upper()
                    if pat.match(db_val):
                        return db_val
            finally:
                conn.close()
    except Exception:
        pass
    return ""


def make_external_async_client(timeout: float = 20.0, use_proxy: bool = True):
    """Create an httpx.AsyncClient honoring optional OUTBOUND_PROXY_URL for external Google/API calls."""
    import httpx

    kwargs = {"timeout": timeout}
    if use_proxy and OUTBOUND_PROXY_URL:
        kwargs["proxy"] = OUTBOUND_PROXY_URL
    return httpx.AsyncClient(**kwargs)
