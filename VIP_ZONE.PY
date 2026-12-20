import os
import time
import uuid
import sqlite3
import threading
import logging
from datetime import datetime, timedelta, timezone
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse

import requests
import telebot
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton

# ============================================================
# CONFIGURATION — set these as Render Environment Variables
# ============================================================

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
PAYZAPI_API_KEY = os.getenv("PAYZAPI_API_KEY", "").strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "8280336928"))
VIP_GROUP_ID = int(os.getenv("VIP_GROUP_ID", "-1004441232280"))
DB_PATH = os.getenv("DB_PATH", "subscriptions.db")
PORT = int(os.getenv("PORT", "10000"))

PAYZAPI_BASE_URL = os.getenv("PAYZAPI_BASE_URL", "https://payzapi.in/api/v1").rstrip("/")
PAYMENT_PROVIDER = os.getenv("PAYMENT_PROVIDER", "paytm")
PAYMENT_LINK_EXPIRY_MINUTES = 5  # Fixed 5-minute checkout validity
PAYMENT_EXPIRY_SCAN_SECONDS = 10

DEMO_URL = os.getenv("DEMO_URL", "https://t.me/+YbsAOLv2JJEwZGE1")
SUPPORT_URL = os.getenv("SUPPORT_URL", "https://t.me/VIPSUPPORRTBOT")

PLANS = {
    "monthly": {"name": "1 Month", "price": 199, "days": 30},
    "three_months": {"name": "3 Months", "price": 499, "days": 90},
    "yearly": {"name": "12 Months", "price": 999, "days": 365},
}

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN environment variable is missing.")
if not PAYZAPI_API_KEY:
    raise RuntimeError("PAYZAPI_API_KEY environment variable is missing.")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)
log = logging.getLogger("vip-store")
bot = telebot.TeleBot(BOT_TOKEN, threaded=True)

# ============================================================
# DATABASE
# ============================================================

db_lock = threading.RLock()

