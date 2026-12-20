import os
import re
import time
import uuid
import base64
import sqlite3
import threading
import logging
from datetime import datetime, timedelta, timezone
from io import BytesIO
from http.server import HTTPServer, BaseHTTPRequestHandler

import requests
import telebot
from telebot.types import (
    InlineKeyboardMarkup,
    InlineKeyboardButton
)

# =====================================================
# CONFIGURATION
# =====================================================

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
PAYZAPI_API_KEY = os.getenv("PAYZAPI_API_KEY", "")

ADMIN_ID = int(os.getenv("ADMIN_ID", "8280336928"))
VIP_GROUP_ID = int(os.getenv("VIP_GROUP_ID", "-1004441232280"))

DB_PATH = os.getenv("DB_PATH", "subscriptions.db")

PAYZAPI_BASE = "https://payzapi.in/api/v1"
PAYMENT_PROVIDER = "paytm"

PAYMENT_EXPIRY_MINUTES = 5
PAYMENT_CHECK_INTERVAL = 10

DEMO_LINK = "https://t.me/+YbsAOLv2JJEwZGE1"
SUPPORT_LINK = "https://t.me/VIPSUPPORRTBOT"

PLANS = {
    "monthly": {
        "name": "Monthly",
        "price": 199,
        "days": 30
    },
    "three_months": {
        "name": "3 Months",
        "price": 499,
        "days": 90
    },
    "yearly": {
        "name": "12 Months",
        "price": 999,
        "days": 365
    }
}

if not BOT_TOKEN or not PAYZAPI_API_KEY:
    raise RuntimeError("BOT_TOKEN and PAYZAPI_API_KEY are required.")

bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)

payment_lock = threading.RLock()


# =====================================================
# DATABASE
# =====================================================

def db():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def columns(conn, table):
    return {
        row["name"]
        for row in conn.execute(
            f"PRAGMA table_info({table})"
        ).fetchall()
    }


def add_column(conn, table, name, definition):
    if name not in columns(conn, table):
        conn.execute(
            f"ALTER TABLE {table} ADD COLUMN {name} {definition}"
        )


def init_db():
    with db() as conn:
        # Existing subscription table is preserved.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS auto_subscriptions (
                user_id INTEGER PRIMARY KEY,
                plan TEXT,
                expires_at TEXT
            )
        """)

        # Existing payment table is preserved.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS payment_orders (
                client_order_id TEXT PRIMARY KEY,
                provider_order_id TEXT UNIQUE,
                user_id INTEGER,
                plan_key TEXT,
                plan_name TEXT,
                price REAL,
                expected_amount REAL,
                days INTEGER,
                status TEXT,
                payment_url TEXT,
                qr_data TEXT,
                created_at TEXT,
                expires_at TEXT,
                invite_link TEXT
            )
        """)

        # Add new fields without deleting old records.
        additions = {
            "qr_message_id": "INTEGER",
            "screenshot_file_id": "TEXT",
            "screenshot_submitted": "INTEGER DEFAULT 0",
            "payment_verified": "INTEGER DEFAULT 0",
            "admin_approved": "INTEGER DEFAULT 0",
            "admin_notified": "INTEGER DEFAULT 0",
            "expiry_notified": "INTEGER DEFAULT 0",
            "invite_sent": "INTEGER DEFAULT 0"
        }

        for name, definition in additions.items():
            add_column(conn, "payment_orders", name, definition)

        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_orders_user
            ON payment_orders(user_id)
        """)

        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_orders_status
            ON payment_orders(status)
        """)

    logging.info("Database initialized: %s", DB_PATH)


# =====================================================
# HELPERS
# =====================================================

def now_utc():
    return datetime.now(timezone.utc)


def iso(dt):
    return dt.isoformat()


def parse_date(value):
    if not value:
        return None

    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def get_order(order_id):
    with db() as conn:
        row = conn.execute(
            "SELECT * FROM payment_orders WHERE client_order_id=?",
            (order_id,)
        ).fetchone()
        return dict(row) if row else None


def get_user_subscription(user_id):
    with db() as conn:
        row = conn.execute(
            "SELECT * FROM auto_subscriptions WHERE user_id=?",
            (user_id,)
        ).fetchone()
        return dict(row) if row else None


def support_keyboard():
    kb = InlineKeyboardMarkup()
    kb.add(
        InlineKeyboardButton(
            "💬 CONTACT SUPPORT",
            url=SUPPORT_LINK
        )
    )
    return kb


