import json
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core.billing as billing_mod
import core.config as config_mod
import core.db as db_mod
import core.kundli_client as kundli_mod
import core.sso as sso_mod
from main import app


@pytest.fixture()
def isolated_env(tmp_path, monkeypatch):
    test_db = tmp_path / "test_chat_saas.db"
    astro_db = tmp_path / "test_astro_users.db"

    monkeypatch.setattr(config_mod, "DB_PATH", test_db)
    monkeypatch.setattr(db_mod, "DB_PATH", test_db)
    monkeypatch.setattr(sso_mod, "ASTROALLAPI_DB_PATH", str(astro_db))
    monkeypatch.setattr(config_mod, "ASTROALLAPI_DB_PATH", str(astro_db))
    monkeypatch.setattr(config_mod, "ADMIN_EMAILS", {"admin@astroallapi.com"})
    monkeypatch.setattr(sso_mod, "ADMIN_EMAILS", {"admin@astroallapi.com"})

    db_mod.init_db(str(test_db))

    # Create mock astroallapi users.db for SSO testing
    conn = sqlite3.connect(str(astro_db))
    conn.executescript(
        """
        CREATE TABLE users (
            id TEXT PRIMARY KEY,
            email TEXT,
            name TEXT,
            api_key TEXT,
            is_active INTEGER DEFAULT 1,
            company_name TEXT DEFAULT ''
        );
        CREATE TABLE sessions (
            token TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL
        );
        """
    )
    future = (datetime.now() + timedelta(days=7)).isoformat()
    conn.execute(
        "INSERT INTO users (id, email, name, api_key, is_active) VALUES ('u_admin', 'admin@astroallapi.com', 'Super Admin', 'astro_key_admin', 1)"
    )
    conn.execute(
        "INSERT INTO sessions (token, user_id, created_at, expires_at) VALUES ('tok_admin_sso', 'u_admin', ?, ?)",
        (datetime.now().isoformat(), future),
    )
    conn.execute(
        "INSERT INTO users (id, email, name, api_key, is_active) VALUES ('u_partner', 'partner@example.com', 'Partner One', 'astro_key_partner', 1)"
    )
    conn.execute(
        "INSERT INTO sessions (token, user_id, created_at, expires_at) VALUES ('tok_partner_sso', 'u_partner', ?, ?)",
        (datetime.now().isoformat(), future),
    )
    conn.commit()
    conn.close()

    return TestClient(app)


def test_sso_auto_provisions_tenant_and_enforces_admin_role(isolated_env):
    client = isolated_env

    # 1. Partner signs in automatically via shared astro_session cookie
    res = client.get("/portal/api/me", cookies={"astro_session": "tok_partner_sso"})
    assert res.status_code == 200
    body = res.json()["response"]
    assert body["tenant"]["email"] == "partner@example.com"
    assert body["tenant"]["kundli_api_key"] == "astro_key_partner"
    assert body["tenant"]["cumulative_credits"] == 500
    assert body["is_super_admin"] is False
    assert len(body["astrologers"]) >= 2

    # 2. Partner cannot access Super Admin Matrix endpoint
    denied = client.post(
        "/admin/api/matrix",
        cookies={"astro_session": "tok_partner_sso"},
        json={"items": [{"action_key": "text_chat", "credits_cost": 9}]},
    )
    assert denied.status_code == 403


def test_strict_kundli_provider_rejects_json_passthrough(isolated_env):
    client = isolated_env
    cookies = {"astro_session": "tok_partner_sso"}

    # Reject json_passthrough & unsupported provider
    for bad_prov in ("json_passthrough", "prokerala", "custom_json"):
        r = client.post(
            "/portal/api/settings",
            cookies=cookies,
            json={"kundli_provider": bad_prov, "kundli_api_key": "abc"},
        )
        assert r.status_code in (400, 422), f"{bad_prov} must be rejected"

    # Accept strict allowed providers
    for ok_prov in ("vedicastroapi", "astroallapi"):
        r = client.post(
            "/portal/api/settings",
            cookies=cookies,
            json={"kundli_provider": ok_prov, "kundli_api_key": "test_key_123"},
        )
        assert r.status_code == 200
        assert r.json()["response"]["kundli_provider"] == ok_prov

    # Reject extra/json_passthrough payload on public /v1/kundli
    pk = client.get("/portal/api/me", cookies=cookies).json()["response"]["tenant"]["public_key"]
    r_extra = client.post(
        "/v1/kundli",
        headers={"x-api-key": pk},
        json={
            "external_user_id": "seeker_1",
            "dob": "15/08/1995",
            "tob": "10:30",
            "lat": 28.6139,
            "lon": 77.2090,
            "tz": 5.5,
            "kundli_json": {"ascendant": "Aries"},
        },
    )
    assert r_extra.status_code == 422


