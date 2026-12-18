import os, json, time, asyncio, io, signal, threading
from datetime import datetime, timedelta, timezone
import requests
import qrcode
from flask import Flask, request
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, MessageEntity
from telegram.ext import (ApplicationBuilder, CommandHandler, CallbackQueryHandler,
                          MessageHandler, ContextTypes, filters)

# ================== CONFIG ==================
BOT_TOKEN = os.environ["9085661972:AAG7X-A5R-CblMfsxoR_sfrXpCWmoMaNdrk"]
PAY_API_KEY = os.environ["gwx_Rdlxuj8ZQrild9Lv97L1HPXBg7OS-liF"]
UPI_ID = os.environ.get("UPI_ID", "vansh111@naviaxis")
PORT = int(os.environ.get("PORT", 10000))
PAY_BASE = "https://paymentgatewayx.apps.bot-hosting.cloud"
DATA_FILE = "bot_data.json"
STOP_SECRET = "Hackerbaby"
POLL_SECONDS = 2
POLL_TIMEOUT = 15 * 60
IST = timezone(timedelta(hours=5, minutes=30))

# ================== FONT STYLE ==================
def style(text: str) -> str:
    out = []
    for ch in text:
        if 'A' <= ch <= 'Z':
            out.append(chr(0x1D608 + (ord(ch) - ord('A'))))
        elif 'a' <= ch <= 'z':
            out.append(chr(0x1D622 + (ord(ch) - ord('a'))))
        elif '0' <= ch <= '9':
            out.append(chr(0x1D7EC + (ord(ch) - ord('0'))))
        else:
            out.append(ch)
    return "".join(out)

def u16len(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2

def quote_entities(text: str):
    return [MessageEntity(type=MessageEntity.BLOCKQUOTE, offset=0, length=u16len(text))]

async def send_quoted(message, text, reply_markup=None):
    await message.reply_text(text, entities=quote_entities(text), reply_markup=reply_markup)

# ================== DATA ==================
def now_str():
    return datetime.now(IST).strftime("%d-%m-%Y %H:%M:%S")

def today_prefix():
    return datetime.now(IST).strftime("%d-%m-%Y")

def load_data():
    d = {}
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE) as f:
            d = json.load(f)
    d.setdefault("owner_id", None)
    d.setdefault("amount", 100)
    d.setdefault("welcome_text", "Pay below to get access.")
    d.setdefault("links", [])
    d.setdefault("orders", [])
    return d

def save_data():
    with open(DATA_FILE, "w") as f:
        json.dump(data, f)

data = load_data()
pending_owner = {}   # {uid: "amount" | "text" | "links"}
active_orders = {}   # {uid: {"order_id": ..., "amount": ...}}

def is_owner(uid):
    return data["owner_id"] is not None and uid == data["owner_id"]

def record_order(order_id, user, amount):
    data["orders"].append({
        "order_id": order_id,
        "uid": user.id,
        "username": user.username or "",
        "name": user.first_name or "",
        "amount": amount,
        "status": "pending",
        "created": now_str(),
        "paid_at": "",
    })
    save_data()

def set_order_status(order_id, status):
    for o in data["orders"]:
        if o["order_id"] == order_id:
            o["status"] = status
            if status == "paid":
                o["paid_at"] = now_str()
            break
    save_data()

# ================== PAYMENT API ==================
def api_headers():
    return {"X-API-Key": PAY_API_KEY, "Content-Type": "application/json"}

def create_order(order_id, amount):
    r = requests.post(f"{PAY_BASE}/api/order", headers=api_headers(),
                      json={"order_id": order_id, "amount": amount}, timeout=15)
    r.raise_for_status()
    return r.json()

def verify_order(order_id):
    r = requests.get(f"{PAY_BASE}/api/verify/{order_id}", headers=api_headers(), timeout=15)
    r.raise_for_status()
    return r.json()

def is_paid(resp: dict, expected_amount) -> bool:
    # Gateway response: {"order_id", "pay_amount", "status", "utr"}
    status = str(resp.get("status", "")).lower()
    paid_statuses = ("paid", "success", "completed", "verified", "captured")
    paid = status in paid_statuses or (bool(resp.get("utr")) and status != "pending")
    if not paid:
        return False
    received = resp.get("pay_amount")
    if received is None:
        received = resp.get("amount")
    if received is None:
        return False
    try:
        return float(received) >= float(expected_amount)
    except (TypeError, ValueError):
        return False

def make_upi_qr(order_id, amount) -> io.BytesIO:
    upi_link = f"upi://pay?pa={UPI_ID}&pn=Payment&am={amount}&cu=INR&tn={order_id}"
    img = qrcode.make(upi_link)
    bio = io.BytesIO()
    img.save(bio, "PNG")
    bio.seek(0)
    return bio