def main_keyboard():
    kb = InlineKeyboardMarkup(row_width=1)
    kb.add(
        InlineKeyboardButton(
            "🛒 But Now (UPI)",
            callback_data="buy"
        ),
        InlineKeyboardButton(
            "📺 DEMO",
            url=DEMO_LINK
        ),
        InlineKeyboardButton(
            "🔎 My Plan",
            callback_data="my_plan"
        ),
        InlineKeyboardButton(
            "💬 Contact Support",
            url=SUPPORT_LINK
        )
    )
    return kb


def plans_keyboard():
    kb = InlineKeyboardMarkup(row_width=1)

    kb.add(
        InlineKeyboardButton(
            "💎 1 Month — ₹199",
            callback_data="plan_monthly"
        ),
        InlineKeyboardButton(
            "💎 3 Months — ₹499",
            callback_data="plan_three_months"
        ),
        InlineKeyboardButton(
            "💎 12 Months — ₹999",
            callback_data="plan_yearly"
        ),
        InlineKeyboardButton(
            "⬅️ Back",
            callback_data="home"
        )
    )
    return kb


def payment_keyboard(order_id):
    kb = InlineKeyboardMarkup(row_width=1)
    kb.add(
        InlineKeyboardButton(
            "🔍 CHECK PAYMENT",
            callback_data=f"check_{order_id}"
        ),
        InlineKeyboardButton(
            "💬 CONTACT SUPPORT",
            url=SUPPORT_LINK
        )
    )
    return kb


def qr_again_keyboard(order_id):
    kb = InlineKeyboardMarkup(row_width=1)
    kb.add(
        InlineKeyboardButton(
            "🔄 SHOW QR AGAIN",
            callback_data=f"showqr_{order_id}"
        ),
        InlineKeyboardButton(
            "💬 CONTACT SUPPORT",
            url=SUPPORT_LINK
        )
    )
    return kb


def expired_keyboard():
    kb = InlineKeyboardMarkup(row_width=1)
    kb.add(
        InlineKeyboardButton(
            "🆕 GENERATE NEW QR",
            callback_data="buy"
        ),
        InlineKeyboardButton(
            "💬 CONTACT SUPPORT",
            url=SUPPORT_LINK
        )
    )
    return kb


def format_remaining(order):
    expiry = parse_date(order["expires_at"])
    if not expiry:
        return "00:00"

    seconds = max(
        0,
        int((expiry - now_utc()).total_seconds())
    )

    minutes, seconds = divmod(seconds, 60)
    return f"{minutes:02d}:{seconds:02d}"


def payment_caption(order):
    return (
        "📍 <b>Pay & Buy Plan</b>\n\n"
        f"📦 Plan: <b>{order['plan_name']}</b>\n"
        f"⏳ Duration: <b>{order['days']} days</b>\n"
        f"💰 Amount: <b>₹{order['expected_amount']:.0f}</b>\n\n"
        "ℹ️ <b>How to Pay:</b>\n"
        "📱 Scan the QR with any UPI app "
        "(GPay, PhonePe, Paytm…)\n"
        "📹 On this phone? Screenshot the QR, "
        "then use Scan from gallery.\n"
        f"⚠️ Pay exactly ₹{order['expected_amount']:.0f}.\n\n"
        "🛡 Payment is checked automatically.\n"
        "👨‍💼 Admin approval is required for VIP access.\n\n"
        f"📋 Order ID: <code>{order['client_order_id']}</code>\n\n"
        "⏳ Waiting for payment...\n"
        f"⏳ Expires in: <b>{format_remaining(order)}</b>"
    )


# =====================================================
# PAYZAPI
# =====================================================

def payzapi_headers():
    # If your original PayZapi code uses another auth
    # header, change this function to match it.
    return {
        "Authorization": f"Bearer {PAYZAPI_API_KEY}",
        "Content-Type": "application/json"
    }


def create_payzapi_order(amount, client_order_id, user_id, plan_name):
    url = f"{PAYZAPI_BASE}/create"

    payload = {
        "amount": amount,
        "payment_provider": PAYMENT_PROVIDER,
        "client_order_id": client_order_id,
        "customer_name": str(user_id),
        "description": f"VIP {plan_name}",
        "expiry_minutes": PAYMENT_EXPIRY_MINUTES
    }

    response = requests.post(
        url,
        json=payload,
        headers=payzapi_headers(),
        timeout=25
    )

    response.raise_for_status()
    result = response.json()

    if not result.get("ok", True):
        raise RuntimeError(
            result.get("message", "PayZapi create failed")
        )

    data = result.get("data", result)

    provider_order_id = (
        data.get("order_id")
        or data.get("provider_order_id")
    )

    qr_data = data.get("qr_data")
    payment_url = data.get("payment_url")

    if not provider_order_id:
        raise RuntimeError("PayZapi did not return order_id.")

    if not qr_data and not payment_url:
        raise RuntimeError("PayZapi did not return QR data.")

    return {
        "provider_order_id": provider_order_id,
        "qr_data": qr_data,
        "payment_url": payment_url,
        "amount": data.get("payable_amount", data.get("amount", amount))
    }


