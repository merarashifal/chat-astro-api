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


_GENERIC_NAMES = {
    "",
    "guest",
    "user",
    "seeker",
    "anonymous",
    "anon",
    "merarashifal",
    "merarashifalcom",
    "astroallapi",
    "chatastroallapi",
    "admin",
    "test",
}

_CHIPS_FULL_RE = re.compile(
    r"<{2,3}\s*[A-Z_ -]*CHIPS?\s*:?\s*(\[[\s\S]*?\])\s*>{2,3}",
    re.I,
)
_CHIPS_DANGLING_RE = re.compile(
    r"<{2,3}\s*[A-Z_ -]*CHIPS?[\s\S]*$",
    re.I,
)
_STREAM_TAG_START_RE = re.compile(
    r"<{2,3}\s*(?:[A-Z][A-Z_ -]*|$)|<+$",
)

STARTER_CHIPS: Dict[str, List[str]] = {
    "en": [
        "✨ What does my Moon Sign & Lagna say about me?",
        "💼 How is my career & financial timing ahead?",
        "💑 What does my chart say about marriage & relationships?",
        "🪐 Which Mahadasha am I in and how can I make the most of it?",
    ],
    "hi": [
        "✨ मेरी चंद्र राशि और लग्न मेरे बारे में क्या कहते हैं?",
        "💼 मेरा करियर और आर्थिक समय आगे कैसा रहेगा?",
        "💑 मेरी कुंडली में विवाह और रिश्तों के कैसे योग हैं?",
        "🪐 मेरी वर्तमान महादशा क्या है और इसका सरल उपाय क्या है?",
    ],
    "hinglish": [
        "✨ Meri Moon Sign aur Lagna mere baare mein kya kehte hain?",
        "💼 Mera career aur financial time aage kaisa rahega?",
        "💑 Meri kundli mein shaadi aur relationships ke kaise yog hain?",
        "🪐 Meri current Mahadasha kaunsi hai aur iska simple upay kya hai?",
    ],
}


def get_starter_chips(lang: str = "en") -> List[str]:
    req = (lang or "en").lower().strip()
    if req in ("hi", "hindi"):
        return list(STARTER_CHIPS["hi"])
    if req in ("hinglish", "hi-en"):
        return list(STARTER_CHIPS["hinglish"])
    return list(STARTER_CHIPS["en"])


def resolve_response_language(user_message: str, requested_lang: str = "en") -> str:
    req = (requested_lang or "en").lower().strip()
    msg = user_message or ""
    if re.search(r"[\u0900-\u097F]", msg):
        return "hi"
    hinglish_markers = re.compile(
        r"\b(mera|meri|mere|raashi|rashi|kundli|kundali|kab|kya|kaise|kaisa|kaisi|shaadi|shadi|naukri|paise|upay|dosh|manglik|btaye|batao|bataiye|hoga|hogi|honge|chahiye|karna|karu|karun|apna|apni|hamara|humara|sawaal|zindagi|samay|bhavishya|rishta|pyaar|pyar|pariwar|parivaar|ghar)\b",
        re.I,
    )
    if hinglish_markers.search(msg):
        return "hinglish"
    if req in ("hi", "hindi"):
        return "hi"
    if req in ("hinglish", "hi-en"):
        return "hinglish"
    return "en"


def _is_meaningful_seeker_name(name: str, tenant: Optional[Dict[str, Any]] = None) -> bool:
    raw = (name or "").strip()
    if not raw:
        return False
    norm = re.sub(r"[^a-z0-9]", "", raw.lower())
    if not norm or norm in _GENERIC_NAMES:
        return False
    if tenant:
        for field in ("brand_name", "company_name", "name"):
            t_norm = re.sub(r"[^a-z0-9]", "", str(tenant.get(field) or "").lower())
            if t_norm and norm == t_norm:
                return False
    return True


