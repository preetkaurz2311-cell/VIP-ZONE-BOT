
import os
import sqlite3
import threading
import math
import telebot
import time
import uuid
import base64
import requests
from io import BytesIO
from datetime import datetime, timedelta
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton

# ==========================================
# CONFIGURATION
# ==========================================

TOKEN = os.getenv("BOT_TOKEN")
PAYZAPI_API_KEY = os.getenv("PAYZAPI_API_KEY")
PAYZAPI_BASE_URL = "https://payzapi.in/api/v1"
PAYMENT_PROVIDER = "paytm"
if not TOKEN:
    raise ValueError("BOT_TOKEN is missing!")

bot = telebot.TeleBot(TOKEN)

ADMIN_ID = 8280336928
VIP_GROUP_ID = -1004441232280

DEMO_LINK = "https://t.me/+YbsAOLv2JJEwZGE1"
SUPPORT_LINK = "https://t.me/VIPSUPPORRTBOT"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
QR_IMAGE_PATH = os.path.join(BASE_DIR, "qr.png")

DB_PATH = os.getenv(
    "DB_PATH",
    os.path.join(BASE_DIR, "subscriptions.db")
)

conn = sqlite3.connect(
    DB_PATH,
    check_same_thread=False,
    timeout=30
)

conn.row_factory = sqlite3.Row
db_lock = threading.RLock()


# ==========================================
# DATABASE SETUP
# ==========================================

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

    conn.commit()


# ==========================================
# MESSAGES
# ==========================================

WELCOME_MESSAGE = """
🔥 WELCOME TO VIP STORE 🔥

Welcome! We're glad to have you here.

✨ Explore our subscription plans.
🎯 Check out the demo.
⚡ Get support whenever you need assistance.

👇 Select an option below:
"""

VIP_MESSAGE = """
⚡ VIP STORE
━━━━━━━━━━━━━━━━━━━━━━━

🔒 Choose your VIP plan and step into exclusive content.

💎 1 Month — ₹199
💎 3 Months — ₹499 (16% cheaper)
💎 12 Months — ₹999 (58% cheaper)

🎬 Access our premium collection.
⚡ Activation after admin verification.

🔒 Upgrade now and enjoy a true VIP experience!
"""


# ==========================================
# MAIN MENU
# ==========================================

def main_menu():

    keyboard = InlineKeyboardMarkup(row_width=2)

    keyboard.add(
        InlineKeyboardButton(
            "🛒 Buy Now (UPI)",
            callback_data="buy"
        ),
        InlineKeyboardButton(
            "📺 DEMO",
            url=DEMO_LINK
        ),
        InlineKeyboardButton(
            "🔎 My Plan",
            callback_data="plan"
        ),
        InlineKeyboardButton(
            "💬 Contact Support",
            url=SUPPORT_LINK
        )
    )

    return keyboard


# ==========================================
# VIP PLANS MENU
# ==========================================

def vip_menu():

    keyboard = InlineKeyboardMarkup(row_width=1)

    keyboard.add(
        InlineKeyboardButton(
            "🎁 Monthly ₹199",
            callback_data="monthly"
        ),
        InlineKeyboardButton(
            "🎁 3 Months ₹499",
            callback_data="three_months"
        ),
        InlineKeyboardButton(
            "🎁 Yearly ₹999",
            callback_data="yearly"
        ),
        InlineKeyboardButton(
            "⬅️ Back",
            callback_data="back"
        )
    )

    return keyboard


# ==========================================
# PAYMENT CANCEL MENU
# ==========================================

def payment_cancel_menu():

    keyboard = InlineKeyboardMarkup()

    keyboard.add(
        InlineKeyboardButton(
            "❌ CANCEL",
            callback_data="cancel_payment"
        )
    )

    return keyboard


# ==========================================
# ADMIN APPROVAL MENU
# ==========================================

def admin_payment_menu(payment_id):

    keyboard = InlineKeyboardMarkup(row_width=2)

    keyboard.add(
        InlineKeyboardButton(
            "✅ APPROVE",
            callback_data=f"approve:{payment_id}"
        ),
        InlineKeyboardButton(
            "❌ REJECT",
            callback_data=f"reject:{payment_id}"
        )
    )

    return keyboard


# ==========================================
# START COMMAND
# ==========================================

@bot.message_handler(commands=["start"])
def start(message):

    bot.send_message(
        message.chat.id,
        WELCOME_MESSAGE,
        reply_markup=main_menu()
    )


# ==========================================
# CANCEL COMMAND
# ==========================================