def check_payzapi_order(provider_order_id):
    response = requests.get(
        f"{PAYZAPI_BASE}/check",
        params={"order_id": provider_order_id},
        headers=payzapi_headers(),
        timeout=20
    )

    response.raise_for_status()
    result = response.json()

    data = result.get("data", result)

    if not result.get("ok", True):
        return None

    return data


# =====================================================
# QR IMAGE
# =====================================================

def qr_to_photo(qr_data, payment_url=None):
    if not qr_data:
        qr_data = payment_url

    if not qr_data:
        raise ValueError("QR data missing.")

    if isinstance(qr_data, str):
        if qr_data.startswith("data:image"):
            qr_data = qr_data.split(",", 1)[1]

        if qr_data.startswith("http://") or qr_data.startswith("https://"):
            response = requests.get(qr_data, timeout=20)
            response.raise_for_status()
            return BytesIO(response.content)

        try:
            image_bytes = base64.b64decode(qr_data)
            if image_bytes:
                return BytesIO(image_bytes)
        except Exception:
            pass

    raise ValueError(
        "Unsupported QR format. Check PayZapi qr_data response."
    )


def delete_qr_message(order):
    message_id = order.get("qr_message_id")
    if not message_id:
        return

    try:
        bot.delete_message(
            order["user_id"],
            message_id
        )
    except Exception:
        logging.info("QR message already deleted or unavailable.")

    with db() as conn:
        conn.execute("""
            UPDATE payment_orders
            SET qr_message_id=NULL
            WHERE client_order_id=?
        """, (order["client_order_id"],))


def show_payment(order_id, user_id):
    order = get_order(order_id)

    if not order or order["user_id"] != user_id:
        return

    if order["status"] != "pending":
        bot.send_message(
            user_id,
            "This payment QR is no longer active."
        )
        return

    expiry = parse_date(order["expires_at"])
    if not expiry or expiry <= now_utc():
        expire_order(order_id)
        return

    try:
        photo = qr_to_photo(
            order["qr_data"],
            order["payment_url"]
        )
        photo.seek(0)

        message = bot.send_photo(
            user_id,
            photo,
            caption=payment_caption(order),
            reply_markup=payment_keyboard(order_id)
        )

        with db() as conn:
            conn.execute("""
                UPDATE payment_orders
                SET qr_message_id=?
                WHERE client_order_id=?
            """, (message.message_id, order_id))

    except Exception as exc:
        logging.exception("QR display error: %s", exc)
        bot.send_message(
            user_id,
            "❌ QR display failed. Please contact support.",
            reply_markup=support_keyboard()
        )


# =====================================================
# CREATE ORDER
# =====================================================

