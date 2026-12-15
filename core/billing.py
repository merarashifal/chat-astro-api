import secrets
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import HTTPException, status

from core.config import ASTROALLAPI_DB_PATH
from core.db import get_conn


def get_consumption_matrix() -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT action_key, label, description, credits_cost, updated_at, updated_by FROM consumption_matrix ORDER BY rowid ASC"
        ).fetchall()
        return [dict(r) for r in rows]


def get_action_cost(action_key: str) -> int:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT credits_cost FROM consumption_matrix WHERE action_key=?",
            (action_key,),
        ).fetchone()
        if not row:
            raise HTTPException(
                status_code=500,
                detail={"status": 500, "error": f"Unknown billing action '{action_key}' in consumption matrix."},
            )
        return max(0, int(row["credits_cost"]))


def update_consumption_matrix(
    items: List[Dict[str, Any]], updated_by: str = "admin"
) -> List[Dict[str, Any]]:
    now = datetime.now().isoformat()
    with get_conn() as conn:
        for item in items:
            action_key = str(item.get("action_key", "")).strip()
            if not action_key:
                continue
            cost = max(0, int(item.get("credits_cost", 1)))
            label = str(item.get("label", "")).strip()
            desc = str(item.get("description", "")).strip()
            existing = conn.execute(
                "SELECT action_key FROM consumption_matrix WHERE action_key=?",
                (action_key,),
            ).fetchone()
            if existing:
                conn.execute(
                    """
                    UPDATE consumption_matrix
                    SET credits_cost=?,
                        label=COALESCE(NULLIF(?,''), label),
                        description=COALESCE(NULLIF(?,''), description),
                        updated_at=?,
                        updated_by=?
                    WHERE action_key=?
                    """,
                    (cost, label, desc, now, updated_by, action_key),
                )
        conn.commit()
    return get_consumption_matrix()


def list_packs(active_only: bool = False) -> List[Dict[str, Any]]:
    with get_conn() as conn:
        sql = "SELECT * FROM platform_packs"
        if active_only:
            sql += " WHERE active=1"
        sql += " ORDER BY sort_order ASC, credits ASC"
        return [dict(r) for r in conn.execute(sql).fetchall()]


def list_unified_catalog_packs(include_api_only: bool = False) -> List[Dict[str, Any]]:
    """
    Load unified billing packages (`chat` + `combined`, optionally `api`) directly from
    AstroAllAPI's `billing_catalog` table so both portals share one commercial package catalog.
    """
    db_file = Path(ASTROALLAPI_DB_PATH)
    if db_file.exists():
        try:
            conn = sqlite3.connect(f"file:{db_file.as_posix()}?mode=ro", uri=True, timeout=5.0)
            conn.row_factory = sqlite3.Row
            try:
                cols = {r["name"] for r in conn.execute("PRAGMA table_info(billing_catalog)").fetchall()}
                if "product_scope" in cols and "chat_credits" in cols:
                    scopes = ("'api'", "'chat'", "'combined'") if include_api_only else ("'chat'", "'combined'")
                    rows = conn.execute(
                        f"""
                        SELECT * FROM billing_catalog
                        WHERE active=1 AND price_inr > 0 AND product_scope IN ({','.join(scopes)})
                        ORDER BY CASE product_scope WHEN 'combined' THEN 0 WHEN 'chat' THEN 1 ELSE 2 END,
                                 sort_order ASC, price_inr ASC
                        """
                    ).fetchall()
                    if rows:
                        out = []
                        for r in rows:
                            out.append(
                                {
                                    "id": r["id"],
                                    "kind": r["kind"],
                                    "name": r["name"],
                                    "product_scope": r["product_scope"],
                                    "api_credits": int(r["credits"] or 0),
                                    "chat_credits": int(r["chat_credits"] or 0),
                                    "credits": int(r["chat_credits"] or 0) or int(r["credits"] or 0),
                                    "price_inr": float(r["price_inr"] or 0.0),
                                    "price_usd": round(float(r["price_inr"] or 0.0) / 83.0, 2),
                                    "validity_days": int(r["validity_days"] or 365),
                                    "badge": r["badge"] or "",
                                    "popular": bool(r["popular"]),
                                    "unified_checkout": True,
                                }
                            )
                        return out
            finally:
                conn.close()
        except Exception:
            pass

    fallback = []
    for p in list_packs(active_only=True):
        fallback.append(
            {
                "id": p["id"],
                "kind": "pack",
                "name": p["name"],
                "product_scope": "chat",
                "api_credits": 0,
                "chat_credits": int(p["credits"] or 0),
                "credits": int(p["credits"] or 0),
                "price_inr": float(p["price_inr"] or 0.0),
                "price_usd": float(p["price_usd"] or 0.0),
                "validity_days": int(p["validity_days"] or 365),
                "badge": p.get("badge") or "",
                "popular": False,
                "unified_checkout": False,
            }
        )
    return fallback