def db_connect():
    conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with db_lock:
        conn = db_connect()
        cur = conn.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS auto_subscriptions (
                user_id INTEGER PRIMARY KEY,
                plan TEXT NOT NULL,
                expires_at TEXT NOT NULL
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS payment_orders (
                client_order_id TEXT PRIMARY KEY,
                provider_order_id TEXT,
                user_id INTEGER NOT NULL,
                plan_key TEXT NOT NULL,
                plan_name TEXT NOT NULL,
                price INTEGER NOT NULL,
                expected_amount REAL NOT NULL,
                days INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                payment_url TEXT,
                qr_data TEXT,
                upi_link TEXT,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                invite_link TEXT,
                qr_message_id INTEGER,
                screenshot_file_id TEXT,
                screenshot_chat_id INTEGER,
                payment_verified INTEGER NOT NULL DEFAULT 0,
                admin_message_id INTEGER,
                admin_approved INTEGER NOT NULL DEFAULT 0,
                admin_rejected INTEGER NOT NULL DEFAULT 0,
                notified_expired INTEGER NOT NULL DEFAULT 0
            )
        """)
        # Safe migrations for older databases.
        existing = {row["name"] for row in cur.execute("PRAGMA table_info(payment_orders)").fetchall()}
        additions = {
            "provider_order_id": "TEXT",
            "qr_message_id": "INTEGER",
            "screenshot_file_id": "TEXT",
            "screenshot_chat_id": "INTEGER",
            "payment_verified": "INTEGER NOT NULL DEFAULT 0",
            "admin_message_id": "INTEGER",
            "admin_approved": "INTEGER NOT NULL DEFAULT 0",
            "admin_rejected": "INTEGER NOT NULL DEFAULT 0",
            "notified_expired": "INTEGER NOT NULL DEFAULT 0",
            "invite_link": "TEXT",
            "upi_link": "TEXT",
        }
        for col, definition in additions.items():
            if col not in existing:
                cur.execute(f"ALTER TABLE payment_orders ADD COLUMN {col} {definition}")
        conn.commit()
        conn.close()

def get_order(order_id):
    with db_lock:
        conn = db_connect()
        row = conn.execute(
            "SELECT * FROM payment_orders WHERE client_order_id=?",
            (order_id,)
        ).fetchone()
        conn.close()
        return row

def update_order(order_id, **fields):
    if not fields:
        return
    allowed = {
        "provider_order_id", "status", "payment_url", "qr_data", "qr_message_id",
        "screenshot_file_id", "screenshot_chat_id", "payment_verified",
        "admin_message_id", "admin_approved", "admin_rejected", "notified_expired",
        "invite_link", "upi_link"
    }
    fields = {k: v for k, v in fields.items() if k in allowed}
    if not fields:
        return
    sql = ", ".join(f"{k}=?" for k in fields)
    with db_lock:
        conn = db_connect()
        conn.execute(
            f"UPDATE payment_orders SET {sql} WHERE client_order_id=?",
            tuple(fields.values()) + (order_id,)
        )
        conn.commit()
        conn.close()

# ============================================================
# HELPERS / MENUS
# ============================================================

def now_utc():
    return datetime.now(timezone.utc)

def dt_string(value):
    return value.astimezone(timezone.utc).isoformat()

def parse_dt(value):
    try:
        return datetime.fromisoformat(value)
    except Exception:
        return now_utc()

def main_menu():
    kb = InlineKeyboardMarkup()
    kb.row(InlineKeyboardButton("🛒 Buy Now (UPI)", callback_data="buy"))
    kb.row(InlineKeyboardButton("📺 DEMO", url=DEMO_URL))
    kb.row(InlineKeyboardButton("🔎 My Plan", callback_data="my_plan"))
    kb.row(InlineKeyboardButton("💬 Contact Support", url=SUPPORT_URL))
    return kb

def support_keyboard():
    kb = InlineKeyboardMarkup()
    kb.add(InlineKeyboardButton("💬 CONTACT SUPPORT", url=SUPPORT_URL))
    return kb

def plan_menu():
    kb = InlineKeyboardMarkup()
    kb.row(InlineKeyboardButton("🎁 1 Month — ₹199", callback_data="plan:monthly"))
    kb.row(InlineKeyboardButton("🎁 3 Months — ₹499", callback_data="plan:three_months"))
    kb.row(InlineKeyboardButton("🎁 12 Months — ₹999", callback_data="plan:yearly"))
    kb.row(InlineKeyboardButton("⬅️ Back", callback_data="home"))
    return kb

def payment_link_keyboard(payment_url):
    kb = InlineKeyboardMarkup()
    kb.row(InlineKeyboardButton("💳 PAY NOW", url=payment_url))
    kb.row(InlineKeyboardButton("💬 CONTACT SUPPORT", url=SUPPORT_URL))
    return kb

def expired_keyboard():
    kb = InlineKeyboardMarkup()
    kb.row(InlineKeyboardButton("🔄 GENERATE NEW PAYMENT LINK", callback_data="buy"))
    kb.row(InlineKeyboardButton("💬 CONTACT SUPPORT", url=SUPPORT_URL))
    return kb

def admin_keyboard(order_id):
    kb = InlineKeyboardMarkup()
    kb.row(
        InlineKeyboardButton("✅ APPROVE", callback_data=f"approve:{order_id}"),
        InlineKeyboardButton("❌ REJECT", callback_data=f"reject:{order_id}")
    )
    return kb

def send_home(chat_id):
    bot.send_message(
        chat_id,
        "🔥 WELCOME TO VIP STORE 🔥\n\n"
        "Welcome! We're glad to have you here.\n\n"
        "✨ Explore our subscription plans.\n\n"
        "🎯 Check out the demo.\n\n"
        "⚡ Get support whenever you need assistance.\n\n"
        "👇 Select an option below:",
        reply_markup=main_menu()
    )

# ============================================================
# PAYZAPI INTEGRATION
# API contract used here: POST /create and GET /check.
# Confirm against your PayZapi dashboard/API docs if their
# response fields or check query parameter differ.
# ============================================================

def payzapi_headers():
    return {
        "x-api-key": PAYZAPI_API_KEY,
        "Content-Type": "application/json"
    }

def create_payzapi_order(user_id, plan, client_order_id):
    """
    PayZapi documented contract:
      POST /api/v1/create with x-api-key.
      Response normally contains root-level order_id, amount,
      payable_amount, payment_url, upi_link and qr_data.
    """
    payload = {
        "amount": float(plan["price"]),
        "payment_provider": PAYMENT_PROVIDER,
        "client_order_id": client_order_id,
        "customer_name": f"Telegram User {user_id}",
        "description": f"VIP {plan['name']} subscription",
        "expiry_minutes": PAYMENT_LINK_EXPIRY_MINUTES
    }

    response = requests.post(
        f"{PAYZAPI_BASE_URL}/create",
        headers=payzapi_headers(),
        json=payload,
        timeout=25
    )
    try:
        data = response.json()
    except ValueError:
        raise RuntimeError(
            f"PayZapi returned non-JSON response (HTTP {response.status_code})."
        )

    if not response.ok:
        raise RuntimeError(
            f"PayZapi create failed: HTTP {response.status_code}: {str(data)[:700]}"
        )
    if not isinstance(data, dict) or data.get("ok") is False:
        raise RuntimeError(f"PayZapi rejected create request: {str(data)[:700]}")

    # Current PayZapi docs show root-level fields; also accept nested `data`.
    body = data.get("data") if isinstance(data.get("data"), dict) else data

    provider_id = body.get("order_id") or body.get("id")
    payment_url = body.get("payment_url")
    upi_link = body.get("upi_link") or body.get("upi_url")
    qr_data = body.get("qr_data") or body.get("qr_code") or body.get("qr")

    if not provider_id:
        raise RuntimeError(f"PayZapi response missing order_id: {str(data)[:700]}")
    if not payment_url:
        raise RuntimeError(
            f"PayZapi response missing payment_url: {str(data)[:700]}"
        )

    # PayZapi can add a unique paise offset to payable_amount.
    payable_amount = body.get("payable_amount", body.get("amount", plan["price"]))
    try:
        payable_amount = float(payable_amount)
    except (TypeError, ValueError):
        payable_amount = float(plan["price"])

    return provider_id, payment_url, qr_data, upi_link, payable_amount

def check_payzapi_order(order):
    # PayZapi docs: GET /api/v1/check?order_id=<PayZapi order_id>
    params = {"order_id": order["provider_order_id"] or order["client_order_id"]}
    response = requests.get(
        f"{PAYZAPI_BASE_URL}/check",
        headers=payzapi_headers(),
        params=params,
        timeout=20
    )
    try:
        data = response.json()
    except ValueError:
        raise RuntimeError(
            f"PayZapi check returned non-JSON response (HTTP {response.status_code})."
        )
    if not response.ok:
        raise RuntimeError(
            f"PayZapi check failed: HTTP {response.status_code}: {str(data)[:500]}"
        )

    body = data.get("data") if isinstance(data, dict) and isinstance(data.get("data"), dict) else data
    status = str(body.get("status", "")).strip().lower()
    paid = status in {"completed", "paid", "success", "successful", "captured"}

    # Prefer payable_amount because PayZapi may add a unique paise offset.
    amount = body.get("payable_amount", body.get("amount", body.get("paid_amount")))
    try:
        amount_ok = (
            amount is not None
            and abs(float(amount) - float(order["expected_amount"])) < 0.01
        )
    except (TypeError, ValueError):
        amount_ok = False

    return bool(data.get("ok", True) and paid and amount_ok), data


# ============================================================
# ORDER CREATION / DISPLAY
# ============================================================

def create_order_for_user(user_id, plan_key):
    plan = PLANS[plan_key]
    order_id = "VIP" + uuid.uuid4().hex[:12].upper()
    created = now_utc()
    expires = created + timedelta(minutes=PAYMENT_LINK_EXPIRY_MINUTES)

    provider_id, payment_url, qr_data, upi_link, payable_amount = create_payzapi_order(
        user_id, plan, order_id
    )

    with db_lock:
        conn = db_connect()
        conn.execute("""
            INSERT INTO payment_orders
            (client_order_id, provider_order_id, user_id, plan_key, plan_name,
             price, expected_amount, days, status, payment_url, qr_data, upi_link,
             created_at, expires_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?)
        """, (
            order_id, provider_id, user_id, plan_key, plan["name"],
            plan["price"], payable_amount, plan["days"], payment_url, qr_data, upi_link,
            dt_string(created), dt_string(expires)
        ))
        conn.commit()
        conn.close()
    return order_id

def show_order_payment_link(chat_id, order_id):
    order = get_order(order_id)
    if not order:
        bot.send_message(chat_id, "❌ Order not found. Please create a new payment link.")
        return
    if not order["payment_url"]:
        raise RuntimeError("PayZapi did not return a hosted payment URL.")
    expires = parse_dt(order["expires_at"])
    if now_utc() >= expires:
        update_order(order_id, status="expired")
        bot.send_message(
            chat_id,
            f"⌛ This payment link has expired.\nOrder ID: {order_id}\nPlease generate a new link.",
            reply_markup=expired_keyboard()
        )
        return
    remaining = max(0, int((expires - now_utc()).total_seconds()))
    mins, secs = divmod(remaining, 60)
    message = (
        "💳 *Complete your payment*\n\n"
        f"📦 Plan: {order['plan_name']}\n"
        f"💰 Amount: ₹{order['expected_amount']:.2f}\n"
        f"🧾 Order ID: `{order_id}`\n"
        f"⏳ Link valid for: {mins}:{secs:02d}\n\n"
        "1. Tap PAY NOW and complete payment.\n"
        "2. Return to this chat and send your payment screenshot.\n"
        "3. Admin will verify the actual transaction and approve your VIP access.\n\n"
        "⚠️ Screenshot alone does not guarantee approval."
    )
    bot.send_message(
        chat_id, message, parse_mode="Markdown",
        reply_markup=payment_link_keyboard(order["payment_url"])
    )

def expire_order(order_id, notify=False):
    """Expire one order once and notify the user with the SAME order ID."""
    order = get_order(order_id)
    if not order or order["status"] in ("approved", "rejected"):
        return

    # Keep screenshot_received intact so the admin can still review a payment
    # screenshot submitted before expiry. Pending orders become expired.
    if order["status"] == "pending":
        update_order(order_id, status="expired")

    if notify and not order["notified_expired"]:
        try:
            bot.send_message(
                order["user_id"],
                "⌛ *Your 5-minute payment link has expired.*\n\n"
                f"🧾 Order ID: `{order_id}`\n\n"
                "This order is now closed for new payments. If you already paid, "
                "contact support and mention this same Order ID. Otherwise, "
                "generate a new payment link.",
                parse_mode="Markdown", reply_markup=expired_keyboard()
            )
            update_order(order_id, notified_expired=1)
        except Exception as exc:
            log.warning("Expiry notification failed for %s: %s", order_id, exc)


def payment_expiry_checker():
    """Check pending checkout deadlines and send one expiry notice per order."""
    while True:
        try:
            with db_lock:
                conn = db_connect()
                rows = conn.execute("""
                    SELECT client_order_id, expires_at
                    FROM payment_orders
                    WHERE status IN ('pending', 'screenshot_received')
                      AND admin_approved=0 AND admin_rejected=0
                      AND notified_expired=0
                """).fetchall()
                conn.close()
            now = now_utc()
            for row in rows:
                try:
                    if now >= parse_dt(row["expires_at"]):
                        expire_order(row["client_order_id"], notify=True)
                except Exception:
                    log.exception("Could not expire payment order %s", row["client_order_id"])
        except Exception:
            log.exception("Payment expiry checker loop failed")
        time.sleep(PAYMENT_EXPIRY_SCAN_SECONDS)


# ============================================================
# PAYMENT SCREENSHOT + ADMIN REVIEW
# ============================================================

def notify_admin_for_screenshot(order_id):
    order = get_order(order_id)
    if not order or not order["screenshot_file_id"]:
        return
    if order["admin_message_id"] or order["admin_approved"] or order["admin_rejected"]:
        return
    caption = (
        "🔔 *New payment screenshot — manual verification required*\n\n"
        f"👤 User ID: `{order['user_id']}`\n"
        f"📦 Plan: {order['plan_name']}\n"
        f"💰 Expected amount: ₹{order['expected_amount']:.2f}\n"
        f"🧾 Order ID: `{order_id}`\n\n"
        "Check your bank / UPI merchant account and verify the actual credit before approving."
    )
    try:
        sent = bot.send_photo(
            ADMIN_ID, order["screenshot_file_id"], caption=caption,
            parse_mode="Markdown", reply_markup=admin_keyboard(order_id)
        )
        update_order(order_id, admin_message_id=sent.message_id, status="screenshot_received")
    except Exception as exc:
        log.exception("Could not notify admin: %s", exc)


def activate_subscription(order):
    user_id = int(order["user_id"])
    now = now_utc()
    with db_lock:
        conn = db_connect()
        old = conn.execute(
            "SELECT expires_at FROM auto_subscriptions WHERE user_id=?",
            (user_id,)
        ).fetchone()
        start = now
        if old:
            old_expiry = parse_dt(old["expires_at"])
            if old_expiry > now:
                start = old_expiry
        expiry = start + timedelta(days=int(order["days"]))
        conn.execute("""
            INSERT INTO auto_subscriptions(user_id, plan, expires_at)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                plan=excluded.plan, expires_at=excluded.expires_at
        """, (user_id, order["plan_name"], dt_string(expiry)))
        conn.commit()
        conn.close()

    invite = order["invite_link"]
    if not invite:
        try:
            link_obj = bot.create_chat_invite_link(
                VIP_GROUP_ID,
                member_limit=1,
                expire_date=int(time.time()) + 86400
            )
            invite = link_obj.invite_link
            update_order(order["client_order_id"], invite_link=invite)
        except Exception as exc:
            log.exception("Invite link creation failed: %s", exc)
            invite = None

    update_order(order["client_order_id"], status="approved", admin_approved=1)
    text = (
        "🎉 *Your VIP subscription is approved!*\n\n"
        f"📦 Plan: {order['plan_name']}\n"
        f"⏳ Duration: {order['days']} days\n"
        f"🧾 Order ID: `{order['client_order_id']}`\n"
    )
    if invite:
        text += f"\n🔗 Your one-time VIP invite link:\n{invite}"
    else:
        text += "\nPlease contact support to receive your VIP invite link."
    bot.send_message(user_id, text, parse_mode="Markdown", reply_markup=support_keyboard())

# ============================================================
# TELEGRAM HANDLERS
# ============================================================

@bot.message_handler(commands=["start"])
def start_handler(message):
    send_home(message.chat.id)

@bot.callback_query_handler(func=lambda call: call.data == "home")
def home_callback(call):
    bot.answer_callback_query(call.id)
    send_home(call.message.chat.id)

@bot.callback_query_handler(func=lambda call: call.data == "buy")
def buy_callback(call):
    bot.answer_callback_query(call.id)
    bot.send_message(
        call.message.chat.id,
        "⚡ *Vip*\n"
        "━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "🔒 Choose your Vip plan and step into exclusive content ✔️\n\n"
        "💎 1 Month — ₹199\n"
        "💎 3 Months — ₹499 (₹166/m, 16% cheaper)\n"
        "💎 12 Months — ₹999 (₹83/m, 58% cheaper)\n\n"
        "💎 Access our premium video collection\n"
        "⚡️ Admin payment verification and approval required\n"
        "🔒 Upgrade now and enjoy a true Vip experience.",
        parse_mode="Markdown",
        reply_markup=plan_menu()
    )

@bot.callback_query_handler(func=lambda call: call.data.startswith("plan:"))
def plan_callback(call):
    bot.answer_callback_query(call.id)
    plan_key = call.data.split(":", 1)[1]
    if plan_key not in PLANS:
        return
    loading_message = bot.send_message(
        call.message.chat.id, "⏳ Generating your secure payment link..."
    )
    try:
        order_id = create_order_for_user(call.from_user.id, plan_key)
        show_order_payment_link(call.message.chat.id, order_id)
    except Exception as exc:
        log.exception("Order creation failed (PayZapi payment-link creation)")
        bot.send_message(
            call.message.chat.id,
            "❌ Payment link generate nahi ho sakya. Thodi der baad try karo ya support naal contact karo.",
            reply_markup=support_keyboard()
        )
    finally:
        try:
            bot.delete_message(call.message.chat.id, loading_message.message_id)
        except Exception as delete_exc:
            log.info("Could not delete payment-link loading message: %s", delete_exc)


@bot.callback_query_handler(func=lambda call: call.data.startswith("check:"))
def legacy_check_callback(call):
    bot.answer_callback_query(
        call.id,
        "Please send your payment screenshot. Admin will verify it manually.",
        show_alert=True
    )


@bot.callback_query_handler(func=lambda call: call.data.startswith("approve:"))
def approve_callback(call):
    if call.from_user.id != ADMIN_ID:
        bot.answer_callback_query(call.id, "Not authorized.", show_alert=True)
        return
    order_id = call.data.split(":", 1)[1]
    order = get_order(order_id)
    if not order or not order["screenshot_file_id"]:
        bot.answer_callback_query(call.id, "Payment screenshot is missing.", show_alert=True)
        return
    if order["admin_approved"] or order["admin_rejected"]:
        bot.answer_callback_query(call.id, "This order was already reviewed.")
        return
    try:
        activate_subscription(order)
        bot.answer_callback_query(call.id, "Approved.")
        bot.edit_message_reply_markup(
            call.message.chat.id, call.message.message_id, reply_markup=None
        )
        bot.send_message(ADMIN_ID, f"✅ Order {order_id} approved.")
    except Exception as exc:
        log.exception("Approval failed")
        bot.answer_callback_query(call.id, "Approval failed. Check bot logs.", show_alert=True)

@bot.callback_query_handler(func=lambda call: call.data.startswith("reject:"))
def reject_callback(call):
    if call.from_user.id != ADMIN_ID:
        bot.answer_callback_query(call.id, "Not authorized.", show_alert=True)
        return
    order_id = call.data.split(":", 1)[1]
    order = get_order(order_id)
    if not order or not order["screenshot_file_id"]:
        bot.answer_callback_query(call.id, "Payment screenshot is missing.", show_alert=True)
        return
    if order["admin_approved"] or order["admin_rejected"]:
        bot.answer_callback_query(call.id, "This order was already reviewed.")
        return
    update_order(order_id, admin_rejected=1, status="rejected")
    try:
        bot.send_message(
            order["user_id"],
            f"❌ Your payment/order was rejected.\nOrder ID: {order_id}\nPlease contact support.",
            reply_markup=support_keyboard()
        )
        bot.edit_message_reply_markup(
            call.message.chat.id, call.message.message_id, reply_markup=None
        )
    except Exception as exc:
        log.warning("Reject notification failed: %s", exc)
    bot.answer_callback_query(call.id, "Rejected.")

@bot.callback_query_handler(func=lambda call: call.data == "my_plan")
def my_plan_callback(call):
    bot.answer_callback_query(call.id)
    with db_lock:
        conn = db_connect()
        row = conn.execute(
            "SELECT plan, expires_at FROM auto_subscriptions WHERE user_id=?",
            (call.from_user.id,)
        ).fetchone()
        conn.close()
    if not row:
        bot.send_message(call.message.chat.id, "You do not have an active VIP subscription.")
        return
    expiry = parse_dt(row["expires_at"])
    if expiry <= now_utc():
        bot.send_message(call.message.chat.id, "Your VIP subscription has expired.")
        return
    bot.send_message(
        call.message.chat.id,
        f"💎 Plan: {row['plan']}\n⏳ Expires: {expiry.strftime('%d %b %Y, %H:%M UTC')}"
    )

@bot.message_handler(content_types=["photo"], func=lambda message: message.chat.type == "private")
def receive_payment_screenshot(message):
    with db_lock:
        conn = db_connect()
        row = conn.execute("""
            SELECT * FROM payment_orders
            WHERE user_id=? AND status IN ('pending', 'expired', 'screenshot_received')
              AND admin_approved=0 AND admin_rejected=0
            ORDER BY created_at DESC LIMIT 1
        """, (message.from_user.id,)).fetchone()
        conn.close()
    if not row:
        bot.reply_to(
            message,
            "No active payment order found. Please select a plan and create a new payment link.",
            reply_markup=main_menu()
        )
        return
    order_id = row["client_order_id"]
    update_order(
        order_id,
        screenshot_file_id=message.photo[-1].file_id,
        screenshot_chat_id=message.chat.id
    )
    notify_admin_for_screenshot(order_id)
    bot.reply_to(
        message,
        f"📸 Screenshot received for Order ID {order_id}.\n\n"
        "Admin will check the actual payment in the merchant/bank account. VIP access will be sent only after approval."
    )


# ============================================================
# RENDER HEALTH CHECK + START
# ============================================================

class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"VIP Telegram bot is running")

    def log_message(self, format, *args):
        return

def start_health_server():
    server = HTTPServer(("0.0.0.0", PORT), HealthHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    log.info("Health server listening on port %s", PORT)

if __name__ == "__main__":
    init_db()
    start_health_server()
    threading.Thread(target=payment_expiry_checker, daemon=True).start()
    log.info("Payment-link expiry checker started (5-minute links).")
    log.info("Starting Telegram bot polling...")
    bot.infinity_polling(skip_pending=True, timeout=30, long_polling_timeout=30)
