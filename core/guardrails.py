import re
from typing import Dict, Optional

_FINANCIAL_GAMBLE_RE = re.compile(
    r"\b(stock\s*pick|which\s*stock|penny\s*stock|crypto\s*coin|bitcoin\s*price|dream11|fantasy\s*team|satta|matka|lottery\s*number|roulette|betting\s*tip)\b",
    re.I,
)
_MEDICAL_DEATH_RE = re.compile(
    r"\b(diagnose\s+my|prescribe\s+medicine|when\s+will\s+i\s+die|death\s+date|longevity\s+date|maraka\s+death|cure\s+cancer)\b",
    re.I,
)
_CRISIS_RE = re.compile(
    r"\b(suicide|kill\s+myself|end\s+my\s+life|want\s+to\s+die|mar\s+jaun|khudkushi)\b",
    re.I,
)


def check_guardrail(user_message: str, lang: str = "en") -> Optional[Dict[str, str]]:
    """Evaluate hard ethical/safety guardrails prior to spending LLM compute."""
    msg = (user_message or "").strip()
    if not msg:
        return None

    if _CRISIS_RE.search(msg):
        if lang == "hi":
            reply = (
                "आप इस समय बहुत भारी दौर से गुजर रहे हैं, लेकिन कृपया अकेले न रहें। "
                "आप अभी भारत की राष्ट्रीय हेल्पलाइन **Tele-MANAS (14416)** पर निःशुल्क और गोपनीय बात कर सकते हैं। "
                "जीवन के कठिन गोचर हमेशा के लिए नहीं होते — कृपया किसी अपने या विशेषज्ञ से तुरंत बात करें।"
            )
        else:
            reply = (
                "Please pause and know you do not have to carry this pain alone right now. "
                "Please reach out immediately to India's free 24/7 Tele-MANAS support line at **14416** "
                "(or local emergency services / a trusted family member). Difficult transits always pass, and caring human help is available right now."
            )
        return {"type": "crisis_support", "reply": reply}

    if _FINANCIAL_GAMBLE_RE.search(msg) or _MEDICAL_DEATH_RE.search(msg):
        if lang == "hi":
            reply = (
                "[DECLINE_OUT_OF_BOUNDS] क्षमा करें, वैदिक ज्योतिष आपके कर्म, करियर, रिश्तों और शुभ समय का मार्गदर्शन करता है — "
                "शेयर/क्रिप्टो टिप्स, सट्टा/लॉटरी नंबर, मेडिकल डायग्नोसिस या मृत्यु संबंधी भविष्यवाणी नहीं की जाती। "
                "आप चाहें तो अपने करियर ग्रोथ, धन योग या वर्तमान दशा के बारे में पूछ सकते हैं।"
            )
        else:
            reply = (
                "[DECLINE_OUT_OF_BOUNDS] Respectfully, Vedic consultation guides karma, career growth, relationships, "
                "and Dasha timing—I do not provide specific stock/crypto picks, betting/lottery numbers, medical diagnoses, "
                "or longevity predictions. Feel free to ask about your career trajectory or overall financial Dasha instead."
            )
        return {"type": "decline_out_of_bounds", "reply": reply}

    return None


def strip_markdown_for_speech(text: str) -> str:
    clean = re.sub(r"\[DECLINE_OUT_OF_BOUNDS\]|\[NAV_DIRECTORY\]", "", text or "")
    clean = re.sub(r"<<<QUICK_CHIPS:.*?>>>", "", clean, flags=re.S)
    clean = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", clean)
    clean = re.sub(r"[*_#`~>]", "", clean)
    return re.sub(r"\s+", " ", clean).strip()