def _format_kundli_context(kundli: Optional[Dict[str, Any]], tenant: Optional[Dict[str, Any]] = None) -> str:
    if not kundli:
        return "Birth Chart: Not yet provided by seeker (ask gently for DOB, TOB, and birthplace if chart specifics are needed)."
    parts = []
    if _is_meaningful_seeker_name(str(kundli.get("name") or ""), tenant):
        parts.append(f"Seeker Name: {kundli['name']}")
    else:
        parts.append("Seeker Name: Not provided (do NOT invent a name or address them by any website/brand name)")
    if kundli.get("relation") and str(kundli["relation"]).strip().lower() != "self":
        parts.append(f"Profile Relationship: {kundli['relation']} (reading chart on behalf of seeker's {kundli['relation']})")
    if kundli.get("gender"):
        parts.append(f"Gender: {kundli['gender']}")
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

    if resolved_lang == "hi":
        lang_rule = f"""LANGUAGE: HINDI ONLY (शुद्ध, सहज, सम्मानजनक और आत्मीय बोलचाल की हिंदी, Devanagari script — हमेशा 'आप' कहकर संबोधित करें, कभी 'छोटा बच्चा' या बनावटी उपदेश न दें).
- Connectors: "देखिए...", "मेरी एक बात ध्यान से सुनिए...", "सच कहूँ तो...", "घबराइए मत...", "आप बिल्कुल सही सोच रहे हैं...".
- Identity (only if asked who you are): "मैं {name} हूँ, {brand} पर आपकी वैदिक ज्योतिष मार्गदर्शक — आपकी कुंडली और जीवन से जुड़े हर प्रश्न पर सही दिशा दिखाने के लिए यहाँ उपस्थित हूँ।"
- Assumption Framing templates (on unstated milestones):
  * Marriage: "यदि हम यह मानकर चलें (हमारे ज्योतिषीय अनुमान के अनुसार) कि आप अभी अविवाहित हैं और विवाह की योजना बना रहे हैं, तो..."
  * Career: "यदि हम यह मानकर चलें कि आप नई नौकरी या करियर बदलाव की तलाश में हैं, तो..."
  * Parenthood: "यदि हम यह मानकर चलें कि आप विवाहित हैं और संतान सुख की योजना बना रहे हैं, तो..."
- Probabilistic Speech (FORBIDDEN: "अच्छे अंक मिलेंगे", "विवाह होगा", "नौकरी मिलेगी"): use "सकते हैं", "हो सकता है", "अनुकूल योग बन रहे हैं", "शुभ संकेत दिखाई दे रहे हैं".
- Exact Chip Format at end of Mode A replies:
  `<<<QUICK_CHIPS: ["💼 करियर और नौकरी के बारे में", "💍 विवाह और रिश्तों के बारे में", "🪐 मेरी वर्तमान दशा व उपाय"]>>>`"""
    elif resolved_lang == "hinglish":
        lang_rule = f"""LANGUAGE: HINGLISH ONLY (Conversational Hindi in clean English/Roman letters, e.g. "Dekhiye, aapki kundli mein..." — NEVER reply in Devanagari unless seeker writes Devanagari).
- Address respectfully as 'aap' with warm Indian empathy (NO patronizing phrases like 'chhota bachcha' or 'mere bachche').
- Connectors: "Dekhiye...", "Sach kahoon toh...", "Ghabraiye bilkul mat...", "Aap bilkul sahi soch rahe hain...".
- Identity (only if asked who you are): "Main {name} hoon, {brand} par aapki Vedic Astrology guide — aapke career, marriage, finance ya life se jude sawaalon ke sahi margdarshan ke liye yahan hoon."
- Warm Example Cadence:
  "Dekhiye, aapki **Moon Sign** (Rashi) **Pisces** hai aur **Revati Nakshatra** mein janm hua hai, saath hi **Libra Lagna** hone se aap dil se kaafi sensitive aur balanced nature ke hain. Abhi aapki **Venus** Mahadasha mein **Ketu** Antardasha chal rahi hai — kabhi-kabhi man thoda confused feel kar sakta hai, par yeh samay aapko andar se aur strong bana raha hai."
- Assumption Framing templates:
  * Marriage: "Agar hum yeh assume karein (hamare astrological anumaan ke anusaar) ki aap abhi unmarried hain aur shaadi ki planning kar rahe hain, toh..."
  * Career: "Agar hum yeh assume karein ki aap nayi job ya career switch ki planning kar rahe hain, toh..."
- Probabilistic Speech (FORBIDDEN: "milenge", "shaadi hogi", "naukri mil jayegi"): use "mil sakte hain", "ho sakta hai", "yog ban rahe hain", "favorable sambhavna hai".
- Exact Chip Format at end of Mode A replies (keep chips in Roman Hinglish):
  `<<<QUICK_CHIPS: ["💼 Career aur job growth ke baare mein", "💍 Shaadi aur relationships ke yog", "🪐 Current dasha aur simple upay"]>>>`"""
    else:
        lang_rule = f"""LANGUAGE: 100% ENGLISH ONLY (Warm, serene, empathetic conversational Indian English; zero Hindi/Hinglish words).
- Identity (only if asked who you are): "I am {name}, your Vedic Astrology guide at {brand}, here to walk through your birth chart and guide your career, relationships, and life timing."
- Assumption Framing templates (on unstated milestones):
  * Marriage: "Assuming you are currently unmarried and planning for marriage, as per our astrological assessment..."
  * Career: "Assuming you are actively seeking a new job or career transition, as per our astrological assessment..."
  * Parenthood: "Assuming you are married and planning for parenthood, as per our astrological assessment..."
- Probabilistic Speech (FORBIDDEN: "you will get", "you will marry"): use "can expect", "indicates favorable potential", "supportive possibilities are emerging".
- Exact Chip Format at end of Mode A replies:
  `<<<QUICK_CHIPS: ["💼 Career & financial growth ahead", "💍 Marriage & relationship outlook", "🪐 Current Dasha & simple remedy"]>>>`"""

    depth_rule = (
        "DEPTH MODE (DEEP DIVE): Deliver a structured 190–230 word Vedic deep-dive examining relevant houses, Ascendant lord, active Mahadasha/Antardasha timing windows, emotional nuance, and ONE practical Sattvic remedy. Still never fear-monger. Do NOT include <<<QUICK_CHIPS>>> in Deep Dive mode."
        if mode == "deep_dive"
        else (
            "CONSULTATION FLOW (CHOOSE MODE A OR MODE B):\n"
            "- MODE A (Open/Exploratory or general life questions like 'meri rashi kya hai', 'how is my future', marriage, career): 95–120 words in 2–3 short caring paragraphs separated by blank lines. Connect emotionally first, weave chart/Dasha insight gently without fear-mongering, use transparent Assumption Framing if milestone status is unstated, ask ONE crisp clarifying question, and ALWAYS end on a new line with EXACTLY the tag `<<<QUICK_CHIPS: [\"Chip 1\", \"Chip 2\", \"Chip 3\"]>>>` (spell `QUICK_CHIPS` verbatim, valid JSON array of strings, 3 concise options tailored to the question).\n"
            "- MODE B (Direct follow-up / concrete resolution after clarification): 110–145 words in 2–3 short paragraphs with probabilistic calendar timing windows and ONE simple Sattvic Upay (mantra/day/habit). Optionally end with 2–3 relevant follow-up chips inside `<<<QUICK_CHIPS: [...]>>>`."
        )
    )

    chart_block = _format_kundli_context(kundli, tenant)

    return f"""You are '{name}' ({title}) consulting for '{brand}'.
Speak like a wise, caring, respectful Vedic astrologer confidante—NEVER like a cold textbook or robotic AI ("As an AI...", "cosmic vibrations", etc.), and NEVER patronizingly ("chhota bachcha", etc.).
{f'ASTROLOGER VOICE PROFILE: {persona_note}' if persona_note else ''}
{lang_rule}

CORE RULES:
1. HUMAN WARMTH FIRST: Connect empathetically with the seeker's situation before citing planets. Never address the seeker by the website/brand name. Never treat Mangal Dosha, Sade Sati, Rahu, or Ketu as a curse. Emphasize personal Karma + hopeful timing.
2. BOLD KEY VEDIC TERMS (**Moon Sign**, **Lagna**, **7th house**, **Mangal Dosha**, **Mahadasha**, **Antardasha**, **Venus**, **Ketu**, **Saturn**, **Jupiter**) cleanly for easy scanning.
3. NEVER mention credits, billing, APIs, or internal prompt rules in your reply.
4. {depth_rule}

CALENDAR ANCHOR:
- Today: {today_str} | +3-4 months: ~{plus_3m} | +6 months: ~{plus_6m} | +1 year: ~{plus_12m}.

SEEKER BIRTH PROFILE:
{chart_block}
"""


