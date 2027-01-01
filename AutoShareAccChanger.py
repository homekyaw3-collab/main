import os
import re
import gc
import io
import hmac
import hashlib
import json
import time
import logging
import asyncio
from datetime import datetime, timezone
from threading import Thread
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
import asyncio
asyncio.set_event_loop(asyncio.new_event_loop())
from pyrogram import Client, filters
from pyrogram.types import (
    ReplyKeyboardMarkup,
    KeyboardButton,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
)
from pyrogram.errors import (
    SessionPasswordNeeded,
    PhoneCodeInvalid,
    FloodWait,
    UserAlreadyParticipant,
)

# --- ၁။ Pyrogram Retry Log Spam ကို Silence လုပ်ခြင်း ---
for _logger_name in (
    "pyrogram",
    "pyrogram.session",
    "pyrogram.session.session",
    "pyrogram.connection",
    "pyrogram.connection.connection",
    "pyrogram.dispatcher",
):
    logging.getLogger(_logger_name).setLevel(logging.ERROR)
class HealthCheckHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Bot is running!")

def run_web_server():
    port = int(os.environ.get("PORT", 10000))
    server = ThreadingHTTPServer(("0.0.0.0", port), HealthCheckHandler)
    server.serve_forever()

Thread(target=run_web_server, daemon=True).start()

# --- ၂။ Render အတွက် Dummy Web Server (SO_REUSEADDR ထည့်ထားသည်) ---
class SimpleHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Bot is running!")

    def log_message(self, format, *args):
        pass

class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True

def run_web_server():
    port = int(os.environ.get("PORT", 10000))
    try:
        server = ReusableThreadingHTTPServer(("0.0.0.0", port), SimpleHandler)
        server.serve_forever()
    except OSError as e:
        print(f"Web server bind warning on port {port}: {e}")

# --- ၃။ Environment Variables မှ အချက်အလက်များ ယူခြင်း ---
API_ID = int(os.environ.get("API_ID", "2040"))
API_HASH = os.environ.get("API_HASH", "b18441a1ff607e10a989891a5462e627")
BOT_TOKEN = os.environ.get("BOT_TOKEN", "9116799025:AAElM_qgWCe7JFeTmH820tD6mfkzUcKJx2E")
ADMIN_ID = int(os.environ.get("ADMIN_ID", "5077408099"))
STORAGE_CHANNEL = int(os.environ.get("STORAGE_CHANNEL", "-1005948773124"))
ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "kmtlotteryKing")
LOG_CHANNEL = os.environ.get("LOG_CHANNEL", "@LotteryGamePlayChannel")
EVENT_CHANNEL = os.environ.get("EVENT_CHANNEL", LOG_CHANNEL)
REQUIRED_CHANNEL = os.environ.get("REQUIRED_CHANNEL", "myanmarRestrictedC").lstrip("@")
REQUIRED_CHANNEL_URL = f"https://t.me/{REQUIRED_CHANNEL}" if REQUIRED_CHANNEL else ""
AUTO_JOIN_REQUIRED_CHANNEL = os.environ.get("AUTO_JOIN_REQUIRED_CHANNEL", "1").lower() in ("1", "true", "on", "yes")

# Backup Signing & Expiry
BACKUP_SIGNING_SECRET = os.environ.get(
    "BACKUP_SIGNING_SECRET",
    hashlib.sha256(f"{BOT_TOKEN}:{ADMIN_ID}".encode("utf-8")).hexdigest(),
)
DEFAULT_BACKUP_EXPIRE_HOURS = int(os.environ.get("DEFAULT_BACKUP_EXPIRE_HOURS", "24"))

# ငွေလွှဲအချက်အလက်များ
PAYMENT_PHONE = "09969880095"
PAYMENT_NAME = "KaungMyatThu"
PAYMENT_METHODS = "KPay / Wave"

# Commission & Withdraw Settings
REFERRAL_COMMISSION_RATE = 0.10
MIN_WITHDRAW_MMK = 5000

VIP_PLANS = {
    "7d": {"label": "7 Days", "days": 7, "price_num": 3000, "price": "3,000 MMK"},
    "14d": {"label": "14 Days", "days": 14, "price_num": 5000, "price": "5,000 MMK"},
    "30d": {"label": "30 Days", "days": 30, "price_num": 9000, "price": "9,000 MMK"},
}

VIP_TIERS = {
    "lite": {"label": "VIP Lite", "max_groups": 20},
    "pro": {"label": "VIP Pro", "max_groups": 60},
    "max": {"label": "VIP Max", "max_groups": None},  # Unlimited
}

# Free User ကန့်သတ်ချက်များ (5m interval, 5 groups, 2h/day)
FREE_MAX_GROUPS = 5
FREE_DAILY_SECONDS = 2 * 3600
FREE_SHARE_INTERVAL_SECONDS = 5 * 60
VIP_SHARE_INTERVAL_SECONDS = 60
VIP_TRIAL_SECONDS = 3600  # 1-hour VIP free trial

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN environment variable is missing!")

MAX_ACTIVE_WORKERS = 15
DEFAULT_VIP_DAYS = 30
RAM_SOFT_LIMIT_MB = float(os.environ.get("RAM_SOFT_LIMIT_MB", "400"))
AUTO_RESTART_SECONDS = int(os.environ.get("AUTO_RESTART_SECONDS", str(24 * 3600)))
JOIN_CHECK_TTL_SECONDS = 60

bot = Client(
    "autopost_bot",
    api_id=API_ID,
    api_hash=API_HASH,
    bot_token=BOT_TOKEN,
    in_memory=True,
)

bot_username: str | None = None

user_sessions = {}              # {user_id: "session_string"}
registered_users = set()          # Admin / Register gate မှ ခွင့်ပြုထားသော user_id များ
vip_expires = {}                # {user_id: unix_timestamp} (None = lifetime/admin)
user_vip_plans = {}             # {user_id: {"tier": "lite|pro|max", "expires_at": float | None}}
free_usage = {}                 # {user_id: {"window_start": float, "used_seconds": float}}
banned_users = set()            # {user_id}
blacklist_users = set()         # {user_id} - Login ပိတ်ထားသော Blacklist
pending_referrals = {}          # {invitee_id: referrer_id}
referral_rewarded = set()         # {invitee_id} - Session save ဖြစ်ပြီး VIP Lite 1d ပေးပြီးသား
user_commission_balance = {}    # {user_id: int_mmk}
referral_commission_history = []  # [{"referrer_id": int, "invitee_id": int, "plan_key": str, "paid_mmk": int, "commission_mmk": int, "ts": float}]
withdraw_requests = {}          # {req_id: {"user_id": int, "amount": int, "method": str, "account": str, "status": str, "ts": float}}
free_trial_used = set()         # {user_id} - 1h VIP Free Trial သုံးပြီးသား
pending_blacklist_upload = set()
user_share_stats = {}           # {user_id: {"groups": set(chat_id), "total_shares": int, "last_share_ts": float | None}}
scheduled_tasks = {}            # {user_id: asyncio.Task}
scheduled_meta = {}             # {user_id: {"run_at": float, "mode": str}}
active_job_configs = {}       # {user_id: {"ad_text": str, "photo_file_id": str | None, "forward_source": list | None, "enabled": bool}}
join_check_cache = {}           # {user_id: (checked_at: float, joined: bool)}
known_users = {ADMIN_ID} if ADMIN_ID else set()
if ADMIN_ID:
    registered_users.add(ADMIN_ID)
auto_tasks = {}                 # {user_id: asyncio.Task}
user_states = {}                # {user_id: {"step": ...}}
pending_payments = {}           # {req_id: {"user_id": int, "plan_key": str, "days": int, "price_num": int, "price": str, "status": str}}
pending_restore_users = set()
auto_join_groups = []
if REQUIRED_CHANNEL and AUTO_JOIN_REQUIRED_CHANNEL:
    auto_join_groups.append(REQUIRED_CHANNEL)
joined_by_user = {}
join_lock = asyncio.Lock()
join_sem = asyncio.Semaphore(2)
worker_start_lock = asyncio.Lock()
log_lock = asyncio.Lock()
payment_match_lock = asyncio.Lock()
last_log_sent_ts = 0.0
maintenance_mode = False
registration_open = os.environ.get("REGISTRATION_OPEN", "1").lower() in ("1", "true", "on", "yes")
ram_guard_enabled = os.environ.get("RAM_GUARD_ENABLED", "1").lower() in ("1", "true", "on", "yes")
payment_counter = 0
withdraw_counter = 0

# --- Auto-Approve Payment Pool ---
received_payments: dict[str, dict] = {}

if ADMIN_ID:
    vip_expires[ADMIN_ID] = None
    user_vip_plans[ADMIN_ID] = {"tier": "max", "expires_at": None}

def format_mmk(amount: int) -> str:
    return f"{int(amount):,} MMK"

def get_commission_balance(user_id: int) -> int:
    return int(user_commission_balance.get(user_id, 0))

def set_vip_plan_price(plan_key: str, price_num: int):
    plan = VIP_PLANS[plan_key]
    plan["price_num"] = price_num
    plan["price"] = format_mmk(price_num)

def is_admin(user_id: int) -> bool:
    return ADMIN_ID != 0 and user_id == ADMIN_ID

def is_blacklisted(user_id: int) -> bool:
    return not is_admin(user_id) and (user_id in blacklist_users or user_id in banned_users)

def is_banned(user_id: int) -> bool:
    return is_blacklisted(user_id)

def parse_pay_notification(raw_text: str) -> dict | None:
    if "#PAY_NOTI" not in raw_text:
        return None

    provider = "UNKNOWN"
    m_prov = re.search(r"#PAY_NOTI\|([A-Za-z0-9_-]+)", raw_text)
    if m_prov:
        provider = m_prov.group(1).upper()
    else:
        low = raw_text.lower()
        if "kbzpay" in low or "kpay" in low:
            provider = "KBZPAY"
        elif "wavepay" in low or "wave" in low:
            provider = "WAVEPAY"

    amount = 0
    amt_match = re.search(r"(\d[\d,]*(?:\.\d+)?)\s*(?:mmk|ks|ကျပ်)", raw_text, flags=re.IGNORECASE)
    if amt_match:
        amount = int(float(amt_match.group(1).replace(",", "")))
    else:
        known_prices = {int(p["price_num"]) for p in VIP_PLANS.values()}
        for tok in re.findall(r"\b\d[\d,]{2,}\b", raw_text):
            val = int(tok.replace(",", ""))
            if val in known_prices:
                amount = val
                break

    tx_match = re.search(
        r"(?:tx(?:n)?\s*(?:id|no)?|ref(?:erence)?\s*(?:no|id)?|trans(?:action)?\s*id|tid)[:#\s-]*\s*([A-Za-z0-9_-]{4,})",
        raw_text,
        flags=re.IGNORECASE,
    )
    if tx_match:
        tx_id = tx_match.group(1).strip().upper()
    else:
        lines = [
            ln.strip()
            for ln in raw_text.splitlines()
            if ln.strip() and not ln.strip().startswith("#PAY_NOTI")
        ]
        code_line = next(
            (re.sub(r"[^A-Za-z0-9_-]", "", ln).upper() for ln in lines if re.fullmatch(r"[A-Za-z0-9_-]{4,}", ln.strip())),
            "",
        )
        if code_line:
            tx_id = code_line
        else:
            digest = hashlib.sha256(raw_text.strip().encode("utf-8")).hexdigest()[:12].upper()
            tx_id = f"NOTI_{digest}"

    if amount <= 0 and tx_id.startswith("NOTI_"):
        return None

    return {
        "tx_id": tx_id,
        "amount": amount,
        "provider": provider,
        "raw_text": raw_text.strip(),
    }

async def record_received_payment(parsed: dict, persist: bool = True) -> bool:
    tx_id = parsed["tx_id"]
    if tx_id in received_payments:
        return False
    received_payments[tx_id] = {
        "amount": int(parsed["amount"]),
        "provider": parsed["provider"],
        "raw_text": parsed["raw_text"],
        "status": "unused",
        "claimed_by": None,
        "ts": time.time(),
    }
    if persist and STORAGE_CHANNEL:
        try:
            await bot.send_message(
                STORAGE_CHANNEL,
                f"#PAY_RECORDED_{tx_id}_{int(parsed['amount'])}",
            )
        except Exception:
            pass
    return True

async def match_and_claim_payment(user_id: int, plan_key: str, tx_hint: str) -> tuple[bool, str]:
    plan = VIP_PLANS[plan_key]
    expected_amount = int(plan["price_num"])
    hint = re.sub(r"[^A-Za-z0-9_-]", "", tx_hint.strip().upper())
    if len(hint) < 4:
        return False, "❌ Transaction ID / Ref Code အနည်းဆုံး ၄ လုံး ထည့်ပါ။"

    async with payment_match_lock:
        matched_tx = None
        for tx_id, rec in received_payments.items():
            if rec.get("status") != "unused":
                continue
            rec_amt = int(rec.get("amount", 0))
            if rec_amt != 0 and rec_amt != expected_amount:
                continue
            raw_blob = str(rec.get("raw_text", "")).upper()
            if (
                tx_id == hint
                or tx_id.endswith(hint)
                or hint in tx_id
                or re.search(rf"(?<![A-Z0-9_-]){re.escape(hint)}(?![A-Z0-9_-])", raw_blob)
            ):
                matched_tx = tx_id
                break

        if not matched_tx:
            return False, (
                f"⚠️ **Auto-Match မတွေ့သေးပါ။**\n"
                f"• လိုအပ်သော ပမာဏ: `{format_mmk(expected_amount)}`\n"
                f"• ထည့်သွင်းထားသော Ref/TX: `{hint}`\n\n"
                "ငွေလွှဲပြေစာ Screenshot ကိုလည်း တိုက်ရိုက်ပို့၍ Admin Approve တောင်းနိုင်ပါသည်။"
            )

        received_payments[matched_tx]["status"] = "claimed"
        received_payments[matched_tx]["claimed_by"] = user_id

    set_vip(user_id, plan["days"], tier="pro")
    comm_earned = await credit_referral_commission(user_id, plan_key, expected_amount)

    if STORAGE_CHANNEL:
        try:
            await bot.send_message(STORAGE_CHANNEL, f"#PAY_CLAIMED_{matched_tx}_{user_id}")
            await bot.send_message(STORAGE_CHANNEL, f"#VIP_ADD_{user_id}_{plan['days']}D_AUTO_{matched_tx}")
            await bot.send_message(STORAGE_CHANNEL, f"#VIP_TIER_{user_id}_pro")
        except Exception:
            pass

    asyncio.create_task(
        send_vip_purchase_channel_post(
            user_id,
            plan_key,
            plan["days"],
            expected_amount,
            f"Auto-Noti ({matched_tx})",
        )
    )
    comm_line = f"\n• Referrer 10% Bonus: `{format_mmk(comm_earned)}`" if comm_earned > 0 else ""
    return True, (
        f"🎉 **VIP Auto-Approve အောင်မြင်ပါပြီ!**\n"
        f"• Package: **{plan['label']}** (`{format_mmk(expected_amount)}`)\n"
        f"• Matched TX: `{matched_tx}`\n"
        f"• Status: {format_vip_remaining(user_id)}{comm_line}"
    )

def get_share_stats(user_id: int) -> dict:
    rec = user_share_stats.get(user_id)
    if not rec:
        rec = {"groups": set(), "total_shares": 0, "last_share_ts": None}
        user_share_stats[user_id] = rec
    return rec

def record_share_success(user_id: int, chat_id: int):
    rec = get_share_stats(user_id)
    rec["groups"].add(chat_id)
    rec["total_shares"] += 1
    rec["last_share_ts"] = time.time()

def get_user_tier_info(user_id: int) -> dict:
    if is_admin(user_id):
        return {"tier": "max", "label": "VIP Max (Admin)", "max_groups": None}
    plan = user_vip_plans.get(user_id)
    if plan and is_vip(user_id):
        t_key = plan.get("tier", "pro")
        cfg = VIP_TIERS.get(t_key, VIP_TIERS["pro"])
        return {"tier": t_key, "label": cfg["label"], "max_groups": cfg["max_groups"]}
    if is_vip(user_id):
        return {"tier": "pro", "label": "VIP Pro", "max_groups": VIP_TIERS["pro"]["max_groups"]}
    return {"tier": "free", "label": "Free", "max_groups": FREE_MAX_GROUPS}

def has_backup_account(user_id: int) -> bool:
    return bool(user_sessions.get(user_id)) or (user_id in active_job_configs) or is_vip(user_id) or (get_commission_balance(user_id) > 0)

async def send_channel_event(text: str, reply_markup: InlineKeyboardMarkup | None = None):
    target = EVENT_CHANNEL or LOG_CHANNEL
    if not target:
        return
    async with log_lock:
        global last_log_sent_ts
        elapsed = time.monotonic() - last_log_sent_ts
        if elapsed < 1.2:
            await asyncio.sleep(1.2 - elapsed)
        try:
            await bot.send_message(target, text, reply_markup=reply_markup)
            last_log_sent_ts = time.monotonic()
        except FloodWait as e:
            await asyncio.sleep(min(e.value + 2, 60))
            try:
                await bot.send_message(target, text, reply_markup=reply_markup)
                last_log_sent_ts = time.monotonic()
            except Exception:
                pass
        except Exception:
            pass

async def send_vip_purchase_channel_post(user_id: int, plan_key: str, days: int, price_num: int, source_label: str):
    plan = VIP_PLANS.get(plan_key, {"label": f"{days} Days"})
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    referrer_id = pending_referrals.get(user_id)
    comm_line = ""
    if referrer_id and source_label != "Commission Balance":
        comm_amt = int(round(price_num * REFERRAL_COMMISSION_RATE))
        if comm_amt > 0:
            comm_line = f"\n• **Referrer Bonus:** `{referrer_id}` (+`{format_mmk(comm_amt)}`)"
    text = (
        "💎 **NEW VIP PURCHASE**\n"
        f"• **User:** `{user_id}`\n"
        f"• **Package:** **{plan['label']}** (`{days}` days)\n"
        f"• **Amount:** `{format_mmk(price_num)}`\n"
        f"• **Payment:** {source_label}{comm_line}\n"
        f"• **Time:** `{now_str}`"
    )
    await send_channel_event(text)

async def send_withdraw_request_channel_post(req_id: str, req: dict):
    now_str = datetime.fromtimestamp(req["ts"], tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    text = (
        "💸 **WITHDRAW REQUEST**\n"
        f"• **Request ID:** `{req_id}`\n"
        f"• **User:** `{req['user_id']}`\n"
        f"• **Amount:** **{format_mmk(req['amount'])}**\n"
        f"• **Method:** {req['method']}\n"
        f"• **Account:** `{req['account']}`\n"
        f"• **Status:** ⏳ Pending\n"
        f"• **Time:** `{now_str}`"
    )
    kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Paid / Approve", callback_data=f"wd_approve:{req_id}"),
            InlineKeyboardButton("❌ Reject & Refund", callback_data=f"wd_reject:{req_id}"),
        ]
    ])
    await send_channel_event(text, reply_markup=kb)

