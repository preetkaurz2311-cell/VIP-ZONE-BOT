import os
import sqlite3
import threading
import math
import time
import uuid
import logging
from decimal import Decimal, InvalidOperation
from datetime import datetime, timedelta

import requests
import telebot
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton

# =========================================================
# CONFIGURATION
# =========================================================
TOKEN = os.getenv("BOT_TOKEN")
PAYZAPI_KEY = os.getenv("PAYZAPI_KEY")

if not TOKEN:
    raise ValueError("BOT_TOKEN environment variable is missing!")
if not PAYZAPI_KEY:
    raise ValueError("PAYZAPI_KEY environment variable is missing!")

bot = telebot.TeleBot(TOKEN)

ADMIN_ID = 8280336928
VIP_GROUP_ID = -1004441232280
DEMO_LINK = "https://t.me/+YbsAOLv2JJEwZGE1"
SUPPORT_LINK = "https://t.me/VIPSUPPORRTBOT"

PAYZAPI_BASE_URL = os.getenv(
    "PAYZAPI_BASE_URL", "https://payzapi.in/api/v1"
).rstrip("/")
PAYZAPI_PROVIDER = os.getenv("PAYZAPI_PROVIDER", "paytm").lower()
PAYMENT_EXPIRY_MINUTES = int(os.getenv("PAYMENT_EXPIRY_MINUTES", "15"))
PAYMENT_POLL_SECONDS = int(os.getenv("PAYMENT_POLL_SECONDS", "8"))

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
QR_IMAGE_PATH = os.path.join(BASE_DIR, "qr.png")
DB_PATH = os.getenv("DB_PATH", os.path.join(BASE_DIR, "subscriptions.db"))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)
log = logging.getLogger("vip_store")

# One SQLite connection shared by handlers; all DB access is protected.
conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)
conn.row_factory = sqlite3.Row
db_lock = threading.RLock()