def create_order(user_id, plan_key):
    plan = PLANS[plan_key]

    client_order_id = (
        "PTM" + uuid.uuid4().hex[:14].upper()
    )

    created = now_utc()
    expires = created + timedelta(
        minutes=PAYMENT_EXPIRY_MINUTES
    )

    result = create_payzapi_order(
        plan["price"],
        client_order_id,
        user_id,
        plan["name"]
    )

    with db() as conn:
        conn.execute("""
            INSERT INTO payment_orders (
                client_order_id,
                provider_order_id,
                user_id,
                plan_key,
                plan_name,
                price,
                expected_amount,
                days,
                status,
                payment_url,
                qr_data,
                created_at,
                expires_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            client_order_id,
            result["provider_order_id"],
            user_id,
            plan_key,
            plan["name"],
            plan["price"],
            result["amount"],
            plan["days"],
            "pending",
            result["payment_url"],
            result["qr_data"],
            iso(created),
            iso(expires)
        ))

    show_payment(client_order_id, user_id)


# =====================================================
# EXPIRE ORDER
# =====================================================

def expire_order(order_id):
    order = get_order(order_id)

    if not order or order["status"] != "pending":
        return

    expiry = parse_date(order["expires_at"])
    if expiry and expiry > now_utc():
        return

    with db() as conn:
        conn.execute("""
            UPDATE payment_orders
            SET status='expired'
            WHERE client_order_id=? AND status='pending'
        """, (order_id,))

    delete_qr_message(order)

    order = get_order(order_id)
    if order and not order["expiry_notified"]:
        with db() as conn:
            conn.execute("""
                UPDATE payment_orders
                SET expiry_notified=1
                WHERE client_order_id=?
            """, (order_id,))

        try:
            bot.send_message(
                order["user_id"],
                "⌛ <b>Payment QR Expired</b>\n\n"
                f"📋 Order ID: <code>{order_id}</code>\n"
                "Your payment QR has expired.\n"
                "Please generate a new QR to continue.",
                reply_markup=expired_keyboard()
            )
        except Exception:
            logging.exception("Expiry notification failed.")


# =====================================================
# VERIFY PAYMENT
# =====================================================

def verify_payment(order_id):
    order = get_order(order_id)

    if not order:
        return "not_found"

    if order["payment_verified"]:
        return "verified"

    if order["status"] not in ("pending", "expired"):
        return order["status"]

    try:
        data = check_payzapi_order(
            order["provider_order_id"]
        )
    except Exception:
        logging.exception("PayZapi check failed.")
        return "error"

    if not data:
        return "pending"

    returned_order_id = str(data.get("order_id", ""))
    if returned_order_id and returned_order_id != str(
        order["provider_order_id"]
    ):
        logging.error("PayZapi order ID mismatch.")
        return "mismatch"

    status = str(data.get("status", "")).lower()

    if status in ("completed", "success", "paid"):
        try:
            paid_amount = float(data.get("amount"))
            expected_amount = float(order["expected_amount"])
        except (TypeError, ValueError):
            logging.error("Missing or invalid payment amount.")
            return "amount_error"

        if abs(paid_amount - expected_amount) > 0.01:
            logging.error("Payment amount mismatch for %s", order_id)
            return "amount_mismatch"

        with db() as conn:
            conn.execute("""
                UPDATE payment_orders
                SET payment_verified=1,
                    status='payment_verified'
                WHERE client_order_id=?
                  AND payment_verified=0
            """, (order_id,))

        delete_qr_message(order)

        try:
            bot.send_message(
                order["user_id"],
                "✅ <b>Payment Found!</b>\n\n"
                f"📋 Order ID: <code>{order_id}</code>\n"
                "Your payment is verified by the payment system.\n"
                "Please send your payment screenshot if you "
                "have not already sent it.\n\n"
                "👨‍💼 Admin approval is still required."
            )
        except Exception:
            logging.exception("User verification message failed.")

        order = get_order(order_id)
        if order and order["screenshot_submitted"]:
            notify_admin(order_id)

        return "verified"

    if status in ("expired", "failed", "cancelled"):
        if order["status"] == "pending":
            expire_order(order_id)
        return status

    return "pending"


# =====================================================
# SCREENSHOT AND ADMIN REVIEW
# =====================================================

def notify_admin(order_id):
    order = get_order(order_id)

    if not order:
        return

    if not order["payment_verified"]:
        return

    if not order["screenshot_submitted"]:
        return

    if order["admin_notified"]:
        return

    kb = InlineKeyboardMarkup(row_width=2)
    kb.add(
        InlineKeyboardButton(
            "✅ APPROVE",
            callback_data=f"approve_{order_id}"
        ),
        InlineKeyboardButton(
            "❌ REJECT",
            callback_data=f"reject_{order_id}"
        )
    )

    caption = (
        "🧾 <b>PAYMENT REVIEW</b>\n\n"
        f"👤 User ID: <code>{order['user_id']}</code>\n"
        f"📦 Plan: {order['plan_name']}\n"
        f"💰 Amount: ₹{order['expected_amount']}\n"
        f"📋 Order ID: <code>{order_id}</code>\n"
        "🛡 PayZapi: VERIFIED\n\n"
        "Check the actual transaction in your bank/UPI app "
        "before approving."
    )

    try:
        bot.send_photo(
            ADMIN_ID,
            order["screenshot_file_id"],
            caption=caption,
            reply_markup=kb
        )

        with db() as conn:
            conn.execute("""
                UPDATE payment_orders
                SET admin_notified=1
                WHERE client_order_id=?
            """, (order_id,))

    except Exception:
        logging.exception("Admin screenshot notification failed.")


@bot.message_handler(
    content_types=["photo"],
    func=lambda message: message.chat.type == "private"
)
def rece