def upsert_pack(data: Dict[str, Any]) -> Dict[str, Any]:
    now = datetime.now().isoformat()
    pack_id = str(data.get("id") or f"pack_{secrets.token_hex(4)}").strip()
    name = str(data.get("name", "Custom Pack")).strip()
    credits = max(1, int(data.get("credits", 100)))
    price_inr = max(0.0, float(data.get("price_inr", 0.0)))
    price_usd = max(0.0, float(data.get("price_usd", 0.0)))
    validity_days = max(1, int(data.get("validity_days", 365)))
    badge = str(data.get("badge", "")).strip()
    active = 1 if data.get("active", True) else 0
    sort_order = int(data.get("sort_order", 10))

    with get_conn() as conn:
        existing = conn.execute("SELECT id FROM platform_packs WHERE id=?", (pack_id,)).fetchone()
        if existing:
            conn.execute(
                """
                UPDATE platform_packs
                SET name=?, credits=?, price_inr=?, price_usd=?, validity_days=?, badge=?, active=?, sort_order=?
                WHERE id=?
                """,
                (name, credits, price_inr, price_usd, validity_days, badge, active, sort_order, pack_id),
            )
        else:
            conn.execute(
                """
                INSERT INTO platform_packs (id, name, credits, price_inr, price_usd, validity_days, badge, active, sort_order, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (pack_id, name, credits, price_inr, price_usd, validity_days, badge, active, sort_order, now),
            )
        conn.commit()
        return dict(conn.execute("SELECT * FROM platform_packs WHERE id=?", (pack_id,)).fetchone())


def delete_pack(pack_id: str) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM platform_packs WHERE id=?", (pack_id,))
        conn.commit()
        return cur.rowcount > 0


def check_tenant_balance_sufficient(tenant_id: str, action_key: str) -> int:
    """Verify cumulative credits cover the live matrix rate and are not expired; returns unit cost."""
    cost = get_action_cost(action_key)
    with get_conn() as conn:
        row = conn.execute(
            "SELECT cumulative_credits, credits_expires_at, is_active FROM tenants WHERE id=?",
            (tenant_id,),
        ).fetchone()
    if not row or not row["is_active"]:
        raise HTTPException(status_code=403, detail={"status": 403, "error": "Tenant account inactive."})
    if row["credits_expires_at"]:
        try:
            if datetime.fromisoformat(row["credits_expires_at"]) < datetime.now():
                raise HTTPException(
                    status_code=status.HTTP_402_PAYMENT_REQUIRED,
                    detail={"status": 402, "error": "Tenant cumulative credit pack has expired. Please recharge on chat.astroallapi.com."},
                )
        except ValueError:
            pass
    if int(row["cumulative_credits"]) < cost:
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail={
                "status": 402,
                "error": f"Insufficient cumulative platform credits ({row['cumulative_credits']} left, {cost} required for {action_key}). Recharge at chat.astroallapi.com/dashboard.",
            },
        )
    return cost


def deduct_platform_credits(
    tenant_id: str,
    action_key: str,
    astrologer_slug: str = "",
    external_user_id: str = "",
    note: str = "",
) -> Dict[str, Any]:
    """Atomically deduct cumulative platform credits using the dynamic matrix rate."""
    cost = get_action_cost(action_key)
    now = datetime.now().isoformat()
    with get_conn() as conn:
        row = conn.execute(
            "SELECT cumulative_credits, credits_expires_at FROM tenants WHERE id=?",
            (tenant_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail={"status": 404, "error": "Tenant not found."})

        if row["credits_expires_at"]:
            try:
                if datetime.fromisoformat(row["credits_expires_at"]) < datetime.now():
                    raise HTTPException(
                        status_code=status.HTTP_402_PAYMENT_REQUIRED,
                        detail={"status": 402, "error": "Tenant cumulative credit pack expired."},
                    )
            except ValueError:
                pass

        if cost > 0:
            cur = conn.execute(
                """
                UPDATE tenants
                SET cumulative_credits = cumulative_credits - ?, updated_at = ?
                WHERE id = ? AND cumulative_credits >= ?
                """,
                (cost, now, tenant_id, cost),
            )
            if cur.rowcount == 0:
                raise HTTPException(
                    status_code=status.HTTP_402_PAYMENT_REQUIRED,
                    detail={
                        "status": 402,
                        "error": f"Insufficient cumulative credits for {action_key} (cost={cost}).",
                    },
                )

        new_bal = int(
            conn.execute("SELECT cumulative_credits FROM tenants WHERE id=?", (tenant_id,)).fetchone()[0]
        )
        conn.execute(
            """
            INSERT INTO platform_ledger (
                id, tenant_id, entry_type, action_key, credits_delta, balance_after,
                unit_rate_used, astrologer_slug, external_user_id, note, created_at
            ) VALUES (?, ?, 'debit', ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"ldg_{secrets.token_hex(8)}",
                tenant_id,
                action_key,
                -cost,
                new_bal,
                cost,
                astrologer_slug,
                external_user_id,
                note or f"{action_key} deduction",
                now,
            ),
        )
        conn.commit()
    return {"action_key": action_key, "deducted": cost, "balance_after": new_bal}


