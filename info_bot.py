import asyncio
import html
import os
import re
import sqlite3
from datetime import datetime
from aiohttp import web
from telethon import TelegramClient, events, functions, types, Button
from telethon.sessions import StringSession
from telethon.tl.functions.contacts import ImportContactsRequest, DeleteContactsRequest
from telethon.tl.functions.messages import GetCommonChatsRequest
from telethon.tl.types import InputPhoneContact

# ================= ENV CONFIG (Render Dashboard mein set karein) =================
API_ID = int(os.environ.get("API_ID", 12345678))
API_HASH = os.environ.get("API_HASH", "your_api_hash")
BOT_TOKEN = os.environ.get("BOT_TOKEN", "your_bot_token")
STRING_SESSION = os.environ.get("STRING_SESSION", "your_string_session")
ADMIN_IDS = [int(x) for x in os.environ.get("ADMIN_IDS", "").split(",") if x.strip()]
MAX_OLD_DPS = 8
PORT = int(os.environ.get("PORT", 8080))
# =================================================================================

user_client = TelegramClient(StringSession(STRING_SESSION), API_ID, API_HASH)
bot_client = TelegramClient("bot_session", API_ID, API_HASH)
REPORT_CACHE = {}

# Fixed Bottom Reply Keyboard (Screenshot jaisa UI)
MAIN_KEYBOARD = [
    [Button.text("🔍 Search Info", resize=True), Button.text("📊 DB Stats", resize=True)],
    [Button.text("🔄 Sync Groups", resize=True), Button.text("ℹ️ Help & Formats", resize=True)]
]


# ================= KEEP-ALIVE WEB SERVER =================
async def health_check(request):
    return web.Response(text="TG Intelligence Bot is Online & Running!")


async def start_web_server():
    app = web.Application()
    app.router.add_get("/", health_check)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    print(f"🌐 Keep-alive server running on port {PORT}")


