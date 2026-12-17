import json
import secrets
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException, status

import core.config as cfg
from core.db import get_conn

ACTION_TO_UNIFIED_KEY = {
    "text_chat": "chat_text",
    "deep_dive": "chat_detail",
    "tts_read": "chat_read_tts",
    "voice_chat": "chat_full_tts",
    "chart_fetch": "other_api",
}

ACTION_TO_BILLING_SETTING = {
    "text_chat": "credit_cost_chat_text",
    "deep_dive": "credit_cost_chat_detail",
    "tts_read": "credit_cost_chat_read_tts",
    "voice_chat": "credit_cost_chat_full_tts",
    "chart_fetch": "credit_cost_other_api",
}

UNIFIED_CAP_META = {
    "other_api": ("cap_used_api", "cap_pct_other_api", "wallet_api_only", "All Other API (100%)", 100.0),
    "chat_text": ("cap_used_chat_text", "cap_pct_chat_text", "wallet_chat_only", "Chat Text (50%)", 50.0),
    "chat_detail": ("cap_used_chat_detail", "cap_pct_chat_detail", "wallet_chat_only", "Chat Detail (50%)", 50.0),
    "chat_read_tts": ("cap_used_chat_tts", "cap_pct_chat_tts_combined", "wallet_chat_only", "Voice & TTS (12% Combined)", 12.0),
    "chat_full_tts": ("cap_used_chat_tts", "cap_pct_chat_tts_combined", "wallet_chat_only", "Voice & TTS (12% Combined)", 12.0),
}


def _unified_db_path() -> Optional[Path]:
    p = Path(str(cfg.ASTROALLAPI_DB_PATH or "").strip())
    return p if p.exists() and p.is_file() else None


def _is_unified_admin(user_row: sqlite3.Row) -> bool:
    em = (user_row["email"] if "email" in user_row.keys() else "") or ""
    em = em.strip().lower()
    if not em:
        return False
    admins = set(cfg.ADMIN_EMAILS or set()) | {"rashifalmera@gmail.com"}
    if em not in admins:
        return False
    ev = user_row["email_verified"] if "email_verified" in user_row.keys() else 1
    return bool(ev)


def _open_unified_wallet_conn(sso_user_id: Optional[str]) -> Optional[Tuple[sqlite3.Connection, sqlite3.Row]]:
    if not sso_user_id:
        return None
    db_file = _unified_db_path()
    if not db_file:
        return None
    conn = sqlite3.connect(str(db_file), timeout=10.0)
    conn.row_factory = sqlite3.Row
    try:
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
        if "wallet_aio" not in cols or "credit_balance" not in cols:
            conn.close()
            return None
        row = conn.execute("SELECT * FROM users WHERE id=?", (sso_user_id,)).fetchone()
        if not row:
            conn.close()
            return None
        return conn, row
    except Exception:
        conn.close()
        return None


def _unified_settings_map(uconn: sqlite3.Connection) -> Dict[str, float]:
    out = {
        "cap_pct_other_api": 100.0,
        "cap_pct_chat_text": 50.0,
        "cap_pct_chat_detail": 50.0,
        "cap_pct_chat_tts_combined": 12.0,
        "rollover_balance_pct": 50.0,
        "pause_keeps_rollover_safe": 1.0,
    }
    try:
        for r in uconn.execute("SELECT key, value FROM billing_settings").fetchall():
            if r["key"] in out or r["key"].startswith("credit_cost_"):
                try:
                    out[r["key"]] = float(r["value"])
                except (TypeError, ValueError):
                    pass
    except Exception:
        pass
    return out


