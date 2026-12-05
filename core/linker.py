import re
from typing import Any, Dict, List

from core.db import get_conn


def apply_tenant_links(tenant_id: str, markdown_text: str, max_links: int = 3) -> str:
    """Attach up to `max_links` contextual markdown links from tenant link rules without breaking existing links."""
    if not markdown_text:
        return markdown_text

    with get_conn() as conn:
        rules = conn.execute(
            "SELECT keywords, anchor_text, url FROM tenant_link_rules WHERE tenant_id=? AND active=1 ORDER BY id ASC",
            (tenant_id,),
        ).fetchall()

    if not rules:
        return markdown_text

    result = markdown_text
    used_urls = set()
    attached = 0

    for rule in rules:
        if attached >= max_links:
            break
        url = (rule["url"] or "").strip()
        if not url or url in used_urls or url in result:
            continue
        kw_list = [k.strip() for k in (rule["keywords"] or "").split(",") if k.strip()]
        for kw in kw_list:
            # Match bolded phrase **kw** or standalone word not already inside [...](...)
            pattern = re.compile(
                rf"(?<!\[)\*\*({re.escape(kw)})\*\*(?!\]\()|\b({re.escape(kw)})\b(?![^\[]*\]\()",
                re.I,
            )
            match = pattern.search(result)
            if match:
                anchor = match.group(1) or match.group(2)
                replacement = f"[{anchor}]({url})"
                result = result[: match.start()] + replacement + result[match.end() :]
                used_urls.add(url)
                attached += 1
                break

    return result


def match_tenant_cta_cards(
    tenant_id: str,
    user_message: str,
    reply_text: str,
    max_cards: int = 2,
) -> List[Dict[str, Any]]:
    """Return matching Product/Service CTA cards pointing back to tenant's website/app URLs."""
    with get_conn() as conn:
        cards = conn.execute(
            "SELECT id, trigger_keywords, title, subtitle, cta_label, target_url, badge FROM tenant_cta_cards WHERE tenant_id=? AND active=1 ORDER BY id ASC",
            (tenant_id,),
        ).fetchall()

    if not cards:
        return []

    haystack = f"{user_message} {reply_text}".lower()
    matched: List[Dict[str, Any]] = []
    for c in cards:
        kws = [k.strip().lower() for k in (c["trigger_keywords"] or "").split(",") if k.strip()]
        if not kws or any(k in haystack for k in kws):
            matched.append(
                {
                    "id": c["id"],
                    "title": c["title"],
                    "subtitle": c["subtitle"],
                    "cta_label": c["cta_label"],
                    "target_url": c["target_url"],
                    "badge": c["badge"] or "Recommended",
                }
            )
            if len(matched) >= max_cards:
                break
    return matched