# ================= DATABASE SETUP =================
def init_db():
    conn = sqlite3.connect("osint_tracker.db")
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS user_groups (
            user_id INTEGER,
            chat_id INTEGER,
            chat_title TEXT,
            chat_username TEXT,
            last_seen_at TEXT,
            PRIMARY KEY (user_id, chat_id)
        )
    """)
    conn.commit()
    conn.close()


def save_user_group(user_id: int, chat_id: int, title: str, username: str = None):
    conn = sqlite3.connect("osint_tracker.db")
    c = conn.cursor()
    now = datetime.now().strftime("%d %b %Y")
    c.execute("""
        INSERT OR REPLACE INTO user_groups (user_id, chat_id, chat_title, chat_username, last_seen_at)
        VALUES (?, ?, ?, ?, ?)
    """, (user_id, chat_id, title, username or "", now))
    conn.commit()
    conn.close()


def get_tracked_groups(user_id: int):
    conn = sqlite3.connect("osint_tracker.db")
    c = conn.cursor()
    c.execute("SELECT chat_id, chat_title, chat_username, last_seen_at FROM user_groups WHERE user_id = ?", (user_id,))
    rows = c.fetchall()
    conn.close()
    return rows


def get_db_stats():
    conn = sqlite3.connect("osint_tracker.db")
    c = conn.cursor()
    c.execute("SELECT COUNT(DISTINCT user_id), COUNT(DISTINCT chat_id) FROM user_groups")
    u, ch = c.fetchone()
    conn.close()
    return u or 0, ch or 0


# ================= HELPERS =================
def esc(text) -> str:
    return html.escape(str(text)) if text is not None else ""


def estimate_creation_date(user_id: int) -> str:
    ranges = [
        (100000000, "~2013 – 2015"), (300000000, "~2016"), (500000000, "~2017"),
        (750000000, "~2018"), (1000000000, "~2019"), (1400000000, "~2020"),
        (2000000000, "~2021"), (5200000000, "~2022"), (6000000000, "~2023"),
        (6900000000, "~2024"), (7600000000, "~2025"), (9999999999, "~2026"),
    ]
    for limit, label in ranges:
        if user_id <= limit:
            return label
    return "~2026+"


def format_status(status) -> str:
    if isinstance(status, types.UserStatusOnline):
        return "🟢 Online Now"
    elif isinstance(status, types.UserStatusOffline):
        return f"⚪ {status.was_online.strftime('%d %b %Y, %I:%M %p')} UTC"
    elif isinstance(status, types.UserStatusRecently):
        return "🟡 Recently (2–3 days)"
    elif isinstance(status, types.UserStatusLastWeek):
        return "🟠 Within a week"
    elif isinstance(status, types.UserStatusLastMonth):
        return "🔴 Within a month"
    return "⚫ Hidden / Long ago"


def extract_links(text: str) -> str:
    if not text:
        return "None"
    found = re.findall(r"(https?://\S+|t\.me/\S+|@[a-zA-Z0-9_]{4,})", text)
    return ", ".join(dict.fromkeys(found)) if found else "None"


async def lookup_by_phone(phone_number: str):
    clean_phone = re.sub(r"[^\d+]", "", phone_number)
    if not clean_phone.startswith("+"):
        clean_phone = ("+91" + clean_phone) if len(clean_phone) == 10 else ("+" + clean_phone)
    contact = InputPhoneContact(client_id=0, phone=clean_phone, first_name="Lookup", last_name="")
    result = await user_client(ImportContactsRequest([contact]))
    if not result.users:
        return None
    target_user = result.users[0]
    await user_client(DeleteContactsRequest(id=[target_user.id]))
    return target_user


# ================= BACKGROUND LISTENER =================
@user_client.on(events.NewMessage)
async def passive_group_indexer(event):
    if event.is_group and event.sender_id and event.sender_id > 0:
        try:
            chat = await event.get_chat()
            save_user_group(event.sender_id, chat.id, getattr(chat, "title", "Group"), getattr(chat, "username", None))
        except Exception:
            pass


# ================= UI BUILDERS =================
async def build_user_ui(entity):
    try:
        full = await user_client(functions.users.GetFullUserRequest(entity))
        u, f = full.users[0], full.full_user
        bio = f.about or "No bio set"
        common_count = f.common_chats_count
        voice_ok = "🚫 Disabled" if getattr(f, "voice_messages_forbidden", False) else "✅ Allowed"
        fwd_priv = "🔒 Hidden" if getattr(f, "private_forwards_name", None) else "🔓 Open"
    except Exception:
        u, f = entity, None
        bio, common_count, voice_ok, fwd_priv = "Unavailable", 0, "Unknown", "Unknown"

    full_name = esc(f"{u.first_name or ''} {u.last_name or ''}".strip() or "No Name")
    phone = f"+{u.phone}" if getattr(u, "phone", None) else "Hidden"
    dc_id = f"DC-{u.photo.dc_id}" if getattr(u, "photo", None) else "Unknown"
    lang = getattr(u, "lang_code", None) or "Hidden"
    created = estimate_creation_date(u.id)
    status = format_status(getattr(u, "status", None))
    bio_links = esc(extract_links(bio))

    un_list = [f"@{u.username}"] if getattr(u, "username", None) else []
    if getattr(u, "usernames", None):
        for item in u.usernames:
            if item.active and f"@{item.username}" not in un_list:
                un_list.append(f"@{item.username}")
    usernames_str = esc(", ".join(un_list)) if un_list else "None"

    badges = []
    if getattr(u, "verified", False): badges.append("✅ Verified")
    if getattr(u, "premium", False): badges.append("⭐ Premium")
    if getattr(u, "bot", False): badges.append("🤖 Bot")
    if getattr(u, "scam", False): badges.append("⚠️ SCAM")
    if getattr(u, "fake", False): badges.append("⚠️ FAKE")
    badge_str = " • ".join(badges) if badges else "Standard User"

    p_channel = "None"
    if f and getattr(f, "personal_channel_id", None):
        try:
            ch = await user_client.get_entity(f.personal_channel_id)
            p_channel = f"{esc(ch.title)}{f' (@{ch.username})' if getattr(ch, 'username', None) else ''}"
        except Exception:
            p_channel = f"ID: -100{f.personal_channel_id}"

    bday = "Hidden"
    if f and getattr(f, "birthday", None):
        b = f.birthday
        bday = f"{b.day:02d}/{b.month:02d}{f'/{b.year}' if getattr(b, 'year', None) else ''}"

    db_groups = get_tracked_groups(u.id)
    total_groups = max(common_count, len(db_groups))

    ui_text = (
        f"🪪 <b>TELEGRAM INTELLIGENCE CARD</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 <b>IDENTITY</b>\n"
        f"<blockquote>• <b>Name:</b> {full_name}\n"
        f"• <b>User ID:</b> <code>{u.id}</code>\n"
        f"• <b>Username:</b> {usernames_str}\n"
        f"• <b>Phone:</b> <code>{phone}</code>\n"
        f"• <b>Badges:</b> {badge_str}</blockquote>\n\n"
        f"📊 <b>ACTIVITY &amp; ACCOUNT</b>\n"
        f"<blockquote>• <b>Status:</b> {status}\n"
        f"• <b>Created:</b> {created}\n"
        f"• <b>Birthday:</b> {bday}\n"
        f"• <b>Server:</b> {dc_id}  |  <b>Lang:</b> {esc(lang)}\n"
        f"• <b>Privacy:</b> Voice {voice_ok} • Fwd {fwd_priv}</blockquote>\n\n"
        f"🔗 <b>LINKS &amp; NETWORK</b>\n"
        f"<blockquote>• <b>Personal Channel:</b> {p_channel}\n"
        f"• <b>Groups Detected:</b> {total_groups}\n"
        f"• <b>Bio Links:</b> {bio_links}</blockquote>\n\n"
        f"📝 <b>BIO</b>\n"
        f"<blockquote>{esc(bio)}</blockquote>"
    )

    buttons = [
        [Button.inline("🖼 All DPs", data=f"dps_{u.id}"), Button.inline(f"👥 Groups ({total_groups})", data=f"grps_{u.id}")],
        [Button.inline("📄 Export .TXT", data=f"txt_{u.id}"), Button.url("↗️ Open Profile", f"tg://user?id={u.id}")]
    ]
    REPORT_CACHE[u.id] = {"text": re.sub(r"<[^>]+>", "", ui_text)}
    return ui_text, buttons, u


async def build_chat_ui(entity):
    try:
        full = await user_client(functions.channels.GetFullChannelRequest(entity))
        c, f = full.chats[0], full.full_chat
        about = f.about or "No description"
        members = getattr(f, "participants_count", "Hidden")
        online = getattr(f, "online_count", "N/A")
        admins = getattr(f, "admins_count", "Hidden")
        linked_id = getattr(f, "linked_chat_id", None)
    except Exception:
        c, about, members, online, admins, linked_id = entity, "Unavailable", "Unknown", "N/A", "Unknown", None

    c_type = "📢 Broadcast Channel" if getattr(c, "broadcast", False) else "👥 Supergroup / Group"
    username = f"@{c.username}" if getattr(c, "username", None) else "Private"
    dc_id = f"DC-{c.photo.dc_id}" if getattr(c, "photo", None) else "Unknown"
    created = c.date.strftime("%d %b %Y") if getattr(c, "date", None) else "Unknown"

    ui_text = (
        f"🏛 <b>CHANNEL / GROUP REPORT</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f"📌 <b>OVERVIEW</b>\n"
        f"<blockquote>• <b>Title:</b> {esc(c.title)}\n"
        f"• <b>Chat ID:</b> <code>-100{c.id}</code>\n"
        f"• <b>Type:</b> {c_type}\n"
        f"• <b>Username:</b> {esc(username)}</blockquote>\n\n"
        f"📈 <b>STATISTICS</b>\n"
        f"<blockquote>• <b>Members:</b> {members}  |  <b>Online:</b> {online}\n"
        f"• <b>Admins:</b> {admins}  |  <b>Server:</b> {dc_id}\n"
        f"• <b>Created:</b> {created}\n"
        f"• <b>Linked Chat:</b> <code>{linked_id or 'None'}</code></blockquote>\n\n"
        f"📝 <b>DESCRIPTION</b>\n"
        f"<blockquote>{esc(about)}</blockquote>"
    )
    buttons = [[Button.inline("🖼 Chat DPs", data=f"dps_{c.id}"), Button.inline("📄 Export .TXT", data=f"txt_{c.id}")]]
    REPORT_CACHE[c.id] = {"text": re.sub(r"<[^>]+>", "", ui_text)}
    return ui_text, buttons, c


# ================= SYNC HELPER =================
async def run_group_sync(event):
    msg = await event.reply("🔄 <b>Scanning &amp; indexing joined groups...</b>\n<i>Please wait 10–30 seconds.</i>", parse_mode="html")
    g_cnt, m_cnt = 0, 0
    async for dialog in user_client.iter_dialogs():
        if dialog.is_group:
            g_cnt += 1
            chat = dialog.entity
            try:
                async for m in user_client.iter_participants(chat, limit=500):
                    if not m.bot:
                        save_user_group(m.id, chat.id, dialog.name, getattr(chat, "username", None))
                        m_cnt += 1
            except Exception:
                continue
    await msg.edit(
        f"✅ <b>Group Sync Complete!</b>\n"
        f"<blockquote>• <b>Groups Scanned:</b> <code>{g_cnt}</code>\n"
        f"• <b>Member Records:</b> <code>{m_cnt}</code></blockquote>",
        parse_mode="html"
    )


# ================= BOT HANDLERS =================
@bot_client.on(events.NewMessage(pattern="/start"))
async def start_cmd(event):
    if ADMIN_IDS and event.sender_id not in ADMIN_IDS:
        await event.reply("⛔ <b>Access Denied</b>", parse_mode="html")
        return
    u_cnt, c_cnt = get_db_stats()
    welcome = (
        f"⚡ <b>TG INTELLIGENCE &amp; OSINT BOT</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f"Neeche diye gaye buttons use karein ya seedha koi bhi target bhejein:\n\n"
        f"<blockquote>🔹 <b>Username:</b> <code>@username</code>\n"
        f"🔹 <b>Phone:</b> <code>+919876543210</code>\n"
        f"🔹 <b>Numeric ID:</b> <code>123456789</code>\n"
        f"🔹 <b>Forward:</b> Forward any message</blockquote>\n\n"
        f"🗄 <b>Indexed DB:</b> <code>{u_cnt}</code> Users • <code>{c_cnt}</code> Groups"
    )
    await event.reply(welcome, buttons=MAIN_KEYBOARD, parse_mode="html")


@bot_client.on(events.NewMessage(pattern="/syncgroups"))
async def sync_groups_cmd(event):
    if ADMIN_IDS and event.sender_id not in ADMIN_IDS:
        return
    await run_group_sync(event)


@bot_client.on(events.NewMessage)
async def main_lookup(event):
    if ADMIN_IDS and event.sender_id not in ADMIN_IDS:
        return

    text = (event.raw_text or "").strip()
    if text.startswith("/"):
        return

    # Handle Fixed Bottom Reply Keyboard Buttons
    if text == "🔍 Search Info":
        await event.reply(
            "🔎 <b>Send Target Input:</b>\n"
            "<blockquote>• <code>@username</code> ya <code>t.me/username</code>\n"
            "• Phone number (<code>+919876543210</code>)\n"
            "• User ID / Chat ID\n"
            "• Ya kisi ka message yahan forward karein</blockquote>",
            parse_mode="html"
        )
        return

    if text == "📊 DB Stats":
        u_cnt, c_cnt = get_db_stats()
        await event.reply(
            f"📊 <b>INDEXED DATABASE STATS</b>\n"
            f"<blockquote>• <b>Tracked Users:</b> <code>{u_cnt}</code>\n"
            f"• <b>Scanned Groups:</b> <code>{c_cnt}</code></blockquote>",
            parse_mode="html"
        )
        return

    if text == "🔄 Sync Groups":
        await run_group_sync(event)
        return

    if text == "ℹ️ Help & Formats":
        await event.reply(
            "ℹ️ <b>SUPPORTED LOOKUP FORMATS</b>\n"
            f"<blockquote>1️⃣ <b>Username:</b> <code>@durov</code>\n"
            f"2️⃣ <b>Phone:</b> <code>+919876543210</code> ya <code>9876543210</code>\n"
            f"3️⃣ <b>User ID:</b> <code>8192998136</code>\n"
            f"4️⃣ <b>Channel/Group:</b> <code>@telegram</code> ya <code>t.me/telegram</code>\n"
            f"5️⃣ <b>Forward:</b> Forward any user's message</blockquote>",
            parse_mode="html"
        )
        return

    # Normal Lookup Flow
    status_msg = await event.reply("🔎 <b>Scanning Telegram network...</b>", parse_mode="html")
    dp_path = None
    try:
        if event.fwd_from:
            if not event.fwd_from.from_id:
                await status_msg.edit("🔒 <b>Forward Privacy Active</b> — ID hidden by user.", parse_mode="html")
                return
            entity = await user_client.get_entity(event.fwd_from.from_id)
        else:
            query = text
            if "t.me/" in query and "t.me/+" not in query and "joinchat" not in query:
                query = "@" + query.split("t.me/")[-1].split("/")[0].split("?")[0]
            if re.fullmatch(r"\+?\d{10,14}", query.replace(" ", "")):
                if query.startswith("+") or len(query) == 10:
                    entity = await lookup_by_phone(query)
                    if not entity:
                        await status_msg.edit("❌ <b>Not Found</b> — Account doesn't exist or phone privacy is locked.", parse_mode="html")
                        return
                else:
                    entity = await user_client.get_entity(int(query))
            elif query.lstrip("-").isdigit():
                entity = await user_client.get_entity(int(query))
            else:
                if not query.startswith("@") and "t.me/" not in query:
                    query = "@" + query
                entity = await user_client.get_entity(query)

        if isinstance(entity, types.User):
            ui_text, buttons, target_obj = await build_user_ui(entity)
        else:
            ui_text, buttons, target_obj = await build_chat_ui(entity)

        dp_path = await user_client.download_profile_photo(target_obj)
        if dp_path:
            if len(ui_text) <= 1020:
                await bot_client.send_file(event.chat_id, dp_path, caption=ui_text, buttons=buttons, parse_mode="html")
            else:
                await bot_client.send_file(event.chat_id, dp_path)
                await bot_client.send_message(event.chat_id, ui_text, buttons=buttons, parse_mode="html", link_preview=False)
            await status_msg.delete()
        else:
            await status_msg.edit(ui_text, buttons=buttons, parse_mode="html", link_preview=False)
    except ValueError:
        await status_msg.edit("❌ <b>Target Not Found</b> — Check username or number.", parse_mode="html")
    except Exception as e:
        await status_msg.edit(f"⚠️ <b>Error:</b> <code>{esc(e)}</code>", parse_mode="html")
    finally:
        if dp_path and os.path.exists(dp_path):
            os.remove(dp_path)


@bot_client.on(events.CallbackQuery)
async def callback_handler(event):
    if ADMIN_IDS and event.sender_id not in ADMIN_IDS:
        return
    data = event.data.decode("utf-8")

    if data.startswith("dps_"):
        tid = int(data.split("_")[1])
        await event.answer("🖼 Fetching all DPs...")
        files = []
        try:
            ent = await user_client.get_entity(tid)
            photos = await user_client.get_profile_photos(ent, limit=MAX_OLD_DPS)
            if not photos:
                await event.respond("❌ No public DPs found.")
                return
            for i, p in enumerate(photos):
                path = await user_client.download_media(p, file=f"dp_{tid}_{i}")
                if path: files.append(path)
            await bot_client.send_file(event.chat_id, files, caption=f"🖼 <b>All DPs ({len(files)})</b>", parse_mode="html")
        finally:
            for f in files:
                if os.path.exists(f): os.remove(f)

    elif data.startswith("grps_"):
        tid = int(data.split("_")[1])
        await event.answer("👥 Checking groups...")
        gmap = {}
        try:
            ent = await user_client.get_entity(tid)
            common = await user_client(GetCommonChatsRequest(user_id=ent, max_id=0, limit=100))
            for ch in common.chats:
                gmap[ch.id] = (getattr(ch, "title", "Group"), getattr(ch, "username", None), "Live Common")
        except Exception:
            pass
        for cid, title, uname, seen in get_tracked_groups(tid):
            if cid not in gmap:
                gmap[cid] = (title, uname or None, f"Indexed {seen}")
        if not gmap:
            await event.respond("👥 No common/indexed groups found. Tap <b>🔄 Sync Groups</b> first.", parse_mode="html")
            return
        lines = [f"👥 <b>DETECTED GROUPS ({len(gmap)})</b>\n━━━━━━━━━━━━━━━━━━━━━"]
        for i, (cid, (title, uname, src)) in enumerate(gmap.items(), 1):
            u_tag = f" (@{uname})" if uname else " [Private]"
            lines.append(f"{i}. <b>{esc(title)}</b>{esc(u_tag)}\n    └ <code>-100{cid}</code> • <i>{src}</i>")
        await event.respond("\n".join(lines)[:4090], parse_mode="html")

    elif data.startswith("txt_"):
        tid = int(data.split("_")[1])
        cached = REPORT_CACHE.get(tid)
        if not cached:
            await event.answer("⚠️ Search again first.", alert=True)
            return
        await event.answer("📄 Sending .TXT...")
        fname = f"TG_Report_{tid}.txt"
        with open(fname, "w", encoding="utf-8") as f:
            f.write(cached["text"])
        await bot_client.send_file(event.chat_id, fname, caption=f"📄 <b>Report</b> • <code>{tid}</code>", parse_mode="html")
        if os.path.exists(fname): os.remove(fname)


async def main():
    init_db()
    await start_web_server()
    await user_client.start()
    await bot_client.start(bot_token=BOT_TOKEN)
    print("✅ TG Intelligence Bot is LIVE!")
    await bot_client.run_until_disconnected()


if __name__ == "__main__":
    asyncio.run(main())
