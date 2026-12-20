import os
import time
import uuid
import base64
import sqlite3
import logging
import threading
import math

from io import BytesIO
from contextlib import closing
from datetime import datetime, timedelta, timezone
from http.server import HTTPServer, BaseHTTPRequestHandler

import requests
import telebot
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton


# ==================================================
# CONFIGURATION
# ==================================================

BOT_TOKEN = os.getenv("BOT_TOKEN")
PAYZAPI_API_KEY = os.getenv("PAYZAPI_API_KEY")

PAYZAPI_BASE_URL = "https://payzapi.in/api/v1"
PAYMENT_PROVIDER = "paytm"

ADMIN_ID = int(os.getenv("ADMIN_ID", "8280336928"))
VIP_GROUP_ID = int(os.getenv("VIP_GROUP_ID", "-1004441232280"))

DB_PATH = os.getenv("DB_PATH", "subscriptions.db")

PAYMENT_EXPIRY_MINUTES = 5
PAYMENT_CHECK_INTERVAL = 10
COUNTDOWN_INTERVAL = 30

DEMO_LINK = "https://t.me/+YbsAOLv2JJEwZGE1"
SUPPORT_LINK = "https://t.me/VIPSUPPORRTBOT"

PLANS = {
    "monthly": {
        "name": "Monthly",
        "days": 30,
        "price": 199
    },
    "three_months": {
        "name": "3 Months",
        "days": 90,
        "price": 499
    },
    "yearly": {
        "name": "Yearly",
        "days": 365,
        "price": 999
    }
}

if not BOT_TOKEN:
    raise ValueError("BOT_TOKEN missing!")

if not PAYZAPI_API_KEY:
    raise ValueError("PAYZAPI_API_KEY missing!")

bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML")

db_lock = threading.RLock()
payment_lock = threading.RLock()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)


# ==================================================
# DATABASE
# ==================================================

def db_connect():
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=30000")
    return con


def add_column(con, table, column, definition):
    columns = [
        row["name"]
        for row in con.execute(
            f"PRAGMA table_info({table})"
        ).fetchall()
    ]

    if column not in columns:
        con.execute(
            f"ALTER TABLE {table} ADD COLUMN {column} {definition}"
        )


def init_db():
    os.makedirs(
        os.path.dirname(os.path.abspath(DB_PATH)),
        exist_ok=True
    )

    with closing(db_connect()) as con:

        con.execute("""
            CREATE TABLE IF NOT EXISTS auto_subscriptions (
                user_id INTEGER PRIMARY KEY,
                plan TEXT NOT NULL,
                expires_at TEXT NOT NULL
            )
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS payment_orders (
                client_order_id TEXT PRIMARY KEY,
                provider_order_id TEXT UNIQUE,
                user_id INTEGER NOT NULL,
                plan_key TEXT NOT NULL,
                plan_name TEXT NOT NULL,
                price INTEGER NOT NULL,
                expected_amount REAL NOT NULL,
                days INTEGER NOT NULL,
                status TEXT NOT NULL,
                payment_url TEXT,
                qr_data TEXT,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                invite_link TEXT
            )
        """)

        # Migration for existing database

        add_column(
            con, "payment_orders",
            "qr_message_id", "INTEGER"
        )

        add_column(
            con, "payment_orders",
            "screenshot_file_id", "TEXT"
        )

        add_column(
            con, "payment_orders",
            "screenshot_submitted",
            "INTEGER NOT NULL DEFAULT 0"
        )

        add_column(
            con, "payment_orders",
            "payment_verified",
            "INTEGER NOT NULL DEFAULT 0"
        )

        add_column(
            con, "payment_orders",
            "admin_approved",
            "INTEGER NOT NULL DEFAULT 0"
        )

        add_column(
            con, "payment_orders",
            "admin_notified",
            "INTEGER NOT NULL DEFAULT 0"
        )

        add_column(
            con, "payment_orders",
            "last_countdown_bucket", "INTEGER"
        )

        add_column(
            con, "payment_orders",
            "expiry_notified",
            "INTEGER NOT NULL DEFAULT 0"
        )

        con.commit()


def utc_now():
    return datetime.now(timezone.utc)


def parse_date(value):
    try:
        return datetime.fromisoformat(value)
    except Exception:
        return None


