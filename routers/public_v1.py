import json
import re
import secrets
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional, Tuple

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from core.billing import (
    adjust_enduser_wallet,
    check_tenant_balance_sufficient,
    deduct_enduser_credits,
    deduct_platform_credits,
    get_or_create_enduser_wallet,
)
from core.config import APP_BASE_URL, MEDIA_DIR
from core.db import get_conn
from core.gemini_engine import (
    generate_chat_reply,
    process_voice_consultation,
    resolve_response_language,
    stream_chat_reply,
)
from core.google_tts import get_or_create_sample_mp3, is_tts_configured, synthesize_mp3
from core.guardrails import check_guardrail, strip_markdown_for_speech
from core.kundli_client import fetch_and_cache_kundli, get_cached_kundli
from core.linker import apply_tenant_links, match_tenant_cta_cards
from core.sso import resolve_api_tenant

router = APIRouter(prefix="/v1", tags=["Public SDK & Mobile REST API"])


def _auth_tenant(
    request: Request,
    x_api_key: Optional[str] = Header(None, alias="x-api-key"),
    authorization: Optional[str] = Header(None, alias="Authorization"),
    api_key: Optional[str] = Query(None, alias="api_key"),
) -> Dict[str, Any]:
    return resolve_api_tenant(
        request,
        x_api_key=x_api_key,
        authorization=authorization,
        query_key=api_key,
    )


def _get_tenant_astrologer(tenant_id: str, slug: Optional[str] = None) -> Dict[str, Any]:
    with get_conn() as conn:
        if slug:
            row = conn.execute(
                "SELECT * FROM astrologers WHERE tenant_id=? AND slug=? AND active=1",
                (tenant_id, slug.strip()),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM astrologers WHERE tenant_id=? AND active=1 ORDER BY sort_order ASC, id ASC LIMIT 1",
                (tenant_id,),
            ).fetchone()
    if not row:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"status": 404, "error": f"Active astrologer '{slug or 'default'}' not found for this tenant."},
        )
    return dict(row)


def _serialize_astrologer(row: Dict[str, Any], base_url: str) -> Dict[str, Any]:
    try:
        testimonials = json.loads(row.get("testimonials_json") or "[]")
    except Exception:
        testimonials = []
    return {
        "slug": row["slug"],
        "name": row["name"],
        "title": row["title"],
        "bio": row.get("bio", ""),
        "specialty_tags": [t.strip() for t in (row.get("specialty_tags") or "").split(",") if t.strip()],
        "icon_url": row.get("icon_url") or "✨",
        "voice_hi": row.get("voice_hi"),
        "voice_en": row.get("voice_en"),
        "speaking_rate": row.get("speaking_rate", 1.0),
        "pricing": {
            "text_chat_credits": int(row["enduser_chat_cost"]),
            "voice_chat_credits": int(row["enduser_voice_cost"]),
            "tts_read_credits": int(row["enduser_tts_cost"]),
            "deep_dive_credits": int(row["enduser_elaborate_cost"]),
            "allow_free_quota": bool(row["allow_free_quota"]),
        },
        "stats": {
            "total_users": int(row["base_users"]) + int(row["live_users"]),
            "total_chats": int(row["base_chats"]) + int(row["live_chats"]),
            "star_rating": float(row["star_rating"]),
            "reviews_count": int(row["reviews_count"]),
        },
        "testimonials": testimonials,
        "is_prime": bool(row.get("is_prime")),
        "sample_audio_hi_url": f"{base_url}/v1/astrologer-sample/{row['slug']}?locale=hi-IN",
        "sample_audio_en_url": f"{base_url}/v1/astrologer-sample/{row['slug']}?locale=en-IN",
    }