def purchase_pack_for_tenant(
    tenant_id: str,
    pack_id: str,
    payment_method: str = "Sandbox Instant Pay",
) -> Dict[str, Any]:
    now = datetime.now()
    now_iso = now.isoformat()
    with get_conn() as conn:
        pack = conn.execute("SELECT * FROM platform_packs WHERE id=? AND active=1", (pack_id,)).fetchone()
        if not pack:
            raise HTTPException(status_code=404, detail={"status": 404, "error": "Credit pack not found or inactive."})
        tenant = conn.execute("SELECT * FROM tenants WHERE id=?", (tenant_id,)).fetchone()
        if not tenant:
            raise HTTPException(status_code=404, detail={"status": 404, "error": "Tenant not found."})

        credits_add = int(pack["credits"])
        new_expiry = (now + timedelta(days=int(pack["validity_days"]))).isoformat()
        conn.execute(
            """
            UPDATE tenants
            SET cumulative_credits = cumulative_credits + ?,
                credits_expires_at = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (credits_add, new_expiry, now_iso, tenant_id),
        )
        new_bal = int(
            conn.execute("SELECT cumulative_credits FROM tenants WHERE id=?", (tenant_id,)).fetchone()[0]
        )
        inv_id = f"INV-{secrets.token_hex(4).upper()}"
        conn.execute(
            """
            INSERT INTO platform_ledger (
                id, tenant_id, entry_type, action_key, credits_delta, balance_after,
                unit_rate_used, note, created_at
            ) VALUES (?, ?, 'credit', 'pack_purchase', ?, ?, 0, ?, ?)
            """,
            (
                f"ldg_{secrets.token_hex(8)}",
                tenant_id,
                credits_add,
                new_bal,
                f"Purchased {pack['name']} (+{credits_add} cumulative credits, invoice {inv_id})",
                now_iso,
            ),
        )
        conn.execute(
            """
            INSERT INTO platform_invoices (
                id, tenant_id, pack_id, pack_name, credits_added, amount_inr, amount_usd, payment_method, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                inv_id,
                tenant_id,
                pack["id"],
                pack["name"],
                credits_add,
                pack["price_inr"],
                pack["price_usd"],
                payment_method,
                now_iso,
            ),
        )
        conn.commit()
    return {
        "invoice_id": inv_id,
        "pack_name": pack["name"],
        "credits_added": credits_add,
        "cumulative_credits": new_bal,
        "credits_expires_at": new_expiry,
    }


