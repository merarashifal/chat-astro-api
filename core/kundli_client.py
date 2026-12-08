import asyncio
import json
from datetime import datetime
from typing import Any, Dict, Optional

import httpx
from fastapi import HTTPException, status

from core.config import (
    ALLOWED_KUNDLI_PROVIDERS,
    ASTROALLAPI_BASE_URL,
    VEDICASTROAPI_BASE_URL,
    make_external_async_client,
)
from core.db import get_conn


def validate_kundli_provider(provider: str) -> str:
    clean = (provider or "").strip().lower()
    if clean not in ALLOWED_KUNDLI_PROVIDERS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "status": 400,
                "error": (
                    f"Unsupported Kundli provider '{provider}'. "
                    "Only 'astroallapi' (AstroAllAPI.com) and 'vedicastroapi' (VedicAstroAPI.com) "
                    "are supported. Direct JSON passthrough and arbitrary providers are disabled."
                ),
            },
        )
    return clean


def _normalize_planet_details(raw_planets: Dict[str, Any]) -> Dict[str, Any]:
    resp = raw_planets.get("response", raw_planets) if isinstance(raw_planets, dict) else {}
    planets: Dict[str, Dict[str, Any]] = {}
    asc_sign = ""
    moon_sign = resp.get("rasi", "")
    nakshatra = resp.get("nakshatra", "")
    current_dasa_str = resp.get("current_dasa", "")

    if isinstance(resp, dict):
        for k, v in resp.items():
            if not isinstance(v, dict) or not v.get("full_name"):
                continue
            fname = str(v["full_name"])
            entry = {
                "name": v.get("name", fname),
                "zodiac": v.get("zodiac", ""),
                "house": v.get("house"),
                "nakshatra": v.get("nakshatra", ""),
                "retrograde": bool(v.get("is_retro", v.get("retro", False))),
                "combust": bool(v.get("is_combust", False)),
            }
            if k == "0" or fname.lower() == "ascendant":
                asc_sign = v.get("zodiac", asc_sign)
            else:
                planets[fname] = entry
                if fname.lower() == "moon" and not moon_sign:
                    moon_sign = v.get("zodiac", "")
                if fname.lower() == "moon" and not nakshatra:
                    nakshatra = v.get("nakshatra", "")

    return {
        "ascendant": asc_sign,
        "moon_sign": moon_sign,
        "nakshatra": nakshatra,
        "planets": planets,
        "current_dasa_str": current_dasa_str,
    }


def _normalize_dasha(raw_dasha: Dict[str, Any], fallback_str: str = "") -> Dict[str, Any]:
    resp = raw_dasha.get("response", raw_dasha) if isinstance(raw_dasha, dict) else {}
    maha = (resp.get("mahadasha") or {}).get("key") or (resp.get("mahadasha") or {}).get("name") or ""
    antar = (resp.get("antardasha") or {}).get("key") or (resp.get("antardasha") or {}).get("name") or ""
    pratyantar = (resp.get("paryantardasha") or {}).get("key") or (resp.get("paryantardasha") or {}).get("name") or ""
    parts = [p for p in (maha, antar, pratyantar) if p]
    return {
        "mahadasha": maha,
        "antardasha": antar,
        "pratyantardasha": pratyantar,
        "dasha_string": " > ".join(parts) if parts else fallback_str,
    }


def _normalize_doshas(
    mangal: Dict[str, Any],
    kaalsarp: Dict[str, Any],
    pitra: Dict[str, Any],
    sadesati: Dict[str, Any],
) -> Dict[str, Any]:
    m_r = mangal.get("response", mangal) if isinstance(mangal, dict) else {}
    k_r = kaalsarp.get("response", kaalsarp) if isinstance(kaalsarp, dict) else {}
    p_r = pitra.get("response", pitra) if isinstance(pitra, dict) else {}
    s_r = sadesati.get("response", sadesati) if isinstance(sadesati, dict) else {}

    return {
        "mangal_dosh": bool(m_r.get("is_dosha_present") or m_r.get("has_dosha") or (m_r.get("score", 0) or 0) > 0),
        "mangal_score": m_r.get("score", 0),
        "kaalsarp_dosh": bool(k_r.get("is_dosha_present") or k_r.get("present")),
        "kaalsarp_type": k_r.get("dosha_type", k_r.get("name", "")),
        "pitra_dosh": bool(p_r.get("is_dosha_present")),
        "sade_sati": bool(s_r.get("is_undergoing_sade_sati") or s_r.get("is_sade_sati")),
        "sade_sati_phase": s_r.get("shani_phase", s_r.get("phase", "")),
    }