def test_dynamic_matrix_packs_and_cumulative_deductions(isolated_env, monkeypatch):
    client = isolated_env
    admin_cookies = {"astro_session": "tok_admin_sso"}
    partner_cookies = {"astro_session": "tok_partner_sso"}

    me = client.get("/portal/api/me", cookies=partner_cookies).json()["response"]
    pk = me["tenant"]["public_key"]
    sk = me["tenant"]["secret_key"]
    assert me["tenant"]["cumulative_credits"] == 500

    # Configure a link rule and CTA card for the tenant
    client.post(
        "/portal/api/links",
        cookies=partner_cookies,
        json={"keywords": "Mahadasha", "url": "https://partner.com/dasha-report"},
    )
    client.post(
        "/portal/api/ctas",
        cookies=partner_cookies,
        json={
            "trigger_keywords": "career,promotion",
            "title": "Career Growth Timing Report",
            "subtitle": "Complete 5-year dasha breakdown",
            "cta_label": "Unlock Report",
            "target_url": "https://partner.com/career",
        },
    )

    # Top up end-user credits via secret key so seeker won't hit 402 before platform checks
    topup = client.post(
        "/v1/enduser/wallet/topup",
        headers={"x-api-key": sk},
        json={"external_user_id": "seeker_1", "credits": 100},
    )
    assert topup.status_code == 200
    assert topup.json()["response"]["enduser_credits"] == 102

    # Mock Gemini AI + TTS synthesis for deterministic unit test
    monkeypatch.setattr(
        "routers.public_v1.generate_chat_reply",
        AsyncMock(
            return_value={
                "reply": "Dear seeker, your **Mahadasha** shows steady career progress over the next 4 months.",
                "quick_chips": ["Ask about salary rise", "Sattvic remedy"],
                "lang": "en",
                "model": "mock-gemini",
            }
        ),
    )
    monkeypatch.setattr("routers.public_v1.is_tts_configured", lambda: True)
    monkeypatch.setattr("routers.public_v1.synthesize_mp3", AsyncMock(return_value=b"ID3MOCKMP3BYTES"))

    # 1. Default matrix rate for text_chat = 5 (Sheet 1 Matrix)
    r1 = client.post(
        "/v1/chat",
        headers={"x-api-key": pk},
        json={"external_user_id": "seeker_1", "astrologer_slug": "maa-niyati", "message": "How is my career progression?"},
    )
    assert r1.status_code == 200
    d1 = r1.json()["response"]
    assert d1["platform_deducted"] == 5
    assert d1["tenant_cumulative_credits"] == 495
    assert "https://partner.com/dasha-report" in d1["reply"]
    assert len(d1["cta_cards"]) == 1

    # 2. Super Admin dynamically updates consumption matrix (text_chat=4, deep_dive=7, tts_read=3)
    upd = client.post(
        "/admin/api/matrix",
        cookies=admin_cookies,
        json={
            "items": [
                {"action_key": "text_chat", "credits_cost": 4},
                {"action_key": "deep_dive", "credits_cost": 7},
                {"action_key": "tts_read", "credits_cost": 3},
            ]
        },
    )
    assert upd.status_code == 200

    # 3. Chat now deducts 4 cumulative credits from same wallet (495 -> 491)
    r2 = client.post(
        "/v1/chat",
        headers={"x-api-key": pk},
        json={"external_user_id": "seeker_1", "astrologer_slug": "acharya-rudra", "message": "Tell me about career timing"},
    )
    assert r2.status_code == 200
    assert r2.json()["response"]["platform_deducted"] == 4
    assert r2.json()["response"]["tenant_cumulative_credits"] == 491

    # 4. Deep dive deducts 7 cumulative credits (491 -> 484)
    r3 = client.post(
        "/v1/elaborate",
        headers={"x-api-key": pk},
        json={"external_user_id": "seeker_1", "astrologer_slug": "acharya-rudra", "topic_message": "career growth"},
    )
    assert r3.status_code == 200
    assert r3.json()["response"]["platform_deducted"] == 7
    assert r3.json()["response"]["tenant_cumulative_credits"] == 484

    # 5. On-demand TTS listen deducts 3 cumulative credits (484 -> 481)
    r4 = client.post(
        "/v1/tts-read",
        headers={"x-api-key": pk},
        json={
            "external_user_id": "seeker_1",
            "astrologer_slug": "maa-niyati",
            "message_id": d1["message_id"],
            "lang": "en",
        },
    )
    assert r4.status_code == 200
    assert r4.json()["response"]["platform_deducted"] == 3
    assert r4.json()["response"]["tenant_cumulative_credits"] == 481
    assert r4.json()["response"]["audio_url"].endswith(".mp3")

    # 6. Histories are isolated per astrologer while init enforces no_in_chat_switcher
    init_n = client.get("/v1/init?external_user_id=seeker_1&astrologer_slug=maa-niyati", headers={"x-api-key": pk}).json()["response"]
    init_r = client.get("/v1/init?external_user_id=seeker_1&astrologer_slug=acharya-rudra", headers={"x-api-key": pk}).json()["response"]
    assert init_n["no_in_chat_switcher"] is True
    assert len(init_n["history"]) == 2
    assert len(init_r["history"]) == 4

    # 7. Admin creates a dynamic pack -> Partner buys it -> credits added
    p_res = client.post(
        "/admin/api/packs",
        cookies=admin_cookies,
        json={"id": "pack_custom_test", "name": "Festive Boost", "credits": 1200, "price_inr": 1500, "price_usd": 19, "validity_days": 90},
    )
    assert p_res.status_code == 200
    buy_res = client.post(
        "/portal/api/purchase-pack",
        cookies=partner_cookies,
        json={"pack_id": "pack_custom_test"},
    )
    assert buy_res.status_code == 200
    assert buy_res.json()["response"]["cumulative_credits"] == 481 + 1200