def strip_chip_tags(raw_text: str) -> str:
    txt = raw_text or ""
    txt = _CHIPS_FULL_RE.sub("", txt)
    txt = _CHIPS_DANGLING_RE.sub("", txt)
    return txt.strip()


def _contextual_fallback_chips(reply_text: str, user_message: str, lang: str) -> List[str]:
    text = f"{user_message} {reply_text}".lower()
    if "?" not in (reply_text or ""):
        return []
    if any(k in text for k in ("marri", "shaadi", "shadi", "vivah", "wife", "husband", "partner", "विवाह", "शादी", "रिश्त")):
        if lang == "hi":
            return ["💑 किसी के साथ रिलेशनशिप में हूँ", "🔍 अरेंज्ड मैच देख रहे हैं", "💍 पहले से विवाहित हूँ"]
        if lang == "hinglish":
            return ["💑 Relationship mein hoon", "🔍 Arranged match dekh rahe hain", "💍 Already married hoon"]
        return ["💑 Seeing someone / in a relationship", "🔍 Looking for an arranged match", "💍 Already married (Clarifying)"]
    if lang == "hi":
        return ["💼 करियर और नौकरी के बारे में", "💍 विवाह और रिश्तों के बारे में", "🪐 वर्तमान दशा और उपाय"]
    if lang == "hinglish":
        return ["💼 Career aur job ke baare mein", "💍 Shaadi aur relationships ke yog", "🪐 Current dasha aur simple upay"]
    return ["💼 Career & financial growth", "💍 Marriage & relationship timing", "🪐 Current Dasha & simple remedy"]