def _settle_expired_cycle_if_needed(uconn: sqlite3.Connection, urow: sqlite3.Row, settings: Dict[str, float]) -> sqlite3.Row:
    rk = urow.keys()
    now_iso = datetime.now().isoformat()

    # 1) Strict 30-day Free Plan expiration (ZERO rollover in any case)
    f_exp = (urow["free_plan_expires_at"] or "").strip() if "free_plan_expires_at" in rk else ""
    f_set = (urow["free_settled_exp"] or "").strip() if "free_settled_exp" in rk else ""
    if f_exp and f_set != f_exp:
        try:
            f_dt = datetime.strptime(f_exp, "%Y-%m-%d").replace(hour=23, minute=59, second=59) if len(f_exp) == 10 else datetime.fromisoformat(f_exp.replace("Z", "+00:00")).replace(tzinfo=None)
        except Exception:
            f_dt = None
        if f_dt and f_dt < datetime.now():
            w_free = max(0.0, float(urow["wallet_free"] or 0.0)) if "wallet_free" in rk else 0.0
            w_roll = max(0.0, float(urow["wallet_rollover"] or 0.0))
            w_cyc = max(0.0, float(urow["wallet_cycle"] or 0.0))
            w_aio = max(0.0, float(urow["wallet_aio"] or 0.0))
            w_api = max(0.0, float(urow["wallet_api_only"] or 0.0))
            w_pdf = max(0.0, float(urow["wallet_pdf_only"] or 0.0))
            w_chat = max(0.0, float(urow["wallet_chat_only"] or 0.0))
            new_gen = round(w_roll + w_cyc + w_aio, 2)
            new_bal = round(new_gen + w_api + w_pdf + w_chat, 2)
            if new_gen <= 0.01:
                uconn.execute(
                    """
                    UPDATE users
                    SET wallet_free=0.0, free_settled_exp=?, credit_balance=?,
                        cap_budget_base=0.0, cap_used_api=0.0, cap_used_pdf=0.0,
                        cap_used_chat_text=0.0, cap_used_chat_detail=0.0, cap_used_chat_tts=0.0
                    WHERE id=?
                    """,
                    (f_exp, new_bal, urow["id"]),
                )
            else:
                uconn.execute(
                    "UPDATE users SET wallet_free=0.0, free_settled_exp=?, credit_balance=?, cap_budget_base=? WHERE id=?",
                    (f_exp, new_bal, new_gen, urow["id"]),
                )
            if w_free > 0:
                uconn.execute(
                    """
                    INSERT INTO ledger_entries (user_id, entry_type, category, amount, balance_after, description, reference_id, created_at)
                    VALUES (?, 'CYCLE_SETTLE', 'FREE_EXPIRED', ?, ?, ?, ?, ?)
                    """,
                    (urow["id"], -w_free, new_bal, f"Free Plan expired ({f_exp}): {int(w_free):,} unused credits expired (0 rollover).", f"FREE-{f_exp}", now_iso),
                )
            urow = uconn.execute("SELECT * FROM users WHERE id=?", (urow["id"],)).fetchone()

    exp_str = (urow["plan_expires_at"] or "").strip()
    if not exp_str or (urow["cycle_settled_exp"] or "").strip() == exp_str:
        return urow
    try:
        if len(exp_str) == 10:
            exp_dt = datetime.strptime(exp_str, "%Y-%m-%d").replace(hour=23, minute=59, second=59)
        else:
            exp_dt = datetime.fromisoformat(exp_str.replace("Z", "+00:00")).replace(tzinfo=None)
    except Exception:
        return urow
    if exp_dt >= datetime.now():
        return urow

    roll_pct = max(0.0, min(100.0, float(settings.get("rollover_balance_pct", 50.0))))
    keep_safe = bool(int(settings.get("pause_keeps_rollover_safe", 1)))
    w_free = max(0.0, float(urow["wallet_free"] or 0.0)) if "wallet_free" in rk else 0.0
    w_roll = max(0.0, float(urow["wallet_rollover"] or 0.0))
    w_cyc = max(0.0, float(urow["wallet_cycle"] or 0.0))
    w_aio = max(0.0, float(urow["wallet_aio"] or 0.0))
    w_api = max(0.0, float(urow["wallet_api_only"] or 0.0))
    w_pdf = max(0.0, float(urow["wallet_pdf_only"] or 0.0))
    w_chat = max(0.0, float(urow["wallet_chat_only"] or 0.0))
    curr_vault = max(0.0, float(urow["rollover_vault"] or 0.0))
    is_free_plan = (urow["plan_id"] or "free").strip().lower() == "free"

    cycle_unspent = round(w_roll + w_cyc, 2)
    earned_vault = 0.0 if is_free_plan else (round(cycle_unspent * (roll_pct / 100.0), 0) if (keep_safe and cycle_unspent > 0) else 0.0)
    expired_amt = round(max(0.0, cycle_unspent - earned_vault), 2)
    new_vault = round(curr_vault + earned_vault, 2)
    new_spendable = round(w_free + w_aio + w_api + w_pdf + w_chat, 2)

    uconn.execute(
        """
        UPDATE users
        SET wallet_rollover=0.0, wallet_cycle=0.0, rollover_vault=?, credit_balance=?, plan_id='free',
            cap_budget_base=?, cap_used_api=0.0, cap_used_pdf=0.0,
            cap_used_chat_text=0.0, cap_used_chat_detail=0.0, cap_used_chat_tts=0.0, cycle_settled_exp=?
        WHERE id=?
        """,
        (new_vault, new_spendable, round(w_free + w_aio, 2), exp_str, urow["id"]),
    )
    if cycle_unspent > 0:
        uconn.execute(
            """
            INSERT INTO ledger_entries (user_id, entry_type, category, amount, balance_after, description, reference_id, created_at)
            VALUES (?, 'CYCLE_SETTLE', ?, ?, ?, ?, ?, ?)
            """,
            (
                urow["id"],
                "FREE_EXPIRED" if is_free_plan else "ROLLOVER_VAULT",
                -expired_amt,
                new_spendable,
                f"Free cycle expired ({exp_str}): 0 rollover." if is_free_plan else f"Cycle expired ({exp_str}): {int(earned_vault):,} credits parked safely in Rollover Vault; {int(expired_amt):,} non-rollover closed.",
                f"CYC-{exp_str}",
                now_iso,
            ),
        )
    return uconn.execute("SELECT * FROM users WHERE id=?", (urow["id"],)).fetchone()