def _get_or_create_session(
    tenant_id: str, external_user_id: str, astrologer_slug: str, lang: str = "en"
) -> Tuple[str, bool]:
    now = datetime.now().isoformat()
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id FROM chat_sessions WHERE tenant_id=? AND external_user_id=? AND astrologer_slug=?",
            (tenant_id, external_user_id, astrologer_slug),
        ).fetchone()
        if row:
            return row["id"], False
        sid = f"sess_{secrets.token_hex(8)}"
        conn.execute(
            """
            INSERT INTO chat_sessions (id, tenant_id, external_user_id, astrologer_slug, lang, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (sid, tenant_id, external_user_id, astrologer_slug, lang, now, now),
        )
        conn.execute(
            "UPDATE astrologers SET live_users = live_users + 1 WHERE tenant_id=? AND slug=?",
            (tenant_id, astrologer_slug),
        )
        conn.commit()
        return sid, True


def _load_history(session_id: str, limit: int = 20) -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, role, content, meta_json, created_at FROM chat_messages WHERE session_id=? ORDER BY id DESC LIMIT ?",
            (session_id, limit),
        ).fetchall()
    items = []
    for r in reversed(rows):
        try:
            meta = json.loads(r["meta_json"] or "{}")
        except Exception:
            meta = {}
        items.append(
            {
                "id": r["id"],
                "role": r["role"],
                "content": r["content"],
                "meta": meta,
                "created_at": r["created_at"],
            }
        )
    return items


def _save_turn_messages(
    session_id: str,
    tenant_id: str,
    astrologer_slug: str,
    user_text: str,
    assistant_text: str,
    meta: Dict[str, Any],
) -> int:
    now = datetime.now().isoformat()
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO chat_messages (session_id, role, content, meta_json, created_at) VALUES (?, 'user', ?, '{}', ?)",
            (session_id, user_text, now),
        )
        cur = conn.execute(
            "INSERT INTO chat_messages (session_id, role, content, meta_json, created_at) VALUES (?, 'assistant', ?, ?, ?)",
            (session_id, assistant_text, json.dumps(meta), now),
        )
        conn.execute(
            "UPDATE chat_sessions SET updated_at=? WHERE id=?",
            (now, session_id),
        )
        conn.execute(
            "UPDATE astrologers SET live_chats = live_chats + 1 WHERE tenant_id=? AND slug=?",
            (tenant_id, astrologer_slug),
        )
        conn.commit()
        return int(cur.lastrowid)


# ─── Pydantic Schemas (Strict: no json_passthrough allowed) ──────────────────

class KundliComputeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    external_user_id: str = Field(..., min_length=1, max_length=128)
    dob: str = Field(..., description="DD/MM/YYYY or YYYY-MM-DD")
    tob: str = Field("12:00", description="HH:MM 24h")
    lat: float = Field(28.6139)
    lon: float = Field(77.2090)
    tz: float = Field(5.5)
    place: str = Field("")
    name: str = Field("")
    gender: str = Field("")
    lang: Literal["en", "hi"] = "en"


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    external_user_id: str = Field(..., min_length=1, max_length=128)
    astrologer_slug: Optional[str] = None
    message: str = Field(..., min_length=1, max_length=2500)
    lang: Literal["en", "hi", "hinglish"] = "en"
    bill_enduser: bool = True


class ElaborateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    external_user_id: str = Field(..., min_length=1, max_length=128)
    astrologer_slug: Optional[str] = None
    topic_message: str = Field(..., min_length=1, max_length=2500)
    lang: Literal["en", "hi", "hinglish"] = "en"
    bill_enduser: bool = True


class TtsReadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    external_user_id: str = Field(..., min_length=1, max_length=128)
    astrologer_slug: Optional[str] = None
    message_id: Optional[int] = None
    text: Optional[str] = Field(None, max_length=2500)
    lang: Literal["en", "hi"] = "en"
    bill_enduser: bool = True


class ResetChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    external_user_id: str = Field(..., min_length=1, max_length=128)
    astrologer_slug: str = Field(..., min_length=1)


class EnduserTopupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    external_user_id: str = Field(..., min_length=1, max_length=128)
    credits: int = Field(..., gt=0, le=100000)


class EnduserEraseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    external_user_id: str = Field(..., min_length=1, max_length=128)


def _should_bill_enduser(tenant: Dict[str, Any], flag: bool) -> bool:
    """Only enforce end-user wallet credits when the tenant explicitly enables built-in seeker quota mode."""
    return bool(tenant.get("enforce_enduser_credits")) and bool(flag)


# ─── Public / Mobile / SDK Routes ─────────────────────────────────────────────

@router.get("/astrologers")
def list_public_astrologers(
    request: Request,
    tenant: Dict[str, Any] = Depends(_auth_tenant),
):
    base_url = str(request.base_url).rstrip("/") or APP_BASE_URL
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM astrologers WHERE tenant_id=? AND active=1 ORDER BY sort_order ASC, id ASC",
            (tenant["id"],),
        ).fetchall()
    return {
        "status": 200,
        "response": {
            "brand_name": tenant.get("brand_name") or "Astrology Consultation",
            "theme_color": tenant.get("theme_color") or "#6d28d9",
            "enforce_enduser_credits": bool(tenant.get("enforce_enduser_credits")),
            "astrologers": [_serialize_astrologer(dict(r), base_url) for r in rows],
        },
    }


@router.get("/astrologer-sample/{slug}")
async def play_astrologer_sample(
    slug: str,
    locale: Literal["hi-IN", "en-IN"] = "en-IN",
    tenant: Dict[str, Any] = Depends(_auth_tenant),
):
    astro = _get_tenant_astrologer(tenant["id"], slug)
    voice = astro["voice_hi"] if locale == "hi-IN" else astro["voice_en"]
    if not is_tts_configured():
        raise HTTPException(
            status_code=503,
            detail={"status": 503, "error": "Google Cloud TTS credentials are not configured on platform yet."},
        )
    sample_path = await get_or_create_sample_mp3(voice, speaking_rate=float(astro.get("speaking_rate") or 1.0))
    return FileResponse(str(sample_path), media_type="audio/mpeg", filename=sample_path.name)


@router.get("/init")
def init_consultation_session(
    request: Request,
    external_user_id: str = Query(..., min_length=1, max_length=128),
    astrologer_slug: Optional[str] = Query(None),
    lang: str = Query("en"),
    tenant: Dict[str, Any] = Depends(_auth_tenant),
):
    base_url = str(request.base_url).rstrip("/") or APP_BASE_URL
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM astrologers WHERE tenant_id=? AND active=1 ORDER BY sort_order ASC, id ASC",
            (tenant["id"],),
        ).fetchall()
    astros = [_serialize_astrologer(dict(r), base_url) for r in rows]

    selected_row = _get_tenant_astrologer(tenant["id"], astrologer_slug) if astros else None
    history: List[Dict[str, Any]] = []
    if selected_row:
        sid, _ = _get_or_create_session(tenant["id"], external_user_id, selected_row["slug"], lang=lang)
        history = _load_history(sid, limit=30)

    kundli = get_cached_kundli(tenant["id"], external_user_id)
    allow_free = bool(selected_row["allow_free_quota"]) if selected_row else True
    enduser_bal = get_or_create_enduser_wallet(tenant["id"], external_user_id, allow_free_quota=allow_free)

    return {
        "status": 200,
        "response": {
            "brand_name": tenant.get("brand_name") or "Astrology Consultation",
            "theme_color": tenant.get("theme_color") or "#6d28d9",
            "kundli_provider": tenant.get("kundli_provider", "astroallapi"),
            "kundli": kundli,
            "astrologers": astros,
            "selected_astrologer": _serialize_astrologer(selected_row, base_url) if selected_row else None,
            "history": history,
            "enduser_credits": enduser_bal,
            "enforce_enduser_credits": bool(tenant.get("enforce_enduser_credits")),
            "no_in_chat_switcher": True,
        },
    }


@router.post("/kundli")
async def compute_and_save_kundli(
    body: KundliComputeRequest,
    tenant: Dict[str, Any] = Depends(_auth_tenant),
):
    """
    Compute & cache birth chart strictly via tenant's AstroAllAPI.com or VedicAstroAPI.com key.
    Shared across all astrologers belonging to this tenant for `external_user_id`.
    """
    check_tenant_balance_sufficient(tenant["id"], "chart_fetch")
    profile = await fetch_and_cache_kundli(
        tenant=tenant,
        external_user_id=body.external_user_id,
        dob=body.dob,
        tob=body.tob,
        lat=body.lat,
        lon=body.lon,
        tz=body.tz,
        place=body.place,
        name=body.name,
        gender=body.gender,
        lang=body.lang,
    )
    billing = deduct_platform_credits(
        tenant["id"],
        "chart_fetch",
        external_user_id=body.external_user_id,
        note=f"Initial Kundli sync via {profile['provider']}",
    )
    return {
        "status": 200,
        "response": {
            "kundli": profile,
            "platform_deducted": billing["deducted"],
            "tenant_cumulative_credits": billing["balance_after"],
        },
    }


@router.post("/chat")
async def chat_turn(
    body: ChatRequest,
    tenant: Dict[str, Any] = Depends(_auth_tenant),
):
    astro = _get_tenant_astrologer(tenant["id"], body.astrologer_slug)
    check_tenant_balance_sufficient(tenant["id"], "text_chat")

    bill_eu = _should_bill_enduser(tenant, body.bill_enduser)
    enduser_bal = get_or_create_enduser_wallet(
        tenant["id"], body.external_user_id, allow_free_quota=bool(astro["allow_free_quota"])
    )
    if bill_eu and int(astro["enduser_chat_cost"]) > 0:
        if enduser_bal < int(astro["enduser_chat_cost"]):
            raise HTTPException(
                status_code=status.HTTP_402_PAYMENT_REQUIRED,
                detail={
                    "status": 402,
                    "code": "ENDUSER_INSUFFICIENT_CREDITS",
                    "error": f"Seeker needs {astro['enduser_chat_cost']} credits for text consultation ({enduser_bal} remaining).",
                    "enduser_credits": enduser_bal,
                },
            )

    sid, _ = _get_or_create_session(tenant["id"], body.external_user_id, astro["slug"], lang=body.lang)
    history = _load_history(sid, limit=12)
    kundli = get_cached_kundli(tenant["id"], body.external_user_id)
    resolved_lang = resolve_response_language(body.message, body.lang)

    guard = check_guardrail(body.message, resolved_lang)
    if guard:
        raw_reply = guard["reply"]
        quick_chips: List[str] = []
    else:
        ai = await generate_chat_reply(
            tenant=tenant,
            astrologer=astro,
            kundli=kundli,
            history=history,
            user_message=body.message,
            lang=resolved_lang,
            mode="standard",
        )
        raw_reply = ai["reply"]
        quick_chips = ai["quick_chips"]
        resolved_lang = ai["lang"]

    linked_reply = apply_tenant_links(tenant["id"], raw_reply, max_links=3)
    cta_cards = match_tenant_cta_cards(tenant["id"], body.message, linked_reply)

    billing = deduct_platform_credits(
        tenant["id"],
        "text_chat",
        astrologer_slug=astro["slug"],
        external_user_id=body.external_user_id,
    )
    if bill_eu:
        enduser_bal = deduct_enduser_credits(
            tenant["id"],
            body.external_user_id,
            int(astro["enduser_chat_cost"]),
            allow_free_quota=bool(astro["allow_free_quota"]),
        )

    msg_meta = {"quick_chips": quick_chips, "cta_cards": cta_cards, "lang": resolved_lang}
    msg_id = _save_turn_messages(sid, tenant["id"], astro["slug"], body.message, linked_reply, msg_meta)

    return {
        "status": 200,
        "response": {
            "session_id": sid,
            "message_id": msg_id,
            "astrologer_slug": astro["slug"],
            "reply": linked_reply,
            "lang": resolved_lang,
            "quick_chips": quick_chips,
            "cta_cards": cta_cards,
            "tts_read_cost_enduser": int(astro["enduser_tts_cost"]),
            "deep_dive_cost_enduser": int(astro["enduser_elaborate_cost"]),
            "enduser_credits": enduser_bal,
            "platform_deducted": billing["deducted"],
            "tenant_cumulative_credits": billing["balance_after"],
        },
    }


@router.post("/chat/stream")
async def chat_turn_stream(
    body: ChatRequest,
    tenant: Dict[str, Any] = Depends(_auth_tenant),
):
    astro = _get_tenant_astrologer(tenant["id"], body.astrologer_slug)
    check_tenant_balance_sufficient(tenant["id"], "text_chat")

    bill_eu = _should_bill_enduser(tenant, body.bill_enduser)
    enduser_bal = get_or_create_enduser_wallet(
        tenant["id"], body.external_user_id, allow_free_quota=bool(astro["allow_free_quota"])
    )
    if bill_eu and enduser_bal < int(astro["enduser_chat_cost"]):
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail={"status": 402, "code": "ENDUSER_INSUFFICIENT_CREDITS", "error": "Insufficient seeker credits."},
        )

    sid, _ = _get_or_create_session(tenant["id"], body.external_user_id, astro["slug"], lang=body.lang)
    history = _load_history(sid, limit=12)
    kundli = get_cached_kundli(tenant["id"], body.external_user_id)
    resolved_lang = resolve_response_language(body.message, body.lang)

    async def event_generator():
        try:
            yield f"event: meta\ndata: {json.dumps({'astrologer_slug': astro['slug'], 'session_id': sid})}\n\n"
            guard = check_guardrail(body.message, resolved_lang)
            if guard:
                raw_reply = guard["reply"]
                quick_chips: List[str] = []
                final_lang = resolved_lang
                yield f"event: delta\ndata: {json.dumps({'text': raw_reply})}\n\n"
            else:
                raw_reply = ""
                quick_chips = []
                final_lang = resolved_lang
                async for ev_type, payload in stream_chat_reply(
                    tenant, astro, kundli, history, body.message, lang=resolved_lang
                ):
                    if ev_type == "delta":
                        yield f"event: delta\ndata: {json.dumps({'text': payload})}\n\n"
                    elif ev_type == "final":
                        raw_reply = payload["reply"]
                        quick_chips = payload["quick_chips"]
                        final_lang = payload["lang"]

            linked_reply = apply_tenant_links(tenant["id"], raw_reply, max_links=3)
            cta_cards = match_tenant_cta_cards(tenant["id"], body.message, linked_reply)

            billing = deduct_platform_credits(
                tenant["id"],
                "text_chat",
                astrologer_slug=astro["slug"],
                external_user_id=body.external_user_id,
            )
            new_eu_bal = (
                deduct_enduser_credits(
                    tenant["id"],
                    body.external_user_id,
                    int(astro["enduser_chat_cost"]),
                    allow_free_quota=bool(astro["allow_free_quota"]),
                )
                if bill_eu
                else enduser_bal
            )
            msg_meta = {"quick_chips": quick_chips, "cta_cards": cta_cards, "lang": final_lang}
            msg_id = _save_turn_messages(sid, tenant["id"], astro["slug"], body.message, linked_reply, msg_meta)

            done_payload = {
                "message_id": msg_id,
                "reply": linked_reply,
                "lang": final_lang,
                "quick_chips": quick_chips,
                "cta_cards": cta_cards,
                "tts_read_cost_enduser": int(astro["enduser_tts_cost"]),
                "deep_dive_cost_enduser": int(astro["enduser_elaborate_cost"]),
                "enduser_credits": new_eu_bal,
                "platform_deducted": billing["deducted"],
                "tenant_cumulative_credits": billing["balance_after"],
            }
            yield f"event: done\ndata: {json.dumps(done_payload)}\n\n"
        except Exception as exc:
            yield f"event: error\ndata: {json.dumps({'error': str(exc)})}\n\n"

    return StreamingResponse(event_generator(), media_type="text/event-stream")


@router.post("/elaborate")
async def elaborate_deep_dive(
    body: ElaborateRequest,
    tenant: Dict[str, Any] = Depends(_auth_tenant),
):
    astro = _get_tenant_astrologer(tenant["id"], body.astrologer_slug)
    check_tenant_balance_sufficient(tenant["id"], "deep_dive")

    bill_eu = _should_bill_enduser(tenant, body.bill_enduser)
    enduser_bal = get_or_create_enduser_wallet(
        tenant["id"], body.external_user_id, allow_free_quota=bool(astro["allow_free_quota"])
    )
    if bill_eu and enduser_bal < int(astro["enduser_elaborate_cost"]):
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail={
                "status": 402,
                "code": "ENDUSER_INSUFFICIENT_CREDITS",
                "error": f"Deep Dive requires {astro['enduser_elaborate_cost']} credits ({enduser_bal} remaining).",
            },
        )

    sid, _ = _get_or_create_session(tenant["id"], body.external_user_id, astro["slug"], lang=body.lang)
    history = _load_history(sid, limit=12)
    kundli = get_cached_kundli(tenant["id"], body.external_user_id)
    ai = await generate_chat_reply(
        tenant=tenant,
        astrologer=astro,
        kundli=kundli,
        history=history,
        user_message=f"Please provide a detailed deep-dive planetary & timing analysis on: {body.topic_message}",
        lang=body.lang,
        mode="deep_dive",
    )
    linked_reply = apply_tenant_links(tenant["id"], ai["reply"], max_links=3)
    cta_cards = match_tenant_cta_cards(tenant["id"], body.topic_message, linked_reply)

    billing = deduct_platform_credits(
        tenant["id"],
        "deep_dive",
        astrologer_slug=astro["slug"],
        external_user_id=body.external_user_id,
    )
    if bill_eu:
        enduser_bal = deduct_enduser_credits(
            tenant["id"],
            body.external_user_id,
            int(astro["enduser_elaborate_cost"]),
            allow_free_quota=bool(astro["allow_free_quota"]),
        )

    msg_id = _save_turn_messages(
        sid,
        tenant["id"],
        astro["slug"],
        f"[Deep Dive] {body.topic_message}",
        linked_reply,
        {"quick_chips": [], "cta_cards": cta_cards, "lang": ai["lang"], "mode": "deep_dive"},
    )
    return {
        "status": 200,
        "response": {
            "message_id": msg_id,
            "reply": linked_reply,
            "lang": ai["lang"],
            "cta_cards": cta_cards,
            "enduser_credits": enduser_bal,
            "platform_deducted": billing["deducted"],
            "tenant_cumulative_credits": billing["balance_after"],
        },
    }


@router.post("/voice")
async def voice_consultation(
    request: Request,
    audio: UploadFile = File(...),
    external_user_id: str = Form(...),
    astrologer_slug: Optional[str] = Form(None),
    lang: str = Form("en"),
    bill_enduser: bool = Form(True),
    tenant: Dict[str, Any] = Depends(_auth_tenant),
):
    astro = _get_tenant_astrologer(tenant["id"], astrologer_slug)
    check_tenant_balance_sufficient(tenant["id"], "voice_chat")

    bill_eu = _should_bill_enduser(tenant, bill_enduser)
    enduser_bal = get_or_create_enduser_wallet(
        tenant["id"], external_user_id, allow_free_quota=bool(astro["allow_free_quota"])
    )
    if bill_eu and enduser_bal < int(astro["enduser_voice_cost"]):
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail={
                "status": 402,
                "code": "ENDUSER_INSUFFICIENT_CREDITS",
                "error": f"Voice consultation requires {astro['enduser_voice_cost']} credits.",
            },
        )

    audio_bytes = await audio.read()
    if not audio_bytes or len(audio_bytes) > 12 * 1024 * 1024:
        raise HTTPException(status_code=400, detail={"status": 400, "error": "Invalid or oversized audio file."})

    sid, _ = _get_or_create_session(tenant["id"], external_user_id, astro["slug"], lang=lang)
    kundli = get_cached_kundli(tenant["id"], external_user_id)
    result = await process_voice_consultation(
        tenant=tenant,
        astrologer=astro,
        kundli=kundli,
        audio_bytes=audio_bytes,
        mime_type=audio.content_type or "audio/webm",
        lang=lang,
    )

    billing = deduct_platform_credits(
        tenant["id"],
        "voice_chat",
        astrologer_slug=astro["slug"],
        external_user_id=external_user_id,
    )
    if bill_eu:
        enduser_bal = deduct_enduser_credits(
            tenant["id"],
            external_user_id,
            int(astro["enduser_voice_cost"]),
            allow_free_quota=bool(astro["allow_free_quota"]),
        )

    base_url = str(request.base_url).rstrip("/") or APP_BASE_URL
    audio_url = f"{base_url}/v1/media/{result['audio_file_id']}" if result.get("audio_file_id") else None
    cta_cards = match_tenant_cta_cards(tenant["id"], result["transcription"], result["reply"])

    msg_id = _save_turn_messages(
        sid,
        tenant["id"],
        astro["slug"],
        result["transcription"],
        result["reply"],
        {"audio_url": audio_url, "cta_cards": cta_cards, "lang": result["lang"], "mode": "voice"},
    )
    return {
        "status": 200,
        "response": {
            "message_id": msg_id,
            "transcription": result["transcription"],
            "reply": result["reply"],
            "lang": result["lang"],
            "audio_url": audio_url,
            "cta_cards": cta_cards,
            "enduser_credits": enduser_bal,
            "platform_deducted": billing["deducted"],
            "tenant_cumulative_credits": billing["balance_after"],
        },
    }


@router.post("/tts-read")
async def tts_read_aloud(
    request: Request,
    body: TtsReadRequest,
    tenant: Dict[str, Any] = Depends(_auth_tenant),
):
    astro = _get_tenant_astrologer(tenant["id"], body.astrologer_slug)
    check_tenant_balance_sufficient(tenant["id"], "tts_read")

    text_to_speak = (body.text or "").strip()
    if body.message_id:
        with get_conn() as conn:
            row = conn.execute(
                """
                SELECT m.content FROM chat_messages m
                JOIN chat_sessions s ON s.id = m.session_id
                WHERE m.id=? AND s.tenant_id=? AND s.external_user_id=?
                """,
                (body.message_id, tenant["id"], body.external_user_id),
            ).fetchone()
            if row:
                text_to_speak = row["content"]

    clean_text = strip_markdown_for_speech(text_to_speak)
    if not clean_text:
        raise HTTPException(status_code=400, detail={"status": 400, "error": "No readable text provided."})

    bill_eu = _should_bill_enduser(tenant, body.bill_enduser)
    enduser_bal = get_or_create_enduser_wallet(
        tenant["id"], body.external_user_id, allow_free_quota=bool(astro["allow_free_quota"])
    )
    if bill_eu and enduser_bal < int(astro["enduser_tts_cost"]):
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail={"status": 402, "code": "ENDUSER_INSUFFICIENT_CREDITS", "error": "Insufficient seeker credits for voice playback."},
        )

    if not is_tts_configured():
        raise HTTPException(status_code=503, detail={"status": 503, "error": "Google Cloud TTS not configured yet."})

    reply_lang = resolve_response_language(clean_text, body.lang)
    voice_name = astro["voice_hi"] if reply_lang == "hi" else astro["voice_en"]
    mp3_bytes = await synthesize_mp3(
        clean_text,
        voice_name=voice_name,
        speaking_rate=float(astro.get("speaking_rate") or 1.0),
    )
    file_id = f"tts_{secrets.token_hex(10)}.mp3"
    (MEDIA_DIR / file_id).write_bytes(mp3_bytes)

    billing = deduct_platform_credits(
        tenant["id"],
        "tts_read",
        astrologer_slug=astro["slug"],
        external_user_id=body.external_user_id,
    )
    if bill_eu:
        enduser_bal = deduct_enduser_credits(
            tenant["id"],
            body.external_user_id,
            int(astro["enduser_tts_cost"]),
            allow_free_quota=bool(astro["allow_free_quota"]),
        )

    base_url = str(request.base_url).rstrip("/") or APP_BASE_URL
    return {
        "status": 200,
        "response": {
            "audio_url": f"{base_url}/v1/media/{file_id}",
            "voice_used": voice_name,
            "enduser_credits": enduser_bal,
            "platform_deducted": billing["deducted"],
            "tenant_cumulative_credits": billing["balance_after"],
        },
    }


@router.post("/enduser/wallet/topup")
def topup_enduser_wallet(
    request: Request,
    body: EnduserTopupRequest,
    tenant: Dict[str, Any] = Depends(_auth_tenant),
):
    auth_mode = getattr(request.state, "auth_mode", "")
    is_browser = bool(request.headers.get("origin"))
    if auth_mode != "secret" and not (auth_mode == "unified" and not is_browser):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"status": 403, "error": "End-user credit top-up must be called from your backend using your unified API key or Secret Key."},
        )
    new_bal = adjust_enduser_wallet(tenant["id"], body.external_user_id, body.credits)
    return {
        "status": 200,
        "response": {"external_user_id": body.external_user_id, "enduser_credits": new_bal},
    }


@router.post("/reset-chat")
def reset_chat_history(
    body: ResetChatRequest,
    tenant: Dict[str, Any] = Depends(_auth_tenant),
):
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id FROM chat_sessions WHERE tenant_id=? AND external_user_id=? AND astrologer_slug=?",
            (tenant["id"], body.external_user_id, body.astrologer_slug),
        ).fetchone()
        if row:
            conn.execute("DELETE FROM chat_messages WHERE session_id=?", (row["id"],))
            conn.commit()
    return {"status": 200, "response": {"cleared": True, "astrologer_slug": body.astrologer_slug}}


def _require_backend_auth(request: Request, action_label: str) -> None:
    auth_mode = getattr(request.state, "auth_mode", "")
    is_browser = bool(request.headers.get("origin"))
    if auth_mode != "secret" and not (auth_mode == "unified" and not is_browser):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"status": 403, "error": f"{action_label} must be called server-to-server using your Unified or Secret API key."},
        )


def purge_enduser_dpdp_data(tenant_id: str, external_user_id: str) -> Dict[str, Any]:
    uid = (external_user_id or "").strip()
    if not uid:
        raise HTTPException(status_code=400, detail={"status": 400, "error": "external_user_id is required."})
    audio_files_removed = 0
    with get_conn() as conn:
        sessions = conn.execute(
            "SELECT id FROM chat_sessions WHERE tenant_id=? AND external_user_id=?",
            (tenant_id, uid),
        ).fetchall()
        sids = [r["id"] for r in sessions]
        msg_deleted = 0
        if sids:
            q_marks = ",".join("?" for _ in sids)
            msgs = conn.execute(
                f"SELECT meta_json FROM chat_messages WHERE session_id IN ({q_marks})",
                sids,
            ).fetchall()
            for m in msgs:
                try:
                    meta = json.loads(m["meta_json"] or "{}")
                    aurl = meta.get("audio_url") or ""
                    fname = aurl.rsplit("/", 1)[-1]
                    if fname and re.fullmatch(r"[A-Za-z0-9._-]+\.mp3", fname):
                        p = (MEDIA_DIR / fname).resolve()
                        if p.exists() and p.parent == MEDIA_DIR.resolve():
                            p.unlink(missing_ok=True)
                            audio_files_removed += 1
                except Exception:
                    pass
            cur_m = conn.execute(f"DELETE FROM chat_messages WHERE session_id IN ({q_marks})", sids)
            msg_deleted = cur_m.rowcount or 0
        cur_s = conn.execute("DELETE FROM chat_sessions WHERE tenant_id=? AND external_user_id=?", (tenant_id, uid))
        cur_c = conn.execute("DELETE FROM end_user_charts WHERE tenant_id=? AND external_user_id=?", (tenant_id, uid))
        cur_w = conn.execute("DELETE FROM end_user_wallets WHERE tenant_id=? AND external_user_id=?", (tenant_id, uid))
        conn.commit()
    return {
        "erased": True,
        "external_user_id": uid,
        "sessions_deleted": cur_s.rowcount or 0,
        "messages_deleted": msg_deleted,
        "charts_deleted": cur_c.rowcount or 0,
        "wallets_deleted": cur_w.rowcount or 0,
        "audio_files_removed": audio_files_removed,
    }


@router.get("/enduser/export")
def dpdp_export_enduser_data(
    request: Request,
    external_user_id: str = Query(..., min_length=1, max_length=128),
    tenant: Dict[str, Any] = Depends(_auth_tenant),
):
    _require_backend_auth(request, "Seeker DPDP export")
    uid = external_user_id.strip()
    with get_conn() as conn:
        chart_row = conn.execute(
            "SELECT external_user_id, dob, tob, lat, lon, tz, place, provider, updated_at FROM end_user_charts WHERE tenant_id=? AND external_user_id=?",
            (tenant["id"], uid),
        ).fetchone()
        wallet_row = conn.execute(
            "SELECT credits, free_quota_granted, updated_at FROM end_user_wallets WHERE tenant_id=? AND external_user_id=?",
            (tenant["id"], uid),
        ).fetchone()
        sessions = [
            dict(r)
            for r in conn.execute(
                "SELECT id, astrologer_slug, lang, created_at, updated_at FROM chat_sessions WHERE tenant_id=? AND external_user_id=?",
                (tenant["id"], uid),
            ).fetchall()
        ]
        for s in sessions:
            s["messages"] = [
                dict(m)
                for m in conn.execute(
                    "SELECT role, content, created_at FROM chat_messages WHERE session_id=? ORDER BY id ASC",
                    (s["id"],),
                ).fetchall()
            ]
    return {
        "status": 200,
        "response": {
            "dpdp_section": "DPDP Act 2023 Section 11 Processor Export",
            "external_user_id": uid,
            "chart_summary": dict(chart_row) if chart_row else None,
            "wallet": dict(wallet_row) if wallet_row else None,
            "sessions": sessions,
        },
    }


@router.post("/enduser/erase")
def dpdp_erase_enduser_data(
    request: Request,
    body: EnduserEraseRequest,
    tenant: Dict[str, Any] = Depends(_auth_tenant),
):
    _require_backend_auth(request, "Seeker DPDP erasure")
    return {"status": 200, "response": purge_enduser_dpdp_data(tenant["id"], body.external_user_id)}


@router.get("/media/{file_id}")
def serve_audio_media(file_id: str):
    if not re.fullmatch(r"[A-Za-z0-9._-]+\.mp3", file_id or ""):
        raise HTTPException(status_code=400, detail={"status": 400, "error": "Invalid media filename."})
    path = (MEDIA_DIR / file_id).resolve()
    if not path.exists() or path.parent != MEDIA_DIR.resolve():
        raise HTTPException(status_code=404, detail={"status": 404, "error": "Media file not found."})
    return FileResponse(str(path), media_type="audio/mpeg", filename=file_id)
