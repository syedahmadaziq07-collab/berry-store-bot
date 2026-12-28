"""
Telegram Store Bot — Stable Version for Replit
Run: python bot.py
"""

BOT_BUILD = "coistr-start-fix-v3"

import os
import sys
import time
import random
import logging
import threading
import asyncio
import json
import hmac
import re
import urllib.error
import urllib.request
from types import SimpleNamespace
from datetime import datetime, timedelta, timezone, time as dt_time
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo
from dotenv import load_dotenv

load_dotenv()

# ─── Startup safety ───────────────────────────────────────────────────────────
# PRODUCTION FIX (owner directive): the previous import-time block called
# Telegram /close and deleteWebhook with pending updates dropped on EVERY
# start, silently discarding queued customer messages and printing raw API
# errors (which can embed the token). Removed entirely: webhook cleanup now
# happens once inside main() with drop_pending_updates=False, preserving
# every queued customer update. Nothing runs at import time.

# ─── Logging Setup ────────────────────────────────────────────────────────────
# Logs to console AND to bot.log file for debugging

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler("bot.log", encoding="utf-8"),
    ],
)
log = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

# ─── Load Environment Variables ───────────────────────────────────────────────

def _get_env(key: str, fallback: str = "") -> str:
    """Get env var, strip whitespace, return fallback if empty."""
    return (os.getenv(key) or fallback).strip()

BOT_TOKEN    = _get_env("BOT_TOKEN") or _get_env("TOKEN") or _get_env("TELEGRAM_BOT_TOKEN")
SUPABASE_URL         = _get_env("SUPABASE_URL").rstrip("/")
SUPABASE_KEY         = _get_env("SUPABASE_KEY")
SUPABASE_SERVICE_KEY = _get_env("SUPABASE_SERVICE_KEY")
ADMIN_ID     = 0
MASTER_ADMIN_ID = int(_get_env("MASTER_ADMIN_ID", "0"))
REQUIRED_CHANNEL     = "@berrystorrel"
REQUIRED_CHANNEL_URL = "https://t.me/berrystorrel"
PORT         = int(_get_env("PORT", "5000"))
DASHBOARD_ADMIN_SECRET = _get_env("DASHBOARD_ADMIN_SECRET")
BASE_DIR            = os.path.dirname(os.path.abspath(__file__))
PRODUCTS_CACHE_FILE = os.path.join(BASE_DIR, "products_cache.json")
TENANT_ID           = _get_env("TENANT_ID")

TENANT_TABLES = {"berry_support_sessions", "products", "product_variants", "orders", "credentials", "users", "bot_settings", "push_subscriptions", "rental_payments", "points", "ai_wallets", "ai_wallet_transactions"}

def _ensure_tenant_filter(table: str, params: str = "") -> str:
    if TENANT_ID and table in TENANT_TABLES:
        tenant_param = f"tenant_id=eq.{TENANT_ID}"
        if params:
            if not re.search(r'(^|&)tenant_id=', params):
                return f"{tenant_param}&{params}"
        else:
            return tenant_param
    return params

def _ensure_tenant_data(data: dict) -> dict:
    if TENANT_ID and not data.get("tenant_id"):
        d = dict(data)
        d["tenant_id"] = TENANT_ID
        return d
    return data

def require_tenant_id() -> bool:
    return bool(TENANT_ID)

def is_admin_user(user_id: int) -> bool:
    return user_id == ADMIN_ID

def is_tenant_active() -> bool:
    if not TENANT_ID:
        return False
    try:
        rows = sb_get("tenants", f"select=id,status,rent_end&id=eq.{TENANT_ID}&limit=1")
        if not rows:
            return False
        t = rows[0]
        if t.get("status") != "active":
            return False
        rent_end = t.get("rent_end")
        if rent_end:
            from datetime import datetime, timezone
            end = datetime.fromisoformat(rent_end.replace("Z", "+00:00"))
            if end < datetime.now(timezone.utc):
                return False
        return True
    except Exception as exc:
        log.warning(f"Tenant check failed: {_safe_error(exc)}")
        return True

async def _block_if_expired(update, context) -> bool:
    user = update.effective_user
    update_id = getattr(update, "update_id", None)
    # Several menu handlers guard the same update. Reuse its successful check,
    # but always revalidate on the next update (including paid actions).
    already_checked = (update_id is not None and
                       context.user_data.get("_tenant_ok_update_id") == update_id)
    tenant_active = already_checked or await asyncio.to_thread(is_tenant_active)
    if not tenant_active:
        if user.id == ADMIN_ID:
            msg = "⚠️ Your bot rental has expired. Please renew to continue using the bot."
        else:
            msg = "⚠️ Shop is currently unavailable. The store owner's bot rental has expired."
        try:
            if update.callback_query:
                await update.callback_query.edit_message_text(msg)
            elif update.message:
                await update.message.reply_text(msg)
        except Exception:
            pass
        return True
    if update_id is not None:
        context.user_data["_tenant_ok_update_id"] = update_id
    return False

def _redact(text: object) -> str:
    value = str(text)
    for secret in (BOT_TOKEN, SUPABASE_KEY, SUPABASE_SERVICE_KEY, DASHBOARD_ADMIN_SECRET):
        if secret:
            value = value.replace(secret, "[REDACTED]")
    return value[:500]

def _safe_error(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {_redact(exc)}"

try:
    ADMIN_ID = int(_get_env("ADMIN_ID", "0"))
except ValueError:
    log.warning("ADMIN_ID bukan nombor — ditetapkan kepada 0")

TESTIMONIALS_CHANNEL_ID   = -1003850553745
TESTIMONIALS_CHANNEL_ID_2 = -1003831715755
_bot_settings:   dict         = {}


def _channel_announcements_enabled() -> bool:
    """Fail closed if private ledger or explicit channel release flag is absent."""
    return bool(_get_env("BERRY_CHANNEL_ANNOUNCEMENTS_ENABLED") == "true"
                and TENANT_ID and SUPABASE_URL and SUPABASE_SERVICE_KEY)


async def _announce_channel_event(context, kind: str, event_id: str, text: str):
    if not _channel_announcements_enabled():
        return
    from berry_channel_announcements import AnnouncementLedger, announce_async
    ledger = None
    try:
        ledger = AnnouncementLedger(SUPABASE_URL, SUPABASE_SERVICE_KEY, TENANT_ID)
        await announce_async(
            context.bot, ledger, kind=kind, event_id=str(event_id), text=text,
            channel_ids=(TESTIMONIALS_CHANNEL_ID, TESTIMONIALS_CHANNEL_ID_2))
    except Exception as exc:
        log.warning("[CHANNEL] %s announcement unavailable: %s",
                    kind, type(exc).__name__)
    finally:
        if ledger is not None:
            ledger.close()


async def _announce_turnitin_delivered(context, order_id: str, delivery: dict):
    """Only called after Telegram delivered the PDF AND the DB confirmed it."""
    await _send_post_order_support(context, int(delivery["user_id"]))
    from berry_channel_announcements import delivery_text
    name = delivery.get("product_name") or (
        "Turnitin Similarity Check" if delivery.get("plan") == "similarity"
        else "Turnitin AI Writing Check")
    text = delivery_text(
        buyer=delivery.get("username"), product=name,
        quantity=delivery.get("quantity", 1), total=delivery.get("total_sold"))
    await _announce_channel_event(context, "turnitin", order_id, text)

# ─── Startup Check ────────────────────────────────────────────────────────────

log.info("=" * 50)
log.info(f"BOT_TOKEN    : {'✅ set' if BOT_TOKEN else '❌ MISSING'}")
log.info(f"SUPABASE_URL : {'✅ ' + SUPABASE_URL[:35] if SUPABASE_URL else '❌ MISSING'}")
log.info(f"SUPABASE_KEY : {'✅ set (len=' + str(len(SUPABASE_KEY)) + ')' if SUPABASE_KEY else '❌ MISSING'}")
log.info(f"SUPABASE_SERVICE_KEY : {'✅ set (len=' + str(len(SUPABASE_SERVICE_KEY)) + ')' if SUPABASE_SERVICE_KEY else '⚠️ NOT SET — admin writes will use anon key'}")
log.info(f"ADMIN_ID     : {ADMIN_ID if ADMIN_ID else '❌ MISSING'}")
log.info(f"MASTER_ADMIN_ID: {MASTER_ADMIN_ID if MASTER_ADMIN_ID else '❌ NOT SET'}")
log.info(f"TENANT_ID    : {'✅ ' + TENANT_ID[:20] if TENANT_ID else '❌ MISSING'}")
log.info(f"REQUIRED_CHANNEL: {REQUIRED_CHANNEL if REQUIRED_CHANNEL else '❌ NOT SET'}")
log.info(f"[BOT_BUILD] {BOT_BUILD}")
# NOTE: Tenant validity check moved into _log_tenant_info() called from
# build_app() — do NOT call sb_get here, it's not defined yet.
log.info("=" * 50)

if not BOT_TOKEN:
    log.warning("BOT_TOKEN tidak ditetapkan. Flask server akan berjalan, tetapi bot Telegram tidak aktif.")
    log.warning("Set BOT_TOKEN dalam Replit Secrets untuk mengaktifkan bot.")

def _validate_telegram_token() -> bool:
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/getMe"
    request = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            payload = json.loads(response.read().decode("utf-8"))
        bot = payload.get("result") or {}
        username = bot.get("username") or "unknown"
        log.info(f"Telegram token ✅ valid for @{username}")
        return True
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            log.critical("Telegram token rejected by Telegram API. Update the TELEGRAM_BOT_TOKEN secret, then restart the workflow.")
            return False
        log.warning(f"Telegram token precheck HTTP error code={exc.code}; polling will still try to start.")
        return True
    except Exception as exc:
        log.warning(f"Telegram token precheck skipped due to network/error: {_safe_error(exc)}")
        return True

# Validate Supabase config
_supabase_ready = False
log.info(f"[SUPABASE] SUPABASE_URL set={bool(SUPABASE_URL)} value_prefix={SUPABASE_URL[:30]!r}")
log.info(f"[SUPABASE] SUPABASE_KEY set={bool(SUPABASE_KEY)} len={len(SUPABASE_KEY)} starts_with_eyJ={SUPABASE_KEY.startswith('eyJ')}")
if SUPABASE_URL and SUPABASE_KEY:
    if not SUPABASE_URL.startswith("https://"):
        log.warning(f"[SUPABASE] ❌ SUPABASE_URL mesti bermula 'https://' — got: {SUPABASE_URL[:40]!r}")
        SUPABASE_URL = ""
    elif not SUPABASE_KEY.startswith("eyJ"):
        log.warning(f"[SUPABASE] ❌ SUPABASE_KEY tidak bermula 'eyJ' (len={len(SUPABASE_KEY)}) — guna anon/public key dari Supabase dashboard")
        SUPABASE_KEY = ""
    elif len(SUPABASE_KEY) <= 100:
        log.warning(f"[SUPABASE] ❌ SUPABASE_KEY terlalu pendek len={len(SUPABASE_KEY)} — pastikan key penuh disalin")
        SUPABASE_KEY = ""
    else:
        _supabase_ready = True
        log.info("[SUPABASE] ✅ URL dan KEY lulus semakan format")
else:
    missing = []
    if not SUPABASE_URL: missing.append("SUPABASE_URL")
    if not SUPABASE_KEY: missing.append("SUPABASE_KEY")
    log.warning(f"[SUPABASE] ❌ Supabase tidak dikonfigurasi — pemboleh ubah hilang: {', '.join(missing)}")
log.info(f"[SUPABASE] _supabase_ready={_supabase_ready}")

# ─── Supabase REST Helpers (direct httpx, no library) ────────────────────────

import httpx as _httpx
import atexit as _atexit

# HTTPX's top-level get() opens a new TCP/TLS connection for every request.
# One thread-safe, bounded read pool keeps connections warm across menu steps.
# Request-specific auth headers are still passed explicitly (never stored here).
_sb_read_client = _httpx.Client(
    timeout=15,
    limits=_httpx.Limits(max_connections=20, max_keepalive_connections=10,
                         keepalive_expiry=30.0),
)
_atexit.register(_sb_read_client.close)

_products_cache      = {"data": [], "updated_at": 0.0}
_products_cache_data = {"products": [], "variants": [], "timestamp": 0}
CACHE_TTL            = 60  # seconds
_supabase_ok         = False


def _sb_headers() -> dict:
    return {
        "apikey": SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
        "Content-Type": "application/json",
    }


def _sb_admin_headers() -> dict:
    """Use service role key for write operations that bypass RLS."""
    key = SUPABASE_SERVICE_KEY if SUPABASE_SERVICE_KEY else SUPABASE_KEY
    return {
        "apikey": key,
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }


def _orders_api_headers(table: str, default_headers: dict) -> dict:
    """Orders contain payment status and receipts: never use an anon API key."""
    if table == "orders":
        if not SUPABASE_SERVICE_KEY:
            raise RuntimeError("SUPABASE_SERVICE_KEY required for orders")
        return _sb_admin_headers()
    return default_headers


def sb_get(table: str, params: str = "") -> list:
    """SELECT rows. Returns list of dicts."""
    url = f"{SUPABASE_URL}/rest/v1/{table}"
    effective_params = _ensure_tenant_filter(table, params)
    if effective_params:
        url += "?" + effective_params
    r = _sb_read_client.get(url, headers=_orders_api_headers(table, _sb_headers()), timeout=15)
    r.raise_for_status()
    data = r.json()
    log.debug(f"[SB GET] {table}?{effective_params} → {len(data) if isinstance(data, list) else data}")
    return data


def sb_post(table: str, data: dict) -> list:
    """INSERT a row. Returns list of inserted rows."""
    r = _httpx.post(
        f"{SUPABASE_URL}/rest/v1/{table}",
        headers={**_orders_api_headers(table, _sb_headers()), "Prefer": "return=representation"},
        json=_ensure_tenant_data(data), timeout=15,
    )
    r.raise_for_status()
    return r.json()


def sb_upsert(table: str, data: dict) -> list:
    """UPSERT (insert or update). Returns list of rows."""
    r = _httpx.post(
        f"{SUPABASE_URL}/rest/v1/{table}",
        headers={**_orders_api_headers(table, _sb_headers()), "Prefer": "return=representation,resolution=merge-duplicates"},
        json=_ensure_tenant_data(data), timeout=15,
    )
    r.raise_for_status()
    return r.json()


def sb_patch(table: str, params: str, data: dict) -> list:
    """UPDATE rows matching params. Returns list of updated rows."""
    effective_params = _ensure_tenant_filter(table, params)
    r = _httpx.patch(
        f"{SUPABASE_URL}/rest/v1/{table}?{effective_params}",
        headers={**_orders_api_headers(table, _sb_headers()), "Prefer": "return=representation"},
        json=data, timeout=15,
    )
    r.raise_for_status()
    return r.json()


def sb_admin_get(table: str, params: str = "") -> list:
    """SELECT rows using service role key (bypasses RLS)."""
    url = f"{SUPABASE_URL}/rest/v1/{table}"
    effective_params = _ensure_tenant_filter(table, params)
    if effective_params:
        url += "?" + effective_params
    r = _sb_read_client.get(url, headers=_sb_admin_headers(), timeout=15)
    r.raise_for_status()
    return r.json()


def sb_admin_post(table: str, data: dict) -> list:
    """INSERT a row using service role key (bypasses RLS)."""
    r = _httpx.post(
        f"{SUPABASE_URL}/rest/v1/{table}",
        headers={**_sb_admin_headers(), "Prefer": "return=representation"},
        json=_ensure_tenant_data(data), timeout=15,
    )
    r.raise_for_status()
    return r.json()


def sb_admin_patch(table: str, params: str, data: dict) -> list:
    """UPDATE rows using service role key (bypasses RLS)."""
    effective_params = _ensure_tenant_filter(table, params)
    r = _httpx.patch(
        f"{SUPABASE_URL}/rest/v1/{table}?{effective_params}",
        headers={**_sb_admin_headers(), "Prefer": "return=representation"},
        json=data, timeout=15,
    )
    r.raise_for_status()
    return r.json()

def sb_admin_upsert(table: str, data: dict) -> list:
    """UPSERT using service role key (bypasses RLS)."""
    r = _httpx.post(
        f"{SUPABASE_URL}/rest/v1/{table}",
        headers={**_sb_admin_headers(), "Prefer": "return=representation,resolution=merge-duplicates"},
        json=_ensure_tenant_data(data), timeout=15,
    )
    r.raise_for_status()
    return r.json()


def _test_supabase() -> tuple:
    """Quick connectivity check. Returns (ok: bool, detail: str)."""
    try:
        rows = sb_get("products", "select=id&limit=1")
        return True, f"test data={rows}"
    except _httpx.HTTPStatusError as exc:
        return False, f"HTTP {exc.response.status_code}: {exc.response.text[:200]}"
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def _log_tenant_info():
    """Log tenant configuration. Call only after sb_get is defined (i.e. from build_app)."""
    if not TENANT_ID:
        log.info("[TENANT] No TENANT_ID configured — skipping tenant lookup")
        return
    try:
        t_rows = sb_get("tenants", f"select=id,status,rent_end,name,bot_username&id=eq.{TENANT_ID}&limit=1")
        if t_rows:
            t = t_rows[0]
            log.info(f"[TENANT] name   : {t.get('name', 'N/A')}")
            log.info(f"[TENANT] bot    : @{t.get('bot_username', 'N/A')}")
            log.info(f"[TENANT] status : {t.get('status')}")
            log.info(f"[TENANT] rent_end: {t.get('rent_end')}")
            log.info(f"[TENANT] active : {is_tenant_active()}")
            qr_fid = sb_get("bot_settings", "select=value&key=eq.payment_qr_file_id&limit=1")
            qr_url = sb_get("bot_settings", "select=value&key=eq.payment_qr_url&limit=1")
            b_fid  = sb_get("bot_settings", "select=value&key=eq.banner_file_id&limit=1")
            b_url  = sb_get("bot_settings", "select=value&key=eq.banner_url&limit=1")
            log.info(f"[TENANT] QR file_id: {'✅' if qr_fid and qr_fid[0].get('value') else '❌'}")
            log.info(f"[TENANT] QR URL   : {'✅' if qr_url and qr_url[0].get('value') else '❌'}")
            log.info(f"[TENANT] banner   : {'✅' if (b_fid and b_fid[0].get('value')) or (b_url and b_url[0].get('value')) else '❌'}")
        else:
            log.warning(f"[TENANT] ID {TENANT_ID} not found in tenants table — setup incomplete")
    except Exception as exc:
        log.warning(f"[TENANT] lookup failed (will retry at runtime): {_safe_error(exc)}")


# ── Startup connectivity test — 3 attempts ────────────────────────────────────
for _attempt in range(1, 4):
    log.info(f"[SUPABASE] Startup test attempt {_attempt}/3 — URL={SUPABASE_URL[:40]!r} KEY_len={len(SUPABASE_KEY)}")
    _ok, _detail = _test_supabase()
    if _ok:
        log.info(f"[SUPABASE] ✅ Sambungan berjaya — {_detail}")
        _supabase_ok = True
        break
    log.warning(f"[SUPABASE] ❌ Attempt {_attempt} gagal — {_detail}")
    if _attempt < 3:
        log.info("[SUPABASE] Retry dalam 2 saat...")
        time.sleep(2)
else:
    log.error("[SUPABASE] ❌ Semua 3 percubaan gagal. Bot akan cuba semula apabila diperlukan.")


async def _run_supabase(label: str, operation, attempts: int = 3, timeout: int = 12):
    """Run a zero-arg callable in a thread with retry logic."""
    last_exc = None
    for attempt in range(1, attempts + 1):
        started = time.monotonic()
        try:
            result = await asyncio.wait_for(
                asyncio.to_thread(operation),
                timeout=timeout,
            )
            elapsed_ms = int((time.monotonic() - started) * 1000)
            log.info(f"Supabase {label} ok attempt={attempt} duration_ms={elapsed_ms}")
            return result
        except Exception as exc:
            last_exc = exc
            elapsed_ms = int((time.monotonic() - started) * 1000)
            log.warning(
                f"Supabase {label} failed attempt={attempt}/{attempts} duration_ms={elapsed_ms} "
                f"error={_safe_error(exc)}"
            )
            if attempt < attempts:
                await asyncio.sleep(min(0.4 * (2 ** (attempt - 1)) + random.uniform(0, 0.3), 3))
    raise last_exc

async def _get_cached_products_and_variants(force: bool = False):
    """Return (active_products, all_variants) from cache, including sold-out variants."""
    now = time.time()
    if not force and _products_cache_data["products"] and (now - _products_cache_data["timestamp"]) < CACHE_TTL:
        return _products_cache_data["products"], _products_cache_data["variants"]

    # Independent reads run together; no change to stock freshness or filters.
    all_products, all_variants = await asyncio.gather(
        _run_supabase(
            "products.list",
            lambda: sb_get("products", "select=id,name,stock,price,duration,description,auto_delivery,is_active,status&order=id"),
        ),
        _run_supabase(
            "product_variants.all",
            lambda: sb_get("product_variants", "select=id,product_id,variant_name,stock,price,description"),
        ),
    )
    all_products = all_products or []
    all_variants = all_variants or []

    # Count products by status
    inactive_count = sum(1 for p in all_products if p.get("is_active") is False)
    deleted_count = sum(1 for p in all_products if str(p.get("status", "")).lower() == "deleted")
    active_products = [
        p for p in all_products
        if p.get("is_active") is not False
        and str(p.get("status", "active")).lower() not in ("inactive", "deleted")
    ]

    # Sort products alphabetically A-Z by name
    active_products.sort(key=lambda p: p.get('name', '').lower())

    log.info(f"[SHOP] tenant_id={TENANT_ID} "
             f"active_products_count={len(active_products)} "
             f"inactive_products_count={inactive_count} "
             f"deleted_products_count={deleted_count} "
             f"shown_products_count={len(active_products)}")

    _products_cache_data["products"]  = active_products
    _products_cache_data["variants"]  = all_variants
    _products_cache_data["timestamp"] = now
    return active_products, all_variants


def _cache_products(products):
    _products_cache["data"] = products or []
    _products_cache["updated_at"] = time.time()
    try:
        with open(PRODUCTS_CACHE_FILE, "w", encoding="utf-8") as cache_file:
            json.dump(_products_cache, cache_file, ensure_ascii=False)
    except Exception as exc:
        log.warning(f"Product cache write failed: {_safe_error(exc)}")

def _load_products_cache_from_disk():
    try:
        if not os.path.exists(PRODUCTS_CACHE_FILE):
            return
        with open(PRODUCTS_CACHE_FILE, "r", encoding="utf-8") as cache_file:
            cached = json.load(cache_file)
        if isinstance(cached, dict) and isinstance(cached.get("data"), list):
            _products_cache["data"] = cached.get("data") or []
            _products_cache["data"].sort(key=lambda p: p.get('name', '').lower())
            _products_cache["updated_at"] = float(cached.get("updated_at") or 0)
            log.info(f"Product cache loaded from disk count={len(_products_cache['data'])}")
    except Exception as exc:
        log.warning(f"Product cache load failed: {_safe_error(exc)}")

def _cached_products(max_age: int | None = 300):
    products = _products_cache.get("data") or []
    updated_at = float(_products_cache.get("updated_at") or 0)
    age = time.time() - updated_at if updated_at else 999999
    if products and (max_age is None or age <= max_age):
        return products, int(age)
    return [], int(age)

_load_products_cache_from_disk()

# ─── Bot Settings (loaded from Supabase bot_settings table) ───────────────────

async def _load_bot_settings():
    global _bot_settings
    try:
        rows = await asyncio.to_thread(
            lambda: sb_get("bot_settings", "select=key,value")
        )
        _bot_settings = {r["key"]: r["value"] for r in rows}
        log.info(f"[SETTINGS] Loaded {len(_bot_settings)} settings from Supabase for tenant={TENANT_ID}")
    except Exception as exc:
        log.warning(f"[SETTINGS] Failed to load settings: {exc}")

async def _setting(key: str, fallback: str = "") -> str:
    """Return a bot setting. Checks in-memory cache first — no Supabase call if already loaded."""
    # Fast path: already loaded by _load_bot_settings() at startup
    if key in _bot_settings:
        return _bot_settings.get(key) or fallback
    # Key not yet cached — fetch from Supabase and store for next time
    try:
        rows = await asyncio.to_thread(
            lambda: sb_get("bot_settings", f"select=value&key=eq.{key}&limit=1")
        )
        if rows and rows[0].get("value"):
            val = rows[0]["value"]
            _bot_settings[key] = val  # cache so subsequent calls are instant
            return val
    except Exception:
        pass
    return fallback

# ─── Flask Keep-Alive Server ──────────────────────────────────────────────────

from flask import Flask, jsonify, request, Response

_app = Flask(__name__)
# Staged HitPay sandbox only; no real checkout/payment integration enabled.
_hitpay_sandbox = None
if _get_env("BERRY_HITPAY_SANDBOX_ENABLED", "false").lower() == "true":
    try:
        from hitpay_staged import service_from_env, register_webhook
        _hitpay_sandbox = service_from_env(SUPABASE_URL, SUPABASE_SERVICE_KEY, TENANT_ID)
        register_webhook(_app, _hitpay_sandbox)
    except Exception as exc:
        _hitpay_sandbox = None
        log.warning("[HITPAY] sandbox unavailable: %s", type(exc).__name__)
# Production HitPay backend stays disabled by default. No Telegram checkout wiring.
_hitpay_live = None
if _get_env("BERRY_HITPAY_LIVE_ENABLED", "false").lower() == "true":
    try:
        from hitpay_live import service_from_env as live_service_from_env, register_live_webhook
        _hitpay_live = live_service_from_env(SUPABASE_URL, SUPABASE_SERVICE_KEY, TENANT_ID)
        register_live_webhook(_app, _hitpay_live)
    except Exception as exc:
        _hitpay_live = None
        log.warning("[HITPAY] live unavailable: %s", type(exc).__name__)

@_app.after_request
def _protect_dashboard_responses(response):
    """Prevent browser/proxy caching of dashboard and admin API responses."""
    if request.path == "/dashboard" or request.path.startswith("/api/dashboard/"):
        response.headers["Cache-Control"] = "no-store, private"
        response.headers["Pragma"] = "no-cache"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
    return response

_telegram_app: object | None = None
_telegram_loop: asyncio.AbstractEventLoop | None = None

def _check_dashboard_secret() -> tuple[bool, str]:
    provided = (
        (request.headers.get("X-Dashboard-Secret") or "").strip()
        or str((request.get_json(silent=True) or {}).get("secret") or "").strip()
    )
    if not DASHBOARD_ADMIN_SECRET:
        return False, "DASHBOARD_ADMIN_SECRET is not configured on server"
    if not provided or not hmac.compare_digest(provided, DASHBOARD_ADMIN_SECRET):
        return False, "Invalid dashboard admin secret"
    return True, ""

def _run_bot_coro(coro, timeout: int = 45):
    if _telegram_loop is None or _telegram_app is None:
        raise RuntimeError("Telegram app is not running")
    fut = asyncio.run_coroutine_threadsafe(coro, _telegram_loop)
    return fut.result(timeout=timeout)


def _dashboard_admin_ids() -> list[int]:
    ids: list[int] = []
    if ADMIN_ID:
        ids.append(int(ADMIN_ID))
    raw = _get_env("ADMIN_IDS")
    if raw:
        for part in raw.split(","):
            part = part.strip()
            if not part:
                continue
            try:
                aid = int(part)
            except ValueError:
                continue
            if aid and aid not in ids:
                ids.append(aid)
    return ids

@_app.route("/")
def _index():
    return f"OK {BOT_BUILD}", 200

@_app.route("/health")
def _health():
    cached, age = _cached_products()
    return jsonify(
        status="ok",
        supabase=_supabase_ok,
        cached_products=len(cached),
        products_cache_age_seconds=age if cached else None,
    ), 200

@_app.route("/dashboard")
def dashboard():
    import os
    dashboard_paths = [
        "dashboard.html",
        "telegram-bot/dashboard.html",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "dashboard.html"),
    ]
    for path in dashboard_paths:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                html = f.read()
            tenant_script = f'<script>const TENANT_ID = {json.dumps(TENANT_ID or "")};</script>\n'
            html = html.replace("</head>", tenant_script + "</head>")
            return html, 200, {"Content-Type": "text/html"}
    return "Dashboard not found", 404

# Dashboard table gateway. Keep credentials server-side and enforce tenant boundaries.
_DASHBOARD_TABLE_FIELDS = {
    "products": {"id","name","description","price","stock","duration","is_active","created_at","account_type","auto_delivery","variants","status","delivery_note"},
    "product_variants": {"id","product_id","variant_name","stock","price","created_at","description","delivery_note"},
    "credentials": {"id","product_id","is_used","variant_id","created_at"},
    "users": {"id","username","first_name","referral_code","referred_by","total_spent","created_at"},
    "bot_settings": {"key","value","description","payment_qr_url","payment_method_text","banner_url","setup_completed","updated_at"},
    "push_subscriptions": {"endpoint","is_active","user_agent","subscription"},
}
_DASHBOARD_WRITABLE_FIELDS = {
    "products": {"name","description","price","stock","duration","is_active","account_type","auto_delivery","status","delivery_note"},
    "product_variants": {"product_id","variant_name","stock","price","description","delivery_note"},
    "credentials": {"product_id","variant_id","email","password","is_used"},
    "bot_settings": {"key","value","description"},
    "push_subscriptions": {"endpoint","is_active","user_agent","subscription"},
}
_DASHBOARD_ACTIONS = {
    "products": {"select","insert","update"},
    "product_variants": {"select","insert","update","delete"},
    "credentials": {"select","insert"},
    "users": {"select"},
    "bot_settings": {"select","upsert"},
    "push_subscriptions": {"insert","update","upsert"},
}

def _dashboard_valid_catalog_record(table, action, row):
    """Allow only real product / variant columns with safe sale values."""
    if table not in ("products", "product_variants"):
        return True
    if action == "insert" and (not row.get("name" if table == "products" else "variant_name")
                               or "price" not in row or "stock" not in row):
        return False
    for field, value in row.items():
        if field in {"name", "variant_name"}:
            if not isinstance(value, str) or not 1 <= len(value.strip()) <= 200:
                return False
        elif field in {"description", "delivery_note"}:
            if not isinstance(value, str) or len(value) > 10000:
                return False
        elif field in {"duration", "account_type"}:
            if not isinstance(value, str) or len(value) > (255 if field == "duration" else 100):
                return False
        elif field == "price":
            if isinstance(value, bool):
                return False
            try:
                amount = Decimal(str(value))
                if not amount.is_finite() or amount < 0 or amount > 1000000 or amount != amount.quantize(Decimal("0.01")):
                    return False
            except (InvalidOperation, ValueError):
                return False
        elif field == "stock":
            if type(value) is not int or not 0 <= value <= 1000000:
                return False
        elif field in {"is_active", "auto_delivery"}:
            if type(value) is not bool:
                return False
        elif field == "status":
            if not isinstance(value, str) or value not in {"active", "inactive", "archived"}:
                return False
        elif field == "product_id":
            if action != "insert" or type(value) is not int or value < 1:
                return False
    return True

@_app.route("/api/dashboard/table", methods=["POST"])
def dashboard_table_gateway():
    ok, err = _check_dashboard_secret()
    if not ok:
        return jsonify(error=err), 401
    if not TENANT_ID or not SUPABASE_SERVICE_KEY:
        return jsonify(error="Dashboard backend unavailable"), 503
    try:
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify(error="Invalid JSON"), 400
        table = body.get("table")
        action = body.get("action", "select")
        if table not in _DASHBOARD_ACTIONS or action not in _DASHBOARD_ACTIONS[table]:
            return jsonify(error="Operation not permitted"), 403
        fields = _DASHBOARD_TABLE_FIELDS[table]
        columns = body.get("columns", "*")
        if not isinstance(columns, str) or len(columns) > 300:
            return jsonify(error="Invalid columns"), 400
        if columns == "*":
            # Credentials must never be returned by the generic dashboard gateway.
            if table == "credentials":
                return jsonify(error="Credentials detail access denied"), 403
        elif not columns or any(col not in fields for col in columns.split(",")):
            return jsonify(error="Invalid columns"), 400
        filters = body.get("filters", [])
        if not isinstance(filters, list) or len(filters) > 6:
            return jsonify(error="Invalid filters"), 400
        query = [("tenant_id", f"eq.{TENANT_ID}")]
        for f in filters:
            if not isinstance(f, list) or len(f) != 3:
                return jsonify(error="Invalid filter"), 400
            field, op, val = f
            if field not in fields or op not in {"eq","gt","gte","lte","in"}:
                return jsonify(error="Invalid filter"), 400
            if action != "select" and (op != "eq" or field not in {"id","product_id","endpoint"}):
                return jsonify(error="Unsafe write filter"), 403
            if op == "in":
                if not isinstance(val, list) or len(val) > 30 or any(not isinstance(v, (str,int)) for v in val):
                    return jsonify(error="Invalid in-filter"), 400
                value = "(" + ",".join(str(v) for v in val) + ")"
            else:
                if not isinstance(val, (str,int,float,bool)) or len(str(val)) > 150:
                    return jsonify(error="Invalid filter value"), 400
                value = str(val).lower() if isinstance(val,bool) else str(val)
            if not re.fullmatch(r"[a-zA-Z0-9_.,:+T()\\-]+", value):
                return jsonify(error="Invalid filter value"), 400
            query.append((field, f"{op}.{value}"))
        order = body.get("order")
        if order is not None:
            if not isinstance(order,list) or len(order)!=2 or order[0] not in fields or order[1] not in ("asc","desc"):
                return jsonify(error="Invalid sort"), 400
            query.append(("order", f"{order[0]}.{order[1]}"))
        limit = body.get("limit", 500)
        if not isinstance(limit,int) or limit < 1 or limit > 500:
            return jsonify(error="Invalid limit"), 400
        query.extend([("limit", str(limit)), ("select", columns)])
        headers = _sb_admin_headers()
        headers["Prefer"] = "count=exact" if body.get("count") else "return=representation"
        url = f"{SUPABASE_URL}/rest/v1/{table}"
        payload = body.get("payload")
        if action not in ("select","delete"):
            if not isinstance(payload,(dict,list)) or (isinstance(payload,list) and (not payload or len(payload)>100)):
                return jsonify(error="Invalid write payload"), 400
            records = payload if isinstance(payload,list) else [payload]
            writable = _DASHBOARD_WRITABLE_FIELDS[table]
            if any(not isinstance(row,dict) or not row or set(row)-writable for row in records):
                return jsonify(error="Write fields not permitted"), 403
            if any(not _dashboard_valid_catalog_record(table, action, row) for row in records):
                return jsonify(error="Butiran katalog tidak sah. Semak nama, harga dan stok."), 400
            if action == "update" and not filters:
                return jsonify(error="Write requires row filter"), 403
            if table == "product_variants" and action == "insert":
                # Service role bypasses RLS. Prevent cross-tenant variant inserts.
                for row in records:
                    owner_check = _httpx.request(
                        "GET", f"{SUPABASE_URL}/rest/v1/products",
                        params={"select": "id", "tenant_id": f"eq.{TENANT_ID}",
                                "id": f"eq.{row['product_id']}", "limit": 1},
                        headers=headers, timeout=20,
                    )
                    if owner_check.status_code != 200 or not owner_check.json():
                        return jsonify(error="Product untuk variant ini tidak wujud dalam kedai"), 403
            for row in records:
                if "tenant_id" in row:
                    return jsonify(error="Tenant override not permitted"), 403
                row["tenant_id"] = TENANT_ID
            if action == "upsert":
                conflict = body.get("onConflict")
                if conflict not in {"key","endpoint"}:
                    return jsonify(error="Invalid upsert conflict"), 400
                query.append(("on_conflict", "tenant_id,"+conflict))
                headers["Prefer"] = "resolution=merge-duplicates,return=representation"
            method = {"insert":"POST","update":"PATCH","upsert":"POST"}[action]
        elif action == "delete":
            if table != "product_variants" or not filters:
                return jsonify(error="Delete not permitted"), 403
            method = "DELETE"
        else:
            method = "GET"
        response = _httpx.request(method,url,params=query,headers=headers,json=payload if action in ("insert","update","upsert") else None,timeout=20)
        if response.status_code >= 400:
            log.warning("[DASHBOARD_GATEWAY] %s %s status=%s",table,action,response.status_code)
            return jsonify(error="Database request rejected"), 502
        data = response.json() if response.content and not body.get("head") else []
        count = None
        if body.get("count"):
            rng = response.headers.get("content-range","")
            if "/" in rng and rng.rsplit("/",1)[1].isdigit():
                count = int(rng.rsplit("/",1)[1])
        return jsonify(data=data,count=count)
    except Exception as exc:
        log.warning("[DASHBOARD_GATEWAY] %s",type(exc).__name__)
        return jsonify(error="Dashboard request failed"), 503


# Gemini Control Center session: signed, short-lived, HttpOnly cookie.
# Never use the prototype's demo password or client-side service_role key.
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
from collections import defaultdict as _defaultdict
from threading import Lock as _ThreadLock
from secrets import token_urlsafe as _token_urlsafe

_GEMINI_AUTH_COOKIE = "berry_admin_session"
_GEMINI_AUTH_TTL = 3600
_GEMINI_LOGIN_ATTEMPTS = _defaultdict(list)
_GEMINI_LOGIN_LOCK = _ThreadLock()

def _gemini_signer():
    if not DASHBOARD_ADMIN_SECRET or len(DASHBOARD_ADMIN_SECRET) < 24:
        raise RuntimeError("Strong DASHBOARD_ADMIN_SECRET required")
    return URLSafeTimedSerializer(DASHBOARD_ADMIN_SECRET, salt="berry-admin-v1")

def _gemini_session():
    raw = request.cookies.get(_GEMINI_AUTH_COOKIE, "")
    if not raw:
        return None
    try:
        data = _gemini_signer().loads(raw, max_age=_GEMINI_AUTH_TTL)
        if data.get("role") != "admin" or not isinstance(data.get("csrf"), str):
            return None
        return data
    except (BadSignature, SignatureExpired, ValueError, RuntimeError):
        return None

def _gemini_session_guard():
    session = _gemini_session()
    if not session:
        return jsonify(error="Authentication required"), 401
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        supplied = request.headers.get("X-CSRF-Token", "")
        if not supplied or not hmac.compare_digest(supplied, session["csrf"]):
            return jsonify(error="CSRF validation failed"), 403
    return None

@_app.route("/api/admin/v1/auth/login", methods=["POST"])
def gemini_admin_login():
    from time import monotonic
    # Bound per-IP attempts; use reverse-proxy remote_addr, not untrusted X-Forwarded-For.
    ip = request.remote_addr or "unknown"
    now = monotonic()
    with _GEMINI_LOGIN_LOCK:
        attempts = [t for t in _GEMINI_LOGIN_ATTEMPTS[ip] if now - t < 900]
        if len(attempts) >= 8:
            return jsonify(error="Too many attempts. Try again later."), 429
        attempts.append(now)
        _GEMINI_LOGIN_ATTEMPTS[ip] = attempts
    login_payload = request.get_json(silent=True)
    if not isinstance(login_payload, dict):
        return jsonify(error="Invalid login"), 401
    password = login_payload.get("password", "")
    if not isinstance(password, str) or not DASHBOARD_ADMIN_SECRET or len(DASHBOARD_ADMIN_SECRET) < 24:
        return jsonify(error="Invalid login"), 401
    if not hmac.compare_digest(password, DASHBOARD_ADMIN_SECRET):
        return jsonify(error="Invalid login"), 401
    with _GEMINI_LOGIN_LOCK:
        _GEMINI_LOGIN_ATTEMPTS.pop(ip, None)
    csrf = _token_urlsafe(32)
    cookie = _gemini_signer().dumps({"role":"admin","csrf":csrf})
    response = jsonify(user={"role":"admin"}, csrfToken=csrf)
    response.set_cookie(_GEMINI_AUTH_COOKIE, cookie, httponly=True,
                        secure=True, samesite="Strict", max_age=_GEMINI_AUTH_TTL, path="/")
    response.headers["Cache-Control"] = "no-store"
    return response

@_app.route("/api/admin/v1/auth/me", methods=["GET"])
def gemini_admin_me():
    session = _gemini_session()
    if not session:
        return jsonify(authenticated=False), 401
    response = jsonify(authenticated=True, user={"role":"admin"}, csrfToken=session["csrf"])
    response.headers["Cache-Control"] = "no-store"
    return response

@_app.route("/api/admin/v1/auth/logout", methods=["POST"])
def gemini_admin_logout():
    blocked = _gemini_session_guard()
    if blocked:
        return blocked
    response = jsonify(ok=True)
    response.delete_cookie(_GEMINI_AUTH_COOKIE, path="/", secure=True, samesite="Strict")
    response.headers["Cache-Control"] = "no-store"
    return response


@_app.route("/api/admin/v1/dashboard/overview", methods=["GET"])
def berry_control_center_overview():
    """Read-only bridge for the Gemini control-center UI.

    This endpoint never exposes Supabase credentials and does not mutate
    orders, wallets, or payment status.
    """
    denied = _gemini_session_guard()
    if denied:
        return denied
    if not TENANT_ID or not SUPABASE_SERVICE_KEY:
        return jsonify(error="Admin backend unavailable"), 503
    try:
        products = sb_admin_get("products", "select=id,is_active,stock&limit=500")
        orders = sb_admin_get("orders", "select=id,status,amount,created_at&limit=500")
        users = sb_admin_get("users", "select=id&limit=500")
        from decimal import Decimal
        completed = [o for o in orders if o.get("status") in ("completed", "approved")]
        pending = [o for o in orders if o.get("status") in ("pending", "waiting_approval")]
        revenue = sum((Decimal(str(o.get("amount") or 0)) for o in completed), Decimal(0))
        limited = len(products)>=500 or len(orders)>=500 or len(users)>=500
        kpis = {
            "totalRevenue": float(revenue),
            "revenueToday": 0,
            "revenueThisWeek": 0,
            "revenueThisMonth": 0,
            "totalOrders": len(orders),
            "completedOrdersCount": len(completed),
            "pendingOrdersCount": len(pending),
            "totalProducts": len(products),
            "lowStockCount": sum(1 for p in products if isinstance(p.get("stock"), int) and p["stock"] < 3),
            "aiWalletLiability": 0,
            "estimatedGrossProfit": 0,
        }
        return jsonify(kpis=kpis, revenueTrend=[], categoryRevenue={}, dataLimited=limited)
    except Exception as exc:
        log.warning("[CONTROL_CENTER_OVERVIEW] %s", type(exc).__name__)
        return jsonify(error="Dashboard overview unavailable"), 503


# Gemini frontend read-only adapters. Never expose credential passwords.
@_app.route("/api/admin/v1/shop/products", methods=["GET"])
@_app.route("/api/admin/v1/orders", methods=["GET"])
@_app.route("/api/admin/v1/customers", methods=["GET"])
def berry_control_center_lists():
    denied = _gemini_session_guard()
    if denied:
        return denied
    if not TENANT_ID or not SUPABASE_SERVICE_KEY:
        return jsonify(error="Admin backend unavailable"), 503
    specs = {
        "/api/admin/v1/shop/products": ("products", "id,name,description,price,stock,duration,is_active,auto_delivery,status"),
        "/api/admin/v1/orders": ("orders", "id,user_id,username,product_id,product_name,quantity,amount,status,created_at"),
        "/api/admin/v1/customers": ("users", "id,username,first_name,total_spent,created_at"),
    }
    table, columns = specs[request.path]
    try:
        rows = sb_admin_get(table, "select=" + columns + "&order=created_at.desc&limit=500")
        return jsonify(rows)
    except Exception as exc:
        log.warning("[CONTROL_CENTER_LIST] %s %s", table, type(exc).__name__)
        return jsonify(error="Admin list unavailable"), 503


@_app.route("/api/admin/v1/shop/categories", methods=["GET"])
@_app.route("/api/admin/v1/credentials", methods=["GET"])
@_app.route("/api/admin/v1/bot-settings", methods=["GET"])
@_app.route("/api/admin/v1/system/health", methods=["GET"])
def berry_control_center_extra_reads():
    denied = _gemini_session_guard()
    if denied:
        return denied
    if not TENANT_ID or not SUPABASE_SERVICE_KEY:
        return jsonify(error="Admin backend unavailable"), 503
    if request.path == "/api/admin/v1/system/health":
        return jsonify(database="configured", telegram="unknown", status="partial")
    specs = {
        "/api/admin/v1/shop/categories": ("categories", "id,name,created_at"),
        "/api/admin/v1/credentials": ("credentials", "id,product_id,variant_id,is_used,created_at"),
        "/api/admin/v1/bot-settings": ("bot_settings", "key,value,description,updated_at"),
    }
    table, columns = specs[request.path]
    try:
        rows = sb_admin_get(table, "select=" + columns + "&limit=500")
        if table == "bot_settings":
            safe_keys = {"welcome_message", "browse_shop_enabled", "ai_studio_enabled",
                         "referral_enabled", "maintenance_mode", "banner_url",
                         "payment_qr_url", "support_username", "announcement",
                         "required_channel", "required_channel_url", "min_topup_amount",
                         "referral_reward_rm"}
            return jsonify({row["key"]: row.get("value") for row in rows
                            if row.get("key") in safe_keys})
        return jsonify(rows)
    except Exception as exc:
        log.warning("[CONTROL_CENTER_EXTRA_READ] %s %s", table, type(exc).__name__)
        return jsonify(error="Admin data unavailable"), 503


@_app.route("/api/admin/v1/wallet", methods=["GET"])
@_app.route("/api/admin/v1/ai/tools", methods=["GET"])
@_app.route("/api/admin/v1/ai/models", methods=["GET"])
@_app.route("/api/admin/v1/broadcast", methods=["GET"])
@_app.route("/api/admin/v1/system/audit-logs", methods=["GET"])
def berry_control_center_module_reads():
    denied = _gemini_session_guard()
    if denied:
        return denied
    if not TENANT_ID or not SUPABASE_SERVICE_KEY:
        return jsonify(error="Admin backend unavailable"), 503
    path = request.path
    if path == "/api/admin/v1/broadcast":
        return jsonify([])  # No durable broadcast history API yet.
    if path == "/api/admin/v1/system/audit-logs":
        return jsonify([])  # Do not invent audit history.
    if path == "/api/admin/v1/wallet":
        try:
            wallets = sb_admin_get("ai_wallets", "select=user_id,balance,updated_at&limit=500")
            tx = sb_admin_get("ai_wallet_transactions", "select=id,user_id,kind,amount,balance_after,created_at&order=created_at.desc&limit=500")
            from decimal import Decimal
            total = sum((Decimal(str(w.get("balance") or 0)) for w in wallets), Decimal(0))
            return jsonify(wallets=wallets, transactions=tx, totalBalance=float(total),
                           dataLimited=len(wallets)>=500 or len(tx)>=500)
        except Exception as exc:
            log.warning("[GEMINI_WALLET_READ] %s", type(exc).__name__)
            return jsonify(error="Wallet unavailable"), 503
    # AI catalogue tables are optional. Never return mock catalogue data.
    table = "ai_tools" if path.endswith("/tools") else "ai_models"
    try:
        return jsonify(sb_admin_get(table, "select=*&limit=200"))
    except Exception as exc:
        log.warning("[GEMINI_AI_READ] %s %s", table, type(exc).__name__)
        return jsonify(error="AI catalogue unavailable"), 503


@_app.route("/api/admin/v1/referrals", methods=["GET"])
def berry_control_center_referrals():
    denied = _gemini_session_guard()
    if denied:
        return denied
    if not TENANT_ID or not SUPABASE_SERVICE_KEY:
        return jsonify(error="Admin backend unavailable"), 503
    try:
        users = sb_admin_get(
            "users",
            "select=id,username,referral_code,referred_by,created_at&limit=500",
        )
        return jsonify(users)
    except Exception as exc:
        log.warning("[GEMINI_REFERRALS] %s", type(exc).__name__)
        return jsonify(error="Referrals unavailable"), 503


@_app.route("/api/dashboard/orders", methods=["GET"])
def dashboard_orders_read():
    """Server-only, allowlisted read endpoint for dashboard orders."""
    ok, err = _check_dashboard_secret()
    if not ok:
        return jsonify(error=err), 401
    if not TENANT_ID or not SUPABASE_SERVICE_KEY:
        return jsonify(error="Server order access is not configured"), 503
    from urllib.parse import urlencode
    allowed_columns = {
        "id", "user_id", "username", "product_id", "product_name",
        "quantity", "amount", "status", "created_at",
        "credentials_sent", "variant_id", "receipt_file_id",
    }
    allowed_filters = {"status", "created_at"}
    try:
        columns = request.args.get("select", "id,status")
        if not columns or any(col not in allowed_columns for col in columns.split(",")):
            return jsonify(error="Invalid columns"), 400
        filters = json.loads(request.args.get("filters", "[]"))
        if not isinstance(filters, list) or len(filters) > 5:
            return jsonify(error="Invalid filters"), 400
        query = [("select", columns)]
        for item in filters:
            if not isinstance(item, list) or len(item) != 3:
                return jsonify(error="Invalid filter"), 400
            key, op, value = item
            if key not in allowed_filters or op not in ("eq", "in", "gt", "gte", "lte"):
                return jsonify(error="Invalid filter"), 400
            if not isinstance(value, str) or len(value) > 128 or not re.fullmatch(r"[A-Za-z0-9_,:.+T-]+", value):
                return jsonify(error="Invalid filter value"), 400
            if key == "status" and op not in ("eq", "in"):
                return jsonify(error="Invalid status filter"), 400
            if key == "created_at" and op not in ("gt", "gte", "lte"):
                return jsonify(error="Invalid date filter"), 400
            query.append((key, f"{op}.({value})" if op == "in" else f"{op}.{value}"))
        order = request.args.get("order", "created_at.desc")
        if order not in ("created_at.asc", "created_at.desc"):
            return jsonify(error="Invalid order"), 400
        query.append(("order", order))
        limit = int(request.args.get("limit", "500"))
        if limit < 1 or limit > 500:
            return jsonify(error="Invalid limit"), 400
        query.append(("limit", str(limit)))
        count = request.args.get("count") == "exact"
        headers = _sb_admin_headers()
        if count:
            headers["Prefer"] = "count=exact"
        url = f"{SUPABASE_URL}/rest/v1/orders"
        response = _httpx.get(url, params=query + [("tenant_id", f"eq.{TENANT_ID}")],
                              headers=headers, timeout=15)
        response.raise_for_status()
        total = None
        if count:
            content_range = response.headers.get("content-range", "")
            if "/" in content_range and content_range.rsplit("/", 1)[1].isdigit():
                total = int(content_range.rsplit("/", 1)[1])
        data = [] if request.args.get("head") == "true" else response.json()
        return jsonify(data=data, count=total), 200
    except (ValueError, TypeError, json.JSONDecodeError):
        return jsonify(error="Invalid order query"), 400
    except Exception as exc:
        log.warning("[DASHBOARD_ORDERS] %s", type(exc).__name__)
        return jsonify(error="Unable to load orders"), 503


@_app.route("/api/dashboard/approve-order", methods=["POST"])
def dashboard_approve_order():
    ok, err = _check_dashboard_secret()
    if not ok:
        return jsonify(error=err), 401
    payload = request.get_json(silent=True) or {}
    order_id = str(payload.get("order_id") or "").strip()
    if not order_id:
        return jsonify(error="order_id is required"), 400
    try:
        ctx = SimpleNamespace(bot=_telegram_app.bot)
        _run_bot_coro(_approve_order_core(ctx, order_id), timeout=60)
        return jsonify(ok=True, order_id=order_id, action="approved"), 200
    except Exception as exc:
        return jsonify(error=_safe_error(exc)), 500

@_app.route("/api/dashboard/reject-order", methods=["POST"])
def dashboard_reject_order():
    ok, err = _check_dashboard_secret()
    if not ok:
        return jsonify(error=err), 401
    payload = request.get_json(silent=True) or {}
    order_id = str(payload.get("order_id") or "").strip()
    if not order_id:
        return jsonify(error="order_id is required"), 400
    try:
        ctx = SimpleNamespace(bot=_telegram_app.bot)
        _run_bot_coro(_reject_order_core(ctx, order_id), timeout=30)
        return jsonify(ok=True, order_id=order_id, action="rejected"), 200
    except Exception as exc:
        return jsonify(error=_safe_error(exc)), 500

@_app.route("/api/dashboard/order-receipt/<order_id>", methods=["GET"])
def dashboard_order_receipt(order_id: str):
    ok, err = _check_dashboard_secret()
    if not ok:
        return jsonify(error=err), 401
    order_id = str(order_id or "").strip()
    if not order_id:
        return jsonify(error="order_id is required"), 400
    try:
        rows = sb_get("orders", f"select=id,receipt_file_id,status&id=eq.{order_id}&limit=1")
        order = rows[0] if rows else None
        if not order:
            return jsonify(error="Order not found"), 404
        file_id = (order.get("receipt_file_id") or "").strip()
        if not file_id:
            return jsonify(error="No receipt uploaded for this order"), 404

        async def _download_receipt():
            f = await _telegram_app.bot.get_file(file_id)
            b = await f.download_as_bytearray()
            return bytes(b)

        data = _run_bot_coro(_download_receipt(), timeout=45)
        return Response(data, mimetype="image/jpeg")
    except Exception as exc:
        return jsonify(error=_safe_error(exc)), 500


@_app.route("/api/dashboard/ai-wallets", methods=["GET"])
def dashboard_ai_wallets():
    """Read-only admin view; never expose service role tokens or write funds."""
    ok, err = _check_dashboard_secret()
    if not ok:
        return jsonify(error=err), 401
    if not _wallet_enabled():
        return jsonify(error="Wallet requires TENANT_ID and SUPABASE_SERVICE_KEY"), 503
    try:
        wallets = sb_admin_get(
            "ai_wallets",
            "select=user_id,balance,updated_at&order=updated_at.desc&limit=200",
        )
        transactions = sb_admin_get(
            "ai_wallet_transactions",
            "select=id,user_id,kind,amount,balance_after,created_at"
            "&order=created_at.desc,id.desc&limit=100",
        )
        # Both reads are tenant-filtered in sb_admin_get.
        total = sum((Decimal(str(w.get("balance") or "0")) for w in wallets), Decimal("0"))
        return jsonify(
            ok=True, wallets=wallets, transactions=transactions,
            total_balance=f"{total:.2f}",
            wallet_count=len(wallets),
            records_limited=len(wallets) >= 200 or len(transactions) >= 100,
        ), 200
    except Exception as exc:
        log.warning(f"[AI_WALLET_DASHBOARD] {_safe_error(exc)}")
        return jsonify(error="Wallet schema not ready or database unavailable"), 503


@_app.route("/api/dashboard/admins", methods=["GET"])
def dashboard_admins():
    ok, err = _check_dashboard_secret()
    if not ok:
        return jsonify(error=err), 401
    try:
        admin_ids = _dashboard_admin_ids()
        if not admin_ids:
            return jsonify(ok=True, admins=[]), 200

        in_ids = ",".join(str(i) for i in admin_ids)
        users = []
        try:
            users = sb_admin_get(
                "users",
                f"select=id,username,first_name,last_name&id=in.({in_ids})",
            ) or []
        except Exception as exc:
            log.warning(f"[DASHBOARD] admins users lookup failed: {_safe_error(exc)}")

        user_map = {str(u.get("id")): u for u in users if u.get("id") is not None}
        admins = []
        for idx, aid in enumerate(admin_ids):
            info = user_map.get(str(aid), {})
            first_name = (info.get("first_name") or "").strip()
            last_name = (info.get("last_name") or "").strip()
            full_name = " ".join(x for x in (first_name, last_name) if x).strip()
            admins.append(
                {
                    "telegram_id": aid,
                    "role": "Main Admin" if idx == 0 else "Admin",
                    "status": "Active",
                    "username": info.get("username") or "",
                    "name": full_name,
                }
            )
        return jsonify(ok=True, admins=admins), 200
    except Exception as exc:
        return jsonify(error=_safe_error(exc)), 500


@_app.route("/api/dashboard/referrals", methods=["GET"])
def dashboard_referrals():
    ok, err = _check_dashboard_secret()
    if not ok:
        return jsonify(error=err), 401
    try:
        points_rows = []
        try:
            points_rows = sb_admin_get(
                "points",
                "select=user_id,username,points,total_orders,updated_at&order=points.desc&limit=1000",
            ) or []
        except Exception as exc:
            log.warning(f"[DASHBOARD] points lookup failed: {_safe_error(exc)}")
            points_rows = []

        if not points_rows:
            return jsonify(ok=True, rows=[]), 200

        user_ids = []
        for row in points_rows:
            uid = row.get("user_id")
            if uid is None:
                continue
            sid = str(uid)
            if sid not in user_ids:
                user_ids.append(sid)

        in_ids = ",".join(user_ids)
        users = []
        orders = []
        referral_summary_rows = []
        if in_ids:
            try:
                users = sb_admin_get(
                    "users",
                    f"select=id,username,first_name,last_name&id=in.({in_ids})",
                ) or []
            except Exception as exc:
                log.warning(f"[DASHBOARD] users lookup failed: {_safe_error(exc)}")
            try:
                orders = sb_admin_get(
                    "orders",
                    f"select=id,user_id,created_at,status&user_id=in.({in_ids})&order=created_at.desc&limit=5000",
                ) or []
            except Exception as exc:
                log.warning(f"[DASHBOARD] last-order lookup failed: {_safe_error(exc)}")
            try:
                referral_summary_rows = sb_admin_get(
                    "referral_summary",
                    f"select=user_id,referrer_id,referral_count&or=(user_id.in.({in_ids}),referrer_id.in.({in_ids}))&limit=5000",
                ) or []
            except Exception:
                referral_summary_rows = []

        user_map = {str(u.get("id")): u for u in users if u.get("id") is not None}
        last_order_map = {}
        for row in orders:
            sid = str(row.get("user_id") or "")
            if sid and sid not in last_order_map:
                last_order_map[sid] = row

        referral_count_map = {}
        for row in referral_summary_rows:
            sid = row.get("user_id") if row.get("user_id") is not None else row.get("referrer_id")
            if sid is None:
                continue
            referral_count_map[str(sid)] = int(row.get("referral_count") or 0)

        merged_rows = []
        for p in points_rows:
            sid = str(p.get("user_id") or "")
            if not sid:
                continue
            u = user_map.get(sid, {})
            first_name = (u.get("first_name") or "").strip()
            last_name = (u.get("last_name") or "").strip()
            full_name = " ".join(x for x in (first_name, last_name) if x).strip()
            points = int(p.get("points") or 0)
            latest = last_order_map.get(sid, {})
            merged_rows.append(
                {
                    "telegram_id": sid,
                    "username": p.get("username") or u.get("username") or "",
                    "name": full_name,
                    "points": points,
                    "eligible": points >= 50,
                    "total_referrals": referral_count_map.get(sid, int(p.get("total_orders") or 0)),
                    "last_activity": latest.get("created_at") or p.get("updated_at"),
                    "last_order_id": latest.get("id"),
                    "last_order_status": latest.get("status"),
                }
            )

        merged_rows.sort(
            key=lambda r: (int(r.get("points") or 0), str(r.get("last_activity") or "")),
            reverse=True,
        )
        return jsonify(ok=True, rows=merged_rows), 200
    except Exception as exc:
        return jsonify(error=_safe_error(exc)), 500

# Keep the promotion subsystem separate from checkout and Telegram handlers.
# Its new tables use server-only Supabase access, scoped to this tenant.
from promotion_center import PromotionCenter, register_promotion_routes

_promotion_center = PromotionCenter(
    SUPABASE_URL, SUPABASE_SERVICE_KEY, TENANT_ID, BOT_TOKEN,
    DASHBOARD_ADMIN_SECRET,
    threads_app_id=_get_env("THREADS_APP_ID"),
    threads_app_secret=_get_env("THREADS_APP_SECRET"),
    token_key=_get_env("PROMOTION_TOKEN_KEY"),
    origin=_get_env("PROMOTION_PUBLIC_URL"),
)
register_promotion_routes(_app, _promotion_center, _check_dashboard_secret)


async def _promotion_center_tick(context):
    try:
        await asyncio.to_thread(_promotion_center.run_due)
    except Exception as exc:
        log.warning("[PROMOTION] scheduled dispatch skipped: %s", type(exc).__name__)


def _start_flask():
    log.info(f"Flask keep-alive berjalan di port {PORT}")
    _app.run(host="0.0.0.0", port=PORT, use_reloader=False, threaded=True)

threading.Thread(target=_start_flask, daemon=True).start()

# ─── Telegram Imports ─────────────────────────────────────────────────────────

from telegram import (
    Update,
    InlineKeyboardButton, InlineKeyboardMarkup,
    ReplyKeyboardMarkup, KeyboardButton, ReplyKeyboardRemove,
)
from telegram.error import Conflict, InvalidToken
from telegram.ext import (
    Application,
    ApplicationHandlerStop,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    filters,
    ContextTypes,
)

# ─── UI Helpers ───────────────────────────────────────────────────────────────

_STUDIO_CUSTOMER_READY = False

def main_kb(user_id: int | None = None):
    # Preview AI Video only to this tenant's admin until generation/payment are ready.
    if _STUDIO_CUSTOMER_READY or (ADMIN_ID and user_id == ADMIN_ID):
        return InlineKeyboardMarkup([
            [InlineKeyboardButton("🛍 Browse Shop", callback_data="shop"),
             InlineKeyboardButton("‼️ Turnitin", callback_data="turnitin")],
            [InlineKeyboardButton("🍓 AI Studio", callback_data="ai_video"),
             InlineKeyboardButton("📦 My Orders", callback_data="myorders")],
            [InlineKeyboardButton("💬 Support", callback_data="support")],
        ])
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🛍 Browse Shop", callback_data="shop"),
         InlineKeyboardButton("‼️ Turnitin", callback_data="turnitin")],
        [InlineKeyboardButton("📦 My Orders", callback_data="myorders"),
         InlineKeyboardButton("💬 Support", callback_data="support")],
    ])

def back_home():
    return InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Home", callback_data="home")]])

def back_shop():
    return InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Back to Shop", callback_data="shop")]])

async def _safe_edit_or_send(query, text: str, reply_markup=None):
    """Edit callback message; fallback to sending a new message if edit fails."""
    try:
        return await query.edit_message_text(text, reply_markup=reply_markup)
    except Exception as exc:
        log.warning(f"[TELEGRAM] edit_message_text fallback: {_safe_error(exc)}")
        return await query.message.reply_text(text, reply_markup=reply_markup)

def build_product_keyboard(products: list) -> ReplyKeyboardMarkup:
    """Number buttons in the keyboard tray, 3 per row, plus a Home button."""
    buttons = []
    row = []
    for i, _ in enumerate(products, 1):
        row.append(KeyboardButton(str(i)))
        if len(row) == 3:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    buttons.append([KeyboardButton("🏠 Home")])
    return ReplyKeyboardMarkup(buttons, resize_keyboard=True, one_time_keyboard=True)

# ─── Membership gate ──────────────────────────────────────────────────────────

async def _check_membership(bot, user_id: int) -> bool:
    """Require channel membership for customer actions; fail closed on API errors."""
    if ADMIN_ID and user_id == ADMIN_ID:
        return True
    if not REQUIRED_CHANNEL or REQUIRED_CHANNEL.lower() in ("none", "null", ""):
        log.error("[MEMBERSHIP] Required channel is not configured")
        return False
    try:
        member = await bot.get_chat_member(chat_id=REQUIRED_CHANNEL, user_id=user_id)
        return member.status in ("member", "administrator", "creator") or (
            member.status == "restricted" and bool(getattr(member, "is_member", False))
        )
    except Exception as exc:
        # Telegram only guarantees this API for other users when bot is channel admin.
        log.warning("[MEMBERSHIP] Unable to verify user %s: %s", user_id, _safe_error(exc))
        return False


async def _check_membership_for_update(update, context) -> bool:
    """Avoid repeat get_chat_member calls within one update; never cache across updates."""
    update_id = getattr(update, "update_id", None)
    if (update_id is not None and
            context.user_data.get("_member_ok_update_id") == update_id):
        return True
    allowed = await _check_membership(context.bot, update.effective_user.id)
    if allowed and update_id is not None:
        context.user_data["_member_ok_update_id"] = update_id
    return allowed


async def _send_join_message(update: Update):
    text = (
        "🍓 Nak masuk Berry Store? Join channel kami dulu ya!\n\n"
        "📢 @berrystorrel\n\n"
        "Dah join? Tekan 'Saya Dah Join' untuk buka menu kedai. ✨"
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("📢 Join Channel", url=REQUIRED_CHANNEL_URL)],
        [InlineKeyboardButton("✅ Saya Dah Join", callback_data="verify_join")],
    ])
    if update.callback_query:
        try:
            await update.callback_query.edit_message_text(text, reply_markup=kb)
        except Exception:
            await update.callback_query.message.reply_text(text, reply_markup=kb)
    elif update.message:
        await update.message.reply_text(text, reply_markup=kb)


async def _force_join_message_guard(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Block private commands, messages, receipts and files before business handlers."""
    if not update.effective_user or not update.effective_message:
        return
    if ADMIN_ID and update.effective_user.id == ADMIN_ID:
        return
    # /start checks membership itself and remembers the selected deep link.
    if re.match(r"^/start(?:@\w+)?(?:\s|$)",
                update.effective_message.text or "", re.IGNORECASE):
        return
    if not await _check_membership_for_update(update, context):
        await _send_join_message(update)
        raise ApplicationHandlerStop


# ─── /start ───────────────────────────────────────────────────────────────────

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.pop("berry_studio_prompt", None)
    context.user_data.pop("ai_video_flow", None)
    context.user_data.pop("canva_edu_email_flow", None)
    context.user_data.pop("netflix_profile_flow", None)
    user = update.effective_user
    log.info(f"[START] received /start")
    log.info(f"[START] user_id={user.id}")
    log.info(f"[START] chat_id={update.effective_chat.id}")
    log.info(f"[START] tenant_id={TENANT_ID}")
    log.info(f"[START] admin_id={ADMIN_ID}")
    log.info(f"[START] required_channel={REQUIRED_CHANNEL}")

    # Mandatory at /start, before any welcome, menu or deep-link action.
    if not await _check_membership_for_update(update, context):
        payload = context.args[0] if getattr(context, "args", None) else ""
        if payload in ("browse_shop", "ai_studio", "turnitin", "support") or re.fullmatch(r"ref_[0-9]{1,18}",payload):
            context.user_data["force_join_pending_start"] = payload
        await _send_join_message(update)
        return
    context.user_data.pop("force_join_pending_start", None)

    # /start exits any active Support chat before opening the store.
    flow = _support_flow(context)
    if flow and user.id != ADMIN_ID:
        try:
            await flow.leave(user.id)
        except Exception as exc:
            log.warning("[SUPPORT] start close unavailable: %s", type(exc).__name__)

    # ── Proceed with /start ────────────────────────────────────────────────
    try:
        log.info(f"/start from {user.id} (@{user.username})")

        # Clean up old flow messages before sending new ones
        chat_id = update.effective_chat.id
        await delete_flow_messages(context, context.bot, chat_id, user.id)

        # Instant reply so user knows bot is alive
        await update.message.reply_text("Bot hidup ✅")

        total_users = total_sold = 0
        is_new_user = False
        try:
            def start_stats():
                # Registration must succeed before /start exposes a checkout menu.
                existing = sb_admin_get("users", f"select=id&id=eq.{user.id}&limit=1")
                is_new = not bool(existing)
                if not _register_checkout_customer(user):
                    raise RuntimeError("Telegram customer registration not confirmed")
                users = sb_get("users", "select=id")
                sold  = sb_get("orders", "select=id&status=eq.completed")
                return len(users), len(sold), is_new
            total_users, total_sold, is_new_user = await _run_supabase("start.stats", start_stats)
        except Exception as exc:
            log.warning(f"Supabase /start registration failed: {_safe_error(exc)}")
            await update.message.reply_text(
                "⚠️ Tak dapat daftar akaun dalam sistem sekarang. "
                "Sila cuba /start semula; checkout belum tersedia untuk sesi ini."
            )
            return

        now = datetime.now(ZoneInfo("Asia/Kuala_Lumpur")).strftime("%A, %d %B %Y %H:%M:%S")
        _welcome = await _setting('welcome_message', 'Welcome to Berry Store.')
        from berry_menu_visuals import welcome_message
        await update.message.reply_text(
            welcome_message(
                welcome=_welcome, updated=now,
                first_name=user.first_name or "Customer",
                username=user.username or "tiada", telegram_id=user.id,
                total_users=total_users, total_sold=total_sold,
            ),
            parse_mode="HTML",
            reply_markup=main_kb(update.effective_user.id),
        )
        log.info(f"[START] welcome_sent=true")

        # STEP 3: Send notification to admin after saving
        try:
            now_str = datetime.now(ZoneInfo("Asia/Kuala_Lumpur")).strftime("%d/%m/%Y %H:%M")
            if is_new_user:
                notif_text = (
                    "👤 PELANGGAN BARU MASUK!\n"
                    "━━━━━━━━━━━━━━━━━━\n"
                    f"• Nama: {user.first_name}\n"
                    f"• Username: @{user.username or 'tiada'}\n"
                    f"• ID: {user.id}\n"
                    f"• Masa: {now_str}\n"
                    "━━━━━━━━━━━━━━━━━━\n"
                    "🆕 Pengguna baru!"
                )
            else:
                notif_text = (
                    "👤 PELANGGAN AKTIF!\n"
                    "━━━━━━━━━━━━━━━━━━\n"
                    f"• Nama: {user.first_name}\n"
                    f"• Username: @{user.username or 'tiada'}\n"
                    f"• ID: {user.id}\n"
                    f"• Masa: {now_str}\n"
                    "━━━━━━━━━━━━━━━━━━\n"
                    "🔄 Pengguna lama"
                )
            await context.bot.send_message(chat_id=ADMIN_ID, text=notif_text)
        except Exception as e:
            log.warning(f"Admin start notify failed: {e}")

        # No personal owner contact is advertised in customer /start.

        # Channel CTA deep links. Route LAST so the selected screen is the
        # bottom-most reply instead of the generic /start advertisement.
        start_payload = context.args[0] if getattr(context, "args", None) else ""
        if re.fullmatch(r"ref_[0-9]{1,18}",start_payload) and is_new_user:
            await _record_studio_referral(update,context,start_payload)
            await show_ai_video(update,context)
        elif start_payload == "browse_shop":
            await show_shop(update, context)
        elif start_payload == "ai_studio":
            await show_ai_video(update, context)
        elif start_payload == "turnitin":
            await _turnitin_callback(update, context, "turnitin")
        elif start_payload == "support":
            await cmd_support_menu(update, context)
    except Exception as exc:
        log.exception(f"[START_ERROR] user_id={user.id} tenant_id={TENANT_ID}: {_safe_error(exc)}")
        try:
            await update.message.reply_text("⚠️ Bot is starting up. Please try again in a few seconds.")
        except Exception:
            pass

# ─── Shop ─────────────────────────────────────────────────────────────────────

async def show_shop(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.pop("ai_video_flow", None)
    context.user_data.pop("canva_edu_email_flow", None)
    context.user_data.pop("netflix_profile_flow", None)
    if not await _check_membership_for_update(update, context):
        await _send_join_message(update)
        return
    if await _block_if_expired(update, context):
        return

    # Start fresh product/stock reads while Telegram clears the previous view.
    # Both reads are independent; neither caches checkout prices or quantities.
    _t_shop = time.monotonic()
    catalog_task = asyncio.create_task(_get_cached_products_and_variants(force=True))
    credentials_task = asyncio.create_task(_run_supabase(
        "credentials.stock_check",
        lambda: sb_get("credentials", "select=product_id,variant_id,is_used"),
    ))

    # Clean up old flow messages before showing shop
    chat_id = update.effective_chat.id
    user_id = update.effective_user.id
    removed_ids = await delete_flow_messages(context, context.bot, chat_id, user_id)
    if (update.callback_query and
            update.callback_query.message.message_id not in removed_ids):
        await safe_delete_message(context.bot, chat_id, update.callback_query.message.message_id)

    catalog_result, credentials_result = await asyncio.gather(
        catalog_task, credentials_task, return_exceptions=True)
    try:
        if isinstance(catalog_result, BaseException):
            raise catalog_result
        products, all_variants = catalog_result
        _cache_products(products)
        log.info(f"[SHOP] tenant={TENANT_ID} user={user_id} products={len(products)} variants={len(all_variants)} "
                 f"load_ms={int((time.monotonic()-_t_shop)*1000)} source=cache_or_supabase")
    except Exception as exc:
        products, age = _cached_products(max_age=None)
        all_variants = []
        if products:
            log.error(f"[SHOP] cache fallback age_s={age}: {_safe_error(exc)}", exc_info=True)
        else:
            log.error(f"[SHOP] no cache: {_safe_error(exc)}", exc_info=True)
            msg = "⚠️ Gagal muatkan produk. Sila cuba lagi atau tekan 💬 Support dalam bot"
            if update.callback_query:
                await update.callback_query.edit_message_text(msg, reply_markup=back_home())
            else:
                await update.message.reply_text(msg, reply_markup=back_home())
            return

    if not products:
        log.info(f"[SHOP] tenant={TENANT_ID} user={user_id} no products — showing empty message")
        text = "🛍️ Shop is not ready yet. Please contact the store owner."
        if update.callback_query:
            await update.callback_query.edit_message_text(text, reply_markup=back_home())
        else:
            await update.message.reply_text(text, reply_markup=back_home())
        return

    # Sort products alphabetically A-Z by name
    products.sort(key=lambda p: p.get('name', '').lower())

    # Save product list so handle_message can resolve number → product
    context.user_data["shop_products"] = products

    if isinstance(credentials_result, BaseException):
        log.warning("[SHOP] credential stock fallback: %s", _safe_error(credentials_result))
        all_creds = []
    else:
        all_creds = credentials_result or []

    # Build variant map: product_id -> list of {id, stock}
    product_variants_map: dict = {}
    for v in all_variants:
        pid = v.get("product_id")
        if pid:
            product_variants_map.setdefault(pid, []).append(v)

    # Build credential maps from all credential rows
    has_creds_for_variant: set = set()   # variant_ids that have ANY credential row
    unused_for_variant: dict  = {}       # variant_id -> count of unused creds
    has_creds_for_product: set = set()   # product_ids with cred rows where variant_id is null
    unused_for_product: dict  = {}       # product_id -> count of unused creds (no variant)
    for c in all_creds:
        vid = c.get("variant_id")
        pid = c.get("product_id")
        if vid:
            has_creds_for_variant.add(vid)
            if not c.get("is_used"):
                unused_for_variant[vid] = unused_for_variant.get(vid, 0) + 1
        elif pid:
            has_creds_for_product.add(pid)
            if not c.get("is_used"):
                unused_for_product[pid] = unused_for_product.get(pid, 0) + 1

    _shop_title = await _setting('shop_title', 'LIST PRODUCT')
    _shop_footer = await _setting('shop_footer', 'Taip nombor atau tekan butang di bawah 👇')
    from berry_menu_visuals import shop_header, shop_line, shop_footer
    text = shop_header(_shop_title)
    # Reuse this exact inventory in the next variant picker so its badges match
    # the product-level status, including products delivered via credentials.
    displayed_variant_stock = {}
    for i, p in enumerate(products, 1):
        pid = p.get("id")
        variants = product_variants_map.get(pid, [])
        if variants:
            # Product has variants — sum up each variant's real available stock
            total = 0
            for v in variants:
                vid = v.get("id")
                if vid in has_creds_for_variant:
                    # Checkout also requires variant.stock > 0, so both limits
                    # must be positive before we can advertise availability.
                    avail   = min(max(0, int(v.get("stock") or 0)), unused_for_variant.get(vid, 0))
                    v_src   = "credentials"
                    v_mode  = "auto"
                else:
                    avail   = max(0, int(v.get("stock") or 0))
                    v_src   = "variant_stock"
                    v_mode  = "manual"
                displayed_variant_stock[str(vid)] = avail
                log.info(f"[SHOP STOCK] product_id={pid} variant_id={vid} delivery_mode={v_mode} source={v_src} available={avail}")
                total += avail
            log.info(f"[SHOP STOCK] product_id={pid} displayed_total={total}")
            stock = total
        else:
            # No variants — use credential count if credentials exist, else products.stock
            if pid in has_creds_for_product:
                stock  = unused_for_product.get(pid, 0)
                p_src  = "credentials"
                p_mode = "auto"
            else:
                stock  = int(p.get("stock") or 0)
                p_src  = "product_stock"
                p_mode = "manual"
            log.info(f"[SHOP STOCK] product_id={pid} delivery_mode={p_mode} source={p_src} available={stock} displayed_total={stock}")
        text += shop_line(i, p["name"], stock)
    context.user_data["shop_variant_stock"] = displayed_variant_stock
    context.user_data["shop_variant_stock_at"] = time.time()
    text += "\n✅ Available  •  ❌ Out of stock\n"
    text += shop_footer(_shop_footer)

    chat_id = update.callback_query.message.chat_id if update.callback_query else update.message.chat_id

    # ── Banner send with tenant-scoped bot_settings ─────────────────────────
    banner_sent = False
    _t_banner = time.monotonic()
    _banner_file_id = await _setting("banner_file_id", "")
    _banner_url = await _setting("banner_url", "")
    _photo = None

    if _banner_file_id:
        _photo = _banner_file_id
    elif _banner_url:
        _photo = _banner_url

    if _photo:
        try:
            banner_msg = await context.bot.send_photo(
                chat_id=chat_id,
                photo=_photo,
                caption=text,
                parse_mode="HTML",
                reply_markup=build_product_keyboard(products),
            )
            banner_sent = True
            track_flow_message(context, banner_msg, "shop_list")
            log.info(f"[BANNER] Sent via tenant banner ms={int((time.monotonic()-_t_banner)*1000)}")
        except Exception as exc:
            log.warning(f"[BANNER] tenant banner failed, falling back to text: {_safe_error(exc)}")

    if banner_sent:
        return

    log.info(f"[BANNER] Sending text-only (banner_file_id={'yes' if _banner_file_id else 'no'} banner_url={'yes' if _banner_url else 'no'})")
    if update.callback_query:
        shop_msg = await context.bot.send_message(
            chat_id=chat_id,
            text=text,
            parse_mode="HTML",
            reply_markup=build_product_keyboard(products),
        )
    else:
        shop_msg = await update.message.reply_text(
            text, parse_mode="HTML", reply_markup=build_product_keyboard(products))
    track_flow_message(context, shop_msg, "shop_list")

# ─── Variant Helpers (product_variants table) ─────────────────────────────────

async def _fetch_db_variants(product_id: int) -> list:
    """Fetch variants for a product from the product_variants table.
    Returns a list of row dicts (id, variant_name, stock, price) or [] on error."""
    try:
        _pid = product_id
        rows = await _run_supabase(
            f"product_variants.list pid={product_id}",
            lambda: sb_get(
                "product_variants",
                f"select=id,variant_name,stock,price,description&product_id=eq.{_pid}&order=id",
            ),
        )
        return rows or []
    except Exception as exc:
        log.warning(f"_fetch_db_variants pid={product_id}: {_safe_error(exc)}")
        return []

# ─── Variant Picker ───────────────────────────────────────────────────────────

async def show_variants(update: Update, context: ContextTypes.DEFAULT_TYPE, product: dict, variants: list):
    """Show inline variant buttons for a product. `variants` is a list of product_variants rows."""
    chat_id = update.effective_chat.id
    user_id = update.effective_user.id
    try:
        product_id   = product.get("id")
        product_name = product.get("name", "Product")

        if not variants:
            log.warning(f"show_variants: product id={product_id} has no variants, falling back")
            await show_product(update, context, product_id)
            return

        # Store selected product so we have context if needed
        context.user_data["variant_product_id"] = product_id

        # Keep badges consistent with the shop's recent credentials-aware
        # stock read, while never displaying more than the latest variant stock.
        shop_stock = context.user_data.get("shop_variant_stock") or {}
        if time.time() - context.user_data.get("shop_variant_stock_at", 0) > CACHE_TTL:
            shop_stock = {}

        def available_stock(v):
            db_stock = max(0, int(v.get("stock") or 0))
            displayed = shop_stock.get(str(v.get("id")), db_stock)
            return min(db_stock, max(0, int(displayed)))

        all_out_of_stock = all(available_stock(v) == 0 for v in variants)

        prod_desc = (product.get("description") or "").strip()
        text = (
            f"📦 {product_name}\n"
            f"─────────────────────\n"
        )
        if prod_desc:
            text += f"{prod_desc}\n─────────────────────\n"
        text += "Pilih varian di bawah 👇"
        if all_out_of_stock:
            text += "\n\n❌ Semua varian sedang habis stok."

        # Build inline buttons — 1 per row, callback_data: "variant_{variant_db_id}"
        from berry_menu_visuals import variant_button_label
        rows = []
        for v in variants:
            stock     = available_stock(v)
            name      = v.get("variant_name", "Variant")
            price     = v.get("price", 0)
            vid       = v.get("id")
            btn_label = variant_button_label(name, price, stock)
            rows.append([InlineKeyboardButton(btn_label, callback_data=f"variant_{vid}")])
        rows.append([InlineKeyboardButton("⬅️ Back to Shop", callback_data="shop")])

        kb = InlineKeyboardMarkup(rows)
        removed_ids = await delete_flow_messages(context, context.bot, chat_id, user_id,
                                                 ["shop_list", "product_detail", "variant_select", "error_message"])
        if (update.callback_query and
                update.callback_query.message.message_id not in removed_ids):
            await safe_delete_message(context.bot, chat_id, update.callback_query.message.message_id)
        var_msg = await context.bot.send_message(chat_id, text, reply_markup=kb)
        track_flow_message(context, var_msg, "variant_select")

    except Exception as exc:
        log.error(f"show_variants error: {_safe_error(exc)}", exc_info=True)
        err = "⚠️ Gagal muatkan variants. Sila cuba lagi."
        await delete_flow_messages(context, context.bot, chat_id, user_id, ["error_message"])
        try:
            if update.callback_query:
                err_msg = await update.callback_query.edit_message_text(err, reply_markup=back_shop())
            else:
                err_msg = await update.message.reply_text(err, reply_markup=back_shop())
            track_flow_message(context, err_msg, "error_message")
        except Exception:
            pass

# ─── Product Detail ───────────────────────────────────────────────────────────

async def show_product(update: Update, context: ContextTypes.DEFAULT_TYPE, product_id: int, qty: int = 1):
    """Show product detail with live quantity and total price."""
    _t_prod = time.monotonic()
    chat_id = update.effective_chat.id
    user_id = update.effective_user.id
    qty = max(1, min(qty, 10))   # clamp between 1–10
    cached_products, cached_variants = await _get_cached_products_and_variants()
    log.info(f"[TIMING] show_product cache_ms={int((time.monotonic()-_t_prod)*1000)} product_id={product_id}")
    p = next((x for x in cached_products if x["id"] == product_id), None)
    if not p:
        try:
            rows = await _run_supabase(
                f"products.detail id={product_id}",
                lambda: sb_get("products", f"select=id,name,stock,price,duration,description,auto_delivery,is_active,status&id=eq.{product_id}&limit=1"),
            )
            p = rows[0] if rows else None
        except Exception as exc:
            cached, age = _cached_products(max_age=None)
            p = next((item for item in cached if str(item.get("id")) == str(product_id)), None)
            if p:
                log.warning(f"Supabase product detail fallback id={product_id} cache_age_s={age}: {_safe_error(exc)}")
            else:
                log.warning(f"Supabase product detail failed id={product_id}: {_safe_error(exc)}", exc_info=True)
                err_msg = "⚠️ Gagal muatkan produk. Cuba lagi."
                if update.callback_query:
                    await delete_flow_messages(context, context.bot, chat_id, user_id, ["error_message"])
                    err_msg_obj = await update.callback_query.edit_message_text(err_msg, reply_markup=back_shop())
                else:
                    err_msg_obj = await update.message.reply_text(err_msg, reply_markup=back_shop())
                track_flow_message(context, err_msg_obj, "error_message")
                return

    # Reject inactive/deleted products regardless of source
    if p.get("is_active") is False or str(p.get("status", "active")).lower() in ("inactive", "deleted"):
        err_msg = "⚠️ Product ini tidak lagi tersedia."
        if update.callback_query:
            await delete_flow_messages(context, context.bot, chat_id, user_id, ["error_message"])
            err_msg_obj = await update.callback_query.edit_message_text(err_msg, reply_markup=back_shop())
        else:
            err_msg_obj = await update.message.reply_text(err_msg, reply_markup=back_shop())
        track_flow_message(context, err_msg_obj, "error_message")
        return

    # ── Variant check: use cached variants first, fallback to DB only if needed ──
    db_variants = [v for v in (cached_variants or []) if str(v.get("product_id")) == str(product_id)]
    if not db_variants:
        db_variants = await _fetch_db_variants(product_id)
    log.info(f"[VARIANT DEBUG] product_id={product_id} db_variants count={len(db_variants)} data={db_variants}")
    if db_variants:
        await show_variants(update, context, p, db_variants)
        log.info(f"[TIMING] show_product total_ms={int((time.monotonic()-_t_prod)*1000)} product_id={product_id} mode=variants")
        return

    # A variant from a previously viewed product must never attach to this one.
    context.user_data.pop("selected_variant_id", None)
    context.user_data.pop("selected_variant_desc", None)
    total = round(p["price"] * qty, 2)
    stock = p.get("stock", 0)

    _delivery_note = "• Akaun diberikan selepas bayar.\n• Akaun peribadi, tidak dikongsi."
    _delivery_setting = await _setting('product_delivery_note', _delivery_note)
    product_text = (
        f"📦 {p['name']}\n"
        f"├─ Stock   : {stock} units\n"
        f"├─ Price   : RM {p['price']}\n"
        f"├─ Duration: {p.get('duration', '-')}\n"
        f"└─ Total   : RM {total}\n\n"
        f"{_delivery_setting}"
    )
    if (p.get("description") or "").strip():
        product_text += f"\n\n{p['description'].strip()}"
    product_kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("➖", callback_data=f"qty_minus_{product_id}_{qty}"),
            InlineKeyboardButton(f"  {qty}  ",  callback_data="qty_display"),
            InlineKeyboardButton("➕", callback_data=f"qty_plus_{product_id}_{qty}"),
        ],
        [InlineKeyboardButton(f"🛒 Buy Now  x{qty}  (RM {total})", callback_data=f"buy_{product_id}_{qty}")],
        [InlineKeyboardButton("⬅️ Back to Shop", callback_data="shop")],
    ])

    # Clean up old messages before showing product detail
    removed_ids = await delete_flow_messages(context, context.bot, chat_id, user_id,
                                             ["shop_list", "product_detail", "variant_select", "error_message"])
    if (update.callback_query and
            update.callback_query.message.message_id not in removed_ids):
        await safe_delete_message(context.bot, chat_id, update.callback_query.message.message_id)
    prod_msg = await context.bot.send_message(chat_id, product_text, reply_markup=product_kb)
    track_flow_message(context, prod_msg, "product_detail")
    log.info(f"[TIMING] show_product total_ms={int((time.monotonic()-_t_prod)*1000)} product_id={product_id} mode=detail")

# ─── Quantity ─────────────────────────────────────────────────────────────────

async def qty_adjust(update: Update, context: ContextTypes.DEFAULT_TYPE, product_id: int, current_qty: int, delta: int):
    """Recalculate qty and refresh product detail. Qty is embedded in callback_data, not user_data."""
    new_qty = max(1, min(current_qty + delta, 10))
    await show_product(update, context, product_id, new_qty)


# ─── Netflix Private/Semi Private profile setup (menu item 10; product ID 9) ─

NETFLIX_PRODUCT_ID = 9


def _needs_netflix_profile(product_id: int, variant_label: str | None) -> bool:
    """Only Netflix Private/Semi Private. Sharing and all other items skip this."""
    return (str(product_id) == str(NETFLIX_PRODUCT_ID)
            and bool(re.match(r"^(?:semi\s+private|private)(?:\s|$)",
                              str(variant_label or "").strip(), re.IGNORECASE)))


def _valid_netflix_profile(profile: dict | None) -> bool:
    if not isinstance(profile, dict):
        return False
    name, pin = profile.get("name"), profile.get("pin")
    return (isinstance(name, str) and 1 <= len(name.strip()) <= 32
            and not any(ord(ch) < 32 for ch in name)
            and isinstance(pin, str) and re.fullmatch(r"[0-9]{4}", pin) is not None)


def _netflix_name_prompt():
    return (
        "🍿 NETFLIX PROFILE SETUP\n\n"
        "Sila masukkan nama profile Netflix yang awak nak gunakan.\n\n"
        "Contoh: Lucas\n\n"
        "Taip nama profile dan hantar di chat 👇"
    )


def _netflix_pin_prompt(name: str):
    return (
        "🔐 NETFLIX PROFILE PIN\n\n"
        f"Nama profile: {name} ✅\n\n"
        "Sekarang masukkan PIN 4 digit untuk profile Netflix awak.\n\n"
        "Contoh: 0000\n\n"
        "Taip tepat 4 digit dan hantar di chat 👇"
    )


async def _start_netflix_profile(update, context, pid: int, variant: dict):
    """Collect profile information BEFORE creating an order or showing its QR."""
    if await _offer_existing_unpaid_order(update, context):
        return
    context.user_data["netflix_profile_flow"] = {
        "step": "name",
        "product_id": pid,
        "variant_id": int(variant["id"]),
        "variant_label": str(variant["variant_name"]).strip(),
        "variant_price": float(variant["price"]),
    }
    await _safe_edit_or_send(
        update.callback_query,
        _netflix_name_prompt(),
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("⬅️ Back to Variants", callback_data="netflix_back:variants")
        ]]),
    )


async def _netflix_back(update, context, action: str):
    flow = context.user_data.get("netflix_profile_flow")
    if not isinstance(flow, dict):
        await _safe_edit_or_send(update.callback_query,
            "ℹ️ Sesi profile telah tamat. Pilih pakej Netflix semula.",
            reply_markup=back_shop())
        return
    if action == "variants":
        context.user_data.pop("netflix_profile_flow", None)
        await show_product(update, context, NETFLIX_PRODUCT_ID)
    elif action == "name":
        flow["step"] = "name"
        flow.pop("name", None)
        await _safe_edit_or_send(
            update.callback_query, _netflix_name_prompt(),
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("⬅️ Back to Variants", callback_data="netflix_back:variants")
            ]]),
        )


async def _handle_netflix_profile_text(update, context, text: str) -> bool:
    """Consume only active Netflix setup inputs; never log the customer's PIN."""
    flow = context.user_data.get("netflix_profile_flow")
    if not isinstance(flow, dict):
        return False
    if text == "🏠 Home":
        context.user_data.pop("netflix_profile_flow", None)
        return False
    if flow.get("step") == "name":
        if (not 1 <= len(text) <= 32 or text.startswith("/")
                or any(ord(ch) < 32 for ch in text)):
            await update.message.reply_text(
                "⚠️ Nama profile mesti 1–32 aksara, dalam satu baris. Contoh: Lucas")
            return True
        flow["name"] = text
        flow["step"] = "pin"
        await update.message.reply_text(
            _netflix_pin_prompt(text),
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("⬅️ Tukar Nama Profile", callback_data="netflix_back:name")
            ], [
                InlineKeyboardButton("❌ Back to Variants", callback_data="netflix_back:variants")
            ]]),
        )
        return True
    if flow.get("step") != "pin":
        context.user_data.pop("netflix_profile_flow", None)
        await update.message.reply_text("⚠️ Sesi tamat. Pilih pakej Netflix semula.")
        return True
    if re.fullmatch(r"[0-9]{4}", text) is None:
        await update.message.reply_text(
            "⚠️ PIN mesti tepat 4 digit angka (0–9). Contoh: 0000.",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("⬅️ Tukar Nama Profile", callback_data="netflix_back:name")
            ]]),
        )
        return True
    profile = {"name": flow.get("name"), "pin": text}
    if not _valid_netflix_profile(profile):
        context.user_data.pop("netflix_profile_flow", None)
        await update.message.reply_text("⚠️ Maklumat tak sah. Pilih Netflix semula.")
        return True
    # Never retain the PIN inside user_data after the two-step setup completes.
    context.user_data.pop("netflix_profile_flow", None)
    context.user_data["selected_variant_id"] = flow["variant_id"]
    await create_order(
        update, context, int(flow["product_id"]), 1,
        variant_label=flow["variant_label"],
        variant_price=float(flow["variant_price"]),
        netflix_profile=profile,
    )
    return True


# ─── Canva EDU invitation checkout (Berry Store product 2, variant 14) ──────

def _needs_canva_edu(product_id, variant_id):
    return str(product_id) == "2" and str(variant_id) == "14"


def _valid_canva_email(value):
    if not isinstance(value, str) or len(value) > 254 or value.count("@") != 1:
        return False
    local, domain = value.split("@")
    if not 1 <= len(local) <= 64 or not re.fullmatch(r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~.-]+", local):
        return False
    if local.startswith(".") or local.endswith(".") or ".." in local:
        return False
    labels = domain.split(".")
    return (len(labels) >= 2 and bool(re.fullmatch(r"[A-Za-z]{2,63}", labels[-1]))
            and all(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
                    for label in labels))


async def _notify_canva_edu_owner(context, order, order_id):
    if not _needs_canva_edu(order.get("product_id"), order.get("variant_id")):
        return
    email = order.get("canva_edu_email")
    if not _valid_canva_email(email):
        # Historical orders may predate email collection. Never fabricate an address.
        try:
            await context.bot.send_message(chat_id=ADMIN_ID,
                text=f"⚠️ Canva EDU order {order_id}: email belum direkodkan. Hubungi customer melalui Support.")
        except Exception:
            pass
        return
    try:
        await context.bot.send_message(chat_id=ADMIN_ID, text=email, parse_mode=None)
    except Exception as exc:
        log.warning("[CANVA_EDU] owner email delivery failed order=%s error=%s", order_id, type(exc).__name__)
        try:
            await context.bot.send_message(chat_id=ADMIN_ID,
                text=f"⚠️ Canva EDU order {order_id}: email delivery failed. Retrieve using /canvaemail {order_id}.")
        except Exception:
            pass


async def _start_canva_edu_email(update, context, pid, variant):
    if await _offer_existing_unpaid_order(update, context):
        return
    context.user_data["canva_edu_email_flow"] = {
        "product_id": pid,
        "variant_id": int(variant["id"]),
        "variant_label": str(variant["variant_name"]).strip(),
        "variant_price": float(variant["price"]),
    }
    await _safe_edit_or_send(
        update.callback_query,
        "📧 CANVA EDU\n\nSila masukkan alamat email untuk menerima invitation Canva EDU.\n\n"
        "Contoh: lucas@gmail.com\n\nPastikan email anda betul.",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("⬅️ Back to Variants", callback_data=f"product_{pid}")
        ]]),
    )


async def _handle_canva_edu_email_text(update, context, text):
    flow = context.user_data.get("canva_edu_email_flow")
    if not isinstance(flow, dict):
        return False
    if text == "🏠 Home":
        context.user_data.pop("canva_edu_email_flow", None)
        return False
    if not _valid_canva_email(text):
        await update.message.reply_text(
            "⚠️ Email tidak sah. Sila masukkan email yang betul. Contoh: lucas@gmail.com",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("⬅️ Back to Variants", callback_data=f"product_{flow['product_id']}")
            ]]),
        )
        return True
    context.user_data.pop("canva_edu_email_flow", None)
    context.user_data["selected_variant_id"] = flow["variant_id"]
    await create_order(update, context, int(flow["product_id"]), 1,
                       variant_label=flow["variant_label"],
                       variant_price=float(flow["variant_price"]), canva_edu_email=text)
    return True


# ─── Create Order ─────────────────────────────────────────────────────────────

def _register_checkout_customer(user) -> bool:
    """Idempotently create a missing Telegram customer before any paid order.

    Only a service-role request may create customers. Do not upsert an existing
    global user ID: that could silently move another tenant's customer.
    """
    if not SUPABASE_SERVICE_KEY:
        raise RuntimeError("Customer registration requires the service-role key")
    user_id = int(user.id)
    if user_id <= 0:
        raise ValueError("Invalid Telegram user ID")
    lookup = f"select=id&id=eq.{user_id}&limit=1"
    if sb_admin_get("users", lookup):
        return True
    try:
        sb_admin_post("users", {
            "id": user_id,
            "username": getattr(user, "username", None) or "",
            "first_name": getattr(user, "first_name", None) or "",
        })
    except _httpx.HTTPStatusError as exc:
        # A concurrent registration may have inserted the same ID. Only
        # accept it if a fresh tenant-scoped SELECT can see the customer.
        if exc.response.status_code != 409:
            raise
    return bool(sb_admin_get("users", lookup))


async def _ensure_checkout_customer(update, context) -> bool:
    """Block checkout with a clear retry path if registration is unavailable."""
    try:
        registered = await _run_supabase(
            "users.checkout_registration",
            lambda: _register_checkout_customer(update.effective_user),
            attempts=1,
        )
        if registered:
            return True
    except Exception as exc:
        log.warning("[CHECKOUT] customer registration unavailable: %s", _safe_error(exc))
    await context.bot.send_message(
        update.effective_chat.id,
        "⚠️ Akaun belum berjaya disahkan. Cuba tekan /start semula sebelum checkout. "
        "Tiada order atau bayaran baharu dibuat.",
        reply_markup=back_shop(),
    )
    return False


async def _offer_existing_unpaid_order(update, context, order=None) -> bool:
    """Shared checkout guard for shop, Turnitin and Berry Credits QR orders.

    Unpaid orders can resume payment or cancel immediately. Orders with receipts
    can be viewed and a cancellation review requested; never collect payment twice.
    """
    uid = update.effective_user.id
    if not await _ensure_checkout_customer(update, context):
        return True
    if order is None:
        try:
            rows = await _run_supabase(
                f"orders.unpaid_guard user={uid}",
                lambda: sb_get(
                    "orders",
                    f"select=id,product_name,amount,status&user_id=eq.{uid}"
                    "&status=in.(pending,waiting,waiting_approval)"
                    "&order=created_at.asc,id.asc&limit=1",
                ),
            )
            order = rows[0] if rows else None
        except Exception as exc:
            log.warning("[PAYMENT] existing order lookup unavailable: %s", _safe_error(exc))
            await context.bot.send_message(
                update.effective_chat.id,
                "⚠️ Tak dapat semak order lama sekarang. Cuba lagi sebentar ya.",
            )
            return True  # Fail closed: do not risk creating a duplicate charge.
    if not order:
        return False

    oid = str(order.get("id") or "")
    status = str(order.get("status") or "")
    if not oid or status not in ("pending", "waiting", "waiting_approval"):
        return False
    if status == "pending":
        message = (
            "🧾 Awak masih ada order yang belum dibayar.\n\n"
            f"📦 {order.get('product_name') or 'Tempahan Berry Store'}\n"
            f"Order: {oid}\n"
            f"Jumlah: RM {order.get('amount') or '0.00'}\n\n"
            "Nak teruskan bayaran yang tadi atau batalkan dulu? 👇"
        )
        buttons = [
            [InlineKeyboardButton("💳 Continue Previous Order", callback_data=f"pay:{oid}")],
            [InlineKeyboardButton("❌ Cancel Previous Order", callback_data=f"cancel_order:{oid}")],
            [InlineKeyboardButton("📦 My Orders", callback_data="myorders")],
        ]
    else:
        message = (
            "⏳ Order lama awak masih dalam semakan bayaran.\n\n"
            f"📦 {order.get('product_name') or 'Tempahan Berry Store'}\n"
            f"Order: {oid}\n"
            "Resit dah dihantar. Untuk keselamatan, jangan buat bayaran kedua.\n"
            "Awak boleh semak order lama atau mohon pembatalan."
        )
        buttons = [
            [InlineKeyboardButton("📦 Continue Previous Order", callback_data=f"order_view:{oid}")],
            [InlineKeyboardButton("❌ Cancel Previous Order", callback_data=f"cancel_review:{oid}")],
            [InlineKeyboardButton("📦 My Orders", callback_data="myorders")],
        ]

    active_msg = await context.bot.send_message(
        update.effective_chat.id, message,
        reply_markup=InlineKeyboardMarkup(buttons),
    )
    track_flow_message(context, active_msg, "active_order")
    return True


async def create_order(update: Update, context: ContextTypes.DEFAULT_TYPE, product_id: int, qty: int, *, variant_label: str = None, variant_price: float = None, netflix_profile: dict | None = None, canva_edu_email: str | None = None):
    _t_create = time.monotonic()
    user = update.effective_user
    chat_id = update.effective_chat.id
    log.info(f"[CREATE_ORDER] product_id={product_id} qty={qty} variant={variant_label!r} user={user.id}")

    # Duplicate order creation lock
    lock_user = f"create_order:{user.id}"
    if context.user_data.get(lock_user):
        log.info(f"[CREATE_ORDER] blocked duplicate click user={user.id}")
        return
    context.user_data[lock_user] = True
    p = next((item for item in (context.user_data.get("shop_products") or []) if str(item.get("id")) == str(product_id)), None)
    if not p:
        cached, _age = _cached_products(max_age=None)
        p = next((item for item in cached if str(item.get("id")) == str(product_id)), None)

    # Never accept a cached-only product at checkout, even if its menu was shown.
    try:
        rows = await _run_supabase(
            f"products.order_fetch id={product_id}",
            lambda: sb_get(
                "products",
                f"select=id,name,stock,price,auto_delivery,is_active,status&id=eq.{product_id}&limit=1",
            ),
        )
        if not rows:
            raise LookupError("Product missing from active tenant")
        p = {**(p or {}), **rows[0]}
    except Exception as exc:
        context.user_data.pop(lock_user, None)
        log.warning("[CREATE_ORDER] live product validation failed id=%s: %s",
                    product_id, _safe_error(exc))
        await delete_flow_messages(context, context.bot, chat_id, user.id, ["error_message"])
        err_msg = await context.bot.send_message(
            chat_id, "⚠️ Tak dapat semak produk sekarang. Cuba lagi selepas beberapa saat.",
            reply_markup=back_shop(),
        )
        track_flow_message(context, err_msg, "error_message")
        return
    if (p.get("is_active") is False
            or str(p.get("status", "active")).lower() in ("inactive", "deleted")):
        context.user_data.pop(lock_user, None)
        await context.bot.send_message(
            chat_id, "⚠️ Produk ini tidak lagi tersedia. Sila pilih produk lain.",
            reply_markup=back_shop(),
        )
        return

    # For variant orders the stock was already validated in on_button; only
    # check product-level stock for non-variant orders.
    if variant_price is None and int(p.get("stock") or 0) < qty:
        context.user_data.pop(lock_user, None)
        await delete_flow_messages(context, context.bot, chat_id, user.id, ["error_message"])
        err_msg = await context.bot.send_message(chat_id, "⚠️ Stok tidak mencukupi!", reply_markup=back_shop())
        track_flow_message(context, err_msg, "error_message")
        return

    if variant_price is not None:
        _variant_id = context.user_data.get("selected_variant_id") or None
        if not _variant_id:
            context.user_data.pop(lock_user, None)
            await context.bot.send_message(
                chat_id, "⚠️ Sesi pakej tamat. Sila pilih variant semula.",
                reply_markup=back_shop(),
            )
            return
        if _variant_id:
            try:
                var_rows = await _run_supabase(
                    f"product_variants.revalidate id={_variant_id}",
                    lambda: sb_get(
                        "product_variants",
                        f"select=id,variant_name,stock,price,description,product_id&id=eq.{_variant_id}&limit=1",
                    ),
                )
                live_v = var_rows[0] if var_rows else None
                if not live_v:
                    context.user_data.pop(lock_user, None)
                    await delete_flow_messages(context, context.bot, chat_id, user.id, ["error_message"])
                    err_msg = await context.bot.send_message(chat_id, "⚠️ Varian ini telah habis stok.", reply_markup=back_shop())
                    track_flow_message(context, err_msg, "error_message")
                    return
                live_stock = int(live_v.get("stock") or 0)
                if live_stock < qty:
                    context.user_data.pop(lock_user, None)
                    await delete_flow_messages(context, context.bot, chat_id, user.id, ["error_message"])
                    err_msg = await context.bot.send_message(chat_id, "⚠️ Stok varian tidak mencukupi!", reply_markup=back_shop())
                    track_flow_message(context, err_msg, "error_message")
                    return
                if str(live_v.get("product_id")) != str(product_id):
                    context.user_data.pop(lock_user, None)
                    await delete_flow_messages(context, context.bot, chat_id, user.id, ["error_message"])
                    err_msg = await context.bot.send_message(chat_id, "⚠️ Variant tidak ditemui.", reply_markup=back_shop())
                    track_flow_message(context, err_msg, "error_message")
                    return
                variant_price = float(live_v.get("price"))
                variant_label = str(live_v.get("variant_name") or variant_label or "")
                # A Netflix profile checkout must still target the original
                # Private/Semi Private variant, not a concurrently changed one.
                if netflix_profile is not None and not _needs_netflix_profile(product_id, variant_label):
                    context.user_data.pop(lock_user, None)
                    await context.bot.send_message(chat_id, "⚠️ Pakej Netflix berubah. Pilih pakej semula.", reply_markup=back_shop())
                    return
                context.user_data["selected_variant_desc"] = live_v.get("description") or context.user_data.get("selected_variant_desc") or ""
            except Exception as exc:
                context.user_data.pop(lock_user, None)
                log.warning(f"[VARIANT] live revalidate failed id={_variant_id}: {_safe_error(exc)}")
                await delete_flow_messages(context, context.bot, chat_id, user.id, ["error_message"])
                err_msg = await context.bot.send_message(chat_id, "⚠️ Ralat variant. Sila cuba lagi.", reply_markup=back_shop())
                track_flow_message(context, err_msg, "error_message")
                return

    # No bypass: Netflix Private/Semi Private requires a validated profile
    # even if an older/non-profile callback reaches create_order directly.
    if (variant_label is not None and _needs_netflix_profile(product_id, variant_label)
            and not _valid_netflix_profile(netflix_profile)):
        context.user_data.pop(lock_user, None)
        await context.bot.send_message(chat_id,
            "⚠️ Lengkapkan nama profile dan PIN Netflix sebelum checkout.",
            reply_markup=back_shop())
        return

    # Canva is a variant-only product. Old direct-buy buttons must not bypass selection.
    if str(product_id) == "2" and variant_price is None:
        context.user_data.pop(lock_user, None)
        await context.bot.send_message(chat_id, "⚠️ Sila pilih pakej Canva semula.", reply_markup=back_shop())
        return

    # Require the invitation email for the confirmed EDU variant, not Canva Pro.
    is_canva_edu = (str(product_id) == "2" and variant_price is not None
                    and _needs_canva_edu(product_id, context.user_data.get("selected_variant_id")))
    if (is_canva_edu and not _valid_canva_email(canva_edu_email)) or (canva_edu_email is not None and not is_canva_edu):
        context.user_data.pop(lock_user, None)
        await context.bot.send_message(chat_id, "⚠️ Sila lengkapkan email Canva EDU sebelum checkout.", reply_markup=back_shop())
        return

    # ── Shared unpaid-order prompt, including a pending Turnitin / AI Top Up. ──
    try:
        existing_unpaid = await _offer_existing_unpaid_order(update, context)
    except Exception:
        context.user_data.pop(lock_user, None)
        raise
    if existing_unpaid:
        context.user_data.pop(lock_user, None)
        return

    order_id      = f"ORD{random.randint(10000, 99999)}{user.id}"
    price_to_use  = variant_price if variant_price is not None else p["price"]
    product_name  = f"{p['name']} — {variant_label}" if variant_label else p["name"]
    total         = round(price_to_use * qty, 2)
    print(f"[CREATE_ORDER] Inserting order {order_id} total=RM{total} product_name={product_name!r}")
    # Only a confirmed variant purchase may carry a variant ID.
    _variant_id = (context.user_data.get("selected_variant_id")
                   if variant_price is not None else None)
    if variant_price is None:
        context.user_data.pop("selected_variant_id", None)
        context.user_data.pop("selected_variant_desc", None)
    try:
        inserted_rows = await _run_supabase(
            f"orders.insert id={order_id}",
            lambda: sb_post("orders", {
                "id": order_id, "user_id": user.id, "username": user.username or "",
                "product_id": product_id, "product_name": product_name,
                "quantity": qty, "amount": total, "status": "pending",
                "variant_id": _variant_id,
                **({"canva_edu_email": canva_edu_email} if is_canva_edu else {}),
            }),
            attempts=1,
        )
        # Use the real database row id returned from Supabase
        if inserted_rows and inserted_rows[0].get("id"):
            order_id = inserted_rows[0]["id"]
    except Exception as exc:
        context.user_data.pop(lock_user, None)
        log.warning("Supabase create_order insert: %s", type(exc).__name__ if is_canva_edu else _safe_error(exc))
        await delete_flow_messages(context, context.bot, chat_id, user.id, ["error_message"])
        err_msg = await context.bot.send_message(chat_id, "⚠️ Ralat berlaku. Sila cuba lagi atau tekan 💬 Support dalam bot", reply_markup=back_shop())
        track_flow_message(context, err_msg, "error_message")
        return

    log.info(f"Order created: {order_id} by {user.id}")
    context.user_data[f"qty_{product_id}"] = 1

    if is_canva_edu:
        try:
            await delete_flow_messages(context, context.bot, chat_id, user.id,
                                       ["variant_select", "product_detail", "active_order", "error_message"])
            await context.bot.send_message(chat_id, "✅ Email Canva EDU diterima! Sila teruskan pembayaran.")
            await send_shop_payment_methods(context, chat_id, user.id,
                                    {"id": order_id, "product_name": product_name, "quantity": qty, "amount": total, "status": "pending"}, order_id)
        finally:
            context.user_data.pop(lock_user, None)
        return

    if netflix_profile is not None:
        # The owner gets ONE combined private message, after order creation
        # and before payment QR. Do not publish the PIN or log its value.
        try:
            if not ADMIN_ID:
                raise RuntimeError("Netflix admin notification is not configured")
            await context.bot.send_message(
                chat_id=ADMIN_ID,
                text=(
                    "🍿 NETFLIX PROFILE REQUEST\n\n"
                    f"📦 Pakej: {variant_label}\n"
                    f"🧾 Order: {order_id}\n"
                    f"👤 Customer ID: {user.id}\n"
                    f"Nama profile: {netflix_profile['name']}\n"
                    f"PIN 4 digit: {netflix_profile['pin']}\n"
                    "💳 Status: Menunggu pembayaran"
                ),
            )
        except Exception as exc:
            # Fail closed: never expose the QR when the owner did not receive
            # the required setup details. Release any just-created unpaid order.
            log.warning("[NETFLIX] owner delivery failed for order %s: %s",
                        order_id, type(exc).__name__)
            try:
                changed = await _run_supabase(
                    f"orders.netflix_unnotified_cancel id={order_id}",
                    lambda: sb_patch(
                        "orders",
                        f"id=eq.{order_id}&user_id=eq.{user.id}&status=eq.pending",
                        {"status": "cancelled"},
                    ),
                    attempts=1,
                )
            except Exception as cancel_exc:
                log.warning("[NETFLIX] cleanup failed for order %s: %s",
                            order_id, type(cancel_exc).__name__)
                changed = []
            await context.bot.send_message(
                chat_id,
                ("⚠️ Tak dapat hantar maklumat profile kepada admin. "
                 + ("Order ini dibatalkan, cuba semula."
                    if changed else f"Order {order_id} belum dapat disahkan; hubungi Support sebelum bayar.")),
                reply_markup=back_shop(),
            )
            context.user_data.pop(lock_user, None)
            return
        # QR is shown immediately after PIN, without an extra Proceed step.
        await delete_flow_messages(context, context.bot, chat_id, user.id,
                                   ["variant_select", "product_detail", "active_order", "error_message"])
        await context.bot.send_message(
            chat_id, "✅ Maklumat profile Netflix diterima! Sila teruskan pembayaran."
        )
        try:
            await send_shop_payment_methods(
                context, chat_id, user.id,
                {"id": order_id, "product_name": product_name, "quantity": qty, "amount": total, "status": "pending"}, order_id,
            )
        finally:
            context.user_data.pop(lock_user, None)
        return

    _order_title = await _setting('order_summary_title', '🧾 ORDER SUMMARY')
    _order_proceed = await _setting('order_proceed_msg', 'Sila teruskan ke pembayaran.')
    _variant_desc = context.user_data.get("selected_variant_desc") or ""
    summary_text = (
        f"{_order_title}\n─────────────────────\n"
        f"• Produk  : {product_name}\n"
        f"• Quantity: {qty}\n"
        f"• Harga   : RM {price_to_use}\n"
        f"• Total   : RM {total}\n"
    )
    if _variant_desc:
        summary_text += f"\n{_variant_desc}\n"
    summary_text += f"\n{_order_proceed}"
    removed_ids = await delete_flow_messages(context, context.bot, chat_id, user.id,
                                             ["order_summary", "active_order", "product_detail", "variant_select", "error_message"])
    if (update.callback_query and
            update.callback_query.message.message_id not in removed_ids):
        await safe_delete_message(context.bot, chat_id, update.callback_query.message.message_id)
    summary_msg = await context.bot.send_message(
        chat_id,
        summary_text,
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("💳 Proceed to Payment", callback_data=f"pay:{order_id}")],
            [InlineKeyboardButton("❌ Cancel Order",        callback_data=f"cancel_order:{order_id}")],
        ]),
    )
    track_flow_message(context, summary_msg, "order_summary")
    context.user_data.pop(lock_user, None)
    log.info(f"[TIMING] create_order total_ms={int((time.monotonic()-_t_create)*1000)} product_id={product_id} order_id={order_id}")

# ─── Payment ──────────────────────────────────────────────────────────────────

def _payment_reopen_allowed(user_data, order_id: str, *, now=None) -> bool:
    """Debounce quick taps without permanently hiding an unpaid order's QR."""
    current = time.monotonic() if now is None else now
    previous = user_data.setdefault("payment_last_opened", {}).get(order_id)
    if previous is not None and current - float(previous) < 2:
        return False
    user_data["payment_last_opened"][order_id] = current
    return True


async def _refresh_payment_settings():
    """Force-refresh payment/banner settings from Supabase, bypassing cache."""
    global _bot_settings
    keys = ["payment_qr_file_id", "payment_qr_url", "banner_file_id", "banner_url",
            "payment_title", "payment_instruction", "payment_button_instruction"]
    # Remove stale cached values so _setting() re-fetches from Supabase
    for k in keys:
        _bot_settings.pop(k, None)
    # Fetch fresh values and update cache
    try:
        rows = await asyncio.to_thread(
            lambda: sb_get("bot_settings", "select=key,value")
        )
        if rows:
            for r in rows:
                rk = r.get("key")
                if rk in keys:
                    _bot_settings[rk] = r.get("value") or ""
        _qr_url_val = _bot_settings.get("payment_qr_url", "")
        _qr_file_val = _bot_settings.get("payment_qr_file_id", "")
        log.info(f"[PAYMENT_SETTINGS] refreshed for tenant_id={TENANT_ID}")
        log.info(f"[PAYMENT_SETTINGS] payment_qr_file_id present={'yes' if _qr_file_val else 'no'}")
        log.info(f"[PAYMENT_SETTINGS] payment_qr_url present={'yes' if _qr_url_val else 'no'}")
        if _qr_url_val:
            log.info(f"[PAYMENT_SETTINGS] payment_qr_url value prefix={_qr_url_val[:60]!r}")
    except Exception as exc:
        log.warning(f"[PAYMENT_SETTINGS] refresh failed: {_safe_error(exc)}")


async def _get_tenant_qr() -> tuple[str, str]:
    """Get tenant-specific QR as (file_id, url). Always fetches fresh from Supabase."""
    file_id = ""
    url = ""
    try:
        rows = await asyncio.to_thread(
            lambda: sb_get("bot_settings", "select=key,value&key=in.(payment_qr_file_id,payment_qr_url)")
        )
        if rows:
            for r in rows:
                rk = r.get("key")
                rv = r.get("value") or ""
                if rk == "payment_qr_file_id":
                    file_id = rv
                elif rk == "payment_qr_url":
                    url = rv
        log.info(f"[QR_FETCH] tenant_id={TENANT_ID} file_id={'yes' if file_id else 'no'} url={'yes' if url else 'no'}")
        if url:
            log.info(f"[QR_FETCH] url prefix={url[:60]!r}")
    except Exception as exc:
        log.warning(f"[QR_FETCH] failed: {_safe_error(exc)}")
    return file_id, url


def _hitpay_order_test_enabled():
    return bool(_hitpay_sandbox is not None and
                _get_env("BERRY_HITPAY_SANDBOX_ORDER_TEST", "false").lower() == "true")


async def _hitpay_order_test(update, context):
    from hitpay_checkout_binding import run_linked_preview
    def read_order(oid, uid):
        rows = sb_get("orders", f"select=id,user_id,amount,status,receipt_file_id,product_name,product_id,quantity&id=eq.{oid}&user_id=eq.{uid}&limit=1")
        return rows[0] if rows else None

    async def validate_turnitin(ctx, oid, uid):
        flow = _turnitin_service(ctx)
        if flow is None or not flow.allowed(uid):
            return False
        row = await flow.call("customer_status", p_user=uid, p_order_id=oid)
        return isinstance(row, dict) and row.get("state") == "pending_payment"

    await run_linked_preview(update, context, _hitpay_sandbox, ADMIN_ID,
                             read_order, validate_turnitin, _hitpay_order_test_enabled())


async def send_shop_payment_methods(context, chat_id: int, user_id: int, order: dict, order_id: str):
    """Display the shared payment chooser. Only the existing manual QR is available."""
    product, separator, plan = str(order.get("product_name") or "Berry Store product").partition(" — ")
    if str(order_id).startswith("BT"):
        topup = _topup_plan_for_order(order)
        if topup:
            product, separator, plan = "Berry Credits Top Up", " — ", topup[1][0]
    amount = Decimal(str(order["amount"]))
    quantity = order.get("quantity")
    summary = (
        "🍓 BERRY STORE | CHECKOUT\n"
        f"Order ID: {order_id}\n"
        "Status: Awaiting Payment\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"Product: {product}\n"
        + (f"Plan: {plan}\n" if separator and plan else "")
        + (f"Quantity: {quantity}\n" if quantity is not None else "")
        + f"Total: RM {amount:.2f}\n\nChoose your payment method:"
    )
    menu = await context.bot.send_message(
        chat_id, summary,
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🧪 DuitNow QR (Sandbox)", callback_data=f"hp_order_test:{order_id}")]
            if _hitpay_order_test_enabled() and user_id == ADMIN_ID and chat_id == ADMIN_ID else
            [InlineKeyboardButton("🔒 DuitNow QR (Auto) · Soon", callback_data="berry_pay_soon")],
            [InlineKeyboardButton("PayPal · Soon", callback_data="berry_pay_soon"),
             InlineKeyboardButton("USDT · Soon", callback_data="berry_pay_soon")],
            [InlineKeyboardButton("📲 QRIS / PayNow / TnG (Manual)", callback_data=f"berry_pay_manual:{order_id}")],
            [InlineKeyboardButton("✖ Cancel Order", callback_data=f"cancel_order:{order_id}")],
        ]),
    )
    await delete_flow_messages(context, context.bot, chat_id, user_id, ["payment_method"])
    track_flow_message(context, menu, "payment_method")


async def _verified_manual_qr_photo(bot, file_id):
    """Download owner QR and validate exact payload in the final artwork."""
    from berry_payment_artwork import manual_qr_png
    qr_file = await bot.get_file(file_id, read_timeout=8, connect_timeout=5)
    if qr_file.file_size is not None and qr_file.file_size > 5_000_000:
        raise ValueError("QR image too large for artwork")
    raw_qr = await qr_file.download_as_bytearray(read_timeout=8, connect_timeout=5)
    return await asyncio.to_thread(manual_qr_png, bytes(raw_qr))


async def _verified_manual_qr_url(url):
    """Fetch only the configured project's public storage QR; never follow redirects."""
    from urllib.parse import urlsplit
    from berry_payment_artwork import manual_qr_png
    target = urlsplit(url)
    project = urlsplit(SUPABASE_URL)
    if (target.scheme != "https" or target.netloc != project.netloc
            or not target.path.startswith("/storage/v1/object/public/")
            or target.username or target.password):
        raise ValueError("QR URL is not trusted project public storage")
    raw = bytearray()
    async with _httpx.AsyncClient(timeout=8, follow_redirects=False) as client:
        async with client.stream("GET", url) as response:
            response.raise_for_status()
            async for chunk in response.aiter_bytes():
                raw.extend(chunk)
                if len(raw) > 5_000_000:
                    raise ValueError("QR image too large for artwork")
    return await asyncio.to_thread(manual_qr_png, bytes(raw))


async def _manual_qr_startup_check(context):
    """Read-only owner QR verification; no customer messages, orders or payments."""
    try:
        file_id, url = await _get_tenant_qr()
        if file_id:
            try:
                await _verified_manual_qr_photo(context.bot, file_id)
            except Exception:
                if not url:
                    raise
                await _verified_manual_qr_url(url)
        elif url:
            await _verified_manual_qr_url(url)
        else:
            log.warning("[QR_VERIFY] SKIP: no QR configured")
            return
        log.info("[QR_VERIFY] PASS: original QR payload matches template and compression checks; shared manual checkout")
    except Exception as exc:
        log.warning("[QR_VERIFY] FALLBACK: original QR retained (%s)", type(exc).__name__)


async def send_payment_page(context, chat_id: int, user_id: int, order: dict, order_id: str):
    """Shared payment page: sends QR + action buttons.
    Used by both new orders (Proceed to Payment) and active pending orders (Continue Payment).
    Does NOT send admin notification — caller decides."""
    # Force-fresh settings so QR changes appear immediately (not stale cache)
    await _refresh_payment_settings()
    _qr_file_id, _qr_url = await _get_tenant_qr()
    # Sync fresh QR values into cache so _setting() calls below use latest
    _bot_settings["payment_qr_file_id"] = _qr_file_id
    _bot_settings["payment_qr_url"] = _qr_url
    qr_sent = False
    _pay_title = await _setting('payment_title', '💳 PAYMENT DETAILS')
    _pay_instruction = await _setting('payment_instruction', 'Scan QR code below to pay 👇')

    log.info(f"[PAYMENT] send_payment_page order_id={order_id} user_id={user_id} "
             f"tenant_id={TENANT_ID} qr_file_id={'yes' if _qr_file_id else 'no'} "
             f"qr_url={'yes' if _qr_url else 'no'} order_status={order.get('status')}")

    caption = (
        f"{_pay_title}\n\n"
        f"Order ID: {order_id}\n"
        f"Amount: RM {order['amount']}\n\n"
        f"{_pay_instruction}"
    )

    if _qr_file_id:
        # Keep the owner-configured QR as the sole source of payment details.
        # The artwork is presentation only; the original remains the fallback.
        photo = _qr_file_id
        try:
            photo = await _verified_manual_qr_photo(context.bot, _qr_file_id)
            log.info("[QR_VERIFY] PASS: manual checkout QR payload verified")
        except Exception as exc:
            log.warning("[PAYMENT] manual artwork unavailable: %s", type(exc).__name__)
        try:
            if photo is not _qr_file_id:
                try:
                    qr_msg = await context.bot.send_photo(
                        chat_id=chat_id, photo=photo, caption=caption)
                except Exception:
                    qr_msg = await context.bot.send_photo(
                        chat_id=chat_id, photo=_qr_file_id, caption=caption)
            else:
                qr_msg = await context.bot.send_photo(
                    chat_id=chat_id, photo=_qr_file_id, caption=caption)
            qr_sent = True
            track_flow_message(context, qr_msg, "payment_qr")
            log.info(f"[PAYMENT] QR sent via file_id order_id={order_id}")
        except Exception as exc:
            log.warning(f"[PAYMENT] file_id failed: {_safe_error(exc)}")
    if not qr_sent and _qr_url:
        photo = _qr_url
        try:
            photo = await _verified_manual_qr_url(_qr_url)
            log.info("[QR_VERIFY] PASS: manual checkout QR payload verified from storage")
        except Exception as exc:
            log.warning("[PAYMENT] manual URL artwork unavailable: %s", type(exc).__name__)
        try:
            try:
                qr_msg = await context.bot.send_photo(
                    chat_id=chat_id, photo=photo, caption=caption)
            except Exception:
                if photo is _qr_url:
                    raise
                qr_msg = await context.bot.send_photo(
                    chat_id=chat_id, photo=_qr_url, caption=caption)
            qr_sent = True
            track_flow_message(context, qr_msg, "payment_qr")
            log.info(f"[PAYMENT] QR sent via URL order_id={order_id}")
        except Exception as exc:
            log.warning(f"[PAYMENT] URL failed: {_safe_error(exc)}")
    if not qr_sent:
        try:
            qr_msg = await context.bot.send_message(
                chat_id=chat_id,
                text=(
                    f"{_pay_title}\n\n"
                    f"Order ID: {order_id}\n"
                    f"Amount: RM {order['amount']}\n\n"
                    f"⚠️ Payment QR is not configured yet. Please contact the store owner."
                ),
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("❌ Cancel Order", callback_data=f"cancel_order:{order_id}")],
                ]),
            )
            track_flow_message(context, qr_msg, "payment_qr")
            log.warning(f"[PAYMENT] QR not configured for tenant")
        except Exception as exc:
            log.warning(f"[PAYMENT] text fallback failed: {_safe_error(exc)}", exc_info=True)
    else:
        try:
            await context.bot.send_message(
                chat_id=chat_id,
                text=await _setting("payment_button_instruction", "After payment, click the button below:"),
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("✅ I Have Paid",  callback_data=f"paid:{order_id}")],
                    [InlineKeyboardButton("❌ Cancel Order", callback_data=f"cancel_order:{order_id}")],
                ]),
            )
        except Exception as exc:
            log.error(f"[PAYMENT] send action buttons failed: {_safe_error(exc)}")


async def show_payment(update: Update, context: ContextTypes.DEFAULT_TYPE, order_id: str, *, manual=False):
    """Validate order and delegate to send_payment_page. Called for new and active orders."""
    _t_pay = time.monotonic()
    chat_id = update.effective_chat.id
    user_id = update.effective_user.id
    try:
        rows = await _run_supabase(
            f"orders.payment id={order_id}",
            lambda: sb_get("orders", f"select=id,user_id,amount,status,username,product_name,quantity&id=eq.{order_id}&limit=1"),
        )
        order = rows[0] if rows else None
        if not order:
            log.warning(f"[PAYMENT] order not found order_id={order_id} user_id={user_id}")
            await delete_flow_messages(context, context.bot, chat_id, user_id, ["error_message"])
            err_msg = await context.bot.send_message(chat_id, "⚠️ Order tidak dijumpai.", reply_markup=back_shop())
            track_flow_message(context, err_msg, "error_message")
            return
        if str(order.get("user_id")) != str(user_id) and (manual or user_id != ADMIN_ID):
            log.warning(f"[SECURITY] Blocked payment view non-owner user_id={user_id} order_id={order_id}")
            await delete_flow_messages(context, context.bot, chat_id, user_id, ["error_message"])
            err_msg = await context.bot.send_message(chat_id, "⛔ Order ini bukan milik anda.", reply_markup=back_shop())
            track_flow_message(context, err_msg, "error_message")
            return
        if order.get("status") != "pending":
            await context.bot.send_message(
                chat_id,
                f"ℹ️ Order {order_id} bukan lagi pending. "
                "Semak My Orders; jangan buat pembayaran kedua.",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("📦 My Orders", callback_data="myorders")],
                ]),
            )
            return
        log.info(f"[PAYMENT] order validated order_id={order_id} user_id={user_id} status={order.get('status')} amount={order.get('amount')}")
    except Exception as exc:
        log.exception(f"[PAYMENT] Supabase fetch failed order_id={order_id} user_id={user_id}")
        await delete_flow_messages(context, context.bot, chat_id, user_id, ["error_message"])
        err_msg = await context.bot.send_message(chat_id, "⚠️ Gagal muatkan maklumat pembayaran.", reply_markup=back_shop())
        track_flow_message(context, err_msg, "error_message")
        return

    if manual or not str(order_id).startswith(("ORD", "BT", "TT")):
        await send_payment_page(context, chat_id, user_id, order, order_id)
    else:
        await send_shop_payment_methods(context, chat_id, user_id, order, order_id)
    log.info(f"[TIMING] show_payment total_ms={int((time.monotonic()-_t_pay)*1000)} order_id={order_id}")
    return True

# ─── Paid / Receipt ───────────────────────────────────────────────────────────

async def handle_paid(update: Update, context: ContextTypes.DEFAULT_TYPE, order_id: str):
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id
    try:
        rows = await _run_supabase(
            f"orders.paid_validate id={order_id}",
            lambda: sb_get("orders", f"select=id,user_id,status&id=eq.{order_id}&limit=1"),
        )
        order = rows[0] if rows else None
        if not order:
            await delete_flow_messages(context, context.bot, chat_id, user_id, ["error_message"])
            err_msg = await context.bot.send_message(chat_id, "⚠️ Order tidak dijumpai.", reply_markup=back_shop())
            track_flow_message(context, err_msg, "error_message")
            return
        if str(order.get("user_id")) != str(user_id):
            log.warning(f"[SECURITY] Blocked paid action non-owner user_id={user_id} order_id={order_id}")
            await delete_flow_messages(context, context.bot, chat_id, user_id, ["error_message"])
            err_msg = await context.bot.send_message(chat_id, "⛔ Order ini bukan milik anda.", reply_markup=back_shop())
            track_flow_message(context, err_msg, "error_message")
            return
        status = str(order.get("status") or "")
        if status != "pending":
            await delete_flow_messages(context, context.bot, chat_id, user_id, ["error_message"])
            err_msg = await context.bot.send_message(
                chat_id,
                f"⚠️ Order ini tidak boleh ditandakan sebagai dibayar kerana status semasa ialah: {status or '-'}",
                reply_markup=back_shop(),
            )
            track_flow_message(context, err_msg, "error_message")
            return
    except Exception as exc:
        log.exception(f"[PAID] Validation failed order_id={order_id} user_id={user_id}")
        await delete_flow_messages(context, context.bot, chat_id, user_id, ["error_message"])
        err_msg = await context.bot.send_message(chat_id, "⚠️ Gagal semak order. Sila cuba lagi.", reply_markup=back_shop())
        track_flow_message(context, err_msg, "error_message")
        return
    context.user_data["pending_receipt"] = order_id
    await delete_flow_messages(context, context.bot, chat_id, user_id, ["receipt_instruction", "error_message"])
    receipt_msg = await context.bot.send_message(
        chat_id,
        f"📸 Upload screenshot resit pembayaran untuk:\nOrder ID: {order_id}\n\nHantar gambar sekarang:"
    )
    track_flow_message(context, receipt_msg, "receipt_instruction")


async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await _block_if_expired(update, context):
        return
    if not context.user_data.get("pending_receipt"):
        from studio_telegram import accept_photo as studio_photo
        if await studio_photo(update, context):
            return
    if await accept_ai_video_photo(update, context):
        return
    order_id = context.user_data.get("pending_receipt")
    if not order_id:
        return

    user    = update.effective_user
    file_id = update.message.photo[-1].file_id
    if str(order_id).startswith("TT"):
        flow = _turnitin_service(context)
        if flow is None:
            await update.message.reply_text("🔒 Servis Turnitin belum tersedia.")
            return
        await flow.receipt(update, context, str(order_id), file_id)
        return
    if str(order_id).startswith("BT"):
        if not _topup_enabled():
            await update.message.reply_text("⚠️ Top Up belum aktif.")
            return
        rows = await _run_supabase("topup.photo.lookup", lambda: sb_admin_get(
            "orders", f"select=*&id=eq.{order_id}&user_id=eq.{user.id}&limit=1"), attempts=1)
        if not rows or not _topup_plan_for_order(rows[0]) or rows[0].get("status") != "pending":
            await update.message.reply_text("⚠️ Order top-up tidak sah.")
            return
        await _store_topup_receipt(update, context, order_id, file_id)
        return
    try:
        rows = await _run_supabase(
            f"orders.receipt_validate id={order_id}",
            lambda: sb_get("orders", f"select=*&id=eq.{order_id}&limit=1"),
        )
        order = rows[0] if rows else None
        if not order:
            context.user_data.pop("pending_receipt", None)
            await update.message.reply_text("⚠️ Order tidak dijumpai.")
            return
        if str(order.get("user_id")) != str(user.id):
            context.user_data.pop("pending_receipt", None)
            log.warning(f"[SECURITY] Blocked receipt upload non-owner user_id={user.id} order_id={order_id}")
            await update.message.reply_text("⛔ Order ini bukan milik anda.")
            return
        status = str(order.get("status") or "")
        if status != "pending":
            context.user_data.pop("pending_receipt", None)
            await update.message.reply_text(
                f"⚠️ Order ini tidak boleh dihantar resit kerana status semasa ialah: {status or '-'}"
            )
            return

        def save_receipt():
            changed = sb_patch(
                "orders",
                f"id=eq.{order_id}&user_id=eq.{user.id}&status=eq.pending",
                {"receipt_file_id": file_id, "status": "waiting_approval"},
            )
            if not changed:
                raise ValueError("Order changed during receipt upload")
            updated = sb_get("orders", f"select=*&id=eq.{order_id}&limit=1")
            return updated[0] if updated else {}

        order = await _run_supabase(f"orders.receipt id={order_id}", save_receipt)
    except Exception as exc:
        log.warning(f"Supabase receipt: {_safe_error(exc)}", exc_info=True)
        await update.message.reply_text("⚠️ Gagal simpan resit. Cuba lagi.")
        return

    context.user_data.pop("pending_receipt", None)
    _receipt_msg = await _setting('receipt_received_msg', '✅ Resit diterima!')
    await update.message.reply_text(
        f"{_receipt_msg}\nOrder ID: {order_id}\nAdmin akan sahkan pembayaran anda.",
        reply_markup=main_kb(update.effective_user.id),
    )
    try:
        await context.bot.send_photo(
            chat_id=ADMIN_ID, photo=file_id,
            caption=(
                f"📸 RESIT BARU\n• Order: {order_id}\n"
                f"• User: @{user.username or user.id}\n"
                f"• Produk: {order.get('product_name','')}\n• RM {order['amount']}"
            ),
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("✅ Approve", callback_data=f"approve_{order_id}"),
                InlineKeyboardButton("❌ Reject",  callback_data=f"reject_{order_id}"),
            ]]),
        )
    except Exception as exc:
        log.warning(f"Admin photo notify: {_safe_error(exc)}")


# ─── Resume / Cancel-review for existing orders ───────────────────────────────

async def _customer_order(update, context, order_id: str):
    """Re-fetch by ID AND customer; never trust order IDs from Telegram callbacks."""
    user_id = update.effective_user.id
    try:
        rows = await _run_supabase(
            f"orders.customer_action id={order_id}",
            lambda: sb_get("orders",
                f"select=id,user_id,product_name,amount,status&"
                f"id=eq.{order_id}&user_id=eq.{user_id}&limit=1"),
        )
    except Exception as exc:
        log.warning("[ORDER_ACTION] lookup failed: %s", _safe_error(exc))
        await context.bot.send_message(update.effective_chat.id,
            "⚠️ Gagal semak order. Cuba lagi sebentar.", reply_markup=back_home())
        return None
    order = rows[0] if rows else None
    if not order:
        await context.bot.send_message(update.effective_chat.id,
            "⛔ Order tidak ditemui atau bukan milik awak.", reply_markup=back_home())
    return order


async def show_existing_order(update, context, order_id: str):
    order = await _customer_order(update, context, order_id)
    if not order:
        return
    oid = order["id"]
    status = str(order.get("status") or "")
    message = (
        f"📦 ORDER LAMA\n\n"
        f"Produk: {order.get('product_name') or '-'}\n"
        f"Order: {oid}\n"
        f"Jumlah: RM {order.get('amount') or '0.00'}\n"
        f"Status: {status}\n\n"
    )
    if status == "pending":
        message += "Belum ada resit. Sambung bayaran atau batalkan order ini."
        buttons = [
            [InlineKeyboardButton("💳 Continue Payment", callback_data=f"pay:{oid}")],
            [InlineKeyboardButton("❌ Cancel Order", callback_data=f"cancel_order:{oid}")],
        ]
    elif status in ("waiting", "waiting_approval"):
        message += (
            "Resit sudah dihantar dan sedang disemak admin.\n"
            "Jangan bayar kali kedua. Jika mahu batal, admin perlu semak bayaran dahulu."
        )
        buttons = [[InlineKeyboardButton("❌ Cancel Order", callback_data=f"cancel_review:{oid}")]]
    else:
        message += "Order ini bukan lagi dalam proses checkout."
        buttons = []
    buttons.append([InlineKeyboardButton("📦 My Orders", callback_data="myorders")])
    await context.bot.send_message(update.effective_chat.id, message,
        reply_markup=InlineKeyboardMarkup(buttons))


async def show_cancel_review(update, context, order_id: str):
    order = await _customer_order(update, context, order_id)
    if not order:
        return
    oid = order["id"]
    status = str(order.get("status") or "")
    if status not in ("waiting", "waiting_approval"):
        await show_existing_order(update, context, oid)
        return
    await context.bot.send_message(
        update.effective_chat.id,
        "⚠️ Resit untuk order ini sudah dihantar.\n\n"
        f"Order: {oid}\n\n"
        "Pembatalan perlu disemak oleh admin supaya bayaran yang mungkin sudah "
        "masuk tidak terlepas pandang. Tiada refund automatik.\n\n"
        "Hantar permintaan pembatalan sekarang?",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Request Cancellation", callback_data=f"request_cancel:{oid}")],
            [InlineKeyboardButton("⬅️ Back to Order", callback_data=f"order_view:{oid}")],
        ]),
    )


async def request_order_cancellation(update, context, order_id: str):
    order = await _customer_order(update, context, order_id)
    if not order:
        return
    oid = order["id"]
    if str(order.get("status") or "") not in ("waiting", "waiting_approval"):
        await show_existing_order(update, context, oid)
        return
    buttons = None
    if oid.startswith("ORD"):
        buttons = InlineKeyboardMarkup([[
            InlineKeyboardButton("🔎 Review Cancellation",
                                 callback_data=f"admin_cancel_review:{oid}")
        ]])
    if not ADMIN_ID:
        await context.bot.send_message(update.effective_chat.id,
            "⚠️ Admin tidak dikonfigurasi. Sila hubungi Support untuk batalkan order.")
        return
    try:
        await context.bot.send_message(
            ADMIN_ID,
            "⚠️ CUSTOMER REQUESTED CANCELLATION\n\n"
            f"Order: {oid}\n"
            f"Customer ID: {update.effective_user.id}\n"
            f"Produk: {order.get('product_name') or '-'}\n"
            f"Jumlah: RM {order.get('amount') or '0.00'}\n\n"
            "Resit pernah dihantar. Semak transaksi bank dan sebarang refund "
            "sebelum mengesahkan pembatalan. Jangan approve order tanpa semakan.",
            reply_markup=buttons,
        )
    except Exception as exc:
        log.warning("[CANCEL_REQUEST] admin notify failed: %s", _safe_error(exc))
        await context.bot.send_message(update.effective_chat.id,
            "⚠️ Permintaan belum dapat dihantar kepada admin. Cuba lagi atau hubungi Support.")
        return
    await context.bot.send_message(
        update.effective_chat.id,
        f"✅ Permintaan batal untuk {oid} sudah dihantar kepada admin.\n\n"
        "Order masih menunggu semakan. Jangan buat bayaran kedua. "
        "Jika bayaran telah diterima, refund perlu diuruskan secara manual.",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("📦 My Orders", callback_data="myorders")]
        ]),
    )


async def admin_review_shop_cancel(update, context, order_id: str):
    if update.effective_user.id != ADMIN_ID or not order_id.startswith("ORD"):
        await context.bot.send_message(update.effective_chat.id, "⛔ Akses ditolak.")
        return
    try:
        rows = await _run_supabase(
            f"orders.admin_cancel_review id={order_id}",
            lambda: sb_get("orders",
                f"select=id,user_id,product_name,amount,status&"
                f"id=eq.{order_id}&limit=1"),
        )
    except Exception as exc:
        log.warning("[CANCEL_REQUEST] review unavailable: %s", _safe_error(exc))
        await context.bot.send_message(update.effective_chat.id,
            "⚠️ Gagal semak order. Cuba lagi.")
        return
    order = rows[0] if rows else None
    if not order or order.get("status") not in ("waiting", "waiting_approval"):
        await context.bot.send_message(update.effective_chat.id,
            "ℹ️ Status order sudah berubah. Pembatalan tidak dilakukan.")
        return
    await context.bot.send_message(
        update.effective_chat.id,
        "🔎 SEMAK PEMBATALAN ORDER\n\n"
        f"Order: {order_id}\n"
        f"Produk: {order.get('product_name') or '-'}\n"
        f"Jumlah: RM {order.get('amount') or '0.00'}\n"
        f"Status: {order.get('status')}\n\n"
        "SAHKAN HANYA SELEPAS semak bayaran dan urusan refund (jika perlu). "
        "Butang ini tidak memulangkan wang secara automatik.",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("✅ Payment Checked — Cancel",
                                 callback_data=f"admin_cancel_confirm:{order_id}")
        ]]),
    )


async def admin_confirm_shop_cancel(update, context, order_id: str):
    if update.effective_user.id != ADMIN_ID or not order_id.startswith("ORD"):
        await context.bot.send_message(update.effective_chat.id, "⛔ Akses ditolak.")
        return
    try:
        def change():
            updated = sb_patch(
                "orders",
                f"id=eq.{order_id}&status=in.(waiting,waiting_approval)",
                {"status": "cancelled"},
            )
            if not updated:
                raise ValueError("Order not in cancellable payment-review state")
            return updated[0]
        order = await _run_supabase(f"orders.admin_cancel id={order_id}",
                                    change, attempts=1)
    except Exception as exc:
        log.warning("[CANCEL_REQUEST] confirm failed: %s", _safe_error(exc))
        await context.bot.send_message(update.effective_chat.id,
            "⚠️ Order tidak dibatalkan. Status mungkin sudah berubah; semak semula.")
        return
    await context.bot.send_message(update.effective_chat.id,
        f"✅ Order {order_id} dibatalkan selepas semakan. Refund tidak dibuat oleh bot.")
    try:
        await context.bot.send_message(
            int(order["user_id"]),
            f"❌ Order {order_id} telah dibatalkan oleh admin selepas semakan.\n"
            "Jika ada bayaran diterima, urusan refund dibuat secara manual. "
            "Hubungi Support jika belum selesai.",
            reply_markup=main_kb(int(order["user_id"])),
        )
    except Exception as exc:
        log.warning("[CANCEL_REQUEST] customer notify failed: %s", _safe_error(exc))


# ─── Cancel Order ─────────────────────────────────────────────────────────────

async def cancel_order(update: Update, context: ContextTypes.DEFAULT_TYPE, order_id: str):
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id
    if not order_id:
        log.warning(f"[CANCEL] no order_id provided user_id={user_id}")
        return
    try:
        rows = await _run_supabase(
            f"orders.cancel_fetch id={order_id}",
            lambda: sb_get("orders", f"select=id,user_id,status&id=eq.{order_id}&limit=1"),
        )
        order = rows[0] if rows else None
        if not order:
            await delete_flow_messages(context, context.bot, chat_id, user_id, ["error_message"])
            err_msg = await context.bot.send_message(chat_id, "⚠️ Order tidak dijumpai.", reply_markup=back_shop())
            track_flow_message(context, err_msg, "error_message")
            return
        if str(order.get("user_id")) != str(user_id):
            log.warning(f"[SECURITY] Blocked cancel non-owner user_id={user_id} order_id={order_id}")
            await delete_flow_messages(context, context.bot, chat_id, user_id, ["error_message"])
            err_msg = await context.bot.send_message(chat_id, "⛔ Order ini bukan milik anda.", reply_markup=back_shop())
            track_flow_message(context, err_msg, "error_message")
            return
        status = str(order.get("status") or "")
        if status != "pending":
            await delete_flow_messages(context, context.bot, chat_id, user_id, ["error_message"])
            info_msg = await context.bot.send_message(
                chat_id,
                f"✅ Order ini sudah {status}. Tiada tindakan diperlukan.",
                reply_markup=back_shop(),
            )
            track_flow_message(context, info_msg, "error_message")
            return

        # Acquire cancel lock to prevent double-cancel (5s window)
        if not _acquire_lock(context, user_id, order_id, "cancel"):
            log.info(f"[CANCEL] double-click blocked user_id={user_id} order_id={order_id}")
            return

        cancelled = False
        try:
            updated = await _run_supabase(
                f"orders.cancel id={order_id}",
                lambda: sb_patch("orders", f"id=eq.{order_id}&user_id=eq.{user_id}&status=eq.pending", {"status": "cancelled"}),
            )
            cancelled = bool(updated)
        except Exception as exc:
            log.exception(f"[CANCEL] Supabase patch failed order_id={order_id} user_id={user_id}")
        finally:
            _release_lock(context, user_id, order_id, "cancel")
        if not cancelled:
            await delete_flow_messages(context, context.bot, chat_id, user_id, ["error_message"])
            err_msg = await context.bot.send_message(chat_id, "⚠️ Gagal batalkan order. Sila cuba lagi.", reply_markup=back_shop())
            track_flow_message(context, err_msg, "error_message")
            return
    except Exception as exc:
        log.exception(f"[CANCEL] unexpected error order_id={order_id} user_id={user_id}")
        await delete_flow_messages(context, context.bot, chat_id, user_id, ["error_message"])
        err_msg = await context.bot.send_message(chat_id, "⚠️ Gagal batalkan order. Sila cuba lagi.", reply_markup=back_shop())
        track_flow_message(context, err_msg, "error_message")
        return

    if context.user_data.get("pending_receipt") == order_id:
        context.user_data.pop("pending_receipt", None)
    await delete_flow_messages(context, context.bot, chat_id, user_id, ["error_message"])
    cancel_msg = await context.bot.send_message(
        chat_id,
        f"✅ Order cancelled. You can place a new order now.",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🛍 Back to Shop", callback_data="shop")],
        ]),
    )
    track_flow_message(context, cancel_msg, "error_message")

# ─── My Orders ────────────────────────────────────────────────────────────────

async def my_orders(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await _block_if_expired(update, context):
        return
    user = update.effective_user

    try:
        orders = await _run_supabase(
            f"orders.user user={user.id}",
            lambda: sb_get("orders", f"select=*&user_id=eq.{user.id}&order=id.desc"),
        ) or []
    except Exception as exc:
        log.warning(f"Supabase my_orders: {_safe_error(exc)}", exc_info=True)
        msg = "⚠️ Gagal muatkan orders. Cuba lagi."
        if update.callback_query:
            await update.callback_query.edit_message_text(msg, reply_markup=back_home())
        else:
            await update.message.reply_text(msg, reply_markup=back_home())
        return

    EMOJI = {"pending": "⏳", "waiting_approval": "🔍", "completed": "✅", "cancelled": "❌", "rejected": "🚫"}
    if not orders:
        text = "📦 Anda belum ada sebarang order."
    else:
        text = "📦 MY ORDERS\n" + "─" * 25 + "\n"
        for o in orders[:10]:
            text += f"{EMOJI.get(o['status'],'❓')} {o['id']}\n   {o.get('product_name','')}\n   RM {o['amount']} — {o['status']}\n\n"

    active = next((o for o in orders if o.get("status") in
                   ("pending", "waiting", "waiting_approval")), None)
    buttons = []
    if active:
        buttons.append([InlineKeyboardButton(
            "📦 Continue / Manage Active Order",
            callback_data=f"order_view:{active['id']}")])
    buttons.append([InlineKeyboardButton("🏠 Home", callback_data="home")])
    keyboard = InlineKeyboardMarkup(buttons)
    if update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=keyboard)
    else:
        await update.message.reply_text(text, reply_markup=keyboard)

# ─── Admin: Approve / Reject ──────────────────────────────────────────────────

async def _approve_order_core(context: ContextTypes.DEFAULT_TYPE, order_id: str):
    if str(order_id).startswith("BT"):
        result = await _run_supabase("topup.approve.atomic",
            lambda: _topup_approve_atomic(order_id, ADMIN_ID), attempts=1, timeout=25)
        if not result.get("already_completed"):
            # Branded receipt is additive; do not affect the atomic wallet credit.
            try:
                from berry_payment_artwork import paid_png, paid_caption
                card_order = {"product_name": "Berry Credits Top Up",
                              "amount": f"{Decimal(str(result['amount'])):.2f}"}
                await context.bot.send_photo(
                    chat_id=int(result["user_id"]),
                    photo=await asyncio.to_thread(paid_png),
                    caption=paid_caption(card_order, order_id),
                    read_timeout=10, write_timeout=10, connect_timeout=10,
                )
            except Exception as exc:
                log.warning("[TOPUP] approval card failed: %s", type(exc).__name__)
            try:
                await context.bot.send_message(
                    chat_id=int(result["user_id"]),
                    text=f"🍓 Top Up diluluskan! +{int(Decimal(str(result['amount']))*1250):,} Berry Credits."
                         f"\nOrder: {order_id}\nSemak baki dalam My Wallet.")
            except Exception as exc:
                log.warning("[TOPUP] Approval notification failed: %s", type(exc).__name__)
            await _send_post_order_support(context, int(result["user_id"]))
        # Announce only after the atomic Supabase RPC confirms a completed
        # order with its matching credited wallet transaction. Re-approvals
        # cannot duplicate posts because every channel has a durable claim.
        try:
            credits = int(result["credits"])
            amount = Decimal(str(result["amount"]))
            await _announce_channel_event(
                context, "topup", order_id,
                "🍓 BERRY CREDITS TOP UP\n\n"
                "✅ Payment verified by admin!\n"
                "👤 Buyer: Customer\n"
                f"💰 Top Up: RM{amount:.2f}\n"
                f"🍓 Credits Added: +{credits:,} Berry Credits\n\n"
                "🎬 Explore Berry AI Studio!")
        except Exception as exc:
            log.warning("[TOPUP] Channel announcement skipped: %s",
                        type(exc).__name__)
        return {"order": result}
    try:
        def approve_tx():
            rows = sb_get("orders", f"select=*&id=eq.{order_id}&limit=1")
            order_data = rows[0] if rows else {}
            if order_data.get("status") not in ("waiting", "waiting_approval") or not order_data.get("receipt_file_id"):
                raise ValueError("Order not awaiting approval with a receipt")
            if order_data.get("product_id") and order_data.get("variant_id"):
                # Historical orders can contain a variant from another product.
                # Never complete one or decrement another product's inventory.
                vid = int(order_data["variant_id"])
                matched = sb_get(
                    "product_variants",
                    f"select=id,product_id&id=eq.{vid}&limit=1",
                )
                if (not matched
                        or int(matched[0]["product_id"]) != int(order_data["product_id"])):
                    raise ValueError("Order variant/product mismatch; manual review required")
            changed = sb_patch(
                "orders",
                f"id=eq.{order_id}&status=in.(waiting,waiting_approval)&receipt_file_id=not.is.null",
                {"status": "completed"},
            )
            if not changed:
                raise ValueError("Order was already updated or cancelled")
            product_data = {}
            cred = None
            if order_data.get("product_id"):
                prod_rows = sb_get("products", f"select=*&id=eq.{order_data['product_id']}&limit=1")
                if prod_rows:
                    product_data = prod_rows[0]
                    variant_id = order_data.get("variant_id") or None
                    qty = order_data.get("quantity", 1)
                    if variant_id:
                        # Variant order: reduce product_variants.stock only, not products.stock
                        var_rows = sb_get("product_variants", f"select=id,stock&id=eq.{variant_id}&limit=1")
                        if var_rows:
                            old_var_stock = var_rows[0].get("stock", 0)
                            new_var_stock = max(0, old_var_stock - qty)
                            sb_patch("product_variants", f"id=eq.{variant_id}", {"stock": new_var_stock})
                            log.info(f"[VARIANT STOCK] variant_id={variant_id}")
                            log.info(f"[VARIANT STOCK] old_stock={old_var_stock}")
                            log.info(f"[VARIANT STOCK] new_stock={new_var_stock}")
                    else:
                        # Normal product: reduce products.stock
                        new_stock = max(0, product_data.get("stock", 0) - qty)
                        sb_patch("products", f"id=eq.{order_data['product_id']}", {"stock": new_stock})
                    _products_cache_data["timestamp"] = 0  # force cache refresh after stock change
                    # Resolve delivery mode: prefer explicit delivery_mode field, fallback to auto_delivery bool
                    delivery_mode = product_data.get("delivery_mode") or ("auto" if product_data.get("auto_delivery") else "manual")
                    log.info(f"[AUTO DELIVERY] order_id={order_id}")
                    log.info(f"[AUTO DELIVERY] delivery_mode={delivery_mode}")
                    log.info(f"[AUTO DELIVERY] product_id={order_data.get('product_id')}")
                    log.info(f"[AUTO DELIVERY] variant_id={variant_id}")
                    if delivery_mode == "auto" and not _needs_canva_edu(order_data.get("product_id"), variant_id):
                        log.info(f"[AUTO DELIVERY] using column is_used")
                        if variant_id:
                            cred_rows = sb_admin_get(
                                "credentials",
                                f"select=id,email,password&variant_id=eq.{variant_id}&is_used=eq.false&order=id&limit=1",
                            )
                        else:
                            cred_rows = sb_admin_get(
                                "credentials",
                                f"select=id,email,password&product_id=eq.{order_data['product_id']}&variant_id=is.null&is_used=eq.false&order=id&limit=1",
                            )
                        log.info(f"[CREDENTIAL_DELIVERY] tenant_id={TENANT_ID} order_id={order_id} product_id={order_data.get('product_id')} variant_id={variant_id} credential_found={bool(cred_rows)}")
                        if cred_rows:
                            cred = cred_rows[0]
                        else:
                            log.warning(f"[AUTO DELIVERY] no unused credential found — falling back to manual delivery message")
            return order_data, product_data, cred

        result = await _run_supabase(f"orders.approve id={order_id}", approve_tx, attempts=1, timeout=15)
        order, product, cred = result if isinstance(result, tuple) else (result, {}, None)
    except Exception as exc:
        log.warning(f"Supabase approve: {_safe_error(exc)}", exc_info=True)
        raise

    _delivery_mode = product.get("delivery_mode") or ("auto" if product.get("auto_delivery") else "manual")
    if _needs_canva_edu(order.get("product_id"), order.get("variant_id")):
        _delivery_mode = "manual"
    log.info(f"Order {order_id} approved by admin (delivery_mode={_delivery_mode})")

    # ── Testimonial channel post ───────────────────────────────────────────────
    await _post_testimonial(context, order)

    # ── Tenant-level feature flags ──────────────────────────────────────────────
    send_approved_msg = (await _setting("send_payment_approved_message", "true")).lower() == "true"
    log.info(f"[APPROVAL_MESSAGE] tenant_id={TENANT_ID} send_payment_approved_message={send_approved_msg}")

    # Send branded confirmation only after the existing receipt approval transaction
    # succeeds. Best effort: a photo failure must not interrupt fulfilment.
    if send_approved_msg and str(order_id).startswith("ORD"):
        try:
            from berry_payment_artwork import paid_png, paid_caption
            await context.bot.send_photo(
                chat_id=int(order["user_id"]),
                photo=paid_png(),
                caption=paid_caption(order, order_id),
                read_timeout=10,
                write_timeout=10,
                connect_timeout=10,
            )
        except Exception as exc:
            log.warning("[APPROVAL_CARD] customer notification failed: %s", type(exc).__name__)


    # ── AUTO DELIVERY path ─────────────────────────────────────────────────────
    if _delivery_mode == "auto":
        cred_sent = False
        if cred:
            log.info(f"[AUTO DELIVERY] credential selected id={cred['id']}")
            log.info(f"[AUTO DELIVERY] sending credential to user_id={order['user_id']}")
            # ── Fetch delivery note from variant/product delivery_note ──────
            delivery_note = None
            delivery_source = "none"
            order_variant_id = order.get("variant_id")
            order_product_id = order.get("product_id")
            try:
                if order_variant_id:
                    var_rows = await _run_supabase(
                        f"delivery_note.variant id={order_variant_id}",
                        lambda: sb_get(
                            "product_variants",
                            f"select=delivery_note&id=eq.{order_variant_id}&limit=1",
                        ),
                    )
                    if var_rows:
                        note = (var_rows[0].get("delivery_note") or "").strip()
                        if note:
                            delivery_note = note
                            delivery_source = "variant_delivery_note"
                else:
                    prod_rows = await _run_supabase(
                        f"delivery_note.product id={order_product_id}",
                        lambda: sb_get(
                            "products",
                            f"select=delivery_note&id=eq.{order_product_id}&limit=1",
                        ),
                    )
                    if prod_rows:
                        note = (prod_rows[0].get("delivery_note") or "").strip()
                        if note:
                            delivery_note = note
                            delivery_source = "product_delivery_note"
            except Exception as exc:
                log.warning(f"[DELIVERY_NOTE] fetch failed: {_safe_error(exc)}")
            log.info(f"[DELIVERY_NOTE] tenant_id={TENANT_ID} order_id={order_id} "
                     f"product_id={order_product_id} variant_id={order_variant_id} "
                     f"source={delivery_source} note_present={delivery_note is not None}")

            # ── Build and send credential message ──────────────────────────
            cred_email = cred["email"]
            cred_password = cred.get("password") or ""
            if cred_password:
                cred_lines = [
                    f"📦 Produk: {order.get('product_name', '-')}",
                    f"📧 Email: {cred_email}",
                    f"🔑 Password: {cred_password}",
                ]
            else:
                cred_lines = [
                    f"📦 Produk: {order.get('product_name', '-')}",
                    f"🔑 Code: {cred_email}",
                ]
            msg_parts = [
                "✅ Pembayaran anda telah disahkan!\n",
                "🎉 Berikut adalah maklumat akaun anda:\n",
                "\n".join(cred_lines),
            ]
            if delivery_note:
                note_block = (
                    f"\n━━━━━━━━━━━━━━━━━━━━\n"
                    f"📌 MAKLUMAT PENTING / RULES\n\n"
                    f"{delivery_note}\n"
                    f"━━━━━━━━━━━━━━━━━━━━"
                )
                msg_parts.append(note_block)
            full_msg = "\n\n".join(msg_parts)

            try:
                if len(full_msg) > 4000:
                    await context.bot.send_message(
                        chat_id=order["user_id"],
                        text="\n\n".join(msg_parts[:-1]),
                    )
                    await context.bot.send_message(
                        chat_id=order["user_id"],
                        text=msg_parts[-1],
                    )
                else:
                    await context.bot.send_message(
                        chat_id=order["user_id"],
                        text=full_msg,
                    )
                cred_sent = True
            except Exception as exc:
                log.warning(f"[AUTO DELIVERY] credential send failed — {_safe_error(exc)}", exc_info=True)
                cred_sent = False

            if cred_sent:
                log.info(f"[AUTO DELIVERY] credential send success=True")
                # Mark is_used ONLY after successful send
                try:
                    await _run_supabase(
                        f"credentials.mark_used id={cred['id']}",
                        lambda cid=cred["id"]: sb_admin_patch("credentials", f"id=eq.{cid}", {"is_used": True}),
                    )
                    log.info(f"[AUTO DELIVERY] marked is_used=True")
                except Exception as exc:
                    log.warning(f"[AUTO DELIVERY] failed to mark is_used=True: {_safe_error(exc)}")
                # Mark order credentials_sent
                try:
                    await _run_supabase(
                        f"orders.mark_sent id={order_id}",
                        lambda oid=order_id: sb_patch("orders", f"id=eq.{oid}", {"credentials_sent": True}),
                    )
                except Exception as exc:
                    log.warning(f"[UNSENT] auto mark sent failed: {_safe_error(exc)}")

        if cred_sent:
            # Credential delivered — skip manual message
            log.info(f"[AUTO DELIVERY] manual fallback sent=False")
            try:
                await context.bot.send_message(
                    chat_id=ADMIN_ID,
                    text=(
                        f"✅ Auto delivery berjaya!\n"
                        f"• Order: {order_id}\n"
                        f"• Customer: @{order.get('username', '-')}\n"
                        f"• Produk: {order.get('product_name', '-')}\n"
                        f"• Credentials dihantar automatik ✅"
                    ),
                )
            except Exception as exc:
                log.warning(f"Auto delivery admin notify: {_safe_error(exc)}")
            await _send_post_order_support(context, int(order["user_id"]))
            return

        # Fallback: no cred found OR send failed
        log.info(f"[AUTO DELIVERY] manual fallback sent=True")
        fallback_variant_id = order.get("variant_id")
        if fallback_variant_id:
            log.warning(f"[CREDENTIAL_DELIVERY] No credentials assigned for variant_id={fallback_variant_id}")
        else:
            log.warning(f"[CREDENTIAL_DELIVERY] No credentials assigned for product_id={order.get('product_id')} with variant_id=null")
        if send_approved_msg:
            try:
                await context.bot.send_message(
                    chat_id=order["user_id"],
                    text=(
                        "✅ Pembayaran anda telah disahkan!\n\n"
                        "Akaun akan dihantar secepat mungkin 🚀\n"
                        "(biasanya dalam masa 1 jam)\n\n"
                        "Ada masalah? Tekan 💬 Support dalam bot 🙌"
                    ),
                )
            except Exception as exc:
                log.warning(f"Auto delivery fallback user notify: {_safe_error(exc)}")
        # Extra message for private/semi/crumbs slot products
        try:
            _pname = (order.get("product_name") or "").lower()
            if any(kw in _pname for kw in ("private", "semi", "crumbs")):
                await context.bot.send_message(
                    chat_id=order["user_id"],
                    text=(
                        "📋 Untuk slot ini, sila hantar maklumat berikut melalui 💬 Support dalam bot:\n\n"
                        "✦ 𝗣𝗥𝗜𝗩𝗔𝗧𝗘 𝗦𝗟𝗢𝗧 𝗣𝗥𝗢𝗙𝗜𝗟𝗘 𝗢𝗡𝗟𝗬 ✦\n"
                        "┆𑣲 name : \n"
                        "┆𑣲 pin 4 digit : \n"
                        "> pin for netflix only"
                    ),
                )
        except Exception as exc:
            log.warning(f"Extra slot message failed: {_safe_error(exc)}")
        try:
            variant_info = f"Variant: {fallback_variant_id} | " if fallback_variant_id else ""
            await context.bot.send_message(
                chat_id=ADMIN_ID,
                text=(
                    f"⚠️ STOK CREDENTIALS HABIS!\n"
                    f"Produk: {order.get('product_name', '-')} (ID: {order.get('product_id', '')})\n"
                    f"{variant_info}"
                    f"Tiada credentials tersedia.\n"
                    f"Tambah: /addcred {product.get('id', '')}\n"
                    f"Atau hantar manual: /send {order_id}"
                ),
            )
        except Exception as exc:
            log.warning(f"Auto delivery no-cred admin alert: {_safe_error(exc)}")
        return

    # ── MANUAL DELIVERY path (existing flow, unchanged) ────────────────────────
    if send_approved_msg:
        # Message 1 → Customer
        try:
            await context.bot.send_message(
                chat_id=order["user_id"],
                text=(await _setting(
                    "delivery_msg",
                    "✅ Pembayaran anda telah disahkan!\n\n"
                    "✅ Payment dah confirm!\n\n"
                    "Akaun akan dihantar secepat mungkin 🚀\n"
                    "(biasanya laju je, tak lebih dari 1 jam 😉)\n\n"
                    "Kalau lebih 1 jam tak dapat apa-apa, tekan 💬 Support dalam bot ya 🙌"
                )).replace("@" + "berryrc", "💬 Support dalam bot"),
            )
        except Exception as exc:
            log.warning(f"Notify user approve: {_safe_error(exc)}")

    # Message 2 → Admin (copy-paste /send command)
    try:
        await context.bot.send_message(
            chat_id=ADMIN_ID,
            text=f"/send {order_id}",
        )
    except Exception as exc:
        log.warning(f"Notify admin send command: {_safe_error(exc)}")

    # Message 3 → Admin (account template to fill in)
    try:
        await context.bot.send_message(
            chat_id=ADMIN_ID,
            text=(
                f"Order: {order_id}\n"
                f"Produk: {order.get('product_name', '-')}\n"
                f"Customer: @{order.get('username', '-')}\n\n"
                f"Email: \n"
                f"Password: "
            ),
        )
    except Exception as exc:
        log.warning(f"Notify admin template: {_safe_error(exc)}")

    # Final private owner message: just the invitation email for easy copying.
    await _notify_canva_edu_owner(context, order, order_id)

    return {"order": order, "delivery_mode": _delivery_mode}


async def _reject_order_core(context: ContextTypes.DEFAULT_TYPE, order_id: str):
    if str(order_id).startswith("BT"):
        if not _topup_enabled():
            raise RuntimeError("Topup disabled")
        def reject_topup():
            updated = sb_admin_patch("orders",
                f"id=eq.{order_id}&status=eq.waiting_approval&receipt_file_id=not.is.null",
                {"status": "rejected"})
            if not updated:
                raise RuntimeError("Order not awaiting approval")
            return updated[0]
        order = await _run_supabase("topup.reject", reject_topup, attempts=1)
        await context.bot.send_message(chat_id=order["user_id"],
            text=f"⚠️ Resit top-up {order_id} ditolak. Hubungi support jika perlu.")
        return {"order": order}
    try:
        def reject_tx():
            rows = sb_get("orders", f"select=*&id=eq.{order_id}&limit=1")
            order_data = rows[0] if rows else {}
            changed = sb_patch(
                "orders",
                f"id=eq.{order_id}&status=in.(waiting,waiting_approval)",
                {"status": "rejected"},
            )
            if not changed:
                raise ValueError("Order not awaiting review or already closed")
            return order_data
        order = await _run_supabase(f"orders.reject id={order_id}", reject_tx, attempts=1)
    except Exception as exc:
        log.warning(f"Supabase reject: {_safe_error(exc)}", exc_info=True)
        raise

    log.info(f"Order {order_id} rejected by admin")
    try:
        await context.bot.send_message(chat_id=order["user_id"],
            text=(await _setting("reject_msg", "⚠️ Bayaran ditolak.\nHubungi support untuk bantuan.")).replace("@" + "berryrc", "💬 Support dalam bot"))
    except Exception as exc:
        log.warning(f"Notify user reject: {_safe_error(exc)}")
    return {"order": order}


async def approve_order(update: Update, context: ContextTypes.DEFAULT_TYPE, order_id: str):
    if update.effective_user.id != ADMIN_ID:
        await update.callback_query.edit_message_caption(
            caption="⛔ Bukan admin.", reply_markup=None)
        return

    if str(order_id).startswith("TT"):
        flow = _turnitin_service(context)
        if flow:
            await flow.approve(update, context, str(order_id))
        return
    if str(order_id).startswith("BT"):
        # A failed atomic RPC must NOT remove the admin's retry controls.
        # The RPC itself is idempotent, including simultaneous double-approves.
        try:
            await _approve_order_core(context, order_id)
        except Exception as exc:
            log.warning("[TOPUP] approval failed: %s", type(exc).__name__)
            await update.callback_query.message.reply_text(
                "⚠️ Top Up belum diluluskan. Semak transaksi dan cuba semula "
                "menggunakan butang Approve pada resit asal.")
            return
        try:
            original = update.callback_query.message.caption or ""
            await update.callback_query.edit_message_caption(
                caption=original + "\n\n✅ APPROVED (Berry Credits credited)",
                reply_markup=None)
        except Exception as exc:
            log.warning("[TOPUP] approve UI update failed: %s", type(exc).__name__)
        return

    # ── Instant loading feedback ───────────────────────────────────────────────
    try:
        await update.callback_query.edit_message_caption(
            caption="⏳ Memproses...", reply_markup=None)
    except Exception:
        pass

    try:
        await _approve_order_core(context, order_id)
    except Exception:
        await update.callback_query.edit_message_caption(
            caption="⚠️ Ralat approve. Sila cuba lagi.", reply_markup=None)
        return
    await update.callback_query.edit_message_caption(
        caption=(update.callback_query.message.caption or "") + "\n\n✅ APPROVED", reply_markup=None)


async def reject_order(update: Update, context: ContextTypes.DEFAULT_TYPE, order_id: str):
    if update.effective_user.id != ADMIN_ID:
        await update.callback_query.edit_message_caption(
            caption="⛔ Bukan admin.", reply_markup=None)
        return

    if str(order_id).startswith("TT"):
        flow = _turnitin_service(context)
        if flow:
            await flow.approve(update, context, str(order_id), rejected=True)
        return
    if str(order_id).startswith("BT"):
        try:
            await _reject_order_core(context, order_id)
        except Exception as exc:
            log.warning("[TOPUP] rejection failed: %s", type(exc).__name__)
            await update.callback_query.message.reply_text(
                "⚠️ Top Up belum ditolak. Sila semak status dan "
                "cuba semula pada resit asal.")
            return
        try:
            original = update.callback_query.message.caption or ""
            await update.callback_query.edit_message_caption(
                caption=original + "\n\n❌ REJECTED (No credits granted)",
                reply_markup=None)
        except Exception as exc:
            log.warning("[TOPUP] reject UI update failed: %s", type(exc).__name__)
        return

    # ── Instant loading feedback ───────────────────────────────────────────────
    try:
        await update.callback_query.edit_message_caption(
            caption="⏳ Memproses...", reply_markup=None)
    except Exception:
        pass

    try:
        await _reject_order_core(context, order_id)
    except Exception:
        await update.callback_query.edit_message_caption(
            caption="⚠️ Ralat reject. Sila cuba lagi.", reply_markup=None)
        return

    await update.callback_query.edit_message_caption(
        caption=(update.callback_query.message.caption or "") + "\n\n❌ REJECTED", reply_markup=None)

# ─── Anonymous Berry Support (customer-only private Telegram relay) ───────────
from berry_anonymous_support import AnonymousSupport, SupportStore


def _support_flow(context):
    return context.application.bot_data.get("berry_support_flow")


async def _send_post_order_support(context, user_id: int):
    """Final customer-only Support intro after success; never post to channel."""
    try:
        await context.bot.send_message(
            chat_id=int(user_id),
            text=AnonymousSupport.MENU,
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("💬 Start Chat", callback_data="support:start")],
            ]),
        )
    except Exception as exc:
        log.warning("[SUPPORT] post-order CTA failed: %s", type(exc).__name__)

async def _support_message_router(update, context):
    flow = _support_flow(context)
    if flow and await flow.relay(update, context):
        raise ApplicationHandlerStop


async def cmd_support_reply(update, context):
    flow = _support_flow(context)
    if flow:
        await flow.admin_reply(update, context)


async def cmd_support_close(update, context):
    flow = _support_flow(context)
    if flow:
        await flow.admin_close(update, context)


async def cmd_support_menu(update, context):
    flow = _support_flow(context)
    if flow:
        await flow.menu(update, context)


# ─── Referral / Support / Home ────────────────────────────────────────────────

def _turnitin_service(context):
    """Flow installed only when tenant service is configured; never implicit checkout."""
    if _get_env("BERRY_TURNITIN_MENU_ENABLED") != "true":
        return None
    return context.application.bot_data.get("berry_turnitin_flow")


async def _turnitin_callback(update, context, action: str):
    flow = _turnitin_service(context)
    if flow is None:
        await _safe_edit_or_send(update.callback_query,
            "📑 Turnitin Services sedang disediakan.\n"
            "Similarity dan AI Writing Check belum dibuka kepada pelanggan.",
            reply_markup=back_home())
        return
    if action == "turnitin": return await flow.menu(update, context)
    if action == "turnitin:orders": return await flow.orders(update, context)
    if action.startswith("turnitin:category:"):
        return await flow.category(update, context, action.rsplit(":", 1)[-1])
    if action == "turnitin:locked":
        return await _safe_edit_or_send(update.callback_query,
            "🔒 Checkout Turnitin belum dibuka. Tiada bayaran dibuat.",
            reply_markup=back_home())
    if action.startswith("turnitin:plan:"):
        return await flow.plan(update, context, action.rsplit(":", 1)[-1])
    if action.startswith("turnitin:buy:"):
        return await flow.checkout(update, context, action.rsplit(":", 1)[-1])
    if action.startswith("turnitin:upload:"):
        return await flow.upload_prompt(update, context, action.split(":", 2)[-1])
    if action.startswith("turnitin:status:"):
        return await flow.show_status(update, context, action.split(":", 2)[-1])
    if action.startswith("turnitin:cancel:"):
        return await flow.cancel(update, context, action.split(":", 2)[-1])


async def _turnitin_document_router(update, context):
    flow = _turnitin_service(context)
    if flow is not None:
        doc = update.effective_message.document
        if doc and await flow.document(update, context, doc):
            return
    await handle_topup_document(update, context)


async def _turnitin_admin_report_command(update, context):
    flow = _turnitin_service(context)
    if flow is not None:
        await flow.admin_command(update, context)


async def _turnitin_tick(context):
    flow = _turnitin_service(context)
    if flow is not None:
        await flow.tick(context)


async def _record_studio_referral(update,context,payload):
    from studio_telegram import available
    from studio_community import community
    try:
        studio=available(update,context)
        if studio and studio.customer_mode and studio.builder.extended:
            await asyncio.to_thread(community,studio.worker.store,update.effective_user.id,"refer",payload[4:])
    except Exception:
        log.warning("[STUDIO] referral unavailable")


async def show_referral(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    try:
        me  = await context.bot.get_me()
        ref = f"https://t.me/{me.username}?start=ref_{user.id}"
        await update.callback_query.edit_message_text(
            f"👥 REFERRAL\n─────────────────────\nLink referral anda:\n{ref}\n\nKongsi dan dapatkan reward!",
            reply_markup=back_home())
    except Exception as exc:
        log.warning(f"show_referral error: {_safe_error(exc)}")
        try:
            await update.callback_query.edit_message_text(
                "⚠️ Ralat berlaku. Sila cuba lagi atau tekan 💬 Support dalam bot",
                reply_markup=back_home())
        except Exception:
            pass


async def show_support(update: Update, context: ContextTypes.DEFAULT_TYPE):
    flow = _support_flow(context)
    if not flow:
        await _safe_edit_or_send(update.callback_query, "⚠️ Support belum tersedia. Cuba lagi.")
        return
    await flow.menu(update, context)


# ─── Berry AI Studio wallet (read-only until payment integration) ──────────────

def _wallet_enabled() -> bool:
    # Never query a money balance with the public/anon key.
    return bool(TENANT_ID and SUPABASE_SERVICE_KEY)

# ─── AI Image Studio (STEP 3 integration, DISABLED by default) ─────────────────
# Safe wiring of the reviewed image consent/delivery components into the real
# customer bot. Nothing activates unless an owner sets BERRY_IMAGE_STUDIO_ENABLED
# to the literal "true" AND a controlled test user id is configured. No wallet
# writes, no provider calls, no delivery can occur through this wiring alone:
# TelegramImageFlow.confirm still requires worker.allow_external + budget_id,
# which no production configuration currently supplies.

def _image_studio_enabled() -> bool:
    return bool(_get_env("BERRY_IMAGE_STUDIO_ENABLED") == "true")

def _image_studio_test_user() -> int | None:
    raw = _get_env("BERRY_IMAGE_STUDIO_TEST_USER_ID")
    if not raw.isdigit():
        return None
    value = int(raw)
    return value if value > 0 else None

def _image_flow(context) -> object | None:
    """Return the controlled image flow from bot_data, or None when disabled.

    The flow is only installed by an explicit, reviewed build_app
    configuration; normal production startup installs nothing. This helper
    never constructs a worker, store, provider or delivery by itself.
    """
    if not _image_studio_enabled() or _image_studio_test_user() is None:
        return None
    return context.application.bot_data.get("berry_image_flow")


def _install_image_flow(app):
    """Install the reviewed, disabled-by-default AI Image Studio components.

    Requires ALL of: literal env flag, controlled test user id, tenant id and
    a Supabase service key. Installs:
      - TelegramImageDelivery (sendPhoto; token from env, never logged);
      - TelegramImageFlow (consent/prepare/cancel) around an inert worker
        (allow_external=False, budget_id=None → confirm is fail-closed);
      - VerifiedImageOfferBuilder from the reviewed production catalog.
    No provider call, wallet write or delivery occurs at install time.
    Generation activation requires a separately approved runtime gate.
    """
    from video_myr_worker import JobError
    if not _image_studio_enabled():
        return None
    test_user = _image_studio_test_user()
    if test_user is None:
        log.warning("[AI_IMAGE] flag set but test user id missing; not installed")
        return None
    if not (TENANT_ID and SUPABASE_SERVICE_KEY):
        log.warning("[AI_IMAGE] tenant/service key missing; not installed")
        return None
    try:
        from telegram_image_delivery import TelegramImageDelivery
        from telegram_image_flow import TelegramImageFlow
        from telegram_image_offer_builder import VerifiedImageOfferBuilder

        from ai_image_consent_store import ImageConsentStore

        class _InertImageWorker:
            """Durable preview store, with generation and payment disabled."""
            def __init__(self, tenant_id, token):
                self.store = ImageConsentStore(SUPABASE_URL, SUPABASE_SERVICE_KEY, tenant_id)
                self.delivery = TelegramImageDelivery(token)
                self.allow_external = False
                self.budget_id = None

        catalog_entry = _get_env("BERRY_IMAGE_CATALOG_JSON")
        if not catalog_entry:
            log.info("[AI_IMAGE] no BERRY_IMAGE_CATALOG_JSON configured; "
                     "installing consent-only flow (no quotes)")
            builder = None
        else:
            import json as _json
            entries = _json.loads(catalog_entry)
            builder = VerifiedImageOfferBuilder(entries)

        token = _get_env("BERRY_IMAGE_DELIVERY_BOT_TOKEN") or BOT_TOKEN
        worker = _InertImageWorker(TENANT_ID, token)
        flow = TelegramImageFlow(worker, builder, test_user_id=test_user,
                                 enabled=True)
        app.bot_data["berry_image_flow"] = flow
        log.info("[AI_IMAGE] controlled image flow installed "
                 "(consent-only; generation fail-closed)")
        return flow
    except Exception as exc:
        log.warning("[AI_IMAGE] flow installation failed: %s", type(exc).__name__)
        return None

async def _ai_image_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Entry for the disabled-by-default image prompt flow."""
    flow = _image_flow(context)
    user = update.effective_user
    chat = getattr(update, "effective_chat", None)
    if (flow is None or user is None or user.id != flow.test_user_id
            or not chat or chat.type != "private" or chat.id != user.id
            or flow.offer_builder is None or context.user_data.get("pending_receipt")):
        await _safe_edit_or_send(
            update.callback_query,
            "🖼️ IMAGE STUDIO\n━━━━━━━━━━━━━━━━━━\n\n"
            "🚧 Fungsi ini belum tersedia dalam Berry AI Studio.\n"
            "Ia akan diaktifkan selepas sistem berkaitan siap.\n\n"
            "🔒 Tiada caj dikenakan.",
        )
        return
    await _safe_edit_or_send(
        update.callback_query,
        "🖼️ IMAGE STUDIO — PROMPT\n━━━━━━━━━━━━━━━━━━\n\n"
        "Hantar prompt imej anda sebagai mesej teks (1–1500 aksara).\n"
        "Tetapan: 1:1 · 1 imej.\n\n"
        "🔒 Preview sahaja — tiada debit atau generation akan dibuat.",
    )
    context.user_data["ai_image_flow"] = {"stage": "prompt"}


async def _ai_image_prompt_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Text inside the (gated) image prompt stage: frozen consent preview.

    Never debits: the Confirm wiring is separately gated and remains
    fail-closed. Returns False (not consumed) whenever the gate is off so
    ordinary customer messages are never affected.
    """
    flow = _image_flow(context)
    stage = (context.user_data or {}).get("ai_image_flow")
    if flow is None or stage is None or stage.get("stage") != "prompt":
        return False
    user = update.effective_user
    chat = getattr(update, "effective_chat", None)
    if (user is None or user.id != flow.test_user_id or not chat
            or chat.type != "private" or chat.id != user.id):
        return False
    prompt = (update.message.text or "").strip() if update.message else ""
    if prompt == "🏠 Home" or context.user_data.get("pending_receipt"):
        context.user_data.pop("ai_image_flow", None)
        return False
    context.user_data.pop("ai_image_flow", None)
    try:
        ticket = await asyncio.to_thread(flow.prepare, user.id, update.update_id, prompt)
    except Exception:
        await update.message.reply_text(
            "⚠️ Preview imej tidak tersedia (prompt, katalog atau database). Tiada debit dibuat.")
        return True
    payload = ticket.get("payload", ticket)
    q = payload.get("quote", {})
    args = payload.get("arguments", {})
    ident = str(ticket.get("ticket_id", ""))
    await update.message.reply_text(
        "🖼️ PENGESAHAN IMEJ\n━━━━━━━━━━━━━━━━━━\n\n"
        f"Prompt: {prompt[:200]}\n"
        f"Tetapan: {args.get('aspect_ratio', '1:1')} · {args.get('num_images', 1)} imej\n"
        f"Harga: {q.get('credits', 0):,} Berry Credits "
        f"(RM{(q.get('debit_cents') or 0) / 100:.2f})\n\n"
        "🔒 Preview sahaja — generation belum aktif; tiada debit dibuat. "
        "Quote mempunyai tempoh luput.",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("❌ Cancel preview", callback_data=f"ai_image_cancel:{ident}"),
            InlineKeyboardButton("🏠 Home", callback_data="home"),
        ]]),
    )
    return True


async def _ai_image_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE, ident: str):
    """Confirm is intentionally fail-closed until a separately approved
    runtime gate (worker + budget + migration) exists."""
    await _safe_edit_or_send(
        update.callback_query,
        "🔒 Generation imej belum diaktifkan. Tiada debit atau "
        "penjanaan dibuat. Quote luput secara automatik.",
    )


async def _ai_image_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE, ident: str):
    flow = _image_flow(context)
    user = update.effective_user
    chat = getattr(update, "effective_chat", None)
    if flow is None or user is None or not chat or chat.type != "private" or chat.id != user.id:
        await update.callback_query.answer("Preview tidak tersedia.", show_alert=True)
        return
    try:
        result = await asyncio.to_thread(flow.cancel, user.id, ident)
        if result.get("state") != "cancelled":
            raise RuntimeError("unconfirmed cancellation")
    except Exception:
        await _safe_edit_or_send(update.callback_query,
            "⚠️ Pembatalan belum disahkan. Tiada generation diaktifkan. Cuba semak tiket yang sama.")
        return
    await _safe_edit_or_send(update.callback_query, "❌ Preview dibatalkan. Tiada debit dibuat.")


def _berry_credits_label(amount_myr: Decimal, *, signed: bool = False) -> str:
    """Format an internal MYR amount as Berry Credits without exposing MYR."""
    amount = Decimal(str(amount_myr))
    if not amount.is_finite():
        raise ValueError("Invalid wallet amount")
    credits = amount * Decimal("1250")
    label = f"{abs(credits):,.2f}".rstrip("0").rstrip(".")
    sign = ("+" if credits > 0 else "-" if credits < 0 else "") if signed else ("-" if credits < 0 else "")
    return f"{sign}{label} Berry Credits"


async def _wallet_balance(user_id: int) -> Decimal | None:
    """Return verified internal MYR balance, or None if wallet unavailable."""
    if not _wallet_enabled():
        return None
    try:
        rows = await _run_supabase(
            "ai_wallets.read",
            lambda: sb_admin_get(
                "ai_wallets",
                f"select=balance&user_id=eq.{int(user_id)}&limit=1",
            ),
            attempts=1,
            timeout=9,
        )
        raw = rows[0]["balance"] if rows else "0"
        balance = Decimal(str(raw))
        if not balance.is_finite() or balance < 0:
            raise ValueError("Invalid stored wallet amount")
        return balance
    except (ValueError, InvalidOperation, KeyError, TypeError, Exception) as exc:
        log.warning(f"[AI_WALLET] Cannot read balance: {_safe_error(exc)}")
        return None


async def _wallet_recent_transactions(user_id: int) -> list | None:
    """Read recent entries for the Telegram user, scoped by TENANT_ID."""
    if not _wallet_enabled():
        return None
    try:
        return await _run_supabase(
            "ai_wallet_transactions.recent",
            lambda: sb_admin_get(
                "ai_wallet_transactions",
                "select=kind,amount,balance_after,created_at"
                f"&user_id=eq.{int(user_id)}"
                "&order=created_at.desc,id.desc&limit=8",
            ),
            attempts=1,
            timeout=9,
        )
    except Exception as exc:
        log.warning(f"[AI_WALLET] Cannot read history: {_safe_error(exc)}")
        return None


def _ai_video_is_admin(update: Update) -> bool:
    """Require the configured store admin for every preview action."""
    return bool(ADMIN_ID and update.effective_user and update.effective_user.id == ADMIN_ID)


def _ai_video_back_button(callback: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("⬅️ Kembali", callback_data=callback),
    ]])


def _studio_private_chat(update):
    user, chat = update.effective_user, update.effective_chat
    return bool(user and chat and chat.type == "private" and chat.id == user.id)


def _legacy_studio_keyboard():
    """The original 16 controls; shared by runtime and admin preview."""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🎬 Video Studio", callback_data="ai_studio:video"),
         InlineKeyboardButton("🖼️ Image Studio", callback_data="ai_studio:image")],
        [InlineKeyboardButton("✨ Transform Photo", callback_data="ai_studio:transform"),
         InlineKeyboardButton("🎙️ Voice Studio", callback_data="ai_studio:voice")],
        [InlineKeyboardButton("⬆️ Enhance Video", callback_data="ai_studio:enhance"),
         InlineKeyboardButton("🎞️ Storyboard", callback_data="ai_studio:storyboard")],
        [InlineKeyboardButton("💳 Top Up", callback_data="ai_studio:topup"),
         InlineKeyboardButton("📁 My Creations", callback_data="ai_studio:history")],
        [InlineKeyboardButton("💰 My Wallet", callback_data="ai_studio:wallet"),
         InlineKeyboardButton("🎁 Referral", callback_data="ai_studio:referral")],
        [InlineKeyboardButton("📝 Prompt Templates", callback_data="ai_studio:templates"),
         InlineKeyboardButton("📖 Guide", callback_data="ai_studio:guide")],
        [InlineKeyboardButton("👤 Account", callback_data="ai_studio:account"),
         InlineKeyboardButton("💬 Support", callback_data="ai_studio:support")],
        [InlineKeyboardButton("🧰 More Tools", callback_data="ai_studio:tools")],
        [InlineKeyboardButton("🏠 Back to Berry Store", callback_data="home")],
    ])


async def show_ai_video(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Original Studio hub; runtime access and preview remain separate."""
    from studio_telegram import menu as pilot_menu
    context.user_data.pop("ai_video_flow", None)
    if await pilot_menu(update, context, _legacy_studio_keyboard()):
        return
    sender = (update.callback_query.edit_message_text if update.callback_query
              else update.message.reply_text)
    if not _ai_video_is_admin(update) or not _studio_private_chat(update):
        await sender(
            "🚧 AI Studio belum dibuka kepada pelanggan.\n"
            "Generation berbayar belum diaktifkan.\n"
            "Sementara itu, boleh browse produk di kedai.",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("🛍 Browse Shop", callback_data="shop")]]),
        )
        return
    balance = await _wallet_balance(update.effective_user.id)
    balance_label = _berry_credits_label(balance) if balance is not None else "Belum tersedia"
    wallet_status = (
        "💳 QR Top Up: Admin Pilot\n\n"
        if balance is not None
        else "⚠️ Wallet belum tersedia.\n\n"
    )
    from berry_menu_visuals import ai_studio_message
    await sender(
        ai_studio_message(balance=balance_label, wallet_status=wallet_status),
        parse_mode="HTML",
        reply_markup=_legacy_studio_keyboard(),
    )


async def _berry_ai_public_name(tool_key: str) -> str | None:
    """Not wired to Telegram until a private, audited model store exists.

    The earlier prototype read mapping configuration from public.bot_settings,
    which has public SELECT policies. That is NOT a private provider store.
    Staging drafts are kept in the isolated admin host SQLite, not the bot.
    """
    return None


async def show_ai_studio_section(
    update: Update, context: ContextTypes.DEFAULT_TYPE, section: str,
):
    """Keep unfinished services informative, without pretending to charge or run AI."""
    from studio_telegram import available as studio_available, section as runtime_section
    studio = studio_available(update, context)
    if not _studio_private_chat(update) or (not _ai_video_is_admin(update) and not studio):
        return
    context.user_data.pop("ai_video_flow", None)
    if studio and await runtime_section(update, context, section, studio):
        return
    back = [InlineKeyboardButton("⬅️ Back to AI Studio", callback_data="ai_video")]

    if section == "video":
        display_name = await _berry_ai_public_name("video")
        text = (
            "🎬 VIDEO STUDIO\n━━━━━━━━━━━━━━━━━━\n"
            + (f"✨ {display_name}\n\n" if display_name else "")
            + "Hasilkan video AI langkah demi langkah.\n\n"
            "Pilih jenis input:"
        )
        buttons = [
            [InlineKeyboardButton("📷 Gambar → Video", callback_data="ai_video_models:15")],
            [InlineKeyboardButton("✍️ Teks → Video", callback_data="ai_video_text")],
        ]
    elif section == "topup":
        text = (
            "💳 BERRY CREDITS — TOP UP\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            "Pilih pakej Berry Credits anda.\n"
            "💱 RM1 = 1,250 Berry Credits\n\n"
            "🍓 Starter · RM5 — 6,250 credits\n"
            "⚡ Creator · RM10 — 12,500 credits\n"
            "💎 Pro · RM20 — 25,000 credits\n"
            "👑 Studio · RM50 — 62,500 credits\n\n"
            + ("✅ QR payment + admin approval. Kredit masuk selepas "
             "pengesahan admin." if _topup_enabled() else
             "🔒 Pembayaran masih OFF sehingga checkout selamat diuji.")
        )
        buttons = [
            [InlineKeyboardButton("🍓 Starter · RM5", callback_data="ai_topup_plan:starter")],
            [InlineKeyboardButton("⚡ Creator · RM10", callback_data="ai_topup_plan:creator")],
            [InlineKeyboardButton("💎 Pro · RM20", callback_data="ai_topup_plan:pro")],
            [InlineKeyboardButton("👑 Studio · RM50", callback_data="ai_topup_plan:studio")],
            [InlineKeyboardButton("💰 My Wallet", callback_data="ai_studio:wallet")],
        ]
    elif section == "wallet":
        balance = await _wallet_balance(update.effective_user.id)
        # Keep the Supabase ledger in MYR; show only Berry Credits in Telegram.
        balance_label = _berry_credits_label(balance) if balance is not None else "Belum tersedia"
        status = (
            "✅ Baki dipaparkan dari Supabase.\n" +
            ("Top Up tersedia melalui QR dan semakan admin." if _topup_enabled() else "Top Up belum aktif.")
            if balance is not None
            else "⚠️ Wallet belum tersedia. Pasang SQL dan set service key di Render."
        )
        text = (
            "💰 MY WALLET\n━━━━━━━━━━━━━━━━━━\n"
            f"Your Balance: {balance_label}\n\n"
            f"{status}"
        )
        buttons = [
            [InlineKeyboardButton("📜 Transaction History", callback_data="ai_studio:transactions")],
            [InlineKeyboardButton("💳 Lihat Top Up Plans", callback_data="ai_studio:topup")],
        ]
    elif section == "transactions":
        transactions = await _wallet_recent_transactions(update.effective_user.id)
        if transactions is None:
            text = "📜 TRANSACTION HISTORY\n\n⚠️ Wallet belum tersedia."
        elif not transactions:
            text = "📜 TRANSACTION HISTORY\n\nBelum ada transaksi."
        else:
            labels = {"topup":"Top Up", "debit":"AI Generation", "refund":"Refund", "adjustment":"Adjustment"}
            lines = []
            for item in transactions:
                try:
                    amount = Decimal(str(item.get("amount", "0")))
                    if not amount.is_finite():
                        raise ValueError("Invalid amount")
                    amount_label = _berry_credits_label(amount, signed=True)
                except (ValueError, InvalidOperation, TypeError):
                    amount_label = "-- Berry Credits"
                kind = labels.get(item.get("kind"), "Transaction")
                timestamp = str(item.get("created_at") or "")[:10]
                lines.append(f"• {timestamp} | {kind} | {amount_label}")
            text = (
                "📜 TRANSACTION HISTORY\n━━━━━━━━━━━━━━━━━━\n"
                "8 transaksi terbaru:\n\n" + "\n".join(lines)
            )
        buttons = [[InlineKeyboardButton("💰 My Wallet", callback_data="ai_studio:wallet")]]
    elif section == "account":
        user = update.effective_user
        text = (
            "👤 ACCOUNT\n━━━━━━━━━━━━━━━━━━\n"
            f"Telegram ID: {user.id}\n"
            f"Username: @{user.username or 'tiada'}\n\n"
            "Lihat baki wallet dan status My Creations melalui menu di bawah."
        )
        buttons = [
            [InlineKeyboardButton("💰 My Wallet", callback_data="ai_studio:wallet"),
             InlineKeyboardButton("📁 My Creations", callback_data="ai_studio:history")],
        ]
    elif section == "templates":
        text = (
            "📝 PROMPT TEMPLATES\n━━━━━━━━━━━━━━━━━━\n"
            "Cuba inspirasi prompt video ini:\n\n"
            "🌅 Cinematic sunrise over a beach, slow camera pan, soft waves.\n\n"
            "🏙️ Night city skyline in the rain, realistic lighting, smooth zoom.\n\n"
            "Salin dan ubah ikut idea anda."
            + (" Pilih Video Studio atau Image Studio untuk semak ketersediaan." if studio else " Generation masih belum aktif.")
        )
        buttons = []
    elif section == "guide":
        text = (
            "📖 QUICK GUIDE\n━━━━━━━━━━━━━━━━━━\n"
            + ("1️⃣ Pilih Video Studio (teks → video) atau Image Studio (teks → gambar).\n"
               "2️⃣ Pilih model dan nisbah yang tersedia.\n"
               "3️⃣ Hantar prompt teks.\n"
               "4️⃣ Semak harga dan tekan Confirm hanya jika bersetuju.\n\n"
               "Tiada debit sebelum Confirm. Jika model atau bajet tidak tersedia, generation dijeda."
               if studio else
               "1️⃣ Pilih Video Studio.\n"
               "2️⃣ Pilih Gambar → Video dan durasi.\n"
               "3️⃣ Pilih model dan ratio.\n"
               "4️⃣ Hantar gambar, kemudian prompt.\n\n"
               "⚠️ Bot masih preview — tiada video akan dijana atau caj dikenakan.")
        )
        buttons = []
    elif section == "tools":
        text = (
            "🧰 MORE TOOLS\n━━━━━━━━━━━━━━━━━━\n"
            "Alat tambahan sedang dirancang. Pilih untuk lihat status:"
        )
        buttons = [
            [InlineKeyboardButton("📺 YouTube Clipper", callback_data="ai_studio:youtube"),
             InlineKeyboardButton("📥 TikTok / Instagram", callback_data="ai_studio:downloader")],
            [InlineKeyboardButton("🎉 Weekly Check-in", callback_data="ai_studio:checkin"),
             InlineKeyboardButton("🏆 Leaderboard", callback_data="ai_studio:leaderboard")],
            [InlineKeyboardButton("🌐 Language", callback_data="ai_studio:language"),
             InlineKeyboardButton("💬 Join Group", callback_data="ai_studio:group")],
        ]
    elif section == "support":
        await show_support(update, context)
        return
    else:
        titles = {
            "image": "🖼️ IMAGE STUDIO",
            "transform": "✨ TRANSFORM PHOTO",
            "voice": "🎙️ VOICE STUDIO",
            "enhance": "⬆️ ENHANCE VIDEO",
            "storyboard": "🎞️ STORYBOARD",
            "topup": "💳 TOP UP",
            "history": "📁 MY CREATIONS",
            "referral": "🎁 REFERRAL",
            "youtube": "📺 YOUTUBE CLIPPER",
            "downloader": "📥 TIKTOK / INSTAGRAM DOWNLOADER",
            "checkin": "🎉 WEEKLY CHECK-IN",
            "leaderboard": "🏆 LEADERBOARD",
            "language": "🌐 LANGUAGE",
            "group": "💬 JOIN GROUP",
        }
        if section not in titles:
            await _safe_edit_or_send(
                update.callback_query,
                "⚠️ Menu tidak ditemui.",
                reply_markup=InlineKeyboardMarkup([back]),
            )
            return
        label = await _berry_ai_public_name(section) if section in {"image", "transform", "voice", "enhance", "storyboard"} else None
        text = (
            f"{titles[section]}\n━━━━━━━━━━━━━━━━━━\n\n"
            + (f"✨ {label}\n\n" if label else "")
            + "🚧 Fungsi ini belum tersedia dalam Berry AI Studio.\n"
            "Ia akan diaktifkan selepas sistem berkaitan siap.\n\n"
            "🔒 Tiada caj dikenakan."
        )
        buttons = []

    await _safe_edit_or_send(
        update.callback_query, text,
        reply_markup=InlineKeyboardMarkup(buttons + [back]),
    )


BERRY_TOPUP_PLANS = {
    "starter": ("🍓 Starter", 5, 6250),
    "creator": ("⚡ Creator", 10, 12500),
    "pro": ("💎 Pro", 20, 25000),
    "studio": ("👑 Studio", 50, 62500),
}


async def show_ai_topup_plan(update: Update, context: ContextTypes.DEFAULT_TYPE, plan_key: str):
    """Preview plan with a button; checkout disabled until wallet crediting is safe."""
    from studio_telegram import available as studio_available
    studio = studio_available(update, context)
    if not _studio_private_chat(update) or (not _ai_video_is_admin(update) and not (studio and studio.customer_mode)):
        return
    if studio:
        from studio_telegram import section as runtime_section
        if await runtime_section(update, context, "topup", studio):
            return
    plan = BERRY_TOPUP_PLANS.get(plan_key)
    if not plan:
        return
    name, amount, credits = plan
    checkout_info = (
        "✅ Bayar menggunakan QR Browse Shop. "
        "Upload resit, kemudian admin mesti SAHKAN transaksi sebelum "
        "Berry Credits dikreditkan."
        if _topup_enabled() else
        "🚧 Checkout belum diaktifkan. Tiada caj dibuat. "
        "Butang Confirm hanya akan berfungsi selepas ujian keselamatan selesai."
    )
    await _safe_edit_or_send(
        update.callback_query,
        f"🧾 PENGESAHAN TOP UP\n━━━━━━━━━━━━━━━━━━\n\n"
        f"Plan: {name}\n"
        f"Jumlah: RM{amount:.2f}\n"
        f"Berry Credits: {credits:,}\n"
        f"Kadar: RM1 = 1,250 credits\n\n"
        + checkout_info,
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("💳 Confirm & Pay", callback_data=f"ai_topup_checkout:{plan_key}")],
            [InlineKeyboardButton("⬅️ Pilih Plan Lain", callback_data="ai_studio:topup")],
        ]),
    )


# Feature is OFF by default until the DB RPC migration is reviewed and applied.
def _topup_enabled() -> bool:
    return bool(_get_env("BERRY_TOPUP_CHECKOUT_ENABLED") == "true"
                and TENANT_ID and SUPABASE_SERVICE_KEY)


def _topup_plan_for_order(order: dict):
    # Server-side price + credits are derived from an immutable plan code,
    # never from client-supplied amounts.
    if not str(order.get("id", "")).startswith("BT"):
        return None
    name = str(order.get("product_name") or "")
    for key, plan in BERRY_TOPUP_PLANS.items():
        if name == f"Berry Credits Top Up: {key}" and Decimal(str(order.get("amount"))) == Decimal(plan[1]):
            return key, plan
    return None


async def checkout_ai_topup(update: Update, context: ContextTypes.DEFAULT_TYPE, key: str):
    user, chat = update.effective_user, update.effective_chat
    if not user or not chat or chat.type != "private" or chat.id != user.id:
        return
    from studio_telegram import available as studio_available
    studio = studio_available(update, context)
    if user.id != ADMIN_ID and not (studio and studio.customer_mode):
        return
    if studio and not studio.customer_mode:
        await update.callback_query.message.reply_text("⚠️ Wallet staging tidak menerima pembayaran sebenar.")
        return
    if studio and studio.customer_mode:
        try:
            ready = bool(await asyncio.to_thread(studio.available_modes))
        except Exception:
            ready = False
        if not ready:
            await update.callback_query.message.reply_text("⚠️ Top Up Studio dijeda sementara. Tiada bayaran diterima.")
            return
    if not _topup_enabled():
        await update.callback_query.message.reply_text(
            "🚧 Checkout belum diaktifkan. Sila cuba lagi selepas pengumuman rasmi.")
        return
    # Rollout defaults to admin-only; a separate explicit flag is required
    # before any real customer can initiate a manual QR payment.
    if (_get_env("BERRY_TOPUP_ADMIN_ONLY", "true") != "false"
            and update.effective_user.id != ADMIN_ID):
        await update.callback_query.message.reply_text(
            "🔒 Top Up masih dalam ujian admin. Tiada bayaran diterima.")
        return
    plan = BERRY_TOPUP_PLANS.get(key)
    if not plan:
        return
    if await _offer_existing_unpaid_order(update, context):
        return
    user = update.effective_user
    # One active order per user, matching existing Browse Shop policy.
    try:
        def create():
            from topup_checkout import create_topup_order
            return create_topup_order(_httpx, SUPABASE_URL, SUPABASE_SERVICE_KEY,
                TENANT_ID, user.id, user.username or "", key, update.update_id)
        order, created = await _run_supabase("ai_topup.checkout", create, attempts=1)
    except Exception as exc:
        log.warning("[TOPUP] checkout unavailable: %s", type(exc).__name__)
        await update.callback_query.message.reply_text("⚠️ Gagal buat order. Cuba lagi.")
        return
    if order.get("status") not in ("pending", "waiting", "waiting_approval"):
        await update.callback_query.message.reply_text(
            "ℹ️ Order ini sudah selesai atau ditutup. Tiada order baharu dibuat.")
        return
    if order.get("status") in ("waiting", "waiting_approval"):
        await update.callback_query.message.reply_text(
            "ℹ️ Resit order ini sudah diterima dan sedang menunggu semakan admin. Tak perlu bayar sekali lagi.")
        return
    if not created and not _topup_plan_for_order(order):
        await _offer_existing_unpaid_order(update, context, order)
        return
    await send_shop_payment_methods(context, update.effective_chat.id, user.id, order, order["id"])


def _topup_approve_atomic(order_id: str, admin_id: int):
    """One DB transaction updates order and credits MYR wallet idempotently."""
    if not _topup_enabled():
        raise RuntimeError("Topup checkout disabled")
    resp = _httpx.post(
        f"{SUPABASE_URL}/rest/v1/rpc/berry_approve_topup_order",
        headers=_sb_admin_headers(),
        json={"p_tenant_id": TENANT_ID, "p_order_id": order_id,
              "p_admin_id": admin_id},
        timeout=20,
    )
    resp.raise_for_status()
    result = resp.json()
    if not isinstance(result, dict) or not result.get("order_id"):
        raise RuntimeError("Unexpected approval RPC response")
    return result


async def handle_topup_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """PDF/image document receipts, only for an active Berry Credits order."""
    oid = context.user_data.get("pending_receipt")
    doc = update.message.document if update.message else None
    if not oid or not doc or not _topup_enabled():
        return
    rows = await _run_supabase("topup.document.lookup", lambda: sb_admin_get(
        "orders", f"select=*&id=eq.{oid}&user_id=eq.{update.effective_user.id}&limit=1"), attempts=1)
    order = rows[0] if rows else {}
    if not _topup_plan_for_order(order) or order.get("status") != "pending":
        await update.message.reply_text("⚠️ Resit hanya boleh dihantar untuk top-up yang masih pending.")
        return
    if doc.mime_type not in ("application/pdf", "image/jpeg", "image/png") or (doc.file_size or 0) > 10*1024*1024:
        await update.message.reply_text("⚠️ Hantar resit PDF/JPG/PNG maksimum 10MB.")
        return
    await _store_topup_receipt(update, context, oid, doc.file_id, as_document=True)


async def _store_topup_receipt(update, context, oid: str, file_id: str, as_document=False):
    user = update.effective_user
    def save():
        updated = sb_admin_patch("orders",
            f"id=eq.{oid}&user_id=eq.{user.id}&status=eq.pending",
            {"receipt_file_id": file_id, "status": "waiting_approval"})
        if len(updated) != 1:
            raise RuntimeError("Receipt order is not pending")
        return updated[0]
    order = await _run_supabase("topup.receipt.save", save, attempts=1)
    context.user_data.pop("pending_receipt", None)
    await update.message.reply_text(
        f"✅ Resit diterima untuk {oid}. Admin akan semak pembayaran dahulu.")
    buttons = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Approve", callback_data=f"approve_{oid}"),
        InlineKeyboardButton("❌ Reject", callback_data=f"reject_{oid}"),
    ]])
    caption = (f"🍓 BERRY CREDITS TOP UP\nOrder: {oid}\n"
               f"User: {user.id}\nPlan: {order['product_name']}\n"
               f"Amount: RM{order['amount']}")
    if as_document:
        await context.bot.send_document(chat_id=ADMIN_ID, document=file_id,
                                        caption=caption, reply_markup=buttons)
    else:
        await context.bot.send_photo(chat_id=ADMIN_ID, photo=file_id,
                                     caption=caption, reply_markup=buttons)


async def show_ai_video_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Select a reviewed Text-to-Video model before its quotation settings.

    Preview only; this function cannot debit a wallet or call the provider.
    """
    if not _ai_video_is_admin(update):
        return
    context.user_data.pop("ai_video_flow", None)
    from ai_product_catalog import get_product
    product = get_product("minimax_turbo_video")
    if _get_env("BERRY_QUOTE_FLOW_ENABLED") != "true":
        await _safe_edit_or_send(
            update.callback_query,
            "✍️ TEKS → VIDEO\n━━━━━━━━━━━━━━━━━━\n\n"
            "🚧 Quotation belum diaktifkan. Tiada caj dikenakan.",
            reply_markup=_ai_video_back_button("ai_studio:video"),
        )
        return
    await _safe_edit_or_send(
        update.callback_query,
        "✍️ TEKS → VIDEO\n━━━━━━━━━━━━━━━━━━\n"
        "Langkah 1 — Pilih model\n\n"
        f"🎬 {product.name}\n"
        f"• Durasi: {product.duration_seconds} saat\n"
        f"• Resolution: {product.resolution}\n"
        "• Input: prompt teks\n"
        "• Quotation sahaja, tiada penjanaan berbayar\n\n"
        "Harga ditentukan oleh pricing engine selepas semakan FX/kos.",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🎬 MiniMax H3 Max Turbo — 10s",
                                  callback_data="ai_quote_menu")],
            [InlineKeyboardButton("⬅️ Video Studio",
                                  callback_data="ai_studio:video")],
        ]),
    )

async def show_ai_video_duration(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Group models by duration before showing individual options or prices."""
    if not _ai_video_is_admin(update):
        return
    context.user_data.pop("ai_video_flow", None)
    await _safe_edit_or_send(
        update.callback_query,
        "📷 GAMBAR → VIDEO\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "Langkah 1/3 — Pilih durasi\n\n"
        "Nak video sepanjang berapa saat?\n\n"
        "✅ 15 saat tersedia untuk preview.\n"
        "Durasi lain belum tersedia.\n\n"
        "💡 Harga dalam RM akan dipaparkan pada pilihan model "
        "selepas harga sebenar ditetapkan.",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("⚡ 8–10 saat (akan datang)", callback_data="ai_video_unavailable:short")],
            [InlineKeyboardButton("🎬 15 saat (preview)", callback_data="ai_video_models:15")],
            [InlineKeyboardButton("🎞️ 30 saat (akan datang)", callback_data="ai_video_unavailable:long")],
            [InlineKeyboardButton("⬅️ Kembali", callback_data="ai_video")],
        ]),
    )


async def show_ai_video_unavailable(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Set clear expectations for durations with no verified integration."""
    if not _ai_video_is_admin(update):
        return
    await _safe_edit_or_send(
        update.callback_query,
        "🚧 Durasi ini belum tersedia dalam Berry AI Studio.\n\n"
        "Model dan harga akan diaktifkan selepas API provider disahkan.",
        reply_markup=_ai_video_back_button("ai_video_duration"),
    )


async def show_ai_video_models(update: Update, context: ContextTypes.DEFAULT_TYPE, duration: str = "15"):
    """Show only matching models, not a wall of servers and mixed pricing."""
    if not _ai_video_is_admin(update):
        return
    context.user_data.pop("ai_video_flow", None)
    if duration != "15":
        await show_ai_video_unavailable(update, context)
        return
    await _safe_edit_or_send(
        update.callback_query,
        "🤖 PILIH MODEL\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "Langkah 1/3 — Pilih model (Gambar → Video)\n\n"
        "🔥 Gemini Omni Flash\n"
        "• Durasi: 15 saat\n"
        "• Kualiti: 720p\n"
        "• Audio: tersedia\n"
        "• Input: 1 gambar + prompt\n"
        "• Harga: belum ditetapkan (RM)\n\n"
        "Model lain akan disenaraikan mengikut durasi "
        "apabila API dan harga disahkan.\n\n"
        "🔒 Demo sahaja. Tiada caj.",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔥 Pilih Gemini Omni Flash", callback_data="ai_video_ratio")],
            [InlineKeyboardButton("⬅️ Pilih Jenis Input", callback_data="ai_studio:video")],
        ]),
    )


async def show_ai_video_ratio(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Last configuration screen before photo and prompt inputs."""
    if not _ai_video_is_admin(update):
        return
    context.user_data.pop("ai_video_flow", None)
    await _safe_edit_or_send(
        update.callback_query,
        "🎬 GEMINI OMNI FLASH\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "Langkah 2/3 — Tetapan Video\n\n"
        "⏱ Durasi: 15 saat\n"
        "📺 Resolution: 720p\n"
        "🔊 Audio: tersedia\n"
        "💰 Harga: belum ditetapkan\n\n"
        "📷 Sediakan 1 gambar dan prompt.\n"
        "📐 Pilih aspect ratio:",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🖥️ Landscape · 16:9", callback_data="ai_video_photo:16:9")],
            [InlineKeyboardButton("📱 Portrait · 9:16", callback_data="ai_video_photo:9:16")],
            [InlineKeyboardButton("⬅️ Kembali", callback_data="ai_video_models:15")],
        ]),
    )


async def request_ai_video_photo(update: Update, context: ContextTypes.DEFAULT_TYPE, ratio: str):
    """Start an ephemeral preview session without writing to the database."""
    if not _ai_video_is_admin(update):
        return
    if ratio not in ("16:9", "9:16"):
        return
    if context.user_data.get("pending_receipt"):
        await _safe_edit_or_send(
            update.callback_query,
            "⚠️ Ada proses penghantaran resit yang belum selesai. "
            "Selesaikan atau batalkan order tersebut dahulu.",
            reply_markup=_ai_video_back_button("ai_video_ratio"),
        )
        return
    context.user_data["ai_video_flow"] = {
        "stage": "await_photo",
        "model": "Gemini Omni Flash (15s)",
        "ratio": ratio,
    }
    await _safe_edit_or_send(
        update.callback_query,
        f"🔥 Gemini Omni Flash (15s) ({ratio})\n\n"
        "📷 Hantar SATU gambar rujukan untuk mula.\n"
        "Kemudian bot akan minta prompt.\n\n"
        "⚠️ Preview sahaja — video belum akan dijana.",
        reply_markup=_ai_video_back_button("ai_video_ratio"),
    )


async def accept_ai_video_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Return True only if the photo was consumed by the AI Studio preview."""
    if not _ai_video_is_admin(update):
        return False
    state = context.user_data.get("ai_video_flow")
    if not isinstance(state, dict) or state.get("stage") != "await_photo":
        return False
    # Receipt processing has precedence; do not consume payment evidence.
    if context.user_data.get("pending_receipt"):
        return False
    state["photo_file_id"] = update.message.photo[-1].file_id
    state["stage"] = "await_prompt"
    await update.message.reply_text(
        f"✅ Gambar diterima! Ratio: {state['ratio']}\n\n"
        "✏️ Sekarang hantar prompt untuk video.\n"
        "Contoh: Cinematic sunrise, slow camera pan, birds singing.\n\n"
        "⚠️ Ini preview; gambar tidak dihantar ke AI provider.",
        reply_markup=_ai_video_back_button("ai_video_ratio"),
    )
    return True


async def accept_ai_video_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Render a harmless summary; actual generation is intentionally disabled."""
    if not _ai_video_is_admin(update):
        return False
    state = context.user_data.get("ai_video_flow")
    if not isinstance(state, dict) or state.get("stage") != "await_prompt":
        return False
    prompt = (update.message.text or "").strip()
    if not prompt or len(prompt) > 1500:
        await update.message.reply_text("⚠️ Prompt mesti antara 1 hingga 1500 aksara.")
        return True
    context.user_data.pop("ai_video_flow", None)
    await update.message.reply_text(
        "✅ PREVIEW REQUEST\n\n"
        f"🎬 Model: {state['model']}\n"
        f"📐 Ratio: {state['ratio']}\n"
        "📷 Gambar: diterima\n"
        f"✏️ Prompt: {prompt}\n\n"
        "🔒 Belum dihantar untuk generation. Tiada caj dikenakan.",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔄 Cuba Lagi", callback_data="ai_video_models")],
            [InlineKeyboardButton("🏠 Home", callback_data="home")],
        ]),
    )
    return True


async def show_home(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.pop("ai_video_flow", None)
    context.user_data.pop("canva_edu_email_flow", None)
    context.user_data.pop("netflix_profile_flow", None)
    user = update.effective_user
    total_users = total_sold = 0

    try:
        users, sold = await asyncio.gather(
            _run_supabase("home.users", lambda: sb_get("users", "select=id")),
            _run_supabase("home.sales", lambda: sb_get("orders", "select=id&status=eq.completed")),
        )
        total_users, total_sold = len(users or []), len(sold or [])
    except Exception as exc:
        log.warning(f"Supabase home: {_safe_error(exc)}")
    await update.callback_query.edit_message_text(
        f"👋 Hi {user.first_name}!\nWelcome to My Store.\n\n"
        f"👤 Account\n• ID: {user.id}\n• Username: @{user.username or 'tiada'}\n\n"
        f"📊 Store Stats\n• Total Users: {total_users}\n• Total Sold: {total_sold} pcs\n\n"
        f"Tekan butang di bawah untuk mula!",
        reply_markup=main_kb(update.effective_user.id))

# ─── Admin Helper ─────────────────────────────────────────────────────────────

async def _admin_notify(context: ContextTypes.DEFAULT_TYPE, text: str):
    if not ADMIN_ID:
        return
    try:
        await context.bot.send_message(chat_id=ADMIN_ID, text=text)
    except Exception as exc:
        log.warning(f"Admin notify: {_safe_error(exc)}")


def _censor_username(username: str | None) -> str:
    """Return censored username: first 2 chars + ****** + last char."""
    if not username:
        return "Customer"
    u = username.lstrip("@")
    if not u:
        return "Customer"
    if len(u) == 1:
        return u + "******"
    if len(u) == 2:
        return u[0] + "******" + u[1]
    return u[:2] + "******" + u[-1]


async def _post_testimonial(context, order: dict):
    """Auto-post a delivery testimonial to the Telegram channel when an order is completed."""
    order_id = order.get("id", "?")
    log.info(f"[TESTIMONIAL] Attempting to post for order {order_id}")
    try:
        censored     = _censor_username(order.get("username"))
        product_name = order.get("product_name") or "—"
        quantity     = order.get("quantity") or 1

        try:
            total_completed = await asyncio.wait_for(
                asyncio.to_thread(
                    lambda: len(sb_get("orders", "select=id&status=eq.completed"))
                ),
                timeout=10,
            )
        except Exception as exc:
            log.warning(f"Testimonial: could not fetch total completed count: {_safe_error(exc)}")
            total_completed = "?"

        text = (await _setting(
            "testimonial_template",
            "🎉 New successful order delivered!\n"
            "👤 Buyer: {buyer}\n"
            "📦 Product: {product}\n"
            "📋 Quantity: {qty}\n"
            "__________________\n"
            "🔥 Total sold: {total} units"
        )).format(
            buyer=censored,
            product=product_name,
            qty=quantity,
            total=total_completed,
        )

        await _announce_channel_event(context, "shop", str(order_id), text)
    except Exception as exc:
        log.error(f"[TESTIMONIAL] Failed: {_safe_error(exc)}")


# ─── Loyalty Points ───────────────────────────────────────────────────────────



async def _send_points_notification(context, user_id: int):
    """Disabled — points reward system removed."""
    log.info("[POINTS_MESSAGE] disabled permanently")
    return False


# ─── Rate Limiter ─────────────────────────────────────────────────────────────
# Max 5 button presses per 3 seconds per user.

_rate_data: dict[int, list] = {}
_RATE_WINDOW = 3.0
_RATE_MAX    = 5

def _is_rate_limited(user_id: int) -> bool:
    now = time.monotonic()
    stamps = [t for t in _rate_data.get(user_id, []) if now - t < _RATE_WINDOW]
    if len(stamps) >= _RATE_MAX:
        _rate_data[user_id] = stamps
        return True
    stamps.append(now)
    _rate_data[user_id] = stamps
    return False

# ─── Flow Message Cleanup ──────────────────────────────────────────────────
# Track and delete bot messages so the chat stays clean.
# Tags: shop_list, product_detail, variant_select, order_summary,
#        active_order, payment_qr, receipt_instruction, error_message

FLOW_TAGS = ["shop_list", "product_detail", "variant_select", "order_summary", "payment_method",
             "active_order", "payment_qr", "receipt_instruction", "error_message"]

def _flow_key():
    return "flow_messages"

async def safe_delete_message(bot, chat_id: int, message_id: int) -> bool:
    """Delete a message silently. Return True if deleted. Never crash."""
    try:
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
        return True
    except Exception as exc:
        log.info(f"[CLEANUP] delete_failed chat={chat_id} msg={message_id}: {_safe_error(exc)}")
        return False

def track_flow_message(context, message, tag: str):
    """Store message_id under tag in context.user_data for later cleanup."""
    if tag not in FLOW_TAGS:
        log.warning(f"[FLOW] unknown tag={tag}")
        return
    context.user_data.setdefault(_flow_key(), {})[tag] = message.message_id

async def delete_flow_messages(context, bot, chat_id: int, user_id: int = None, tags: list = None):
    """Delete tracked flow messages concurrently; return only successful IDs."""
    flow = context.user_data.get(_flow_key(), {})
    if tags is None:
        tags = list(flow.keys())
    targets = []
    for tag in tags:
        msg_id = flow.pop(tag, None)
        if msg_id:
            targets.append((tag, msg_id))
    deleted_ids = set()
    if targets:
        results = await asyncio.gather(*(
            safe_delete_message(bot, chat_id, msg_id) for _, msg_id in targets
        ))
        for (tag, msg_id), ok in zip(targets, results):
            log.info(f"[CLEANUP] tag={tag} msg_id={msg_id} user_id={user_id or '?'} deleted={'yes' if ok else 'no'}")
            if ok:
                deleted_ids.add(msg_id)
    return deleted_ids

def _lock_key(user_id, order_id, action):
    return f"lock:{user_id}:{order_id}:{action}"

def _acquire_lock(context, user_id, order_id, action, ttl=5.0):
    """Acquire a per-(user,order,action) lock. Returns True if acquired."""
    key = _lock_key(user_id, order_id, action)
    now = time.monotonic()
    existing = context.bot_data.get(key)
    if existing and now - existing < ttl:
        return False
    context.bot_data[key] = now
    return True

def _release_lock(context, user_id, order_id, action):
    """Release a per-(user,order,action) lock."""
    context.bot_data.pop(_lock_key(user_id, order_id, action), None)

# ─── Button Router ────────────────────────────────────────────────────────────

async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q    = update.callback_query
    data = q.data
    log.info(f"Button: {data} from {update.effective_user.id}")

    # Coming-soon buttons never create a payment or change an order.
    if data == "berry_pay_soon":
        await q.answer("Coming soon — this payment method is not available yet.", show_alert=True)
        return

    # ═══ Answer immediately to dismiss Telegram loading BEFORE any slow logic ═══
    try:
        await q.answer()
    except Exception:
        log.exception(f"[BUTTON] Failed to answer callback query data={data!r}")

    # Guard every button, including stale shop/order buttons from old messages.
    if data == "verify_join":
        if not await _check_membership_for_update(update, context):
            await _send_join_message(update)
            return
        pending = context.user_data.pop("force_join_pending_start", "")
        if pending == "browse_shop":
            await show_shop(update, context)
        elif pending == "ai_studio":
            await show_ai_video(update, context)
        elif pending == "turnitin":
            await _turnitin_callback(update, context, "turnitin")
        elif pending == "support":
            await cmd_support_menu(update, context)
        elif re.fullmatch(r"ref_[0-9]{1,18}",pending):
            try:
                def register_ref_customer():
                    user=update.effective_user
                    existed=bool(sb_admin_get("users",f"select=id&id=eq.{user.id}&limit=1"))
                    return not existed and _register_checkout_customer(user)
                if await _run_supabase("studio.referral_registration",register_ref_customer,attempts=1):
                    await _record_studio_referral(update,context,pending)
            except Exception: log.warning("[STUDIO] referral registration unavailable")
            await show_ai_video(update,context)
        else:
            await show_home(update, context)
        return
    if not await _check_membership_for_update(update, context):
        await _send_join_message(update)
        return
    # Leaving support for another menu closes the chat to protect order uploads.
    if data not in ("support", "support:start", "support:end"):
        flow = _support_flow(context)
        if flow and update.effective_user.id != ADMIN_ID:
            try:
                await flow.leave(update.effective_user.id)
            except Exception as exc:
                log.warning("[SUPPORT] navigation close unavailable: %s", type(exc).__name__)

    # ── Rate limit check — edit message since answer() already consumed alert ──
    if _is_rate_limited(update.effective_user.id):
        try:
            await q.edit_message_text("⏳ Terlalu laju! Sila tunggu sebentar.")
        except Exception:
            pass
        return

    # ── Expired check (does Supabase query — already answered above) ───────────
    if await _block_if_expired(update, context):
        return

    if data.startswith("hp_order_test:"):
        if _hitpay_order_test_enabled() and update.effective_user.id == ADMIN_ID:
            await _hitpay_order_test(update, context)
        return

    # ── Backward compatibility for old callback data patterns ────────────────
    # Normalize old formats to new colon-separated format
    if data == "continue_payment" or data.startswith("continue_payment:"):
        suffix = data.split(":", 1)[1] if ":" in data else ""
        data = f"pay:{suffix}"
        log.info(f"[COMPAT] normalized continue_payment → pay: order_id={suffix!r}")
    elif data.startswith("pay:"):
        pass  # already new format
    elif data.startswith("payment_"):
        suffix = data[len("payment_"):]
        data = f"pay:{suffix}"
        log.info(f"[COMPAT] normalized payment_ → pay: order_id={suffix!r}")
    elif data.startswith("cancel_order:"):
        pass  # already new format
    elif data == "cancel_order":
        data = "cancel_order:"
        log.info("[COMPAT] normalized cancel_order → cancel_order:")
    elif data.startswith("cancel:"):
        suffix = data.split(":", 1)[1] if ":" in data else ""
        data = f"cancel_order:{suffix}"
        log.info(f"[COMPAT] normalized cancel: → cancel_order: order_id={suffix!r}")
    elif re.fullmatch(r"cancel_(?:ORD|TT|BT)[A-Za-z0-9]+", data):
        suffix = data[len("cancel_"):]
        data = f"cancel_order:{suffix}"
        log.info(f"[COMPAT] normalized cancel_ → cancel_order: order_id={suffix!r}")
    elif data.startswith("paid_"):
        suffix = data[len("paid_"):]
        data = f"paid:{suffix}"
        log.info(f"[COMPAT] normalized paid_ → paid: order_id={suffix!r}")

    # A user who navigates away cannot accidentally send profile data to a
    # different checkout; only Netflix's own Back controls preserve this stage.
    context.user_data.pop("canva_edu_email_flow", None)
    if not data.startswith("studio_pilot:"):
        context.user_data.pop("berry_studio_prompt", None)
    if data != "ai_image_prompt":
        context.user_data.pop("ai_image_flow", None)
    if not data.startswith("ai_quote_ratio:"):
        context.user_data.pop("ai_quote_flow", None)
    if not data.startswith("netflix_back:"):
        context.user_data.pop("netflix_profile_flow", None)

    try:
        if data == "turnitin" or data.startswith("turnitin:"):
            await _turnitin_callback(update, context, data)
        elif data == "home":               await show_home(update, context)
        elif data == "shop":               await show_shop(update, context)
        elif data == "ai_video":           await show_ai_video(update, context)
        elif data.startswith("ai_topup_checkout:"):
            await checkout_ai_topup(update, context, data.split(":", 1)[1])
        elif data.startswith("ai_topup_plan:"):
            await show_ai_topup_plan(update, context, data.split(":", 1)[1])
        elif data == "ai_topup_checkout_locked":
            await q.answer("Checkout belum aktif. Tiada bayaran diterima.", show_alert=True)
        elif data.startswith("ai_studio:"):
            await show_ai_studio_section(update, context, data.split(":", 1)[1])
        elif data.startswith("studio_pilot:"):
            from studio_telegram import callback as studio_pilot_callback
            await studio_pilot_callback(update, context, data)
        elif data == "ai_image_prompt":
            await _ai_image_prompt(update, context)
        elif data == "ai_quote_menu":
            await _ai_quote_menu(update, context)
        elif data.startswith("ai_quote_ratio:"):
            # Even a forged/stale callback cannot enter the quote prompt.
            flow = _quote_flow(context) if _quote_preview_owner(update) else None
            ratio = data.split(":", 1)[1]
            if not _quote_preview_owner(update):
                await q.answer("AI quotation belum tersedia.", show_alert=True)
            elif ratio not in ("16:9", "9:16"):
                await q.answer("Nisbah aspek tidak disokong.", show_alert=True)
            elif flow is None and _quote_preview_owner(update):
                context.user_data["ai_quote_flow"] = {
                    "stage": "preview_prompt", "aspect_ratio": ratio}
                await _safe_edit_or_send(
                    update.callback_query,
                    "📝 ADMIN PREVIEW — Hantar prompt (1–1500 aksara).\n"
                    "Harga tidak dikira. Tiada caj dikenakan.")
            elif flow is None:
                await q.answer("Quotation belum tersedia.", show_alert=True)
            else:
                context.user_data["ai_quote_flow"] = flow.start_prompt(
                    update.effective_user.id, ratio)
                await _safe_edit_or_send(
                    update.callback_query,
                    "📝 Hantar prompt anda sebagai mesej teks (1–1500 aksara).")
        elif data.startswith("ai_image_confirm:"):
            await _ai_image_confirm(update, context, data.split(":", 1)[1])
        elif data.startswith("ai_image_cancel:"):
            await _ai_image_cancel(update, context, data.split(":", 1)[1])
        elif data.startswith("ai_video_confirm:"):
            flow = _video_flow(context)
            if flow is None:
                await q.answer("AI Video belum diaktifkan. Tiada caj dikenakan.",
                               show_alert=True)
            else:
                try:
                    from telegram_video_handlers import consent_callback
                    await consent_callback(update, context, "confirm",
                                            data.split(":", 1)[1])
                except Exception:
                    await _safe_edit_or_send(
                        update.callback_query,
                        "🔒 Generation video belum diaktifkan. "
                        "Tiada debit atau penjanaan dibuat.")
        elif data.startswith("ai_video_cancel:"):
            flow = _video_flow(context)
            if flow is None:
                await q.answer("AI Video belum diaktifkan.", show_alert=True)
            else:
                try:
                    from telegram_video_handlers import consent_callback
                    await consent_callback(update, context, "cancel",
                                            data.split(":", 1)[1])
                except Exception:
                    await _safe_edit_or_send(
                        update.callback_query,
                        "❌ Dibatalkan. Tiada debit dibuat.")
        elif data == "ai_video_text":      await show_ai_video_text(update, context)
        elif data == "ai_video_duration":  await show_ai_video_duration(update, context)
        elif data.startswith("ai_video_unavailable:"):
            await show_ai_video_unavailable(update, context)
        elif data == "ai_video_models":    await show_ai_video_models(update, context)
        elif data.startswith("ai_video_models:"):
            await show_ai_video_models(update, context, data.split(":", 1)[1])
        elif data == "ai_video_ratio":     await show_ai_video_ratio(update, context)
        elif data.startswith("ai_video_photo:"):
            await request_ai_video_photo(update, context, data.split(":", 1)[1])
        elif data.startswith("netflix_back:"):
            await _netflix_back(update, context, data.split(":", 1)[1])
        elif data == "myorders":           await my_orders(update, context)
        elif data == "referral":           await _turnitin_callback(update, context, "turnitin")
        elif data == "support":            await show_support(update, context)
        elif data == "support:start":      await _support_flow(context).start(update, context)
        elif data == "support:end":        await _support_flow(context).end(update, context)
        elif data == "qty_display":        pass

        elif data.startswith("product_"):
            await show_product(update, context, int(data.split("_")[1]))

        elif data.startswith("variant_confirm_") or data.startswith("variant_"):
            _t_variant = time.monotonic()
            try:
                # First tap previews the terms. Only an explicit confirmation creates an order.
                is_confirm = data.startswith("variant_confirm_")
                vid = int(data.removeprefix("variant_confirm_") if is_confirm else data.removeprefix("variant_"))

                # Always read the latest terms at confirmation; create_order revalidates stock/price.
                v = None
                if not is_confirm:
                    _, cached_variants = await _get_cached_products_and_variants()
                    v = next((item for item in (cached_variants or []) if str(item.get("id")) == str(vid)), None)
                if not v:
                    _vid = vid
                    v_rows = await _run_supabase(
                        f"product_variants.fetch id={vid}",
                        lambda: sb_get(
                            "product_variants",
                            f"select=id,product_id,variant_name,stock,price,description&id=eq.{_vid}&limit=1",
                        ),
                    )
                    v = v_rows[0] if v_rows else None
                if not v:
                    await q.edit_message_text("⚠️ Variant tidak ditemui.", reply_markup=back_shop())
                    return

                v_label = v.get("variant_name")
                v_price = v.get("price")
                pid     = int(v.get("product_id"))

                if not v_label or v_price is None:
                    log.warning(f"Variant id={vid} missing name or price: {v!r}")
                    await q.edit_message_text("⚠️ Ralat variant. Sila cuba lagi.", reply_markup=back_shop())
                    return

                if int(v.get("stock") or 0) < 1:
                    await q.edit_message_text(
                        "⚠️ Stok pakej ini dah habis. Pilih pakej lain ya.",
                        reply_markup=InlineKeyboardMarkup([
                            [InlineKeyboardButton("⬅️ Back to Variants", callback_data=f"product_{pid}")],
                        ]),
                    )
                    return

                if not is_confirm:
                    cached_products, _ = await _get_cached_products_and_variants()
                    product = next((item for item in cached_products if str(item.get("id")) == str(pid)), {})
                    variant_desc = (v.get("description") or "").strip()
                    preview = (
                        f"📦 {product.get('name', 'Browse Shop')}\n"
                        f"─────────────────────\n"
                        f"✨ Pakej: {v_label.strip()}\n"
                        f"💳 Harga: RM {float(v_price):.2f}\n"
                        f"📊 Stok tersedia: {int(v['stock'])}\n\n"
                        f"{variant_desc or '🛡️ Warranty 7 hari.'}\n\n"
                        "Dah sesuai? Tekan confirm untuk teruskan checkout 👇"
                    )
                    preview_msg = await q.edit_message_text(
                        preview,
                        reply_markup=InlineKeyboardMarkup([
                            [InlineKeyboardButton("✅ Confirm & Checkout", callback_data=f"variant_confirm_{vid}")],
                            [InlineKeyboardButton("⬅️ Back to Variants", callback_data=f"product_{pid}")],
                        ]),
                    )
                    track_flow_message(context, preview_msg, "variant_select")
                    return

                # Store selected variant_id in user_data for any downstream use
                context.user_data["selected_variant_id"] = vid
                context.user_data["selected_variant_desc"] = (v.get("description") or "").strip()

                if _needs_canva_edu(pid, vid):
                    await _start_canva_edu_email(update, context, pid, v)
                    return

                if _needs_netflix_profile(pid, v_label):
                    await _start_netflix_profile(update, context, pid, v)
                    return

                await create_order(update, context, pid, 1,
                                   variant_label=str(v_label), variant_price=float(v_price))
                log.info(f"[TIMING] variant_callback total_ms={int((time.monotonic()-_t_variant)*1000)} variant_id={vid} product_id={pid}")

            except (ValueError, IndexError) as exc:
                log.warning(f"variant callback parse error data={data!r}: {_safe_error(exc)}")
                await q.edit_message_text("⚠️ Ralat. Sila mulakan semula.", reply_markup=back_shop())
            except Exception as exc:
                log.error(f"variant handler error data={data!r}: {_safe_error(exc)}", exc_info=True)
                try:
                    await q.edit_message_text("⚠️ Ralat. Sila cuba lagi.", reply_markup=back_shop())
                except Exception:
                    pass

        elif data.startswith("qty_minus_"):
            parts = data.split("_")          # ['qty', 'minus', pid, qty]
            await qty_adjust(update, context, int(parts[2]), int(parts[3]), -1)

        elif data.startswith("qty_plus_"):
            parts = data.split("_")          # ['qty', 'plus', pid, qty]
            await qty_adjust(update, context, int(parts[2]), int(parts[3]), +1)

        elif data.startswith("buy_"):
            parts = data.split("_")
            await create_order(update, context, int(parts[1]), int(parts[2]))

        elif data.startswith("order_view:"):
            await show_existing_order(update, context, data.split(":", 1)[1])
        elif data.startswith("cancel_review:"):
            await show_cancel_review(update, context, data.split(":", 1)[1])
        elif data.startswith("request_cancel:"):
            await request_order_cancellation(update, context, data.split(":", 1)[1])
        elif data.startswith("admin_cancel_review:"):
            await admin_review_shop_cancel(update, context, data.split(":", 1)[1])
        elif data.startswith("admin_cancel_confirm:"):
            await admin_confirm_shop_cancel(update, context, data.split(":", 1)[1])

        elif data.startswith("berry_pay_manual:"):
            order_id = data.split(":", 1)[1]
            user_id = update.effective_user.id
            chat_id = update.effective_chat.id
            if (update.effective_chat.type != "private" or chat_id != user_id
                    or not re.fullmatch(r"(?:ORD[A-Za-z0-9-]{1,45}|(?:BT|TT)[0-9A-F]{24})", order_id)):
                return
            if not _acquire_lock(context, user_id, order_id, "manual_payment"):
                return
            try:
                if await show_payment(update, context, order_id, manual=True):
                    await delete_flow_messages(context, context.bot, chat_id, user_id, ["payment_method"])
                    await safe_delete_message(context.bot, chat_id, q.message.message_id)
            finally:
                _release_lock(context, user_id, order_id, "manual_payment")

        elif data.startswith("pay:"):
            order_id = data.split(":", 1)[1] if ":" in data else ""
            user_id = update.effective_user.id
            chat_id = update.effective_chat.id
            log.info(f"[PAYMENT] callback data={data!r} user_id={user_id} tenant_id={TENANT_ID}")
            # If callback data has no order_id, look up user's active pending order
            if not order_id:
                log.info(f"[PAYMENT] no order_id in callback, looking up active pending for user={user_id}")
                try:
                    rows = await _run_supabase(
                        f"orders.active user={user_id}",
                        lambda: sb_get("orders", f"select=id&user_id=eq.{user_id}&status=eq.pending&limit=1"),
                    )
                    if rows and rows[0].get("id"):
                        order_id = rows[0]["id"]
                        log.info(f"[PAYMENT] found active order_id={order_id} for user={user_id}")
                    else:
                        await delete_flow_messages(context, context.bot, chat_id, user_id, ["error_message"])
                        err_msg = await context.bot.send_message(chat_id, "⚠️ Tiada order aktif dijumpai.", reply_markup=back_shop())
                        track_flow_message(context, err_msg, "error_message")
                        return
                except Exception as exc:
                    log.exception(f"[PAYMENT] active order lookup failed user_id={user_id}")
                    await delete_flow_messages(context, context.bot, chat_id, user_id, ["error_message"])
                    err_msg = await context.bot.send_message(chat_id, "⚠️ Gagal cari order aktif.", reply_markup=back_shop())
                    track_flow_message(context, err_msg, "error_message")
                    return
            # Throttle rapid double taps, but allow reopening the QR later.
            if not _payment_reopen_allowed(context.user_data, order_id):
                log.info("[PAYMENT] rapid duplicate tap ignored order_id=%s", order_id)
                return
            # Show payment page FIRST, then clean up old messages (so failure doesn't lose old content)
            log.info(f"[PAYMENT] calling show_payment order_id={order_id} user_id={user_id}")
            await show_payment(update, context, order_id)
            try:
                await delete_flow_messages(context, context.bot, chat_id, user_id,
                                           ["order_summary", "active_order", "error_message"])
                await safe_delete_message(context.bot, chat_id, q.message.message_id)
            except Exception as exc:
                log.warning(f"[PAYMENT] cleanup after show_payment: {_safe_error(exc)}")

        elif data.startswith("paid:"):
            order_id = data.split(":", 1)[1] if ":" in data else ""
            user_id = update.effective_user.id
            chat_id = update.effective_chat.id
            log.info(f"[PAID] callback data={data!r} user_id={user_id} tenant_id={TENANT_ID}")
            # handle_paid validates & sends receipt instruction FIRST, then cleanup
            await handle_paid(update, context, order_id)
            try:
                await delete_flow_messages(context, context.bot, chat_id, user_id,
                                           ["payment_qr", "error_message"])
                await safe_delete_message(context.bot, chat_id, q.message.message_id)
            except Exception as exc:
                log.warning(f"[PAID] cleanup after handle_paid: {_safe_error(exc)}")

        elif data.startswith("cancel_order:"):
            order_id = data.split(":", 1)[1] if ":" in data else ""
            user_id = update.effective_user.id
            chat_id = update.effective_chat.id
            log.info(f"[CANCEL] callback data={data!r} user_id={user_id} order_id={order_id!r}")
            # Fallback: if no order_id in callback, look up user's active pending order
            if not order_id:
                try:
                    rows = await _run_supabase(
                        f"orders.active_cancel user={user_id}",
                        lambda: sb_get("orders", f"select=id&user_id=eq.{user_id}&status=eq.pending&limit=1"),
                    )
                    if rows and rows[0].get("id"):
                        order_id = rows[0]["id"]
                        log.info(f"[CANCEL] found active order_id={order_id} for user={user_id}")
                except Exception as exc:
                    log.exception(f"[CANCEL] active order lookup failed user_id={user_id}")
            if not order_id:
                await delete_flow_messages(context, context.bot, chat_id, user_id, ["error_message"])
                err_msg = await context.bot.send_message(chat_id, "⚠️ Tiada order aktif untuk dibatalkan.", reply_markup=back_shop())
                track_flow_message(context, err_msg, "error_message")
                return
            # Turnitin uses its private atomic state transition so a cancelled
            # QR checkout never strands an unfinished Turnitin job.
            if str(order_id).startswith("TT"):
                cancelled = await _turnitin_callback(update, context, "turnitin:cancel:" + order_id)
                if cancelled:
                    await delete_flow_messages(context, context.bot, chat_id, user_id,
                                               ["payment_qr", "receipt_instruction"])
                return
            # Cancel Browse Shop order FIRST, then clean up old messages.
            await cancel_order(update, context, order_id)
            try:
                await delete_flow_messages(context, context.bot, chat_id, user_id,
                                           ["order_summary", "active_order", "payment_qr", "payment_method",
                                            "receipt_instruction"])
                await safe_delete_message(context.bot, chat_id, q.message.message_id)
            except Exception as exc:
                log.warning(f"[CANCEL] cleanup after cancel_order: {_safe_error(exc)}")

        elif data.startswith("approve_"):
            await approve_order(update, context, data[len("approve_"):])

        elif data.startswith("reject_"):
            await reject_order(update, context, data[len("reject_"):])

        else:
            log.warning(f"Unknown callback_data: {data!r}")
            try:
                await q.edit_message_text(
                    "⚠️ Butang tidak dikenali. Sila mulakan semula.",
                    reply_markup=back_home(),
                )
            except Exception:
                pass

    except Exception as exc:
        log.error(f"Button handler error [{data}]: {_safe_error(exc)}", exc_info=True)
        try:
            await delete_flow_messages(context, context.bot, update.effective_chat.id, update.effective_user.id, ["error_message"])
            err_msg = await q.message.reply_text(
                "⚠️ Ralat berlaku. Sila cuba lagi atau tekan 💬 Support dalam bot"
            )
            track_flow_message(context, err_msg, "error_message")
        except Exception:
            pass

# ─── Admin: Send Account Details ─────────────────────────────────────────────

pending_send: dict[int, str] = {}        # {admin_user_id: order_id}
pending_addcred: dict[int, dict] = {}   # {admin_user_id: {product_id, product_name}}

async def send_account_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin uses /send ORDER_ID then types account details to forward to buyer."""
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("❌ Not allowed")
        return

    if not context.args:
        await update.message.reply_text("Usage: /send ORDER_ID")
        return

    order_id = context.args[0]
    try:
        rows = await _run_supabase(
            f"orders.send_fetch id={order_id}",
            lambda: sb_get("orders", f"select=user_id,product_name,status&id=eq.{order_id}&limit=1"),
        )
        if not rows:
            await update.message.reply_text(f"⚠️ Order {order_id} tidak dijumpai.")
            return
        order = rows[0]
    except Exception as exc:
        log.warning(f"Supabase /send fetch: {_safe_error(exc)}", exc_info=True)
        await update.message.reply_text(f"⚠️ Ralat ambil order. Cuba lagi.")
        return

    pending_send[ADMIN_ID] = {"order_id": order_id, "user_id": order["user_id"]}
    log.info(f"Admin /send initiated for order {order_id} → user {order['user_id']}")
    await update.message.reply_text(
        f"📦 Order: {order_id}\n"
        f"🛍 Product: {order.get('product_name', '')}\n\n"
        f"Send account details now (email & password):"
    )


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle text messages: reply keyboard numbers, Home button, and admin account delivery."""
    if not update.effective_user:
        return
    user_id = update.effective_user.id
    text    = (update.message.text or "").strip()
    log.info(f"[MESSAGE] received")
    if context.user_data.get("netflix_profile_flow"):
        log.info("[MESSAGE] text=[NETFLIX_PROFILE_INPUT_REDACTED]")
    elif context.user_data.get("canva_edu_email_flow"):
        log.info("[MESSAGE] text=[CANVA_EDU_EMAIL_REDACTED]")
    elif any(context.user_data.get(k) for k in ("ai_image_flow", "ai_video_flow", "ai_quote_flow", "berry_studio_prompt")):
        log.info("[MESSAGE] text=[AI_PROMPT_REDACTED]")
    else:
        log.info(f"[MESSAGE] text={text!r}")
    log.info(f"[MESSAGE] user_id={user_id}")
    log.info(f"[MESSAGE] chat_id={update.effective_chat.id}")

    # PIN input must be handled before numeric product selection and must
    # never be routed to generic AI/Support text handlers or payment callbacks.
    if await _handle_netflix_profile_text(update, context, text):
        return
    if await _handle_canva_edu_email_text(update, context, text):
        return

    from studio_telegram import prompt as pilot_prompt
    if await pilot_prompt(update, context):
        return

    # ── Gated AI Image prompt stage (disabled unless explicitly enabled) ──────
    # Runs BEFORE generic handling; returns False whenever the gate is off so
    # ordinary customer messages are never affected. Protected by try/except.
    try:
        if await _ai_image_prompt_text(update, context):
            return
    except Exception:
        log.warning("[AI_IMAGE] prompt stage handler failed; continuing normal flow")

    # ── Gated AI quotation prompt stage (STEP 3; no wallet, no provider) ─────
    try:
        if await _ai_quote_prompt_text(update, context):
            return
    except Exception:
        log.warning("[AI_QUOTE] prompt stage handler failed; continuing normal flow")

    # ── Reply keyboard: "🏠 Home" button ──────────────────────────────────────
    if text == "🏠 Home":
        context.user_data.pop("ai_video_flow", None)
        await update.message.reply_text(
            f"👋 Hi {update.effective_user.first_name}!\nWelcome to Berry Store.",
            reply_markup=ReplyKeyboardRemove(),
        )
        await update.message.reply_text(
            "Pilih menu di bawah:",
            reply_markup=main_kb(update.effective_user.id),
        )
        return

    if await accept_ai_video_prompt(update, context):
        return

    # ── Reply keyboard: number selects a product ───────────────────────────────
    if text.isdigit():
        _t_num = time.monotonic()
        products = context.user_data.get("shop_products") or []
        if products:
            idx = int(text) - 1
            if 0 <= idx < len(products):
                product_id = products[idx]["id"]
                log.info(f"Keyboard product select: user={user_id} number={text} product_id={product_id}")
                if not await _check_membership_for_update(update, context):
                    await update.message.reply_text(
                        "🔒 To continue, please join our channel first:\n"
                        f"• {REQUIRED_CHANNEL}\n\n"
                        "After joining, send /start again.",
                        reply_markup=InlineKeyboardMarkup([
                            [InlineKeyboardButton("📢 Join Channel", url=REQUIRED_CHANNEL_URL)],
                        ]),
                    )
                    return
                await show_product(update, context, product_id)
                log.info(f"[TIMING] handle_message number_select_ms={int((time.monotonic()-_t_num)*1000)} user_id={user_id} product_id={product_id}")
                return
            else:
                await update.message.reply_text(
                    f"⚠️ Nombor '{text}' tidak wujud. Pilih 1–{len(products)}.",
                )
                return

    # ── Admin: pending_receipt (customer uploading receipt text — not used but kept) ─

    # ── Admin: addcred flow — receive credential lines ─────────────────────────
    if user_id == ADMIN_ID and ADMIN_ID in pending_addcred:
        info = pending_addcred[ADMIN_ID]

        # Step 1: Admin picking a variant
        if info.get("step") == "pick_variant":
            try:
                chosen_id = int(text.strip())
            except ValueError:
                await update.message.reply_text("⚠️ Sila balas dengan nombor ID variant sahaja.")
                return
            variant_rows = info.get("variants") or []
            chosen = next((v for v in variant_rows if v["id"] == chosen_id), None)
            if not chosen:
                await update.message.reply_text("⚠️ ID variant tidak dijumpai. Cuba semula.")
                return
            pending_addcred[ADMIN_ID] = {
                "product_id": info["product_id"],
                "product_name": info["product_name"],
                "variant_id": chosen_id,
                "variant_name": chosen["variant_name"],
                "step": "enter_creds",
            }
            await update.message.reply_text(
                f"✅ Variant: {chosen['variant_name']}\n\n"
                f"Hantar credentials sekarang, satu per baris:\n"
                f"email:password\n\n"
                f"Contoh:\nuser@gmail.com:pass123",
                reply_markup=ReplyKeyboardRemove()
            )
            return

        # Step 2: Admin entering credentials
        pending_addcred.pop(ADMIN_ID)
        product_id   = info["product_id"]
        product_name = info["product_name"]
        variant_id   = info.get("variant_id") or None
        variant_name = info.get("variant_name") or ""

        lines = [l.strip() for l in text.split("\n") if ":" in l.strip()]
        if not lines:
            await update.message.reply_text("⚠️ Format salah. Guna email:password")
            return
        items = []
        for line in lines:
            parts = line.split(":", 1)
            if len(parts) == 2 and parts[0].strip() and parts[1].strip():
                items.append({
                    "product_id": product_id,
                    "variant_id": variant_id,
                    "email":      parts[0].strip(),
                    "password":   parts[1].strip(),
                    "is_used":    False,
                })
        if not items:
            await update.message.reply_text("⚠️ Tiada credentials valid.")
            return
        try:
            def insert_creds(items=items):
                for item in items:
                    sb_admin_post("credentials", item)
            await _run_supabase(f"credentials.insert product={product_id}", insert_creds)
            label = f"{product_name} — {variant_name}" if variant_name else product_name
            await update.message.reply_text(
                f"✅ {len(items)} credentials berjaya ditambah untuk {label}"
            )
        except Exception as exc:
            await update.message.reply_text(f"❌ Gagal simpan: {_safe_error(exc)}")
        return

    # ── Admin: account delivery flow ──────────────────────────────────────────
    if user_id != ADMIN_ID or ADMIN_ID not in pending_send:
        return

    info     = pending_send.pop(ADMIN_ID)
    order_id = info["order_id"]
    buyer_id = info["user_id"]
    details  = update.message.text

    # Fetch product duration from order → product
    duration = "-"
    try:
        def duration_lookup():
            o_rows = sb_get("orders", f"select=product_id&id=eq.{order_id}&limit=1")
            if not o_rows or not o_rows[0].get("product_id"):
                return "-"
            p_rows = sb_get("products", f"select=duration&id=eq.{o_rows[0]['product_id']}&limit=1")
            return p_rows[0].get("duration") or "-" if p_rows else "-"
        duration = await _run_supabase(f"orders.duration id={order_id}", duration_lookup)
    except Exception as exc:
        log.warning(f"Could not fetch duration for order {order_id}: {_safe_error(exc)}")

    try:
        await context.bot.send_message(
            chat_id=buyer_id,
            text=(
                f"🎉 Akaun anda sudah sedia!\n"
                f"Order ID: {order_id}\n\n"
                f"{details}\n\n"
                f"⚠️ Simpan maklumat ini. Jangan kongsi dengan sesiapa.\n"
                f"📌 Tempoh: {duration}\n"
                f"💬 Ada masalah? Tekan 💬 Support dalam bot"
            ),
        )
        await update.message.reply_text(f"✅ Maklumat akaun berjaya dihantar kepada pembeli (Order: {order_id})")
        try:
            await _run_supabase(
                f"orders.mark_sent id={order_id}",
                lambda: sb_patch("orders", f"id=eq.{order_id}", {"credentials_sent": True}),
            )
        except Exception as exc:
            log.warning(f"[UNSENT] mark sent failed: {_safe_error(exc)}")
        log.info(f"Account details sent for order {order_id} → buyer {buyer_id}")
        await _send_post_order_support(context, int(buyer_id))
    except Exception as exc:
        log.warning(f"Send account details error: {_safe_error(exc)}")
        await update.message.reply_text(f"⚠️ Gagal hantar kepada pembeli: {_safe_error(exc)}")


# ─── /stock ───────────────────────────────────────────────────────────────────

async def cmd_stock(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔ Bukan admin.")
        return
    if await _block_if_expired(update, context):
        return

    try:
        products = await _run_supabase(
            "products.stock_list",
            lambda: sb_get("products", "select=id,name,stock&order=id"),
        ) or []
    except Exception as exc:
        log.warning(f"stock fetch error: {_safe_error(exc)}", exc_info=True)
        await update.message.reply_text("⚠️ Gagal muatkan produk. Cuba lagi.")
        return

    # No args → show product list with IDs
    if not context.args:
        if not products:
            await update.message.reply_text("⚠️ Tiada produk dalam database.")
            return
        lines = ["📦 SENARAI PRODUK & STOK", "─────────────────────"]
        for p in products:
            lines.append(f"ID {p['id']}  |  {p['name']}  |  Stok: {p['stock']}")
        lines.append("─────────────────────")
        lines.append("Guna: /stock <id> <kuantiti>")
        lines.append("Contoh: /stock 1 50")
        await update.message.reply_text("\n".join(lines))
        return

    # Validate args: /stock <product_id> <quantity>
    if len(context.args) != 2:
        await update.message.reply_text("⚠️ Format salah.\nGuna: /stock <id> <kuantiti>\nContoh: /stock 1 50")
        return

    try:
        product_id = int(context.args[0])
        new_stock  = int(context.args[1])
    except ValueError:
        await update.message.reply_text("⚠️ ID dan kuantiti mesti nombor.\nContoh: /stock 1 50")
        return

    if new_stock < 0:
        await update.message.reply_text("⚠️ Stok tidak boleh negatif.")
        return

    # Find product name for confirmation message
    product = next((p for p in products if p["id"] == product_id), None)
    if not product:
        await update.message.reply_text(f"⚠️ Produk ID {product_id} tidak dijumpai.\nGuna /stock untuk tengok senarai.")
        return

    try:
        await _run_supabase(
            f"products.stock_update id={product_id}",
            lambda: sb_patch("products", f"id=eq.{product_id}", {"stock": new_stock}),
        )
        refreshed = [{**p, "stock": new_stock} if p["id"] == product_id else p for p in products]
        _cache_products(refreshed)
        _products_cache_data["timestamp"] = 0  # force cache refresh after stock change
    except Exception as exc:
        log.warning(f"stock update error: {_safe_error(exc)}", exc_info=True)
        await update.message.reply_text("⚠️ Gagal update stok. Cuba lagi.")
        return

    log.info(f"Stock updated: product {product_id} → {new_stock} by admin")
    await update.message.reply_text(
        f"✅ Stok berjaya dikemaskini!\n\n"
        f"Produk : {product['name']}\n"
        f"Stok lama: {product['stock']}\n"
        f"Stok baru: {new_stock}"
    )

# ─── /broadcast ───────────────────────────────────────────────────────────────

def broadcast_start_keyboard() -> InlineKeyboardMarkup:
    """Show the main menu from an announcement without jumping to a shop section."""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🚀 START", callback_data="home")],
    ])


async def cmd_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔ Bukan admin.")
        return
    if await _block_if_expired(update, context):
        return

    # Read the original command text so announcement paragraphs stay intact.
    # context.args joins words and silently collapses newlines.
    raw_message = update.effective_message.text or ""
    message = re.sub(
        r"^/broadcast(?:@\w+)?(?=\s|$)", "", raw_message,
        count=1, flags=re.IGNORECASE,
    ).strip()
    if not message:
        await update.message.reply_text(
            "⚠️ Sila masukkan mesej.\n\n"
            "Contoh:\n/broadcast Stok baru dah masuk!\n\n"
            "Tengok pilihan terkini dalam bot.\n\n"
            "Setiap announcement akan ada button 🚀 START untuk buka menu utama."
        )
        return

    try:
        users = await _run_supabase(
            "broadcast.users",
            lambda: sb_get("users", "select=id"),
        ) or []
    except Exception as exc:
        log.warning(f"broadcast fetch users error: {_safe_error(exc)}", exc_info=True)
        await update.message.reply_text("⚠️ Gagal ambil senarai pengguna. Cuba lagi.")
        return

    if not users:
        await update.message.reply_text("⚠️ Tiada pengguna dalam database.")
        return

    sent = failed = 0
    start_button = broadcast_start_keyboard()
    for u in users:
        try:
            await context.bot.send_message(
                chat_id=u["id"], text=message, reply_markup=start_button,
            )
            sent += 1
        except Exception as exc:
            log.warning(f"broadcast failed for user {u['id']}: {_safe_error(exc)}")
            failed += 1

    log.info(f"Broadcast done: {sent} sent, {failed} failed")
    await update.message.reply_text(
        f"📢 Broadcast selesai!\n\n"
        f"✅ Berjaya dihantar : {sent} pengguna\n"
        f"❌ Gagal            : {failed} pengguna"
    )

# ─── /testchannel ─────────────────────────────────────────────────────────────

async def cmd_testchannel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔ Bukan admin.")
        return
    try:
        await context.bot.send_message(
            chat_id=TESTIMONIALS_CHANNEL_ID,
            text="✅ Test message from Berry Store Bot",
        )
        log.info(f"[TESTCHANNEL] Success — message posted to {TESTIMONIALS_CHANNEL_ID}")
        await update.message.reply_text(f"✅ Test message sent to channel {TESTIMONIALS_CHANNEL_ID}")
    except Exception as exc:
        log.error(f"[TESTCHANNEL] Failed — {_safe_error(exc)}")
        await update.message.reply_text(f"❌ Failed to post to channel:\n{_safe_error(exc)}")

# ─── /adminorders ─────────────────────────────────────────────────────────────

async def cmd_canvaemail(update, context):
    if update.effective_user.id != ADMIN_ID or update.effective_chat.id != ADMIN_ID:
        return
    if len(context.args or []) != 1 or not re.fullmatch(r"ORD[0-9]+", context.args[0]):
        await update.message.reply_text("Usage: /canvaemail ORDER_ID")
        return
    oid = context.args[0]
    rows = await _run_supabase("canva_edu.email_lookup", lambda: sb_get(
        "orders", f"select=product_id,variant_id,canva_edu_email,status&id=eq.{oid}&limit=1"))
    order = rows[0] if rows else {}
    if (order.get("status") == "completed" and _needs_canva_edu(order.get("product_id"), order.get("variant_id"))
            and _valid_canva_email(order.get("canva_edu_email"))):
        await update.message.reply_text(order["canva_edu_email"], parse_mode=None)
    else:
        await update.message.reply_text("Tiada email untuk order Canva EDU yang telah diluluskan.")


async def cmd_adminorders(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔ Bukan admin.")
        return
    if await _block_if_expired(update, context):
        return

    try:
        orders = await _run_supabase(
            "admin.orders_pending",
            lambda: sb_get("orders", "select=id,user_id,username,product_name,amount,status&status=in.(pending,waiting_approval)&order=id.desc&limit=10"),
        ) or []
    except Exception as exc:
        log.warning(f"adminorders error: {_safe_error(exc)}", exc_info=True)
        await update.message.reply_text("⚠️ Gagal muatkan orders. Cuba lagi.")
        return

    if not orders:
        await update.message.reply_text("✅ Tiada order yang menunggu tindakan.")
        return

    STATUS_LABEL = {
        "pending":          "⏳ Belum bayar",
        "waiting_approval": "🔍 Tunggu approve",
    }

    lines = ["📋 PENDING ORDERS", "─────────────────────"]
    for o in orders:
        label = STATUS_LABEL.get(o["status"], o["status"])
        lines.append(
            f"{label}\n"
            f"  Order  : {o['id']}\n"
            f"  Produk : {o.get('product_name', '-')}\n"
            f"  Customer: @{o.get('username', '-')}\n"
            f"  RM {o['amount']}\n"
        )

    lines.append("─────────────────────")
    lines.append(f"Total: {len(orders)} order")

    await update.message.reply_text("\n".join(lines))

# ─── /ping ────────────────────────────────────────────────────────────────────

async def cmd_ping(update: Update, context: ContextTypes.DEFAULT_TYPE):
    log.info(f"[PING] received")
    log.info(f"[PING] user_id={update.effective_user.id}")
    log.info(f"[PING] chat_id={update.effective_chat.id}")
    await update.message.reply_text("pong")

# ─── /admin Dashboard ─────────────────────────────────────────────────────────

async def cmd_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔ Bukan admin.")
        return
    if await _block_if_expired(update, context):
        return

    try:
        all_orders_result = await _run_supabase(
            "admin.orders_summary",
            lambda: sb_get("orders", "select=status,amount"),
        )
        products_result = await _run_supabase(
            "admin.products_summary",
            lambda: sb_get("products", "select=name,stock,price"),
        )
        users_result = await _run_supabase(
            "admin.users_summary",
            lambda: sb_get("users", "select=id"),
        )

        all_orders     = all_orders_result or []
        products       = products_result or []
        total_users    = len(users_result or [])

        pending        = [o for o in all_orders if o["status"] == "pending"]
        waiting        = [o for o in all_orders if o["status"] == "waiting_approval"]
        completed      = [o for o in all_orders if o["status"] == "completed"]
        total_revenue  = sum(float(o["amount"]) for o in completed)
        low_stock      = [p for p in products if p.get("stock", 0) <= 3]

    except Exception as exc:
        log.warning(f"Admin dashboard error: {_safe_error(exc)}", exc_info=True)
        await update.message.reply_text(f"⚠️ Gagal muatkan data: {_safe_error(exc)}")
        return

    now = datetime.now(ZoneInfo("Asia/Kuala_Lumpur")).strftime("%d/%m/%Y %H:%M")

    lines = [
        f"🛠 ADMIN DASHBOARD",
        f"📅 {now}",
        f"─────────────────────",
        f"👤 Total Users   : {total_users}",
        f"📦 Total Orders  : {len(all_orders)}",
        f"✅ Completed     : {len(completed)}",
        f"🔍 Pending Resit : {len(waiting)}",
        f"⏳ Pending Pay   : {len(pending)}",
        f"💰 Total Revenue : RM {total_revenue:.2f}",
        f"─────────────────────",
    ]

    if low_stock:
        lines.append("⚠️ LOW STOCK (≤3 unit):")
        for p in low_stock:
            lines.append(f"  • {p['name']} — {p['stock']} unit")
    else:
        lines.append("✅ Semua stok mencukupi")

    await update.message.reply_text("\n".join(lines))

# ─── Global Error Handler ─────────────────────────────────────────────────────

async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE):
    log.exception("[TELEGRAM_ERROR] update=%s error=%s", update, context.error)
    if isinstance(context.error, Conflict):
        log.error("[POLLING_ERROR] Conflict: Another bot instance is using the same token.")
        # PTB run_polling() can return cleanly after getUpdates conflicts.
        # Record the cause so main() retries instead of exiting permanently.
        if getattr(context, "application", None) is not None:
            context.application.bot_data["_berry_polling_conflict"] = True
        return
    if isinstance(context.error, InvalidToken):
        log.error("[POLLING_ERROR] InvalidToken: Telegram token rejected by API.")
        return

# ─── /emojiid: inspect genuine Telegram custom emojis (admin only) ────────────

async def cmd_emojiid(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Return custom_emoji_id from an admin-selected inline Telegram emoji.

    Usage: Send custom emoji as a message to the bot, reply /emojiid.
    No IDs are guessed or persisted; no customer-facing changes occur.
    """
    if (not update.effective_user or update.effective_user.id != ADMIN_ID
            or not update.effective_chat or update.effective_chat.type != "private"):
        return
    msg = update.effective_message
    original = msg.reply_to_message or msg
    entities = tuple(original.entities or ()) + tuple(original.caption_entities or ())
    ids = list(dict.fromkeys(str(e.custom_emoji_id) for e in entities
                             if e.type == "custom_emoji" and e.custom_emoji_id))
    if not ids:
        await msg.reply_text(
            "🖼️ Tak jumpa Custom Emoji ID.\n\n"
            "Cara: hantar logo daripada Telegram Custom Emoji pack "
            "(bukan sticker besar atau gambar), kemudian REPLY mesej itu "
            "dengan /emojiid.\n"
            "Pastikan akaun Telegram kau boleh menggunakan custom emoji.")
        return
    await msg.reply_text(
        "✅ Custom Emoji ID ditemui:\n"
        + "\n".join(ids[:12])
        + "\n\nUntuk CapCut: BERRY_EMOJI_CAPCUT_ID=<ID>\n"
          "Untuk api: BERRY_EMOJI_FIRE_ID=<ID>\n"
          "Untuk tangan: BERRY_EMOJI_WAVE_ID=<ID>\n"
          "Simpan melalui Render Environment selepas disahkan; "
          "BERRY_ANIMATED_EMOJI_ENABLED=true diperlukan."
    )


# ─── /addcred ─────────────────────────────────────────────────────────────────

async def cmd_addcred(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin: /addcred PRODUCT_ID — then send email:password lines."""
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("❌ Not allowed")
        return
    if await _block_if_expired(update, context):
        return
    if not context.args:
        await update.message.reply_text(
            "Usage: /addcred PRODUCT_ID\n"
            "Example: /addcred 3\n\n"
            "Then send credentials one per line:\n"
            "email@example.com:mypassword"
        )
        return
    try:
        product_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("⚠️ Product ID mestilah nombor.")
        return
    try:
        rows = await _run_supabase(
            f"products.addcred id={product_id}",
            lambda: sb_get("products", f"select=id,name&id=eq.{product_id}&limit=1"),
        )
        if not rows:
            await update.message.reply_text(f"⚠️ Produk ID {product_id} tidak dijumpai.")
            return
        product_name = rows[0]["name"]
    except Exception as exc:
        await update.message.reply_text(f"⚠️ Ralat: {_safe_error(exc)}")
        return
    # Fetch variants for this product
    try:
        variant_rows = await _run_supabase(
            f"variants.addcred pid={product_id}",
            lambda: sb_get("product_variants", f"select=id,variant_name&product_id=eq.{product_id}&order=id"),
        ) or []
    except Exception:
        variant_rows = []

    if variant_rows:
        # Store variants in pending and ask admin to pick one
        pending_addcred[ADMIN_ID] = {
            "product_id": product_id,
            "product_name": product_name,
            "variants": variant_rows,
            "step": "pick_variant",
        }
        lines = [f"📦 Produk: {product_name}", "", "Pilih variant:"]
        for v in variant_rows:
            lines.append(f"{v['id']}. {v['variant_name']}")
        lines.append("")
        lines.append("Balas dengan nombor ID variant. Contoh: 1")
        await update.message.reply_text(
            "\n".join(lines),
            reply_markup=ReplyKeyboardRemove()
        )
    else:
        pending_addcred[ADMIN_ID] = {
            "product_id": product_id,
            "product_name": product_name,
            "step": "enter_creds",
        }
        await update.message.reply_text(
            f"📦 Produk: {product_name} (ID: {product_id})\n\n"
            f"Hantar credentials sekarang, satu per baris:\n"
            f"email:password\n\n"
            f"Contoh:\nuser@gmail.com:pass123"
        )


# ─── /credstock ───────────────────────────────────────────────────────────────

async def cmd_credstock(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin: show count of unused credentials per product."""
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("❌ Not allowed")
        return
    if await _block_if_expired(update, context):
        return
    try:
        products = await _run_supabase(
            "products.credstock",
            lambda: sb_get("products", "select=id,name,auto_delivery&order=name"),
        ) or []
    except Exception as exc:
        await update.message.reply_text(f"⚠️ Ralat: {_safe_error(exc)}")
        return
    if not products:
        await update.message.reply_text("Tiada produk dijumpai.")
        return
    lines = ["📦 STOK CREDENTIALS:", "━━━━━━━━━━━━━━━━━━"]
    for p in products:
        try:
            pid = p["id"]
            cred_rows = await _run_supabase(
                f"credentials.count pid={pid}",
                lambda pid=pid: sb_get("credentials", f"select=id&product_id=eq.{pid}&is_used=eq.false"),
            ) or []
            count = len(cred_rows)
        except Exception:
            count = "?"
        auto_tag = " 🤖" if p.get("auto_delivery") else ""
        if isinstance(count, int) and count > 0:
            status = f"{count} ✅"
        elif count == 0:
            status = "0 ⚠️ HABIS"
        else:
            status = f"{count} ❓"
        lines.append(f"• {p['name']}{auto_tag}: {status}")
    lines.append("━━━━━━━━━━━━━━━━━━")
    await update.message.reply_text("\n".join(lines))


# ─── /credcheck ───────────────────────────────────────────────────────────────

async def cmd_credcheck(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin: /credcheck PRODUCT_ID — show unused credentials for a product."""
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("❌ Not allowed")
        return
    if await _block_if_expired(update, context):
        return
    if not context.args:
        await update.message.reply_text(
            "Usage: /credcheck PRODUCT_ID\n"
            "Example: /credcheck 3\n\n"
            "Tunjukkan senarai credentials yang belum digunakan untuk produk tersebut."
        )
        return
    try:
        product_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("⚠️ Product ID mestilah nombor.")
        return
    try:
        prod_rows = await _run_supabase(
            f"products.credcheck id={product_id}",
            lambda: sb_admin_get("products", f"select=id,name,auto_delivery&id=eq.{product_id}&limit=1"),
        )
        if not prod_rows:
            await update.message.reply_text(f"⚠️ Produk ID {product_id} tidak dijumpai.")
            return
        product = prod_rows[0]

        unused_rows = await _run_supabase(
            f"credentials.unused pid={product_id}",
            lambda: sb_admin_get("credentials", f"select=id,email,password&product_id=eq.{product_id}&is_used=eq.false&order=id"),
        ) or []

        used_count_rows = await _run_supabase(
            f"credentials.used_count pid={product_id}",
            lambda: sb_admin_get("credentials", f"select=id&product_id=eq.{product_id}&is_used=eq.true"),
        ) or []

    except Exception as exc:
        await update.message.reply_text(f"⚠️ Ralat: {_safe_error(exc)}")
        return

    unused = len(unused_rows)
    used   = len(used_count_rows)
    total  = unused + used
    auto_tag = " 🤖 Auto Delivery" if product.get("auto_delivery") else ""

    lines = [
        f"🔍 CREDENTIAL CHECK",
        f"━━━━━━━━━━━━━━━━━━",
        f"📦 Produk: {product['name']}{auto_tag}",
        f"📊 Total: {total} | ✅ Belum guna: {unused} | ❌ Dah guna: {used}",
        f"━━━━━━━━━━━━━━━━━━",
    ]

    if unused_rows:
        lines.append("📋 Senarai credentials tersedia:")
        for i, cred in enumerate(unused_rows, 1):
            pw = cred["password"]
            masked_pw = pw[:2] + "*" * max(0, len(pw) - 4) + pw[-2:] if len(pw) > 4 else "****"
            lines.append(f"{i}. {cred['email']} | {masked_pw}")
    else:
        lines.append("⚠️ Tiada credentials tersedia! Tambah dengan /addcred " + str(product_id))

    await update.message.reply_text("\n".join(lines))


async def cmd_unsent(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔ Bukan admin.")
        return
    if await _block_if_expired(update, context):
        return

    try:
        orders = await _run_supabase(
            "orders.unsent",
            lambda: sb_get(
                "orders",
                "select=id,username,product_name,amount,status&status=eq.completed&credentials_sent=eq.false&order=id.desc&limit=20"
            ),
        ) or []
    except Exception as exc:
        await update.message.reply_text(f"⚠️ Ralat: {_safe_error(exc)}")
        return

    if not orders:
        await update.message.reply_text("✅ Tiada order pending.")
        return

    STATUS_EMOJI = {
        "completed": "✅",
        "waiting_approval": "🔍",
    }

    lines = ["📋 SENARAI ORDER TERKINI", "━━━━━━━━━━━━━━━━━━"]
    for o in orders:
        emoji = STATUS_EMOJI.get(o["status"], "❓")
        lines.append(
            f"{emoji} {o['id']}\n"
            f"   👤 @{o.get('username') or 'tiada'}\n"
            f"   📦 {o.get('product_name') or '-'}\n"
            f"   💰 RM {o.get('amount') or '-'}\n"
            f"   📌 {o.get('status') or '-'}\n"
            f"   👉 /send {o['id']}\n"
        )
    lines.append("━━━━━━━━━━━━━━━━━━")
    lines.append(f"Total: {len(orders)} order")

    await update.message.reply_text("\n".join(lines))


async def _auto_cancel_expired_orders(context: ContextTypes.DEFAULT_TYPE):
    """Background job: cancel PENDING orders older than 24 hours.
    Stock is only reduced on admin approval, so no stock adjustment needed here.
    Statuses 'waiting', 'completed', 'rejected', 'cancelled' are never touched.
    """
    log.info("[AUTO-CANCEL] Auto-cancel check started")
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        expired = await _run_supabase(
            "orders.expired_pending",
            lambda: sb_get("orders", f"select=id,product_name&status=eq.pending&created_at=lt.{cutoff}"),
        ) or []
        log.info(f"[AUTO-CANCEL] Found {len(expired)} expired pending orders")
        if not expired:
            log.info("[AUTO-CANCEL] Auto-cancel check completed")
            return
        cancelled_lines = []
        for order in expired:
            oid = order.get("id", "?")
            pname = order.get("product_name", "-")
            try:
                await _run_supabase(
                    f"orders.auto_cancel id={oid}",
                    lambda _oid=oid: sb_patch(
                        "orders",
                        f"id=eq.{_oid}&status=eq.pending",
                        {"status": "cancelled"},
                    ),
                    attempts=2,
                )
                log.info(f"[AUTO-CANCEL] Cancelled order {oid} product={pname}")
                cancelled_lines.append(f"• {oid} — {pname}")
            except Exception as exc:
                log.warning(f"[AUTO-CANCEL] Failed to cancel order {oid}: {_safe_error(exc)}")

        # Admin notification (optional — only sent if at least one order was cancelled)
        if cancelled_lines and ADMIN_ID:
            try:
                summary = "\n".join(cancelled_lines)
                await context.bot.send_message(
                    chat_id=ADMIN_ID,
                    text=(
                        f"🗑️ Auto-Cancel Report\n"
                        f"━━━━━━━━━━━━━━━━━━\n"
                        f"{len(cancelled_lines)} pending order(s) expired (>24h) and were auto-cancelled:\n\n"
                        f"{summary}\n\n"
                        f"ℹ️ Only unpaid pending orders are affected.\n"
                        f"Waiting/completed orders were NOT touched."
                    ),
                )
                log.info(f"[AUTO-CANCEL] Admin notified — {len(cancelled_lines)} order(s) cancelled")
            except Exception as exc:
                log.warning(f"[AUTO-CANCEL] Admin notify failed: {_safe_error(exc)}")

    except Exception as exc:
        log.warning(f"[AUTO-CANCEL] Check failed: {_safe_error(exc)}", exc_info=True)
    log.info("[AUTO-CANCEL] Auto-cancel check completed")


def _to_float_amount(value: object) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


async def _fetch_completed_orders_for_period(start_utc: datetime, end_utc: datetime) -> list:
    """Fetch paid orders by their real created_at column, with complete pagination.

    The production orders table has no completed_at or order_date columns.
    Both timestamps are UTC boundaries; end_utc is exclusive.
    """
    start_iso = start_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    end_iso = end_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    page_size = 1000
    orders = []
    while True:
        offset = len(orders)
        page = await _run_supabase(
            f"orders.daily_report.offset_{offset}",
            lambda _offset=offset: sb_get(
                "orders",
                (
                    "select=id,product_name,amount,created_at"
                    "&status=in.(completed,approved)"
                    f"&created_at=gte.{start_iso}"
                    f"&created_at=lt.{end_iso}"
                    "&order=created_at.asc,id.asc"
                    f"&limit={page_size}&offset={_offset}"
                ),
            ),
        )
        if not isinstance(page, list):
            raise ValueError("Unexpected sales report response")
        orders.extend(page)
        if len(page) < page_size:
            return orders


def _build_sales_report_text(report_date: datetime, orders: list) -> str:
    total_sales = 0.0
    by_product: dict[str, dict[str, float | int]] = {}

    for order in orders:
        product_name = (order or {}).get("product_name") or "Unknown"
        amount = _to_float_amount((order or {}).get("amount"))
        total_sales += amount

        row = by_product.setdefault(product_name, {"amount": 0.0, "orders": 0})
        row["amount"] = float(row["amount"]) + amount
        row["orders"] = int(row["orders"]) + 1

    top_products = sorted(
        by_product.items(),
        key=lambda item: (-float(item[1]["amount"]), -int(item[1]["orders"]), item[0].lower()),
    )[:3]

    lines = [
        "📊 Daily Sales Report",
        f"Date: {report_date.strftime('%d/%m/%Y')}",
        "━━━━━━━━━━━━━━━━━━",
        f"Total Orders Completed: {len(orders)}",
        f"Total Sales: RM {total_sales:.2f}",
        "",
        "Top Products:",
    ]

    if top_products:
        for idx, (name, stats) in enumerate(top_products, 1):
            lines.append(
                f"{idx}. {name} — RM {float(stats['amount']):.2f} / {int(stats['orders'])} orders"
            )
    else:
        lines.append("No completed orders.")

    lines.extend(
        [
            "",
            "━━━━━━━━━━━━━━━━━━",
            "This report is sent to admin only.",
        ]
    )
    return "\n".join(lines)


async def _send_daily_sales_report(context: ContextTypes.DEFAULT_TYPE, *, use_today: bool = False):
    if not ADMIN_ID:
        log.warning("[SALES REPORT] ADMIN_ID missing. Skipping report.")
        return

    tz = ZoneInfo("Asia/Kuala_Lumpur")
    now_local = datetime.now(tz)
    target_day = now_local.date() if use_today else (now_local - timedelta(days=1)).date()
    start_local = datetime.combine(target_day, dt_time(0, 0, 0), tzinfo=tz)
    end_local = start_local + timedelta(days=1)
    start_utc = start_local.astimezone(timezone.utc)
    end_utc = end_local.astimezone(timezone.utc)

    try:
        orders = await _fetch_completed_orders_for_period(start_utc, end_utc)
    except Exception as exc:
        log.error("[SALES REPORT] Could not read completed orders: %s", _safe_error(exc))
        try:
            await context.bot.send_message(
                chat_id=ADMIN_ID,
                text=f"⚠️ Daily Sales Report ({target_day.strftime('%d/%m/%Y')}) tak dapat dijana kerana sambungan data bermasalah. Cuba /salesreport semula nanti.",
            )
        except Exception as notify_exc:
            log.warning("[SALES REPORT] Could not notify admin: %s", _safe_error(notify_exc))
        return
    text = _build_sales_report_text(start_local, orders)

    try:
        await context.bot.send_message(chat_id=ADMIN_ID, text=text)
        log.info("[SALES REPORT] Report sent to admin")
    except Exception as exc:
        log.warning(f"[SALES REPORT] Failed to send report: {_safe_error(exc)}")


async def cmd_salesreport(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔ Bukan admin.")
        return
    if await _block_if_expired(update, context):
        return

    args = getattr(context, "args", None) or []
    if args and args[0].lower() not in ("today", "yesterday"):
        await update.message.reply_text("Guna /salesreport untuk semalam atau /salesreport today untuk hari ini.")
        return
    await _send_daily_sales_report(context, use_today=bool(args and args[0].lower() == "today"))


async def cmd_clearpending(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin: /clearpending USER_ID — cancel all pending orders for a user."""
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔ Bukan admin.")
        return
    if not TENANT_ID:
        await update.message.reply_text("❌ TENANT_ID not configured.")
        return
    if not context.args:
        await update.message.reply_text("Usage: /clearpending USER_ID")
        return
    try:
        target_user_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ USER_ID must be a number.")
        return
    try:
        rows = await asyncio.to_thread(
            lambda: sb_admin_get(
                "orders",
                f"select=id,status&user_id=eq.{target_user_id}&status=eq.pending&tenant_id=eq.{TENANT_ID}",
            )
        )
        if not rows:
            await update.message.reply_text(f"✅ No pending orders found for user {target_user_id}.")
            return
        pending_ids = [r["id"] for r in rows if r.get("id")]
        count = len(pending_ids)
        await asyncio.to_thread(
            lambda: sb_admin_patch(
                "orders",
                f"user_id=eq.{target_user_id}&status=eq.pending&tenant_id=eq.{TENANT_ID}",
                {"status": "cancelled"},
            )
        )
        await update.message.reply_text(
            f"✅ Cancelled {count} pending order(s) for user {target_user_id}.\n"
            f"Order IDs: {', '.join(pending_ids[:5])}{'...' if count > 5 else ''}"
        )
    except Exception as exc:
        log.exception(f"[CLEARPENDING] failed user_id={target_user_id}")
        await update.message.reply_text(f"❌ Error: {_safe_error(exc)}")


# ─── Tenant Admin Commands ───────────────────────────────────────────────────

async def cmd_checkrent(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin: /checkrent — show tenant rental status."""
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔ Bukan admin.")
        return
    if not TENANT_ID:
        await update.message.reply_text("❌ TENANT_ID not configured.")
        return
    try:
        rows = await asyncio.to_thread(
            lambda: sb_admin_get("tenants", f"select=*&id=eq.{TENANT_ID}&limit=1")
        )
        if not rows:
            await update.message.reply_text(f"❌ Tenant '{TENANT_ID}' not found in DB.")
            return
        t = rows[0]
        name = t.get("name") or t.get("id", "?")
        bot_username = t.get("bot_username", "?")
        status = t.get("status", "?")
        rent_start = t.get("rent_start", "N/A")
        if rent_start and rent_start != "N/A":
            rent_start = str(rent_start)[:10]
        rent_end = t.get("rent_end", "N/A")
        days_left = "N/A"
        if rent_end and rent_end != "N/A":
            try:
                end = datetime.fromisoformat(str(rent_end).replace("Z", "+00:00"))
                now = datetime.now(timezone.utc)
                diff = (end - now).days
                days_left = str(max(0, diff))
            except Exception:
                days_left = "?"
        active_icon = "Active" if is_tenant_active() else "Expired"
        dashboard_enabled = "Yes" if t.get("dashboard_secret") else "No"
        msg = (
            f"📋 Tenant Rental Info\n\n"
            f"Name: {name}\n"
            f"Bot: @{bot_username}\n"
            f"ID: {TENANT_ID}\n"
            f"Status: {status} ({active_icon})\n"
            f"Rent Start: {rent_start}\n"
            f"Rent End: {str(rent_end)[:10] if rent_end != 'N/A' else rent_end}\n"
            f"Days Left: {days_left}\n"
            f"Dashboard: {dashboard_enabled}"
        )
        await update.message.reply_text(msg)
    except Exception as exc:
        await update.message.reply_text(f"⚠️ Error: {_safe_error(exc)}")


async def cmd_setqr(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin: /setqr — set tenant payment QR code (reply to a photo)."""
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔ Bukan admin.")
        return
    if not TENANT_ID:
        await update.message.reply_text("❌ TENANT_ID not configured.")
        return
    if not update.message.reply_to_message or not update.message.reply_to_message.photo:
        await update.message.reply_text("Reply to a photo with /setqr to set it as the payment QR.")
        return
    photo = update.message.reply_to_message.photo[-1]
    file_id = photo.file_id
    try:
        rows = sb_admin_upsert("bot_settings", {"key": "payment_qr_file_id", "value": file_id, "tenant_id": TENANT_ID})
        await _load_bot_settings()
        await update.message.reply_text(f"✅ Payment QR updated.")
    except Exception as exc:
        await update.message.reply_text(f"⚠️ Error: {_safe_error(exc)}")


async def cmd_setbanner(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin: /setbanner — set tenant shop banner (reply to a photo)."""
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔ Bukan admin.")
        return
    if not TENANT_ID:
        await update.message.reply_text("❌ TENANT_ID not configured.")
        return
    if not update.message.reply_to_message or not update.message.reply_to_message.photo:
        await update.message.reply_text("Reply to a photo with /setbanner to set it as the shop banner.")
        return
    photo = update.message.reply_to_message.photo[-1]
    file_id = photo.file_id
    try:
        rows = sb_admin_upsert("bot_settings", {"key": "banner_file_id", "value": file_id, "tenant_id": TENANT_ID})
        await _load_bot_settings()
        await update.message.reply_text(f"✅ Shop banner updated.")
    except Exception as exc:
        await update.message.reply_text(f"⚠️ Error: {_safe_error(exc)}")


async def cmd_reloadsettings(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin: /reloadsettings — reload bot settings from Supabase."""
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔ Bukan admin.")
        return
    await _load_bot_settings()
    await update.message.reply_text("✅ Settings reloaded.")


async def cmd_setup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin: /setup — guide to configure a new tenant bot."""
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔ Bukan admin.")
        return
    msg = (
        "🔧 **Tenant Setup Guide**\n\n"
        "1. Ensure TENANT_ID is set in environment\n"
        "2. Add your tenant record to Supabase `tenants` table\n"
        "3. Use /setqr (reply to a photo) to set payment QR\n"
        "4. Use /setbanner (reply to a photo) to set shop banner\n"
        "5. Add products via dashboard or manually\n"
        "6. Use /checkrent to verify tenant status\n"
        "7. Use /checksetup to verify everything is ready\n\n"
        "Your bot serves tenant: `" + (TENANT_ID or "❌ NOT SET") + "`"
    )
    await update.message.reply_text(msg, parse_mode="Markdown")


# ─── Heartbeat for Central Dashboard ──────────────────────────────────────────

async def _heartbeat(context: ContextTypes.DEFAULT_TYPE = None):
    """Update tenants.last_heartbeat_at and bot_status for this tenant."""
    if not TENANT_ID:
        return
    try:
        now_utc = datetime.now(timezone.utc).isoformat()
        await asyncio.to_thread(
            lambda: sb_admin_patch("tenants", f"id=eq.{TENANT_ID}", {
                "last_heartbeat_at": now_utc,
                "bot_status": "online",
            })
        )
        log.info("Tenant heartbeat updated")
    except Exception as exc:
        log.warning(f"Tenant heartbeat failed: {_safe_error(exc)}")


async def _heartbeat_startup():
    """Run heartbeat once at startup."""
    await _heartbeat()


async def cmd_checksetup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin: /checksetup — verify tenant setup completeness."""
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔ Bukan admin.")
        return
    lines = [f"Tenant Setup Status — ID: {TENANT_ID or '❌ NOT SET'}"]
    lines.append("─" * 35)

    # Tenant config
    lines.append(f"{'✅' if TENANT_ID else '❌'} TENANT_ID: {TENANT_ID or 'MISSING'}")

    # Rental status
    rental_active = False
    if TENANT_ID:
        try:
            rows = await asyncio.to_thread(
                lambda: sb_admin_get("tenants", f"select=id,status&id=eq.{TENANT_ID}&limit=1")
            )
            in_db = bool(rows)
            active = rows and rows[0].get("status") in ("active", "trial")
            rental_active = active
            lines.append(f"{'✅' if in_db else '❌'} Tenant in database")
            lines.append(f"{'✅' if active else '❌'} Rental active")
        except Exception:
            lines.append("❌ Tenant in database — lookup failed")
            lines.append("❌ Rental active — lookup failed")

    # Count queries scoped by tenant
    try:
        products = await asyncio.to_thread(lambda: sb_get("products", "select=id"))
        p_count = len(products)
        lines.append(f"{'✅' if p_count > 0 else '⚠️'} Products: {p_count}")
    except Exception:
        p_count = 0
        lines.append("❌ Products — query failed")

    try:
        variants = await asyncio.to_thread(lambda: sb_get("product_variants", "select=id"))
        v_count = len(variants)
        lines.append(f"{'✅' if v_count > 0 else 'ℹ️'} Variants: {v_count}")
    except Exception:
        v_count = 0
        lines.append("❌ Variants — query failed")

    try:
        settings_rows = await asyncio.to_thread(lambda: sb_get("bot_settings", "select=key"))
        s_count = len(settings_rows)
        lines.append(f"{'✅' if s_count > 0 else 'ℹ️'} Bot settings: {s_count}")
    except Exception:
        s_count = 0
        lines.append("❌ Bot settings — query failed")

    # Payment QR and banner
    if TENANT_ID:
        qr_file_id = await _setting("payment_qr_file_id", "")
        qr_url = await _setting("payment_qr_url", "")
        banner_url = await _setting("banner_url", "")
        banner_file_id = await _setting("banner_file_id", "")
        lines.append(f"Payment QR URL present: {'true' if qr_url else 'false'}")
        lines.append(f"Payment QR File present: {'true' if qr_file_id else 'false'}")
        lines.append(f"Banner URL present: {'true' if banner_url else 'false'}")
        lines.append(f"Banner File present: {'true' if banner_file_id else 'false'}")

    # Feature flags
    enable_fj = (await _setting("enable_force_join", "false")).lower() == "true"
    notify_fj_err = (await _setting("notify_admin_force_join_errors", "false")).lower() == "true"
    send_approved_msg = (await _setting("send_payment_approved_message", "true")).lower() == "true"
    lines.append(f"REQUIRED_CHANNEL: {REQUIRED_CHANNEL or '(not set)'}")
    lines.append(f"enable_force_join: {enable_fj}")
    lines.append(f"notify_admin_force_join_errors: {notify_fj_err}")
    lines.append(f"send_payment_approved_message: {send_approved_msg}")
    lines.append(f"points_message_system: disabled")

    # Overall readiness
    shop_ready = p_count > 0
    qr_ok = bool(qr_file_id) or bool(qr_url) if TENANT_ID else False
    lines.append("─" * 35)
    lines.append(f"{'✅ Shop ready' if shop_ready else '❌ Shop NOT ready — add products first'}")
    lines.append("")
    if not shop_ready:
        lines.append("Use /setup for guidance on getting started.")
    elif not qr_ok:
        lines.append("⚠️ Payment QR not configured — customers will see a warning.")
    await update.message.reply_text("\n".join(lines))


async def cmd_shopdebug(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin: /shopdebug — show product/variant status breakdown."""
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔ Bukan admin.")
        return
    try:
        all_products = await asyncio.to_thread(
            lambda: sb_get("products", "select=id,name,stock,is_active,status&order=id")
        ) or []
        all_variants = await asyncio.to_thread(
            lambda: sb_get("product_variants", "select=id,product_id,variant_name,stock,price&stock=gt.0")
        ) or []
        shown_products = [
            p for p in all_products
            if p.get("is_active") is not False
            and str(p.get("status", "active")).lower() not in ("inactive", "deleted")
        ]
        active_count = sum(1 for p in all_products
                           if p.get("is_active") is True
                           and str(p.get("status", "")).lower() == "active")
        inactive_count = sum(1 for p in all_products
                             if p.get("is_active") is False
                             and str(p.get("status", "")).lower() == "inactive")
        deleted_count = sum(1 for p in all_products
                            if str(p.get("status", "")).lower() == "deleted")
        other_count = len(all_products) - active_count - inactive_count - deleted_count
        shown_product_ids = {p["id"] for p in shown_products}
        shown_variants = [v for v in all_variants if v.get("product_id") in shown_product_ids]
        lines = [
            f"Shop Debug — ID: {TENANT_ID}",
            "─" * 35,
            f"All products: {len(all_products)}",
            f"Active shown: {len(shown_products)}",
            f"Inactive hidden: {inactive_count}",
            f"Deleted hidden: {deleted_count}",
            f"Other/unknown: {other_count}",
            "Variants with stock>0:",
            f"  All variants: {len(all_variants)}",
            f"  Shown variants: {len(shown_variants)}",
            "─" * 35,
            "Latest 5 shown products:",
        ]
        for p in shown_products[-5:]:
            lines.append(f"  • {p.get('id')} {p.get('name','?')} "
                         f"is_active={p.get('is_active')} status={p.get('status','—')}")
        # ── Credential counts by product + variant ─────────────────────────
        try:
            all_creds = await asyncio.to_thread(
                lambda: sb_get("credentials", "select=id,product_id,variant_id,is_used")
            ) or []
            if all_creds:
                lines.append("─" * 35)
                lines.append("Credentials by product+variant:")
                cred_groups: dict[str, dict] = {}
                for c in all_creds:
                    pid = c.get("product_id")
                    vid = c.get("variant_id") or "null"
                    key = f"p{pid}_v{vid}"
                    if key not in cred_groups:
                        cred_groups[key] = {"product_id": pid, "variant_id": vid, "total": 0, "unused": 0}
                    cred_groups[key]["total"] += 1
                    if not c.get("is_used"):
                        cred_groups[key]["unused"] += 1
                for key in sorted(cred_groups.keys()):
                    g = cred_groups[key]
                    delivered = g["total"] - g["unused"]
                    lines.append(f"  Product {g['product_id']} | Variant {g['variant_id']}: "
                                 f"{g['total']} total ({g['unused']} unused, {delivered} delivered)")
        except Exception:
            pass
        await update.message.reply_text("\n".join(lines))
    except Exception as exc:
        await update.message.reply_text(f"⚠️ Error: {_safe_error(exc)}")


# ─── Master Admin Tenant Management Commands ─────────────────────────────────

DEFAULT_TENANT_SETTINGS = {
    "welcome_message": "",
    "support_username": "",
    "shop_title": "LIST PRODUCT",
    "shop_footer": "Taip nombor atau tekan butang di bawah",
    "out_of_stock_msg": "Stok habis",
    "product_delivery_note": "Produk digital akan dihantar selepas pembayaran",
    "payment_title": "PAYMENT DETAILS",
    "payment_instruction": "Scan QR below to pay",
    "payment_button_instruction": "Saya sudah bayar",
    "order_summary_title": "ORDER SUMMARY",
    "order_proceed_msg": "Sila buat pembayaran",
    "delivery_msg": "Produk sedang dihantar",
    "auto_delivery_msg": "Produk akan dihantar secara automatik",
    "testimonial_template": "",
    "payment_qr_file_id": "",
    "banner_file_id": "",
}


def _is_master_admin(user_id: int) -> bool:
    return MASTER_ADMIN_ID > 0 and user_id == MASTER_ADMIN_ID


async def cmd_newtenant(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Master admin: /newtenant Name | bot_username | owner_id | owner_username | monthly_price | months"""
    if not _is_master_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Only the bot platform owner can use this command.")
        return
    args = " ".join(context.args).strip()
    parts = [p.strip() for p in args.split("|")]
    if len(parts) < 6:
        await update.message.reply_text(
            "Usage:\n/newtenant Store Name | bot_username | owner_telegram_id | owner_username | monthly_price | months\n\n"
            "Example:\n/newtenant Afiq Store | afiqshop_bot | 123456789 | afiq | 30 | 1"
        )
        return
    name, bot_username, owner_id_str, owner_username, price_str, months_str = parts[:6]
    try:
        owner_id = int(owner_id_str)
        monthly_price = float(price_str)
        months = int(months_str)
    except ValueError:
        await update.message.reply_text("❌ owner_telegram_id, monthly_price, and months must be numeric.")
        return
    if months < 1:
        await update.message.reply_text("❌ months must be at least 1.")
        return
    now_utc = datetime.now(timezone.utc)
    rent_start = now_utc.isoformat()
    rent_end = (now_utc + timedelta(days=30 * months)).isoformat()
    try:
        rows = sb_admin_post("tenants", {
            "name": name,
            "bot_username": bot_username,
            "owner_telegram_id": str(owner_id),
            "owner_username": owner_username,
            "status": "active",
            "plan_name": "monthly",
            "monthly_price": monthly_price,
            "rent_start": rent_start,
            "rent_end": rent_end,
            "notes": "Created from /newtenant",
        })
        if not rows:
            await update.message.reply_text("❌ Failed to create tenant — no row returned.")
            return
        tenant = rows[0]
        tenant_id = tenant.get("id") or tenant.get("tenant_id")
        if not tenant_id:
            await update.message.reply_text("❌ Tenant created but could not read ID.")
            return
        # Insert default bot_settings for this tenant
        for key, value in DEFAULT_TENANT_SETTINGS.items():
            sb_admin_post("bot_settings", {
                "key": key,
                "value": value,
                "tenant_id": tenant_id,
            })
        msg = (
            f"✅ **Tenant Created Successfully**\n\n"
            f"Name: {name}\n"
            f"Bot Username: @{bot_username}\n"
            f"Owner ID: {owner_id}\n"
            f"Rent Start: {rent_start}\n"
            f"Rent End: {rent_end}\n"
            f"TENANT_ID: `{tenant_id}`\n\n"
            f"**Render env template:**\n"
            f"```\n"
            f"BOT_TOKEN=\n"
            f"ADMIN_ID={owner_id}\n"
            f"TENANT_ID={tenant_id}\n"
            f"REQUIRED_CHANNEL=\n"
            f"REQUIRED_CHANNEL_URL=\n"
            f"SUPABASE_URL={SUPABASE_URL}\n"
            f"SUPABASE_KEY={SUPABASE_KEY}\n"
            f"SUPABASE_SERVICE_KEY={SUPABASE_SERVICE_KEY}\n"
            f"DASHBOARD_ADMIN_SECRET=\n"
            f"```"
        )
        await update.message.reply_text(msg, parse_mode="Markdown")
    except Exception as exc:
        await update.message.reply_text(f"❌ Error creating tenant: {_safe_error(exc)}")


async def cmd_tenantlist(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Master admin: /tenantlist — show recent tenants."""
    if not _is_master_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Only the bot platform owner can use this command.")
        return
    try:
        rows = sb_admin_get("tenants", "select=id,name,bot_username,status,rent_end,owner_telegram_id&order=created_at.desc&limit=20")
        if not rows:
            await update.message.reply_text("No tenants found.")
            return
        lines = ["📋 **Recent Tenants**\n"]
        for t in rows:
            tid = t.get("id", "?")
            name = t.get("name", "?")
            bot = t.get("bot_username", "?")
            status = t.get("status", "?")
            rent_end = (t.get("rent_end") or "?")[:10]
            lines.append(f"`{tid}` | {name} | @{bot} | {status} | ends {rent_end}")
        await update.message.reply_text("\n".join(lines), parse_mode="Markdown")
    except Exception as exc:
        await update.message.reply_text(f"❌ Error: {_safe_error(exc)}")


async def cmd_tenantinfo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Master admin: /tenantinfo TENANT_ID — show tenant details."""
    if not _is_master_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Only the bot platform owner can use this command.")
        return
    if not context.args:
        await update.message.reply_text("Usage: /tenantinfo TENANT_ID")
        return
    tenant_id = context.args[0].strip()
    try:
        rows = sb_admin_get("tenants", f"select=*&id=eq.{tenant_id}&limit=1")
        if not rows:
            await update.message.reply_text(f"❌ Tenant `{tenant_id}` not found.")
            return
        t = rows[0]
        settings_rows = sb_admin_get("bot_settings", f"select=key,value&tenant_id=eq.{tenant_id}")
        settings_map = {s["key"]: s["value"] for s in (settings_rows or [])}
        qr_set = bool(settings_map.get("payment_qr_file_id"))
        banner_set = bool(settings_map.get("banner_file_id"))
        product_count = len(sb_admin_get("products", f"select=id&tenant_id=eq.{tenant_id}") or [])
        user_count = len(sb_admin_get("users", f"select=id&tenant_id=eq.{tenant_id}") or [])
        order_count = len(sb_admin_get("orders", f"select=id&tenant_id=eq.{tenant_id}") or [])
        msg = (
            f"📋 **Tenant Info: `{tenant_id}`**\n\n"
            f"Name: {t.get('name', '?')}\n"
            f"Bot: @{t.get('bot_username', '?')}\n"
            f"Owner ID: {t.get('owner_telegram_id', '?')}\n"
            f"Owner: {t.get('owner_username', '?')}\n"
            f"Status: {t.get('status', '?')}\n"
            f"Plan: {t.get('plan_name', '?')}\n"
            f"Price: {t.get('monthly_price', '?')}\n"
            f"Rent Start: {t.get('rent_start', '?')[:10]}\n"
            f"Rent End: {t.get('rent_end', '?')[:10]}\n\n"
            f"**Setup Status:**\n"
            f"QR set: {'✅' if qr_set else '❌'}\n"
            f"Banner set: {'✅' if banner_set else '❌'}\n"
            f"Products: {product_count}\n"
            f"Users: {user_count}\n"
            f"Orders: {order_count}"
        )
        await update.message.reply_text(msg, parse_mode="Markdown")
    except Exception as exc:
        await update.message.reply_text(f"❌ Error: {_safe_error(exc)}")


async def cmd_extendtenant(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Master admin: /extendtenant TENANT_ID months — extend rent."""
    if not _is_master_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Only the bot platform owner can use this command.")
        return
    if len(context.args) < 2:
        await update.message.reply_text("Usage: /extendtenant TENANT_ID months")
        return
    tenant_id = context.args[0].strip()
    try:
        months = int(context.args[1])
    except ValueError:
        await update.message.reply_text("❌ months must be a number.")
        return
    if months < 1:
        await update.message.reply_text("❌ months must be at least 1.")
        return
    try:
        rows = sb_admin_get("tenants", f"select=id,rent_end,name&id=eq.{tenant_id}&limit=1")
        if not rows:
            await update.message.reply_text(f"❌ Tenant `{tenant_id}` not found.")
            return
        t = rows[0]
        current_end = t.get("rent_end")
        if current_end:
            try:
                base = datetime.fromisoformat(current_end.replace("Z", "+00:00"))
            except ValueError:
                base = datetime.now(timezone.utc)
        else:
            base = datetime.now(timezone.utc)
        new_end = (base + timedelta(days=30 * months)).isoformat()
        sb_admin_patch("tenants", f"id=eq.{tenant_id}", {"rent_end": new_end, "status": "active"})
        await update.message.reply_text(
            f"✅ **Tenant Extended**\n\n"
            f"Tenant: {t.get('name', tenant_id)}\n"
            f"Months added: {months}\n"
            f"New rent end: {new_end[:10]}",
            parse_mode="Markdown"
        )
    except Exception as exc:
        await update.message.reply_text(f"❌ Error: {_safe_error(exc)}")


async def cmd_suspendtenant(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Master admin: /suspendtenant TENANT_ID — suspend a tenant."""
    if not _is_master_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Only the bot platform owner can use this command.")
        return
    if not context.args:
        await update.message.reply_text("Usage: /suspendtenant TENANT_ID")
        return
    tenant_id = context.args[0].strip()
    try:
        rows = sb_admin_get("tenants", f"select=id,name&id=eq.{tenant_id}&limit=1")
        if not rows:
            await update.message.reply_text(f"❌ Tenant `{tenant_id}` not found.")
            return
        sb_admin_patch("tenants", f"id=eq.{tenant_id}", {"status": "suspended"})
        await update.message.reply_text(f"✅ Tenant `{rows[0].get('name', tenant_id)}` suspended.")
    except Exception as exc:
        await update.message.reply_text(f"❌ Error: {_safe_error(exc)}")


async def cmd_activatetenant(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Master admin: /activatetenant TENANT_ID — activate a tenant."""
    if not _is_master_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Only the bot platform owner can use this command.")
        return
    if not context.args:
        await update.message.reply_text("Usage: /activatetenant TENANT_ID")
        return
    tenant_id = context.args[0].strip()
    try:
        rows = sb_admin_get("tenants", f"select=id,name&id=eq.{tenant_id}&limit=1")
        if not rows:
            await update.message.reply_text(f"❌ Tenant `{tenant_id}` not found.")
            return
        sb_admin_patch("tenants", f"id=eq.{tenant_id}", {"status": "active"})
        await update.message.reply_text(f"✅ Tenant `{rows[0].get('name', tenant_id)}` activated.")
    except Exception as exc:
        await update.message.reply_text(f"❌ Error: {_safe_error(exc)}")


def _video_flow(context) -> object | None:
    """Controlled video flow from bot_data, or None when disabled.

    The flow is installed ONLY by an explicit, reviewed build_app
    configuration gated behind BERRY_VIDEO_STUDIO_ENABLED=true and a
    controlled test user id; normal production startup installs nothing.
    Never constructs a worker, store, provider or delivery by itself.
    """
    if _get_env("BERRY_VIDEO_STUDIO_ENABLED") != "true":
        return None
    return context.application.bot_data.get("berry_video_flow")


def _install_video_flow(app):
    """Install the reviewed, disabled-by-default video consent controller.

    Requires ALL of: explicit env flag, controlled test user id, tenant id
    and service key. Installs the flow with enabled=True ONLY for that one
    test identity; worker.allow_external stays False so no provider call or
    wallet effect can occur from installation alone. Returns the flow or None.
    """
    if _get_env("BERRY_VIDEO_STUDIO_ENABLED") != "true":
        return None
    raw = _get_env("BERRY_VIDEO_STUDIO_TEST_USER_ID")
    if not raw.isdigit() or int(raw) <= 0:
        log.warning("[AI_VIDEO] flag set but test user id missing; not installed")
        return None
    try:
        from telegram_video_flow import TelegramVideoFlow
        # Offer builder must be reviewed server configuration; without one
        # configured the flow cannot produce a priced quote — install inert.
        offer_builder = None
        if not callable(offer_builder):
            log.info("[AI_VIDEO] no reviewed offer builder configured; "
                     "installing inert controller (no quotes, no generation)")
        worker = _SimpleNamespace(store=_SimpleNamespace(
            tenant_id=TENANT_ID or ""), allow_external=False, budget_id=None,
            verified_costs={}, verified_until=None, submit=None, poll=None,
            deliver=None)
        on_delivered = None
        if _channel_announcements_enabled():
            def on_delivered(job_id):
                # Inert until the production video worker is genuinely enabled
                # and a durable 'delivered' job exists. Never announce previews.
                from berry_channel_announcements import (
                    AnnouncementLedger, announce_video_delivered_sync)
                ledger = AnnouncementLedger(
                    SUPABASE_URL, SUPABASE_SERVICE_KEY, TENANT_ID)
                try:
                    announce_video_delivered_sync(
                        ledger, token=BOT_TOKEN, job_id=job_id,
                        channel_ids=(TESTIMONIALS_CHANNEL_ID,
                                     TESTIMONIALS_CHANNEL_ID_2))
                finally:
                    ledger.close()
        flow = TelegramVideoFlow(worker, offer_builder,
                                  test_user_id=int(raw), enabled=True,
                                  on_delivered=on_delivered)
        app.bot_data["berry_video_flow"] = flow
        log.info("[AI_VIDEO] controlled video flow installed (gated; "
                 "no external actions enabled)")
        return flow
    except Exception as exc:
        log.warning("[AI_VIDEO] flow installation failed: %s", type(exc).__name__)
        return None


class _SimpleNamespace:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def _quote_flow(context) -> object | None:
    """STEP 3 quotation flow, gated behind BERRY_QUOTE_FLOW_ENABLED=true.

    FX is retrieved AUTOMATICALLY per quotation (frankfurter reference rate,
    cache+TTL+fail-closed). A manual override remains available via env for
    owner-verified deployments; auto mode is the default. The flow object is
    cached, but it holds only the PROVIDER — every quotation re-fetches a
    fresh FX snapshot, and created quotations freeze their own snapshot."""
    if _get_env("BERRY_QUOTE_FLOW_ENABLED") != "true":
        return None
    flow = context.application.bot_data.get("berry_quote_flow")
    if flow is not None:
        return flow
    import time as _time
    from decimal import Decimal as _D
    from ai_pricing_engine import FXRate as _FXRate, OperationalCosts as _OperationalCosts
    from ai_quotation_service import QuotationService
    from telegram_quote_flow import TelegramQuoteFlow
    from fal_pricing import VerifiedFalPricing

    ops_fee = _get_env("BERRY_AI_PAYMENT_FEE_FRACTION")
    ops_fixed = _get_env("BERRY_AI_FIXED_COST_MYR")
    try:
        ops_fee_d = _D(ops_fee)
        ops_fixed_d = _D(ops_fixed)
        if (not ops_fee_d.is_finite() or not ops_fixed_d.is_finite()
                or not (_D("0") <= ops_fee_d <= _D("0.9"))
                or ops_fixed_d < 0):
            raise ValueError()
    except Exception:
        log.warning("[AI_QUOTE] operational costs missing; quote flow disabled")
        return None
    signing_key = _get_env("BERRY_QUOTE_SIGNING_KEY")
    if not signing_key or len(signing_key) < 16:
        # NO BOT_TOKEN fallback: the signing key must be a dedicated secret.
        log.warning("[AI_QUOTE] dedicated signing key required; quote flow disabled")
        return None

    # ── FX strategy ────────────────────────────────────────────────────────
    try:
        buffer = _D(_get_env("BERRY_AI_FX_BUFFER") or "0.02")
        if not buffer.is_finite() or not (_D("0") <= buffer < _D("0.5")):
            raise ValueError()
    except Exception:
        log.warning("[AI_QUOTE] invalid FX buffer; quote flow disabled")
        return None
    manual_rate = _get_env("BERRY_AI_FX_MYR_PER_USD")
    manual_source = _get_env("BERRY_AI_FX_SOURCE")
    manual_ts = _get_env("BERRY_AI_FX_SOURCE_TIMESTAMP")
    if manual_rate and manual_source and manual_ts:
        try:
            fx_provider = (lambda: _FXRate(
                myr_per_usd=_D(manual_rate), source=manual_source,
                timestamp=int(manual_ts), buffer_fraction=buffer))
        except Exception:
            log.warning("[AI_QUOTE] manual FX invalid; using auto provider")
            fx_provider = None
    else:
        fx_provider = None
    if fx_provider is None:
        from fx_rate_provider import FXRateProvider, FXRateUnavailable
        try:
            provider_obj = FXRateProvider(buffer_fraction=buffer)
            fx_provider = provider_obj.get_rate
        except FXRateUnavailable as exc:
            log.warning("[AI_QUOTE] FX provider init failed: %s", str(exc))
            return None
    from ai_quote_store import SupabaseQuoteStore as _SupabaseQuoteStore
    try:
        store = _SupabaseQuoteStore(SUPABASE_URL, SUPABASE_SERVICE_KEY, TENANT_ID)
    except Exception:
        log.warning("[AI_QUOTE] durable quote store unavailable; disabled")
        return None
    svc = QuotationService(signing_key, store)
    pricing = VerifiedFalPricing(_get_env("FAL_KEY") or None)
    ops = _OperationalCosts(payment_gateway_fee_fraction=ops_fee_d,
                            fixed_operational_myr=ops_fixed_d)
    flow = TelegramQuoteFlow(svc, pricing, fx_provider=fx_provider,
                             operational=ops)
    context.application.bot_data["berry_quote_flow"] = flow
    return flow


def _quote_preview_owner(update) -> bool:
    """Allow only owner in private chat to preview ratio/prompt before costs."""
    user = getattr(update, "effective_user", None)
    chat = getattr(update, "effective_chat", None)
    return bool(_get_env("BERRY_QUOTE_FLOW_ENABLED") == "true"
                and ADMIN_ID and user is not None and chat is not None
                and user.id == ADMIN_ID and chat.id == ADMIN_ID
                and chat.type == "private")


async def _ai_quote_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin-only quote menu; never expose unfinished pricing to customers."""
    if not _quote_preview_owner(update):
        await _safe_edit_or_send(
            update.callback_query,
            "🚧 Quotation AI belum tersedia kepada pelanggan. Tiada caj dikenakan.")
        return
    flow = _quote_flow(context)
    if flow is None:
        if _quote_preview_owner(update):
            from ai_product_catalog import get_product
            product = get_product("minimax_turbo_video")
            await _safe_edit_or_send(
                update.callback_query,
                "🎬 MiniMax Turbo Video — ADMIN PREVIEW\n"
                "━━━━━━━━━━━━━━━━━━\n\n"
                f"{product.duration_seconds} saat • {product.resolution}\n"
                "Pilih nisbah aspek untuk semak langkah prompt.\n\n"
                "⚠️ Kos belum disahkan: harga, Berry Credits dan Quote ID "
                "tidak akan dijana. Tiada caj.",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("🎬 16:9", callback_data="ai_quote_ratio:16:9"),
                     InlineKeyboardButton("📱 9:16", callback_data="ai_quote_ratio:9:16")],
                    [InlineKeyboardButton("⬅️ Video Studio",
                                          callback_data="ai_studio:video")],
                ]),
            )
        else:
            await _safe_edit_or_send(
                update.callback_query,
                "🎬 AI VIDEO QUOTATION\n━━━━━━━━━━━━━━━━━━\n\n"
                "🚧 Quotation AI belum tersedia.\n🔒 Tiada caj dikenakan.")
        return
    await _safe_edit_or_send(
        update.callback_query, flow.product_menu_text(),
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🎬 16:9", callback_data="ai_quote_ratio:16:9"),
             InlineKeyboardButton("📱 9:16", callback_data="ai_quote_ratio:9:16")],
            [InlineKeyboardButton("⬅️ Video Studio", callback_data="ai_studio:video")],
        ]),
    )

class _NS:
    def __init__(self, **kw):
        self.__dict__.update(kw)


async def _ai_quote_prompt_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Text inside the (gated) quotation prompt stage: builds a server-side
    quotation. NEVER debits a wallet or submits a provider request. Returns
    False (not consumed) whenever the gate is off."""
    stage = (context.user_data or {}).get("ai_quote_flow")
    if stage is None or stage.get("stage") not in ("prompt", "preview_prompt"):
        return False
    if not _quote_preview_owner(update):
        # Clear stale stage when admin access or feature flag was revoked.
        context.user_data.pop("ai_quote_flow", None)
        return True
    if (getattr(update.message, "text", "") or "").strip() == "🏠 Home" or context.user_data.get("pending_receipt"):
        context.user_data.pop("ai_quote_flow", None)
        return False
    if stage.get("stage") == "preview_prompt":
        # Consume the preview prompt locally: NEVER invoke pricing, store or fal.
        context.user_data.pop("ai_quote_flow", None)
        if not _quote_preview_owner(update):
            return True
        prompt = (update.message.text or "").strip() if update.message else ""
        if not (1 <= len(prompt) <= 1500):
            await update.message.reply_text(
                "⚠️ Prompt mesti antara 1 hingga 1500 aksara. "
                "Sila mulakan preview semula.")
        else:
            await update.message.reply_text(
                "✅ ADMIN PREVIEW PASS\n"
                f"MiniMax Turbo Video • {stage['aspect_ratio']}\n"
                f"Prompt diterima: {len(prompt)} aksara.\n\n"
                "Harga/Quote ID belum dijana kerana kos belum disahkan. "
                "Tiada quotation, debit atau paid generation.")
        return True
    flow = _quote_flow(context)
    if flow is None:
        context.user_data.pop("ai_quote_flow", None)
        return False
    user = update.effective_user
    if user is None:
        return False
    prompt = (update.message.text or "").strip() if update.message else ""
    context.user_data.pop("ai_quote_flow", None)
    try:
        # Pricing/FX/RPC are synchronous HTTP; run off the Telegram event loop.
        doc = await asyncio.to_thread(
            flow.build_quote, tenant_id=TENANT_ID, customer_id=user.id,
            prompt=prompt, aspect_ratio=stage.get("aspect_ratio", "16:9"),
            idempotency_key=f"tg:{update.update_id}")
        view = flow.svc.customer_view(doc)
    except Exception:
        await update.message.reply_text(
            "⚠️ Quotation tidak dapat dikira sekarang (harga/FX/kos belum "
            "disahkan sepenuhnya). Tiada debit dibuat.")
        return True
    await update.message.reply_text(flow.quote_reply_text(view))
    return True


def build_app() -> Application:
    app = Application.builder().token(BOT_TOKEN).build()
    if TENANT_ID and SUPABASE_SERVICE_KEY and ADMIN_ID:
        app.bot_data["berry_support_flow"] = AnonymousSupport(
            SupportStore(sb_admin_get, sb_admin_upsert, sb_admin_patch, TENANT_ID),
            ADMIN_ID,
        )
    else:
        log.warning("[SUPPORT] disabled: missing tenant, service key or admin")
    # Runs before all private command/text/photo/document handlers.
    # /start handles its own gate to preserve deep-link destinations.
    app.add_handler(
        MessageHandler(filters.ChatType.PRIVATE, _force_join_message_guard),
        group=-2,
    )
    app.add_handler(
        MessageHandler(filters.ChatType.PRIVATE & ~filters.COMMAND, _support_message_router),
        group=-1,
    )
    app.add_handler(CommandHandler("ping",        cmd_ping)); log.info("[HANDLERS] ping registered")
    # Isolated owner-only UI preview. Disabled unless explicitly enabled.
    from hitpay_prepare import register_preview
    register_preview(app, ADMIN_ID, _get_env("BERRY_HITPAY_PREVIEW", "false").lower() == "true")
    if _hitpay_sandbox is not None:
        from hitpay_staged import register_owner
        register_owner(app, ADMIN_ID, _hitpay_sandbox)
        if _hitpay_order_test_enabled():
            app.add_handler(CommandHandler("hitpay_sandbox_order", _hitpay_order_test))
    # Read-only owner auth check: no fal.ai model submission or wallet action.
    from berry_fal_authcheck import owner_fal_auth
    app.add_handler(CommandHandler("falauth", owner_fal_auth))
    # Owner-only environment readiness report (presence-only, no secrets).
    from ai_env_audit import audit_environment, format_report

    async def owner_quote_env(update, context):
        user = getattr(update, "effective_user", None)
        chat = getattr(update, "effective_chat", None)
        admin_id = int(_get_env("ADMIN_ID", "0") or "0")
        if not admin_id or user is None or chat is None:
            return
        if user.id != admin_id or chat.id != admin_id or chat.type != "private":
            return
        await update.message.reply_text(format_report(audit_environment()))

    app.add_handler(CommandHandler("quoteenv", owner_quote_env))
    # Owner-only, read-only FX network probe; independent of gateway/ops costs.
    async def owner_quote_fx(update, context):
        user = getattr(update, "effective_user", None)
        chat = getattr(update, "effective_chat", None)
        admin_id = int(_get_env("ADMIN_ID", "0") or "0")
        if (not admin_id or user is None or chat is None
                or user.id != admin_id or chat.id != admin_id
                or chat.type != "private"):
            return
        try:
            from datetime import datetime, timezone
            from decimal import Decimal
            from fx_rate_provider import FXRateProvider

            buffer = Decimal(_get_env("BERRY_AI_FX_BUFFER") or "0.02")
            provider = FXRateProvider(buffer_fraction=buffer)
            # FX uses a synchronous HTTP client; do not block Telegram's event loop.
            rate = await asyncio.to_thread(provider.get_rate)
            ref_date = datetime.fromtimestamp(
                rate.timestamp, tz=timezone.utc).date().isoformat()
            await update.message.reply_text(
                "[AI_QUOTE] automatic FX: PASS\n"
                f"USD/MYR reference: {rate.myr_per_usd}\n"
                f"Source: {rate.source}\n"
                f"Reference date: {ref_date}\n"
                f"Buffer: {rate.buffer_fraction}\n\n"
                "Read-only check. Tiada quotation, debit atau paid generation.")
        except Exception as exc:
            log.warning("[AI_QUOTE] FX probe failed (%s)", type(exc).__name__)
            await update.message.reply_text(
                "[AI_QUOTE] automatic FX: FAIL (unavailable/invalid/stale).\n"
                "Semak sambungan Render dan log. Tiada caj dikenakan.")

    app.add_handler(CommandHandler("quotefx", owner_quote_fx))
    app.add_handler(CommandHandler("start",  cmd_start)); log.info("[HANDLERS] start registered")
    app.add_handler(CommandHandler("support", cmd_support_menu))
    app.add_handler(CommandHandler("reply", cmd_support_reply))
    app.add_handler(CommandHandler("close", cmd_support_close))
    if _get_env("BERRY_TURNITIN_MENU_ENABLED") == "true":
        try:
            from berry_turnitin_flow import TurnitinBackend, TurnitinFlow
            backend = TurnitinBackend(SUPABASE_URL, SUPABASE_SERVICE_KEY, TENANT_ID)
            app.bot_data["berry_turnitin_flow"] = TurnitinFlow(
                backend, ADMIN_ID,
                checkout_enabled=_get_env("BERRY_TURNITIN_CHECKOUT_ENABLED") == "true",
                admin_only=_get_env("BERRY_TURNITIN_ADMIN_ONLY", "true") != "false",
                payment_page=send_shop_payment_methods,
                on_delivered=_announce_turnitin_delivered,
                pending_order_guard=_offer_existing_unpaid_order)
            log.info("[TURNITIN] menu configured; checkout gate and admin-only restrictions active")
        except Exception as exc:
            log.warning("[TURNITIN] disabled due to missing config: %s", type(exc).__name__)

    # Single paid MiniMax diagnostic for this bot's ADMIN_ID; disabled by default.
    if _get_env("BERRY_MINIMAX_TRIAL_ENABLED").lower() == "true":
        if _get_env("BERRY_MINIMAX_TRIAL_MODE") != "staging":
            raise RuntimeError("MiniMax trial requires explicit staging mode")
        from berry_admin_minimax_trial import AdminMiniMaxTrial
        trial = AdminMiniMaxTrial(
            ADMIN_ID, BOT_TOKEN,
            state_path=_get_env("BERRY_MINIMAX_TRIAL_STATE_PATH",
                                "/tmp/berry_minimax_trial_once.json"))
        app.add_handler(CommandHandler("videotest", trial.prepare))
        app.add_handler(CommandHandler("videotest_confirm", trial.confirm))
        app.bot_data["berry_minimax_trial"] = trial
        log.info("[HANDLERS] owner-only MiniMax trial registered")
    app.add_handler(CommandHandler("admin",       cmd_admin))
    app.add_handler(CommandHandler("adminorders", cmd_adminorders))
    app.add_handler(CommandHandler("canvaemail", cmd_canvaemail))
    app.add_handler(CommandHandler("unsent",      cmd_unsent))
    app.add_handler(CommandHandler("stock",       cmd_stock))
    app.add_handler(CommandHandler("broadcast",   cmd_broadcast))
    app.add_handler(CommandHandler("testchannel", cmd_testchannel))
    app.add_handler(CommandHandler("shop",   show_shop))
    app.add_handler(CommandHandler("orders", my_orders))
    app.add_handler(CommandHandler("send",      send_account_command))
    app.add_handler(CommandHandler("addcred",   cmd_addcred))
    app.add_handler(CommandHandler("credstock", cmd_credstock))
    app.add_handler(CommandHandler("credcheck", cmd_credcheck))
    app.add_handler(CommandHandler("salesreport", cmd_salesreport))
    app.add_handler(CommandHandler("clearpending", cmd_clearpending))
    app.add_handler(CommandHandler("checkrent",  cmd_checkrent))
    app.add_handler(CommandHandler("setup",      cmd_setup))
    app.add_handler(CommandHandler("setqr",      cmd_setqr))
    app.add_handler(CommandHandler("setbanner",  cmd_setbanner))
    app.add_handler(CommandHandler("reloadsettings", cmd_reloadsettings))
    app.add_handler(CommandHandler("emojiid", cmd_emojiid))
    app.add_handler(CommandHandler("checksetup", cmd_checksetup))
    app.add_handler(CommandHandler("shopdebug",  cmd_shopdebug))
    app.add_handler(CommandHandler("newtenant",  cmd_newtenant))
    app.add_handler(CommandHandler("tenantlist", cmd_tenantlist))
    app.add_handler(CommandHandler("tenantinfo", cmd_tenantinfo))
    app.add_handler(CommandHandler("extendtenant", cmd_extendtenant))
    app.add_handler(CommandHandler("suspendtenant", cmd_suspendtenant))
    app.add_handler(CommandHandler("activatetenant", cmd_activatetenant))
    app.add_handler(MessageHandler(
        filters.Regex(r"^/(?:Turnitin|turnitin)[0-9A-F]{24}$") & filters.TEXT,
        _turnitin_admin_report_command))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(filters.PHOTO, handle_photo))
    app.add_handler(MessageHandler(filters.Document.ALL, _turnitin_document_router))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message)); log.info("[HANDLERS] message handler registered")
    app.add_error_handler(on_error)
    # Paid Studio: exclusive production customer mode or isolated owner pilot.
    global _STUDIO_CUSTOMER_READY
    try:
        from studio_telegram import install as install_studio_pilot
        studio = install_studio_pilot(app, _get_env, ADMIN_ID, BOT_TOKEN)
        _STUDIO_CUSTOMER_READY = bool(studio and studio.customer_mode and not studio.owner_only)
        if _STUDIO_CUSTOMER_READY:
            from studio_owner_verify import command as studio_verify_command
            app.add_handler(CommandHandler("studioverify", studio_verify_command))
    except Exception as exc:
        log.warning("[AI_STUDIO] pilot not installed: %s", type(exc).__name__)
    # ── Controlled AI Video flow (disabled unless explicitly configured) ─────
    try:
        _install_video_flow(app)
    except Exception:
        log.warning("[AI_VIDEO] controlled flow installation skipped")
    # ── Controlled AI Image flow (disabled unless explicitly configured) ─────
    try:
        _install_image_flow(app)
    except Exception:
        log.warning("[AI_IMAGE] controlled flow installation skipped")
    # ── Tenant validation (safe to call sb_get now) ──────────────────────────
    log.info("─" * 35)
    _log_tenant_info()
    log.info("─" * 35)
    # ── Background job: auto-cancel expired pending orders every 15 minutes ──
    if app.job_queue is not None:
        if "berry_turnitin_flow" in app.bot_data:
            app.job_queue.run_repeating(
                _turnitin_tick, interval=30, first=30,
                name="turnitin_wait_status_30s")
            log.info("[TURNITIN] estimated progress ticker enabled (30s, cap 99)")
        app.job_queue.run_repeating(
            _auto_cancel_expired_orders,
            interval=15 * 60,   # every 15 minutes
            first=60,           # first run 60 seconds after bot starts
            name="auto_cancel_expired_orders",
        )
        log.info("[AUTO-CANCEL] Background job registered successfully")
        app.job_queue.run_once(_manual_qr_startup_check, when=8, name="manual_qr_verify_startup")
        app.job_queue.run_daily(
            _send_daily_sales_report,
            time=dt_time(hour=0, minute=0, second=0, tzinfo=ZoneInfo("Asia/Kuala_Lumpur")),
            name="daily_sales_report",
        )
        log.info("[SALES REPORT] Daily sales report job registered")
        # ── Heartbeat (every 5 min) ────────────────────────────────────────────
        app.job_queue.run_repeating(
            _heartbeat,
            interval=5 * 60,
            first=10,
            name="tenant_heartbeat",
        )
        log.info("[HEARTBEAT] Tenant heartbeat job registered (every 5 min)")
        app.job_queue.run_repeating(
            _promotion_center_tick, interval=30, first=30,
            name="promotion_center_due_campaigns",
        )
        log.info("[PROMOTION] Scheduled campaign worker registered (30s)")
    else:
        log.warning("[AUTO-CANCEL] JobQueue unavailable. Install python-telegram-bot[job-queue] to enable auto-cancel.")
        log.warning("[SALES REPORT] JobQueue unavailable. Daily sales report disabled.")
    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            loop.create_task(_load_bot_settings())
            loop.create_task(_heartbeat_startup())
        else:
            loop.run_until_complete(_load_bot_settings())
            loop.run_until_complete(_heartbeat_startup())
    except Exception:
        pass
    return app

# ─── Auto-Restart Polling Loop ────────────────────────────────────────────────

def main():
    global _telegram_app, _telegram_loop
    if not BOT_TOKEN:
        log.warning("BOT_TOKEN tidak ditetapkan — bot Telegram tidak akan dijalankan.")
        log.warning("Set BOT_TOKEN dalam Replit Secrets, kemudian restart workflow.")
        log.info("Flask server berjalan. Lawati /dashboard untuk panel admin.")
        try:
            while True:
                time.sleep(60)
        except KeyboardInterrupt:
            log.info("Dihenti oleh pengguna.")
        return

    if not _validate_telegram_token():
        log.warning("Token Telegram tidak sah — menunggu dalam Flask mode.")
        try:
            while True:
                time.sleep(60)
        except KeyboardInterrupt:
            pass
        return

    retry_delay = 5          # seconds before first retry
    max_delay   = 120        # cap at 2 minutes
    attempt     = 0

    while True:
        attempt += 1
        log.info(f"Bot starting (attempt #{attempt})...")
        try:
            app = build_app()
            _telegram_app = app
            _telegram_loop = asyncio.get_event_loop()

            # Clear any lingering webhook so polling takes over cleanly
            try:
                _telegram_loop.run_until_complete(
                    app.bot.delete_webhook(drop_pending_updates=False)
                )
                log.info("[WEBHOOK] delete_webhook ok")
            except Exception as exc:
                log.warning(f"[WEBHOOK] delete_webhook failed: {_safe_error(exc)}")

            # Log webhook info for diagnostics
            try:
                wh = _telegram_loop.run_until_complete(app.bot.get_webhook_info())
                log.info(f"[WEBHOOK_INFO] url={wh.url!r}")
                log.info(f"[WEBHOOK_INFO] pending_update_count={wh.pending_update_count}")
                log.info(f"[WEBHOOK_INFO] last_error_message={wh.last_error_message!r}")
                log.info(f"[WEBHOOK_INFO] last_error_date={wh.last_error_date}")
            except Exception as exc:
                log.warning(f"[WEBHOOK_INFO] Could not fetch: {_safe_error(exc)}")

            log.info("[POLLING] started")
            app.run_polling(
                drop_pending_updates=False,
                allowed_updates=Update.ALL_TYPES,
                close_loop=False,
            )
            log.info("[POLLING] stopped")
            if app.bot_data.pop("_berry_polling_conflict", False):
                # Another consumer may still be winding down after Render
                # zero-downtime deploy. Back off; preserve pending updates.
                log.warning("[POLLING] Conflict recovery in %ss (no queued updates dropped)",
                            retry_delay)
                time.sleep(retry_delay)
                retry_delay = min(retry_delay * 2, max_delay)
                continue
            log.info("Bot berhenti dengan bersih.")
            break

        except KeyboardInterrupt:
            log.info("Bot dihenti oleh pengguna (Ctrl+C).")
            break

        except InvalidToken:
            log.critical("Telegram token rejected by Telegram API. Update the TELEGRAM_BOT_TOKEN secret, then restart the workflow.")
            sys.exit(1)

        except Exception as exc:
            log.error(f"[POLLING] error: {_safe_error(exc)}", exc_info=True)
            log.info(f"Restart dalam {retry_delay}s...")
            time.sleep(retry_delay)
            retry_delay = min(retry_delay * 2, max_delay)   # exponential backoff


if __name__ == "__main__":
    main()
