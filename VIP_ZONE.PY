import os
import sqlite3
import threading
import math
import telebot
from datetime import datetime, timedelta
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton
# =====================================
# CONFIGURATION
# =====================================
TOKEN = os.getenv("BOT_TOKEN")
if not TOKEN:
    raise ValueError("BOT_TOKEN is missing!")
bot = telebot.TeleBot(TOKEN)
ADMIN_ID = 8280336928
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
db_lock = threading.Lock()
# =====================================
# DATABASE SETUP
# =====================================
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
# =====================================
# MESSAGES
# =====================================
WELCOME_MESSAGE = """
🔥 WELCOME TO VIP STORE 🔥
Welcome! We're glad to have you here.
✨ Explore our subscription plans.
🎯 Check out the demo.
⚡ Get support whenever you need assistance.
👇 Select an option below:
"""
VIP_MESSAGE = """
⚡ VIP
━━━━━━━━━━━━━━━━━━━━━━━
🔒 Choose your VIP plan and step into exclusive content ✔️
💎 1 Month — ₹199
💎 3 Months — ₹499 (₹166/m, 16% cheaper)
💎 12 Months — ₹999 (₹83/m, 58% cheaper)
💎 Access our premium video collection
⚡️ Instant activation after purchase
🔒 Upgrade now and enjoy a true VIP experience.
"""
# =====================================
# MAIN MENU
# =====================================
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
# =====================================
# VIP PLANS MENU
# =====================================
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
# =====================================
# PAYMENT CANCEL BUTTON
# =====================================
def payment_cancel_menu():
    keyboard = InlineKeyboardMarkup()
    keyboard.add(
        InlineKeyboardButton(
            "❌ CANCEL",
            callback_data="cancel_payment"
        )
    )
    return keyboard
# =====================================
# ADMIN APPROVAL MENU
# =====================================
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
# =====================================
# START COMMAND
# =====================================
@bot.message_handler(commands=["start"])
def start(message):
    bot.send_message(
        message.chat.id,
        WELCOME_MESSAGE,
        reply_markup=main_menu()
    )
# =====================================
# CANCEL COMMAND
# =====================================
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
        "❌ Payment cancelled.",
        reply_markup=vip_menu()
    )
# =====================================
# SELECT PLAN AND SHOW QR
# =====================================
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
    # Delete old VIP plans message
    try:
        bot.delete_message(
            chat_id,
            old_message_id
        )
    except Exception as e:
        print("Old message delete error:", e)
    # Payment message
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
    # Show QR FIRST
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
            "⚠️ QR image not found!\n\n" + caption,
            reply_markup=payment_cancel_menu()
        )
# =====================================
# RECEIVE PAYMENT SCREENSHOT
# =====================================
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
            INSERT INTO payments
            (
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
        "⚠️ Verify actual UPI transaction before approval."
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
            "⚠️ Request saved, but admin notification failed. "
            "Please contact support."
        )
# =====================================
# ALL BUTTON CALLBACKS
# =====================================
@bot.callback_query_handler(func=lambda call: True)
def callbacks(call):
    chat_id = call.message.chat.id
    message_id = call.message.message_id
    # ---------------------------------
    # BUY NOW
    # ---------------------------------
    if call.data == "buy":
        bot.answer_callback_query(call.id)
        bot.edit_message_text(
            VIP_MESSAGE,
            chat_id,
            message_id,
            reply_markup=vip_menu()
        )
    # ---------------------------------
    # BACK TO MAIN MENU
    # ---------------------------------
    elif call.data == "back":
        bot.answer_callback_query(call.id)
        bot.edit_message_text(
            WELCOME_MESSAGE,
            chat_id,
            message_id,
            reply_markup=main_menu()
        )
    # ---------------------------------
    # PLAN SELECTION
    # ---------------------------------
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
    # ---------------------------------
    # CANCEL PAYMENT AND RETURN TO PLANS
    # ---------------------------------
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
        # Delete complete QR/payment message
        try:
            bot.delete_message(
                chat_id,
                message_id
            )
        except Exception as e:
            print("Payment message delete error:", e)
        # Show full VIP plans message again
        bot.send_message(
            chat_id,
            VIP_MESSAGE,
            reply_markup=vip_menu()
        )
    # ---------------------------------
    # MY PLAN
    # ---------------------------------
    elif call.data == "plan":
        bot.answer_callback_query(call.id)
        keyboard = InlineKeyboardMarkup(row_width=1)
        keyboard.add(
            InlineKeyboardButton(
                "⬅️ Back",
                callback_data="home"
            )
        )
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
                text = (
                    "✅ ACTIVE SUBSCRIPTION\n\n"
                    f"💎 Plan: {result['plan']}\n"
                    f"📅 Expiry: {result['expiry']}\n"
                    f"⏳ Remaining: {days_left} days"
                )
            else:
                text = "❌ YOUR SUBSCRIPTION HAS EXPIRED."
        else:
            text = (
                "❌ NO ACTIVE SUBSCRIPTION FOUND.\n\n"
                "🛒 Buy a plan to get VIP access."
            )
        bot.send_message(
            chat_id,
            text,
            reply_markup=keyboard
        )
    # ---------------------------------
    # BACK TO HOME
    # ---------------------------------
    elif call.data == "home":
        bot.answer_callback_query(call.id)
        bot.send_message(
            chat_id,
            WELCOME_MESSAGE,
            reply_markup=main_menu()
        )
    # ---------------------------------
    # ADMIN APPROVE / REJECT
    # ---------------------------------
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
                        INSERT INTO subscriptions
                        (user_id, plan, expiry)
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
                print("Database approval error:", e)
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
        try:
            if action == "approve":
                bot.send_message(
                    payment["user_id"],
                    "🎉 PAYMENT APPROVED!\n\n"
                    "✅ Your VIP subscription is now active.\n\n"
                    f"💎 Plan: {payment['plan']}\n"
                    f"💰 Paid: ₹{payment['price']}\n"
                    f"📅 Expiry: {expiry_text}\n\n"
                    "Thank you for purchasing VIP!"
                )
                admin_result = (
                    "✅ PAYMENT APPROVED\n\n"
                    f"Payment ID: #{payment_id}\n"
                    f"User ID: {payment['user_id']}\n"
                    f"Plan: {payment['plan']}\n"
                    f"Amount: ₹{payment['price']}\n"
                    f"Expiry: {expiry_text}"
                )
            else:
                bot.send_message(
                    payment["user_id"],
                    "❌ PAYMENT REJECTED.\n\n"
                    "Please contact support if you believe this is a mistake."
                )
                admin_result = (
                    "❌ PAYMENT REJECTED\n\n"
                    f"Payment ID: #{payment_id}\n"
                    f"User ID: {payment['user_id']}"
                )
            bot.edit_message_caption(
                caption=admin_result,
                chat_id=chat_id,
                message_id=message_id,
                reply_markup=None
            )
        except Exception as e:
            print("Notification error:", e)
    else:
        bot.answer_callback_query(
            call.id,
            "Invalid option!"
        )
# =====================================
# RUN BOT
# =====================================
print("🔥 VIP MEMBERSHIP BOT STARTED!")
bot.infinity_polling(
    skip_pending=True,
    timeout=30,
    long_polling_timeout=30
)
