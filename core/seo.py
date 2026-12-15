"""
SEO, AEO (Answer Engine Optimization), GEO (/llms.txt),
Robots, Sitemaps, OpenGraph, and Schema.org JSON-LD helpers
for chat.astroallapi.com.
"""

from datetime import datetime, timezone
import json
from typing import Any, Dict, List, Optional

CHAT_BASE = "https://chat.astroallapi.com"
MAIN_BASE = "https://astroallapi.com"
API_BASE = "https://api.astroallapi.com"

CHAT_FAQS = [
    (
        "How fast can I embed AstroAllAPI Chat & Voice on my website?",
        "Add a container div with data-astro-directory and one script tag pointing to /sdk/astro-chat.js with your Unified x-api-key. It works out of the box on HTML, React, Next.js, Shopify, PHP, and Laravel sites, or via our WordPress zip plugin.",
    ),
    (
        "Which voices power spoken astrology consultations?",
        "Partners can choose natural Hindi (hi-IN) and English (en-IN) Google Cloud Chirp 3 HD and Neural2 voices per astrologer persona, customize speaking speed (0.75x to 1.25x), and preview live audio samples in Partner Studio.",
    ),
    (
        "Does Chat.AstroAllAPI.com hallucinate planetary charts?",
        "No. Every birth chart calculation is strictly anchored to verified AstroAllAPI.com or VedicAstroAPI.com endpoints synced once via POST /v1/kundli and cached across all consultations for that user.",
    ),
    (
        "Are Data APIs and Chat & Voice credits unified under one account?",
        "Yes. Signing in on astroallapi.com unlocks Chat Partner Studio via Single Sign-On, shares a single ask_... API key, and lets you purchase combined API + Chat & Voice bundles in one Razorpay invoice.",
    ),
]


def _today_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def build_chat_robots_txt() -> str:
    agents = [
        "Googlebot",
        "Bingbot",
        "DuckDuckBot",
        "Applebot",
        "Applebot-Extended",
        "OAI-SearchBot",
        "ChatGPT-User",
        "GPTBot",
        "PerplexityBot",
        "ClaudeBot",
        "Claude-Web",
        "anthropic-ai",
        "Google-Extended",
        "cohere-ai",
    ]
    disallows = [
        "/dashboard",
        "/admin",
        "/portal/",
        "/v1/",
        "/sso",
    ]
    lines = ["# robots.txt for chat.astroallapi.com — MeraRashifal Technologies", ""]
    for a in agents:
        lines.append(f"User-agent: {a}")
        lines.append("Allow: /")
        lines.append("Allow: /docs/api")
        lines.append("Allow: /llms.txt")
        lines.append("Allow: /llms-full.txt")
        for d in disallows:
            lines.append(f"Disallow: {d}")
        lines.append("")
    lines.append("User-agent: *")
    lines.append("Allow: /")
    for d in disallows:
        lines.append(f"Disallow: {d}")
    lines.append("")
    lines.append(f"Sitemap: {CHAT_BASE}/sitemap.xml")
    return "\n".join(lines) + "\n"


def build_chat_sitemap_xml() -> str:
    today = _today_iso()
    urls = [
        (f"{CHAT_BASE}/", today, "daily", "1.0"),
        (f"{CHAT_BASE}/docs/api", today, "weekly", "0.9"),
        (f"{CHAT_BASE}/privacy", today, "monthly", "0.6"),
        (f"{CHAT_BASE}/llms.txt", today, "weekly", "0.7"),
        (f"{CHAT_BASE}/llms-full.txt", today, "weekly", "0.6"),
    ]
    entries = "\n".join(
        f"  <url>\n"
        f"    <loc>{loc}</loc>\n"
        f"    <lastmod>{lastmod}</lastmod>\n"
        f"    <changefreq>{freq}</changefreq>\n"
        f"    <priority>{prio}</priority>\n"
        f"  </url>"
        for loc, lastmod, freq, prio in urls
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{entries}\n"
        "</urlset>\n"
    )