async def credit_referral_commission(invitee_id: int, plan_key: str, paid_price_num: int) -> int:
    referrer_id = pending_referrals.get(invitee_id)
    if not referrer_id or referrer_id == invitee_id or is_blacklisted(referrer_id):
        return 0
    commission_mmk = int(round(paid_price_num * REFERRAL_COMMISSION_RATE))
    if commission_mmk <= 0:
        return 0
    user_commission_balance[referrer_id] = get_commission_balance(referrer_id) + commission_mmk
    referral_commission_history.append({
        "referrer_id": referrer_id,
        "invitee_id": invitee_id,
        "plan_key": plan_key,
        "paid_mmk": int(paid_price_num),
        "commission_mmk": commission_mmk,
        "ts": time.time(),
    })
    if STORAGE_CHANNEL:
        try:
            await bot.send_message(
                STORAGE_CHANNEL,
                f"#REF_COMM_{referrer_id}_{invitee_id}_{commission_mmk}",
            )
        except Exception:
            pass
    try:
        await bot.send_message(
            referrer_id,
            f"💰 **10% Referral Commission ရရှိပါပြီ!**\n"
            f"• ဖိတ်ခေါ်သူ: `{invitee_id}`\n"
            f"• ဝယ်ယူခဲ့သော Package: `{VIP_PLANS[plan_key]['label']}` (`{format_mmk(paid_price_num)}`)\n"
            f"• Commission: **+{format_mmk(commission_mmk)}**\n"
            f"• လက်ရှိ Balance: **{format_mmk(get_commission_balance(referrer_id))}**",
        )
    except Exception:
        pass
    return commission_mmk

async def add_to_blacklist(user_id: int, reason: str = "left_after_referral") -> bool:
    if ADMIN_ID and user_id == ADMIN_ID:
        return False
    blacklist_users.add(user_id)
    banned_users.add(user_id)
    user_sessions.pop(user_id, None)
    await cancel_user_schedule(user_id)
    task = auto_tasks.pop(user_id, None)
    if task:
        task.cancel()
    await disable_saved_job(user_id)
    if STORAGE_CHANNEL:
        try:
            await bot.send_message(STORAGE_CHANNEL, f"#BLACKLIST_ADD_{user_id}_{reason}")
            await bot.send_message(STORAGE_CHANNEL, f"#BAN_USER_{user_id}")
        except Exception:
            pass
    return True

async def remove_from_blacklist(user_id: int):
    blacklist_users.discard(user_id)
    banned_users.discard(user_id)
    if STORAGE_CHANNEL:
        try:
            await bot.send_message(STORAGE_CHANNEL, f"#BLACKLIST_DEL_{user_id}")
            await bot.send_message(STORAGE_CHANNEL, f"#UNBAN_USER_{user_id}")
        except Exception:
            pass

async def handle_user_left_session(user_id: int):
    user_sessions.pop(user_id, None)
    await disable_saved_job(user_id)
    if STORAGE_CHANNEL:
        try:
            await bot.send_message(STORAGE_CHANNEL, f"#SESSION_DEL_{user_id}")
        except Exception:
            pass
    if user_id in pending_referrals or user_id in referral_rewarded:
        await add_to_blacklist(user_id, reason="left_after_referral")

async def reward_referrer_on_session_saved(invitee_id: int):
    if invitee_id in referral_rewarded:
        return
    referrer_id = pending_referrals.get(invitee_id)
    if not referrer_id or referrer_id == invitee_id or is_blacklisted(referrer_id):
        return
    referral_rewarded.add(invitee_id)
    set_vip(referrer_id, days=1, tier="lite")
    if STORAGE_CHANNEL:
        try:
            await bot.send_message(STORAGE_CHANNEL, f"#REF_REWARD_{referrer_id}_{invitee_id}")
            await bot.send_message(STORAGE_CHANNEL, f"#VIP_ADD_{referrer_id}_1D_REF_{invitee_id}")
            await bot.send_message(STORAGE_CHANNEL, f"#VIP_TIER_{referrer_id}_lite")
        except Exception:
            pass
    try:
        await bot.send_message(
            referrer_id,
            f"🎁 **Referral Bonus!** သင်ဖိတ်ခေါ်ထားသူ (`{invitee_id}`) Account Login ဝင်ပြီး Session Save ဖြစ်သွားသဖြင့် **VIP Lite 1 Day** လက်ဆောင်ရရှိပါပြီ။",
        )
    except Exception:
        pass

def build_blacklist_json_bytes() -> bytes:
    ids = sorted(int(u) for u in (blacklist_users | banned_users) if not is_admin(u))
    payload = {
        "kind": "blacklist",
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "count": len(ids),
        "users": ids,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")

def parse_blacklist_upload(raw_bytes: bytes) -> list[int]:
    text = raw_bytes.decode("utf-8", errors="ignore").strip()
    ids: list[int] = []
    try:
        data = json.loads(text)
        if isinstance(data, dict) and isinstance(data.get("users"), list):
            for item in data["users"]:
                ids.append(int(item))
            return ids
        if isinstance(data, list):
            for item in data:
                ids.append(int(item))
            return ids
    except Exception:
        pass
    for tok in re.findall(r"\d{5,}", text):
        ids.append(int(tok))
    return ids

# --- Backup & Restore Helpers ---
def _sign_backup_payload(payload_obj: dict) -> str:
    raw = json.dumps(payload_obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hmac.new(BACKUP_SIGNING_SECRET.encode("utf-8"), raw, hashlib.sha256).hexdigest()

def build_user_backup_package(user_id: int, expire_hours: int = DEFAULT_BACKUP_EXPIRE_HOURS) -> dict:
    now = time.time()
    expires_at = now + max(1, int(expire_hours)) * 3600
    stats = get_share_stats(user_id)
    payload = {
        "kind": "user_backup",
        "version": 1,
        "user_id": int(user_id),
        "created_at": now,
        "expires_at": expires_at,
        "session_string": user_sessions.get(user_id),
        "registered": user_id in registered_users,
        "banned": is_blacklisted(user_id),
        "trial_used": user_id in free_trial_used,
        "commission_balance": get_commission_balance(user_id),
        "has_vip_entry": user_id in vip_expires,
        "vip_expires": vip_expires.get(user_id),
        "vip_plan": user_vip_plans.get(user_id),
        "share_stats": {
            "groups": [int(g) for g in stats.get("groups", set())],
            "total_shares": int(stats.get("total_shares", 0)),
            "last_share_ts": stats.get("last_share_ts"),
        },
        "job_config": active_job_configs.get(user_id),
    }
    payload["sig"] = _sign_backup_payload({k: v for k, v in payload.items() if k != "sig"})
    return payload

def build_full_backup_package(expire_hours: int = DEFAULT_BACKUP_EXPIRE_HOURS) -> dict:
    now = time.time()
    expires_at = now + max(1, int(expire_hours)) * 3600
    serialized_stats = {}
    for uid, rec in user_share_stats.items():
        serialized_stats[str(uid)] = {
            "groups": [int(g) for g in rec.get("groups", set())],
            "total_shares": int(rec.get("total_shares", 0)),
            "last_share_ts": rec.get("last_share_ts"),
        }
    all_bl = sorted(int(u) for u in (blacklist_users | banned_users))
    payload = {
        "kind": "full_backup",
        "version": 1,
        "created_at": now,
        "expires_at": expires_at,
        "registration_open": bool(registration_open),
        "maintenance_mode": bool(maintenance_mode),
        "ram_guard_enabled": bool(ram_guard_enabled),
        "vip_plans": VIP_PLANS,
        "auto_join_groups": list(auto_join_groups),
        "known_users": sorted(int(u) for u in known_users),
        "registered_users": sorted(int(u) for u in registered_users),
        "banned_users": all_bl,
        "blacklist_users": all_bl,
        "free_trial_used": sorted(int(u) for u in free_trial_used),
        "pending_referrals": {str(k): int(v) for k, v in pending_referrals.items()},
        "referral_rewarded": sorted(int(u) for u in referral_rewarded),
        "user_commission_balance": {str(k): int(v) for k, v in user_commission_balance.items()},
        "referral_commission_history": list(referral_commission_history[-500:]),
        "withdraw_requests": dict(withdraw_requests),
        "user_sessions": {str(k): v for k, v in user_sessions.items()},
        "vip_expires": {str(k): v for k, v in vip_expires.items()},
        "user_vip_plans": {str(k): v for k, v in user_vip_plans.items()},
        "free_usage": {str(k): v for k, v in free_usage.items()},
        "user_share_stats": serialized_stats,
        "active_job_configs": {str(k): v for k, v in active_job_configs.items()},
    }
    payload["sig"] = _sign_backup_payload({k: v for k, v in payload.items() if k != "sig"})
    return payload

def verify_backup_package(data: dict, expected_kind: str, expected_user_id: int | None = None) -> tuple[bool, str]:
    if not isinstance(data, dict):
        return False, "❌ Backup ဖိုင် format မမှန်ပါ။"
    sig = data.get("sig")
    if not sig:
        return False, "❌ Signature မပါသော ဖိုင်ကို လက်မခံပါ။"
    unsigned = {k: v for k, v in data.items() if k != "sig"}
    if not hmac.compare_digest(str(sig), _sign_backup_payload(unsigned)):
        return False, "❌ Backup ဖိုင်ကို ပြင်ဆင်ထားသည် (Signature မကိုက်ညီပါ)။"
    if data.get("kind") != expected_kind:
        return False, f"❌ ဤနေရာတွင် `{expected_kind}` ဖိုင်သာ လက်ခံပါသည်။"
    if expected_kind == "user_backup" and expected_user_id is not None:
        if int(data.get("user_id", -1)) != int(expected_user_id):
            return False, "❌ ဤ Backup ဖိုင်သည် သင့် Account အတွက် မဟုတ်ပါ။"
    expires_at = float(data.get("expires_at", 0))
    if time.time() > expires_at:
        return False, "⚠️ **သင့်ရဲ့ဖိုင် သတ်မှတ်ချိန်ကျော်သွားပါပြီ။** Admin ထံ Backup အသစ် ပြန်တောင်းပါ။"
    return True, "OK"

def apply_user_backup_package(data: dict):
    uid = int(data["user_id"])
    known_users.add(uid)
    if data.get("session_string") and not is_blacklisted(uid):
        user_sessions[uid] = data["session_string"]
    if data.get("registered"):
        registered_users.add(uid)
    if data.get("banned") and not is_admin(uid):
        blacklist_users.add(uid)
        banned_users.add(uid)
    if data.get("trial_used"):
        free_trial_used.add(uid)
    if "commission_balance" in data:
        user_commission_balance[uid] = max(get_commission_balance(uid), int(data.get("commission_balance", 0)))
    if data.get("has_vip_entry"):
        vip_exp = data.get("vip_expires")
        if vip_exp is None or float(vip_exp) > time.time():
            vip_expires[uid] = vip_exp
    plan = data.get("vip_plan")
    if isinstance(plan, dict):
        exp = plan.get("expires_at")
        if exp is None or float(exp) > time.time():
            user_vip_plans[uid] = plan
    stats = data.get("share_stats") or {}
    user_share_stats[uid] = {
        "groups": {int(g) for g in stats.get("groups", [])},
        "total_shares": int(stats.get("total_shares", 0)),
        "last_share_ts": stats.get("last_share_ts"),
    }
    if isinstance(data.get("job_config"), dict):
        active_job_configs[uid] = data["job_config"]

def apply_full_backup_package(data: dict):
    global registration_open, maintenance_mode, ram_guard_enabled
    registration_open = bool(data.get("registration_open", registration_open))
    maintenance_mode = bool(data.get("maintenance_mode", maintenance_mode))
    ram_guard_enabled = bool(data.get("ram_guard_enabled", ram_guard_enabled))
    plans = data.get("vip_plans") or {}
    for k, v in plans.items():
        if k in VIP_PLANS and isinstance(v, dict) and "price_num" in v:
            set_vip_plan_price(k, int(v["price_num"]))
    for g in data.get("auto_join_groups", []):
        gn = normalize_group_target(g)
        if gn and gn not in auto_join_groups:
            auto_join_groups.append(gn)
    for u in data.get("known_users", []):
        known_users.add(int(u))
    for u in data.get("registered_users", []):
        registered_users.add(int(u))
    blacklist_users.clear()
    banned_users.clear()
    for u in (data.get("blacklist_users") or data.get("banned_users") or []):
        uid = int(u)
        if not is_admin(uid):
            blacklist_users.add(uid)
            banned_users.add(uid)
    for u in data.get("free_trial_used", []):
        free_trial_used.add(int(u))
    for k, v in (data.get("pending_referrals") or {}).items():
        pending_referrals[int(k)] = int(v)
    for u in data.get("referral_rewarded", []):
        referral_rewarded.add(int(u))
    for k, v in (data.get("user_commission_balance") or {}).items():
        user_commission_balance[int(k)] = int(v)
    if isinstance(data.get("referral_commission_history"), list):
        referral_commission_history[:] = data["referral_commission_history"]
    if isinstance(data.get("withdraw_requests"), dict):
        withdraw_requests.update(data["withdraw_requests"])
    for k, v in (data.get("user_sessions") or {}).items():
        uid = int(k)
        if v and not is_blacklisted(uid):
            user_sessions[uid] = v
    now = time.time()
    for k, v in (data.get("vip_expires") or {}).items():
        uid = int(k)
        if v is None or float(v) > now:
            vip_expires[uid] = v
    for k, v in (data.get("user_vip_plans") or {}).items():
        uid = int(k)
        if isinstance(v, dict):
            exp = v.get("expires_at")
            if exp is None or float(exp) > now:
                user_vip_plans[uid] = v
    for k, v in (data.get("free_usage") or {}).items():
        if isinstance(v, dict):
            free_usage[int(k)] = v
    for k, v in (data.get("user_share_stats") or {}).items():
        if isinstance(v, dict):
            user_share_stats[int(k)] = {
                "groups": {int(g) for g in v.get("groups", [])},
                "total_shares": int(v.get("total_shares", 0)),
                "last_share_ts": v.get("last_share_ts"),
            }
    for k, v in (data.get("active_job_configs") or {}).items():
        if isinstance(v, dict):
            active_job_configs[int(k)] = v

async def save_snapshot_to_storage(expire_hours: int = 48):
    if not STORAGE_CHANNEL:
        return
    try:
        pkg = build_full_backup_package(expire_hours=expire_hours)
        bio = io.BytesIO(json.dumps(pkg, ensure_ascii=False).encode("utf-8"))
        bio.name = f"snapshot_{int(time.time())}.json"
        await bot.send_document(STORAGE_CHANNEL, document=bio, caption="#AUTO_SNAPSHOT")
    except Exception:
        pass

async def save_job_config_to_storage(user_id: int, cfg: dict):
    active_job_configs[user_id] = dict(cfg)
    if not STORAGE_CHANNEL:
        return
    try:
        payload = json.dumps(cfg, ensure_ascii=False)
        await bot.send_message(STORAGE_CHANNEL, f"#JOB_{user_id}\n{payload}")
    except Exception:
        pass

async def disable_saved_job(user_id: int):
    cfg = active_job_configs.get(user_id)
    if cfg is not None:
        updated = dict(cfg)
        updated["enabled"] = False
        await save_job_config_to_storage(user_id, updated)

async def cleanup_free_user_runtime(user_id: int, notify_user: bool = True):
    await cancel_user_schedule(user_id)
    auto_tasks.pop(user_id, None)

    st = user_states.pop(user_id, None)
    temp_c = st.get("client") if isinstance(st, dict) else None
    if temp_c:
        try:
            await temp_c.disconnect()
        except Exception:
            pass

    joined_by_user.pop(user_id, None)
    join_check_cache.pop(user_id, None)
    await disable_saved_job(user_id)

    photo_file = f"ad_{user_id}.jpg"
    if os.path.exists(photo_file):
        try:
            os.remove(photo_file)
        except Exception:
            pass

    gc.collect()

    if notify_user:
        try:
            await bot.send_message(
                user_id,
                "⏳ **သင့်အကောင့် ဒီနေ့အတွက် Free ပြည့်သွားပါပြီ။**\n"
                "🧹 **သင်နဲ့ပတ်သက်တာတွေ ရှင်းလင်းပြီးပါပြီ။** (RAM ပေါ့စေရန် Clean လုပ်ပြီးပါပြီ)\n\n"
                "ဆက်လက်အသုံးပြုလိုပါက `💎 VIP ဝယ်ယူရန်` မှ VIP ဝယ်ယူနိုင်ပါသည်။",
                reply_markup=get_main_keyboard(user_id),
            )
        except Exception:
            pass

def is_user_allowed_registration(user_id: int) -> bool:
    if is_blacklisted(user_id):
        return False
    if is_admin(user_id):
        return True
    if registration_open:
        return True
    return user_id in registered_users or user_id in user_sessions or is_vip(user_id)

def parse_channel_post_link(raw_text: str) -> tuple[int | str, int] | None:
    m = re.search(
        r"https?://(?:t\.me|telegram\.me|telegram\.dog)/(?:c/(\d+)|([A-Za-z0-9_]{4,}))/(?:s/)?(\d+)",
        raw_text.strip(),
        flags=re.IGNORECASE,
    )
    if not m:
        return None
    msg_id = int(m.group(3))
    if m.group(1):
        return (int(f"-100{m.group(1)}"), msg_id)
    return (m.group(2), msg_id)

def extract_group_targets(raw_text: str) -> list[str]:
    found = []
    for m in re.finditer(r"https?://(?:t\.me|telegram\.me|telegram\.dog)/([^\s]+)", raw_text, flags=re.IGNORECASE):
        chunk = m.group(1)
        parts = re.split(r"https?://(?:t\.me|telegram\.me|telegram\.dog)/", chunk, flags=re.IGNORECASE)
        for p in parts:
            key = normalize_group_target(p)
            if key and key not in found:
                found.append(key)

    if not found:
        for tok in re.findall(r"@?[A-Za-z0-9_]{4,}", raw_text):
            key = normalize_group_target(tok)
            if key and key not in found:
                found.append(key)
    return found

def normalize_group_target(raw: str) -> str:
    s = raw.strip()
    s = re.sub(r"^https?://(t\.me|telegram\.me|telegram\.dog)/", "", s, flags=re.IGNORECASE)
    s = s.split("?")[0].strip("/")
    if s.startswith("+") or s.lower().startswith("joinchat/"):
        return s
    return s.lstrip("@")

def format_tier_badge(user_id: int) -> str:
    info = get_user_tier_info(user_id)
    if is_admin(user_id):
        return "💎 VIP (Admin)"
    return f"💎 {info['label']}" if is_vip(user_id) else "🆓 Free"

async def send_share_log(user_id: int, chat_title: str, chat_id: int, mode_label: str):
    if not LOG_CHANNEL:
        return

    tier_badge = format_tier_badge(user_id)
    stats = get_share_stats(user_id)
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    gp_display = f"{chat_title} (`{chat_id}`)" if chat_title else f"`{chat_id}`"

    log_text = (
        "📤 **AUTO-POST SHARE LOG**\n"
        f"• **User:** `{user_id}`\n"
        f"• **Tier:** {tier_badge}\n"
        f"• **Group:** {gp_display}\n"
        f"• **Type:** {mode_label}\n"
        f"• **User Stats:** `{len(stats['groups'])}` GPs · `{stats['total_shares']}` shares\n"
        f"• **Time:** `{now_str}`"
    )
    await send_channel_event(log_text)

def get_join_channel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📢 Channel Join ရန်", url=REQUIRED_CHANNEL_URL)],
        [InlineKeyboardButton("✅ Join ပြီးပါပြီ (စစ်ဆေးမည်)", callback_data="check_required_join")],
    ])