@bot.message_handler(commands=["cancel"])
def cancel(message):

    with db_lock:

        conn.execute(
            "DELETE FROM drafts WHERE user_id = ?",
            (message.from_user.id,)
        )

        conn.commit()

    bot.send_message(
        message.chat.id,
        "❌ PAYMENT CANCELLED",
        reply_markup=vip_menu()
    )


# ==========================================
# SELECT PLAN AND SHOW QR
# ==========================================

def select_plan(
    user_id,
    chat_id,
    plan,
    price,
    days,
    old_message_id
):

    with db_lock:

        conn.execute("""
            INSERT OR REPLACE INTO drafts
            (user_id, plan, price, days)
            VALUES (?, ?, ?, ?)
        """, (
            user_id,
            plan,
            price,
            days
        ))

        conn.commit()

    try:

        bot.delete_message(
            chat_id,
            old_message_id
        )

    except Exception as e:

        print("Old message delete error:", e)

    caption = (
        "💳 VIP STORE PAYMENT\n\n"
        f"💎 Plan: {plan}\n"
        f"💰 Amount: ₹{price}\n"
        f"📅 Duration: {days} days\n\n"
        "📝 PAYMENT INSTRUCTIONS\n\n"
        "1. Scan the QR code.\n"
        "2. Pay the exact amount.\n"
        "3. Send your payment screenshot here.\n\n"
        "⚠️ Subscription activates only after admin verification."
    )

    if os.path.exists(QR_IMAGE_PATH):

        with open(QR_IMAGE_PATH, "rb") as qr:

            bot.send_photo(
                chat_id,
                qr,
                caption=caption,
                reply_markup=payment_cancel_menu()
            )

    else:

        bot.send_message(
            chat_id,
            "⚠️ QR IMAGE NOT FOUND!\n\n" + caption,
            reply_markup=payment_cancel_menu()
        )


# ==========================================
# RECEIVE PAYMENT SCREENSHOT
# ==========================================

@bot.message_handler(content_types=["photo"])
def receive_screenshot(message):

    user_id = message.from_user.id
    chat_id = message.chat.id

    screenshot_id = message.photo[-1].file_id

    with db_lock:

        draft = conn.execute(
            "SELECT * FROM drafts WHERE user_id = ?",
            (user_id,)
        ).fetchone()

        if not draft:

            bot.send_message(
                chat_id,
                "❌ Please select a subscription plan first."
            )

            return

        cursor = conn.execute("""
            INSERT INTO payments (
                user_id,
                plan,
                price,
                days,
                screenshot_file_id,
                status,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, 'pending', ?)
        """, (
            user_id,
            draft["plan"],
            draft["price"],
            draft["days"],
            screenshot_id,
            datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        ))

        payment_id = cursor.lastrowid

        conn.execute(
            "DELETE FROM drafts WHERE user_id = ?",
            (user_id,)
        )

        conn.commit()

    username = (
        "@" + message.from_user.username
        if message.from_user.username
        else "Not available"
    )

    admin_caption = (
        "🔔 NEW PAYMENT REQUEST\n\n"
        f"🆔 Payment ID: #{payment_id}\n"
        f"👤 User: {message.from_user.first_name}\n"
        f"🔗 Username: {username}\n"
        f"🆔 User ID: {user_id}\n\n"
        f"💎 Plan: {draft['plan']}\n"
        f"💰 Amount: ₹{draft['price']}\n"
        f"📅 Duration: {draft['days']} days\n\n"
        "⚠️ Verify actual payment before approval."
    )

    try:

        bot.send_photo(
            ADMIN_ID,
            screenshot_id,
            caption=admin_caption,
            reply_markup=admin_payment_menu(payment_id)
        )

        bot.send_message(
            chat_id,
            "✅ PAYMENT SCREENSHOT SUBMITTED!\n\n"
            f"🆔 Request ID: #{payment_id}\n"
            "⏳ Waiting for admin verification.\n\n"
            "Your subscription activates after approval."
        )

    except Exception as e:

        print("Admin notification error:", e)

        bot.send_message(
            chat_id,
            "⚠️ Your payment request is saved, "
            "but admin notification failed. "
            "Please contact support."
        )


# ==========================================
# ALL BUTTON CALLBACKS
# ==========================================

