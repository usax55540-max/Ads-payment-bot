import os, json, time, asyncio, io, re, signal, threading
from datetime import datetime, timedelta, timezone
from urllib.parse import quote
import requests
import qrcode
from flask import Flask, request
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, MessageEntity
from telegram.ext import (ApplicationBuilder, CommandHandler, CallbackQueryHandler,
                          MessageHandler, ContextTypes, filters)

# ================== CONFIG (sab kuch Environment Variables me) ==================
BOT_TOKEN = os.environ["9085661972:AAGtmCT_uK0rXvVIKhMg9ALiS9AdN2Nk3SQ"]
PAY_API_KEY = os.environ["gx_6YGzDWEiC2CgnijYqNhMKqKZa74Dd-gL"]
GATEWAY_URL = os.environ.get("GATEWAY_URL", "https://paymentgatewayapix.apps.bot-hosting.cloud").rstrip("/")
UPI_ID = os.environ.get("UPI_ID", "vansh111@naviaxis")
PAYEE_NAME = os.environ.get("PAYEE_NAME", "Payment")
PORT = int(os.environ.get("PORT", 10000))
STOP_SECRET = os.environ.get("STOP_SECRET", "")
DATA_FILE = "bot_data.json"
UTR_WAIT_SECONDS = 30 * 60
ACCEPT_STATUSES = ("received", "confirmed", "paid", "success", "completed", "verified", "captured")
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

def style_block(text: str) -> str:
    lines = []
    for line in text.split("\n"):
        if line.startswith("http") or "@" in line:
            lines.append(line)
        else:
            lines.append(style(line))
    return "\n".join(lines)

def u16len(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2

def quote_entities(text: str):
    return [MessageEntity(type=MessageEntity.BLOCKQUOTE, offset=0, length=u16len(text))]

async def reply(message, raw: str, markup=None):
    text = style_block(raw)
    return await message.reply_text(text, entities=quote_entities(text), reply_markup=markup)

async def edit(msg, raw: str):
    text = style_block(raw)
    await msg.edit_text(text, entities=quote_entities(text))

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
    d.setdefault("amount", 10)
    d.setdefault("welcome_text", "Pay below to get access.")
    d.setdefault("links", [])
    d.setdefault("used_utrs", [])
    d.setdefault("payments", [])
    d.setdefault("qr_count", 0)
    return d

def save_data():
    with open(DATA_FILE, "w") as f:
        json.dump(data, f)

data = load_data()
pending_owner = {}   # {uid: "amount" | "text" | "links"}
pending_utr = {}     # {uid: {"chat_id", "ts", "qr_msg_id"}}

def is_owner(uid):
    return data["owner_id"] is not None and uid == data["owner_id"]

def amount_now():
    return data["amount"]

# ================== PAYMENT GATEWAY ==================
def api_headers():
    return {"X-Api-Key": PAY_API_KEY}

def lookup_utr(utr):
    """Read-only: UTR ko claim nahi karta."""
    r = requests.get(f"{GATEWAY_URL}/server", params={"utr": utr},
                     headers=api_headers(), timeout=25)
    try:
        d = r.json()
    except ValueError:
        d = {"raw": r.text[:300]}
    print(f"[LOOKUP utr={utr}] HTTP {r.status_code} {d}", flush=True)
    return r.status_code, d

def claim_utr(utr):
    """Verify endpoint: ek UTR sirf ek baar claim hota hai."""
    r = requests.get(f"{GATEWAY_URL}/verify", params={"utr": utr},
                     headers=api_headers(), timeout=25)
    try:
        d = r.json()
    except ValueError:
        d = {"raw": r.text[:300]}
    print(f"[CLAIM utr={utr}] HTTP {r.status_code} {d}", flush=True)
    return r.status_code, d

def status_of(d: dict) -> str:
    return str(d.get("status", "")).lower()

def amount_of(d: dict) -> float:
    try:
        return float(d.get("amount", d.get("pay_amount", 0)) or 0)
    except (TypeError, ValueError):
        return 0.0

def is_used_response(code: int, d: dict) -> bool:
    text = json.dumps(d, ensure_ascii=False).lower()
    return "used" in text

def make_qr(link) -> io.BytesIO:
    img = qrcode.make(link, box_size=8, border=2)
    bio = io.BytesIO()
    img.save(bio, "PNG")
    bio.seek(0)
    return bio

def upi_link(amount):
    return (f"upi://pay?pa={UPI_ID}&pn={quote(PAYEE_NAME)}"
            f"&am={amount:.2f}&cu=INR&tn={quote('Payment')}")

# ================== USER FLOW ==================
async def start_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if data["owner_id"] is None:
        data["owner_id"] = user.id
        save_data()
    raw = (f"WELCOME {user.first_name}\n"
           f"User Name: @{user.username or 'none'}\n"
           f"User ID: {user.id}\n\n"
           f"{data['welcome_text']}")
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("💳 " + style("Pay"), callback_data="pay")]])
    await reply(update.message, raw, kb)