def _eval_unified_deduction(urow: sqlite3.Row, action_key: str, cost: int, settings: Dict[str, float]) -> Dict[str, Any]:
    skey = ACTION_TO_UNIFIED_KEY.get(action_key, "chat_text")
    cap_col, cap_pct_key, scoped_col, cap_label, def_cap_pct = UNIFIED_CAP_META[skey]

    w_free = max(0.0, float(urow["wallet_free"] or 0.0)) if "wallet_free" in urow.keys() else 0.0
    w_roll = max(0.0, float(urow["wallet_rollover"] or 0.0))
    w_cyc = max(0.0, float(urow["wallet_cycle"] or 0.0))
    w_aio = max(0.0, float(urow["wallet_aio"] or 0.0))
    if not int(urow["wallet_migrated"] or 0):
        w_aio = max(0.0, float(urow["credit_balance"] or 0.0))
    w_scoped = max(0.0, float(urow[scoped_col] or 0.0))

    general_avail = w_free + w_roll + w_cyc + w_aio
    cap_pct = float(settings.get(cap_pct_key, def_cap_pct))
    cap_base = max(float(urow["cap_budget_base"] or 0.0), general_avail)
    cap_used = max(0.0, float(urow[cap_col] or 0.0))
    cap_limit = cap_base * (cap_pct / 100.0)
    cap_headroom = max(0.0, round(cap_limit - cap_used + 1e-6, 4))

    general_usable = min(general_avail, cap_headroom) if cost > 0 else general_avail
    total_usable = general_usable + w_scoped

    if cost > 0 and total_usable + 1e-6 < cost:
        total_wallet = round(
            w_free + w_roll + w_cyc + w_aio + float(urow["wallet_api_only"] or 0.0) + float(urow["wallet_pdf_only"] or 0.0) + float(urow["wallet_chat_only"] or 0.0),
            2,
        )
        if general_avail >= cost and cap_headroom < cost:
            msg = (
                f"{cap_label} cap reached on your plan/All-In-One credits ({int(cap_used):,}/{int(cap_limit):,} used). "
                f"Top up with 'Only Chat API Top Up' (100% Uncapped Voice & TTS) at https://astroallapi.com/pricing."
            )
            code = "SERVICE_CAP_REACHED"
        elif total_wallet >= cost and w_scoped < cost:
            msg = (
                f"Your remaining {int(total_wallet):,} credits are locked to API/PDF packs. "
                f"Purchase 'Only Chat API Top Up' or 'All In One Top Up' at https://astroallapi.com/pricing."
            )
            code = "SCOPE_LOCKED"
        else:
            msg = (
                f"Insufficient credits for {action_key} ({int(total_usable)} usable, {cost} required). "
                f"Recharge at https://astroallapi.com/pricing."
            )
            code = "INSUFFICIENT_CREDITS"
        return {"allowed": False, "code": code, "error": msg, "usable": total_usable}

    rem = float(cost)
    gen_take = min(rem, general_usable)
    rem -= gen_take
    scoped_take = min(rem, w_scoped)

    g_rem = gen_take
    t_free = min(g_rem, w_free)
    g_rem -= t_free
    t_roll = min(g_rem, w_roll)
    g_rem -= t_roll
    t_cyc = min(g_rem, w_cyc)
    g_rem -= t_cyc
    t_aio = min(g_rem, w_aio)

    chat_usable_after_est = max(0, int(round((general_avail - gen_take) + ((w_scoped - scoped_take) if scoped_col == "wallet_chat_only" else float(urow["wallet_chat_only"] or 0.0)))))
    return {
        "allowed": True,
        "cap_col": cap_col,
        "scoped_col": scoped_col,
        "take_free": round(t_free, 2),
        "take_rollover": round(t_roll, 2),
        "take_cycle": round(t_cyc, 2),
        "take_aio": round(t_aio, 2),
        "take_scoped": round(scoped_take, 2),
        "gen_taken": round(gen_take, 2),
        "chat_usable_after": chat_usable_after_est,
    }


