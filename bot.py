import os, json, time, asyncio, io
import requests
import qrcode
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (ApplicationBuilder, CommandHandler, CallbackQueryHandler,
                          MessageHandler, ContextTypes, filters)

# ================== CONFIG (environment variables se) ==================
BOT_TOKEN = os.environ["9085661972:AAG59GjCSeLxyXM6xE9p6n_dBJg_ETBHpWc"]
PAY_API_KEY = os.environ["gwx_Rdlxuj8ZQrild9Lv97L1HPXBg7OS-liF"]
UPI_ID = os.environ.get("UPI_ID", "vansh111@naviaxis")
PAY_BASE = "https://paymentgatewayx.apps.bot-hosting.cloud"
DATA_FILE = "bot_data.json"
POLL_SECONDS = 2
POLL_TIMEOUT = 15 * 60  # 15 minute tak payment ka wait

# ================== DATA ==================
def load_data():
    d = {}
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE) as f:
            d = json.load(f)
    d.setdefault("owner_id", None)
    d.setdefault("amount", 100)
    d.setdefault("welcome_text", "Pay below to get access.")
    d.setdefault("links", [])
    return d

def save_data():
    with open(DATA_FILE, "w") as f:
        json.dump(data, f)

data = load_data()
pending_owner = {}   # owner ke input steps: {uid: "amount" | "text" | "links"}
active_orders = {}   # {uid: {"order_id": ..., "amount": ...}} ek user ek time pe ek hi order

def is_owner(uid):
    return data["owner_id"] is not None and uid == data["owner_id"]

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
    status = str(resp.get("status", "")).lower()
    paid = status in ("paid", "verified", "success", "completed") or resp.get("paid") is True
    if not paid:
        return False

    # Amount match: gateway ka amount owner ke set amount se kam nahi hona chahiye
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
                if is_paid(resp, amount):
                    links_text = "\n".join(data["links"]) if data["links"] else "Owner ne abhi links set nahi kiye."
                    await bot.send_message(chat_id,
                        f"✅ Payment verified!\nAmount received: ₹{amount}\n\n"
                        f"🔗 Your links:\n{links_text}\n\n"
                        f"Enjoy! Thanks for trusting us 🙏")
                    return
            except Exception:
                pass  # network/API error pe agle poll me retry
            await asyncio.sleep(POLL_SECONDS)
        await bot.send_message(chat_id, "⏰ Payment time out ho gaya. Dubara /start karke pay karo.")
    finally:
        active_orders.pop(uid, None)

# ================== USER HANDLERS ==================
async def start_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if data["owner_id"] is None:
        data["owner_id"] = user.id
        save_data()

    text = (f"WELCOME {user.first_name}\n"
            f"User Name: @{user.username or 'none'}\n"
            f"User ID: {user.id}\n\n"
            f"{data['welcome_text']}")
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("💳 Pay", callback_data="pay")]])
    await update.message.reply_text(text, reply_markup=kb)

async def pay_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    chat_id = q.message.chat_id

    if uid in active_orders:
        await ctx.bot.send_message(chat_id, "Tumhara ek payment pehle se pending hai, usko complete karo.")
        return

    amount = data["amount"]
    order_id = f"O{uid}{int(time.time())}"

    try:
        await asyncio.to_thread(create_order, order_id, amount)
    except Exception as e:
        await ctx.bot.send_message(chat_id, f"Order create nahi ho paya, thodi der baad try karo.\n{e}")
        return

    active_orders[uid] = {"order_id": order_id, "amount": amount}
    qr = make_upi_qr(order_id, amount)
    await ctx.bot.send_photo(
        chat_id,
        photo=qr,
        caption=(f"💰 Amount: ₹{amount}\n"
                 f"🧾 Order ID: {order_id}\n\n"
                 f"QR scan karke pay karo.\n"
                 f"Payment automatically verify ho jayega ✅"))

    asyncio.create_task(wait_for_payment(ctx.bot, chat_id, uid, order_id, amount))

# ================== OWNER PANEL ==================
async def owner_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update.effective_user.id):
        await update.message.reply_text("Sirf owner ye panel use kar sakta hai.")
        return
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("💰 Set Amount", callback_data="own_amount")],
        [InlineKeyboardButton("📝 Set Welcome Text", callback_data="own_text")],
        [InlineKeyboardButton("🔗 Set Bot Links", callback_data="own_links")],
        [InlineKeyboardButton("👀 Show Current Settings", callback_data="own_show")],
    ])
    await update.message.reply_text("👑 Owner Panel", reply_markup=kb)

async def owner_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    if not is_owner(uid):
        await q.edit_message_text("Sirf owner ye kar sakta hai.")
        return

    if q.data == "own_amount":
        pending_owner[uid] = "amount"
        await q.edit_message_text("Naya amount number me bhejo (example: 100)")
    elif q.data == "own_text":
        pending_owner[uid] = "text"
        await q.edit_message_text("Welcome ke neeche jo text dikhana hai wo bhejo.")
    elif q.data == "own_links":
        pending_owner[uid] = "links"
        await q.edit_message_text("Bot links bhejo, har link nayi line me.\nExample:\nhttps://t.me/+abc\nhttps://t.me/+xyz")
    elif q.data == "own_show":
        links = "\n".join(data["links"]) or "(none)"
        await q.edit_message_text(f"Amount: ₹{data['amount']}\n\nWelcome text:\n{data['welcome_text']}\n\nLinks:\n{links}")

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
            await update.message.reply_text("Invalid amount. Sirf positive number bhejo.")
            return
        data["amount"] = int(amount) if amount.is_integer() else amount
        save_data()
        await update.message.reply_text(f"✅ Amount set: ₹{data['amount']}")

    elif step == "text":
        data["welcome_text"] = text
        save_data()
        await update.message.reply_text("✅ Welcome text set.")

    elif step == "links":
        links = [l.strip() for l in text.splitlines() if l.strip()]
        data["links"] = links
        save_data()
        await update.message.reply_text(f"✅ {len(links)} link(s) set.")

# ================== MAIN ==================
app = ApplicationBuilder().token(BOT_TOKEN).build()
app.add_handler(CommandHandler("start", start_cmd))
app.add_handler(CommandHandler("owner", owner_cmd))
app.add_handler(CallbackQueryHandler(pay_cb, pattern="^pay$"))
app.add_handler(CallbackQueryHandler(owner_cb, pattern="^own_"))
app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, owner_text))

app.run_polling(drop_pending_updates=True)