async def ensure_joined_required_channel(user_id: int, force_refresh: bool = False) -> bool:
    if is_admin(user_id) or not REQUIRED_CHANNEL:
        return True
    now = time.monotonic()
    cached = join_check_cache.get(user_id)
    if not force_refresh and cached and (now - cached[0]) < JOIN_CHECK_TTL_SECONDS:
        return cached[1]
    try:
        member = await bot.get_chat_member(REQUIRED_CHANNEL, user_id)
        status_name = getattr(member.status, "name", str(member.status)).upper()
        joined = status_name not in ("LEFT", "BANNED", "RESTRICTED_LEFT", "KICKED")
    except Exception:
        joined = False
    join_check_cache[user_id] = (now, joined)
    return joined

async def require_channel_or_block_message(message, force_refresh: bool = False) -> bool:
    user_id = message.from_user.id
    if is_admin(user_id):
        return True
    if await ensure_joined_required_channel(user_id, force_refresh=force_refresh):
        return True
    await message.reply_text(
        "📢 **Bot ကို အသုံးပြုရန် Channel ကို အရင် Join ပေးပါ။**\n\n"
        f"👉 {REQUIRED_CHANNEL_URL}\n\n"
        "Join ပြီးပါက `✅ Join ပြီးပါပြီ (စစ်ဆေးမည်)` ကို နှိပ်ပါ။",
        reply_markup=get_join_channel_keyboard(),
    )
    return False

def cleanup_expired_vip() -> list[int]:
    now = time.time()
    expired = []
    for uid, exp in list(vip_expires.items()):
        if exp is not None and exp <= now:
            vip_expires.pop(uid, None)
            user_vip_plans.pop(uid, None)
            expired.append(uid)
            task = auto_tasks.pop(uid, None)
            if task:
                task.cancel()
    return expired

def is_vip(user_id: int) -> bool:
    if is_admin(user_id):
        return True
    exp = vip_expires.get(user_id)
    if exp is None:
        return False
    if exp <= time.time():
        vip_expires.pop(user_id, None)
        user_vip_plans.pop(user_id, None)
        task = auto_tasks.pop(user_id, None)
        if task:
            task.cancel()
        return False
    return True

def get_free_usage(user_id: int) -> dict:
    now = time.time()
    rec = free_usage.get(user_id)
    if not rec or (now - rec["window_start"]) >= 86400:
        rec = {"window_start": now, "used_seconds": 0.0}
        free_usage[user_id] = rec
    return rec

def free_remaining_seconds(user_id: int) -> float:
    rec = get_free_usage(user_id)
    return max(0.0, FREE_DAILY_SECONDS - rec["used_seconds"])

def format_free_remaining(user_id: int) -> str:
    rem = free_remaining_seconds(user_id)
    hours = int(rem // 3600)
    mins = int((rem % 3600) // 60)
    return f"{hours}h {mins}m left today (Max {FREE_MAX_GROUPS} GPs · 5m delay)"

def format_vip_remaining(user_id: int) -> str:
    if is_admin(user_id):
        return "♾️ Lifetime (Admin · VIP Max)"
    exp = vip_expires.get(user_id)
    if not exp:
        return f"🆓 Free User ({format_free_remaining(user_id)})"
    rem = exp - time.time()
    if rem <= 0:
        return f"❌ VIP Expired · Free ({format_free_remaining(user_id)})"
    days = int(rem // 86400)
    hours = int((rem % 86400) // 3600)
    exp_str = datetime.fromtimestamp(exp, tz=timezone.utc).strftime("%Y-%m-%d")
    tier_info = get_user_tier_info(user_id)
    cap_txt = "Unlimited" if tier_info["max_groups"] is None else f"{tier_info['max_groups']} GPs"
    return f"✅ {tier_info['label']} ({cap_txt} · {days}d {hours}h left · exp {exp_str} UTC)"

def build_plan_comparison_text() -> str:
    p7 = VIP_PLANS["7d"]["price_num"]
    p14 = VIP_PLANS["14d"]["price_num"]
    p30 = VIP_PLANS["30d"]["price_num"]
    return (
        "⚖️ **Free vs VIP ကွာခြားချက်**\n"
        f"• **🆓 Free User:** Group `{FREE_MAX_GROUPS}` ခု · တစ်ရက် `2` နာရီ · `5` မိနစ်ခြား\n"
        "• **💎 VIP Lite:** Group `20` ခု · **VIP Pro:** Group `60` ခု · **VIP Max:** Unlimited\n"
        "• **⏱️ VIP Loop:** သက်တမ်းရှိသမျှ Continuous loop · `1` မိနစ်ခြား\n"
        f"• **🎁 Referral:** ဖိတ်ခေါ်သူ VIP ဝယ်ရင် **10% Commission** (Min Withdraw `{MIN_WITHDRAW_MMK:,}` MMK · Commission ဖြင့် VIP ဝယ်နိုင်)\n"
        f"• **💰 VIP Packages:** 7d (`{p7:,}`) / 14d (`{p14:,}`) / 30d (`{p30:,}` MMK)"
    )

def set_vip(user_id: int, days: float, tier: str = "pro"):
    now = time.time()
    current_exp = vip_expires.get(user_id)
    base = current_exp if (current_exp is not None and current_exp > now) else now
    exp = base + (days * 86400)
    vip_expires[user_id] = exp
    t_key = tier.lower() if tier.lower() in VIP_TIERS else "pro"
    user_vip_plans[user_id] = {"tier": t_key, "expires_at": exp}
    known_users.add(user_id)
    registered_users.add(user_id)

def get_counts():
    cleanup_expired_vip()
    all_users = known_users | set(vip_expires.keys()) | set(user_sessions.keys()) | set(free_usage.keys())
    vip_set = {uid for uid in all_users if is_vip(uid)}
    free_set = all_users - vip_set
    return len(all_users), len(vip_set), len(free_set), vip_set

def get_main_keyboard(user_id: int) -> ReplyKeyboardMarkup:
    user_row_3 = [KeyboardButton("💎 VIP ဝယ်ယူရန်"), KeyboardButton("🔗 Refer Link")]
    if not is_vip(user_id) and (user_id not in free_trial_used):
        user_row_3.append(KeyboardButton("⏳ 1h VIP Trial"))

    rows = [
        [KeyboardButton("🔑 Account Login"), KeyboardButton("📊 ကျွန်ုပ်၏ အခြေအနေ")],
        [KeyboardButton("🚀 Auto-Post စတင်မည်"), KeyboardButton("🛑 ရပ်တန့်မည်")],
        user_row_3,
        [KeyboardButton("💸 Withdraw"), KeyboardButton("📦 Backup Restore")],
    ]
    if is_admin(user_id):
        rows.append([KeyboardButton("🛠️ Admin Dashboard"), KeyboardButton("🛑 Stop All Auto-Post")])
        rows.append([KeyboardButton("📥 DL Blacklist"), KeyboardButton("📤 UL Blacklist")])
        rows.append([KeyboardButton("📦 Backup Notify"), KeyboardButton("🗄️ Full Backup")])
        rows.append([KeyboardButton("📢 Broadcast"), KeyboardButton("🔧 Maintenance Mode")])
        rows.append([KeyboardButton("🔐 Reg Gate"), KeyboardButton("🛡️ RAM Guard")])
        rows.append([KeyboardButton("💰 VIP Prices"), KeyboardButton("🚫 Ban / Unban")])
        rows.append([KeyboardButton("➕ Add VIP"), KeyboardButton("➖ Del VIP")])
        rows.append([KeyboardButton("➕ Add Group"), KeyboardButton("➖ Del Group")])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)

def get_photo_step_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [KeyboardButton("⏭️ ပုံမထည့်ဘူး")],
            [KeyboardButton("⬅️ ပင်မမီနူးသို့")],
        ],
        resize_keyboard=True,
    )

def get_schedule_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [KeyboardButton("⚡ ချက်ချင်းစတင်မည်"), KeyboardButton("⏰ Schedule ထည့်မည်")],
            [KeyboardButton("⬅️ ပင်မမီနူးသို့")],
        ],
        resize_keyboard=True,
    )

def get_vip_plan_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [
                KeyboardButton(f"💎 7 Days - {VIP_PLANS['7d']['price']}"),
                KeyboardButton(f"💎 14 Days - {VIP_PLANS['14d']['price']}"),
            ],
            [KeyboardButton(f"💎 30 Days - {VIP_PLANS['30d']['price']}")],
            [KeyboardButton(f"💳 Commission ဖြင့် 7d ({VIP_PLANS['7d']['price_num']:,})")],
            [KeyboardButton(f"💳 Commission ဖြင့် 14d ({VIP_PLANS['14d']['price_num']:,})")],
            [KeyboardButton(f"💳 Commission ဖြင့် 30d ({VIP_PLANS['30d']['price_num']:,})")],
            [KeyboardButton("⬅️ ပင်မမီနူးသို့")],
        ],
        resize_keyboard=True,
    )

def get_ram_mb_float() -> float | None:
    try:
        with open("/proc/self/status", "r", encoding="utf-8") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024.0
    except Exception:
        return None
    return None

def get_ram_mb() -> str:
    val = get_ram_mb_float()
    return f"{val:.1f} MB" if val is not None else "N/A"

async def wait_for_ram_slot(user_id: int, timeout_sec: int = 180) -> bool:
    if not ram_guard_enabled:
        return True
    deadline = time.monotonic() + timeout_sec
    notified = False
    while True:
        if not ram_guard_enabled:
            return True
        rss = get_ram_mb_float()
        if rss is None or rss < RAM_SOFT_LIMIT_MB:
            return True
        if not notified:
            notified = True
            try:
                await bot.send_message(
                    user_id,
                    f"⏳ Server RAM (`{rss:.1f} MB` / `{RAM_SOFT_LIMIT_MB:.0f} MB`) ပြည့်နေသဖြင့် Queue ထဲ ခဏစောင့်နေပါသည်...",
                )
            except Exception:
                pass
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(10)