@bot.callback_query_handler(func=lambda call: True)
def callbacks(call):

    if not call.message:
        bot.answer_callback_query(call.id)
        return

    chat_id = call.message.chat.id
    message_id = call.message.message_id

    # --------------------------------------
    # BUY NOW
    # --------------------------------------

    if call.data == "buy":

        bot.answer_callback_query(call.id)

        bot.edit_message_text(
            VIP_MESSAGE,
            chat_id,
            message_id,
            reply_markup=vip_menu()
        )

    # --------------------------------------
    # BACK TO MAIN MENU
    # --------------------------------------

    elif call.data == "back":

        bot.answer_callback_query(call.id)

        bot.edit_message_text(
            WELCOME_MESSAGE,
            chat_id,
            message_id,
            reply_markup=main_menu()
        )

    # --------------------------------------
    # PLAN SELECTION
    # --------------------------------------

    elif call.data in [
        "monthly",
        "three_months",
        "yearly"
    ]:

        bot.answer_callback_query(call.id)

        plans = {
            "monthly": ("Monthly", 199, 30),
            "three_months": ("3 Months", 499, 90),
            "yearly": ("12 Months", 999, 365)
        }

        name, price, days = plans[call.data]

        select_plan(
            call.from_user.id,
            chat_id,
            name,
            price,
            days,
            message_id
        )

    # --------------------------------------
    # CANCEL PAYMENT
    # --------------------------------------

    elif call.data == "cancel_payment":

        bot.answer_callback_query(
            call.id,
            "Payment cancelled!"
        )

        with db_lock:

            conn.execute(
                "DELETE FROM drafts WHERE user_id = ?",
                (call.from_user.id,)
            )

            conn.commit()

        try:

            bot.delete_message(
                chat_id,
                message_id
            )

        except Exception as e:

            print("Delete payment message error:", e)

        bot.send_message(
            chat_id,
            VIP_MESSAGE,
            reply_markup=vip_menu()
        )

    # --------------------------------------
    # MY PLAN
    # --------------------------------------

    elif call.data == "plan":

        bot.answer_callback_query(call.id)

        with db_lock:

            result = conn.execute(
                "SELECT plan, expiry FROM subscriptions WHERE user_id = ?",
                (call.from_user.id,)
            ).fetchone()

        if result:

            expiry = datetime.strptime(
                result["expiry"],
                "%Y-%m-%d %H:%M:%S"
            )

            remaining = expiry - datetime.now()

            if remaining.total_seconds() > 0:

                days_left = math.ceil(
                    remaining.total_seconds() / 86400
                )

                plan_text = (
                    "✅ YOUR ACTIVE PLAN\n\n"
                    "━━━━━━━━━━━━━━━━━━\n"
                    f"💎 Plan: {result['plan']}\n"
                    f"📅 Expiry: {result['expiry']}\n"
                    f"⏳ Remaining: {days_left} days\n"
                    "━━━━━━━━━━━━━━━━━━\n"
                    "🔥 Enjoy your VIP membership!"
                )

            else:

                plan_text = (
                    "❌ SUBSCRIPTION EXPIRED\n\n"
                    f"💎 Previous Plan: {result['plan']}\n"
                    f"📅 Expired On: {result['expiry']}\n\n"
                    "🛒 Buy a new plan to continue."
                )

        else:

            plan_text = (
                "❌ NO ACTIVE PLAN\n\n"
                "You haven't purchased any VIP plan yet.\n\n"
                "🛒 Click Buy Now to get VIP access."
            )

        keyboard = InlineKeyboardMarkup()

        keyboard.add(
            InlineKeyboardButton(
                "⬅️ Back",
                callback_data="home"
            )
        )

        bot.edit_message_text(
            plan_text,
            chat_id,
            message_id,
            reply_markup=keyboard
        )

    # --------------------------------------
    # BACK TO WELCOME MESSAGE
    # --------------------------------------

    elif call.data == "home":

        bot.answer_callback_query(call.id)

        bot.edit_message_text(
            WELCOME_MESSAGE,
            chat_id,
            message_id,
            reply_markup=main_menu()
        )

    # --------------------------------------
    # ADMIN APPROVE / REJECT
    # --------------------------------------

    elif call.data.startswith(("approve:", "reject:")):

        if call.from_user.id != ADMIN_ID:

            bot.answer_callback_query(
                call.id,
                "⛔ Admin only!",
                show_alert=True
            )

            return

        action, payment_id_text = call.data.split(":", 1)

        try:

            payment_id = int(payment_id_text)

        except ValueError:

            bot.answer_callback_query(
                call.id,
                "Invalid payment ID!"
            )

            return

        expiry_text = None

        # ----------------------------------
        # PROCESS PAYMENT IN DATABASE
        # ----------------------------------

        with db_lock:

            try:

                conn.execute("BEGIN IMMEDIATE")

                payment = conn.execute(
                    "SELECT * FROM payments WHERE id = ?",
                    (payment_id,)
                ).fetchone()

                if not payment or payment["status"] != "pending":

                    conn.rollback()

                    bot.answer_callback_query(
                        call.id,
                        "Already processed or not found!",
                        show_alert=True
                    )

                    return

                if action == "approve":

                    now = datetime.now()
                    base = now

                    existing = conn.execute(
                        "SELECT expiry FROM subscriptions WHERE user_id = ?",
                        (payment["user_id"],)
                    ).fetchone()

                    if existing:

                        old_expiry = datetime.strptime(
                            existing["expiry"],
                            "%Y-%m-%d %H:%M:%S"
                        )

                        if old_expiry > now:
                            base = old_expiry

                    new_expiry = base + timedelta(
                        days=payment["days"]
                    )

                    expiry_text = new_expiry.strftime(
                        "%Y-%m-%d %H:%M:%S"
                    )

                    conn.execute("""
                        INSERT INTO subscriptions (
                            user_id,
                            plan,
                            expiry
                        )
                        VALUES (?, ?, ?)

                        ON CONFLICT(user_id)
                        DO UPDATE SET
                            plan = excluded.plan,
                            expiry = excluded.expiry
                    """, (
                        payment["user_id"],
                        payment["plan"],
                        expiry_text
                    ))

                    conn.execute(
                        "UPDATE payments SET status = 'approved' WHERE id = ?",
                        (payment_id,)
                    )

                else:

                    conn.execute(
                        "UPDATE payments SET status = 'rejected' WHERE id = ?",
                        (payment_id,)
                    )

                conn.commit()

            except Exception as e:

                conn.rollback()

                print("Database error:", e)

                bot.answer_callback_query(
                    call.id,
                    "Database error!",
                    show_alert=True
                )

                return

        bot.answer_callback_query(
            call.id,
            "Payment processed!"
        )

        # ----------------------------------
        # APPROVED: CREATE ONE-TIME INVITE
        # ----------------------------------

        if action == "approve":

            try:

                invite = bot.create_chat_invite_link(
                    chat_id=VIP_GROUP_ID,
                    member_limit=1
                )

                bot.send_message(
                    payment["user_id"],
                    "🎉 PAYMENT APPROVED!\n\n"
                    "✅ Your VIP subscription is now active.\n\n"
                    f"💎 Plan: {payment['plan']}\n"
                    f"💰 Paid: ₹{payment['price']}\n"
                    f"📅 Expiry: {expiry_text}\n\n"
                    "🔐 YOUR VIP GROUP INVITE LINK:\n\n"
                    f"{invite.invite_link}\n\n"
                    "⚠️ This link allows only ONE successful join.\n"
                    "Do not share it with anyone.\n\n"
                    "Welcome to VIP STORE! 🔥"
                )

                admin_result = (
                    "✅ PAYMENT APPROVED\n\n"
                    f"Payment ID: #{payment_id}\n"
                    f"User ID: {payment['user_id']}\n"
                    f"Plan: {payment['plan']}\n"
                    f"Amount: ₹{payment['price']}\n"
                    f"Expiry: {expiry_text}\n\n"
                    "✅ One-time invite link sent."
                )

            except Exception as e:

                print("Invite link / notification error:", e)

                admin_result = (
                    "✅ PAYMENT APPROVED\n\n"
                    f"Payment ID: #{payment_id}\n"
                    f"User ID: {payment['user_id']}\n"
                    f"Plan: {payment['plan']}\n"
                    f"Expiry: {expiry_text}\n\n"
                    "⚠️ Invite link could not be sent.\n"
                    "Check bot group admin permissions and contact the user."
                )

                try:

                    bot.send_message(
                        ADMIN_ID,
                        "⚠️ Invite link delivery failed.\n"
                        f"User ID: {payment['user_id']}\n"
                        f"Error: {str(e)}"
                    )

                except Exception:
                    pass

        # ----------------------------------
        # REJECTED
        # ----------------------------------

        else:

            try:

                bot.send_message(
                    payment["user_id"],
                    "❌ PAYMENT REJECTED.\n\n"
                    "Please contact support if you believe this is a mistake."
                )

            except Exception as e:

                print("Reject notification error:", e)

            admin_result = (
                "❌ PAYMENT REJECTED\n\n"
                f"Payment ID: #{payment_id}\n"
                f"User ID: {payment['user_id']}"
            )

        # ----------------------------------
        # UPDATE ADMIN MESSAGE
        # ----------------------------------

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
                    admin_result,
                    chat_id,
                    message_id,
                    reply_markup=None
                )

        except Exception as e:

            print("Admin message update error:", e)

    else:

        bot.answer_callback_query(
            call.id,
            "Invalid option!"
        )


# ==========================================
# RUN BOT
# ==========================================

print("🔥 VIP STORE BOT STARTED SUCCESSFULLY!")

bot.infinity_polling(
    skip_pending=True,
    timeout=30,
    long_polling_timeout=30
)
