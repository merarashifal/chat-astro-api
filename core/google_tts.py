import base64
import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

from core.config import (
    GOOGLE_TTS_SERVICE_ACCOUNT_JSON,
    GOOGLE_TTS_SERVICE_ACCOUNT_PATH,
    PRIVATE_DIR,
    SAMPLES_DIR,
    make_external_async_client,
)
from core.db import get_conn

_TOKEN_CACHE: Dict[str, Any] = {"token": None, "expires_at": 0.0}

SAMPLE_TEXTS = {
    "hi-IN": "नमस्ते, मैं आपकी वैदिक ज्योतिष सलाहकार हूँ। ग्रहों और दशा के अनुसार आपके जीवन का यह चरण सकारात्मक परिवर्तन लेकर आ रहा है।",
    "en-IN": "Namaste, I am your Vedic astrology advisor. According to your planetary Dasha, this phase brings clarity and auspicious growth.",
}


def get_service_account() -> Optional[Dict[str, Any]]:
    raw = ""
    if GOOGLE_TTS_SERVICE_ACCOUNT_JSON:
        raw = GOOGLE_TTS_SERVICE_ACCOUNT_JSON
    else:
        for candidate in (Path(GOOGLE_TTS_SERVICE_ACCOUNT_PATH), PRIVATE_DIR / "gcloud-tts-sa.json"):
            if candidate.exists():
                raw = candidate.read_text(encoding="utf-8").strip()
                break
    if not raw:
        return None
    try:
        data = json.loads(raw)
        if data.get("client_email") and data.get("private_key"):
            return data
    except Exception:
        return None
    return None


def save_service_account_json(json_str: str) -> Tuple[bool, str]:
    try:
        data = json.loads(json_str.strip())
    except Exception:
        return False, "Invalid JSON payload."
    if not isinstance(data, dict) or not data.get("client_email") or not data.get("private_key"):
        return False, "Service Account JSON must contain 'client_email' and 'private_key'."
    target = PRIVATE_DIR / "gcloud-tts-sa.json"
    target.write_text(json.dumps(data, indent=2), encoding="utf-8")
    _TOKEN_CACHE["token"] = None
    _TOKEN_CACHE["expires_at"] = 0.0
    return True, f"Saved Service Account for {data['client_email']}"


def is_tts_configured() -> bool:
    return get_service_account() is not None


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


async def get_access_token() -> str:
    now = time.time()
    if _TOKEN_CACHE["token"] and now < float(_TOKEN_CACHE["expires_at"]):
        return str(_TOKEN_CACHE["token"])

    sa = get_service_account()
    if not sa:
        raise RuntimeError("Google Cloud TTS Service Account credentials are not configured.")

    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}).encode("utf-8"))
    iat = int(now)
    claims = _b64url(
        json.dumps(
            {
                "iss": sa["client_email"],
                "scope": "https://www.googleapis.com/auth/cloud-platform",
                "aud": "https://oauth2.googleapis.com/token",
                "iat": iat,
                "exp": iat + 3600,
            }
        ).encode("utf-8")
    )
    signing_input = f"{header}.{claims}".encode("ascii")

    private_key = serialization.load_pem_private_key(
        sa["private_key"].encode("utf-8"), password=None
    )
    signature = private_key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    jwt_assertion = f"{header}.{claims}.{_b64url(signature)}"

    async with make_external_async_client(timeout=15.0) as client:
        res = await client.post(
            "https://oauth2.googleapis.com/token",
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": jwt_assertion,
            },
        )
        if res.status_code != 200:
            raise RuntimeError(f"Google OAuth error HTTP {res.status_code}: {res.text[:250]}")
        token_data = res.json()
        access_token = token_data.get("access_token")
        if not access_token:
            raise RuntimeError("Missing access_token in Google OAuth response.")
        ttl = max(300, int(token_data.get("expires_in", 3600)) - 300)
        _TOKEN_CACHE["token"] = access_token
        _TOKEN_CACHE["expires_at"] = now + ttl
        return access_token


def detect_voice_tier(voice_name: str) -> str:
    if "-Chirp3-HD-" in voice_name:
        return "Chirp 3: HD"
    if "-Chirp-HD-" in voice_name:
        return "Chirp-HD"
    if "-Neural2-" in voice_name:
        return "Neural2"
    if "-Wavenet-" in voice_name:
        return "WaveNet"
    if "-Standard-" in voice_name:
        return "Standard"
    return "Other"