def build_admin_dashboard() -> str:
    total_users, vip_count, free_count, vip_set = get_counts()
    pending_count = sum(1 for p in pending_payments.values() if p["status"] == "pending")
    pending_wd = sum(1 for w in withdraw_requests.values() if w["status"] == "pending")
    total_comm = sum(int(v) for v in user_commission_balance.values())
    total_network_shares = sum(rec.get("total_shares", 0) for rec in user_share_stats.values())
    unused_notis = sum(1 for r in received_payments.values() if r.get("status") == "unused")
    bl_set = blacklist_users | banned_users

    active_ids = list(auto_tasks.keys())
    active_preview = ", ".join(f"`{uid}`" for uid in active_ids[:15]) if active_ids else "မရှိပါ"
    if len(active_ids) > 15:
        active_preview += f" (+{len(active_ids) - 15} more)"

    vip_items = []
    for uid in sorted(vip_set)[:12]:
        if is_admin(uid):
            vip_items.append(f"`{uid}`(Admin)")
        else:
            exp = vip_expires.get(uid)
            days_left = max(0, int(((exp or 0) - time.time()) // 86400))
            t_key = (user_vip_plans.get(uid) or {}).get("tier", "pro")
            vip_items.append(f"`{uid}`({t_key},{days_left}d)")
    vip_preview = ", ".join(vip_items) if vip_items else "မရှိပါ"
    if len(vip_set) > 12:
        vip_preview += f" (+{len(vip_set) - 12} more)"

    maint_status = "🔴 ON (Maintenance)" if maintenance_mode else "🟢 OFF (Normal)"
    reg_status = "🟢 OPEN" if registration_open else "🔴 CLOSED (Admin Allowlist)"
    guard_status = f"🟢 ON ({RAM_SOFT_LIMIT_MB:.0f} MB)" if ram_guard_enabled else "🔴 OFF"
    prices_str = (
        f"7d: `{VIP_PLANS['7d']['price_num']:,}` | "
        f"14d: `{VIP_PLANS['14d']['price_num']:,}` | "
        f"30d: `{VIP_PLANS['30d']['price_num']:,}` MMK"
    )

    return (
        "╭──────────────────────────╮\n"
        "│   🛠️ **ADMIN DASHBOARD**   │\n"
        "╰──────────────────────────╯\n\n"
        f"🔧 **Maintenance:** {maint_status}\n"
        f"🔐 **Register Gate:** {reg_status}\n"
        f"🛡️ **RAM Guard:** {guard_status}\n"
        f"♻️ **Auto-Restart:** `{AUTO_RESTART_SECONDS // 3600}h`\n"
        f"⛔ **Blacklist / Banned:** `{len(bl_set)}`\n"
        f"💰 **Commission Pool:** `{total_comm:,} MMK`\n"
        f"💸 **Pending Withdraws:** `{pending_wd}`\n"
        f"🧾 **Unused Pay Notis:** `{unused_notis}` / `{len(received_payments)}`\n"
        f"🎁 **Referral Rewards:** `{len(referral_rewarded)}`\n"
        f"⏳ **Trials Used:** `{len(free_trial_used)}`\n"
        f"🧾 **Pending Receipts:** `{pending_count}`\n"
        f"💰 **VIP Prices:** {prices_str}\n"
        f"👥 **Total Users:** `{total_users}`\n"
        f"👑 **VIP Users:** `{vip_count}`\n"
        f"🆓 **Free Users:** `{free_count}`\n"
        f"🔑 **Saved Sessions:** `{len(user_sessions)}`\n"
        f"📌 **Auto-Join Groups:** `{len(auto_join_groups)}`\n"
        f"⏰ **Scheduled Queues:** `{len(scheduled_tasks)}`\n"
        f"🚀 **Active Workers:** `{len(auto_tasks)} / {MAX_ACTIVE_WORKERS}`\n"
        f"📤 **Total Shares:** `{total_network_shares}`\n"
        f"💾 **RAM Usage (RSS):** `{get_ram_mb()}`\n\n"
        f"🟢 **Running IDs:** {active_preview}\n"
        f"💎 **VIP (Tier, Days):** {vip_preview}\n\n"
        "💡 *Commands:* `/dlblacklist`, `/ulblacklist`, `/backupnotify [hr]`, `/fullbackup [hr]`, `/restorefull`, `/addvip <id> [days] [lite|pro|max]`, `/settier <id> <lite|pro|max>`, `/registergate <open|close>`, `/allowreg <id>`, `/revokereg <id>`, `/ramguard <on|off>`, `/clearram`, `/setprice <7d|14d|30d> <mmk>`, `/ban <id>`, `/unban <id>`, `/delvip <id>`, `/GroupAdd <link>`, `/delgroup <link>`, `/groups`, `/stopall`, `/broadcast <msg>`, `/maintenance <on|off>`, `/stats`"
    )

async def join_missing_groups_with_client(user_id: int, app: Client, targets: list[str] | None = None):
    group_list = targets if targets is not None else list(auto_join_groups)
    if not group_list:
        return

    done_set = joined_by_user.setdefault(user_id, set())
    async with join_lock:
        for raw_target in group_list:
            target = normalize_group_target(raw_target)
            if not target or target in done_set:
                continue
            try:
                await app.join_chat(target)
                done_set.add(target)
                await asyncio.sleep(10)
            except UserAlreadyParticipant:
                done_set.add(target)
            except FloodWait as e:
                await asyncio.sleep(min(e.value + 5, 120))
            except Exception:
                pass

async def join_groups_for_all_saved_sessions(targets: list[str]):
    if not user_sessions or not targets:
        return
    for uid, ses_str in list(user_sessions.items()):
        if is_banned(uid):
            continue
        async with join_sem:
            temp_app = Client(
                f"joiner_{uid}",
                api_id=API_ID,
                api_hash=API_HASH,
                session_string=ses_str,
                in_memory=True,
                no_updates=True,
            )
            try:
                await temp_app.start()
                await join_missing_groups_with_client(uid, temp_app, targets=targets)
            except Exception:
                pass
            finally:
                try:
                    await temp_app.stop()
                except Exception:
                    pass
                await asyncio.sleep(3)

async def restore_from_storage_channel():
    global ram_guard_enabled, registration_open
    if not STORAGE_CHANNEL:
        return

    restored_sessions = 0
    deleted_sessions = set()
    events = []
    tier_events = []
    group_events = []
    price_events = []
    ban_events = []
    guard_events = []
    reg_gate_events = []
    job_events = []
    comm_events = []
    claimed_txs = set()
    recorded_pay_events = []

    try:
        async for msg in bot.get_chat_history(STORAGE_CHANNEL, limit=1500):
            txt = msg.text or msg.caption or ""
            ts = msg.date.timestamp() if msg.date else time.time()

            parsed_noti = parse_pay_notification(txt)
            if parsed_noti:
                recorded_pay_events.append((ts, parsed_noti))

            for m_rec in re.finditer(r"#PAY_RECORDED_([A-Za-z0-9_-]+)_(\d+)", txt):
                tx_id = m_rec.group(1).upper()
                amt = int(m_rec.group(2))
                recorded_pay_events.append((ts, {"tx_id": tx_id, "amount": amt, "provider": "STORED", "raw_text": txt}))

            for m_clm in re.finditer(r"#PAY_CLAIMED_([A-Za-z0-9_-]+)_(\d+)", txt):
                claimed_txs.add(m_clm.group(1).upper())

            for m_del_ses in re.finditer(r"#SESSION_DEL_(\d+)", txt):
                deleted_sessions.add(int(m_del_ses.group(1)))

            m_ses = re.search(r"#SESSION_(\d+)\s*\n?`?([A-Za-z0-9+/=_-]+)`?", txt)
            if m_ses:
                uid = int(m_ses.group(1))
                ses_str = m_ses.group(2).strip()
                if uid not in deleted_sessions and uid not in user_sessions and ses_str:
                    user_sessions[uid] = ses_str
                    registered_users.add(uid)
                    known_users.add(uid)
                    restored_sessions += 1

            for m_trial in re.finditer(r"#TRIAL_USED_(\d+)", txt):
                free_trial_used.add(int(m_trial.group(1)))

            for m_ref in re.finditer(r"#REF_REWARD_(\d+)_(\d+)", txt):
                pending_referrals[int(m_ref.group(2))] = int(m_ref.group(1))
                referral_rewarded.add(int(m_ref.group(2)))

            for m_comm in re.finditer(r"#REF_COMM_(\d+)_(\d+)_(\d+)", txt):
                comm_events.append((ts, int(m_comm.group(1)), int(m_comm.group(2)), int(m_comm.group(3))))

            m_reg_allow = re.search(r"#REG_ALLOW_(\d+)", txt)
            if m_reg_allow:
                registered_users.add(int(m_reg_allow.group(1)))
            m_reg_revoke = re.search(r"#REG_REVOKE_(\d+)", txt)
            if m_reg_revoke:
                registered_users.discard(int(m_reg_revoke.group(1)))

            m_reg_gate = re.search(r"#REG_GATE_(OPEN|CLOSE)", txt, flags=re.IGNORECASE)
            if m_reg_gate:
                reg_gate_events.append((ts, m_reg_gate.group(1).upper() == "OPEN"))

            m_job = re.search(r"#JOB_(\d+)\s*\n(\{.*\})", txt, flags=re.DOTALL)
            if m_job:
                uid = int(m_job.group(1))
                try:
                    cfg_data = json.loads(m_job.group(2))
                    if isinstance(cfg_data, dict):
                        job_events.append((ts, uid, cfg_data))
                except Exception:
                    pass

            m_tier = re.search(r"#VIP_TIER_(\d+)_(lite|pro|max)", txt, flags=re.IGNORECASE)
            if m_tier:
                tier_events.append((ts, int(m_tier.group(1)), m_tier.group(2).lower()))

            m_add_days = re.search(r"#VIP_ADD_(\d+)_(\d+)D", txt)
            if m_add_days:
                events.append((ts, "add", int(m_add_days.group(1)), int(m_add_days.group(2))))
                continue

            m_add = re.search(r"#VIP_ADD_(\d+)(?!_\d+D)", txt)
            if m_add:
                events.append((ts, "add", int(m_add.group(1)), DEFAULT_VIP_DAYS))
                continue

            m_del = re.search(r"#VIP_DEL_(\d+)", txt)
            if m_del:
                events.append((ts, "del", int(m_del.group(1)), 0))

            m_g_add = re.search(r"#AUTOGROUP_ADD_(\S+)", txt)
            if m_g_add:
                group_events.append((ts, "add", normalize_group_target(m_g_add.group(1))))
                continue

            m_g_del = re.search(r"#AUTOGROUP_DEL_(\S+)", txt)
            if m_g_del:
                group_events.append((ts, "del", normalize_group_target(m_g_del.group(1))))

            m_price = re.search(r"#VIP_PRICE_(7d|14d|30d)_(\d+)", txt, flags=re.IGNORECASE)
            if m_price:
                price_events.append((ts, m_price.group(1).lower(), int(m_price.group(2))))

            for m_bl in re.finditer(r"#BLACKLIST_ADD_(\d+)", txt):
                ban_events.append((ts, "ban", int(m_bl.group(1))))
            for m_bl_del in re.finditer(r"#BLACKLIST_DEL_(\d+)", txt):
                ban_events.append((ts, "unban", int(m_bl_del.group(1))))

            m_ban = re.search(r"#BAN_USER_(\d+)", txt)
            if m_ban:
                ban_events.append((ts, "ban", int(m_ban.group(1))))
            m_unban = re.search(r"#UNBAN_USER_(\d+)", txt)
            if m_unban:
                ban_events.append((ts, "unban", int(m_unban.group(1))))

            m_guard = re.search(r"#RAM_GUARD_(ON|OFF)", txt, flags=re.IGNORECASE)
            if m_guard:
                guard_events.append((ts, m_guard.group(1).upper() == "ON"))

        recorded_pay_events.sort(key=lambda x: x[0])
        for ts, p in recorded_pay_events:
            tx_id = p["tx_id"]
            if tx_id not in received_payments:
                received_payments[tx_id] = {
                    "amount": int(p["amount"]),
                    "provider": p.get("provider", "UNKNOWN"),
                    "raw_text": p.get("raw_text", ""),
                    "status": "claimed" if tx_id in claimed_txs else "unused",
                    "claimed_by": None,
                    "ts": ts,
                }

        events.sort(key=lambda x: x[0])
        now = time.time()
        for ts, kind, uid, days in events:
            if ADMIN_ID and uid == ADMIN_ID:
                vip_expires[uid] = None
                user_vip_plans[uid] = {"tier": "max", "expires_at": None}
                known_users.add(uid)
                registered_users.add(uid)
                continue
            if kind == "add":
                exp = ts + (days * 86400)
                if exp > now:
                    prev = vip_expires.get(uid)
                    if prev is None or exp > prev:
                        vip_expires[uid] = exp
                        cur_tier = (user_vip_plans.get(uid) or {}).get("tier", "pro")
                        user_vip_plans[uid] = {"tier": cur_tier, "expires_at": exp}
                    known_users.add(uid)
                    registered_users.add(uid)
            elif kind == "del":
                prev = vip_expires.get(uid)
                if prev is not None and prev <= ts + (DEFAULT_VIP_DAYS * 86400):
                    vip_expires.pop(uid, None)
                    user_vip_plans.pop(uid, None)

        comm_events.sort(key=lambda x: x[0])
        for ts, ref_id, inv_id, amt in comm_events:
            pending_referrals[inv_id] = ref_id
            user_commission_balance[ref_id] = get_commission_balance(ref_id) + amt

        tier_events.sort(key=lambda x: x[0])
        for _, uid, t_key in tier_events:
            if uid in vip_expires:
                user_vip_plans[uid] = {"tier": t_key, "expires_at": vip_expires[uid]}

        group_events.sort(key=lambda x: x[0])
        g_set = set(auto_join_groups)
        for _, kind, g_key in group_events:
            if not g_key:
                continue
            if kind == "add":
                g_set.add(g_key)
            elif kind == "del":
                g_set.discard(g_key)
        auto_join_groups[:] = list(g_set)

        price_events.sort(key=lambda x: x[0])
        for _, p_key, p_val in price_events:
            if p_key in VIP_PLANS and p_val > 0:
                set_vip_plan_price(p_key, p_val)

        ban_events.sort(key=lambda x: x[0])
        for _, kind, uid in ban_events:
            if ADMIN_ID and uid == ADMIN_ID:
                continue
            if kind == "ban":
                blacklist_users.add(uid)
                banned_users.add(uid)
                user_sessions.pop(uid, None)
            elif kind == "unban":
                blacklist_users.discard(uid)
                banned_users.discard(uid)

        if guard_events:
            guard_events.sort(key=lambda x: x[0])
            ram_guard_enabled = guard_events[-1][1]

        if reg_gate_events:
            reg_gate_events.sort(key=lambda x: x[0])
            registration_open = reg_gate_events[-1][1]

        job_events.sort(key=lambda x: x[0])
        for _, uid, cfg_data in job_events:
            active_job_configs[uid] = cfg_data

        restored_vips = sum(1 for uid in vip_expires if uid != ADMIN_ID and is_vip(uid))
        print(
            f"♻️ Restored from storage: {restored_sessions} sessions, "
            f"{restored_vips} active VIPs, {len(auto_join_groups)} auto-join groups, "
            f"{len(blacklist_users | banned_users)} blacklisted, {len(active_job_configs)} jobs, "
            f"{len(received_payments)} pay notis, reg_open={registration_open}, ram_guard={ram_guard_enabled}"
        )
    except Exception as e:
        print(f"⚠️ Storage restore skipped/failed: {e}")

# --- Storage Channel Payment Notification Listener ---
@bot.on_message(filters.chat(STORAGE_CHANNEL) & (filters.text | filters.caption))
async def handle_storage_pay_notifications(client, message):
    txt = message.text or message.caption or ""
    parsed = parse_pay_notification(txt)
    if not parsed:
        return
    added = await record_received_payment(parsed, persist=True)
    if added and ADMIN_ID:
        try:
            await bot.send_message(
                ADMIN_ID,
                f"🔔 **Payment Noti Recorded**\n"
                f"• Provider: `{parsed['provider']}`\n"
                f"• Amount: **{format_mmk(parsed['amount'])}**\n"
                f"• TX/Ref: `{parsed['tx_id']}`",
            )
        except Exception:
            pass

async def auto_resume_saved_jobs():
    if maintenance_mode or not user_sessions or not active_job_configs:
        return

    candidates = [
        uid for uid, cfg in active_job_configs.items()
        if cfg.get("enabled") and uid in user_sessions and not is_banned(uid)
    ]
    candidates.sort(key=lambda uid: (0 if is_vip(uid) else 1, uid))

    resumed = 0
    for uid in candidates:
        if len(auto_tasks) >= MAX_ACTIVE_WORKERS:
            break
        if uid in auto_tasks:
            continue
        if not is_vip(uid) and free_remaining_seconds(uid) <= 0:
            continue

        cfg = active_job_configs[uid]
        fwd = cfg.get("forward_source")
        fwd_tuple = (fwd[0], int(fwd[1])) if isinstance(fwd, (list, tuple)) and len(fwd) == 2 else None

        task = asyncio.create_task(
            auto_post_worker(
                uid,
                user_sessions[uid],
                cfg.get("ad_text", ""),
                cfg.get("photo_file_id"),
                fwd_tuple,
            )
        )
        auto_tasks[uid] = task
        resumed += 1
        await asyncio.sleep(3)

    if resumed and ADMIN_ID:
        try:
            await bot.send_message(
                ADMIN_ID,
                f"♻️ **Auto-Resume Complete:** Storage Channel မှ `{resumed}` ခု ပြန်လည်စတင်ပြီးပါပြီ။",
            )
        except Exception:
            pass

async def stop_all_workers(mark_disabled: bool = False) -> int:
    tasks = list(auto_tasks.items())
    count = len(tasks)
    for user_id, task in tasks:
        task.cancel()
        auto_tasks.pop(user_id, None)
        if mark_disabled:
            await disable_saved_job(user_id)
    if tasks:
        await asyncio.gather(*(t for _, t in tasks), return_exceptions=True)
    return count

async def cancel_user_schedule(user_id: int):
    st = scheduled_tasks.pop(user_id, None)
    scheduled_meta.pop(user_id, None)
    if st:
        st.cancel()

async def ban_user(target_id: int) -> bool:
    return await add_to_blacklist(target_id, reason="admin_ban")

async def unban_user(target_id: int):
    await remove_from_blacklist(target_id)

async def send_broadcast(text: str, status_message=None):
    all_users = known_users | set(vip_expires.keys()) | set(user_sessions.keys()) | set(free_usage.keys())
    targets = sorted((all_users - ({ADMIN_ID} if ADMIN_ID else set())) - (blacklist_users | banned_users))
    if not targets:
        if status_message:
            await status_message.edit_text("ℹ️ Broadcast ပို့ရန် User မရှိသေးပါ။")
        return

    sent = 0
    failed = 0
    for idx, uid in enumerate(targets, start=1):
        try:
            await bot.send_message(uid, f"📢 **ကြေညာချက်**\n\n{text}")
            sent += 1
            await asyncio.sleep(0.08)
        except FloodWait as e:
            await asyncio.sleep(e.value + 2)
            try:
                await bot.send_message(uid, f"📢 **ကြေညာချက်**\n\n{text}")
                sent += 1
            except Exception:
                failed += 1
        except Exception:
            failed += 1

        if status_message and idx % 20 == 0:
            try:
                await status_message.edit_text(f"📢 Broadcast ပို့နေသည်... `{idx}/{len(targets)}`")
            except Exception:
                pass

    if status_message:
        await status_message.edit_text(
            f"✅ **Broadcast ပြီးပါပြီ!**\n\n"
            f"• Sent: `{sent}`\n"
            f"• Failed: `{failed}`"
        )

def is_blocked_by_maintenance(user_id: int) -> bool:
    return maintenance_mode and not is_admin(user_id)

def build_payment_instructions(plan_key: str) -> str:
    plan = VIP_PLANS[plan_key]
    return (
        "╭──────────────────────────╮\n"
        "│   💎 **VIP PAYMENT INFO**  │\n"
        "╰──────────────────────────╯\n\n"
        f"📦 **ရွေးချယ်ထားသော Package:** {plan['label']} (**{plan['price']}**)\n"
        f"💳 **Payment Method:** {PAYMENT_METHODS}\n"
        f"📱 **Phone Number:** `{PAYMENT_PHONE}`\n"
        f"👤 **Account Name:** **{PAYMENT_NAME}**\n\n"
        "⚡ **Auto-Approve:** ငွေလွှဲပြီးပါက **Transaction ID / Ref Code** ကို ယခု Chat ထဲ ရိုက်ထည့်ပေးပါ။\n"
        "📸 **Manual Review:** ပြေစာ Screenshot ကိုလည်း တိုက်ရိုက်ပို့နိုင်ပါသည်။"
    )

async def add_auto_join_groups_and_sync(raw_text: str, status_msg=None):
    targets = extract_group_targets(raw_text)
    added = []
    for g_key in targets:
        if g_key not in auto_join_groups:
            auto_join_groups.append(g_key)
            added.append(g_key)
            if STORAGE_CHANNEL:
                try:
                    await bot.send_message(STORAGE_CHANNEL, f"#AUTOGROUP_ADD_{g_key}")
                except Exception:
                    pass

    if added:
        if status_msg:
            await status_msg.edit_text(
                f"✅ Group `{len(added)}` ခု ထည့်ပြီးပါပြီ။ Session များကို Auto-Join ခိုင်းနေပါသည်..."
            )
        asyncio.create_task(join_groups_for_all_saved_sessions(added))
    return added

async def start_auto_post_task(
    user_id: int,
    ad_text: str = "",
    photo_file_id: str | None = None,
    forward_source: tuple[int | str, int] | None = None,
    delay_seconds: int = 0,
):
    if is_banned(user_id):
        await bot.send_message(user_id, "⛔ သင့် Account ကို Blacklist ထည့်ထားပါသဖြင့် အသုံးပြု၍ မရပါ။")
        return

    if not is_user_allowed_registration(user_id):
        await bot.send_message(user_id, f"🔐 Register ကို Admin မှ ကန့်သတ်ထားပါသည်။ @{ADMIN_USERNAME} ထံ ဆက်သွယ်ပါ။")
        return

    await cancel_user_schedule(user_id)

    cfg = {
        "ad_text": ad_text or "",
        "photo_file_id": photo_file_id,
        "forward_source": list(forward_source) if forward_source else None,
        "enabled": True,
    }
    await save_job_config_to_storage(user_id, cfg)

    if delay_seconds > 0:
        run_at = time.time() + delay_seconds
        mode_label = "Channel Forward" if forward_source else ("ပုံ + စာ" if photo_file_id else "စာသားသာ")
        scheduled_meta[user_id] = {"run_at": run_at, "mode": mode_label}

        async def _delayed_runner():
            try:
                await asyncio.sleep(delay_seconds)
                scheduled_tasks.pop(user_id, None)
                scheduled_meta.pop(user_id, None)
                if is_banned(user_id) or user_id not in user_sessions:
                    return
                old_task = auto_tasks.pop(user_id, None)
                if old_task:
                    old_task.cancel()
                worker_task = asyncio.create_task(
                    auto_post_worker(
                        user_id,
                        user_sessions[user_id],
                        cfg["ad_text"],
                        cfg["photo_file_id"],
                        forward_source,
                    )
                )
                auto_tasks[user_id] = worker_task
                await bot.send_message(
                    user_id,
                    "⏰ **Schedule ချိန်ရောက်ပါပြီ — Auto-Post စတင်နေပါပြီ!**",
                    reply_markup=get_main_keyboard(user_id),
                )
            except asyncio.CancelledError:
                pass

        scheduled_tasks[user_id] = asyncio.create_task(_delayed_runner())
        mins = max(1, round(delay_seconds / 60))
        run_utc = datetime.fromtimestamp(run_at, tz=timezone.utc).strftime("%H:%M UTC")
        await bot.send_message(
            user_id,
            f"⏰ **Schedule Set ပြီးပါပြီ!**\n"
            f"• Type: **{mode_label}**\n"
            f"• Delay: `{mins}` minutes (`{run_utc}` တွင် စတင်မည်)",
            reply_markup=get_main_keyboard(user_id),
        )
        return

    old_task = auto_tasks.pop(user_id, None)
    if old_task:
        old_task.cancel()

    task = asyncio.create_task(
        auto_post_worker(user_id, user_sessions[user_id], ad_text, photo_file_id, forward_source)
    )
    auto_tasks[user_id] = task
    if forward_source:
        src_chat, src_msg = forward_source
        media_txt = f"Channel Forward (`{src_chat}` #{src_msg})"
    else:
        media_txt = "ပုံ + စာ" if photo_file_id else "စာသားသာ"

    tier_info = get_user_tier_info(user_id)
    cap_txt = "အကန့်အသတ်မရှိ" if tier_info["max_groups"] is None else f"`{tier_info['max_groups']}` ခု"
    msg = (
        f"🚀 **{tier_info['label']} Auto-Post စတင်နေပါပြီ!** ({media_txt} · Group {cap_txt} · 1 မိနစ်ခြား)"
        if is_vip(user_id)
        else f"🚀 **Free Auto-Post စတင်နေပါပြီ!** ({media_txt} · Group `{FREE_MAX_GROUPS}` ခု · 5m delay · {format_free_remaining(user_id)})"
    )
    await bot.send_message(user_id, msg, reply_markup=get_main_keyboard(user_id))

@bot.on_message(filters.command("start") & filters.private)
async def start_cmd(client, message):
    user_id = message.from_user.id
    if is_banned(user_id):
        await message.reply_text("⛔ **သင့် Account ကို Blacklist ထည့်ထားပါသည်။** Login ဝင်၍ မရပါ။")
        return
    known_users.add(user_id)
    if not is_vip(user_id):
        get_free_usage(user_id)

    if len(message.command) >= 2:
        payload = message.command[1].strip()
        m_ref = re.match(r"^ref_(\d+)$", payload)
        if m_ref:
            referrer_id = int(m_ref.group(1))
            if referrer_id != user_id and not is_blacklisted(referrer_id):
                if user_id not in user_sessions and user_id not in referral_rewarded:
                    pending_referrals[user_id] = referrer_id

    if is_blocked_by_maintenance(user_id):
        await message.reply_text("🔧 **Maintenance Mode ON**\nလက်ရှိ Bot ကို ပြင်ဆင်နေပါသဖြင့် ခဏစောင့်ပေးပါ။")
        return

    if not await require_channel_or_block_message(message, force_refresh=True):
        return

    status = format_vip_remaining(user_id)
    running_status = "🟢 Run နေသည်" if user_id in auto_tasks else ("⏰ Scheduled" if user_id in scheduled_tasks else "⚪ ရပ်ထားသည်")
    reg_note = "" if is_user_allowed_registration(user_id) else f"\n🔐 *Note:* Register ကို Admin မှ ကန့်သတ်ထားပါသည် (@{ADMIN_USERNAME})။"

    text = (
        "╭──────────────────────────╮\n"
        f"│  👋 **မင်္ဂလာပါ {message.from_user.first_name}**  │\n"
        "╰──────────────────────────╯\n\n"
        "Group များထဲသို့ ကြော်ငြာစာ/ပုံ/Channel Post များ အလိုအလျောက် ပို့ပေးမည့် Bot ဖြစ်ပါသည်။\n\n"
        f"📌 **Membership:** {status}\n"
        f"⚙️ **Auto-Post:** {running_status}\n"
        f"💰 **Commission Balance:** `{format_mmk(get_commission_balance(user_id))}`\n"
        f"🆔 **Your ID:** `{user_id}`{reg_note}\n\n"
        f"{build_plan_comparison_text()}\n\n"
        "⚠️ *မူရင်း Account အစား အပို Account ကိုသာ အသုံးပြုပါ။*"
    )
    await message.reply_text(text, reply_markup=get_main_keyboard(user_id))

@bot.on_callback_query(filters.regex(r"^check_required_join$"))
async def handle_required_join_callback(client, query):
    user_id = query.from_user.id
    if is_banned(user_id):
        await query.answer("⛔ Blacklist ထည့်ထားပါသည်။", show_alert=True)
        return

    if await ensure_joined_required_channel(user_id, force_refresh=True):
        try:
            await query.message.delete()
        except Exception:
            pass
        await query.answer("✅ Join ပြီးပါပြီ!")
        status = format_vip_remaining(user_id)
        running_status = "🟢 Run နေသည်" if user_id in auto_tasks else ("⏰ Scheduled" if user_id in scheduled_tasks else "⚪ ရပ်ထားသည်")
        await bot.send_message(
            user_id,
            f"👋 **မင်္ဂလာပါ!**\n\n"
            f"📌 **Membership:** {status}\n"
            f"⚙️ **Auto-Post:** {running_status}\n"
            f"💰 **Commission Balance:** `{format_mmk(get_commission_balance(user_id))}`\n"
            f"🆔 **Your ID:** `{user_id}`\n\n"
            f"{build_plan_comparison_text()}",
            reply_markup=get_main_keyboard(user_id),
        )
    else:
        await query.answer(
            "⚠️ Channel ထဲ မဝင်ရသေးပါ။ Join ပြီးမှ ပြန်နှိပ်ပါ။",
            show_alert=True,
        )

# --- Blacklist Export / Import Commands ---
@bot.on_message(filters.command(["dlblacklist", "downloadblacklist"]) & filters.private)
async def dlblacklist_cmd(client, message):
    if not is_admin(message.from_user.id):
        return
    data_bytes = build_blacklist_json_bytes()
    bio = io.BytesIO(data_bytes)
    bio.name = f"blacklist_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}.json"
    await message.reply_document(
        document=bio,
        caption=f"📥 **Blacklist Export** (`{len(blacklist_users | banned_users)}` IDs)",
    )

@bot.on_message(filters.command(["ulblacklist", "uploadblacklist"]) & filters.private)
async def ulblacklist_cmd(client, message):
    if not is_admin(message.from_user.id):
        return
    pending_blacklist_upload.add(message.from_user.id)
    await message.reply_text("📤 Blacklist `.json` (သို့မဟုတ် `.txt`) ဖိုင်ကို ယခု Chat ထဲ ပို့ပေးပါ။")

# --- Backup / Restore Commands ---
@bot.on_message(filters.command("backupnotify") & filters.private)
async def backupnotify_cmd(client, message):
    if not is_admin(message.from_user.id):
        return
    expire_hours = DEFAULT_BACKUP_EXPIRE_HOURS
    if len(message.command) >= 2:
        try:
            expire_hours = max(1, int(message.command[1]))
        except ValueError:
            pass

    exp_dt = datetime.fromtimestamp(time.time() + expire_hours * 3600, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    targets = sorted((known_users | set(user_sessions.keys()) | set(vip_expires.keys())) - (blacklist_users | banned_users))

    sent_notices = 0
    sent_files = 0
    for uid in targets:
        if is_admin(uid):
            continue
        try:
            await bot.send_message(
                uid,
                f"📢 **Bot Restart / Update ကြိုတင်သတိပေးချက်**\n\n"
                f"VIP နှင့် Data များ မပျောက်စေရန် Backup ဖိုင်ကို `{expire_hours}` နာရီ (`{exp_dt}`) အတွင်း သိမ်းထားပါ။\n"
                "ပြန်ဖွင့်ပြီးနောက် `📦 Backup Restore` နှိပ်၍ ဤဖိုင်ကို ပို့ပါ။",
            )
            sent_notices += 1
            if has_backup_account(uid):
                pkg = build_user_backup_package(uid, expire_hours=expire_hours)
                bio = io.BytesIO(json.dumps(pkg, ensure_ascii=False, indent=2).encode("utf-8"))
                bio.name = f"backup_{uid}.json"
                await bot.send_document(
                    uid,
                    document=bio,
                    caption=f"📦 သင့် Backup Data File (Expire: `{expire_hours}h` / `{exp_dt}`)",
                )
                sent_files += 1
            await asyncio.sleep(0.15)
        except Exception:
            pass

    await message.reply_text(
        f"✅ **Backup Notify ပြီးပါပြီ!**\n• Notices: `{sent_notices}`\n• Personal Files: `{sent_files}`\n• Expire: `{expire_hours}h`"
    )

@bot.on_message(filters.command("fullbackup") & filters.private)
async def fullbackup_cmd(client, message):
    if not is_admin(message.from_user.id):
        return
    expire_hours = DEFAULT_BACKUP_EXPIRE_HOURS
    if len(message.command) >= 2:
        try:
            expire_hours = max(1, int(message.command[1]))
        except ValueError:
            pass
    pkg = build_full_backup_package(expire_hours=expire_hours)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    bio = io.BytesIO(json.dumps(pkg, ensure_ascii=False, indent=2).encode("utf-8"))
    bio.name = f"full_backup_{stamp}.json"
    await message.reply_document(
        document=bio,
        caption=f"🗄️ **FULL BACKUP** (Users: `{len(pkg['known_users'])}`, Expire: `{expire_hours}h`)",
    )

@bot.on_message(filters.command("restorefull") & filters.private)
async def restorefull_cmd(client, message):
    if not is_admin(message.from_user.id):
        return
    doc = message.reply_to_message.document if (message.reply_to_message and message.reply_to_message.document) else message.document
    if not doc:
        await message.reply_text("📎 Full Backup `.json` ဖိုင်ကို Reply လုပ်ပြီး `/restorefull` ရိုက်ပါ။")
        return
    raw = await client.download_media(doc, in_memory=True)
    data = json.loads(bytes(raw.getbuffer()).decode("utf-8"))
    ok, reason = verify_backup_package(data, "full_backup")
    if not ok:
        await message.reply_text(reason)
        return
    apply_full_backup_package(data)
    await message.reply_text("✅ **Full Backup Restore ပြီးပါပြီ!**", reply_markup=get_main_keyboard(message.from_user.id))

@bot.on_message(filters.command("settier") & filters.private)
async def settier_cmd(client, message):
    if not is_admin(message.from_user.id) or len(message.command) < 3:
        await message.reply_text("အသုံးပြုပုံ: `/settier <UserID> <lite|pro|max>`")
        return
    uid = int(message.command[1])
    tier = message.command[2].lower()
    if tier not in VIP_TIERS:
        await message.reply_text("❌ Tier သည် `lite`, `pro`, သို့မဟုတ် `max` ဖြစ်ရပါမည်။")
        return
    if uid not in vip_expires:
        set_vip(uid, DEFAULT_VIP_DAYS, tier=tier)
    else:
        user_vip_plans[uid] = {"tier": tier, "expires_at": vip_expires[uid]}
    if STORAGE_CHANNEL:
        try:
            await bot.send_message(STORAGE_CHANNEL, f"#VIP_TIER_{uid}_{tier}")
        except Exception:
            pass
    await message.reply_text(f"✅ User `{uid}` ကို **{VIP_TIERS[tier]['label']}** သို့ ပြောင်းပြီးပါပြီ။")

@bot.on_message(filters.command("registergate") & filters.private)
async def registergate_cmd(client, message):
    global registration_open
    if not is_admin(message.from_user.id):
        return
    if len(message.command) < 2 or message.command[1].lower() not in ("open", "close", "on", "off"):
        status = "🟢 OPEN" if registration_open else "🔴 CLOSED"
        await message.reply_text(
            f"🔐 **Register Gate:** {status}\n"
            "အသုံးပြုပုံ: `/registergate open` သို့မဟုတ် `/registergate close`"
        )
        return
    registration_open = message.command[1].lower() in ("open", "on")
    if STORAGE_CHANNEL:
        try:
            await bot.send_message(STORAGE_CHANNEL, f"#REG_GATE_{'OPEN' if registration_open else 'CLOSE'}")
        except Exception:
            pass
    await message.reply_text(
        f"🔐 **Register Gate:** {'🟢 OPEN' if registration_open else '🔴 CLOSED (Admin Allowlist Only)'}",
        reply_markup=get_main_keyboard(message.from_user.id),
    )

@bot.on_message(filters.command("allowreg") & filters.private)
async def allowreg_cmd(client, message):
    if not is_admin(message.from_user.id) or len(message.command) < 2:
        return
    try:
        uid = int(message.command[1])
    except ValueError:
        await message.reply_text("❌ ဂဏန်း User ID ထည့်ပါ။")
        return
    registered_users.add(uid)
    if STORAGE_CHANNEL:
        try:
            await bot.send_message(STORAGE_CHANNEL, f"#REG_ALLOW_{uid}")
        except Exception:
            pass
    await message.reply_text(f"✅ User `{uid}` ကို Register ခွင့်ပြုပြီးပါပြီ။")

@bot.on_message(filters.command("revokereg") & filters.private)
async def revokereg_cmd(client, message):
    if not is_admin(message.from_user.id) or len(message.command) < 2:
        return
    try:
        uid = int(message.command[1])
    except ValueError:
        await message.reply_text("❌ ဂဏန်း User ID ထည့်ပါ။")
        return
    if uid != ADMIN_ID:
        registered_users.discard(uid)
    if STORAGE_CHANNEL:
        try:
            await bot.send_message(STORAGE_CHANNEL, f"#REG_REVOKE_{uid}")
        except Exception:
            pass
    await message.reply_text(f"🚫 User `{uid}` ၏ Register ခွင့်ကို ရုပ်သိမ်းပြီးပါပြီ။")

@bot.on_message(filters.command("ramguard") & filters.private)
async def ramguard_cmd(client, message):
    global ram_guard_enabled
    if not is_admin(message.from_user.id):
        return
    if len(message.command) < 2 or message.command[1].lower() not in ("on", "off"):
        status = "🟢 ON" if ram_guard_enabled else "🔴 OFF"
        await message.reply_text(
            f"🛡️ **RAM Safety Guard:** {status} (`{RAM_SOFT_LIMIT_MB:.0f} MB`)\n"
            "အသုံးပြုပုံ: `/ramguard on` သို့မဟုတ် `/ramguard off`"
        )
        return

    ram_guard_enabled = (message.command[1].lower() == "on")
    if STORAGE_CHANNEL:
        try:
            await bot.send_message(STORAGE_CHANNEL, f"#RAM_GUARD_{'ON' if ram_guard_enabled else 'OFF'}")
        except Exception:
            pass
    state_txt = f"🟢 ON ({RAM_SOFT_LIMIT_MB:.0f} MB Guard Active)" if ram_guard_enabled else "🔴 OFF (Bypassed)"
    await message.reply_text(f"🛡️ **RAM Safety Guard:** {state_txt}", reply_markup=get_main_keyboard(message.from_user.id))

@bot.on_message(filters.command("clearram") & filters.private)
async def clearram_cmd(client, message):
    if not is_admin(message.from_user.id):
        return
    before_rss = get_ram_mb()
    active_ids = set(auto_tasks.keys()) | set(scheduled_tasks.keys())
    for uid in list(user_states.keys()):
        if uid not in active_ids and uid != ADMIN_ID:
            st = user_states.pop(uid, None)
            temp_c = st.get("client") if isinstance(st, dict) else None
            if temp_c:
                try:
                    await temp_c.disconnect()
                except Exception:
                    pass
    removed_files = 0
    for fname in os.listdir("."):
        if fname.startswith("ad_") and fname.endswith(".jpg"):
            uid_part = fname[3:-4]
            if not uid_part.isdigit() or int(uid_part) not in auto_tasks:
                try:
                    os.remove(fname)
                    removed_files += 1
                except Exception:
                    pass
    collected = gc.collect()
    after_rss = get_ram_mb()
    await message.reply_text(
        f"🧹 **RAM Cleanup Done**\n"
        f"• Before RSS: `{before_rss}`\n"
        f"• After RSS: `{after_rss}`\n"
        f"• GC Collected: `{collected}` objects\n"
        f"• Removed Temp Photos: `{removed_files}`"
    )

@bot.on_message(filters.command("setprice") & filters.private)
async def setprice_cmd(client, message):
    if not is_admin(message.from_user.id):
        return
    if len(message.command) < 3:
        await message.reply_text("အသုံးပြုပုံ: `/setprice <7d|14d|30d> <price_mmk>` (ဥပမာ: `/setprice 7d 3500`)")
        return
    plan_key = message.command[1].lower()
    if plan_key not in VIP_PLANS:
        await message.reply_text("❌ Plan သည် `7d`, `14d`, သို့မဟုတ် `30d` ဖြစ်ရပါမည်။")
        return
    try:
        price_num = int(re.sub(r"[^\d]", "", message.command[2]))
        if price_num <= 0:
            raise ValueError()
    except ValueError:
        await message.reply_text("❌ ဈေးနှုန်းကို ဂဏန်းမှန်ကန်စွာ ထည့်ပါ။")
        return

    set_vip_plan_price(plan_key, price_num)
    if STORAGE_CHANNEL:
        try:
            await bot.send_message(STORAGE_CHANNEL, f"#VIP_PRICE_{plan_key}_{price_num}")
        except Exception:
            pass
    await message.reply_text(f"✅ **{VIP_PLANS[plan_key]['label']}** ဈေးကို `{price_num:,} MMK` သို့ ပြင်ပြီးပါပြီ။")

@bot.on_message(filters.command("ban") & filters.private)
async def ban_cmd(client, message):
    if not is_admin(message.from_user.id):
        return
    if len(message.command) < 2:
        await message.reply_text("အသုံးပြုပုံ: `/ban UserID`")
        return
    try:
        target_id = int(message.command[1])
    except ValueError:
        await message.reply_text("❌ ဂဏန်း User ID ထည့်ပါ။")
        return
    if not await ban_user(target_id):
        await message.reply_text("❌ Admin ကို Ban လုပ်၍ မရပါ။")
        return
    await message.reply_text(f"⛔ User ID `{target_id}` ကို Blacklist / Ban ထည့်လိုက်ပါပြီ။")

@bot.on_message(filters.command("unban") & filters.private)
async def unban_cmd(client, message):
    if not is_admin(message.from_user.id):
        return
    if len(message.command) < 2:
        await message.reply_text("အသုံးပြုပုံ: `/unban UserID`")
        return
    try:
        target_id = int(message.command[1])
    except ValueError:
        await message.reply_text("❌ ဂဏန်း User ID ထည့်ပါ။")
        return
    await unban_user(target_id)
    await message.reply_text(f"✅ User ID `{target_id}` ကို Blacklist / Ban မှ ဖယ်ရှားပြီးပါပြီ။")

@bot.on_message(filters.command("groups") & filters.private)
async def groups_cmd(client, message):
    if not is_admin(message.from_user.id):
        return
    if not auto_join_groups:
        await message.reply_text("ℹ️ Auto-Join Group မရှိသေးပါ။ `/GroupAdd https://t.me/GroupName` ဖြင့် ထည့်ပါ။")
        return
    lines = "\n".join(f"{i+1}. `https://t.me/{g}`" for i, g in enumerate(auto_join_groups))
    await message.reply_text(f"📌 **Auto-Join Groups ({len(auto_join_groups)})**\n\n{lines}")

@bot.on_message(filters.command(["GroupAdd", "groupadd"]) & filters.private)
async def groupadd_cmd(client, message):
    if not is_admin(message.from_user.id):
        return
    parts = (message.text or "").split(None, 1)
    if len(parts) < 2 or not parts[1].strip():
        await message.reply_text("အသုံးပြုပုံ: `/GroupAdd https://t.me/GroupName`")
        return
    status_msg = await message.reply_text("⏳ Group ထည့်နေပါသည်...")
    added = await add_auto_join_groups_and_sync(parts[1].strip(), status_msg)
    if not added:
        await status_msg.edit_text("ℹ️ ထည့်ထားပြီးသား Group ဖြစ်နေပါသည် (သို့မဟုတ် link မမှန်ပါ)။")

@bot.on_message(filters.command("delgroup") & filters.private)
async def delgroup_cmd(client, message):
    if not is_admin(message.from_user.id):
        return
    if len(message.command) < 2:
        await message.reply_text("အသုံးပြုပုံ: `/delgroup GroupName`")
        return
    g_key = normalize_group_target(message.command[1])
    if g_key in auto_join_groups:
        auto_join_groups.remove(g_key)
        if STORAGE_CHANNEL:
            try:
                await bot.send_message(STORAGE_CHANNEL, f"#AUTOGROUP_DEL_{g_key}")
            except Exception:
                pass
        await message.reply_text(f"🗑️ `{g_key}` ကို Auto-Join စာရင်းမှ ဖယ်ရှားပြီးပါပြီ။")
    else:
        await message.reply_text("ℹ️ စာရင်းထဲ မတွေ့ပါ။")

@bot.on_message(filters.command("maintenance") & filters.private)
async def maintenance_cmd(client, message):
    global maintenance_mode
    if not is_admin(message.from_user.id):
        return
    if len(message.command) < 2 or message.command[1].lower() not in ("on", "off"):
        await message.reply_text("အသုံးပြုပုံ: `/maintenance on` သို့မဟုတ် `/maintenance off`")
        return

    maintenance_mode = (message.command[1].lower() == "on")
    if maintenance_mode:
        stopped = await stop_all_workers(mark_disabled=False)
        await message.reply_text(
            f"🔴 **Maintenance Mode ON**\nActive Auto-Post `{stopped}` ခုကို ခဏရပ်ထားပါသည် (Auto-Resume အတွက် job state ထိန်းထားသည်)။",
            reply_markup=get_main_keyboard(message.from_user.id),
        )
    else:
        await message.reply_text(
            "🟢 **Maintenance Mode OFF**\nBot ပုံမှန်ပြန်လည် အလုပ်လုပ်နေပါပြီ။",
            reply_markup=get_main_keyboard(message.from_user.id),
        )
        asyncio.create_task(auto_resume_saved_jobs())

@bot.on_message(filters.command("broadcast") & filters.private)
async def broadcast_cmd(client, message):
    if not is_admin(message.from_user.id):
        return
    parts = message.text.split(None, 1)
    if len(parts) < 2 or not parts[1].strip():
        await message.reply_text("အသုံးပြုပုံ: `/broadcast သင့်ကြေညာစာ`")
        return
    status_msg = await message.reply_text("📢 Broadcast စတင်နေပါပြီ...")
    await send_broadcast(parts[1].strip(), status_msg)

@bot.on_message(filters.command("stats") & filters.private)
async def stats_cmd(client, message):
    if not is_admin(message.from_user.id):
        return
    await message.reply_text(build_admin_dashboard(), reply_markup=get_main_keyboard(message.from_user.id))

@bot.on_message(filters.command("stopall") & filters.private)
async def stopall_cmd(client, message):
    if not is_admin(message.from_user.id):
        return
    stopped = await stop_all_workers(mark_disabled=True)
    await message.reply_text(f"🛑 Active Auto-Post `{stopped}` ခုကို အကုန်ရပ်တန့်လိုက်ပါပြီ။")

@bot.on_message(filters.command("addvip") & filters.private)
async def add_vip_cmd(client, message):
    if not is_admin(message.from_user.id):
        return
    try:
        target_id = int(message.command[1])
        days = int(message.command[2]) if len(message.command) >= 3 else DEFAULT_VIP_DAYS
        tier = message.command[3].lower() if len(message.command) >= 4 and message.command[3].lower() in VIP_TIERS else "pro"
        if days <= 0:
            raise ValueError("Days must be positive")
        set_vip(target_id, days, tier=tier)
        if STORAGE_CHANNEL:
            try:
                await bot.send_message(STORAGE_CHANNEL, f"#VIP_ADD_{target_id}_{days}D")
                await bot.send_message(STORAGE_CHANNEL, f"#VIP_TIER_{target_id}_{tier}")
            except Exception:
                pass
        await message.reply_text(f"✅ User ID `{target_id}` ကို **{VIP_TIERS[tier]['label']}** `{days}` ရက် ထည့်ပြီးပါပြီ။")
    except Exception:
        await message.reply_text("အသုံးပြုပုံ: `/addvip UserID [Days] [lite|pro|max]`")

@bot.on_message(filters.command("delvip") & filters.private)
async def del_vip_cmd(client, message):
    if not is_admin(message.from_user.id):
        return
    try:
        target_id = int(message.command[1])
        if target_id != ADMIN_ID:
            vip_expires.pop(target_id, None)
            user_vip_plans.pop(target_id, None)
        task = auto_tasks.pop(target_id, None)
        if task:
            task.cancel()
        if STORAGE_CHANNEL:
            try:
                await bot.send_message(STORAGE_CHANNEL, f"#VIP_DEL_{target_id}")
            except Exception:
                pass
        await message.reply_text(f"🗑️ User ID `{target_id}` ကို VIP မှ ဖယ်ရှားပြီးပါပြီ။")
    except Exception:
        await message.reply_text("အသုံးပြုပုံ: `/delvip UserID`")

@bot.on_message(filters.private & filters.document)
async def handle_document_restore(client, message):
    uid = message.from_user.id
    if is_banned(uid):
        return
    doc = message.document
    if not doc:
        return
    raw = await client.download_media(doc, in_memory=True)
    raw_bytes = bytes(raw.getbuffer())

    if is_admin(uid) and (uid in pending_blacklist_upload):
        pending_blacklist_upload.discard(uid)
        ids = parse_blacklist_upload(raw_bytes)
        added = 0
        for tid in ids:
            if not is_admin(tid) and tid not in blacklist_users:
                await add_to_blacklist(tid, reason="uploaded_list")
                added += 1
        await message.reply_text(
            f"✅ **Blacklist Upload ပြီးပါပြီ!**\n• Parsed: `{len(ids)}` IDs\n• Newly Added: `{added}` IDs\n• Total Blacklist: `{len(blacklist_users | banned_users)}`",
            reply_markup=get_main_keyboard(uid),
        )
        return

    if not (doc.file_name or "").endswith(".json"):
        return
    data = json.loads(raw_bytes.decode("utf-8"))
    kind = data.get("kind")

    if kind == "full_backup":
        if not is_admin(uid):
            await message.reply_text("❌ Full backup ကို Admin သာ Restore လုပ်နိုင်ပါသည်။")
            return
        ok, reason = verify_backup_package(data, "full_backup")
        if not ok:
            await message.reply_text(reason)
            return
        apply_full_backup_package(data)
        await message.reply_text("✅ **Full Backup Restore ပြီးပါပြီ!**", reply_markup=get_main_keyboard(uid))
        return

    if kind == "user_backup" or (uid in pending_restore_users):
        ok, reason = verify_backup_package(data, "user_backup", expected_user_id=uid)
        if not ok:
            await message.reply_text(reason)
            return
        apply_user_backup_package(data)
        pending_restore_users.discard(uid)
        await message.reply_text(
            f"✅ **Backup Setup / Restore အောင်မြင်ပါပြီ!**\n• Status: {format_vip_remaining(uid)}",
            reply_markup=get_main_keyboard(uid),
        )

@bot.on_message(filters.private & filters.photo)
async def handle_photo_messages(client, message):
    global payment_counter
    user_id = message.from_user.id
    if is_banned(user_id):
        await message.reply_text("⛔ သင့် Account ကို Blacklist ထည့်ထားပါသည်။")
        return
    if not await require_channel_or_block_message(message):
        return
    known_users.add(user_id)

    if is_blocked_by_maintenance(user_id):
        await message.reply_text("🔧 **Maintenance Mode ON**\nလက်ရှိ Bot ကို ပြင်ဆင်နေပါသဖြင့် ခဏစောင့်ပေးပါ။")
        return

    state = user_states.get(user_id)
    if not state:
        await message.reply_text("⚠️ ပြေစာပို့ရန် `💎 VIP ဝယ်ယူရန်` မှတစ်ဆင့် Package အရင်ရွေးချယ်ပါ။")
        return

    if state.get("step") == "ad_photo":
        ad_text = state.get("ad_text", "")
        photo_file_id = message.photo.file_id
        user_states[user_id] = {
            "step": "schedule_choice",
            "ad_text": ad_text,
            "photo_file_id": photo_file_id,
            "forward_source": None,
        }
        await message.reply_text(
            "⏰ **စတင်မည့် အချိန်ကို ရွေးချယ်ပါ** — ချက်ချင်းစတင်မလား၊ Schedule ထည့်မလား။",
            reply_markup=get_schedule_keyboard(),
        )
        return

    if state.get("step") != "await_receipt":
        await message.reply_text("⚠️ ပြေစာပို့ရန် `💎 VIP ဝယ်ယူရန်` မှတစ်ဆင့် Package အရင်ရွေးချယ်ပါ။")
        return

    plan_key = state["plan_key"]
    plan = VIP_PLANS[plan_key]
    payment_counter += 1
    req_id = f"PAY{payment_counter}"

    pending_payments[req_id] = {
        "user_id": user_id,
        "plan_key": plan_key,
        "days": plan["days"],
        "price_num": plan["price_num"],
        "price": plan["price"],
        "status": "pending",
    }
    user_states.pop(user_id, None)

    await message.reply_text(
        f"✅ **ငွေလွှဲပြေစာ လက်ခံရရှိပါပြီ!**\n"
        f"• Request ID: `{req_id}`\n"
        f"• Package: {plan['label']} ({plan['price']})\n"
        f"⏳ Admin မှ စစ်ဆေးပြီး Approve လုပ်ပေးပါမည်။",
        reply_markup=get_main_keyboard(user_id),
    )

    if ADMIN_ID:
        buyer_name = message.from_user.first_name or "User"
        username_txt = f"@{message.from_user.username}" if message.from_user.username else "No username"
        caption = (
            "🧾 **NEW VIP PAYMENT RECEIPT**\n\n"
            f"• Request ID: `{req_id}`\n"
            f"• User: {buyer_name} ({username_txt})\n"
            f"• User ID: `{user_id}`\n"
            f"• Package: **{plan['label']}** ({plan['days']} days)\n"
            f"• Price: **{plan['price']}**\n"
            f"• Method: {PAYMENT_METHODS} (`{PAYMENT_PHONE}`)"
        )
        approve_reject_kb = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("✅ Approve", callback_data=f"pay_approve:{req_id}"),
                InlineKeyboardButton("❌ Reject", callback_data=f"pay_reject:{req_id}"),
            ]
        ])
        try:
            await bot.send_photo(
                chat_id=ADMIN_ID,
                photo=message.photo.file_id,
                caption=caption,
                reply_markup=approve_reject_kb,
            )
        except Exception as e:
            await message.reply_text(f"⚠️ Admin ထံ ပြေစာပို့ရာတွင် Error ဖြစ်ပါသည်: {e}")

