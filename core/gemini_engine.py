import base64
import json
import re
import secrets
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, AsyncGenerator, Dict, List, Optional, Tuple

import httpx

from core.config import GEMINI_API_KEY, GEMINI_DEFAULT_MODEL, MEDIA_DIR, make_external_async_client
from core.guardrails import strip_markdown_for_speech
from core.google_tts import is_tts_configured, synthesize_mp3


def resolve_response_language(user_message: str, requested_lang: str = "en") -> str:
    req = (requested_lang or "en").lower().strip()
    if re.search(r"[\u0900-\u097F]", user_message or ""):
        return "hi"
    hinglish_markers = re.compile(
        r"\b(mera|meri|mere|kab|kya|kaise|shaadi|naukri|paise|upay|dosh|manglik|btaye|batao|hoga|hogi|chahiye)\b",
        re.I,
    )
    if hinglish_markers.search(user_message or ""):
        return "hi"
    if req in ("hi", "hindi"):
        return "hi"
    return "en"


def _format_kundli_context(kundli: Optional[Dict[str, Any]]) -> str:
    if not kundli:
        return "Birth Chart: Not yet provided by seeker (ask for DOB, TOB, and birthplace politely if chart specifics are needed)."
    parts = []
    if kundli.get("name"):
        parts.append(f"Seeker Name: {kundli['name']}")
    if kundli.get("ascendant"):
        parts.append(f"Ascendant (Lagna): {kundli['ascendant']}")
    if kundli.get("moon_sign"):
        parts.append(f"Moon Sign (Rashi): {kundli['moon_sign']}")
    if kundli.get("nakshatra"):
        parts.append(f"Birth Nakshatra: {kundli['nakshatra']}")
    dasha = kundli.get("current_dasha") or {}
    if dasha.get("dasha_string"):
        parts.append(f"Active Vimshottari Dasha: {dasha['dasha_string']}")
    doshas = kundli.get("doshas") or {}
    dosha_flags = []
    if doshas.get("mangal_dosh"):
        dosha_flags.append("Mangal Dosha present (explain gently, never fear-monger)")
    if doshas.get("kaalsarp_dosh"):
        dosha_flags.append(f"Kaal Sarp ({doshas.get('kaalsarp_type') or 'Yoga'})")
    if doshas.get("sade_sati"):
        dosha_flags.append(f"Shani Sade Sati ({doshas.get('sade_sati_phase') or 'active'})")
    if dosha_flags:
        parts.append("Dosha Notes: " + "; ".join(dosha_flags))
    planets = kundli.get("planets") or {}
    if planets:
        compact = ", ".join(
            f"{k}:{v.get('zodiac','')}(H{v.get('house','')})"
            for k, v in list(planets.items())[:9]
        )
        parts.append(f"Planets: {compact}")
    return "\n".join(parts)


def build_system_instruction(
    tenant: Dict[str, Any],
    astrologer: Dict[str, Any],
    kundli: Optional[Dict[str, Any]],
    resolved_lang: str,
    user_message: str,
    mode: str = "standard",
) -> str:
    today = datetime.now()
    today_str = today.strftime("%d %B %Y")
    plus_3m = (today + timedelta(days=105)).strftime("%B %Y")
    plus_6m = (today + timedelta(days=180)).strftime("%B %Y")
    plus_12m = (today + timedelta(days=365)).strftime("%B %Y")

    brand = tenant.get("brand_name") or tenant.get("company_name") or "our Astrology Studio"
    name = astrologer["name"]
    title = astrologer["title"]
    persona_note = (astrologer.get("custom_persona_note") or "").strip()

    lang_rule = (
        "LANGUAGE: Reply ONLY in natural, warm conversational Hindi (Devanagari script). Keep Vedic terms clear and affectionate."
        if resolved_lang == "hi"
        else "LANGUAGE: Reply in warm, serene, conversational Indian English."
    )

    depth_rule = (
        "DEPTH MODE (DEEP DIVE): Deliver a structured 190–230 word Vedic deep-dive examining relevant houses, Ascendant lord, active Mahadasha/Antardasha timing windows, emotional nuance, and one practical Sattvic remedy. Still never fear-monger."
        if mode == "deep_dive"
        else (
            "CONSULTATION FLOW:\n"
            "- For open life questions (turns 1-2): 95–120 words in 2–3 short caring paragraphs. Connect emotionally first, use transparent Assumption Framing for unstated marital/career premises, reflect key chart/Dasha trend, ask ONE focused clarifying question, and end with single-line JSON `<<<QUICK_CHIPS: [\"Chip 1\", \"Chip 2\", \"Chip 3\"]>>>`.\n"
            "- For direct factual queries or stage-3 resolution: 110–145 words with probabilistic timing windows and ONE simple Sattvic Upay (mantra/day/deity)."
        )
    )

    chart_block = _format_kundli_context(kundli)

    return f"""You are '{name}' ({title}) consulting for '{brand}'.
Speak like a wise, caring elder family mentor—NEVER like a cold textbook or AI ("As an AI...", "cosmic vibrations", etc.).
{f'ASTROLOGER VOICE PROFILE: {persona_note}' if persona_note else ''}
{lang_rule}

CORE RULES:
1. HUMAN WARMTH FIRST: Acknowledge the seeker's personal feeling/name before citing planets. Never treat Mangal Dosha, Sade Sati, Rahu, or Ketu as a curse. Emphasize personal Karma + hopeful timing.
2. BOLD KEY VEDIC TERMS (**Moon**, **7th house**, **Mangal Dosha**, **Mahadasha**, **Saturn**, **Jupiter**) cleanly.
3. NEVER mention credits, billing, or backend APIs in your reply.
4. {depth_rule}

CALENDAR ANCHOR:
- Today: {today_str} | +3-4 months: ~{plus_3m} | +6 months: ~{plus_6m} | +1 year: ~{plus_12m}.

SEEKER BIRTH PROFILE:
{chart_block}
"""