def get_baseline_voices() -> Dict[str, Dict[str, str]]:
    chirp3_female = [
        "Achernar", "Aoede", "Autonoe", "Callirrhoe", "Despina", "Erinome",
        "Gacrux", "Kore", "Laomedeia", "Leda", "Pulcherrima", "Sulafat",
        "Vindemiatrix", "Zephyr",
    ]
    chirp3_male = [
        "Achird", "Algenib", "Algieba", "Alnilam", "Charon", "Enceladus",
        "Fenrir", "Iapetus", "Orus", "Puck", "Rasalgethi", "Sadachbia",
        "Sadaltager", "Schedar", "Umbriel", "Zubenelgenubi",
    ]
    voices: Dict[str, Dict[str, str]] = {}
    for locale in ("hi-IN", "en-IN"):
        for p in chirp3_female:
            n = f"{locale}-Chirp3-HD-{p}"
            voices[n] = {"name": n, "locale": locale, "gender": "FEMALE", "tier": "Chirp 3: HD"}
        for p in chirp3_male:
            n = f"{locale}-Chirp3-HD-{p}"
            voices[n] = {"name": n, "locale": locale, "gender": "MALE", "tier": "Chirp 3: HD"}
        for suf, gen in (("A", "FEMALE"), ("B", "MALE"), ("C", "MALE"), ("D", "FEMALE")):
            n = f"{locale}-Neural2-{suf}"
            voices[n] = {"name": n, "locale": locale, "gender": gen, "tier": "Neural2"}
        for suf, gen in (("A", "FEMALE"), ("B", "MALE"), ("C", "MALE"), ("D", "FEMALE"), ("E", "FEMALE"), ("F", "MALE")):
            wn = f"{locale}-Wavenet-{suf}"
            voices[wn] = {"name": wn, "locale": locale, "gender": gen, "tier": "WaveNet"}
            st = f"{locale}-Standard-{suf}"
            voices[st] = {"name": st, "locale": locale, "gender": gen, "tier": "Standard"}
    return voices


def get_voices_catalog(locale: Optional[str] = None) -> List[Dict[str, str]]:
    with get_conn() as conn:
        sql = "SELECT name, locale, gender, tier FROM google_voices_catalog WHERE active=1"
        params: Tuple[Any, ...] = ()
        if locale:
            sql += " AND locale=?"
            params = (locale,)
        sql += " ORDER BY CASE tier WHEN 'Chirp 3: HD' THEN 1 WHEN 'Neural2' THEN 2 WHEN 'WaveNet' THEN 3 ELSE 4 END, gender ASC, name ASC"
        rows = conn.execute(sql, params).fetchall()
    if rows:
        return [dict(r) for r in rows]

    baseline = list(get_baseline_voices().values())
    if locale:
        baseline = [v for v in baseline if v["locale"] == locale]
    return baseline


def _pick_replacement(old_voice: str, live_map: Dict[str, Dict[str, str]]) -> str:
    locale = "en-IN" if old_voice.startswith("en-IN") else "hi-IN"
    tier = detect_voice_tier(old_voice)
    for cand in live_map.values():
        if cand["locale"] == locale and cand["tier"] == tier:
            return cand["name"]
    for cand in live_map.values():
        if cand["locale"] == locale:
            return cand["name"]
    return old_voice