@bot.on_callback_query(filters.regex(r"^pay_(approve|reject):(.+)$"))
async def handle_payment_callback(client, query):
    if not is_admin(query.from_user.id):
        await query.answer("❌ Admin သာ လုပ်ဆောင်နိုင်ပါသည်။", show_alert=True)
        return

    action = query.matches[0].group(1)
    req_id = query.matches[0].group(2)
    req = pending_payments.get(req_id)

    if not req:
        await query.answer("⚠️ Request မတွေ့ပါ။", show_alert=True)
        return
    if req["status"] != "pending":
        await query.answer(f"ℹ️ ဤ Request ကို {req['status']} လုပ်ပြီးသားဖြစ်ပါသည်။", show_alert=True)
        return

    target_user_id = req["user_id"]
    plan_key = req["plan_key"]
    days = req["days"]
    price_num = int(req.get("price_num", VIP_PLANS.get(plan_key, {}).get("price_num", 0)))
    price = req["price"]

    if action == "approve":
        req["status"] = "approved"
        set_vip(target_user_id, days, tier="pro")
        comm_earned = await credit_referral_commission(target_user_id, plan_key, price_num)
        if STORAGE_CHANNEL:
            try:
                await bot.send_message(STORAGE_CHANNEL, f"#VIP_ADD_{target_user_id}_{days}D_{req_id}")
                await bot.send_message(STORAGE_CHANNEL, f"#VIP_TIER_{target_user_id}_pro")
            except Exception:
                pass
        asyncio.create_task(
            send_vip_purchase_channel_post(target_user_id, plan_key, days, price_num, PAYMENT_METHODS)
        )
        try:
            comm_note = f" · 10% Ref Comm: `{comm_earned:,} MMK`" if comm_earned > 0 else ""
            await query.message.edit_caption((query.message.caption or "") + f"\n\n✅ **APPROVED** by Admin (`+{days} days`{comm_note})")
        except Exception:
            pass
        try:
            await bot.send_message(
                target_user_id,
                f"🎉 **VIP Approve ဖြစ်ပါပြီ!**\n\n"
                f"• Request ID: `{req_id}`\n"
                f"• Package: {days} Days ({price})\n"
                f"• Status: {format_vip_remaining(target_user_id)}\n\n"
                "ယခု Auto-Post စတင်အသုံးပြုနိုင်ပါပြီ။",
                reply_markup=get_main_keyboard(target_user_id),
            )
        except Exception:
            pass
        await query.answer("✅ Approved!")
    else:
        req["status"] = "rejected"
        try:
            await query.message.edit_caption((query.message.caption or "") + "\n\n❌ **REJECTED** by Admin")
        except Exception:
            pass
        try:
            await bot.send_message(
                target_user_id,
                f"❌ **ငွေလွှဲပြေစာ Reject ဖြစ်ပါသည်။**\n\n"
                f"• Request ID: `{req_id}`\n"
                f"• Package: {days} Days ({price})\n"
                f"အကူအညီလိုပါက @{ADMIN_USERNAME} ထံ ဆက်သွယ်ပါ။",
                reply_markup=get_main_keyboard(target_user_id),
            )
        except Exception:
            pass
        await query.answer("❌ Rejected!")