def _unified_chat_spendable_from_row(urow: sqlite3.Row, settings: Dict[str, float]) -> int:
    w_free = max(0.0, float(urow["wallet_free"] or 0.0)) if "wallet_free" in urow.keys() else 0.0
    w_roll = max(0.0, float(urow["wallet_rollover"] or 0.0))
    w_cyc = max(0.0, float(urow["wallet_cycle"] or 0.0))
    w_aio = max(0.0, float(urow["wallet_aio"] or 0.0))
    w_chat = max(0.0, float(urow["wallet_chat_only"] or 0.0))
    gen = w_free + w_roll + w_cyc + w_aio
    cap_base = max(float(urow["cap_budget_base"] or 0.0), gen)
    txt_rem = max(0.0, cap_base * (float(settings.get("cap_pct_chat_text", 50.0)) / 100.0) - float(urow["cap_used_chat_text"] or 0.0))
    det_rem = max(0.0, cap_base * (float(settings.get("cap_pct_chat_detail", 50.0)) / 100.0) - float(urow["cap_used_chat_detail"] or 0.0))
    tts_rem = max(0.0, cap_base * (float(settings.get("cap_pct_chat_tts_combined", 12.0)) / 100.0) - float(urow["cap_used_chat_tts"] or 0.0))
    gen_chat = min(gen, txt_rem + det_rem + tts_rem)
    return max(0, int(round(gen_chat + w_chat)))