def get_order(client_order_id):
    with closing(db_connect()) as con:
        return con.execute(
            "SELECT * FROM payment_orders WHERE client_order_id=?",
            (client_order_id,)
        ).fetchone()


# ==================================================
# TELEGRAM MENUS
# ==================================================

def main_menu(chat_id, message_id=None):

    text = (
        "🔥 <b>WELCOME TO VIP STORE</b> 🔥\n\n"
        "Welcome! We're glad to have you here.\n\n"
        "✨ Explore our subscription plans.\n"
        "🎯 Check out the demo.\n"
        "⚡ Get support whenever you need assistance.\n\n"
        "👇 Select an option below:"
    )

    keyboard = InlineKeyboardMarkup(row_width=1)

    keyboard.add(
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

    if message_id:
        try:
            bot.edit_message_text(
                text,
                chat_id,
                message_id,
                reply_markup=keyboard
            )
            return
        except Exception:
            pass

    bot.send_message(
        chat_id,
        text,
        reply_markup=keyboard
    )


def plans_menu(chat_id, message_id=None):

    text = (
        "⚡ <b>Vip</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "🔒 Choose your Vip plan and step into exclusive content ✔️\n\n"
        "💎 1 Month — ₹199\n"
        "💎 3 Months — ₹499 (₹166/m 16%) cheaper\n"
        "💎 12 Months — ₹999 (₹83/m 58%) cheaper\n\n"
        "💎 Access our premium video collection\n"
        "⚡️ Instant activation after admin approval\n"
        "🔒 Upgrade now and enjoy a true Vip experience."
    )

    keyboard = InlineKeyboardMarkup()

    keyboard.row(
        InlineKeyboardButton(
            "🎁 Monthly ₹199",
            callback_data="monthly"
        )
    )

    keyboard.row(
        InlineKeyboardButton(
            "🎁 3 Months ₹499",
            callback_data="three_months"
        )
    )

    keyboard.row(
        InlineKeyboardButton(
            "🎁 Yearly ₹999",
            callback_data="yearly"
        )
    )

    keyboard.row(
        InlineKeyboardButton(
            "⬅️ Back",
            callback_data="home"
        )
    )

    if message_id:
        try:
            bot.edit_message_text(
                text,
                chat_id,
                message_id,
                reply_markup=keyboard
            )
            return
        except Exception:
            pass

    bot.send_message(
        chat_id,
        text,
        reply_markup=keyboard
    )


# ==================================================
# MY PLAN
# ==================================================

def show_my_plan(chat_id, user_id, message_id=None):

    with closing(db_connect()) as con:
        sub = con.execute(
            "SELECT * FROM auto_subscriptions WHERE user_id=?",
            (user_id,)
        ).fetchone()

    if sub:
        expiry = parse_date(sub["expires_at"])

        if expiry and expiry > utc_now():

            text = (
                "📋 <b>MY PLAN</b>\n\n"
                f"✅ Plan: {sub['plan']}\n"
                f"📅 Expiry: {expiry.strftime('%d-%m-%Y %H:%M UTC')}\n\n"
                "Your VIP subscription is active."
            )

        else:

            text = (
                "📋 <b>MY PLAN</b>\n\n"
                "❌ Your subscription has expired.\n"
                "Purchase a new plan to get access!"
            )

    else:

        text = (
            "📋 <b>MY PLAN</b>\n\n"
            "❌ No active plan found.\n"
            "Purchase a plan to get access!"
        )

    keyboard = InlineKeyboardMarkup()

    keyboard.add(
        InlineKeyboardButton(
            "⬅️ Back",
            callback_data="home"
        )
    )

    if message_id:
        try:
            bot.edit_message_text(
                text,
                chat_id,
                message_id,
                reply_markup=keyboard
            )
            return
        except Exception:
            pass

    bot.send_message(
        chat_id,
        text,
        reply_markup=keyboard
    )


# ==================================================
# PAYZAPI
# ==================================================

def payzapi_headers():
    return {
        "x-api-key": PAYZAPI_API_KEY,
        "Content-Type": "application/json"
    }


def create_payzapi_order(user_id, plan_key):

    plan = PLANS[plan_key]

    client_order_id = (
        f"VIP-{user_id}-{int(time.time())}-"
        f"{uuid.uuid4().hex[:8]}"
    )

    payload = {
        "amount": plan["price"],
        "payment_provider": PAYMENT_PROVIDER,
        "client_order_id": client_order_id,
        "customer_name": f"VIP User {user_id}",
        "description": f"VIP STORE - {plan['name']}",
        "expiry_minutes": PAYMENT_EXPIRY_MINUTES
    }

    response = requests.post(
        f"{PAYZAPI_BASE_URL}/create",
        json=payload,
        headers=payzapi_headers(),
        timeout=30
    )

    response.raise_for_status()

    data = response.json()

    if not data.get("order_id"):
        raise ValueError(
            f"PayZapi order error: {data}"
        )

    provider_order_id = str(data["order_id"])

    expected_amount = float(
        data.get(
            "payable_amount",
            data.get("amount", plan["price"])
        )
    )

    if expected_amount <= 0:
        raise ValueError("Invalid payment amount")

    now = utc_now()

    expires = now + timedelta(
        minutes=PAYMENT_EXPIRY_MINUTES
    )

    with db_lock:
        with closing(db_connect()) as con:

            con.execute("""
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
                provider_order_id,
                user_id,
                plan_key,
                plan["name"],
                plan["price"],
                expected_amount,
                plan["days"],
                "pending",
                data.get("payment_url"),
                data.get("qr_data"),
                now.isoformat(),
                expires.isoformat()
            ))

            con.commit()

    return client_order_id


# ==================================================
# PAYMENT QR
# ==================================================

def payment_keyboard(order_id):

    keyboard = InlineKeyboardMarkup()

    keyboard.row(
        InlineKeyboardButton(
            "🔍 CHECK PAYMENT",
            callback_data=f"check_{order_id}"
        )
    )

    keyboard.row(
        InlineKeyboardButton(
            "💬 CONTACT SUPPORT",
            url=SUPPORT_LINK
        )
    )

    return keyboard


def payment_caption(order):

    expiry = parse_date(order["expires_at"])

    remaining = 0

    if expiry:
        remaining = max(
            0,
            int((expiry - utc_now()).total_seconds())
        )

    minutes = remaining // 60
    seconds = remaining % 60

    return (
        "📍 <b>Pay & Buy Plan</b>\n\n"
        f"📦 Plan: {order['plan_name']}\n"
        f"⏳ Duration: {order['days']} days\n"
        f"💰 Amount: ₹{order['expected_amount']:.2f}\n\n"
        "ℹ️ <b>How to Pay:</b>\n"
        "📱 Scan the QR above with any UPI app "
        "(GPay, PhonePe, Paytm…)\n"
        "📹 On this phone? Screenshot the QR, "
        "then use Scan from gallery\n"
        f"⚠️ Pay exactly ₹{order['expected_amount']:.2f}, "
        "don't change the amount\n\n"
        "🛡 Payment is checked automatically.\n"
        "👨‍💼 Admin approval is required for VIP access.\n\n"
        f"📋 Order ID: <code>{order['client_order_id']}</code>\n\n"
        "⏳ Waiting for payment...\n\n"
        f"⏳ Expires in: <b>{minutes:02d}:{seconds:02d}</b>"
    )


def delete_qr_message(order):

    message_id = order["qr_message_id"]

    if message_id:
        try:
            bot.delete_message(
                order["user_id"],
                message_id
            )
        except Exception:
            logging.info("QR message already deleted.")

        with closing(db_connect()) as con:
            con.execute("""
                UPDATE payment_orders
                SET qr_message_id=NULL
                WHERE client_order_id=?
            """, (order["client_order_id"],))

            con.commit()


def show_payment(chat_id, order_id):

    order = get_order(order_id)

    if not order:
        return

    if order["status"] != "pending":
        bot.send_message(
            chat_id,
            "❌ This payment order is no longer active."
        )
        return

    expiry = parse_date(order["expires_at"])

    if not expiry or utc_now() >= expiry:
        expire_order(order_id)
        return

    qr_data = order["qr_data"]

    if not qr_data:
        bot.send_message(
            chat_id,
            "⚠️ QR code is unavailable. Please contact support."
        )
        return

    try:

        if qr_data.startswith("data:") and "," in qr_data:
            qr_data = qr_data.split(",", 1)[1]

        qr_bytes = base64.b64decode(qr_data)

        photo = BytesIO(qr_bytes)
        photo.name = "vip_payment_qr.png"

        sent = bot.send_photo(
            chat_id,
            photo,
            caption=payment_caption(order),
            reply_markup=payment_keyboard(order_id)
        )

        bucket = math.ceil(
            PAYMENT_EXPIRY_MINUTES * 60 / COUNTDOWN_INTERVAL
        )

        with closing(db_connect()) as con:

            con.execute("""
                UPDATE payment_orders
                SET qr_message_id=?,
                    last_countdown_bucket=?
                WHERE client_order_id=?
            """, (
                sent.message_id,
                bucket,
                order_id
            ))

            con.commit()

    except Exception:

        logging.exception("QR send error")

        bot.send_message(
            chat_id,
            "⚠️ QR image could not be displayed. "
            "Please contact support."
        )


# ==================================================
# EXPIRED ORDER
# ==================================================

def expire_order(order_id):

    order = get_order(order_id)

    if not order:
        return

    with db_lock:
        with closing(db_connect()) as con:

            cursor = con.execute("""
                UPDATE payment_orders
                SET status='expired',
                    expiry_notified=1
                WHERE client_order_id=?
                AND status='pending'
                AND expiry_notified=0
            """, (order_id,))

            con.commit()

            changed = cursor.rowcount

    if not changed:
        return

    delete_qr_message(order)

    keyboard = InlineKeyboardMarkup()

    keyboard.row(
        InlineKeyboardButton(
            "🔄 GENERATE NEW QR",
            callback_data=f"new_{order_id}"
        )
    )

    keyboard.row(
        InlineKeyboardButton(
            "💬 CONTACT SUPPORT",
            url=SUPPORT_LINK
        )
    )

    bot.send_message(
        order["user_id"],
        "⌛ <b>PAYMENT QR EXPIRED</b>\n\n"
        "Sorry! Your payment QR code has expired.\n\n"
        f"📦 Plan: {order['plan_name']}\n"
        f"💰 Amount: ₹{order['expected_amount']:.2f}\n"
        f"📋 Order ID: <code>{order_id}</code>\n"
        "⏳ Validity: 5 Minutes\n\n"
        "Please generate a new payment QR to continue.",
        reply_markup=keyboard
    )


# ==================================================
# PAYZAPI PAYMENT CHECK
# ==================================================

def check_one_payment(order_id):

    order = get_order(order_id)

    if not order:
        return "error"

    if order["payment_verified"]:
        return "verified"

    try:

        response = requests.get(
            f"{PAYZAPI_BASE_URL}/check",
            params={
                "order_id": order["provider_order_id"]
            },
            headers=payzapi_headers(),
            timeout=20
        )

        response.raise_for_status()

        data = response.json()

        if not data.get("ok"):
            return "error"

        returned_id = str(data.get("order_id", ""))

        if returned_id != str(order["provider_order_id"]):
            logging.error("Provider order mismatch")
            return "error"

        status = str(
            data.get("status", "")
        ).lower()

        if status == "completed":

            try:
                paid_amount = float(
                    data.get(
                        "amount",
                        data.get("payable_amount")
                    )
                )
            except (TypeError, ValueError):
                logging.error("Missing payment amount")
                return "error"

            if abs(
                paid_amount - float(order["expected_amount"])
            ) > 0.001:

                logging.error("Payment amount mismatch")
                return "error"

            with db_lock:
                with closing(db_connect()) as con:

                    con.execute("""
                        UPDATE payment_orders
                        SET status='payment_verified',
                            payment_verified=1,
                            admin_notified=0
                        WHERE client_order_id=?
                        AND payment_verified=0
                        AND status IN ('pending', 'expired')
                    """, (order_id,))

                    con.commit()

            delete_qr_message(order)

            updated = get_order(order_id)

            if updated and updated["screenshot_submitted"]:
                notify_admin_screenshot(order_id)
            else:
                bot.send_message(
                    order["user_id"],
                    "✅ <b>PAYMENT VERIFIED!</b>\n\n"
                    "PayZapi has confirmed your payment.\n\n"
                    "📸 Please send your payment screenshot "
                    "to complete admin verification.\n\n"
                    "Your VIP access will be activated "
                    "after admin approval."
                )

            return "verified"

        elif status == "expired":

            expire_order(order_id)
            return "expired"

        return "pending"

    except Exception:

        logging.exception(
            "Payment check error: %s",
            order_id
        )

        return "error"


# ==================================================
# ADMIN SCREENSHOT REVIEW
# ==================================================

def admin_review_keyboard(order_id):

    keyboard = InlineKeyboardMarkup()

    keyboard.row(
        InlineKeyboardButton(
            "✅ APPROVE",
            callback_data=f"approve_{order_id}"
        ),
        InlineKeyboardButton(
            "❌ REJECT",
            callback_data=f"reject_{order_id}"
        )
    )

    return keyboard


def notify_admin_screenshot(order_id):

    order = get_order(order_id)

    if not order or not order["screenshot_file_id"]:
        return

    if order["admin_notified"]:
        return

    verification = (
        "✅ PayZapi verified"
        if order["payment_verified"]
        else "⏳ PayZapi verification pending"
    )

    caption = (
        "🔔 <b>NEW PAYMENT REQUEST</b>\n\n"
        f"👤 User ID: <code>{order['user_id']}</code>\n"
        f"💎 Plan: {order['plan_name']}\n"
        f"💰 Amount: ₹{order['expected_amount']:.2f}\n"
        f"📋 Order ID: <code>{order_id}</code>\n\n"
        f"🛡 {verification}\n\n"
        "📸 User Payment Screenshot\n\n"
        "Verify the payment in your UPI/bank account "
        "before approving."
    )

    try:

        bot.send_photo(
            ADMIN_ID,
            order["screenshot_file_id"],
            caption=caption,
            reply_markup=admin_review_keyboard(order_id)
        )

        with closing(db_connect()) as con:

            con.execute("""
                UPDATE payment_orders
                SET admin_notified=1
                WHERE client_order_id=?
            """, (order_id,))

            con.commit()

    except Exception:
        logging.exception("Admin notification error")


# ==================================================
# ADMIN APPROVAL
# ==================================================

def fulfill_paid_order(order_id):

    with payment_lock:

        order = get_order(order_id)

        if not order:
            return False

        if order["status"] == "fulfilled":
            return True

        if order["status"] != "invite_pending":
            return False

        if not order["admin_approved"]:
            return False

        try:
            invite = bot.create_chat_invite_link(
                chat_id=VIP_GROUP_ID,
                member_limit=1,
                name=f"VIP-{uuid.uuid4().hex[:8]}"
            )

        except Exception:

            logging.exception("Invite creation error")

            return False

        now = utc_now()

        with db_lock:

            with closing(db_connect()) as con:

                con.execute("BEGIN IMMEDIATE")

                current = con.execute("""
                    SELECT * FROM payment_orders
                    WHERE client_order_id=?
                """, (order_id,)).fetchone()

                if (
                    not current
                    or current["status"] != "invite_pending"
                    or current["status"] == "fulfilled"
                ):

                    con.rollback()

                    try:
                        bot.revoke_chat_invite_link(
                            VIP_GROUP_ID,
                            invite.invite_link
                        )
                    except Exception:
                        pass

                    return False

                old = con.execute("""
                    SELECT expires_at
                    FROM auto_subscriptions
                    WHERE user_id=?
                """, (current["user_id"],)).fetchone()

                old_expiry = (
                    parse_date(old["expires_at"])
                    if old else None
                )

                start_from = (
                    old_expiry
                    if old_expiry and old_expiry > now
                    else now
                )

                new_expiry = start_from + timedelta(
                    days=current["days"]
                )

                con.execute("""
                    INSERT INTO auto_subscriptions (
                        user_id, plan, expires_at
                    )
                    VALUES (?, ?, ?)
                    ON CONFLICT(user_id)
                    DO UPDATE SET
                        plan=excluded.plan,
                        expires_at=excluded.expires_at
                """, (
                    current["user_id"],
                    current["plan_name"],
                    new_expiry.isoformat()
                ))

                con.execute("""
                    UPDATE payment_orders
                    SET status='fulfilled',
                        invite_link=?
                    WHERE client_order_id=?
                    AND status='invite_pending'
                """, (
                    invite.invite_link,
                    order_id
                ))

                con.commit()

        try:

            bot.send_message(
                order["user_id"],
                "🎉 <b>PAYMENT APPROVED!</b>\n\n"
                "Congratulations! Your payment has "
                "been successfully approved by our admin. ❤️\n\n"
                "✅ Payment Status: Approved\n"
                f"💎 Your VIP Plan: {order['plan_name']}\n"
                f"📅 Validity: {order['days']} Days\n"
                f"💰 Amount Paid: ₹{order['expected_amount']:.2f}\n\n"
                "🔐 Your VIP access is now activated!\n\n"
                "👇 Click below to join our exclusive VIP group.\n\n"
                f"{invite.invite_link}\n\n"
                "⚠️ This link allows one successful join."
            )

        except Exception:
            logging.exception("User notification error")

        try:
            bot.send_message(
                ADMIN_ID,
                "✅ <b>VIP ORDER APPROVED</b>\n\n"
                f"User ID: {order['user_id']}\n"
                f"Plan: {order['plan_name']}\n"
                f"Order: <code>{order_id}</code>"
            )
        except Exception:
            pass

        return True


def admin_approve(order_id):

    order = get_order(order_id)

    if not order:
        return False, "Order not found."

    if order["status"] == "fulfilled":
        return True, "Already approved."

    if not order["screenshot_submitted"]:
        return False, "Payment screenshot not received."

    if not order["payment_verified"]:
        return False, (
            "PayZapi has not verified this payment yet. "
            "Please check the actual UPI/bank transaction."
        )

    with db_lock:
        with closing(db_connect()) as con:

            con.execute("""
                UPDATE payment_orders
                SET admin_approved=1,
                    status='invite_pending'
                WHERE client_order_id=?
                AND status='payment_verified'
                AND payment_verified=1
                AND screenshot_submitted=1
            """, (order_id,))

            con.commit()

    success = fulfill_paid_order(order_id)

    if success:
        return True, "Payment approved and VIP invite processed."

    return False, (
        "Approval saved, but invite creation failed. "
        "Bot will retry automatically."
    )


def admin_reject(order_id):

    order = get_order(order_id)

    if not order:
        return False

    if order["status"] == "fulfilled":
        return False

    with db_lock:
        with closing(db_connect()) as con:

            con.execute("""
                UPDATE payment_orders
                SET status='rejected'
                WHERE client_order_id=?
                AND status NOT IN ('fulfilled', 'rejected')
            """, (order_id,))

            con.commit()

    delete_qr_message(order)

    try:

        bot.send_message(
            order["user_id"],
            "❌ <b>PAYMENT REJECTED</b>\n\n"
            "Sorry! Your payment could not be approved.\n\n"
            "Please contact our support team for assistance.\n\n"
            f"📋 Order ID: <code>{order_id}</code>\n"
            f"💬 Support: {SUPPORT_LINK}"
        )

    except Exception:
        logging.exception("Reject notification error")

    return True


# ==================================================
# SCREENSHOT HANDLER
# ==================================================

@bot.message_handler(content_types=["photo"])
def receive_payment_screenshot(message):

    user_id = message.from_user.id

    with closing(db_connect()) as con:

        order = con.execute("""
            SELECT * FROM payment_orders
            WHERE user_id=?
            AND status IN ('pending', 'payment_verified')
            ORDER BY created_at DESC
            LIMIT 1
        """, (user_id,)).fetchone()

    if not order:

        bot.reply_to(
            message,
            "⚠️ No active payment order found.\n"
            "Please purchase a plan first."
        )

        return

    if order["screenshot_submitted"]:

        bot.reply_to(
            message,
            "📸 Your screenshot has already been received.\n"
            "Please wait for admin review."
        )

        return

    file_id = message.photo[-1].file_id

    with closing(db_connect()) as con:

        con.execute("""
            UPDATE payment_orders
            SET screenshot_file_id=?,
                screenshot_submitted=1,
                admin_notified=0
            WHERE client_order_id=?
        """, (
            file_id,
            order["client_order_id"]
        ))

        con.commit()

    bot.reply_to(
        message,
        "📸 <b>PAYMENT SCREENSHOT RECEIVED!</b>\n\n"
        "Your screenshot has been sent to our admin.\n\n"
        "🛡 Payment verification is in progress.\n"
        "⏳ Please wait for admin approval."
    )

    notify_admin_screenshot(
        order["client_order_id"]
    )


# ==================================================
# COUNTDOWN UPDATES
# ==================================================

def update_countdowns():

    with closing(db_connect()) as con:

        orders = con.execute("""
            SELECT * FROM payment_orders
            WHERE status='pending'
            AND qr_message_id IS NOT NULL
        """).fetchall()

    for order in orders:

        expiry = parse_date(order["expires_at"])

        if not expiry:
            continue

        remaining = max(
            0,
            int((expiry - utc_now()).total_seconds())
        )

        bucket = math.ceil(
            remaining / COUNTDOWN_INTERVAL
        )

        if bucket == order["last_countdown_bucket"]:
            continue

        if remaining <= 0:
            expire_order(order["client_order_id"])
            continue

        try:

            bot.edit_message_caption(
                chat_id=order["user_id"],
                message_id=order["qr_message_id"],
                caption=payment_caption(order),
                reply_markup=payment_keyboard(
                    order["client_order_id"]
                )
            )

            with closing(db_connect()) as con:

                con.execute("""
                    UPDATE payment_orders
                    SET last_countdown_bucket=?
                    WHERE client_order_id=?
                """, (
                    bucket,
                    order["client_order_id"]
                ))

                con.commit()

        except Exception:
            logging.debug("Countdown update skipped.")


# ==================================================
# BACKGROUND PAYMENT CHECKER
# ==================================================

def payment_checker():

    while True:

        try:

            with closing(db_connect()) as con:

                orders = con.execute("""
                    SELECT client_order_id, status, expires_at
                    FROM payment_orders
                    WHERE status IN (
                        'pending',
                        'invite_pending'
                    )
                    ORDER BY created_at ASC
                    LIMIT 30
                """).fetchall()

            for order in orders:

                order_id = order["client_order_id"]

                if order["status"] == "pending":

                    check_one_payment(order_id)

                    latest = get_order(order_id)

                    if not latest:
                        continue

                    if latest["status"] == "pending":

                        expiry = parse_date(
                            latest["expires_at"]
                        )

                        if expiry and utc_now() >= expiry:
                            expire_order(order_id)

                elif order["status"] == "invite_pending":

                    fulfill_paid_order(order_id)

            update_countdowns()

        except Exception:
            logging.exception("Payment checker error")

        time.sleep(PAYMENT_CHECK_INTERVAL)


# ==================================================
# TELEGRAM COMMANDS
# ==================================================

@bot.message_handler(commands=["start"])
def start(message):
    main_menu(message.chat.id)


@bot.message_handler(commands=["myplan"])
def myplan_command(message):
    show_my_plan(
        message.chat.id,
        message.from_user.id
    )


# ==================================================
# CALLBACK HANDLER
# ==================================================

@bot.callback_query_handler(func=lambda call: True)
def callbacks(call):

    data = call.data

    bot.answer_callback_query(call.id)

    # Admin approval

    if data.startswith("approve_"):

        if call.from_user.id != ADMIN_ID:
            bot.answer_callback_query(
                call.id,
                "Not authorized!",
                show_alert=True
            )
            return

        order_id = data[len("approve_"):]

        success, result = admin_approve(order_id)

        if success:

            try:
                bot.edit_message_reply_markup(
                    call.message.chat.id,
                    call.message.message_id,
                    reply_markup=None
                )
            except Exception:
                pass

            bot.answer_callback_query(
                call.id,
                "Approved!",
                show_alert=True
            )

        else:

            bot.answer_callback_query(
                call.id,
                result,
                show_alert=True
            )

        return

    # Admin rejection

    if data.startswith("reject_"):

        if call.from_user.id != ADMIN_ID:
            bot.answer_callback_query(
                call.id,
                "Not authorized!",
                show_alert=True
            )
            return

        order_id = data[len("reject_"):]

        success = admin_reject(order_id)

        if success:

            try:
                bot.edit_message_reply_markup(
                    call.message.chat.id,
                    call.message.message_id,
                    reply_markup=None
                )
            except Exception:
                pass

            bot.answer_callback_query(
                call.id,
                "Payment rejected.",
                show_alert=True
            )

        return

    chat_id = call.message.chat.id
    user_id = call.from_user.id
    message_id = call.message.message_id

    # Home

    if data == "home":
        main_menu(chat_id, message_id)
        return

    # Buy plans

    if data == "buy":
        plans_menu(chat_id, message_id)
        return

    # My plan

    if data == "my_plan":
        show_my_plan(
            chat_id,
            user_id,
            message_id
        )
        return

    # Create payment order

    if data in PLANS:

        try:

            bot.edit_message_text(
                "⏳ Generating your payment QR...",
                chat_id,
                message_id
            )

            order_id = create_payzapi_order(
                user_id,
                data
            )

            show_payment(
                chat_id,
                order_id
            )

        except Exception:

            logging.exception("Order creation error")

            bot.send_message(
                chat_id,
                "❌ Payment QR could not be generated.\n"
                "Please try again or contact support."
            )

        return

    # Check payment

    if data.startswith("check_"):

        order_id = data[len("check_"):]

        order = get_order(order_id)

        if not order or order["user_id"] != user_id:
            return

        # Remove old QR message when checking

        delete_qr_message(order)

        result = check_one_payment(order_id)

        if result == "verified":

            updated = get_order(order_id)

            if updated and updated["screenshot_submitted"]:

                notify_admin_screenshot(order_id)

                bot.send_message(
                    chat_id,
                    "✅ <b>PAYMENT VERIFIED!</b>\n\n"
                    "Your screenshot is with our admin.\n"
                    "Please wait for final approval."
                )

            else:

                bot.send_message(
                    chat_id,
                    "✅ <b>PAYMENT VERIFIED!</b>\n\n"
                    "📸 Please send your payment screenshot.\n"
                    "VIP access requires admin approval."
                )

        elif result == "pending":

            keyboard = InlineKeyboardMarkup()

            keyboard.row(
                InlineKeyboardButton(
                    "🔄 SHOW QR AGAIN",
                    callback_data=f"showqr_{order_id}"
                )
            )

            keyboard.row(
                InlineKeyboardButton(
                    "💬 CONTACT SUPPORT",
                    url=SUPPORT_LINK
                )
            )

            bot.send_message(
                chat_id,
                "⏳ <b>PAYMENT STILL PENDING</b>\n\n"
                "No successful payment has been detected yet.\n"
                "Your previous QR message has been removed.\n\n"
                "You can show the same QR again while it is valid.",
                reply_markup=keyboard
            )

        elif result == "expired":

            expire_order(order_id)

        else:

            bot.send_message(
                chat_id,
                "⚠️ Payment status could not be checked.\n"
                "Please try again shortly or contact support."
            )

        return

    # Show same QR again

    if data.startswith("showqr_"):

        order_id = data[len("showqr_"):]

        order = get_order(order_id)

        if not order or order["user_id"] != user_id:
            return

        if order["status"] != "pending":
            bot.send_message(
                chat_id,
                "❌ This QR is no longer active."
            )
            return

        expiry = parse_date(order["expires_at"])

        if not expiry or utc_now() >= expiry:
            expire_order(order_id)
            return

        show_payment(chat_id, order_id)
        return

    # Generate new QR after expiry

    if data.startswith("new_"):

        old_id = data[len("new_"):]

        old_order = get_order(old_id)

        if (
            not old_order
            or old_order["user_id"] != user_id
            or old_order["status"] != "expired"
        ):
            return

        try:

            new_id = create_payzapi_order(
                user_id,
                old_order["plan_key"]
            )

            show_payment(
                chat_id,
                new_id
            )

        except Exception:

            logging.exception("New QR error")

            bot.send_message(
                chat_id,
                "❌ New QR could not be generated. "
                "Please contact support."
            )

        return


# ==================================================
# RENDER HEALTH CHECK SERVER
# ==================================================

class HealthHandler(BaseHTTPRequestHandler):

    def do_GET(self):

        self.send_response(200)
        self.send_header(
            "Content-Type",
            "text/plain"
        )
        self.end_headers()

        self.wfile.write(b"VIP STORE BOT RUNNING")

    def log_message(self, format, *args):
        pass


def start_health_server():

    port = int(os.getenv("PORT", "10000"))

    server = HTTPServer(
        ("0.0.0.0", port),
        HealthHandler
    )

    server.serve_forever()


# ==================================================
# START BOT
# ==================================================

if __name__ == "__main__":

    init_db()

    threading.Thread(
        target=payment_checker,
        daemon=True
    ).start()

    threading.Thread(
        target=start_health_server,
        daemon=True
    ).start()

    logging.info("VIP STORE BOT STARTED")

    bot.infinity_polling(
        skip_pending=True,
        timeout=30,
        long_polling_timeout=30
    )