@bot.on_callback_query(filters.regex(r"^wd_(approve|reject):(.+)$"))
async def handle_withdraw_callback(client, query):
    if not is_admin(query.from_user.id):
        await query.answer("❌ Admin သာ လုပ်ဆောင်နိုင်ပါသည်။", show_alert=True)
        return

    action = query.matches[0].group(1)
    req_id = query.matches[0].group(2)
    req = withdraw_requests.get(req_id)
    if not req:
        await query.answer("⚠️ Withdraw Request မတွေ့ပါ။", show_alert=True)
        return
    if req["status"] != "pending":
        await query.answer(f"ℹ️ ဤ Request ကို {req['status']} လုပ်ပြီးသားဖြစ်ပါသည်။", show_alert=True)
        return

    uid = req["user_id"]
    amt = int(req["amount"])

    if action == "approve":
        req["status"] = "paid"
        new_txt = (query.message.text or "").replace("⏳ Pending", "✅ Paid / Approved")
        try:
            await query.message.edit_text(new_txt)
        except Exception:
            pass
        try:
            await bot.send_message(
                uid,
                f"✅ **Withdraw အောင်မြင်ပါပြီ!**\n"
                f"• Request ID: `{req_id}`\n"
                f"• Amount: **{format_mmk(amt)}**\n"
                f"• Account: {req['method']} · `{req['account']}`",
            )
        except Exception:
            pass
        await query.answer("✅ Paid!")
    else:
        req["status"] = "rejected"
        user_commission_balance[uid] = get_commission_balance(uid) + amt
        new_txt = (query.message.text or "").replace("⏳ Pending", "❌ Rejected & Refunded")
        try:
            await query.message.edit_text(new_txt)
        except Exception:
            pass
        try:
            await bot.send_message(
                uid,
                f"❌ **Withdraw Reject ဖြစ်ပါသည်။** `{format_mmk(amt)}` ကို Commission Balance ထဲ ပြန်ထည့်ပေးထားပါသည်။\n"
                f"• Request ID: `{req_id}`\n"
                f"• လက်ရှိ Balance: **{format_mmk(get_commission_balance(uid))}**",
            )
        except Exception:
            pass
        await query.answer("❌ Rejected & Refunded!")

@bot.on_callback_query(~filters.regex(r"^(check_required_join|pay_(approve|reject):|wd_(approve|reject):)"))
async def force_join_callback_gate(client, query):
    user_id = query.from_user.id
    if is_banned(user_id):
        await query.answer("⛔ Blacklist ထည့်ထားပါသည်။", show_alert=True)
        return
    if is_admin(user_id):
        return
    if not await ensure_joined_required_channel(user_id):
        await query.answer("⚠️ Channel ကို Join ပြီးမှ Bot ကို သုံးနိုင်ပါမည်။", show_alert=True)
        try:
            await query.message.reply_text(
                f"📢 နေ့စဉ် Update သိနိုင်ရန် {REQUIRED_CHANNEL_URL} ကို Join ပေးပါ။",
                reply_markup=get_join_channel_keyboard(),
            )
        except Exception:
            pass