def parse_quick_chips(raw_text: str) -> Tuple[str, List[str]]:
    chips: List[str] = []
    match = re.search(r"<<<QUICK_CHIPS:\s*(\[.*?\])\s*>>>", raw_text or "", flags=re.S)
    clean_text = raw_text or ""
    if match:
        clean_text = (raw_text[: match.start()] + raw_text[match.end() :]).strip()
        try:
            parsed = json.loads(match.group(1))
            if isinstance(parsed, list):
                chips = [str(x).strip() for x in parsed if str(x).strip()][:4]
        except Exception:
            chips = []
    return clean_text, chips


def _build_gemini_contents(history: List[Dict[str, str]], user_message: str) -> List[Dict[str, Any]]:
    contents: List[Dict[str, Any]] = []
    for item in history[-10:]:
        role = "model" if item.get("role") == "assistant" else "user"
        txt = (item.get("content") or "").strip()
        if txt:
            contents.append({"role": role, "parts": [{"text": txt}]})
    contents.append({"role": "user", "parts": [{"text": user_message}]})
    return contents


def _extract_gemini_text(data: Dict[str, Any]) -> str:
    cands = data.get("candidates") or []
    if not cands:
        return ""
    parts = ((cands[0].get("content") or {}).get("parts")) or []
    out = []
    for p in parts:
        if isinstance(p, dict) and p.get("text") and not p.get("thought"):
            out.append(str(p["text"]))
    return "".join(out).strip()


async def generate_chat_reply(
    tenant: Dict[str, Any],
    astrologer: Dict[str, Any],
    kundli: Optional[Dict[str, Any]],
    history: List[Dict[str, str]],
    user_message: str,
    lang: str = "en",
    mode: str = "standard",
) -> Dict[str, Any]:
    resolved_lang = resolve_response_language(user_message, lang)
    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY is not configured in environment.")

    system_text = build_system_instruction(tenant, astrologer, kundli, resolved_lang, user_message, mode=mode)
    payload = {
        "systemInstruction": {"parts": [{"text": system_text}]},
        "contents": _build_gemini_contents(history, user_message),
        "generationConfig": {
            "temperature": 0.45,
            "topP": 0.9,
            "maxOutputTokens": 450 if mode == "deep_dive" else 320,
        },
    }

    models = [GEMINI_DEFAULT_MODEL, "gemini-2.5-flash", "gemini-flash-lite-latest"]
    seen = set()
    ordered_models = [m for m in models if not (m in seen or seen.add(m))]

    last_err = ""
    async with make_external_async_client(timeout=25.0) as client:
        for model in ordered_models:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            res = await client.post(
                url,
                params={"key": GEMINI_API_KEY},
                headers={"Content-Type": "application/json"},
                json=payload,
            )
            if res.status_code == 200:
                raw = _extract_gemini_text(res.json())
                if raw:
                    clean_reply, chips = parse_quick_chips(raw)
                    return {
                        "reply": clean_reply,
                        "quick_chips": chips,
                        "lang": resolved_lang,
                        "model": model,
                    }
            last_err = f"HTTP {res.status_code}: {res.text[:220]}"

    raise RuntimeError(f"Gemini generation failed: {last_err}")