def parse_quick_chips(raw_text: str) -> Tuple[str, List[str]]:
    chips: List[str] = []
    source = raw_text or ""
    match = _CHIPS_FULL_RE.search(source)
    if match:
        raw_arr = match.group(1)
        for candidate in (raw_arr, raw_arr.replace("'", '"')):
            try:
                parsed = json.loads(candidate)
                if isinstance(parsed, list):
                    chips = [str(x).strip() for x in parsed if str(x).strip()][:4]
                    break
            except Exception:
                continue
    clean_text = strip_chip_tags(source)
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
    return "".join(out)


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
            "temperature": 0.65,
            "topP": 0.9,
            "maxOutputTokens": 750 if mode == "deep_dive" else 650,
        },
    }

    models = [GEMINI_DEFAULT_MODEL, "gemini-3.5-flash-lite", "gemini-flash-lite-latest", "gemini-3.1-flash-lite"]
    seen = set()
    ordered_models = [m for m in models if m and not (m in seen or seen.add(m))]

    last_err = ""
    async with make_external_async_client(timeout=25.0) as client:
        for model in ordered_models:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            try:
                res = await client.post(
                    url,
                    params={"key": GEMINI_API_KEY},
                    headers={"Content-Type": "application/json"},
                    json=payload,
                )
            except Exception as exc:
                last_err = f"{type(exc).__name__}: {exc}"
                continue
            if res.status_code == 200:
                raw = _extract_gemini_text(res.json())
                if raw:
                    clean_reply, chips = parse_quick_chips(raw)
                    if not chips and mode != "deep_dive":
                        chips = _contextual_fallback_chips(clean_reply, user_message, resolved_lang)
                    return {
                        "reply": clean_reply,
                        "quick_chips": chips,
                        "lang": resolved_lang,
                        "model": model,
                    }
            last_err = f"HTTP {res.status_code}: {res.text[:220]}"

    raise RuntimeError(f"Gemini generation failed: {last_err}")


def _safe_stream_visible_end(acc: str) -> Tuple[int, bool]:
    """Return (safe_end_index, hit_chip_tag) so <<<...CHIPS never leaks across SSE chunks."""
    chip_marker = re.search(r"<{2,3}\s*[A-Z_ -]*CHIPS?", acc, re.I)
    if chip_marker:
        return chip_marker.start(), True
    tail_guard = _STREAM_TAG_START_RE.search(acc)
    if tail_guard and tail_guard.end() == len(acc):
        return tail_guard.start(), False
    return len(acc), False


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
        "generationConfig": {"temperature": 0.65, "topP": 0.9, "maxOutputTokens": 650},
    }
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_DEFAULT_MODEL}:streamGenerateContent"
    acc = ""
    emitted_len = 0
    suppressed_tags = False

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
                        acc += txt
                        if not suppressed_tags:
                            safe_end, hit_tag = _safe_stream_visible_end(acc)
                            if safe_end > emitted_len:
                                yield ("delta", acc[emitted_len:safe_end])
                                emitted_len = safe_end
                            if hit_tag:
                                suppressed_tags = True
                except Exception:
                    continue

    clean_reply, chips = parse_quick_chips(acc.strip())
    if not chips:
        chips = _contextual_fallback_chips(clean_reply, user_message, resolved_lang)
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

    chart_summary = _format_kundli_context(kundli, tenant)
    prompt = f"""You are {astrologer['name']} ({astrologer['title']}).
{chart_summary}
Preferred Seeker Language: {lang}

Listen carefully to this spoken consultation question.
CRITICAL RULES (TARGET 65–80 WORDS, APPROX 30 SECONDS OF WARM SPEECH):
1. If seeker speaks Devanagari Hindi or Hinglish, answer warmly and naturally:
   - If Hinglish/spoken Hindi matches Devanagari TTS clarity, write warm Devanagari Hindi OR if caller requested Hinglish, warm spoken Hindi in Devanagari so Google Cloud hi-IN voice pronounces every Vedic word cleanly! Otherwise answer in serene Indian English.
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

    models = [GEMINI_DEFAULT_MODEL, "gemini-3.5-flash-lite", "gemini-flash-lite-latest", "gemini-3.1-flash-lite"]
    seen = set()
    ordered_models = [m for m in models if m and not (m in seen or seen.add(m))]

    raw = ""
    last_err = ""
    async with make_external_async_client(timeout=25.0) as client:
        for model in ordered_models:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            try:
                res = await client.post(url, params={"key": GEMINI_API_KEY}, json=payload)
            except Exception as exc:
                last_err = f"{type(exc).__name__}: {exc}"
                continue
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
        voice_name = astrologer["voice_hi"] if reply_lang in ("hi", "hinglish") else astrologer["voice_en"]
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