def get_unified_wallet_info_for_tenant(tenant: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    pair = _open_unified_wallet_conn(tenant.get("sso_user_id"))
    if not pair:
        return None
    uconn, urow = pair
    try:
        settings = _unified_settings_map(uconn)
        uconn.execute("BEGIN IMMEDIATE")
        urow = _settle_expired_cycle_if_needed(uconn, urow, settings)
        uconn.commit()
        chat_est = _unified_chat_spendable_from_row(urow, settings)
        d = dict(urow)
        w_gen = round(float(d.get("wallet_rollover") or 0) + float(d.get("wallet_cycle") or 0) + float(d.get("wallet_aio") or 0), 2)
        cap_base = max(float(d.get("cap_budget_base") or 0), w_gen)
        return {
            "total_balance": round(float(d.get("credit_balance") or 0), 2),
            "chat_spendable": chat_est,
            "wallet_rollover": round(float(d.get("wallet_rollover") or 0), 2),
            "wallet_cycle": round(float(d.get("wallet_cycle") or 0), 2),
            "wallet_aio": round(float(d.get("wallet_aio") or 0), 2),
            "wallet_chat_only": round(float(d.get("wallet_chat_only") or 0), 2),
            "wallet_api_only": round(float(d.get("wallet_api_only") or 0), 2),
            "wallet_pdf_only": round(float(d.get("wallet_pdf_only") or 0), 2),
            "rollover_vault": round(float(d.get("rollover_vault") or 0), 2),
            "tts_used": round(float(d.get("cap_used_chat_tts") or 0), 2),
            "tts_limit": round(cap_base * (float(settings.get("cap_pct_chat_tts_combined", 12.0)) / 100.0), 2),
            "is_admin": _is_unified_admin(urow),
        }
    finally:
        uconn.close()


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
    synced_settings: Dict[str, str] = {}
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
                if action_key in ACTION_TO_BILLING_SETTING:
                    synced_settings[ACTION_TO_BILLING_SETTING[action_key]] = str(cost)
        conn.commit()

    # Sync changes cleanly back into AstroAllAPI's billing_settings if present
    db_file = _unified_db_path()
    if db_file and synced_settings:
        try:
            uc = sqlite3.connect(str(db_file), timeout=5.0)
            try:
                has_bs = uc.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='billing_settings'").fetchone()
                if has_bs:
                    for k, v in synced_settings.items():
                        uc.execute(
                            "INSERT INTO billing_settings (key, value, updated_at) VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                            (k, v, now),
                        )
                    uc.commit()
            finally:
                uc.close()
        except Exception:
            pass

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
    Load unified billing packages from AstroAllAPI's `billing_catalog` table
    so both portals showcase the exact Sheet pricing SKUs.
    """
    db_file = _unified_db_path()
    if db_file:
        try:
            conn = sqlite3.connect(f"file:{db_file.as_posix()}?mode=ro", uri=True, timeout=5.0)
            conn.row_factory = sqlite3.Row
            try:
                cols = {r["name"] for r in conn.execute("PRAGMA table_info(billing_catalog)").fetchall()}
                if "product_scope" in cols and "chat_credits" in cols:
                    scopes = (
                        ("'combined'", "'chat_only'", "'chat'", "'api_only'", "'api'", "'pdf_only'")
                        if include_api_only
                        else ("'combined'", "'chat_only'", "'chat'")
                    )
                    rows = conn.execute(
                        f"""
                        SELECT * FROM billing_catalog
                        WHERE active=1 AND price_inr > 0 AND product_scope IN ({','.join(scopes)})
                        ORDER BY sort_order ASC, price_inr ASC
                        """
                    ).fetchall()
                    if rows:
                        out = []
                        for r in rows:
                            sc = (r["product_scope"] or "combined").lower()
                            total_cr = int(r["credits"] or 0) or int(r["chat_credits"] or 0)
                            q_txt = int(r["quota_chat_text_credits"] or 0) if "quota_chat_text_credits" in cols else 0
                            q_voice = int(r["quota_chat_voice_credits"] or 0) if "quota_chat_voice_credits" in cols else 0
                            if q_txt == 0 and total_cr > 0:
                                q_txt = total_cr if sc in ("chat_only", "chat") else (int(round(total_cr * 0.5)) if sc in ("combined", "all_in_one") else 0)
                            if q_voice == 0 and total_cr > 0:
                                q_voice = total_cr if sc in ("chat_only", "chat") else (int(round(total_cr * 0.12)) if sc in ("combined", "all_in_one") else 0)
                            out.append(
                                {
                                    "id": r["id"],
                                    "kind": r["kind"],
                                    "name": r["name"],
                                    "product_scope": sc,
                                    "api_credits": total_cr if sc not in ("chat_only", "chat") else 0,
                                    "chat_credits": total_cr if sc in ("combined", "chat_only", "chat") else int(r["chat_credits"] or 0),
                                    "quota_chat_text_credits": q_txt,
                                    "quota_chat_voice_credits": q_voice,
                                    "credits": total_cr,
                                    "price_inr": float(r["price_inr"] or 0.0),
                                    "price_usd": round(float(r["price_inr"] or 0.0) / 100.0, 2),
                                    "validity_days": int(r["validity_days"] or 0),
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
                "product_scope": "chat_only",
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
    """Verify cumulative/unified credits cover the live matrix rate & caps."""
    cost = get_action_cost(action_key)
    with get_conn() as conn:
        row = conn.execute(
            "SELECT cumulative_credits, credits_expires_at, is_active, sso_user_id FROM tenants WHERE id=?",
            (tenant_id,),
        ).fetchone()
    if not row or not row["is_active"]:
        raise HTTPException(status_code=403, detail={"status": 403, "error": "Tenant account inactive."})

    # Prefer unified multi-bucket users.db wallet when linked to an AstroAllAPI account
    pair = _open_unified_wallet_conn(row["sso_user_id"])
    if pair:
        uconn, urow = pair
        try:
            if _is_unified_admin(urow):
                return 0
            settings = _unified_settings_map(uconn)
            uconn.execute("BEGIN IMMEDIATE")
            urow = _settle_expired_cycle_if_needed(uconn, urow, settings)
            uconn.commit()
            ev = _eval_unified_deduction(urow, action_key, cost, settings)
            if not ev["allowed"]:
                raise HTTPException(
                    status_code=status.HTTP_402_PAYMENT_REQUIRED,
                    detail={"status": 402, "code": ev["code"], "error": ev["error"]},
                )
            return cost
        finally:
            uconn.close()

    if row["credits_expires_at"]:
        try:
            if datetime.fromisoformat(row["credits_expires_at"]) < datetime.now():
                raise HTTPException(
                    status_code=status.HTTP_402_PAYMENT_REQUIRED,
                    detail={"status": 402, "error": "Tenant cumulative credit pack has expired. Please recharge on astroallapi.com/pricing."},
                )
        except ValueError:
            pass
    if int(row["cumulative_credits"]) < cost:
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail={
                "status": 402,
                "error": f"Insufficient cumulative platform credits ({row['cumulative_credits']} left, {cost} required for {action_key}). Recharge at https://astroallapi.com/pricing.",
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
    """Atomically deduct credits from unified users.db wallet (or standalone tenant wallet) using dynamic rate."""
    cost = get_action_cost(action_key)
    now = datetime.now().isoformat()

    with get_conn() as conn:
        row = conn.execute(
            "SELECT cumulative_credits, credits_expires_at, sso_user_id FROM tenants WHERE id=?",
            (tenant_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail={"status": 404, "error": "Tenant not found."})

        pair = _open_unified_wallet_conn(row["sso_user_id"])
        if pair:
            uconn, urow = pair
            try:
                if _is_unified_admin(urow):
                    new_bal = _unified_chat_spendable_from_row(urow, _unified_settings_map(uconn))
                    conn.execute(
                        """
                        INSERT INTO platform_ledger (
                            id, tenant_id, entry_type, action_key, credits_delta, balance_after,
                            unit_rate_used, astrologer_slug, external_user_id, note, created_at
                        ) VALUES (?, ?, 'debit', ?, 0, ?, 0, ?, ?, ?, ?)
                        """,
                        (f"ldg_{secrets.token_hex(8)}", tenant_id, action_key, new_bal, astrologer_slug, external_user_id, "Admin exempt (0 cr)", now),
                    )
                    conn.commit()
                    return {"action_key": action_key, "deducted": 0, "balance_after": new_bal}

                settings = _unified_settings_map(uconn)
                uconn.execute("BEGIN IMMEDIATE")
                urow = uconn.execute("SELECT * FROM users WHERE id=?", (urow["id"],)).fetchone()
                urow = _settle_expired_cycle_if_needed(uconn, urow, settings)
                ev = _eval_unified_deduction(urow, action_key, cost, settings)
                if not ev["allowed"]:
                    uconn.commit()
                    raise HTTPException(
                        status_code=status.HTTP_402_PAYMENT_REQUIRED,
                        detail={"status": 402, "code": ev["code"], "error": ev["error"]},
                    )
                if cost > 0:
                    w_free_cur = max(0.0, float(urow["wallet_free"] or 0.0)) if "wallet_free" in urow.keys() else 0.0
                    new_free = max(0.0, round(w_free_cur - float(ev.get("take_free") or 0.0), 2))
                    new_roll = max(0.0, round(float(urow["wallet_rollover"] or 0.0) - ev["take_rollover"], 2))
                    new_cyc = max(0.0, round(float(urow["wallet_cycle"] or 0.0) - ev["take_cycle"], 2))
                    new_aio = max(0.0, round((float(urow["wallet_aio"] or 0.0) if int(urow["wallet_migrated"] or 0) else float(urow["credit_balance"] or 0.0)) - ev["take_aio"], 2))
                    scoped_col = ev["scoped_col"]
                    new_scoped = max(0.0, round(float(urow[scoped_col] or 0.0) - ev["take_scoped"], 2))
                    cap_col = ev["cap_col"]
                    new_cap_used = round(float(urow[cap_col] or 0.0) + ev["gen_taken"], 2)

                    w_api = new_scoped if scoped_col == "wallet_api_only" else max(0.0, float(urow["wallet_api_only"] or 0.0))
                    w_pdf = max(0.0, float(urow["wallet_pdf_only"] or 0.0))
                    w_chat = new_scoped if scoped_col == "wallet_chat_only" else max(0.0, float(urow["wallet_chat_only"] or 0.0))
                    new_total = round(new_free + new_roll + new_cyc + new_aio + w_api + w_pdf + w_chat, 2)

                    if "wallet_free" in urow.keys():
                        uconn.execute(
                            f"""
                            UPDATE users
                            SET credit_balance=?, wallet_free=?, wallet_rollover=?, wallet_cycle=?, wallet_aio=?,
                                {scoped_col}=?, {cap_col}=?, wallet_migrated=1, last_seen=?
                            WHERE id=?
                            """,
                            (new_total, new_free, new_roll, new_cyc, new_aio, new_scoped, new_cap_used, now, urow["id"]),
                        )
                    else:
                        uconn.execute(
                            f"""
                            UPDATE users
                            SET credit_balance=?, wallet_rollover=?, wallet_cycle=?, wallet_aio=?,
                                {scoped_col}=?, {cap_col}=?, wallet_migrated=1, last_seen=?
                            WHERE id=?
                            """,
                            (new_total, new_roll, new_cyc, new_aio, new_scoped, new_cap_used, now, urow["id"]),
                        )
                uconn.commit()
                updated_urow = uconn.execute("SELECT * FROM users WHERE id=?", (urow["id"],)).fetchone()
                chat_bal_after = _unified_chat_spendable_from_row(updated_urow, settings)
            finally:
                uconn.close()

            conn.execute(
                "UPDATE tenants SET cumulative_credits=?, updated_at=? WHERE id=?",
                (chat_bal_after, now, tenant_id),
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
                    chat_bal_after,
                    cost,
                    astrologer_slug,
                    external_user_id,
                    note or f"{action_key} unified deduction",
                    now,
                ),
            )
            conn.commit()
            return {"action_key": action_key, "deducted": cost, "balance_after": chat_bal_after}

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