def build_chat_llms_txt(
    full: bool = False,
    matrix: Optional[List[Dict[str, Any]]] = None,
    packs: Optional[List[Dict[str, Any]]] = None,
) -> str:
    matrix = matrix or []
    packs = packs or []
    lines = [
        "# Chat.AstroAllAPI.com — Multi-Tenant AI Astrology Chat & Google Cloud Voice SaaS",
        "",
        "> Embeddable multi-astrologer text and voice consultation platform powered by strict synced Kundli data, Google Cloud Chirp 3 / Neural2 speech, SSE streaming, and Unified AstroAllAPI SSO.",
        "",
        f"- Platform Home: {CHAT_BASE}/",
        f"- Web SDK & Mobile REST/SSE Docs: {CHAT_BASE}/docs/api",
        f"- Companion Ephemeris Data APIs: {MAIN_BASE}/ ({API_BASE}/)",
        "- WordPress Client Plugin: /static/downloads/astroallapi-chat-client.zip",
        "- Auth Header: `x-api-key: ask_YOUR_UNIFIED_KEY`",
        "",
        "## Core Endpoints (REST & SSE)",
        "- `GET /v1/astrologers`: Fetch partner-configured astrologer personas and voice/credit rates.",
        "- `POST /v1/kundli`: Sync and cache a seeker's Vedic birth chart once across all astrologers.",
        "- `POST /v1/chat` & `POST /v1/chat/stream`: Execute text or SSE-streamed consultation turns.",
        "- `POST /v1/voice`: Submit multipart audio question for speech-to-text + astrologer reply + TTS audio.",
        "- `POST /v1/tts-read`: Generate on-demand Google Cloud Neural2 / Chirp 3 audio playback.",
        "- `POST /v1/enduser/wallet/topup`: Server-to-server seeker credit sync after Razorpay/Stripe/IAP purchase.",
        "- `GET /v1/enduser/export` & `POST /v1/enduser/erase`: DPDP Act 2023 seeker data export and erasure endpoints.",
        f"- Privacy & DPDP Data Processing Notice: {CHAT_BASE}/privacy",
    ]

    if matrix:
        lines.extend(["", "## Credit Consumption Matrix"])
        for m in matrix:
            lines.append(f"- **{m.get('label', m.get('action_key'))}** (`{m.get('action_key')}`): {m.get('credits_cost', 0)} credits — {m.get('description', '')}")

    if packs:
        lines.extend(["", "## Active Credit Packs & Combined Bundles (INR)"])
        for p in packs:
            scope = p.get("product_scope", "chat")
            if scope == "combined":
                cr_txt = f"{p.get('api_credits', 0)} API + {p.get('chat_credits', 0)} Chat credits"
            elif scope == "api":
                cr_txt = f"{p.get('api_credits', 0)} API credits"
            else:
                cr_txt = f"{p.get('chat_credits', 0)} Chat & Voice credits"
            lines.append(f"- **{p.get('name', p.get('id'))}**: ₹{p.get('price_inr', 0)} — {cr_txt} ({p.get('validity_days', 365)}d)")

    if full:
        lines.extend([
            "",
            "## 2-Line Website Embed",
            "```html",
            "<div data-astro-directory></div>",
            f'<script src="{CHAT_BASE}/sdk/astro-chat.js" data-astro-key="ask_YOUR_UNIFIED_KEY" data-floating="true"></script>',
            "```",
            "",
            "## Frequently Asked Questions",
        ])
        for q, a in CHAT_FAQS:
            lines.append(f"### {q}\n{a}\n")

    return "\n".join(lines).strip() + "\n"