async def pay_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    chat_id = q.message.chat_id
    amt = amount_now()

    caption = style_block(
        f"Amount: ₹{amt:g}\n\n"
        f"Scan the QR and pay exactly ₹{amt:g}.\n\n"
        f"Send UTR after payment (12 digit number).")
    qr = make_qr(upi_link(amt))
    qr_msg = await ctx.bot.send_photo(chat_id, photo=qr, caption=caption,
                                      caption_entities=quote_entities(caption))

    data["qr_count"] += 1
    save_data()
    pending_utr[uid] = {"chat_id": chat_id, "ts": time.time(), "qr_msg_id": qr_msg.message_id}

async def finish_payment(update: Update, ctx: ContextTypes.DEFAULT_TYPE,
                         uid: int, utr: str, amt: float, info: dict, wait_msg):
    for fn in (
        lambda: ctx.bot.delete_message(info["chat_id"], info["qr_msg_id"]),
        lambda: update.message.delete(),
        lambda: wait_msg.delete(),
    ):
        try:
            await fn()
        except Exception as e:
            print(f"[DELETE ERROR] {e}", flush=True)

    user = update.effective_user
    data["used_utrs"].append(utr)
    data["payments"].append({
        "uid": uid,
        "username": user.username or "",
        "name": user.first_name or "",
        "utr": utr,
        "amount": amt,
        "created": now_str(),
    })
    save_data()
    pending_utr.pop(uid, None)

    links_text = "\n".join(data["links"]) if data["links"] else "Owner has not set any links yet."
    await reply(update.message,
        f"✅ Payment verified!\n"
        f"Amount received: ₹{amt:g}\n"
        f"UTR: {utr}\n\n"
        f"🔗 Your links:\n{links_text}\n\n"
        f"Enjoy! Thanks for trusting us 🙏")

async def utr_flow(update: Update, ctx: ContextTypes.DEFAULT_TYPE, uid: int, utr: str):
    info = pending_utr[uid]
    if time.time() - info["ts"] > UTR_WAIT_SECONDS:
        pending_utr.pop(uid, None)
        await reply(update.message, "Time khatam ho gaya. /start karke dobara Pay dabao.")
        return

    if not re.fullmatch(r"\d{12}", utr):
        await reply(update.message, "Invalid UTR. 12 digit ka UTR bhejo.")
        return

    if utr in data["used_utrs"]:
        await reply(update.message, "Ye UTR pehle hi use ho chuka hai. Sahi UTR bhejo.")
        return

    wait_msg = await reply(update.message, "Payment check ho raha hai, thoda ruko...")

    # Step 1: status dekho (UTR claim nahi hota)
    try:
        code, d = await asyncio.to_thread(lookup_utr, utr)
    except Exception as e:
        print(f"[LOOKUP ERROR utr={utr}] {e}", flush=True)
        await edit(wait_msg, "Gateway se connection nahi ho paya. Thodi der baad UTR dobara bhejo.")
        return

    if code in (401, 403):
        await edit(wait_msg, "Payment gateway ki key galat hai. Owner ko batao.")
        return

    if code == 404 or "utr" not in d:
        await edit(wait_msg, "Ye UTR gateway pe abhi nahi mila. Sahi UTR check karke dobara bhejo.")
        return

    st = status_of(d)
    if st not in ACCEPT_STATUSES:
        await edit(wait_msg,
            f"Payment abhi received nahi hua (status: {st or 'unknown'}).\n"
            f"1-2 minute baad UTR dobara bhejo.")
        return

    # Step 2: amount check (owner ka set amount)
    amt = amount_of(d)
    need = amount_now()
    if amt < need:
        await edit(wait_msg,
            f"Aapne ₹{amt:g} ka payment kiya hai, lekin ₹{need:g} chahiye.\n"
            f"Sahi amount pay karke naya UTR bhejo.")
        return

    # Step 3: claim karo (verify endpoint)
    try:
        ccode, claim = await asyncio.to_thread(claim_utr, utr)
    except Exception as e:
        print(f"[CLAIM ERROR utr={utr}] {e}", flush=True)
        await edit(wait_msg, "Verification me problem aayi. Thodi der baad UTR dobara bhejo.")
        return

    if is_used_response(ccode, claim):
        data["used_utrs"].append(utr)
        save_data()
        await edit(wait_msg, "Ye UTR gateway pe pehle hi use ho chuka hai. Sahi UTR bhejo.")
        return

    if ccode != 200 or "detail" in claim:
        await edit(wait_msg, "Verification fail ho gaya. Owner ko batao ya thodi der baad try karo.")
        return

    await finish_payment(update, ctx, uid, utr, amt, info, wait_msg)