async def wait_for_payment(bot, chat_id, uid, order_id, amount):
    start = time.time()
    try:
        while time.time() - start < POLL_TIMEOUT:
            try:
                resp = await asyncio.to_thread(verify_order, order_id)
                print(f"[VERIFY {order_id}] {resp}", flush=True)
                if is_paid(resp, amount):
                    set_order_status(order_id, "paid")
                    links_text = "\n".join(data["links"]) if data["links"] else "Owner has not set any links yet."
                    msg = (f"✅ Payment verified!\n"
                           f"Amount received: ₹{amount}\n"
                           f"UTR: {resp.get('utr') or 'N/A'}\n\n"
                           f"🔗 Your links:\n{links_text}\n\n"
                           f"Enjoy! Thanks for trusting us 🙏")
                    await bot.send_message(chat_id, style(msg.split("\n")[0]) + "\n" + "\n".join(msg.split("\n")[1:]) if False else style_block(msg),
                                           entities=quote_entities(style_block(msg)))
                    return
            except Exception as e:
                print(f"[VERIFY ERROR {order_id}] {e}", flush=True)
            await asyncio.sleep(POLL_SECONDS)
        set_order_status(order_id, "expired")
        t = style("Payment timed out. Send /start to pay again.")
        await bot.send_message(chat_id, t, entities=quote_entities(t))
    finally:
        active_orders.pop(uid, None)

def style_block(text: str) -> str:
    # Styles only the words, keeps links, UPI IDs and emoji untouched
    lines = []
    for line in text.split("\n"):
        if line.startswith("http") or "@" in line:
            lines.append(line)
        else:
            lines.append(style(line))
    return "\n".join(lines)

# ================== USER HANDLERS ==================
async def start_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if data["owner_id"] is None:
        data["owner_id"] = user.id
        save_data()

    raw = (f"WELCOME {user.first_name}\n"
           f"User Name: @{user.username or 'none'}\n"
           f"User ID: {user.id}\n\n"
           f"{data['welcome_text']}")
    text = style_block(raw)
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("💳 " + style("Pay"), callback_data="pay")]])
    await update.message.reply_text(text, entities=quote_entities(text), reply_markup=kb)

async def pay_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    chat_id = q.message.chat_id

    if uid in active_orders:
        t = style("You already have a pending payment. Please complete it first.")
        await ctx.bot.send_message(chat_id, t, entities=quote_entities(t))
        return

    amount = data["amount"]
    order_id = f"O{uid}{int(time.time())}"

    try:
        await asyncio.to_thread(create_order, order_id, amount)
    except Exception as e:
        t = style("Could not create the order. Please try again later.")
        await ctx.bot.send_message(chat_id, t, entities=quote_entities(t))
        print(f"[ORDER ERROR {order_id}] {e}", flush=True)
        return

    record_order(order_id, q.from_user, amount)
    active_orders[uid] = {"order_id": order_id, "amount": amount}

    caption = style_block(f"Amount: ₹{amount}\n"
                          f"Order ID: {order_id}\n\n"
                          f"Scan the QR and pay.\n"
                          f"Payment will be verified automatically ✅")
    qr = make_upi_qr(order_id, amount)
    await ctx.bot.send_photo(chat_id, photo=qr, caption=caption,
                             caption_entities=quote_entities(caption))

    asyncio.create_task(wait_for_payment(ctx.bot, chat_id, uid, order_id, amount))

# ================== OWNER REPORTS ==================
def stats_text():
    orders = data["orders"]
    paid = [o for o in orders if o["status"] == "paid"]
    pending = [o for o in orders if o["status"] == "pending"]
    expired = [o for o in orders if o["status"] == "expired"]
    revenue = sum(float(o["amount"]) for o in paid)
    raw = (f"📊 Stats\n\n"
           f"Total QR generated: {len(orders)}\n"
           f"Successful payments: {len(paid)}\n"
           f"Pending: {len(pending)}\n"
           f"Expired: {len(expired)}\n"
           f"Total revenue: ₹{revenue:g}")
    return style_block(raw)

def paid_users_text(limit=30):
    paid = [o for o in data["orders"] if o["status"] == "paid"]
    if not paid:
        return style("No successful payments yet.")
    lines = []
    for o in reversed(paid[-limit:]):
        uname = f"@{o['username']}" if o["username"] else "no username"
        lines.append(f"{o['paid_at']} | {o['name']} ({uname}) | ID {o['uid']} | ₹{o['amount']} | {o['order_id']}")
    return style("✅ Successful payments (latest first)") + "\n\n" + "\n".join(lines)

def today_activity_text():
    today = today_prefix()
    todays = [o for o in data["orders"] if o["created"].startswith(today)]
    if not todays:
        return style("No orders created today yet.")
    status_icon = {"paid": "✅", "pending": "⏳", "expired": "❌"}
    lines = []
    for o in reversed(todays[-40:]):
        uname = f"@{o['username']}" if o["username"] else "no username"
        icon = status_icon.get(o["status"], "?")
        lines.append(f"{icon} {o['created'][11:]} | {o['name']} ({uname}) | ID {o['uid']} | ₹{o['amount']} | {o['status']}")
    return style(f"📋 Today's activity ({len(todays)} orders)") + "\n\n" + "\n".join(lines)