def admin_grant_credits(tenant_id: str, credits_delta: int, note: str = "Admin credit adjustment") -> int:
    now_iso = datetime.now().isoformat()
    with get_conn() as conn:
        tenant = conn.execute("SELECT cumulative_credits FROM tenants WHERE id=?", (tenant_id,)).fetchone()
        if not tenant:
            raise HTTPException(status_code=404, detail={"status": 404, "error": "Tenant not found."})
        new_bal = max(0, int(tenant["cumulative_credits"]) + int(credits_delta))
        conn.execute(
            "UPDATE tenants SET cumulative_credits=?, updated_at=? WHERE id=?",
            (new_bal, now_iso, tenant_id),
        )
        conn.execute(
            """
            INSERT INTO platform_ledger (
                id, tenant_id, entry_type, action_key, credits_delta, balance_after,
                unit_rate_used, note, created_at
            ) VALUES (?, ?, ?, 'admin_adjust', ?, ?, 0, ?, ?)
            """,
            (
                f"ldg_{secrets.token_hex(8)}",
                tenant_id,
                "credit" if credits_delta >= 0 else "debit",
                int(credits_delta),
                new_bal,
                note,
                now_iso,
            ),
        )
        conn.commit()
    return new_bal


def get_or_create_enduser_wallet(tenant_id: str, external_user_id: str, allow_free_quota: bool = True) -> int:
    now_iso = datetime.now().isoformat()
    with get_conn() as conn:
        row = conn.execute(
            "SELECT credits FROM end_user_wallets WHERE tenant_id=? AND external_user_id=?",
            (tenant_id, external_user_id),
        ).fetchone()
        if row:
            return int(row["credits"])
        t_row = conn.execute(
            "SELECT default_free_enduser_credits FROM tenants WHERE id=?",
            (tenant_id,),
        ).fetchone()
        initial = int(t_row["default_free_enduser_credits"]) if (t_row and allow_free_quota) else 0
        conn.execute(
            """
            INSERT INTO end_user_wallets (tenant_id, external_user_id, credits, free_quota_granted, updated_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (tenant_id, external_user_id, initial, 1 if allow_free_quota else 0, now_iso),
        )
        conn.commit()
        return initial


def adjust_enduser_wallet(tenant_id: str, external_user_id: str, delta: int) -> int:
    current = get_or_create_enduser_wallet(tenant_id, external_user_id, allow_free_quota=True)
    new_val = max(0, current + int(delta))
    now_iso = datetime.now().isoformat()
    with get_conn() as conn:
        conn.execute(
            "UPDATE end_user_wallets SET credits=?, updated_at=? WHERE tenant_id=? AND external_user_id=?",
            (new_val, now_iso, tenant_id, external_user_id),
        )
        conn.commit()
    return new_val


def deduct_enduser_credits(tenant_id: str, external_user_id: str, amount: int, allow_free_quota: bool = True) -> int:
    cost = max(0, int(amount))
    get_or_create_enduser_wallet(tenant_id, external_user_id, allow_free_quota=allow_free_quota)
    now_iso = datetime.now().isoformat()
    with get_conn() as conn:
        if cost > 0:
            cur = conn.execute(
                """
                UPDATE end_user_wallets
                SET credits = credits - ?, updated_at = ?
                WHERE tenant_id = ? AND external_user_id = ? AND credits >= ?
                """,
                (cost, now_iso, tenant_id, external_user_id, cost),
            )
            if cur.rowcount == 0:
                row = conn.execute(
                    "SELECT credits FROM end_user_wallets WHERE tenant_id=? AND external_user_id=?",
                    (tenant_id, external_user_id),
                ).fetchone()
                bal = int(row["credits"]) if row else 0
                raise HTTPException(
                    status_code=status.HTTP_402_PAYMENT_REQUIRED,
                    detail={
                        "status": 402,
                        "code": "ENDUSER_INSUFFICIENT_CREDITS",
                        "error": f"Insufficient seeker credits ({bal} left, {cost} required).",
                        "enduser_credits": bal,
                        "required_credits": cost,
                    },
                )
        row = conn.execute(
            "SELECT credits FROM end_user_wallets WHERE tenant_id=? AND external_user_id=?",
            (tenant_id, external_user_id),
        ).fetchone()
        conn.commit()
        return int(row["credits"]) if row else 0