def get_chat_page_seo(
    page: str,
    packs: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    packs = packs or []
    og_img = f"{CHAT_BASE}/static/img/og-chat-saas.png"

    org = {
        "@type": "Organization",
        "@id": f"{MAIN_BASE}/#organization",
        "name": "MeraRashifal Technologies",
        "url": f"{MAIN_BASE}/",
        "logo": f"{MAIN_BASE}/static/img/logo.png",
        "sameAs": [f"{MAIN_BASE}/", f"{API_BASE}/", f"{CHAT_BASE}/"],
    }
    site = {
        "@type": "WebSite",
        "@id": f"{CHAT_BASE}/#website",
        "url": f"{CHAT_BASE}/",
        "name": "AstroAllAPI Chat & Voice SaaS",
        "publisher": {"@id": f"{MAIN_BASE}/#organization"},
    }

    if page == "docs":
        title = "Web SDK, WordPress Plugin & Mobile REST/SSE Docs — AstroAllAPI Chat"
        desc = "Integrate multi-astrologer Vedic AI text chat and Google Cloud TTS voice on HTML, React, Shopify, WordPress, Flutter, Android & iOS with one ask_ key."
        keywords = "astrology chat sdk, astrology voice api, sse chat api, wordpress astrology plugin, chat.astroallapi.com docs"
        canonical = f"{CHAT_BASE}/docs/api"
        graph = [
            org,
            site,
            {
                "@type": "TechArticle",
                "headline": title,
                "description": desc,
                "url": canonical,
                "author": {"@id": f"{MAIN_BASE}/#organization"},
            },
            {
                "@type": "BreadcrumbList",
                "itemListElement": [
                    {"@type": "ListItem", "position": 1, "name": "Platform", "item": f"{CHAT_BASE}/"},
                    {"@type": "ListItem", "position": 2, "name": "Web & Mobile APIs", "item": canonical},
                ],
            },
        ]
        faqs: List[Any] = []
    elif page == "privacy":
        title = "DPDP Privacy Notice & Data Processing Policy — Chat.AstroAllAPI.com"
        desc = "India DPDP Act 2023 compliance notice, B2B Data Processor obligations, seeker export/erasure endpoints, and Grievance Officer details for Chat.AstroAllAPI.com."
        keywords = "dpdp privacy notice, astroallapi chat privacy, data processing addendum, grievance officer"
        canonical = f"{CHAT_BASE}/privacy"
        graph = [
            org,
            site,
            {"@type": "WebPage", "url": canonical, "name": title, "description": desc},
        ]
        faqs: List[Any] = []
    else:
        title = "AstroAllAPI Chat — Multi-Astrologer AI Text & Google Voice SaaS"
        desc = "Launch branded AI astrologer personas with Hindi & English Google Cloud Chirp 3 voices, synced Vedic Kundli charts, 2-line web SDK, and REST + SSE mobile APIs."
        keywords = "ai astrologer chat saas, vedic astrology chatbot, astrology voice consultation api, wordpress astrologer chat plugin, astroallapi chat"
        canonical = f"{CHAT_BASE}/"
        offers = [
            {
                "@type": "Offer",
                "name": p.get("name", p.get("id")),
                "price": str(p.get("price_inr", 0)),
                "priceCurrency": "INR",
                "availability": "https://schema.org/InStock",
                "url": f"{CHAT_BASE}/",
            }
            for p in packs
        ]
        app_node: Dict[str, Any] = {
            "@type": "SoftwareApplication",
            "name": "Chat.AstroAllAPI.com",
            "applicationCategory": "BusinessApplication",
            "operatingSystem": "Web, WordPress, Android, iOS, REST API",
            "url": f"{CHAT_BASE}/",
            "description": desc,
            "publisher": {"@id": f"{MAIN_BASE}/#organization"},
        }
        if offers:
            app_node["offers"] = offers
        graph = [
            org,
            site,
            app_node,
            {
                "@type": "FAQPage",
                "mainEntity": [
                    {"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}}
                    for q, a in CHAT_FAQS
                ],
            },
        ]
        faqs = CHAT_FAQS

    return {
        "title": title,
        "description": desc,
        "keywords": keywords,
        "canonical_url": canonical,
        "robots_meta": "index, follow, max-image-preview:large, max-snippet:-1, max-video-preview:-1",
        "og_type": "website",
        "og_image": og_img,
        "og_image_alt": "Chat.AstroAllAPI.com — Multi-Astrologer AI Chat & Voice SaaS",
        "json_ld": json.dumps({"@context": "https://schema.org", "@graph": graph}, ensure_ascii=False),
        "faqs": faqs,
    }