# ================== OWNER PANEL ==================
async def owner_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update.effective_user.id):
        t = style("Only the owner can access this panel.")
        await update.message.reply_text(t, entities=quote_entities(t))
        return
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton(style("📊 Stats"), callback_data="own_stats")],
        [InlineKeyboardButton(style("👥 Paid Users"), callback_data="own_paid")],
        [InlineKeyboardButton(style("📋 Today's Activity"), callback_data="own_today")],
        [InlineKeyboardButton(style("💰 Set Amount"), callback_data="own_amount")],
        [InlineKeyboardButton(style("📝 Set Welcome Text"), callback_data="own_text")],
        [InlineKeyboardButton(style("🔗 Set Bot Links"), callback_data="own_links")],
        [InlineKeyboardButton(style("👀 Show Settings"), callback_data="own_show")],
    ])
    t = style("👑 Owner Panel")
    await update.message.reply_text(t, entities=quote_entities(t), reply_markup=kb)

async def owner_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    if not is_owner(uid):
        t = style("Only the owner can do this.")
        await q.message.reply_text(t, entities=quote_entities(t))
        return

    if q.data == "own_stats":
        t = stats_text()
        await q.message.reply_text(t, entities=quote_entities(t))
    elif q.data == "own_paid":
        t = paid_users_text()[:4000]
        await q.message.reply_text(t, entities=quote_entities(t))
    elif q.data == "own_today":
        t = today_activity_text()[:4000]
        await q.message.reply_text(t, entities=quote_entities(t))
    elif q.data == "own_amount":
        pending_owner[uid] = "amount"
        t = style("Send the new amount as a number (example: 100)")
        await q.message.reply_text(t, entities=quote_entities(t))
    elif q.data == "own_text":
        pending_owner[uid] = "text"
        t = style("Send the text to show below the welcome message.")
        await q.message.reply_text(t, entities=quote_entities(t))
    elif q.data == "own_links":
        pending_owner[uid] = "links"
        t = style("Send the bot links, one link per line.") + "\nhttps://t.me/+abc\nhttps://t.me/+xyz"
        await q.message.reply_text(t, entities=quote_entities(t))
    elif q.data == "own_show":
        links = "\n".join(data["links"]) or "(none)"
        t = style_block(f"Amount: ₹{data['amount']}\n\nWelcome text:\n{data['welcome_text']}") + "\n\n" + style("Links:") + "\n" + links
        await q.message.reply_text(t, entities=quote_entities(t))

async def owner_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if uid not in pending_owner:
        return
    step = pending_owner.pop(uid)
    text = (update.message.text or "").strip()

    if step == "amount":
        try:
            amount = float(text)
            if amount <= 0:
                raise ValueError
        except ValueError:
            t = style("Invalid amount. Send a positive number only.")
            await update.message.reply_text(t, entities=quote_entities(t))
            return
        data["amount"] = int(amount) if amount.is_integer() else amount
        save_data()
        t = style(f"✅ Amount set: ₹{data['amount']}")
        await update.message.reply_text(t, entities=quote_entities(t))

    elif step == "text":
        data["welcome_text"] = text
        save_data()
        t = style("✅ Welcome text saved.")
        await update.message.reply_text(t, entities=quote_entities(t))

    elif step == "links":
        links = [l.strip() for l in text.splitlines() if l.strip()]
        data["links"] = links
        save_data()
        t = style(f"✅ {len(links)} link(s) saved.")
        await update.message.reply_text(t, entities=quote_entities(t))

async def check_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update.effective_user.id):
        return
    if not ctx.args:
        await update.message.reply_text("Use: /check <order_id>")
        return
    oid = ctx.args[0]
    try:
        resp = await asyncio.to_thread(verify_order, oid)
        await update.message.reply_text(
            f"Raw response:\n{json.dumps(resp, indent=2, ensure_ascii=False)[:3500]}")
    except Exception as e:
        await update.message.reply_text(f"Error: {e}")

# ================== FLASK: HEALTH + REMOTE STOP ==================
web = Flask(__name__)

@web.get("/health")
def health():
    return {"status": "ok"}

@web.post("/stop")
def stop_bot():
    token = request.headers.get("X-Stop-Key") or request.args.get("key")
    if token != STOP_SECRET:
        return {"status": "error", "message": "unauthorized"}, 401

    def shutdown():
        time.sleep(1)
        os.kill(os.getpid(), signal.SIGINT)

    threading.Thread(target=shutdown, daemon=True).start()
    return {"status": "stopping"}

def run_flask():
    web.run(host="0.0.0.0", port=PORT)

# ================== MAIN ==================
app = ApplicationBuilder().token(BOT_TOKEN).build()
app.add_handler(CommandHandler("start", start_cmd))
app.add_handler(CommandHandler("owner", owner_cmd))
app.add_handler(CommandHandler("check", check_cmd))
app.add_handler(CallbackQueryHandler(pay_cb, pattern="^pay$"))
app.add_handler(CallbackQueryHandler(owner_cb, pattern="^own_"))
app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, owner_text))

threading.Thread(target=run_flask, daemon=True).start()
app.run_polling(drop_pending_updates=True)