def test_public_assets_and_wp_zip_served(isolated_env):
    client = isolated_env
    assert client.get("/health").status_code == 200
    assert client.get("/").status_code == 200
    assert client.get("/docs/api").status_code == 200
    sdk = client.get("/sdk/astro-chat.js")
    assert sdk.status_code == 200
    assert "AstroChat" in sdk.text
    zip_res = client.get("/static/downloads/astroallapi-chat-client.zip")
    assert zip_res.status_code == 200
    assert len(zip_res.content) > 1000


def test_unified_api_key_serves_chat_and_rotates_cleanly(isolated_env, monkeypatch):
    client = isolated_env

    # Partner never even opened Chat Dashboard first — uses their AstroAllAPI key directly!
    res = client.get("/v1/astrologers", headers={"x-api-key": "astro_key_partner"})
    assert res.status_code == 200
    assert len(res.json()["response"]["astrologers"]) >= 2

    # Same unified key works for server-side enduser topup & chat
    top = client.post(
        "/v1/enduser/wallet/topup",
        headers={"x-api-key": "astro_key_partner"},
        json={"external_user_id": "u_unified", "credits": 25},
    )
    assert top.status_code == 200
    assert top.json()["response"]["enduser_credits"] == 27

    monkeypatch.setattr(
        "routers.public_v1.generate_chat_reply",
        AsyncMock(
            return_value={
                "reply": "Namaste! Unified key active.",
                "quick_chips": [],
                "lang": "en",
                "model": "mock",
            }
        ),
    )
    c_res = client.post(
        "/v1/chat",
        headers={"x-api-key": "astro_key_partner"},
        json={"external_user_id": "u_unified", "astrologer_slug": "maa-niyati", "message": "Hello"},
    )
    assert c_res.status_code == 200

    # Rotating key via Chat Studio updates BOTH users.db and tenants.unified_api_key
    rot = client.post("/portal/api/regenerate-keys", cookies={"astro_session": "tok_partner_sso"})
    assert rot.status_code == 200
    new_k = rot.json()["response"]["unified_api_key"]
    assert new_k.startswith("ask_") and new_k != "astro_key_partner"

    # Old key no longer works; new key works immediately
    assert client.get("/v1/astrologers", headers={"x-api-key": "astro_key_partner"}).status_code == 401
    assert client.get("/v1/astrologers", headers={"x-api-key": new_k}).status_code == 200


def test_voice_consultation_and_astroallapi_v1_kundli_prefix(isolated_env, monkeypatch):
    client = isolated_env

    # Notice: NO end-user topup needed when enforce_enduser_credits=0 (website/app handles end-user billing itself)
    called_urls = []

    class FakeResp:
        status_code = 200
        def json(self):
            return {"status": 200, "response": {"0": {"full_name": "Ascendant", "zodiac": "Aries"}, "rasi": "Taurus"}}

    class FakeClient:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): pass
        async def get(self, url, **kwargs):
            called_urls.append(url)
            return FakeResp()

    monkeypatch.setattr("core.kundli_client.make_external_async_client", lambda **kw: FakeClient())
    k_res = client.post(
        "/v1/kundli",
        headers={"x-api-key": "astro_key_partner"},
        json={"external_user_id": "u_voice", "dob": "15/08/1995", "tob": "10:30", "lat": 28.6139, "lon": 77.2090, "tz": 5.5},
    )
    assert k_res.status_code == 200
    assert any(u.endswith("/v1/horoscope/planet-details") for u in called_urls)
    assert not any("/api/v1/" in u for u in called_urls)

    # Verify /v1/voice returns transcription, reply, audio_url, and deducts voice_chat credits (70 cr per Sheet 1 Matrix)
    monkeypatch.setattr(
        "routers.public_v1.process_voice_consultation",
        AsyncMock(
            return_value={
                "transcription": "Meri shaadi kab hogi?",
                "reply": "आपकी कुंडली के अनुसार आगामी कुछ महीनों में विवाह के शुभ योग बन रहे हैं।",
                "lang": "hi",
                "audio_file_id": None,
            }
        ),
    )
    v_res = client.post(
        "/v1/voice",
        headers={"x-api-key": "astro_key_partner"},
        data={"external_user_id": "u_voice", "astrologer_slug": "maa-niyati", "lang": "hi"},
        files={"audio": ("voice.webm", b"FAKEWEBM", "audio/webm")},
    )
    assert v_res.status_code == 200
    vd = v_res.json()["response"]
    assert vd["transcription"] == "Meri shaadi kab hogi?"
    assert vd["platform_deducted"] == 70
