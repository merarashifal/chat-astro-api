import json
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from core.config import ALLOWED_KUNDLI_PROVIDERS, DB_PATH

DEFAULT_CONSUMPTION_MATRIX = [
    ("text_chat", "Chat Text (Short AI)", "Per AI astrologer text reply or quick-chip follow-up (50% cap on mixed plans, 100% on Chat Top-Up)", 5),
    ("voice_chat", "Chat Full TTS (Voice-to-Voice)", "Spoken audio question + AI response + HD voice MP3 reply (12% combined TTS cap on mixed plans, 100% Uncapped on Chat Top-Up)", 70),
    ("deep_dive", "Chat Detail (Deep Analysis)", "Expanded planetary, Dasha timing, and Dosha deep-dive answer (50% cap on mixed plans, 100% on Chat Top-Up)", 20),
    ("tts_read", "Chat Read TTS (Read Aloud)", "Read any existing text reply aloud via HD voice MP3 (12% combined TTS cap on mixed plans, 100% Uncapped on Chat Top-Up)", 50),
    ("chart_fetch", "All Other API (Kundli Sync)", "Birth chart normalization & caching for a seeker", 2),
]

DEFAULT_PACKS = [
    ("pack_starter", "Starter Studio", 500, 999.0, 12.0, 180, "Quick Launch", 1, 1),
    ("pack_growth", "Growth Astro", 2500, 3999.0, 49.0, 365, "Most Popular", 1, 2),
    ("pack_scale", "Scale Network", 10000, 12999.0, 159.0, 365, "Best Value", 1, 3),
    ("pack_enterprise", "Enterprise Custom", 50000, 49999.0, 599.0, 365, "High Volume", 1, 4),
]

DEFAULT_ASTROLOGERS = [
    {
        "slug": "maa-niyati",
        "name": "Maa Niyati",
        "title": "Senior Vedic & Relationship Mentor",
        "bio": "Warm, deeply empathetic family astrologer specializing in marriage compatibility, Mangal Dosha guidance, emotional healing, and practical Sattvic remedies.",
        "specialty_tags": "Love & Marriage, Family Peace, Kundli Dosha, Remedies",
        "custom_persona_note": "Speak with serene maternal warmth, patient reassurance, and clear Dasha timing.",
        "icon_url": "🪷",
        "voice_hi": "hi-IN-Chirp3-HD-Achernar",
        "voice_en": "en-IN-Chirp3-HD-Achernar",
        "speaking_rate": 1.0,
        "enduser_chat_cost": 1,
        "enduser_voice_cost": 5,
        "enduser_tts_cost": 2,
        "enduser_elaborate_cost": 3,
        "allow_free_quota": 1,
        "base_users": 1420,
        "base_chats": 6890,
        "star_rating": 4.9,
        "reviews_count": 318,
        "testimonials_json": json.dumps([
            {"user": "Ananya R.", "city": "Jaipur", "rating": 5, "text": "Felt like speaking to an elder sister who genuinely understands family pressure."},
            {"user": "Rohan M.", "city": "Mumbai", "rating": 5, "text": "Clear Dasha timeline without creating unnecessary fear about Mangal Dosha."}
        ]),
        "is_prime": 1,
        "sort_order": 1,
    },
    {
        "slug": "acharya-rudra",
        "name": "Acharya Rudra",
        "title": "Vedic Career, Finance & Dasha Strategist",
        "bio": "Structured Jyotish scholar with 18+ years decoding Mahadasha transitions, job switches, business expansion windows, and Sade Sati resilience.",
        "specialty_tags": "Career & Job, Business Growth, Wealth, Sade Sati",
        "custom_persona_note": "Be encouraging, decisive, analytical about 10th/11th house & Dasha dates, and direct.",
        "icon_url": "🔱",
        "voice_hi": "hi-IN-Chirp3-HD-Orus",
        "voice_en": "en-IN-Chirp3-HD-Orus",
        "speaking_rate": 1.0,
        "enduser_chat_cost": 2,
        "enduser_voice_cost": 6,
        "enduser_tts_cost": 2,
        "enduser_elaborate_cost": 4,
        "allow_free_quota": 1,
        "base_users": 980,
        "base_chats": 4120,
        "star_rating": 4.8,
        "reviews_count": 214,
        "testimonials_json": json.dumps([
            {"user": "Vikram S.", "city": "Bengaluru", "rating": 5, "text": "Pinpointed the exact quarterly window for my job transition."},
        ]),
        "is_prime": 0,
        "sort_order": 2,
    },
]