async def fetch_and_cache_kundli(
    tenant: Dict[str, Any],
    external_user_id: str,
    dob: str,
    tob: str,
    lat: float,
    lon: float,
    tz: float = 5.5,
    place: str = "",
    name: str = "",
    gender: str = "",
    lang: str = "en",
) -> Dict[str, Any]:
    """
    Fetch birth chart strictly from AstroAllAPI or VedicAstroAPI using tenant's configured key,
    normalize into compact Vedic profile, and cache once per (tenant_id, external_user_id).
    """
    provider = validate_kundli_provider(tenant.get("kundli_provider", "astroallapi"))
    api_key = (tenant.get("kundli_api_key") or "").strip()
    if not api_key and provider == "astroallapi":
        api_key = (tenant.get("unified_api_key") or "").strip()
    if not api_key:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "status": 400,
                "error": f"Tenant has not configured an API key for '{provider}'. Add it in chat.astroallapi.com Dashboard.",
            },
        )

    common_params = {
        "dob": dob,
        "tob": tob,
        "lat": lat,
        "lon": lon,
        "tz": tz,
        "lang": "hi" if lang == "hi" else "en",
    }

    if provider == "astroallapi":
        base = f"{ASTROALLAPI_BASE_URL}/api/v1"
        headers = {"x-api-key": api_key}
        endpoints = {
            "planets": f"{base}/horoscope/planet-details",
            "dasha": f"{base}/dashas/current-mahadasha",
            "mangal": f"{base}/dosha/mangal-dosh",
            "kaalsarp": f"{base}/dosha/kaalsarp-dosh",
            "pitra": f"{base}/dosha/pitra-dosh",
            "sadesati": f"{base}/extended-horoscope/current-sade-sati",
        }
        extra_params = {}
    else:
        base = VEDICASTROAPI_BASE_URL
        headers = {}
        endpoints = {
            "planets": f"{base}/horoscope/planet-details",
            "dasha": f"{base}/dashas/current-mahadasha",
            "mangal": f"{base}/dosha/mangal-dosh",
            "kaalsarp": f"{base}/dosha/kaalsarp-dosh",
            "pitra": f"{base}/dosha/pitra-dosh",
            "sadesati": f"{base}/extended-horoscope/current-sade-sati",
        }
        extra_params = {"api_key": api_key}

    async with make_external_async_client(timeout=15.0, use_proxy=(provider == "vedicastroapi")) as client:
        async def _get(url: str) -> Dict[str, Any]:
            r = await client.get(url, params={**common_params, **extra_params}, headers=headers)
            if r.status_code in (401, 402, 403):
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail={"status": 502, "error": f"Upstream {provider} rejected API key (HTTP {r.status_code})."},
                )
            if r.status_code >= 400:
                return {}
            try:
                return r.json()
            except Exception:
                return {}

        planets_res, dasha_res, mangal_res, kaalsarp_res, pitra_res, sadesati_res = await asyncio.gather(
            _get(endpoints["planets"]),
            _get(endpoints["dasha"]),
            _get(endpoints["mangal"]),
            _get(endpoints["kaalsarp"]),
            _get(endpoints["pitra"]),
            _get(endpoints["sadesati"]),
        )

    if not planets_res or not isinstance(planets_res, dict):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"status": 502, "error": f"Unable to compute birth chart from upstream provider '{provider}'."},
        )

    p_norm = _normalize_planet_details(planets_res)
    dasha_norm = _normalize_dasha(dasha_res, fallback_str=p_norm.get("current_dasa_str", ""))
    dosha_norm = _normalize_doshas(mangal_res, kaalsarp_res, pitra_res, sadesati_res)

    profile: Dict[str, Any] = {
        "provider": provider,
        "name": name.strip(),
        "gender": gender.strip(),
        "dob": dob,
        "tob": tob,
        "place": place,
        "lat": lat,
        "lon": lon,
        "tz": tz,
        "ascendant": p_norm["ascendant"],
        "moon_sign": p_norm["moon_sign"],
        "nakshatra": p_norm["nakshatra"],
        "current_dasha": dasha_norm,
        "planets": p_norm["planets"],
        "doshas": dosha_norm,
    }

    now_iso = datetime.now().isoformat()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO end_user_charts (
                tenant_id, external_user_id, dob, tob, lat, lon, tz, place, provider, profile_json, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(tenant_id, external_user_id) DO UPDATE SET
                dob=excluded.dob, tob=excluded.tob, lat=excluded.lat, lon=excluded.lon,
                tz=excluded.tz, place=excluded.place, provider=excluded.provider,
                profile_json=excluded.profile_json, updated_at=excluded.updated_at
            """,
            (
                tenant["id"],
                external_user_id,
                dob,
                tob,
                lat,
                lon,
                tz,
                place,
                provider,
                json.dumps(profile),
                now_iso,
            ),
        )
        conn.commit()
    return profile


def get_cached_kundli(tenant_id: str, external_user_id: str) -> Optional[Dict[str, Any]]:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT profile_json FROM end_user_charts WHERE tenant_id=? AND external_user_id=?",
            (tenant_id, external_user_id),
        ).fetchone()
    if not row:
        return None
    try:
        return json.loads(row["profile_json"])
    except Exception:
        return None