# =========================================================
# DATABASE SETUP / MIGRATION
# =========================================================
with db_lock:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS subscriptions (
            user_id INTEGER PRIMARY KEY,
            plan TEXT NOT NULL,
            expiry TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS drafts (
            user_id INTEGER PRIMARY KEY,
            plan TEXT NOT NULL,
            price INTEGER NOT NULL,
            days INTEGER NOT NULL
        )
    """)
    # Retained for the old manual screenshot/admin approval flow.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            plan TEXT NOT NULL,
            price INTEGER NOT NULL,
            days INTEGER NOT NULL,
            screenshot_file_id TEXT NOT NULL,
            status TEXT DEFAULT 'pending',
            created_at TEXT
        )
    """)
    # New PayZapi orders. Local order_id is unique and belongs to one user.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS gateway_orders (
            order_id TEXT PRIMARY KEY,
            client_order_id TEXT UNIQUE NOT NULL,
            user_id INTEGER NOT NULL,
            plan TEXT NOT NULL,
            price INTEGER NOT NULL,
            days INTEGER NOT NULL,
            expected_amount TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            payment_url TEXT,
            qr_data TEXT,
            created_at TEXT NOT NULL,
            paid_at TEXT,
            utr TEXT
        )
    """)
    conn.commit()

# =========================================================
# MESSAGES
# =========================================================
WELCOME_MESSAGE = """
ð¥ WELCOME TO VIP STORE ð¥
Welcome! We're glad to have you here.
â¨ Explore our subscription plans.
ð¯ Check out the demo.
â¡ Get support whenever you need assistance.
ð Select an option below:
"""

VIP_MESSAGE = """
â¡ VIP
âââââââââââââââââââââââ
ð Choose your VIP plan and step into exclusive content âï¸
ð 1 Month â â¹199
ð 3 Months â â¹499 (â¹166/m, 16% cheaper)
ð 12 Months â â¹999 (â¹83/m, 58% cheaper)
ð Access our premium video collection
â¡ï¸ Instant activation after verified payment
ð Upgrade now and enjoy a true VIP experience.
"""

PLANS = {
    "monthly": ("Monthly", 199, 30),
    "three_months": ("3 Months", 499, 90),
    "yearly": ("12 Months", 999, 365),
}

# =========================================================
# KEYBOARDS
# =========================================================
def main_menu():
    keyboard = InlineKeyboardMarkup(row_width=2)
    keyboard.add(
        InlineKeyboardButton("ð Buy Now (UPI)", callback_data="buy"),
        InlineKeyboardButton("ðº DEMO", url=DEMO_LINK),
        InlineKeyboardButton("ð My Plan", callback_data="plan"),
        InlineKeyboardButton("ð¬ Contact Support", url=SUPPORT_LINK),
    )
    return keyboard

def vip_menu():
    keyboard = InlineKeyboardMarkup(row_width=1)
    keyboard.add(
        InlineKeyboardButton("ð Monthly â¹199", callback_data="monthly"),
        InlineKeyboardButton("ð 3 Months â¹499", callback_data="three_months"),
        InlineKeyboardButton("ð Yearly â¹999", callback_data="yearly"),
        InlineKeyboardButton("â¬ï¸ Back", callback_data="back"),
    )
    return keyboard

def payment_cancel_menu():
    keyboard = InlineKeyboardMarkup()
    keyboard.add(InlineKeyboardButton("â CANCEL", callback_data="cancel_payment"))
    return keyboard

def gateway_payment_menu(order_id, payment_url):
    keyboard = InlineKeyboardMarkup(row_width=1)
    if payment_url:
        keyboard.add(InlineKeyboardButton("ð³ PAY NOW", url=payment_url))
    keyboard.add(
        InlineKeyboardButton("ð CHECK PAYMENT", callback_data=f"checkpay:{order_id}")
    )
    keyboard.add(InlineKeyboardButton("â CANCEL", callback_data=f"cancelpay:{order_id}"))
    return keyboard

def admin_payment_menu(payment_id):
    keyboard = InlineKeyboardMarkup(row_width=2)
    keyboard.add(
        InlineKeyboardButton("â APPROVE", callback_data=f"approve:{payment_id}"),
        InlineKeyboardButton("â REJECT", callback_data=f"reject:{payment_id}"),
    )
    return keyboard

# =========================================================
# DATABASE HELPERS
# =========================================================
def get_gateway_order(order_id):
    with db_lock:
        return conn.execute(
            "SELECT * FROM gateway_orders WHERE order_id = ?",
            (order_id,)
        ).fetchone()

def save_gateway_order(order_id, client_order_id, user_id, plan, price, days,
                       expected_amount, payment_url, qr_data):
    with db_lock:
        conn.execute("""
            INSERT INTO gateway_orders (
                order_id, client_order_id, user_id, plan, price, days,
                expected_amount, status, payment_url, qr_data, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)
        """, (
            order_id, client_order_id, user_id, plan, price, days,
            str(expected_amount), payment_url, qr_data,
            datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
        ))
        conn.commit()

def extend_subscription(user_id, plan, days):
    """Extend from current expiry if still active; otherwise from now."""
    now = datetime.now()
    with db_lock:
        existing = conn.execute(
            "SELECT expiry FROM subscriptions WHERE user_id = ?",
            (user_id,)
        ).fetchone()

        base = now
        if existing:
            try:
                old_expiry = datetime.strptime(
                    existing["expiry"], "%Y-%m-%d %H:%M:%S"
                )
                if old_expiry > now:
                    base = old_expiry
            except ValueError:
                log.exception("Could not parse existing subscription expiry")

        new_expiry = base + timedelta(days=days)
        expiry_text = new_expiry.strftime("%Y-%m-%d %H:%M:%S")

        conn.execute("""
            INSERT INTO subscriptions (user_id, plan, expiry)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                plan = excluded.plan,
                expiry = excluded.expiry
        """, (user_id, plan, expiry_text))
        conn.commit()

    return expiry_text

def activate_gateway_order(order_id, utr=None):
    """
    Atomically change a pending order to paid, then activate subscription once.
    Returns (activated, order_row, expiry_text).
    """
    with db_lock:
        try:
            conn.execute("BEGIN IMMEDIATE")
            order = conn.execute(
                "SELECT * FROM gateway_orders WHERE order_id = ?",
                (order_id,)
            ).fetchone()

            if not order:
                conn.rollback()
                return False, None, None

            if order["status"] == "paid":
                conn.commit()
                return False, order, None

            if order["status"] != "pending":
                conn.rollback()
                return False, order, None

            conn.execute("""
                UPDATE gateway_orders
                SET status='paid', paid_at=?, utr=?
                WHERE order_id=? AND status='pending'
            """, (
                datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S"),
                utr, order_id
            ))

            now = datetime.now()
            existing = conn.execute(
                "SELECT expiry FROM subscriptions WHERE user_id=?",
                (order["user_id"],)
            ).fetchone()

            base = now
            if existing:
                old_expiry = datetime.strptime(
                    existing["expiry"], "%Y-%m-%d %H:%M:%S"
                )
                if old_expiry > now:
                    base = old_expiry

            expiry = (base + timedelta(days=order["days"])).strftime(
                "%Y-%m-%d %H:%M:%S"
            )

            conn.execute("""
                INSERT INTO subscriptions (user_id, plan, expiry)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    plan=excluded.plan,
                    expiry=excluded.expiry
            """, (order["user_id"], order["plan"], expiry))

            conn.commit()
            return True, order, expiry

        except Exception:
            conn.rollback()
            log.exception("Failed to activate PayZapi order %s", order_id)
            raise

# =========================================================
# PAYZAPI API
# =========================================================
PAYZAPI_HEADERS = {
    "x-api-key": PAYZAPI_KEY,
    "Content-Type": "application/json",
    "Accept": "application/json",
}

def payzapi_create_payment(user_id, plan, price, days):
    """
    Uses PayZapi's documented POST /create endpoint.
    Provider is sent as 'paytm' in the JSON body.
    """
    client_order_id = "VIP-" + uuid.uuid4().hex[:16].upper()

    payload = {
        "amount": float(Decimal(str(price))),
        "payment_provider": PAYZAPI_PROVIDER,
        "client_order_id": client_order_id,
        "customer_name": f"Telegram user {user_id}",
        "description": f"VIP STORE {plan}",
        "expiry_minutes": PAYMENT_EXPIRY_MINUTES,
    }

    response = requests.post(
        f"{PAYZAPI_BASE_URL}/create",
        json=payload,
        headers=PAYZAPI_HEADERS,
        timeout=25,
    )
    response.raise_for_status()
    data = response.json()

    if data.get("ok") is not True:
        raise RuntimeError("PayZapi did not confirm order creation.")

    order_id = data.get("order_id")
    payment_url = data.get("payment_url")
    if not order_id or not payment_url:
        raise RuntimeError("PayZapi response is missing order_id or payment_url.")

    # PayZapi may return a payable_amount that differs by paise.
    expected_amount = data.get("payable_amount", data.get("amount", price))
    save_gateway_order(
        order_id=order_id,
        client_order_id=client_order_id,
        user_id=user_id,
        plan=plan,
        price=price,
        days=days,
        expected_amount=expected_amount,
        payment_url=payment_url,
        qr_data=data.get("qr_data"),
    )
    return order_id, payment_url, expected_amount

def payzapi_check_payment(order_id):
    response = requests.get(
        f"{PAYZAPI_BASE_URL}/check",
        params={"order_id": order_id},
        headers=PAYZAPI_HEADERS,
        timeout=20,
    )
    response.raise_for_status()
    return response.json()

def verify_and_fulfill(order_id, requesting_user_id):
    """Verify with PayZapi server-side; never trust Telegram/client claims."""
    order = get_gateway_order(order_id)
    if not order or int(order["user_id"]) != int(requesting_user_id):
        return "invalid", None

    if order["status"] == "paid":
        return "already_paid", order

    result = payzapi_check_payment(order_id)

    if result.get("ok") is not True:
        return "unknown", order

    if result.get("order_id") != order_id:
        log.warning("PayZapi order ID mismatch for %s", order_id)
        return "unknown", order

    status = str(result.get("status", "")).lower()
    if status != "completed":
        return status or "pending", order

    # Compare the verified amount with the payable amount stored at creation.
    try:
        actual_amount = Decimal(str(result.get("amount")))
        expected_amount = Decimal(str(order["expected_amount"]))
    except (InvalidOperation, TypeError):
        log.error("Missing/invalid amount in PayZapi check response")
        return "unknown", order

    if actual_amount != expected_amount:
        log.error("Amount mismatch for order %s", order_id)
        return "amount_mismatch", order

    activated, paid_order, expiry = activate_gateway_order(
        order_id, result.get("utr")
    )

    if activated:
        notify_user_payment_success(paid_order, expiry)
        try:
            bot.send_message(
                ADMIN_ID,
                "â PAYZAPI PAYMENT VERIFIED\n\n"
                f"Order: {order_id}\n"
                f"User ID: {paid_order['user_id']}\n"
                f"Plan: {paid_order['plan']}\n"
                f"Amount: â¹{paid_order['price']}\n"
                f"UTR: {result.get('utr', 'Not returned')}\n"
                f"Expiry: {expiry}"
            )
        except Exception:
            log.exception("Could not notify admin about paid order")
        return "paid", paid_order

    # Another simultaneous check may have fulfilled it already.
    return "already_paid", paid_order

def monitor_payment_order(order_id, user_id):
    """Poll the gateway in the background until paid, expired, cancelled, or timed out."""
    deadline = time.time() + PAYMENT_EXPIRY_MINUTES * 60
    while time.time() < deadline:
        order = get_gateway_order(order_id)
        if not order or order["status"] != "pending":
            return
        try:
            status, _ = verify_and_fulfill(order_id, user_id)
            if status in ("paid", "already_paid", "expired", "cancelled"):
                return
        except Exception:
            # Temporary network errors are retried on the next polling interval.
            log.exception("Background payment check failed for %s", order_id)
        time.sleep(max(3, PAYMENT_POLL_SECONDS))

def notify_user_payment_success(order, expiry):
    user_id = int(order["user_id"])
    try:
        invite = bot.create_chat_invite_link(
            chat_id=VIP_GROUP_ID,
            member_limit=1,
            expire_date=int(time.time()) + 24 * 60 * 60,
        )
        invite_text = invite.invite_link
    except Exception:
        log.exception("Invite creation failed for user %s", user_id)
        invite_text = (
            "We could not create your invite link automatically. "
            "Please contact support."
        )
        try:
            bot.send_message(
                ADMIN_ID,
                f"â ï¸ VIP invite creation failed for user {user_id}, "
                f"order {order['order_id']}. Please assist manually."
            )
        except Exception:
            pass

    try:
        bot.send_message(
            user_id,
            "ð PAYMENT SUCCESSFUL!\n\n"
            "â Your VIP subscription is now active.\n\n"
            f"ð Plan: {order['plan']}\n"
            f"ð° Paid: â¹{order['price']}\n"
            f"ð Expiry: {expiry}\n\n"
            "ð Your personal VIP invite link:\n"
            f"{invite_text}\n\n"
            "Welcome to VIP STORE! ð¥"
        )
    except Exception:
        log.exception("Could not send paid confirmation to user %s", user_id)

# =========================================================
# START / CANCEL COMMANDS
# =========================================================
@bot.message_handler(commands=["start"])
def start(message):
    bot.send_message(
        message.chat.id, WELCOME_MESSAGE, reply_markup=main_menu()
    )

@bot.message_handler(commands=["cancel"])
def cancel(message):
    with db_lock:
        conn.execute("DELETE FROM drafts WHERE user_id=?", (message.from_user.id,))
        conn.commit()
    bot.send_message(
        message.chat.id,
        "â Selection cancelled.",
        reply_markup=vip_menu()
    )

# =========================================================
# OLD MANUAL QR SCREENSHOT FLOW (KEPT FOR ADMIN FALLBACK)
# =========================================================
def select_plan(user_id, chat_id, plan, price, days, old_message_id):
    with db_lock:
        conn.execute("""
            INSERT OR REPLACE INTO drafts (user_id, plan, price, days)
            VALUES (?, ?, ?, ?)
        """, (user_id, plan, price, days))
        conn.commit()

    try:
        bot.delete_message(chat_id, old_message_id)
    except Exception:
        pass

    caption = (
        "ð³ MANUAL UPI PAYMENT\n\n"
        f"ð Plan: {plan}\n"
        f"ð° Amount: â¹{price}\n"
        f"ð Duration: {days} days\n\n"
        "If Paytm checkout is unavailable, contact support before paying "
        "through the old QR process."
    )

    if os.path.exists(QR_IMAGE_PATH):
        with open(QR_IMAGE_PATH, "rb") as qr:
            bot.send_photo(
                chat_id, qr, caption=caption,
                reply_markup=payment_cancel_menu()
            )
    else:
        bot.send_message(
            chat_id, caption, reply_markup=payment_cancel_menu()
        )

@bot.message_handler(content_types=["photo"])
def receive_screenshot(message):
    """Legacy screenshot submission, retained for manual admin approval."""
    user_id = message.from_user.id
    chat_id = message.chat.id
    screenshot_id = message.photo[-1].file_id

    with db_lock:
        draft = conn.execute(
            "SELECT * FROM drafts WHERE user_id=?", (user_id,)
        ).fetchone()

        if not draft:
            bot.send_message(
                chat_id, "â Please select a manual payment plan first."
            )
            return

        cursor = conn.execute("""
            INSERT INTO payments (
                user_id, plan, price, days, screenshot_file_id,
                status, created_at
            ) VALUES (?, ?, ?, ?, ?, 'pending', ?)
        """, (
            user_id, draft["plan"], draft["price"], draft["days"],
            screenshot_id, datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        ))
        payment_id = cursor.lastrowid
        conn.execute("DELETE FROM drafts WHERE user_id=?", (user_id,))
        conn.commit()

    username = (
        "@" + message.from_user.username
        if message.from_user.username else "Not available"
    )
    admin_caption = (
        "ð MANUAL PAYMENT SCREENSHOT\n\n"
        f"ð Payment ID: #{payment_id}\n"
        f"ð¤ User: {message.from_user.first_name}\n"
        f"ð Username: {username}\n"
        f"ð User ID: {user_id}\n\n"
        f"ð Plan: {draft['plan']}\n"
        f"ð° Amount: â¹{draft['price']}\n"
        f"ð Duration: {draft['days']} days\n\n"
        "â ï¸ Admin must verify actual bank/merchant receipt before approval."
    )

    try:
        bot.send_photo(
            ADMIN_ID, screenshot_id,
            caption=admin_caption,
            reply_markup=admin_payment_menu(payment_id)
        )
        bot.send_message(
            chat_id,
            f"â Screenshot submitted. Request ID: #{payment_id}\n"
            "â³ Waiting for manual admin verification."
        )
    except Exception:
        log.exception("Admin notification failed for manual payment")
        bot.send_message(
            chat_id,
            "â ï¸ Request saved, but admin notification failed. Contact support."
        )

# =========================================================
# CALLBACKS
# =========================================================
@bot.callback_query_handler(func=lambda call: True)
def callbacks(call):
    chat_id = call.message.chat.id
    message_id = call.message.message_id
    user_id = call.from_user.id
    data = call.data or ""

    # BUY NOW -> plans
    if data == "buy":
        bot.answer_callback_query(call.id)
        bot.edit_message_text(
            VIP_MESSAGE, chat_id, message_id, reply_markup=vip_menu()
        )
        return

    # Back to main menu
    if data == "back":
        bot.answer_callback_query(call.id)
        bot.edit_message_text(
            WELCOME_MESSAGE, chat_id, message_id, reply_markup=main_menu()
        )
        return

    # Select plan -> create Paytm payment request
    if data in PLANS:
        bot.answer_callback_query(call.id, "Creating secure payment...")
        plan, price, days = PLANS[data]

        try:
            order_id, payment_url, payable_amount = payzapi_create_payment(
                user_id, plan, price, days
            )
            threading.Thread(
                target=monitor_payment_order,
                args=(order_id, user_id),
                daemon=True
            ).start()
            text = (
                "ð³ VIP STORE â PAYTM PAYMENT\n\n"
                f"ð Plan: {plan}\n"
                f"ð° Amount: â¹{payable_amount}\n"
                f"ð Duration: {days} days\n"
                f"ð Order ID: {order_id}\n\n"
                "1. Press PAY NOW and complete the UPI payment.\n"
                "2. Return here and press CHECK PAYMENT.\n"
                "3. VIP access is sent only after server-side verification.\n\n"
                "â ï¸ Do not share your payment link with others."
            )
            bot.send_message(
                chat_id, text,
                reply_markup=gateway_payment_menu(order_id, payment_url)
            )
        except requests.RequestException:
            log.exception("PayZapi create request failed")
            bot.send_message(
                chat_id,
                "â ï¸ Could not contact payment gateway. "
                "No payment was confirmed. Please try later or contact support."
            )
        except Exception:
            log.exception("Payment order creation failed")
            bot.send_message(
                chat_id,
                "â ï¸ Payment request could not be created. "
                "Please contact support before making any payment."
            )
        return

    # Check PayZapi payment
    if data.startswith("checkpay:"):
        order_id = data.split(":", 1)[1]
        order = get_gateway_order(order_id)

        if not order or int(order["user_id"]) != user_id:
            bot.answer_callback_query(
                call.id, "This order does not belong to you.", show_alert=True
            )
            return

        bot.answer_callback_query(call.id, "Checking payment...")
        try:
            result, _ = verify_and_fulfill(order_id, user_id)

            if result == "paid":
                bot.send_message(
                    chat_id,
                    "â Payment verified! Your VIP access details have been sent."
                )
            elif result == "already_paid":
                bot.send_message(
                    chat_id,
                    "â This payment was already verified. "
                    "If you did not receive your invite link, contact support."
                )
            elif result == "pending":
                bot.send_message(
                    chat_id,
                    "â³ Payment is still pending at the gateway. "
                    "Wait a little and press CHECK PAYMENT again."
                )
            elif result == "expired":
                bot.send_message(
                    chat_id,
                    "â This payment order has expired. Please create a new order."
                )
            elif result == "amount_mismatch":
                bot.send_message(
                    chat_id,
                    "â ï¸ Payment amount mismatch. Access was NOT activated. "
                    "Please contact support."
                )
            else:
                bot.send_message(
                    chat_id,
                    "â ï¸ Payment status could not be confirmed. "
                    "No VIP access was activated. Try again or contact support."
                )
        except requests.RequestException:
            log.exception("PayZapi status check failed")
            bot.send_message(
                chat_id,
                "â ï¸ Payment gateway is temporarily unavailable. Try again shortly."
            )
        except Exception:
            log.exception("Payment verification error")
            bot.send_message(
                chat_id,
                "â ï¸ Verification error. No new access was issued. Contact support."
            )
        return

    # Cancel a PayZapi order locally. It does not refund/cancel a bank payment.
    if data.startswith("cancelpay:"):
        order_id = data.split(":", 1)[1]
        order = get_gateway_order(order_id)
        if not order or int(order["user_id"]) != user_id:
            bot.answer_callback_query(
                call.id, "Invalid order.", show_alert=True
            )
            return
        if order["status"] == "paid":
            bot.answer_callback_query(
                call.id, "This order is already paid.", show_alert=True
            )
            return
        with db_lock:
            conn.execute(
                "UPDATE gateway_orders SET status='cancelled' "
                "WHERE order_id=? AND status='pending'",
                (order_id,)
            )
            conn.commit()
        bot.answer_callback_query(call.id, "Order marked cancelled.")
        bot.send_message(
            chat_id,
            "â Order marked as cancelled in this bot. "
            "If you already paid, contact support; this does not issue a refund."
        )
        return

    # Cancel old manual QR flow
    if data == "cancel_payment":
        bot.answer_callback_query(call.id, "Payment selection cancelled.")
        with db_lock:
            conn.execute("DELETE FROM drafts WHERE user_id=?", (user_id,))
            conn.commit()
        try:
            bot.delete_message(chat_id, message_id)
        except Exception:
            pass
        bot.send_message(chat_id, VIP_MESSAGE, reply_markup=vip_menu())
        return

    # My Plan
    if data == "plan":
        bot.answer_callback_query(call.id)
        with db_lock:
            result = conn.execute(
                "SELECT plan, expiry FROM subscriptions WHERE user_id=?",
                (user_id,)
            ).fetchone()

        if result:
            expiry = datetime.strptime(
                result["expiry"], "%Y-%m-%d %H:%M:%S"
            )
            remaining = expiry - datetime.now()
            if remaining.total_seconds() > 0:
                days_left = math.ceil(remaining.total_seconds() / 86400)
                plan_text = (
                    "â ACTIVE SUBSCRIPTION\n\n"
                    f"ð Plan: {result['plan']}\n"
                    f"ð Expiry: {result['expiry']}\n"
                    f"â³ Remaining: {days_left} days"
                )
            else:
                plan_text = (
                    "â SUBSCRIPTION EXPIRED\n\n"
                    f"ð Previous Plan: {result['plan']}\n"
                    f"ð Expired On: {result['expiry']}\n\n"
                    "ð Buy a new plan to continue."
                )
        else:
            plan_text = (
                "â NO ACTIVE SUBSCRIPTION\n\n"
                "You haven't purchased any VIP plan yet.\n\n"
                "ð Select Buy Now to get a plan."
            )

        keyboard = InlineKeyboardMarkup()
        keyboard.add(InlineKeyboardButton("â¬ï¸ Back", callback_data="home"))
        bot.edit_message_text(
            plan_text, chat_id, message_id, reply_markup=keyboard
        )
        return

    if data == "home":
        bot.answer_callback_query(call.id)
        bot.edit_message_text(
            WELCOME_MESSAGE, chat_id, message_id, reply_markup=main_menu()
        )
        return

    # Existing admin manual approval/rejection
    if data.startswith(("approve:", "reject:")):
        if user_id != ADMIN_ID:
            bot.answer_callback_query(
                call.id, "â Admin only!", show_alert=True
            )
            return

        action, payment_id_text = data.split(":", 1)
        try:
            payment_id = int(payment_id_text)
        except ValueError:
            bot.answer_callback_query(call.id, "Invalid payment ID!")
            return

        expiry_text = None
        with db_lock:
            try:
                conn.execute("BEGIN IMMEDIATE")
                payment = conn.execute(
                    "SELECT * FROM payments WHERE id=?", (payment_id,)
                ).fetchone()

                if not payment or payment["status"] != "pending":
                    conn.rollback()
                    bot.answer_callback_query(
                        call.id, "Already processed or not found!",
                        show_alert=True
                    )
                    return

                if action == "approve":
                    now = datetime.now()
                    base = now
                    existing = conn.execute(
                        "SELECT expiry FROM subscriptions WHERE user_id=?",
                        (payment["user_id"],)
                    ).fetchone()
                    if existing:
                        old_expiry = datetime.strptime(
                            existing["expiry"], "%Y-%m-%d %H:%M:%S"
                        )
                        if old_expiry > now:
                            base = old_expiry

                    expiry_text = (base + timedelta(
                        days=payment["days"]
                    )).strftime("%Y-%m-%d %H:%M:%S")

                    conn.execute("""
                        INSERT INTO subscriptions (user_id, plan, expiry)
                        VALUES (?, ?, ?)
                        ON CONFLICT(user_id) DO UPDATE SET
                            plan=excluded.plan, expiry=excluded.expiry
                    """, (payment["user_id"], payment["plan"], expiry_text))
                    conn.execute(
                        "UPDATE payments SET status='approved' WHERE id=?",
                        (payment_id,)
                    )
                else:
                    conn.execute(
                        "UPDATE payments SET status='rejected' WHERE id=?",
                        (payment_id,)
                    )
                conn.commit()

            except Exception:
                conn.rollback()
                log.exception("Manual admin approval database error")
                bot.answer_callback_query(
                    call.id, "Database error!", show_alert=True
                )
                return

        bot.answer_callback_query(call.id, "Payment processed!")

        if action == "approve":
            try:
                invite = bot.create_chat_invite_link(
                    chat_id=VIP_GROUP_ID,
                    member_limit=1,
                    expire_date=int(time.time()) + 24 * 60 * 60,
                )
                bot.send_message(
                    payment["user_id"],
                    "ð PAYMENT APPROVED!\n\n"
                    "â Your VIP subscription is now active.\n\n"
                    f"ð Plan: {payment['plan']}\n"
                    f"ð° Paid: â¹{payment['price']}\n"
                    f"ð Expiry: {expiry_text}\n\n"
                    "ð YOUR VIP GROUP INVITE LINK:\n\n"
                    f"{invite.invite_link}\n\n"
                    "â ï¸ This link allows one successful join.\n"
                    "Welcome to VIP STORE! ð¥"
                )
                admin_result = (
                    "â PAYMENT APPROVED\n\n"
                    f"Payment ID: #{payment_id}\n"
                    f"User ID: {payment['user_id']}\n"
                    f"Plan: {payment['plan']}\n"
                    f"Amount: â¹{payment['price']}\n"
                    f"Expiry: {expiry_text}\n\n"
                    "â One-time invite link sent."
                )
            except Exception:
                log.exception("Manual approval invite delivery failed")
                admin_result = (
                    "â PAYMENT APPROVED\n\n"
                    f"Payment ID: #{payment_id}\n"
                    f"User ID: {payment['user_id']}\n"
                    f"Plan: {payment['plan']}\n"
                    f"Expiry: {expiry_text}\n\n"
                    "â ï¸ Invite delivery failed. Check bot permissions."
                )
                try:
                    bot.send_message(
                        ADMIN_ID,
                        f"â ï¸ Invite delivery failed for user {payment['user_id']}."
                    )
                except Exception:
                    pass
        else:
            try:
                bot.send_message(
                    payment["user_id"],
                    "â PAYMENT REJECTED.\n\n"
                    "Please contact support if you believe this is a mistake."
                )
            except Exception:
                log.exception("Could not notify user about rejection")
            admin_result = (
                "â PAYMENT REJECTED\n\n"
                f"Payment ID: #{payment_id}\n"
                f"User ID: {payment['user_id']}"
            )

        try:
            if call.message.content_type == "photo":
                bot.edit_message_caption(
                    caption=admin_result,
                    chat_id=chat_id,
                    message_id=message_id,
                    reply_markup=None
                )
            else:
                bot.edit_message_text(
                    admin_result, chat_id, message_id, reply_markup=None
                )
        except Exception:
            log.exception("Could not update admin approval message")
        return

    bot.answer_callback_query(call.id, "Invalid option!")

# =========================================================
# RUN BOT
# =========================================================
if __name__ == "__main__":
    log.info("VIP STORE payment bot starting...")
    bot.infinity_polling(
        skip_pending=True,
        timeout=30,
        long_polling_timeout=30
    )