@contextmanager
def get_conn(db_path: Optional[str] = None):
    target = str(db_path or DB_PATH)
    conn = sqlite3.connect(target, timeout=30.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        yield conn
    finally:
        conn.close()


def init_db(db_path: Optional[str] = None) -> None:
    now = datetime.now().isoformat()
    with get_conn(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS consumption_matrix (
                action_key TEXT PRIMARY KEY,
                label TEXT NOT NULL,
                description TEXT NOT NULL,
                credits_cost INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL,
                updated_by TEXT DEFAULT 'system'
            );

            CREATE TABLE IF NOT EXISTS platform_packs (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                credits INTEGER NOT NULL,
                price_inr REAL NOT NULL,
                price_usd REAL NOT NULL,
                validity_days INTEGER NOT NULL DEFAULT 365,
                badge TEXT DEFAULT '',
                active INTEGER NOT NULL DEFAULT 1,
                sort_order INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS platform_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS tenants (
                id TEXT PRIMARY KEY,
                sso_user_id TEXT UNIQUE,
                email TEXT DEFAULT '',
                name TEXT DEFAULT '',
                company_name TEXT DEFAULT '',
                unified_api_key TEXT DEFAULT '',
                public_key TEXT UNIQUE NOT NULL,
                secret_key TEXT UNIQUE NOT NULL,
                allowed_domains TEXT DEFAULT '*',
                kundli_provider TEXT NOT NULL DEFAULT 'astroallapi' CHECK(kundli_provider IN ('astroallapi', 'vedicastroapi')),
                kundli_api_key TEXT DEFAULT '',
                theme_color TEXT DEFAULT '#6d28d9',
                brand_name TEXT DEFAULT 'Astrology Consultation',
                cumulative_credits INTEGER NOT NULL DEFAULT 500,
                credits_expires_at TEXT,
                default_free_enduser_credits INTEGER NOT NULL DEFAULT 2,
                enforce_enduser_credits INTEGER NOT NULL DEFAULT 0,
                webhook_url TEXT DEFAULT '',
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS platform_ledger (
                id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL,
                entry_type TEXT NOT NULL,
                action_key TEXT NOT NULL,
                credits_delta INTEGER NOT NULL,
                balance_after INTEGER NOT NULL,
                unit_rate_used INTEGER NOT NULL DEFAULT 0,
                astrologer_slug TEXT DEFAULT '',
                external_user_id TEXT DEFAULT '',
                note TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                FOREIGN KEY(tenant_id) REFERENCES tenants(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS platform_invoices (
                id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL,
                pack_id TEXT NOT NULL,
                pack_name TEXT NOT NULL,
                credits_added INTEGER NOT NULL,
                amount_inr REAL NOT NULL,
                amount_usd REAL NOT NULL,
                payment_method TEXT DEFAULT 'Sandbox Instant Pay',
                created_at TEXT NOT NULL,
                FOREIGN KEY(tenant_id) REFERENCES tenants(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS astrologers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tenant_id TEXT NOT NULL,
                slug TEXT NOT NULL,
                name TEXT NOT NULL,
                title TEXT NOT NULL,
                bio TEXT DEFAULT '',
                specialty_tags TEXT DEFAULT '',
                custom_persona_note TEXT DEFAULT '',
                icon_url TEXT DEFAULT '✨',
                voice_hi TEXT DEFAULT 'hi-IN-Chirp3-HD-Achernar',
                voice_en TEXT DEFAULT 'en-IN-Chirp3-HD-Achernar',
                speaking_rate REAL NOT NULL DEFAULT 1.0,
                enduser_chat_cost INTEGER NOT NULL DEFAULT 1,
                enduser_voice_cost INTEGER NOT NULL DEFAULT 5,
                enduser_tts_cost INTEGER NOT NULL DEFAULT 2,
                enduser_elaborate_cost INTEGER NOT NULL DEFAULT 3,
                allow_free_quota INTEGER NOT NULL DEFAULT 1,
                base_users INTEGER NOT NULL DEFAULT 120,
                base_chats INTEGER NOT NULL DEFAULT 450,
                live_users INTEGER NOT NULL DEFAULT 0,
                live_chats INTEGER NOT NULL DEFAULT 0,
                star_rating REAL NOT NULL DEFAULT 4.8,
                reviews_count INTEGER NOT NULL DEFAULT 42,
                testimonials_json TEXT DEFAULT '[]',
                is_prime INTEGER NOT NULL DEFAULT 0,
                active INTEGER NOT NULL DEFAULT 1,
                sort_order INTEGER NOT NULL DEFAULT 1,
                UNIQUE(tenant_id, slug),
                FOREIGN KEY(tenant_id) REFERENCES tenants(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS tenant_link_rules (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tenant_id TEXT NOT NULL,
                keywords TEXT NOT NULL,
                anchor_text TEXT NOT NULL,
                url TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
                FOREIGN KEY(tenant_id) REFERENCES tenants(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS tenant_cta_cards (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tenant_id TEXT NOT NULL,
                trigger_keywords TEXT NOT NULL,
                title TEXT NOT NULL,
                subtitle TEXT DEFAULT '',
                cta_label TEXT NOT NULL,
                target_url TEXT NOT NULL,
                badge TEXT DEFAULT 'Recommended',
                active INTEGER NOT NULL DEFAULT 1,
                FOREIGN KEY(tenant_id) REFERENCES tenants(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS end_user_charts (
                tenant_id TEXT NOT NULL,
                external_user_id TEXT NOT NULL,
                dob TEXT NOT NULL,
                tob TEXT NOT NULL,
                lat REAL NOT NULL,
                lon REAL NOT NULL,
                tz REAL NOT NULL,
                place TEXT DEFAULT '',
                provider TEXT NOT NULL,
                profile_json TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY(tenant_id, external_user_id),
                FOREIGN KEY(tenant_id) REFERENCES tenants(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS end_user_wallets (
                tenant_id TEXT NOT NULL,
                external_user_id TEXT NOT NULL,
                credits INTEGER NOT NULL DEFAULT 2,
                free_quota_granted INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL,
                PRIMARY KEY(tenant_id, external_user_id),
                FOREIGN KEY(tenant_id) REFERENCES tenants(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS chat_sessions (
                id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL,
                external_user_id TEXT NOT NULL,
                astrologer_slug TEXT NOT NULL,
                lang TEXT DEFAULT 'en',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(tenant_id, external_user_id, astrologer_slug),
                FOREIGN KEY(tenant_id) REFERENCES tenants(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS chat_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                meta_json TEXT DEFAULT '{}',
                created_at TEXT NOT NULL,
                FOREIGN KEY(session_id) REFERENCES chat_sessions(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS google_voices_catalog (
                name TEXT PRIMARY KEY,
                locale TEXT NOT NULL,
                gender TEXT NOT NULL,
                tier TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_ledger_tenant ON platform_ledger(tenant_id, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_messages_session ON chat_messages(session_id, id);
            """
        )

        # Non-destructive column migrations for existing deployments
        existing_t_cols = {r["name"] for r in conn.execute("PRAGMA table_info(tenants)").fetchall()}
        if "unified_api_key" not in existing_t_cols:
            conn.execute("ALTER TABLE tenants ADD COLUMN unified_api_key TEXT DEFAULT ''")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tenants_unified_key ON tenants(unified_api_key)")
        if "enforce_enduser_credits" not in existing_t_cols:
            conn.execute("ALTER TABLE tenants ADD COLUMN enforce_enduser_credits INTEGER NOT NULL DEFAULT 0")

        # Seed dynamic consumption matrix if empty
        for action_key, label, desc, cost in DEFAULT_CONSUMPTION_MATRIX:
            conn.execute(
                """
                INSERT OR IGNORE INTO consumption_matrix (action_key, label, description, credits_cost, updated_at, updated_by)
                VALUES (?, ?, ?, ?, ?, 'system')
                """,
                (action_key, label, desc, cost, now),
            )

        # Seed default credit packs if empty
        existing_packs = conn.execute("SELECT COUNT(*) FROM platform_packs").fetchone()[0]
        if existing_packs == 0:
            for pid, pname, cred, pinr, pusd, vdays, badge, active, sort in DEFAULT_PACKS:
                conn.execute(
                    """
                    INSERT INTO platform_packs (id, name, credits, price_inr, price_usd, validity_days, badge, active, sort_order, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (pid, pname, cred, pinr, pusd, vdays, badge, active, sort, now),
                )

        # Seed platform setting defaults
        conn.execute(
            "INSERT OR IGNORE INTO platform_settings (key, value, updated_at) VALUES (?, ?, ?)",
            ("default_tenant_sandbox_credits", "500", now),
        )
        # One-time migration of consumption_matrix to exact Sheet 1 credit rates (5, 70, 20, 50, 2)
        seeded_v2 = conn.execute("SELECT value FROM platform_settings WHERE key='sheet_matrix_v2_seeded'").fetchone()
        if not seeded_v2 or seeded_v2["value"] != "1":
            for action_key, label, desc, cost in DEFAULT_CONSUMPTION_MATRIX:
                conn.execute(
                    """
                    INSERT INTO consumption_matrix (action_key, label, description, credits_cost, updated_at, updated_by)
                    VALUES (?, ?, ?, ?, ?, 'sheet_v2_seed')
                    ON CONFLICT(action_key) DO UPDATE SET
                        label=excluded.label,
                        description=excluded.description,
                        credits_cost=excluded.credits_cost,
                        updated_at=excluded.updated_at,
                        updated_by=excluded.updated_by
                    """,
                    (action_key, label, desc, cost, now),
                )
            conn.execute(
                "INSERT INTO platform_settings (key, value, updated_at) VALUES ('sheet_matrix_v2_seeded', '1', ?) ON CONFLICT(key) DO UPDATE SET value='1', updated_at=excluded.updated_at",
                (now,),
            )

        conn.commit()


def seed_default_astrologers_for_tenant(conn: sqlite3.Connection, tenant_id: str) -> None:
    count = conn.execute("SELECT COUNT(*) FROM astrologers WHERE tenant_id=?", (tenant_id,)).fetchone()[0]
    if count > 0:
        return
    for item in DEFAULT_ASTROLOGERS:
        conn.execute(
            """
            INSERT INTO astrologers (
                tenant_id, slug, name, title, bio, specialty_tags, custom_persona_note,
                icon_url, voice_hi, voice_en, speaking_rate,
                enduser_chat_cost, enduser_voice_cost, enduser_tts_cost, enduser_elaborate_cost,
                allow_free_quota, base_users, base_chats, star_rating, reviews_count,
                testimonials_json, is_prime, active, sort_order
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
            """,
            (
                tenant_id,
                item["slug"],
                item["name"],
                item["title"],
                item["bio"],
                item["specialty_tags"],
                item["custom_persona_note"],
                item["icon_url"],
                item["voice_hi"],
                item["voice_en"],
                item["speaking_rate"],
                item["enduser_chat_cost"],
                item["enduser_voice_cost"],
                item["enduser_tts_cost"],
                item["enduser_elaborate_cost"],
                item["allow_free_quota"],
                item["base_users"],
                item["base_chats"],
                item["star_rating"],
                item["reviews_count"],
                item["testimonials_json"],
                item["is_prime"],
                item["sort_order"],
            ),
        )


def generate_tenant_keys() -> tuple[str, str]:
    return f"pk_live_{secrets.token_hex(16)}", f"sk_live_{secrets.token_hex(24)}"


def get_or_provision_tenant_for_sso(
    sso_user_id: str,
    email: str = "",
    name: str = "",
    astroallapi_key: str = "",
    company_name: str = "",
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Find or create a B2B tenant account mapped 1:1 to an AstroAllAPI SSO user."""
    now = datetime.now()
    now_iso = now.isoformat()
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM tenants WHERE sso_user_id=?", (sso_user_id,)).fetchone()
        if not row and email:
            row = conn.execute("SELECT * FROM tenants WHERE lower(email)=?", (email.lower().strip(),)).fetchone()
        if row:
            # Keep email/name/unified key/kundli key fresh
            new_unified_key = (astroallapi_key or "").strip() or (row["unified_api_key"] or "")
            new_kundli_key = row["kundli_api_key"] or new_unified_key
            conn.execute(
                """
                UPDATE tenants
                SET sso_user_id=COALESCE(NULLIF(sso_user_id,''), ?),
                    email=COALESCE(NULLIF(?,''), email),
                    name=COALESCE(NULLIF(?,''), name),
                    unified_api_key=COALESCE(NULLIF(?,''), unified_api_key),
                    kundli_api_key=COALESCE(NULLIF(kundli_api_key,''), ?),
                    updated_at=?
                WHERE id=?
                """,
                (sso_user_id, email, name, new_unified_key, new_kundli_key, now_iso, row["id"]),
            )
            seed_default_astrologers_for_tenant(conn, row["id"])
            conn.commit()
            return dict(conn.execute("SELECT * FROM tenants WHERE id=?", (row["id"],)).fetchone())

        tenant_id = f"ten_{secrets.token_hex(8)}"
        pk, sk = generate_tenant_keys()
        clean_unified = (astroallapi_key or "").strip() or pk
        sandbox_row = conn.execute(
            "SELECT value FROM platform_settings WHERE key='default_tenant_sandbox_credits'"
        ).fetchone()
        sandbox_credits = int(sandbox_row["value"]) if sandbox_row else 500
        expires = (now + timedelta(days=365)).isoformat()

        conn.execute(
            """
            INSERT INTO tenants (
                id, sso_user_id, email, name, company_name, unified_api_key, public_key, secret_key,
                allowed_domains, kundli_provider, kundli_api_key, cumulative_credits,
                credits_expires_at, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, '*', 'astroallapi', ?, ?, ?, ?, ?)
            """,
            (
                tenant_id,
                sso_user_id,
                email.lower().strip(),
                name or (email.split("@")[0] if email else "Astro Partner"),
                company_name,
                clean_unified,
                pk,
                sk,
                clean_unified,
                sandbox_credits,
                expires,
                now_iso,
                now_iso,
            ),
        )
        conn.execute(
            """
            INSERT INTO platform_ledger (
                id, tenant_id, entry_type, action_key, credits_delta, balance_after,
                unit_rate_used, note, created_at
            ) VALUES (?, ?, 'credit', 'sandbox_grant', ?, ?, 0, 'Initial Partner Sandbox Credits', ?)
            """,
            (f"ldg_{secrets.token_hex(8)}", tenant_id, sandbox_credits, sandbox_credits, now_iso),
        )
        seed_default_astrologers_for_tenant(conn, tenant_id)
        conn.commit()
        return dict(conn.execute("SELECT * FROM tenants WHERE id=?", (tenant_id,)).fetchone())


init_db()