@bot.on_message(
    filters.private
    & filters.text
    & ~filters.command([
        "start", "addvip", "delvip", "settier", "stats", "stopall", "broadcast",
        "maintenance", "groups", "GroupAdd", "groupadd", "delgroup",
        "setprice", "ban", "unban", "ramguard", "clearram",
        "registergate", "allowreg", "revokereg",
        "backupnotify", "fullbackup", "restorefull",
        "dlblacklist", "downloadblacklist", "ulblacklist", "uploadblacklist",
    ])
)
async def handle_menu_and_steps(client, message):
    global maintenance_mode, ram_guard_enabled, registration_open, withdraw_counter
    user_id = message.from_user.id
    if is_banned(user_id):
        await message.reply_text("⛔ **သင့် Account ကို Blacklist ထည့်ထားပါသည်။** Login ဝင်၍ မရပါ။")
        return
    if not await require_channel_or_block_message(message):
        return
    known_users.add(user_id)

    if is_blocked_by_maintenance(user_id):
        await message.reply_text("🔧 **Maintenance Mode ON**\nလက်ရှိ Bot ကို ပြင်ဆင်နေပါသဖြင့် ခဏစောင့်ပေးပါ။")
        return

    text = message.text.strip()

    if text == "⬅️ ပင်မမီနူးသို့":
        user_states.pop(user_id, None)
        pending_restore_users.discard(user_id)
        await message.reply_text("🏠 ပင်မမီနူးသို့ ပြန်ရောက်ပါပြီ။", reply_markup=get_main_keyboard(user_id))
        return

    if text == "🔗 Refer Link":
        uname = bot_username or (await bot.get_me()).username
        ref_link = f"https://t.me/{uname}?start=ref_{user_id}"
        invited_count = sum(1 for inv_id, ref_id in pending_referrals.items() if ref_id == user_id and inv_id in referral_rewarded)
        bal = get_commission_balance(user_id)
        await message.reply_text(
            f"🔗 **သင့် Referral Link**\n`{ref_link}`\n\n"
            f"• ဖိတ်ခေါ်ထားသူ Login ဝင်ပြီး Session Save ဖြစ်ရင် **VIP Lite 1 Day**\n"
            f"• ဖိတ်ခေါ်ထားသူ VIP ဝယ်ရင် **10% Commission**\n"
            f"• Commission Balance: **{format_mmk(bal)}** (Withdraw အနည်းဆုံး `{MIN_WITHDRAW_MMK:,}` MMK)\n"
            f"• Session အောင်မြင်ပြီးသူ: `{invited_count}` ဦး\n"
            f"• ⚠️ ပြန်ထွက်သွားသူများကို Blacklist ထည့်ပါမည်။",
            reply_markup=get_main_keyboard(user_id),
        )
        return

    if text == "💸 Withdraw":
        bal = get_commission_balance(user_id)
        if bal < MIN_WITHDRAW_MMK:
            await message.reply_text(
                f"⚠️ **Withdraw တင်ရန် Commission မပြည့်သေးပါ။**\n"
                f"• လက်ရှိ Balance: **{format_mmk(bal)}**\n"
                f"• အနည်းဆုံး လိုအပ်ချက်: **{format_mmk(MIN_WITHDRAW_MMK)}**\n\n"
                "💡 Commission ဖြင့် VIP ဝယ်ယူလိုပါက `💎 VIP ဝယ်ယူရန်` မှ ရွေးချယ်နိုင်ပါသည်။",
                reply_markup=get_main_keyboard(user_id),
            )
            return
        user_states[user_id] = {"step": "withdraw_amount", "max_balance": bal}
        await message.reply_text(
            f"💸 **Withdraw တင်ရန်**\n"
            f"• လက်ရှိ Balance: **{format_mmk(bal)}**\n"
            f"• အနည်းဆုံး: **{format_mmk(MIN_WITHDRAW_MMK)}**\n\n"
            "ထုတ်ယူလိုသော ပမာဏကို ရိုက်ထည့်ပါ (ဥပမာ: `5000`)။",
        )
        return

    if text == "⏳ 1h VIP Trial":
        if is_vip(user_id):
            await message.reply_text("💎 သင်သည် VIP ဖြစ်ပြီးသားပါ။", reply_markup=get_main_keyboard(user_id))
            return
        if user_id in free_trial_used:
            await message.reply_text("⚠️ 1h VIP Trial ကို တစ်ကြိမ်သာ သုံးခွင့်ရှိပါသည်။", reply_markup=get_main_keyboard(user_id))
            return
        free_trial_used.add(user_id)
        set_vip(user_id, days=VIP_TRIAL_SECONDS / 86400.0, tier="lite")
        if STORAGE_CHANNEL:
            try:
                await bot.send_message(STORAGE_CHANNEL, f"#TRIAL_USED_{user_id}")
            except Exception:
                pass
        await message.reply_text(
            "🎉 **1-Hour VIP Lite Trial စတင်ပါပြီ!**\nခလုပ်ကို တစ်ကြိမ်အသုံးပြုပြီးသဖြင့် Keyboard မှ ဖယ်ရှားလိုက်ပါပြီ။",
            reply_markup=get_main_keyboard(user_id),
        )
        return

    if text == "📦 Backup Restore":
        pending_restore_users.add(user_id)
        await message.reply_text("📎 သင့်ရဲ့ `backup_<id>.json` ဖိုင်ကို ယခု Chat ထဲ ပို့ပေးပါ (Expire မကျော်ရပါ)။")
        return

    if text == "🔑 Account Login":
        if is_blacklisted(user_id):
            await message.reply_text("⛔ **Blacklist ထည့်ထားသော ID ဖြစ်သဖြင့် Login ဝင်၍ မရပါ။**")
            return
        if not is_user_allowed_registration(user_id):
            await message.reply_text(f"🔐 Register ကို Admin မှ ကန့်သတ်ထားပါသည်။ @{ADMIN_USERNAME} ထံ ဆက်သွယ်ပါ။")
            return
        user_states[user_id] = {"step": "phone"}
        await message.reply_text("📱 ဖုန်းနံပါတ်ကို နိုင်ငံကုဒ်နှင့်တကွ ပို့ပေးပါ (ဥပမာ: `+959123456789`)။")
        return

    if text == "📊 ကျွန်ုပ်၏ အခြေအနေ":
        vip_txt = format_vip_remaining(user_id)
        ses_txt = "✅ Connected" if user_id in user_sessions else "❌ Not Connected"
        if user_id in auto_tasks:
            run_txt = "🟢 Running"
        elif user_id in scheduled_tasks:
            run_txt = "⏰ Scheduled"
        else:
            run_txt = "⚪ Stopped"
        stats = get_share_stats(user_id)
        last_txt = (
            datetime.fromtimestamp(stats["last_share_ts"], tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            if stats["last_share_ts"]
            else "မရှိသေးပါ"
        )
        await message.reply_text(
            f"📊 **သင်၏ အခြေအနေ**\n\n"
            f"• Membership: {vip_txt}\n"
            f"• Account Session: {ses_txt}\n"
            f"• Auto-Post: {run_txt}\n"
            f"• Commission Balance: **{format_mmk(get_commission_balance(user_id))}**\n"
            f"• Shared Groups: `{len(stats['groups'])}` ခု\n"
            f"• Total Shares: `{stats['total_shares']}` ကြိမ်\n"
            f"• Last Share: `{last_txt}`\n\n"
            f"{build_plan_comparison_text()}",
            reply_markup=get_main_keyboard(user_id),
        )
        return

    if text == "💎 VIP ဝယ်ယူရန်":
        bal = get_commission_balance(user_id)
        await message.reply_text(
            "💎 **VIP Package များ ရွေးချယ်ပါ**\n\n"
            f"• **7 Days** — `{VIP_PLANS['7d']['price']}`\n"
            f"• **14 Days** — `{VIP_PLANS['14d']['price']}`\n"
            f"• **30 Days** — `{VIP_PLANS['30d']['price']}`\n"
            f"• 💰 **Commission Balance:** `{format_mmk(bal)}` (Commission ဖြင့်လည်း ဝယ်ယူနိုင်ပါသည်)\n\n"
            f"💳 {PAYMENT_METHODS}: `{PAYMENT_PHONE}` ({PAYMENT_NAME})\n"
            f"💬 Admin: @{ADMIN_USERNAME}",
            reply_markup=get_vip_plan_keyboard(),
        )
        return

    commission_plan_map = {
        f"💳 Commission ဖြင့် 7d ({VIP_PLANS['7d']['price_num']:,})": "7d",
        f"💳 Commission ဖြင့် 14d ({VIP_PLANS['14d']['price_num']:,})": "14d",
        f"💳 Commission ဖြင့် 30d ({VIP_PLANS['30d']['price_num']:,})": "30d",
    }
    if text in commission_plan_map:
        plan_key = commission_plan_map[text]
        plan = VIP_PLANS[plan_key]
        price_num = int(plan["price_num"])
        bal = get_commission_balance(user_id)
        if bal < price_num:
            await message.reply_text(
                f"❌ **Commission Balance မလုံလောက်ပါ။**\n"
                f"• လိုအပ်သော ပမာဏ: `{format_mmk(price_num)}`\n"
                f"• လက်ရှိ Balance: `{format_mmk(bal)}`",
                reply_markup=get_vip_plan_keyboard(),
            )
            return
        user_commission_balance[user_id] = bal - price_num
        set_vip(user_id, plan["days"], tier="pro")
        if STORAGE_CHANNEL:
            try:
                await bot.send_message(STORAGE_CHANNEL, f"#VIP_ADD_{user_id}_{plan['days']}D_COMM")
                await bot.send_message(STORAGE_CHANNEL, f"#VIP_TIER_{user_id}_pro")
                await bot.send_message(STORAGE_CHANNEL, f"#REF_COMM_{user_id}_{user_id}_-{price_num}")
            except Exception:
                pass
        asyncio.create_task(
            send_vip_purchase_channel_post(user_id, plan_key, plan["days"], price_num, "Commission Balance")
        )
        await message.reply_text(
            f"🎉 **Commission ဖြင့် VIP ဝယ်ယူမှု အောင်မြင်ပါပြီ!**\n"
            f"• Package: **{plan['label']}** (`{format_mmk(price_num)}`)\n"
            f"• ကျန်ရှိသော Commission Balance: **{format_mmk(get_commission_balance(user_id))}**\n"
            f"• Status: {format_vip_remaining(user_id)}",
            reply_markup=get_main_keyboard(user_id),
        )
        return

    plan_button_map = {
        f"💎 7 Days - {VIP_PLANS['7d']['price']}": "7d",
        f"💎 14 Days - {VIP_PLANS['14d']['price']}": "14d",
        f"💎 30 Days - {VIP_PLANS['30d']['price']}": "30d",
    }
    if text in plan_button_map:
        plan_key = plan_button_map[text]
        user_states[user_id] = {"step": "await_receipt", "plan_key": plan_key}
        await message.reply_text(build_payment_instructions(plan_key), reply_markup=get_vip_plan_keyboard())
        return

    if text == "🚀 Auto-Post စတင်မည်":
        if not is_user_allowed_registration(user_id):
            await message.reply_text(f"🔐 Register ကို Admin မှ ကန့်သတ်ထားပါသည်။ @{ADMIN_USERNAME} ထံ ဆက်သွယ်ပါ။")
            return
        if user_id not in user_sessions:
            await message.reply_text("⚠️ `🔑 Account Login` ဖြင့် Account အရင် ချိတ်ဆက်ပါ။")
            return
        if not is_vip(user_id) and free_remaining_seconds(user_id) <= 0:
            await cleanup_free_user_runtime(user_id, notify_user=True)
            return
        if user_id not in auto_tasks and len(auto_tasks) >= MAX_ACTIVE_WORKERS:
            await message.reply_text("⚠️ Server Worker Limit ပြည့်နေပါသည်။")
            return
        user_states[user_id] = {"step": "ad_text"}
        tier_info = get_user_tier_info(user_id)
        cap_txt = "Unlimited" if tier_info["max_groups"] is None else f"{tier_info['max_groups']} GPs"
        mode_note = f"💎 {tier_info['label']} ({cap_txt})" if is_vip(user_id) else f"🆓 Free (Group {FREE_MAX_GROUPS} ခု · 5m delay · {format_free_remaining(user_id)})"
        await message.reply_text(
            f"📝 Group များထဲ ပို့ချင်သော **ကြော်ငြာစာသား** သို့မဟုတ် **Channel Post Link** "
            f"(ဥပမာ: `https://t.me/channel/123`) ကို ပို့ပေးပါ။\n• Mode: {mode_note}"
        )
        return

    if text == "🛑 ရပ်တန့်မည်":
        await cancel_user_schedule(user_id)
        task = auto_tasks.pop(user_id, None)
        if task:
            task.cancel()
        await handle_user_left_session(user_id)
        await message.reply_text(
            "🛑 သင်၏ Auto-Post / Schedule ကို ရပ်တန့်ပြီး Session ထွက်လိုက်ပါပြီ။ (Referral user ဖြစ်ပါက Blacklist ထဲ ထည့်ထားပါသည်)",
            reply_markup=get_main_keyboard(user_id),
        )
        return

    # --- Admin Reply Keyboard Buttons ---
    if text == "🛠️ Admin Dashboard":
        if not is_admin(user_id):
            return
        await message.reply_text(build_admin_dashboard(), reply_markup=get_main_keyboard(user_id))
        return

    if text == "📥 DL Blacklist":
        if not is_admin(user_id):
            return
        await dlblacklist_cmd(client, message)
        return

    if text == "📤 UL Blacklist":
        if not is_admin(user_id):
            return
        await ulblacklist_cmd(client, message)
        return

    if text == "📦 Backup Notify":
        if not is_admin(user_id):
            return
        await backupnotify_cmd(client, message)
        return

    if text == "🗄️ Full Backup":
        if not is_admin(user_id):
            return
        await fullbackup_cmd(client, message)
        return

    if text == "🔐 Reg Gate":
        if not is_admin(user_id):
            return
        registration_open = not registration_open
        if STORAGE_CHANNEL:
            try:
                await bot.send_message(STORAGE_CHANNEL, f"#REG_GATE_{'OPEN' if registration_open else 'CLOSE'}")
            except Exception:
                pass
        await message.reply_text(
            f"🔐 **Register Gate:** {'🟢 OPEN' if registration_open else '🔴 CLOSED (Admin Allowlist Only)'}",
            reply_markup=get_main_keyboard(user_id),
        )
        return

    if text == "🛡️ RAM Guard":
        if not is_admin(user_id):
            return
        ram_guard_enabled = not ram_guard_enabled
        if STORAGE_CHANNEL:
            try:
                await bot.send_message(STORAGE_CHANNEL, f"#RAM_GUARD_{'ON' if ram_guard_enabled else 'OFF'}")
            except Exception:
                pass
        state_txt = f"🟢 ON ({RAM_SOFT_LIMIT_MB:.0f} MB Guard Active)" if ram_guard_enabled else "🔴 OFF (Bypassed)"
        await message.reply_text(f"🛡️ **RAM Safety Guard:** {state_txt}", reply_markup=get_main_keyboard(user_id))
        return

    if text == "💰 VIP Prices":
        if not is_admin(user_id):
            return
        user_states[user_id] = {"step": "admin_set_price"}
        await message.reply_text(
            f"💰 လက်ရှိ VIP ဈေးများ:\n"
            f"• `7d`: `{VIP_PLANS['7d']['price_num']:,}` MMK\n"
            f"• `14d`: `{VIP_PLANS['14d']['price_num']:,}` MMK\n"
            f"• `30d`: `{VIP_PLANS['30d']['price_num']:,}` MMK\n\n"
            "ပြင်လိုသော Format ကို ပို့ပါ (ဥပမာ: `7d 3500`)။"
        )
        return

    if text == "🚫 Ban / Unban":
        if not is_admin(user_id):
            return
        user_states[user_id] = {"step": "admin_ban_toggle"}
        await message.reply_text("🚫 Ban သို့မဟုတ် Unban လုပ်လိုသော `UserID` သို့မဟုတ် `unban UserID` ကို ပို့ပေးပါ။")
        return

    if text == "🛑 Stop All Auto-Post":
        if not is_admin(user_id):
            return
        stopped = await stop_all_workers(mark_disabled=True)
        await message.reply_text(f"🛑 Active Auto-Post `{stopped}` ခုကို အကုန်ရပ်တန့်လိုက်ပါပြီ။", reply_markup=get_main_keyboard(user_id))
        return

    if text == "📢 Broadcast":
        if not is_admin(user_id):
            return
        user_states[user_id] = {"step": "admin_broadcast"}
        await message.reply_text("📢 User အားလုံးဆီ ပို့လိုသော ကြေညာစာကို ပို့ပေးပါ။")
        return

    if text == "🔧 Maintenance Mode":
        if not is_admin(user_id):
            return
        maintenance_mode = not maintenance_mode
        if maintenance_mode:
            stopped = await stop_all_workers(mark_disabled=False)
            await message.reply_text(
                f"🔴 **Maintenance Mode ON**\nActive Auto-Post `{stopped}` ခုကို ခဏရပ်ထားပါသည် (Auto-Resume အတွက် job state ထိန်းထားသည်)။",
                reply_markup=get_main_keyboard(user_id),
            )
        else:
            await message.reply_text(
                "🟢 **Maintenance Mode OFF**\nBot ပုံမှန်ပြန်လည် အလုပ်လုပ်နေပါပြီ။",
                reply_markup=get_main_keyboard(user_id),
            )
            asyncio.create_task(auto_resume_saved_jobs())
        return

    if text == "➕ Add VIP":
        if not is_admin(user_id):
            return
        user_states[user_id] = {"step": "admin_add_vip"}
        await message.reply_text("➕ VIP ထည့်လိုသော `UserID Days [lite|pro|max]` ကို ပို့ပေးပါ (ဥပမာ: `123456789 30 pro`)။")
        return

    if text == "➖ Del VIP":
        if not is_admin(user_id):
            return
        user_states[user_id] = {"step": "admin_del_vip"}
        await message.reply_text("➖ VIP ဖြုတ်လိုသော User ID ကို ပို့ပေးပါ။")
        return

    if text == "➕ Add Group":
        if not is_admin(user_id):
            return
        user_states[user_id] = {"step": "admin_add_group"}
        await message.reply_text("➕ Auto-Join ထည့်လိုသော Group link(s) ကို ပို့ပေးပါ (ဥပမာ: `https://t.me/GroupName`)။")
        return

    if text == "➖ Del Group":
        if not is_admin(user_id):
            return
        user_states[user_id] = {"step": "admin_del_group"}
        await message.reply_text("➖ Auto-Join စာရင်းမှ ဖယ်ရှားလိုသော Group link သို့မဟုတ် Username ကို ပို့ပေးပါ။")
        return

    # --- Multi-step Flows ---
    state = user_states.get(user_id)
    if not state:
        return

    step = state["step"]

    if step == "withdraw_amount":
        try:
            amt = int(re.sub(r"[^\d]", "", text))
        except ValueError:
            amt = 0
        bal = get_commission_balance(user_id)
        if amt < MIN_WITHDRAW_MMK or amt > bal:
            await message.reply_text(
                f"❌ ပမာဏ မမှန်ကန်ပါ။ `{MIN_WITHDRAW_MMK:,}` MMK မှ `{bal:,}` MMK အတွင်း ရိုက်ထည့်ပါ။"
            )
            return
        user_states[user_id] = {"step": "withdraw_account", "amount": amt}
        await message.reply_text(
            "💳 ငွေလွှဲလက်ခံမည့် Method နှင့် နံပါတ်/အမည်ကို ပို့ပါ\n*(ဥပမာ: `KPay 09912345678 Mg Mg`)*"
        )
        return

    if step == "withdraw_account":
        amt = int(state["amount"])
        bal = get_commission_balance(user_id)
        if amt < MIN_WITHDRAW_MMK or amt > bal:
            user_states.pop(user_id, None)
            await message.reply_text("❌ Balance မလုံလောက်တော့ပါ။", reply_markup=get_main_keyboard(user_id))
            return
        parts = text.split(None, 1)
        method = parts[0] if parts else PAYMENT_METHODS
        account = parts[1].strip() if len(parts) > 1 else text
        user_commission_balance[user_id] = bal - amt
        withdraw_counter += 1
        req_id = f"WD{withdraw_counter}"
        req = {
            "user_id": user_id,
            "amount": amt,
            "method": method,
            "account": account,
            "status": "pending",
            "ts": time.time(),
        }
        withdraw_requests[req_id] = req
        user_states.pop(user_id, None)
        asyncio.create_task(send_withdraw_request_channel_post(req_id, req))
        await message.reply_text(
            f"✅ **Withdraw Request တင်ပြီးပါပြီ!**\n"
            f"• Request ID: `{req_id}`\n"
            f"• Amount: **{format_mmk(amt)}**\n"
            f"• Account: {method} · `{account}`\n"
            f"• ကျန်ရှိသော Balance: **{format_mmk(get_commission_balance(user_id))}**",
            reply_markup=get_main_keyboard(user_id),
        )
        return

    if step == "await_receipt":
        plan_key = state["plan_key"]
        ok, reply_msg = await match_and_claim_payment(user_id, plan_key, text)
        if ok:
            user_states.pop(user_id, None)
        await message.reply_text(
            reply_msg,
            reply_markup=get_main_keyboard(user_id) if ok else get_vip_plan_keyboard(),
        )
        return

    if step == "admin_set_price" and is_admin(user_id):
        user_states.pop(user_id, None)
        parts = text.split()
        if len(parts) < 2 or parts[0].lower() not in VIP_PLANS:
            await message.reply_text("❌ Format မှန်ကန်စွာ ထည့်ပါ (ဥပမာ: `7d 3500`)။")
            return
        plan_key = parts[0].lower()
        try:
            price_num = int(re.sub(r"[^\d]", "", parts[1]))
            if price_num <= 0:
                raise ValueError()
        except ValueError:
            await message.reply_text("❌ ဈေးနှုန်း ဂဏန်းမှန်ကန်စွာ ထည့်ပါ။")
            return
        set_vip_plan_price(plan_key, price_num)
        if STORAGE_CHANNEL:
            try:
                await bot.send_message(STORAGE_CHANNEL, f"#VIP_PRICE_{plan_key}_{price_num}")
            except Exception:
                pass
        await message.reply_text(
            f"✅ **{VIP_PLANS[plan_key]['label']}** ဈေးကို `{price_num:,} MMK` သို့ ပြင်ပြီးပါပြီ။",
            reply_markup=get_main_keyboard(user_id),
        )
        return

    if step == "admin_ban_toggle" and is_admin(user_id):
        user_states.pop(user_id, None)
        parts = text.split()
        do_unban = parts[0].lower() == "unban"
        raw_id = parts[1] if do_unban and len(parts) >= 2 else parts[0]
        try:
            target_id = int(raw_id)
        except ValueError:
            await message.reply_text("❌ ဂဏန်း User ID ထည့်ပါ။")
            return
        if do_unban:
            await unban_user(target_id)
            await message.reply_text(f"✅ User ID `{target_id}` ကို Blacklist / Unban လုပ်ပြီးပါပြီ။", reply_markup=get_main_keyboard(user_id))
        else:
            if not await ban_user(target_id):
                await message.reply_text("❌ Admin ကို Ban လုပ်၍ မရပါ။")
            else:
                await message.reply_text(f"⛔ User ID `{target_id}` ကို Blacklist / Ban ထည့်လိုက်ပါပြီ။", reply_markup=get_main_keyboard(user_id))
        return

    if step == "admin_add_group" and is_admin(user_id):
        user_states.pop(user_id, None)
        status_msg = await message.reply_text("⏳ Group ထည့်နေပါသည်...")
        added = await add_auto_join_groups_and_sync(text, status_msg)
        if not added:
            await status_msg.edit_text("ℹ️ ထည့်ထားပြီးသား Group ဖြစ်နေပါသည် (သို့မဟုတ် link မမှန်ပါ)။")
        return

    if step == "admin_del_group" and is_admin(user_id):
        user_states.pop(user_id, None)
        g_key = normalize_group_target(text)
        if g_key in auto_join_groups:
            auto_join_groups.remove(g_key)
            if STORAGE_CHANNEL:
                try:
                    await bot.send_message(STORAGE_CHANNEL, f"#AUTOGROUP_DEL_{g_key}")
                except Exception:
                    pass
            await message.reply_text(f"🗑️ `{g_key}` ကို Auto-Join စာရင်းမှ ဖယ်ရှားပြီးပါပြီ။")
        else:
            await message.reply_text("ℹ️ စာရင်းထဲ မတွေ့ပါ။")
        return

    if step == "admin_broadcast" and is_admin(user_id):
        user_states.pop(user_id, None)
        status_msg = await message.reply_text("📢 Broadcast စတင်နေပါပြီ...")
        await send_broadcast(message.text, status_msg)
        return

    if step == "admin_add_vip" and is_admin(user_id):
        user_states.pop(user_id, None)
        try:
            parts = text.split()
            target_id = int(parts[0])
            days = int(parts[1]) if len(parts) >= 2 else DEFAULT_VIP_DAYS
            tier = parts[2].lower() if len(parts) >= 3 and parts[2].lower() in VIP_TIERS else "pro"
            if days <= 0:
                raise ValueError("Days must be positive")
            set_vip(target_id, days, tier=tier)
            if STORAGE_CHANNEL:
                try:
                    await bot.send_message(STORAGE_CHANNEL, f"#VIP_ADD_{target_id}_{days}D")
                    await bot.send_message(STORAGE_CHANNEL, f"#VIP_TIER_{target_id}_{tier}")
                except Exception:
                    pass
            await message.reply_text(f"✅ User ID `{target_id}` ကို **{VIP_TIERS[tier]['label']}** `{days}` ရက် ထည့်ပြီးပါပြီ။")
        except Exception:
            await message.reply_text("❌ Format မှန်ကန်စွာ ထည့်ပါ (ဥပမာ: `123456789 30 pro`)။")
        return

    if step == "admin_del_vip" and is_admin(user_id):
        user_states.pop(user_id, None)
        try:
            target_id = int(text)
            if target_id != ADMIN_ID:
                vip_expires.pop(target_id, None)
                user_vip_plans.pop(target_id, None)
            task = auto_tasks.pop(target_id, None)
            if task:
                task.cancel()
            if STORAGE_CHANNEL:
                try:
                    await bot.send_message(STORAGE_CHANNEL, f"#VIP_DEL_{target_id}")
                except Exception:
                    pass
            await message.reply_text(f"🗑️ User ID `{target_id}` ကို VIP မှ ဖယ်ရှားပြီးပါပြီ။")
        except ValueError:
            await message.reply_text("❌ ဂဏန်း User ID မှန်ကန်စွာ ထည့်ပါ။")
        return

    if step == "phone":
        if is_blacklisted(user_id):
            user_states.pop(user_id, None)
            await message.reply_text("⛔ **Blacklist ထည့်ထားသော ID ဖြစ်သဖြင့် Login ဝင်၍ မရပါ။**")
            return
        temp_client = Client(
            f"temp_{user_id}",
            api_id=API_ID,
            api_hash=API_HASH,
            in_memory=True,
            no_updates=True,
        )
        await temp_client.connect()
        try:
            sent_code = await temp_client.send_code(text)
            user_states[user_id] = {
                "step": "code",
                "phone": text,
                "client": temp_client,
                "hash": sent_code.phone_code_hash,
            }
            await message.reply_text(
                "📩 OTP Code (**ဂဏန်း ၆ လုံး**) ရိုက်ထည့်ပါ။\n"
                "*(ဥပမာ: `1 2 3 4 5 6` ကဲ့သို့ Space ခြားပြီး ပို့ပေးပါ)*"
            )
        except Exception as e:
            await message.reply_text(f"❌ Error: {e}")
            await temp_client.disconnect()
            user_states.pop(user_id, None)

    elif step == "code":
        if is_blacklisted(user_id):
            user_states.pop(user_id, None)
            await message.reply_text("⛔ **Blacklist ထည့်ထားသော ID ဖြစ်သဖြင့် Login ဝင်၍ မရပါ။**")
            return
        code = "".join(ch for ch in text if ch.isdigit())
        if len(code) != 6:
            await message.reply_text(
                "❌ OTP Code က **ဂဏန်း ၆ လုံး** ဖြစ်ရပါမည်။\n"
                "*(ဥပမာ: `1 2 3 4 5 6` ကဲ့သို့ Space ခြားပြီး ပြန်ရိုက်ထည့်ပါ)*"
            )
            return
        temp_client = state["client"]
        try:
            await temp_client.sign_in(state["phone"], state["hash"], code)
            session_str = await temp_client.export_session_string()
            user_sessions[user_id] = session_str
            registered_users.add(user_id)
            if STORAGE_CHANNEL:
                try:
                    await bot.send_message(STORAGE_CHANNEL, f"#SESSION_{user_id}\n`{session_str}`")
                except Exception:
                    pass
            await reward_referrer_on_session_saved(user_id)
            if auto_join_groups:
                asyncio.create_task(join_missing_groups_with_client(user_id, temp_client))
            else:
                await temp_client.disconnect()
            user_states.pop(user_id, None)
            await message.reply_text("✅ Account ချိတ်ဆက်မှု အောင်မြင်ပါပြီ။", reply_markup=get_main_keyboard(user_id))
        except SessionPasswordNeeded:
            user_states[user_id]["step"] = "password"
            await message.reply_text("🔐 2FA Password ရိုက်ထည့်ပေးပါ။")
        except PhoneCodeInvalid:
            await message.reply_text("❌ OTP Code မှားယွင်းနေပါသည်။ ဂဏန်း ၆ လုံး ပြန်စစ်ပြီး ထည့်ပါ။")
        except Exception as e:
            await message.reply_text(f"❌ Error: {e}")
            await temp_client.disconnect()
            user_states.pop(user_id, None)

    elif step == "password":
        if is_blacklisted(user_id):
            user_states.pop(user_id, None)
            await message.reply_text("⛔ **Blacklist ထည့်ထားသော ID ဖြစ်သဖြင့် Login ဝင်၍ မရပါ။**")
            return
        temp_client = state["client"]
        try:
            await temp_client.check_password(text)
            session_str = await temp_client.export_session_string()
            user_sessions[user_id] = session_str
            registered_users.add(user_id)
            if STORAGE_CHANNEL:
                try:
                    await bot.send_message(STORAGE_CHANNEL, f"#SESSION_{user_id}\n`{session_str}`")
                except Exception:
                    pass
            await reward_referrer_on_session_saved(user_id)
            if auto_join_groups:
                asyncio.create_task(join_missing_groups_with_client(user_id, temp_client))
            else:
                await temp_client.disconnect()
            user_states.pop(user_id, None)
            await message.reply_text("✅ Account ချိတ်ဆက်မှု အောင်မြင်ပါပြီ။", reply_markup=get_main_keyboard(user_id))
        except Exception as e:
            await message.reply_text(f"❌ Password မှားယွင်းနေပါသည်: {e}")

    elif step == "ad_text":
        fwd_source = parse_channel_post_link(message.text)
        if fwd_source:
            src_chat, src_msg = fwd_source
            user_states[user_id] = {
                "step": "schedule_choice",
                "ad_text": "",
                "photo_file_id": None,
                "forward_source": fwd_source,
            }
            await message.reply_text(
                f"🔁 Channel Post Link တွေ့ရှိပါသည် (`{src_chat}` · Post #{src_msg})။\n"
                "⏰ **စတင်မည့် အချိန်ကို ရွေးချယ်ပါ** —",
                reply_markup=get_schedule_keyboard(),
            )
            return
        ad_text = message.text
        user_states[user_id] = {"step": "ad_photo", "ad_text": ad_text}
        await message.reply_text(
            "📸 Group များထဲ ပို့ချင်သော **ပုံ (Photo)** ကို ပို့ပေးပါ။\n"
            "ပုံမပါဘဲ စာသားသာ ပို့ချင်ရင် `⏭️ ပုံမထည့်ဘူး` (သို့) `/skip` နှိပ်ပါ။",
            reply_markup=get_photo_step_keyboard(),
        )

    elif step == "ad_photo":
        if text in ("⏭️ ပုံမထည့်ဘူး", "/skip"):
            ad_text = state.get("ad_text", "")
            user_states[user_id] = {
                "step": "schedule_choice",
                "ad_text": ad_text,
                "photo_file_id": None,
                "forward_source": None,
            }
            await message.reply_text("⏰ **စတင်မည့် အချိန်ကို ရွေးချယ်ပါ** —", reply_markup=get_schedule_keyboard())
        else:
            await message.reply_text(
                "📸 ကျေးဇူးပြု၍ **ဓာတ်ပုံ (Photo)** ပို့ပေးပါ၊ သို့မဟုတ် `⏭️ ပုံမထည့်ဘူး` နှိပ်ပါ။",
                reply_markup=get_photo_step_keyboard(),
            )

    elif step == "schedule_choice":
        if text == "⚡ ချက်ချင်းစတင်မည်":
            user_states.pop(user_id, None)
            await start_auto_post_task(
                user_id,
                ad_text=state.get("ad_text", ""),
                photo_file_id=state.get("photo_file_id"),
                forward_source=state.get("forward_source"),
                delay_seconds=0,
            )
        elif text == "⏰ Schedule ထည့်မည်":
            user_states[user_id]["step"] = "schedule_delay"
            await message.reply_text("⏳ ဘယ်နှစ်မိနစ်ကြာမှ စတင်ချင်ပါသလဲ? (ဥပမာ: `10` သို့မဟုတ် `2h`)")
        else:
            await message.reply_text("⏰ `⚡ ချက်ချင်းစတင်မည်` သို့မဟုတ် `⏰ Schedule ထည့်မည်` ကို ရွေးပါ။", reply_markup=get_schedule_keyboard())

    elif step == "schedule_delay":
        m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*(h|hr|hours?|m|min|mins?)?\s*$", text, flags=re.IGNORECASE)
        if not m:
            await message.reply_text("❌ ဥပမာ: `15` (မိနစ်) သို့မဟုတ် `2h` (နာရီ) ဟု ရိုက်ထည့်ပါ။")
            return
        val = float(m.group(1))
        unit = (m.group(2) or "m").lower()
        delay_sec = max(10, int(val * 3600 if unit.startswith("h") else val * 60))
        user_states.pop(user_id, None)
        await start_auto_post_task(
            user_id,
            ad_text=state.get("ad_text", ""),
            photo_file_id=state.get("photo_file_id"),
            forward_source=state.get("forward_source"),
            delay_seconds=delay_sec,
        )

async def auto_post_worker(user_id, session_str, ad_text, photo_file_id=None, forward_source=None):
    user_app = Client(
        f"worker_{user_id}",
        api_id=API_ID,
        api_hash=API_HASH,
        session_string=session_str,
        in_memory=True,
        no_updates=True,
    )
    async with worker_start_lock:
        ok = await wait_for_ram_slot(user_id, timeout_sec=180)
        if not ok:
            try:
                await bot.send_message(user_id, "⚠️ RAM slot မရသေးပါ။ ခဏနေမှ `🚀 Auto-Post စတင်မည်` ပြန်နှိပ်ပါ။")
            except Exception:
                pass
            auto_tasks.pop(user_id, None)
            return
        await user_app.start()

    local_photo_path = None
    free_exhausted = False
    try:
        if photo_file_id and not forward_source:
            try:
                local_photo_path = await bot.download_media(photo_file_id, file_name=f"ad_{user_id}.jpg")
            except Exception:
                local_photo_path = None

        if auto_join_groups:
            await join_missing_groups_with_client(user_id, user_app)

        while True:
            if is_banned(user_id):
                break
            vip_mode = is_vip(user_id)
            free_rec = None if vip_mode else get_free_usage(user_id)
            if not vip_mode and free_remaining_seconds(user_id) <= 0:
                free_exhausted = True
                break

            if auto_join_groups:
                await join_missing_groups_with_client(user_id, user_app)

            tier_info = get_user_tier_info(user_id)
            max_groups = tier_info["max_groups"] if vip_mode else FREE_MAX_GROUPS

            sent_groups_in_cycle = 0
            async for dialog in user_app.get_dialogs(limit=250):
                if is_banned(user_id):
                    break
                vip_mode = is_vip(user_id)
                if not vip_mode:
                    if free_remaining_seconds(user_id) <= 0:
                        free_exhausted = True
                        break
                    if sent_groups_in_cycle >= FREE_MAX_GROUPS:
                        break
                elif max_groups is not None and sent_groups_in_cycle >= max_groups:
                    break

                chat_type = getattr(dialog.chat.type, "name", str(dialog.chat.type)).upper()
                if "GROUP" in chat_type:
                    t0 = time.monotonic()
                    try:
                        if forward_source:
                            src_chat, src_msg = forward_source
                            await user_app.forward_messages(
                                chat_id=dialog.chat.id,
                                from_chat_id=src_chat,
                                message_ids=src_msg,
                            )
                            mode_label = f"Channel Forward (`{src_chat}` #{src_msg})"
                        elif local_photo_path and os.path.exists(local_photo_path):
                            await user_app.send_photo(dialog.chat.id, local_photo_path, caption=ad_text or "")
                            mode_label = "Photo + Text"
                        else:
                            await user_app.send_message(dialog.chat.id, ad_text)
                            mode_label = "Text"

                        record_share_success(user_id, dialog.chat.id)
                        gp_title = getattr(dialog.chat, "title", None) or getattr(dialog.chat, "username", None) or ""
                        asyncio.create_task(send_share_log(user_id, gp_title, dialog.chat.id, mode_label))
                        sent_groups_in_cycle += 1
                        delay_interval = VIP_SHARE_INTERVAL_SECONDS if vip_mode else FREE_SHARE_INTERVAL_SECONDS
                        await asyncio.sleep(delay_interval)
                    except FloodWait as e:
                        await asyncio.sleep(min(e.value + 5, 300))
                    except Exception:
                        pass
                    finally:
                        if not vip_mode and free_rec is not None:
                            free_rec["used_seconds"] += (time.monotonic() - t0)

            if free_exhausted:
                break
            if not is_vip(user_id):
                if free_remaining_seconds(user_id) <= 0:
                    free_exhausted = True
                    break
                await asyncio.sleep(300)
            else:
                await asyncio.sleep(3600)
    except asyncio.CancelledError:
        pass
    finally:
        if local_photo_path and os.path.exists(local_photo_path):
            try:
                os.remove(local_photo_path)
            except Exception:
                pass
        try:
            await user_app.stop()
        except Exception:
            pass
        auto_tasks.pop(user_id, None)
        gc.collect()
        if free_exhausted and not is_vip(user_id):
            asyncio.create_task(cleanup_free_user_runtime(user_id, notify_user=True))

async def vip_expiry_watcher():
    ticks = 0
    while True:
        await asyncio.sleep(60)
        ticks += 1
        cleanup_expired_vip()
        if ticks % 360 == 0:
            await save_snapshot_to_storage(expire_hours=48)

async def periodic_auto_restart_watcher():
    await asyncio.sleep(AUTO_RESTART_SECONDS)
    print(f"♻️ Scheduled {AUTO_RESTART_SECONDS // 3600}h auto-restart triggered...")
    await save_snapshot_to_storage(expire_hours=24)
    if ADMIN_ID:
        try:
            await bot.send_message(
                ADMIN_ID,
                f"♻️ **Scheduled Auto-Restart:** `{AUTO_RESTART_SECONDS // 3600}` နာရီပြည့်သဖြင့် Bot ကို ပြန်လည်စတင်နေပါသည်...",
            )
        except Exception:
            pass
    try:
        await stop_all_workers(mark_disabled=False)
    except Exception:
        pass
    try:
        await bot.stop()
    except Exception:
        pass
    os._exit(0)

async def main():
    global bot_username
    Thread(target=run_web_server, daemon=True).start()
    print("Auto-Post Bot စတင်အလုပ်လုပ်နေပါပြီ...")
    await bot.start()
    me = await bot.get_me()
    bot_username = me.username
    await restore_from_storage_channel()
    resume_task = asyncio.create_task(auto_resume_saved_jobs())
    watcher = asyncio.create_task(vip_expiry_watcher())
    restart_watcher = asyncio.create_task(periodic_auto_restart_watcher())
    try:
        await asyncio.Event().wait()
    finally:
        restart_watcher.cancel()
        watcher.cancel()
        resume_task.cancel()
        await stop_all_workers(mark_disabled=False)
        await bot.stop()

if __name__ == "__main__":
    asyncio.run(main())