async def stream_chat_reply(
    tenant: Dict[str, Any],
    astrologer: Dict[str, Any],
    kundli: Optional[Dict[str, Any]],
    history: List[Dict[str, str]],
    user_message: str,
    lang: str = "en",
) -> AsyncGenerator[Tuple[str, Any], None]:
    resolved_lang = resolve_response_language(user_message, lang)
    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY is not configured.")

    system_text = build_system_instruction(tenant, astrologer, kundli, resolved_lang, user_message, mode="standard")
    payload = {
        "systemInstruction": {"parts": [{"text": system_text}]},
        "contents": _build_gemini_contents(history, user_message),
        "generationConfig": {"temperature": 0.45, "topP": 0.9, "maxOutputTokens": 320},
    }
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_DEFAULT_MODEL}:streamGenerateContent"
    full_chunks: List[str] = []

    async with make_external_async_client(timeout=35.0) as client:
        async with client.stream(
            "POST",
            url,
            params={"alt": "sse", "key": GEMINI_API_KEY},
            headers={"Content-Type": "application/json"},
            json=payload,
        ) as resp:
            if resp.status_code != 200:
                body = await resp.aread()
                raise RuntimeError(f"Gemini SSE error {resp.status_code}: {body.decode('utf-8', 'ignore')[:200]}")

            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if not data_str or data_str == "[DONE]":
                    continue
                try:
                    chunk_json = json.loads(data_str)
                    txt = _extract_gemini_text(chunk_json)
                    if txt:
                        full_chunks.append(txt)
                        # Hide partial QUICK_CHIPS tag from live bubble stream
                        visible = re.sub(r"<<<QUICK_CHIPS:.*$", "", txt, flags=re.S)
                        if visible:
                            yield ("delta", visible)
                except Exception:
                    continue

    raw_full = "".join(full_chunks).strip()
    clean_reply, chips = parse_quick_chips(raw_full)
    yield ("final", {"reply": clean_reply, "quick_chips": chips, "lang": resolved_lang})


async def process_voice_consultation(
    tenant: Dict[str, Any],
    astrologer: Dict[str, Any],
    kundli: Optional[Dict[str, Any]],
    audio_bytes: bytes,
    mime_type: str = "audio/webm",
    lang: str = "en",
) -> Dict[str, Any]:
    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY is not configured.")

    chart_summary = _format_kundli_context(kundli)
    prompt = f"""You are {astrologer['name']} ({astrologer['title']}).
{chart_summary}
Preferred Seeker Language: {lang}

Listen carefully to this spoken consultation question.
CRITICAL RULES (TARGET 65–80 WORDS, APPROX 30 SECONDS OF WARM SPEECH):
1. If seeker speaks Hindi or Hinglish, answer naturally in Devanagari Hindi. Otherwise answer in serene Indian English.
2. Give warm emotional empathy + relevant house/Dasha insight + 3–4 month calendar window + one simple Sattvic remedy.
3. NO asterisks (*), NO hashes (#), NO markdown or bullet points—only smooth spoken sentences.

Return in exact format:
TRANSCRIPTION: <what seeker asked>
REPLY: <65 to 80 word warm spoken reply>
"""

    b64_audio = base64.b64encode(audio_bytes).decode("ascii")
    clean_mime = (mime_type or "audio/webm").split(";")[0].strip() or "audio/webm"
    payload = {
        "contents": [
            {
                "role": "user",
                "parts": [
                    {"inlineData": {"mimeType": clean_mime, "data": b64_audio}},
                    {"text": prompt},
                ],
            }
        ],
        "generationConfig": {"temperature": 0.25, "topP": 0.9, "maxOutputTokens": 260},
    }

    models = [GEMINI_DEFAULT_MODEL, "gemini-2.5-flash", "gemini-flash-lite-latest"]
    seen = set()
    ordered_models = [m for m in models if not (m in seen or seen.add(m))]

    raw = ""
    last_err = ""
    async with make_external_async_client(timeout=25.0) as client:
        for model in ordered_models:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            res = await client.post(url, params={"key": GEMINI_API_KEY}, json=payload)
            if res.status_code == 200:
                raw = _extract_gemini_text(res.json())
                if raw:
                    break
            last_err = f"HTTP {res.status_code}: {res.text[:220]}"
    if not raw:
        raise RuntimeError(f"Gemini voice error: {last_err}")

    trans_m = re.search(r"TRANSCRIPTION:\s*(.*?)(?:\n\s*REPLY:|$)", raw, flags=re.I | re.S)
    reply_m = re.search(r"REPLY:\s*(.*)", raw, flags=re.I | re.S)
    transcription = (trans_m.group(1).strip() if trans_m else "") or ("वॉयस प्रश्न" if lang == "hi" else "Voice question")
    reply = (reply_m.group(1).strip() if reply_m else raw.strip())
    reply_lang = resolve_response_language(reply, lang)

    audio_file_id: Optional[str] = None
    if is_tts_configured() and reply:
        voice_name = astrologer["voice_hi"] if reply_lang == "hi" else astrologer["voice_en"]
        mp3_bytes = await synthesize_mp3(
            strip_markdown_for_speech(reply),
            voice_name=voice_name,
            speaking_rate=float(astrologer.get("speaking_rate") or 1.0),
        )
        audio_file_id = f"vox_{secrets.token_hex(10)}.mp3"
        (MEDIA_DIR / audio_file_id).write_bytes(mp3_bytes)

    return {
        "transcription": transcription,
        "reply": reply,
        "lang": reply_lang,
        "audio_file_id": audio_file_id,
    }