async def text_handler(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    text = (update.message.text or "").strip()

    if uid in pending_owner:
        await owner_text_flow(update, uid, text)
        return

    if uid in pending_utr:
        await utr_flow(update, ctx, uid, text)
        return

    await reply(update.message, "Pehle /start karke Pay button dabao.")

# ================== OWNER REPORTS ==================
def stats_raw():
    paid = data["payments"]
    revenue = sum(float(p["amount"]) for p in paid)
    return (f"📊 Stats\n\n"
            f"Total QR generated: {data['qr_count']}\n"
            f"Successful payments: {len(paid)}\n"
            f"Total revenue: ₹{revenue:g}\n"
            f"Current amount: ₹{amount_now():g}")

def paid_users_raw(limit=30):
    if not data["payments"]:
        return "No successful payments yet."
    lines = []
    for p in reversed(data["payments"][-limit:]):
        uname = f"@{p['username']}" if p["username"] else "no username"
        lines.append(f"{p['created']} | {p['name']} ({uname}) | ID {p['uid']} | ₹{p['amount']:g} | UTR {p['utr']}")
    return "✅ Successful payments (latest first)\n\n" + "\n".join(lines)

def today_raw():
    today = today_prefix()
    todays = [p for p in data["payments"] if p["created"].startswith(today)]
    if not todays:
        return "No successful payments today yet."
    lines = []
    for p in reversed(todays):
        uname = f"@{p['username']}" if p["username"] else "no username"
        lines.append(f"{p['created'][11:]} | {p['name']} ({uname}) | ID {p['uid']} | ₹{p['amount']:g} | UTR {p['utr']}")
    return f"📋 Today's payments ({len(todays)})\n\n" + "\n".join(lines)

# ================== OWNER PANEL ==================
async def owner_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update.effective_user.id):
        await reply(update.message, "Only the owner can access this panel.")
        return
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("📊 " + style("Stats"), callback_data="own_stats")],
        [InlineKeyboardButton("👥 " + style("Paid Users"), callback_data="own_paid")],
        [InlineKeyboardButton("📋 " + style("Today's Payments"), callback_data="own_today")],
        [InlineKeyboardButton("💰 " + style("Set Amount"), callback_data="own_amount")],
        [InlineKeyboardButton("📝 " + style("Set Welcome Text"), callback_data="own_text")],
        [InlineKeyboardButton("🔗 " + style("Set Bot Links"), callback_data="own_links")],
        [InlineKeyboardButton("👀 " + style("Show Settings"), callback_data="own_show")],
    ])
    await reply(update.message, "👑 Owner Panel", kb)

async def owner_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    if not is_owner(uid):
        await reply(q.message, "Only the owner can do this.")
        return

    if q.data == "own_stats":
        await reply(q.message, stats_raw())
    elif q.data == "own_paid":
        await reply(q.message, paid_users_raw()[:3500])
    elif q.data == "own_today":
        await reply(q.message, today_raw()[:3500])
    elif q.data == "own_amount":
        pending_owner[uid] = "amount"
        await reply(q.message, f"Naya amount number me bhejo (abhi ₹{amount_now():g}).\nExample: 15")
    elif q.data == "own_text":
        pending_owner[uid] = "text"
        await reply(q.message, "Welcome ke neeche jo text dikhana hai wo bhejo.")
    elif q.data == "own_links":
        pending_owner[uid] = "links"
        await reply(q.message, "Bot links bhejo, har link nayi line me.\nhttps://t.me/+abc\nhttps://t.me/+xyz")
    elif q.data == "own_show":
        links = "\n".join(data["links"]) or "(none)"
        await reply(q.message,
            f"Amount: ₹{amount_now():g}\n\nWelcome text:\n{data['welcome_text']}\n\nLinks:\n{links}")

async def owner_text_flow(update: Update, uid: int, text: str):
    step = pending_owner.pop(uid)

    if step == "amount":
        try:
            amt = float(text)
            if amt <= 0:
                raise ValueError
        except ValueError:
            await reply(update.message, "Invalid amount. Sirf positive number bhejo.")
            return
        data["amount"] = int(amt) if amt.is_integer() else amt
        save_data()
        await reply(update.message, f"✅ Amount set: ₹{data['amount']:g}\nAb naye QR is amount se banenge.")

    elif step == "text":
        data["welcome_text"] = text
        save_data()
        await reply(update.message, "✅ Welcome text saved.")

    elif step == "links":
        links = [l.strip() for l in text.splitlines() if l.strip()]
        data["links"] = links
        save_data()
        await reply(update.message, f"✅ {len(links)} link(s) saved.")

async def lookup_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update.effective_user.id):
        return
    if not ctx.args:
        await update.message.reply_text("Use: /lookup <UTR>")
        return
    try:
        _, resp = await asyncio.to_thread(lookup_utr, ctx.args[0])
        await update.message.reply_text(
            f"Lookup result:\n{json.dumps(resp, indent=2, ensure_ascii=False)[:3500]}")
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
    if not STOP_SECRET or token != STOP_SECRET:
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
app.add_handler(CommandHandler("lookup", lookup_cmd))
app.add_handler(CallbackQueryHandler(owner_cb, pattern="^own_"))
app.add_handler(CallbackQueryHandler(pay_cb, pattern="^pay$"))
app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_handler))

threading.Thread(target=run_flask, daemon=True).start()
app.run_polling(drop_pending_updates=True)