async def sync_voices_catalog() -> Dict[str, Any]:
    token = await get_access_token()
    live_map: Dict[str, Dict[str, str]] = {}
    async with make_external_async_client(timeout=20.0) as client:
        for locale in ("hi-IN", "en-IN"):
            res = await client.get(
                "https://texttospeech.googleapis.com/v1/voices",
                params={"languageCode": locale},
                headers={"Authorization": f"Bearer {token}"},
            )
            if res.status_code != 200:
                raise RuntimeError(f"Google TTS voices HTTP {res.status_code}: {res.text[:250]}")
            for v in res.json().get("voices", []):
                name = v.get("name", "")
                if name:
                    live_map[name] = {
                        "name": name,
                        "locale": locale,
                        "gender": v.get("ssmlGender", "NEUTRAL"),
                        "tier": detect_voice_tier(name),
                    }

    now = datetime.now().isoformat()
    added: List[str] = []
    removed: List[str] = []
    migrations: List[Dict[str, str]] = []

    with get_conn() as conn:
        prev_rows = conn.execute("SELECT name FROM google_voices_catalog WHERE active=1").fetchall()
        prev_names = {r["name"] for r in prev_rows}
        live_names = set(live_map.keys())
        added = sorted(live_names - prev_names) if prev_names else []
        removed = sorted(prev_names - live_names) if prev_names else []

        conn.execute("UPDATE google_voices_catalog SET active=0")
        for v in live_map.values():
            conn.execute(
                """
                INSERT INTO google_voices_catalog (name, locale, gender, tier, active, updated_at)
                VALUES (?, ?, ?, ?, 1, ?)
                ON CONFLICT(name) DO UPDATE SET locale=excluded.locale, gender=excluded.gender, tier=excluded.tier, active=1, updated_at=excluded.updated_at
                """,
                (v["name"], v["locale"], v["gender"], v["tier"], now),
            )

        # Auto-migrate deprecated astrologer voices
        astros = conn.execute("SELECT id, tenant_id, slug, voice_hi, voice_en FROM astrologers").fetchall()
        for a in astros:
            updates: Dict[str, str] = {}
            if a["voice_hi"] and a["voice_hi"] not in live_map:
                repl = _pick_replacement(a["voice_hi"], live_map)
                updates["voice_hi"] = repl
                migrations.append({"tenant_id": a["tenant_id"], "slug": a["slug"], "field": "voice_hi", "from": a["voice_hi"], "to": repl})
            if a["voice_en"] and a["voice_en"] not in live_map:
                repl = _pick_replacement(a["voice_en"], live_map)
                updates["voice_en"] = repl
                migrations.append({"tenant_id": a["tenant_id"], "slug": a["slug"], "field": "voice_en", "from": a["voice_en"], "to": repl})
            if updates:
                sets = ", ".join(f"{k}=?" for k in updates.keys())
                conn.execute(f"UPDATE astrologers SET {sets} WHERE id=?", (*updates.values(), a["id"]))

        audit = {
            "last_synced_at": now,
            "count": len(live_map),
            "added": added,
            "removed": removed,
            "migrations": migrations,
        }
        conn.execute(
            """
            INSERT INTO platform_settings (key, value, updated_at) VALUES ('tts_voice_audit', ?, ?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
            """,
            (json.dumps(audit), now),
        )
        conn.commit()
    return {"success": True, **audit}


def get_voice_audit() -> Dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute("SELECT value FROM platform_settings WHERE key='tts_voice_audit'").fetchone()
    if row:
        try:
            return json.loads(row["value"])
        except Exception:
            pass
    return {"last_synced_at": None, "count": len(get_voices_catalog()), "added": [], "removed": [], "migrations": []}


async def synthesize_mp3(
    text: str,
    voice_name: str = "hi-IN-Chirp3-HD-Achernar",
    speaking_rate: float = 1.0,
) -> bytes:
    clean = re.sub(r"[*_#`\[\]]", "", str(text or "")).strip()
    if not clean:
        raise ValueError("Empty text passed for TTS synthesis.")

    locale = "en-IN" if voice_name.startswith("en-IN") else "hi-IN"
    if len(voice_name) >= 5 and voice_name[2] == "-":
        locale = voice_name[:5]

    rate = max(0.75, min(1.25, float(speaking_rate)))
    token = await get_access_token()

    payload = {
        "input": {"text": clean},
        "voice": {"languageCode": locale, "name": voice_name},
        "audioConfig": {"audioEncoding": "MP3", "speakingRate": rate},
    }
    async with make_external_async_client(timeout=20.0) as client:
        res = await client.post(
            "https://texttospeech.googleapis.com/v1/text:synthesize",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json=payload,
        )
        if res.status_code != 200:
            raise RuntimeError(f"Google TTS synthesize HTTP {res.status_code}: {res.text[:250]}")
        audio_b64 = res.json().get("audioContent", "")
        if not audio_b64:
            raise RuntimeError("Google TTS returned empty audioContent.")
        return base64.b64decode(audio_b64)


async def get_or_create_sample_mp3(voice_name: str, speaking_rate: float = 1.0) -> Path:
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", voice_name)
    rate_tag = f"{max(0.75, min(1.25, float(speaking_rate))):.2f}".replace(".", "_")
    sample_path = SAMPLES_DIR / f"{safe_name}__{rate_tag}.mp3"
    if sample_path.exists() and sample_path.stat().st_size > 1000:
        return sample_path

    locale = "en-IN" if voice_name.startswith("en-IN") else "hi-IN"
    sample_text = SAMPLE_TEXTS.get(locale, SAMPLE_TEXTS["en-IN"])
    mp3_bytes = await synthesize_mp3(sample_text, voice_name=voice_name, speaking_rate=speaking_rate)
    sample_path.write_bytes(mp3_bytes)
    return sample_path
