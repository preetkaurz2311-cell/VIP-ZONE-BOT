import os
import time
import uuid
import base64
import sqlite3
import logging
import threading
from io import BytesIO
from datetime import datetime, timedelta, timezone
from http.server import HTTPServer, BaseHTTPRequestHandler

import requests
import telebot
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton

# ==================================================
# VIP STORE CONFIGURATION
# ==================================================

BOT_TOKEN = os.getenv("BOT_TOKEN")
PAYZAPI_API_KEY = os.getenv("PAYZAPI_API_KEY")

PAYZAPI_BASE_URL = "https://payzapi.in/api/v1"
PAYMENT_PROVIDER = "paytm"

ADMIN_ID = 8280336928
VIP_GROUP_ID = -1004441232280

DB_PATH = os.getenv("DB_PATH", "subscriptions.db")
PAYMENT_EXPIRY_MINUTES = 15
PAYMENT_CHECK_INTERVAL = 10

DEMO_LINK = "https://t.me/+YbsAOLv2JJEwZGE1"
SUPPORT_LINK = "https://t.me/VIPSUPPORRTBOT"

PLANS = {
    "monthly": {
        "name": "Monthly",
        "days": 30,
        "price": 1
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
    raise ValueError("BOT_TOKEN Render Environment Variables vich missing hai!")

if not PAYZAPI_API_KEY:
    raise ValueError("PAYZAPI_API_KEY Render Environment Variables vich missing hai!")

bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML")
db_lock = threading.RLock()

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
    return con


def init_db():
    with db_connect() as con:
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

        con.commit()


def utc_now():
    return datetime.now(timezone.utc)


def parse_date(value):
    try:
        return datetime.fromisoformat(value)
    except Exception:
        return None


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

    keyboard = InlineKeyboardMarkup(row_width=2)
    keyboard.add(
        InlineKeyboardButton("🛒 Buy Now", callback_data="buy"),
        InlineKeyboardButton("📺 DEMO", url=DEMO_LINK)
    )
    keyboard.add(
        InlineKeyboardButton("🔎 My Plan", callback_data="my_plan"),
        InlineKeyboardButton("💬 Contact Support", url=SUPPORT_LINK)
    )

    if message_id:
        try:
            bot.edit_message_text(
                text, chat_id, message_id,
                reply_markup=keyboard
            )
            return
        except Exception:
            pass

    bot.send_message(chat_id, text, reply_markup=keyboard)


def plans_menu(chat_id, message_id=None):
    text = (
        "⚡ <b>VIP STORE</b>\n\n"
        "Choose your Vip plan and step into exclusive content.\n\n"
        "🎁 Monthly — ₹199 (30 Days)\n"
        "🎁 3 Months — ₹499 (90 Days)\n"
        "🎁 Yearly — ₹999 (365 Days)\n\n"
        "✨ Premium video collection\n"
        "⚡ Activation after verified payment."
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
        InlineKeyboardButton("⬅️ Back", callback_data="home")
    )

    if message_id:
        try:
            bot.edit_message_text(
                text, chat_id, message_id,
                reply_markup=keyboard
            )
            return
        except Exception:
            pass

    bot.send_message(chat_id, text, reply_markup=keyboard)


# ==================================================
# MY PLAN
# ==================================================

def show_my_plan(chat_id, user_id, message_id=None):
    with db_connect() as con:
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
        InlineKeyboardButton("⬅️ Back", callback_data="home")
    )

    if message_id:
        try:
            bot.edit_message_text(
                text, chat_id, message_id,
                reply_markup=keyboard
            )
            return
        except Exception:
            pass

    bot.send_message(chat_id, text, reply_markup=keyboard)


# ==================================================
# PAYZAPI API
# ==================================================


def payzapi_headers():
    return {
        "x-api-key": PAYZAPI_API_KEY,
        "Content-Type": "application/json"
    }


def create_payzapi_order(user_id, plan_key):
    plan = PLANS[plan_key]

    client_order_id = (
        f"VIP-{user_id}-{int(time.time())}-{uuid.uuid4().hex[:8]}"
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
            f"PayZapi order create nahi hoya: {data}"
        )

    provider_order_id = str(data["order_id"])

    expected_amount = float(
        data.get(
            "payable_amount",
            data.get("amount", plan["price"])
        )
    )

    if expected_amount <= 0:
        raise ValueError(
            "PayZapi ne invalid payment amount ditta."
        )

    now = utc_now()
    expires = now + timedelta(
        minutes=PAYMENT_EXPIRY_MINUTES
    )

    with db_lock:
        with db_connect() as con:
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
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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

    return client_order_id, provider_order_id, data, expected_amount


def show_payment(chat_id, client_order_id, data, amount, plan):
    qr_data = data.get("qr_data")
    payment_url = data.get("payment_url")

    text = (
        "💳 <b>VIP STORE PAYMENT</b>\n\n"
        f"📦 Plan: {plan['name']}\n"
        f"📅 Duration: {plan['days']} Days\n"
        f"💰 Pay exactly: ₹{amount:.2f}\n\n"
        "📱 Scan QR using GPay / PhonePe / Paytm.\n"
        "⚠️ Pay the exact amount shown above.\n\n"
        f"🧾 Order ID:\n<code>{client_order_id}</code>\n\n"
        "⏳ Waiting for payment confirmation.\n"
        "Payment automatically check hovegi."
    )

    keyboard = InlineKeyboardMarkup()
    if payment_url:
        keyboard.add(
            InlineKeyboardButton("💳 PAY NOW", url=payment_url)
        )
    keyboard.add(
        InlineKeyboardButton(
            "🔍 CHECK PAYMENT",
            callback_data=f"check_{client_order_id}"
        ),
        InlineKeyboardButton(
            "❌ CANCEL",
            callback_data=f"cancel_{client_order_id}"
        )
    )

    sent = False

    if qr_data:
        try:
            if qr_data.startswith("data:") and "," in qr_data:
                qr_data = qr_data.split(",", 1)[1]

            qr_bytes = base64.b64decode(qr_data)
            photo = BytesIO(qr_bytes)
            photo.name = "vip_payment_qr.png"

            bot.send_photo(
                chat_id,
                photo,
                caption=text,
                reply_markup=keyboard
            )
            sent = True
        except Exception:
            logging.exception("QR image send nahi hoi.")

    if not sent:
        bot.send_message(
            chat_id,
            text + (
                "\n\nQR image available nahi. "
                "PAY NOW button use karo."
                if payment_url else
                "\n\nPayment link vi available nahi. Support naal contact karo."
            ),
            reply_markup=keyboard
        )


# ==================================================
# SUBSCRIPTION ACTIVATION + ONE-TIME INVITE
# ==================================================

def create_vip_invite():
    # No expire_date: link time-expiry nahi rakhega.
    # member_limit=1: sirf ik successful join.
    return bot.create_chat_invite_link(
        chat_id=VIP_GROUP_ID,
        member_limit=1,
        name=f"VIP-{uuid.uuid4().hex[:8]}"
    )


def fulfill_paid_order(client_order_id):
    with db_lock:
        with db_connect() as con:
            order = con.execute(
                "SELECT * FROM payment_orders WHERE client_order_id=?",
                (client_order_id,)
            ).fetchone()

        if not order or order["status"] == "fulfilled":
            return

        if order["status"] not in ("paid", "invite_pending"):
            return

        user_id = order["user_id"]

        try:
            invite = create_vip_invite()
        except Exception:
            logging.exception("VIP invite create nahi ho sakda.")
            with db_connect() as con:
                con.execute(
                    "UPDATE payment_orders SET status='invite_pending' WHERE client_order_id=?",
                    (client_order_id,)
                )
                con.commit()

            try:
                bot.send_message(
                    ADMIN_ID,
                    f"⚠️ Invite link create nahi hoya.\nOrder: {client_order_id}"
                )
            except Exception:
                pass
            return

        now = utc_now()

        with db_connect() as con:
            con.execute("BEGIN IMMEDIATE")

            current = con.execute(
                "SELECT * FROM payment_orders WHERE client_order_id=?",
                (client_order_id,)
            ).fetchone()

            if not current or current["status"] == "fulfilled":
                con.rollback()
                try:
                    bot.revoke_chat_invite_link(
                        VIP_GROUP_ID, invite.invite_link
                    )
                except Exception:
                    pass
                return

            old = con.execute(
                "SELECT expires_at FROM auto_subscriptions WHERE user_id=?",
                (user_id,)
            ).fetchone()

            old_expiry = parse_date(old["expires_at"]) if old else None
            start_from = (
                old_expiry if old_expiry and old_expiry > now else now
            )

            new_expiry = start_from + timedelta(days=current["days"])

            con.execute("""
                INSERT INTO auto_subscriptions (user_id, plan, expires_at)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    plan=excluded.plan,
                    expires_at=excluded.expires_at
            """, (
                user_id,
                current["plan_name"],
                new_expiry.isoformat()
            ))

            con.execute("""
                UPDATE payment_orders
                SET status='fulfilled', invite_link=?
                WHERE client_order_id=?
            """, (invite.invite_link, client_order_id))

            con.commit()

    try:
        bot.send_message(
            user_id,
            "🎉 <b>PAYMENT SUCCESSFUL!</b>\n\n"
            f"✅ Plan: {order['plan_name']}\n"
            f"📅 Validity: {order['days']} Days\n"
            f"💰 Amount: ₹{order['expected_amount']:.2f}\n\n"
            "👇 Join your VIP group using this one-time link:\n"
            f"{invite.invite_link}\n\n"
            "⚠️ Link sirf ik successful join layi hai."
        )
    except Exception:
        logging.exception("User nu invite message send nahi hoya.")

    try:
        bot.send_message(
            ADMIN_ID,
            "✅ VIP payment automatically verified.\n\n"
            f"User ID: {user_id}\n"
            f"Plan: {order['plan_name']}\n"
            f"Amount: ₹{order['expected_amount']:.2f}\n"
            f"Order: {client_order_id}"
        )
    except Exception:
        pass


# ==================================================
# PAYMENT VERIFICATION
# ==================================================

def check_one_payment(order):
    try:
        response = requests.get(
            f"{PAYZAPI_BASE_URL}/check",
            params={"order_id": order["provider_order_id"]},
            headers=payzapi_headers(),
            timeout=20
        )
        response.raise_for_status()
        data = response.json()

        if not data.get("ok"):
            return

        returned_order_id = str(data.get("order_id", ""))
        status = str(data.get("status", "")).lower()

        if returned_order_id != str(order["provider_order_id"]):
            logging.error("Order ID mismatch: %s", order["client_order_id"])
            return

        if status == "completed":
            try:
                paid_amount = float(data.get("amount"))
            except (TypeError, ValueError):
                logging.error("Payment amount missing.")
                return

            if abs(paid_amount - float(order["expected_amount"])) > 0.001:
                logging.error("Payment amount mismatch: %s", order["client_order_id"])
                return

            with db_lock:
                with db_connect() as con:
                    con.execute("BEGIN IMMEDIATE")
                    con.execute("""
                        UPDATE payment_orders
                        SET status='paid'
                        WHERE client_order_id=?
                        AND status='pending'
                    """, (order["client_order_id"],))
                    con.commit()

            fulfill_paid_order(order["client_order_id"])

        elif status == "expired":
            with db_connect() as con:
                con.execute("""
                    UPDATE payment_orders SET status='expired'
                    WHERE client_order_id=? AND status='pending'
                """, (order["client_order_id"],))
                con.commit()

    except Exception:
        logging.exception(
            "Payment check error: %s",
            order["client_order_id"]
        )


def payment_checker():
    while True:
        try:
            with db_connect() as con:
                orders = con.execute("""
                    SELECT * FROM payment_orders
                    WHERE status IN ('pending', 'paid', 'invite_pending')
                    ORDER BY created_at ASC
                    LIMIT 30
                """).fetchall()

            for order in orders:
                if order["status"] == "pending":
                    expiry = parse_date(order["expires_at"])

                    if expiry and utc_now() > expiry:
                        with db_connect() as con:
                            con.execute("""
                                UPDATE payment_orders
                                SET status='expired'
                                WHERE client_order_id=? AND status='pending'
                            """, (order["client_order_id"],))
                            con.commit()
                        continue

                    check_one_payment(order)

                elif order["status"] in ("paid", "invite_pending"):
                    fulfill_paid_order(order["client_order_id"])

        except Exception:
            logging.exception("Payment checker error.")

        time.sleep(PAYMENT_CHECK_INTERVAL)


# ==================================================
# TELEGRAM COMMANDS
# ==================================================

@bot.message_handler(commands=["start"])
def start(message):
    main_menu(message.chat.id)


@bot.message_handler(commands=["myplan"])
def myplan_command(message):
    show_my_plan(message.chat.id, message.from_user.id)


# ==================================================
# CALLBACK HANDLER
# ==================================================

@bot.callback_query_handler(func=lambda call: True)
def callbacks(call):
    data = call.data
    chat_id = call.message.chat.id
    user_id = call.from_user.id
    message_id = call.message.message_id

    bot.answer_callback_query(call.id)

    if data == "home":
        main_menu(chat_id, message_id)
        return

    if data == "buy":
        plans_menu(chat_id, message_id)
        return

    if data == "my_plan":
        show_my_plan(chat_id, user_id, message_id)
        return

    if data in PLANS:
        plan = PLANS[data]

        try:
            bot.edit_message_text(
                "⏳ Payment QR generate ho reha hai...",
                chat_id,
                message_id
            )

            client_id, provider_id, result, amount = (
                create_payzapi_order(user_id, data)
            )

            show_payment(chat_id, client_id, result, amount, plan)

        except Exception:
            logging.exception("PayZapi order create error.")
            bot.send_message(
                chat_id,
                "❌ Payment QR create nahi ho sakeya.\n"
                "Thodi der baad dubara try karo jaan support naal contact karo."
            )
        return

    if data.startswith("check_"):
        client_id = data.replace("check_", "", 1)

        with db_connect() as con:
            order = con.execute(
                "SELECT * FROM payment_orders WHERE client_order_id=? AND user_id=?",
                (client_id, user_id)
            ).fetchone()

        if not order:
            bot.send_message(chat_id, "❌ Order nahi labheya.")
            return

        if order["status"] == "fulfilled":
            bot.send_message(
                chat_id,
                "✅ Payment already verified. Apna VIP invite message check karo."
            )
        elif order["status"] in ("paid", "invite_pending"):
            fulfill_paid_order(client_id)
            bot.send_message(chat_id, "⏳ Payment verified. Invite process ho reha hai.")
        elif order["status"] == "pending":
            check_one_payment(order)

            with db_connect() as con:
                updated = con.execute(
                    "SELECT status FROM payment_orders WHERE client_order_id=?",
                    (client_id,)
                ).fetchone()

            if updated and updated["status"] == "fulfilled":
                bot.send_message(chat_id, "✅ Payment successful! Invite message check karo.")
            else:
                bot.send_message(
                    chat_id,
                    "⏳ Haje payment confirm nahi hoi. "
                    "Payment karan ton baad kujh seconds wait karo."
                )
        else:
            bot.send_message(
                chat_id,
                "❌ Eh order expired/cancelled hai. Nawa order banao."
            )
        return

    if data.startswith("cancel_"):
        client_id = data.replace("cancel_", "", 1)

        with db_connect() as con:
            order = con.execute(
                "SELECT * FROM payment_orders WHERE client_order_id=? AND user_id=?",
                (client_id, user_id)
            ).fetchone()

            if order and order["status"] == "pending":
                con.execute("""
                    UPDATE payment_orders SET status='cancelled'
                    WHERE client_order_id=? AND status='pending'
                """, (client_id,))
                con.commit()

        plans_menu(chat_id, message_id)
        return


# ==================================================
# REVOKE INVITE AFTER SUCCESSFUL JOIN
# ==================================================

@bot.chat_member_handler()
def member_update(update):
    try:
        if update.chat.id != VIP_GROUP_ID:
            return

        old_status = update.old_chat_member.status
        new_status = update.new_chat_member.status

        if new_status not in ("member", "administrator", "creator"):
            return

        if old_status in ("member", "administrator", "creator"):
            return

        user_id = update.new_chat_member.user.id

        with db_connect() as con:
            orders = con.execute("""
                SELECT client_order_id, invite_link
                FROM payment_orders
                WHERE user_id=? AND status='fulfilled'
                AND invite_link IS NOT NULL
            """, (user_id,)).fetchall()

        for order in orders:
            try:
                bot.revoke_chat_invite_link(
                    VIP_GROUP_ID,
                    order["invite_link"]
                )
                logging.info(
                    "Invite revoked after join: %s",
                    order["client_order_id"]
                )
            except Exception:
                logging.exception("Invite revoke error.")

    except Exception:
        logging.exception("Chat member update error.")


# ==================================================
# SIMPLE HTTP SERVER FOR RENDER WEB SERVICE
# ==================================================

class HealthHandler(BaseHTTPRequestHandler):

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(b"VIP STORE bot is running")
def show_payment(chat_id, client_order_id, data, amount, plan):

    qr_data = data.get("qr_data")
    payment_url = data.get("payment_url")

    text_msg = (
        "💎 VIP STORE PAYMENT\n\n"
        f"📦 Plan: {plan['name']}\n"
        f"💰 Amount: ₹{amount}\n"
        f"🆔 Order ID: {client_order_id}\n\n"
        "👇 Scan QR code to complete payment.\n"
        "Payment complete hon ton baad bot "
        "automatically verify karega."
    )

    if qr_data:
        try:
            if qr_data.startswith("data:image"):
                import base64
                import io

                image_data = qr_data.split(",", 1)[1]
                photo = io.BytesIO(
                    base64.b64decode(image_data)
                )
                photo.name = "payment_qr.png"

                bot.send_photo(
                    chat_id,
                    photo=photo,
                    caption=text_msg
                )

            elif qr_data.startswith("http"):
                bot.send_photo(
                    chat_id,
                    photo=qr_data,
                    caption=text_msg
                )

            else:
                import qrcode
                import io

                qr = qrcode.make(qr_data)
                photo = io.BytesIO()
                qr.save(photo, format="PNG")
                photo.seek(0)

                bot.send_photo(
                    chat_id,
                    photo=photo,
                    caption=text_msg
                )

        except Exception as e:
            print("QR ERROR:", e)

            bot.send_message(
                chat_id,
                text_msg + "\n\nQR display nahi hoya."
            )

    elif payment_url:
        bot.send_message(
            chat_id,
            text_msg + "\n\nPayment URL:\n" + payment_url
        )

    else:
        bot.send_message(
            chat_id,
            "❌ Payment QR unavailable. "
            "Please contact support."
        )


    def log_message(self, format, *args):
        return


def start_http_server():
    port = int(os.getenv("PORT", "10000"))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    logging.info("Health server running on port %s", port)
    server.serve_forever()

# ==================================================
# START BOT
# ==================================================

if __name__ == "__main__":
    init_db()

    threading.Thread(
        target=start_http_server,
        daemon=True
    ).start()

    threading.Thread(
        target=payment_checker,
        daemon=True
    ).start()

    logging.info("VIP STORE bot starting...")

    bot.infinity_polling(
        skip_pending=True,
        timeout=30,
        long_polling_timeout=30,
        allowed_updates=["message", "callback_query", "chat_member"]
    )
