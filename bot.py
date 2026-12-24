import asyncio, json, logging, os, re, sqlite3, time, random
from contextlib import contextmanager
from collections import defaultdict, deque

import httpx
from google import genai
from google.genai import types
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ChatMemberStatus, ChatType
from telegram.error import RetryAfter, TelegramError
from telegram.ext import (
    ApplicationBuilder, CallbackQueryHandler, CommandHandler,
    ChatMemberHandler, ContextTypes, MessageHandler,
    PollAnswerHandler, filters
)

logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
log = logging.getLogger("moysipit")

BOT_TOKEN = (os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("BOT_TOKEN") or "").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
ENABLE_SEARCH_GROUNDING = os.getenv("ENABLE_SEARCH_GROUNDING", "true").lower() == "true"
GROQ_API_KEY = (os.getenv("GROQ_API_KEY") or os.getenv("GROQ_API_TOKEN") or "").strip()
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b").strip()
GROQ_BASE_URL = os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1").strip().rstrip("/")
FALLBACK_API_KEY = (os.getenv("FALLBACK_API_KEY") or os.getenv("THIRD_AI_API_KEY") or "").strip()
FALLBACK_MODEL = os.getenv("FALLBACK_MODEL", "").strip()
FALLBACK_BASE_URL = os.getenv("FALLBACK_BASE_URL", "").strip().rstrip("/")
RENDER_URL = os.getenv("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
PORT = int(os.getenv("PORT", "10000"))
WEBHOOK_PATH = os.getenv("WEBHOOK_PATH", "telegram-webhook").strip("/")
ADMIN_ID_RAW = os.getenv("ADMIN_ID", "").strip()
ADMIN_ID = int(ADMIN_ID_RAW) if ADMIN_ID_RAW.isdigit() else None
REQUIRED_CHANNELS = [x.strip() for x in os.getenv("REQUIRED_CHANNELS", os.getenv("REQUIRED_CHANNEL", "")).split(",") if x.strip()]
REQUIRED_GROUP = os.getenv("REQUIRED_GROUP", "").strip()
REQUIRE_GROUP_MEMBERSHIP = os.getenv("REQUIRE_GROUP_MEMBERSHIP", "false").lower() == "true"
DB_PATH = os.getenv("DB_PATH", "moysipit.sqlite3")
SOURCES_PATH = os.getenv("SOURCES_PATH", "verified_sources.json")
QUIZ_HOUR = int(os.getenv("QUIZ_HOUR", "10"))
QUIZ_MINUTE = int(os.getenv("QUIZ_MINUTE", "0"))
ENABLE_DAILY_QUIZ = os.getenv("ENABLE_DAILY_QUIZ", "false").lower() == "true"
MAX_HISTORY = 12

client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None
active_ai_sessions = set()
chat_history = defaultdict(lambda: deque(maxlen=MAX_HISTORY))
recent_messages = defaultdict(lambda: deque(maxlen=8))

SYSTEM_INSTRUCTION = (
    "سەن «مويسىپىت بۆرە» ناملىق ئېھتىياتچان، ئېنىق ۋە ئەدەپلىك ياردەمچى. "
    "قايسى تىلدا سورالسا شۇ تىلدا جاۋاب بەر. ئۇيغۇرچە ئەرەب يېزىقىدا راۋان ۋە ئۆلچەملىك ياز. "
    "چاقچاق ياكى مەسخىرە قىلما. "
    "ئەگەر سەندىن ئۇيغۇرلار ياكى تارىخ/جۇغراپىيە ھەققىدە سورالسا، ئېنىق مەلۇماتقا تايان؛ "
    "«شىنجاڭ» ئورنىغا ئۇيغۇر تېكىستىدە «شەرقىي تۈركىستان» ياكى «ئۇيغۇرىستان» نى مۇۋاپىق ئورۇندا ئىشلەت. "
    "ئەڭ مۇھىم قائىدە: كىتاب، ئاپتور، نەشر يىلى، بەت نومۇرى، ئايەت نومۇرى ياكى ھەدىس راۋىيسىنى قەتئىي ئويدۇرما. "
    "ئەگەر مەنبە دەلىللەنمىگەن بولسا، پەرەز قىلماي «بۇ مەلۇمات دەلىللەنمىدى» دەپ قىسقا جاۋاب بەر. "
    "ھېچقانداق سۆز ياكى ئىبارىنى تەكرارلاپ ئۇزارتما."
)

# ---------------- Verified Sources (RAG) ----------------
def load_verified_sources():
    if not os.path.exists(SOURCES_PATH):
        return []
    try:
        with open(SOURCES_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception as e:
        log.warning("Failed to load %s: %s", SOURCES_PATH, e)
        return []

def find_matching_sources(query, limit=3):
    items = load_verified_sources()
    if not items:
        return []
    tokens = [t.lower() for t in re.findall(r"[\w\u0600-\u06FF]{3,}", query)]
    if not tokens:
        return []
    scored = []
    for item in items:
        blob = json.dumps(item, ensure_ascii=False).lower()
        score = sum(1 for t in tokens if t in blob)
        if score:
            scored.append((score, item))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [x[1] for x in scored[:limit]]

def is_religious_citation_query(text):
    return bool(re.search(r"ئايەت|ھەدىس|سۈرە|بۇخارى|مۇسلىم|قۇرئان|تەپسىر|ayet|hadis|sure|kuran|buhari|muslim", text, re.I))

def collapse_loops(text):
    if not text:
        return ""
    # Collapse repeated long phrases or runs of identical words.
    text = re.sub(r"(\b[\w\u0600-\u06FF\-]{3,}\b)(?:\s+\1){3,}", r"\1", text)
    lines = text.splitlines()
    cleaned = []
    prev = None
    repeat_count = 0
    for line in lines:
        norm = line.strip()
        if norm and norm == prev:
            repeat_count += 1
            if repeat_count >= 2:
                continue
        else:
            repeat_count = 0
            prev = norm
        cleaned.append(line)
    out = "\n".join(cleaned).strip()
    return out[:3900]

# ---------------- Database ----------------
@contextmanager
def db():
    conn = sqlite3.connect(DB_PATH, timeout=20)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def init_db():
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS groups(chat_id INTEGER PRIMARY KEY, title TEXT, rules TEXT DEFAULT '', anti_spam INTEGER DEFAULT 1, block_links INTEGER DEFAULT 0, quiz_enabled INTEGER DEFAULT 1);
        CREATE TABLE IF NOT EXISTS scores(chat_id INTEGER, user_id INTEGER, name TEXT, points INTEGER DEFAULT 0, correct INTEGER DEFAULT 0, PRIMARY KEY(chat_id,user_id));
        CREATE TABLE IF NOT EXISTS warnings(chat_id INTEGER, user_id INTEGER, count INTEGER DEFAULT 0, PRIMARY KEY(chat_id,user_id));
        CREATE TABLE IF NOT EXISTS activity(chat_id INTEGER, user_id INTEGER, name TEXT, messages INTEGER DEFAULT 0, PRIMARY KEY(chat_id,user_id));
        CREATE TABLE IF NOT EXISTS poll_scores(poll_id TEXT, user_id INTEGER, PRIMARY KEY(poll_id,user_id));
        CREATE TABLE IF NOT EXISTS history(chat_id INTEGER, user_id INTEGER, role TEXT, content TEXT, created REAL);
        CREATE TABLE IF NOT EXISTS suggestions(id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER, user_id INTEGER, name TEXT, body TEXT, created REAL);
        CREATE TABLE IF NOT EXISTS settings(chat_id INTEGER, key TEXT, value TEXT, PRIMARY KEY(chat_id,key));
        """)

def remember_group(chat):
    if chat and chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        with db() as c:
            c.execute("INSERT OR IGNORE INTO groups(chat_id,title) VALUES(?,?)", (chat.id, chat.title or "گۇرۇپپا"))
            c.execute("UPDATE groups SET title=? WHERE chat_id=?", (chat.title or "گۇرۇپپا", chat.id))

def is_admin_user(user_id):
    return ADMIN_ID is not None and user_id == ADMIN_ID

async def is_group_admin(update, context):
    if is_admin_user(update.effective_user.id):
        return True
    try:
        m = await context.bot.get_chat_member(update.effective_chat.id, update.effective_user.id)
        return m.status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER)
    except Exception:
        return False

async def require_admin(update, context):
    if await is_group_admin(update, context):
        return True
    await update.effective_message.reply_text("بۇ بۇيرۇق پەقەت گۇرۇپپا باشقۇرغۇچىلىرىغا خاس.")
    return False

# ---------------- Broadcast ----------------
async def broadcast_cmd(update, context):
    msg = update.effective_message
    if not is_admin_user(update.effective_user.id):
        return await msg.reply_text("بۇ بۇيرۇق پەقەت بوت ئىگىسىگە خاس.")
    if update.effective_chat.type != ChatType.PRIVATE:
        return await msg.reply_text("بۇ بۇيرۇقنى بوت بىلەن شەخسىي پاراڭدا ئىشلىتىڭ.")
    if not msg.reply_to_message:
        return await msg.reply_text("ئالدى بىلەن بوتقا يوللىماقچى بولغان ئۇچۇرنى ئەۋەتىڭ؛ ئاندىن شۇ ئۇچۇرغا Reply قىلىپ /broadcast يېزىڭ.")
    with db() as c:
        count = c.execute("SELECT COUNT(*) FROM groups").fetchone()[0]
    context.user_data["pending_broadcast"] = (msg.reply_to_message.chat_id, msg.reply_to_message.message_id)
    await msg.reply_text(f"📢 يوللاش تەييار!\nنىشان گۇرۇپپا سانى: {count}\n\nجەزملەشتۈرۈش: /broadcast_confirm\nبىكار قىلىش: /broadcast_cancel")

async def broadcast_cancel(update, context):
    if not is_admin_user(update.effective_user.id) or update.effective_chat.type != ChatType.PRIVATE:
        return
    context.user_data.pop("pending_broadcast", None)
    await update.effective_message.reply_text("يوللاش بىكار قىلىندى.")

async def broadcast_confirm(update, context):
    if not is_admin_user(update.effective_user.id) or update.effective_chat.type != ChatType.PRIVATE:
        return
    pending = context.user_data.pop("pending_broadcast", None)
    if not pending:
        return await update.effective_message.reply_text("ئالدى بىلەن /broadcast ئىشلىتىپ ئۇچۇر تاللاڭ.")
    source_chat, source_message = pending
    with db() as c:
        ids = [r[0] for r in c.execute("SELECT chat_id FROM groups").fetchall()]
    ok = failed = 0
    await update.effective_message.reply_text(f"📤 يوللاش باشلاندى. نىشان: {len(ids)} گۇرۇپپا.")
    for cid in ids:
        try:
            await context.bot.copy_message(chat_id=cid, from_chat_id=source_chat, message_id=source_message)
            ok += 1
        except RetryAfter as e:
            await asyncio.sleep(float(e.retry_after) + 1)
            try:
                await context.bot.copy_message(chat_id=cid, from_chat_id=source_chat, message_id=source_message)
                ok += 1
            except TelegramError:
                failed += 1
                with db() as c:
                    c.execute("DELETE FROM groups WHERE chat_id=?", (cid,))
        except TelegramError as e:
            failed += 1
            log.warning("Broadcast failed for %s: %s", cid, e)
            if getattr(e, "message", "") and any(x in e.message.lower() for x in ("chat not found", "bot was kicked", "not enough rights")):
                with db() as c:
                    c.execute("DELETE FROM groups WHERE chat_id=?", (cid,))
        await asyncio.sleep(0.08)
    await update.effective_message.reply_text(f"✅ يوللاش تاماملاندى!\n\n📨 مۇۋەپپەقىيەتلىك: {ok}\n❌ مەغلۇپ بولغان: {failed}\n📊 جەمئىي: {len(ids)}")

async def track_bot_group(update, context):
    member = update.my_chat_member
    if not member:
        return
    chat = member.chat
    if chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        return
    status = member.new_chat_member.status
    if status in (ChatMemberStatus.MEMBER, ChatMemberStatus.ADMINISTRATOR):
        remember_group(chat)
        log.info("Group registered: %s", chat.id)
    elif status in (ChatMemberStatus.LEFT, ChatMemberStatus.BANNED):
        with db() as c:
            c.execute("DELETE FROM groups WHERE chat_id=?", (chat.id,))
        log.info("Group removed: %s", chat.id)

# ---------------- AI history and providers ----------------
def add_history(key, role, text):
    if not text:
        return
    clean = collapse_loops(text)
    chat_history[key].append((role, clean))
    with db() as c:
        c.execute("INSERT INTO history VALUES(?,?,?,?,?)", (key[0], key[1], role, clean, time.time()))
        c.execute("DELETE FROM history WHERE rowid IN (SELECT rowid FROM history WHERE chat_id=? AND user_id=? ORDER BY created DESC LIMIT -1 OFFSET 24)", key)

def load_history(key):
    if chat_history[key]:
        return list(chat_history[key])
    with db() as c:
        rows = c.execute("SELECT role,content FROM history WHERE chat_id=? AND user_id=? ORDER BY created DESC LIMIT 12", key).fetchall()
    for role, content in reversed(rows):
        chat_history[key].append((role, content))
    return list(chat_history[key])

def build_gemini_config(use_grounding=True):
    kwargs = {
        "system_instruction": SYSTEM_INSTRUCTION,
        "temperature": 0.15,
        "max_output_tokens": 1200,
    }
    if use_grounding and ENABLE_SEARCH_GROUNDING:
        try:
            kwargs["tools"] = [types.Tool(google_search=types.GoogleSearch())]
        except Exception:
            kwargs["tools"] = [{"google_search": {}}]
    return types.GenerateContentConfig(**kwargs)

async def call_compatible(base_url, api_key, model, key, text):
    msgs = [{"role": "system", "content": SYSTEM_INSTRUCTION}]
    msgs += [{"role": r, "content": t} for r, t in load_history(key)]
    msgs.append({"role": "user", "content": text})
    async with httpx.AsyncClient(timeout=35) as h:
        r = await h.post(
            base_url + "/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json={"model": model, "messages": msgs, "temperature": 0.2, "max_tokens": 1200},
        )
        r.raise_for_status()
        data = r.json()
    return collapse_loops(((data.get("choices") or [{}])[0].get("message") or {}).get("content", "").strip())

async def generate_reply(key, text):
    matched = find_matching_sources(text)
    if is_religious_citation_query(text) and not matched:
        return "بۇ ئايەت ياكى ھەدىس دەلىللەنگەن مەنبەلەر ئامبىرىمدا (verified_sources.json) تېپىلمىدى؛ مەنبە ئويدۇرماي بۇ قىسىمنى دەلىللەيلمەيمەن."

    prompt_text = text
    if matched:
        context_json = json.dumps(matched, ensure_ascii=False, indent=2)
        prompt_text = f"تۆۋەندىكى دەلىللەنگەن مەنبەلەرگە تايىنىپ جاۋاب بەر:\n{context_json}\n\nسوئال: {text}"

    errors = []
    if client:
        for use_grounding in (True, False):
            try:
                contents = []
                for role, t in load_history(key):
                    contents.append(types.Content(role="model" if role == "assistant" else "user", parts=[types.Part.from_text(text=t)]))
                contents.append(types.Content(role="user", parts=[types.Part.from_text(text=prompt_text)]))
                cfg = build_gemini_config(use_grounding=use_grounding)
                response = await asyncio.to_thread(client.models.generate_content, model=GEMINI_MODEL, contents=contents, config=cfg)
                if response.text:
                    return collapse_loops(response.text.strip())
            except Exception as e:
                errors.append(e)
                log.warning("Gemini error (grounding=%s): %r", use_grounding, e)
                if not use_grounding:
                    break

    for base, api, model in ((GROQ_BASE_URL, GROQ_API_KEY, GROQ_MODEL), (FALLBACK_BASE_URL, FALLBACK_API_KEY, FALLBACK_MODEL)):
        if base and api and model:
            try:
                answer = await call_compatible(base, api, model, key, prompt_text)
                if answer:
                    return answer
            except Exception as e:
                errors.append(e)
                log.warning("Fallback error: %r", e)
    if errors:
        raise errors[-1]
    return "AI API ئاچقۇچى تەڭشەلمىگەن."

async def multimodal_reply(update, context, prompt, media_kind):
    if not client:
        return await update.effective_message.reply_text("رەسىم، ھۆججەت ۋە ئاۋاز تەھلىلى ئۈچۈن GEMINI_API_KEY لازىم.")
    msg = update.effective_message
    try:
        if media_kind == "photo":
            tgfile = await msg.photo[-1].get_file()
            mime = "image/jpeg"
        elif media_kind == "document":
            tgfile = await msg.document.get_file()
            mime = msg.document.mime_type or "application/pdf"
        else:
            tgfile = await msg.voice.get_file()
            mime = msg.voice.mime_type or "audio/ogg"
        data = bytes(await tgfile.download_as_bytearray())
        part = types.Part.from_bytes(data=data, mime_type=mime)
        cfg = build_gemini_config(use_grounding=False)
        res = await asyncio.to_thread(
            client.models.generate_content,
            model=GEMINI_MODEL,
            contents=[part, prompt or "بۇ مەزمۇننى ئۇيغۇرچە تەھلىل قىلىپ چۈشەندۈر."],
            config=cfg,
        )
        await msg.reply_text(collapse_loops(res.text or "مەزمۇننى چۈشىنىش مۇمكىن بولمىدى.")[:4000])
    except Exception:
        log.exception("multimodal error")
        await msg.reply_text("بۇ ھۆججەتنى تەھلىل قىلىشتا خاتالىق كۆرۈلدى.")

# ---------------- Start, membership, buttons ----------------
def menu():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("گۇرۇپپىدا سۆھبەت", callback_data="ai_start"), InlineKeyboardButton("شەخسىي سۆھبەت", callback_data="ai_private")],
        [InlineKeyboardButton("سۆھبەتنى ئاخىرلاشتۇرۇش", callback_data="ai_stop")]
    ])

def joined_status(s):
    return s in (ChatMemberStatus.MEMBER, ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER)

async def is_member(context, user_id):
    refs = REQUIRED_CHANNELS + ([REQUIRED_GROUP] if REQUIRE_GROUP_MEMBERSHIP and REQUIRED_GROUP else [])
    for ref in refs:
        if ref:
            try:
                m = await context.bot.get_chat_member(ref, user_id)
                if not joined_status(m.status):
                    return False
            except Exception:
                return False
    return True

async def start_cmd(update, context):
    if not update.message:
        return
    if not await is_member(context, update.effective_user.id):
        return await update.message.reply_text("بوتنى ئىشلىتىش ئۈچۈن ئالدى بىلەن بەلگىلەنگەن بارلىق قاناللارغا ئەزا بولۇڭ.")
    if update.effective_chat.type == ChatType.PRIVATE:
        active_ai_sessions.add((update.effective_chat.id, update.effective_user.id))
    await update.message.reply_text("ئەسسالامۇ ئەلەيكۇم! مەن مويسىپىت بۆرە. قانداق ياردەم قىلاي؟", reply_markup=menu())

async def buttons(update, context):
    q = update.callback_query
    await q.answer()
    key = (q.message.chat.id, q.from_user.id)
    if q.data in ("ai_start", "ai_private"):
        active_ai_sessions.add(key)
        await q.message.reply_text("سۆھبەت باشلاندى. سوئالىڭىزنى يېزىڭ.", reply_markup=menu())
    elif q.data == "ai_stop":
        active_ai_sessions.discard(key)
        chat_history.pop(key, None)
        await q.message.reply_text("سۆھبەت ئاخىرلاشتى.")

# ---------------- Quiz and scoring ----------------
QUIZ_BANK = [
    ("ئۇيغۇر يېزىقىدا قايسى يېزىق ئوڭدىن سولغا يېزىلىدۇ؟", ["ئەرەب يېزىقى", "لاتىن يېزىقى", "كىرىل يېزىقى", "ھەممىسى"], 0, "ئۇيغۇر ئەرەب يېزىقى ئوڭدىن سولغا يېزىلىدۇ."),
    ("يەر شارىنىڭ تەبىئىي ھەمراھى قايسى؟", ["مارس", "ئاي", "قۇياش", "ۋېنېرا"], 1, "ئاي يەر شارىنىڭ تەبىئىي ھەمراھى."),
    ("سۇنىڭ خىمىيەلىك فورمۇلاسى قايسى؟", ["CO2", "O2", "H2O", "NaCl"], 2, "سۇنىڭ فورمۇلاسى H₂O."),
    ("تۈركىيەنىڭ پايتەختى قايسى شەھەر؟", ["ئىستانبۇل", "ئەنقەرە", "ئىزمىر", "بۇرسا"], 1, "تۈركىيەنىڭ پايتەختى ئەنقەرە."),
    ("قۇياش سىستېمىسىدىكى ئەڭ چوڭ سەيياره قايسى؟", ["يۇپىتېر", "يەر", "مارس", "ساتۇرن"], 0, "يۇپىتېر قۇياش سىستېمىسىدىكى ئەڭ چوڭ سەيياره."),
    ("ئادەم بەدىنىدىكى قاننى پومپىلايدىغان ئەزا قايسى؟", ["ئۆپكە", "جىگەر", "يۈرەك", "بۆرەك"], 2, "يۈرەك قاننى پومپىلايدۇ."),
    ("بىر يىلدا ئادەتتە قانچە كۈن بار؟", ["360", "365", "366", "364"], 1, "ئادەتتىكى يىل 365 كۈن."),
    ("نۇرنىڭ بوشلۇقتىكى تېزلىكى تەخمىنەن قانچە؟", ["300 مىڭ km/s", "30 km/s", "3 مىڭ km/s", "150 km/s"], 0, "نۇرنىڭ تېزلىكى تەخمىنەن سېكۇنتىغا 300 مىڭ كىلومېتىر.")
]

async def send_quiz(chat_id, context):
    with db() as c:
        row = c.execute("SELECT quiz_enabled FROM groups WHERE chat_id=?", (chat_id,)).fetchone()
    if row and row[0]:
        q, opts, correct, explain = random.choice(QUIZ_BANK)
        try:
            msg = await context.bot.send_poll(chat_id, q, opts, type="quiz", correct_option_id=correct, is_anonymous=False, explanation=explain)
            context.bot_data.setdefault("quiz_map", {})[msg.poll.id] = (chat_id, correct)
        except Exception:
            log.exception("quiz send failed")

async def daily_quiz(context):
    with db() as c:
        ids = [r[0] for r in c.execute("SELECT chat_id FROM groups WHERE quiz_enabled=1")]
    for cid in ids:
        await send_quiz(cid, context)
        await asyncio.sleep(0.15)

async def poll_answer(update, context):
    ans = update.poll_answer
    meta = context.bot_data.setdefault("quiz_map", {}).get(ans.poll_id)
    if not meta or not ans.option_ids:
        return
    cid, correct = meta
    if ans.option_ids[0] == correct:
        uid, name = ans.user.id, ans.user.full_name
        with db() as c:
            cur = c.execute("INSERT OR IGNORE INTO poll_scores(poll_id,user_id) VALUES(?,?)", (ans.poll_id, uid))
            if cur.rowcount:
                c.execute("INSERT INTO scores(chat_id,user_id,name,points,correct) VALUES(?,?,?,1,1) ON CONFLICT(chat_id,user_id) DO UPDATE SET name=excluded.name,points=points+1,correct=correct+1", (cid, uid, name))
                awarded = True
            else:
                awarded = False
        if awarded:
            try:
                await context.bot.send_message(cid, f"👏 {name} توغرا جاۋاب بەردى! +1 نومۇر.")
            except Exception:
                pass

# ---------------- Group moderation ----------------
async def welcome(update, context):
    if not update.message:
        return
    remember_group(update.effective_chat)
    for u in update.message.new_chat_members or []:
        if not u.is_bot:
            await update.message.reply_text(f"ئەسسالامۇ ئەلەيكۇم، {u.full_name}! گۇرۇپپىمىزغا خۇش كەپسىز! 🐺\nقائىدىلەرنى /rules بۇيرۇقىدىن كۆرەلەيسىز.")

async def group_guard(update, context):
    msg, chat, user = update.effective_message, update.effective_chat, update.effective_user
    if not msg or not user or chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP) or user.is_bot:
        return
    remember_group(chat)
    if await is_group_admin(update, context):
        return
    body = msg.text or msg.caption or ""
    with db() as c:
        c.execute("INSERT INTO activity(chat_id,user_id,name,messages) VALUES(?,?,?,1) ON CONFLICT(chat_id,user_id) DO UPDATE SET name=excluded.name,messages=messages+1", (chat.id, user.id, user.full_name))
    q = recent_messages[(chat.id, user.id)]
    if body:
        if body in [x[0] for x in q]:
            try:
                await msg.delete()
                await msg.reply_text("تەكرار ئۇچۇر يوللاشتىن ساقلىنىڭ.")
            except Exception:
                pass
            return
        q.append((body, time.time()))
    with db() as c:
        row = c.execute("SELECT anti_spam,block_links FROM groups WHERE chat_id=?", (chat.id,)).fetchone()
    anti, links = row if row else (1, 0)
    if links and re.search(r"https?://|t\.me/|www\.", body, re.I):
        try:
            await msg.delete()
        except Exception:
            pass
        return
    if anti and len(body) > 3500:
        try:
            await msg.delete()
        except Exception:
            pass

async def warn_cmd(update, context):
    if not await require_admin(update, context):
        return
    target = update.effective_message.reply_to_message
    if not target:
        return await update.message.reply_text("ئاگاھلاندۇرۇش ئۈچۈن شۇ ئەزانىڭ ئۇچۇرىغا Reply قىلىڭ: /warn")
    uid, cid = target.from_user.id, update.effective_chat.id
    with db() as c:
        c.execute("INSERT INTO warnings VALUES(?,?,1) ON CONFLICT(chat_id,user_id) DO UPDATE SET count=count+1", (cid, uid))
        n = c.execute("SELECT count FROM warnings WHERE chat_id=? AND user_id=?", (cid, uid)).fetchone()[0]
    await update.message.reply_text(f"⚠️ {target.from_user.full_name} ئاگاھلاندۇرۇلدى. جەمئىي: {n} قېتىم.")
    if n >= 3:
        try:
            await context.bot.ban_chat_member(cid, uid)
            await update.message.reply_text("3 ئاگاھلاندۇرۇشقا يەتكەنلىكتىن ئەزا چەكلەندى.")
        except Exception:
            await update.message.reply_text("بوتقا ئەزا چەكلەش ھوقۇقى بېرىلمىگەن بولۇشى مۇمكىن.")

async def ban_cmd(update, context):
    if not await require_admin(update, context):
        return
    target = update.effective_message.reply_to_message
    if not target:
        return await update.message.reply_text("چەكلەش ئۈچۈن ئەزانىڭ ئۇچۇرىغا Reply قىلىپ /ban يېزىڭ.")
    try:
        await context.bot.ban_chat_member(update.effective_chat.id, target.from_user.id)
        await update.message.reply_text("ئەزا گۇرۇپپىدىن چەكلەندى.")
    except Exception:
        await update.message.reply_text("چەكلەش مەغلۇپ بولدى. بوتنىڭ باشقۇرغۇچى ھوقۇقىنى تەكشۈرۈڭ.")

async def unban_cmd(update, context):
    if not await require_admin(update, context):
        return
    if not context.args:
        return await update.message.reply_text("ئىشلىتىش: /unban USER_ID")
    try:
        await context.bot.unban_chat_member(update.effective_chat.id, int(context.args[0]))
        await update.message.reply_text("چەكلەش بىكار قىلىندى.")
    except Exception:
        await update.message.reply_text("USER_ID ياكى ھوقۇقنى تەكشۈرۈڭ.")

async def rules_cmd(update, context):
    cid = update.effective_chat.id
    if context.args:
        if not await require_admin(update, context):
            return
        remember_group(update.effective_chat)
        with db() as c:
            c.execute("UPDATE groups SET rules=? WHERE chat_id=?", (" ".join(context.args), cid))
        return await update.message.reply_text("گۇرۇپپا قائىدىسى ساقلاندى.")
    with db() as c:
        r = c.execute("SELECT rules FROM groups WHERE chat_id=?", (cid,)).fetchone()
    await update.message.reply_text("📜 گۇرۇپپا قائىدىسى:\n" + (r[0] if r and r[0] else "ھازىرچە قائىدە بېكىتىلمىگەن."))

async def mod_setting(update, context, key, value):
    if not await require_admin(update, context):
        return
    remember_group(update.effective_chat)
    with db() as c:
        c.execute(f"UPDATE groups SET {key}=? WHERE chat_id=?", (value, update.effective_chat.id))
    await update.message.reply_text("تەڭشەك ساقلاندى.")

async def antispam_on(update, context): await mod_setting(update, context, "anti_spam", 1)
async def antispam_off(update, context): await mod_setting(update, context, "anti_spam", 0)
async def links_on(update, context): await mod_setting(update, context, "block_links", 1)
async def links_off(update, context): await mod_setting(update, context, "block_links", 0)
async def quiz_on(update, context): await mod_setting(update, context, "quiz_enabled", 1)
async def quiz_off(update, context): await mod_setting(update, context, "quiz_enabled", 0)

async def top_cmd(update, context):
    with db() as c:
        rows = c.execute("SELECT name,points,correct FROM scores WHERE chat_id=? ORDER BY points DESC,correct DESC LIMIT 10", (update.effective_chat.id,)).fetchall()
    if not rows:
        return await update.message.reply_text("ھازىرچە نومۇر يوق. سوئال مۇسابىقىسىگە قاتنىشىڭ!")
    await update.message.reply_text("🏆 مويسىپىت بۆرە بىلىم رەت تەرتىپى\n" + "\n".join(f"{i+1}. {n} — {p} نومۇر" for i, (n, p, _) in enumerate(rows)))

async def activity_cmd(update, context):
    with db() as c:
        rows = c.execute("SELECT name,messages FROM activity WHERE chat_id=? ORDER BY messages DESC LIMIT 10", (update.effective_chat.id,)).fetchall()
    if not rows:
        return await update.message.reply_text("ھازىرچە پائالىيەت سانلىق مەلۇماتى يوق.")
    await update.message.reply_text("📊 ئەڭ ئاكتىپ ئەزالار\n" + "\n".join(f"{i+1}. {n} — {v} ئۇچۇر" for i, (n, v) in enumerate(rows)))

async def suggest_cmd(update, context):
    body = " ".join(context.args).strip()
    if not body:
        return await update.message.reply_text("تەكلىپىڭىزنى مۇنداق يوللاڭ: /taklif تەكلىپ مەزمۇنى")
    with db() as c:
        c.execute("INSERT INTO suggestions(chat_id,user_id,name,body,created) VALUES(?,?,?,?,?)", (update.effective_chat.id, update.effective_user.id, update.effective_user.full_name, body, time.time()))
    await update.message.reply_text("تەكلىپىڭىز قوبۇل قىلىندى. رەھمەت!")
    if ADMIN_ID:
        try:
            await context.bot.send_message(ADMIN_ID, f"💡 يېڭى تەكلىپ\n{update.effective_user.full_name}: {body}")
        except Exception:
            pass

async def poll_cmd(update, context):
    if not await require_admin(update, context):
        return
    raw = " ".join(context.args).split("|")
    if len(raw) < 3:
        return await update.message.reply_text("ئىشلىتىش: /poll سوئال | تاللاش 1 | تاللاش 2")
    await context.bot.send_poll(update.effective_chat.id, raw[0], raw[1:], is_anonymous=False)

async def admin_cmd(update, context):
    if not await require_admin(update, context):
        return
    await update.message.reply_text(
        "🐺 مويسىپىت بۆرە باشقۇرۇش\n"
        "/rules قائىدە\n/warn (reply)\n/ban (reply)\n/unban ID\n"
        "/antispam_on ياكى /antispam_off\n/links_on ياكى /links_off\n"
        "/quiz_on ياكى /quiz_off\n/quiz_now\n/poll سوئال | تاللاش1 | تاللاش2\n"
        "/top\n/activity\n/taklif تېكىست\n/health\n"
        "/broadcast — ئومۇمىي ئۇچۇر\n/broadcast_confirm — جەزملەشتۈرۈش\n/broadcast_cancel — بىكار قىلىش"
    )

async def quiz_now(update, context):
    if not await require_admin(update, context):
        return
    await send_quiz(update.effective_chat.id, context)

# ---------------- Private Q&A notification ----------------
async def notify_admin_private_qa(context, user, question, answer):
    if not ADMIN_ID:
        return
    username = f"@{user.username}" if user.username else "(username يوق)"
    details = (
        "📩 بوتقا شەخسىي ئۇچۇردا يېڭى سوئال كەلدى\n"
        f"👤 ئىسمى: {user.full_name}\n🔗 ئىشلەتكۈچى: {username}\n🆔 Telegram ID: {user.id}\n\n"
        f"❓ سوئال:\n{question}\n\n🤖 AI جاۋابى:\n{answer}"
    )
    for start in range(0, len(details), 4000):
        await context.bot.send_message(chat_id=ADMIN_ID, text=details[start:start+4000])

async def ai_message(update, context):
    msg, chat, user = update.effective_message, update.effective_chat, update.effective_user
    if not msg or not user:
        return
    if chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        botname = context.bot.username or ""
        mentioned = bool(botname and msg.text and ("@" + botname.lower()) in msg.text.lower())
        replied = bool(msg.reply_to_message and msg.reply_to_message.from_user and msg.reply_to_message.from_user.id == context.bot.id)
        key = (chat.id, user.id)
        if key not in active_ai_sessions and not mentioned and not replied:
            return
    else:
        key = (chat.id, user.id)
    if not await is_member(context, user.id):
        return await msg.reply_text("بوتنى ئىشلىتىش ئۈچۈن ئالدى بىلەن بەلگىلەنگەن بارلىق قاناللارغا ئەزا بولۇڭ.")
    text = (msg.text or "").strip()
    if not text:
        return
    try:
        answer = await generate_reply(key, text)
        add_history(key, "user", text)
        add_history(key, "assistant", answer)
        await msg.reply_text(answer[:4000], reply_markup=menu())
        if chat.type == ChatType.PRIVATE:
            try:
                await notify_admin_private_qa(context, user, text, answer)
            except Exception:
                log.exception("Private Q&A admin notification failed")
    except Exception:
        log.exception("AI text error")
        await msg.reply_text("ھازىر جاۋاب ھاسىل قىلىشتا خاتالىق كۆرۈلدى. سەل تۇرۇپ قايتا سىناڭ.")

async def media_handler(update, context):
    msg = update.effective_message
    if msg.photo:
        await multimodal_reply(update, context, msg.caption or "رەسىمنى تەھلىل قىل.", "photo")
    elif msg.document and (msg.document.mime_type == "application/pdf" or (msg.document.file_name or "").lower().endswith(".pdf")):
        await multimodal_reply(update, context, msg.caption or "PDF ھۆججىتىنى قىسقىچە چۈشەندۈر.", "document")
    elif msg.voice:
        await multimodal_reply(update, context, msg.caption or "ئاۋازنى تېكىستكە ئايلاندۇرۇپ، مەزمۇنىنى قىسقىچە چۈشەندۈر.", "voice")

async def summarize_cmd(update, context):
    msg = update.effective_message
    target = msg.reply_to_message
    if not target or not target.text:
        return await msg.reply_text("قىسقارتىش ئۈچۈن ئۇچۇرغا Reply قىلىپ /qisqart يېزىڭ.")
    key = (update.effective_chat.id, update.effective_user.id)
    try:
        ans = await generate_reply(key, "تۆۋەندىكى تېكىستنى مۇھىم نۇقتىلىرىنى ساقلاپ قىسقارتىپ بەر:\n" + target.text)
        await msg.reply_text(ans[:4000])
    except Exception:
        await msg.reply_text("قىسقارتىش مەغلۇپ بولدى.")

# ---------------- Backup and health ----------------
async def backup_job(context):
    if not ADMIN_ID:
        return
    try:
        with open(DB_PATH, "rb") as f:
            await context.bot.send_document(ADMIN_ID, document=f, filename="moysipit_backup.sqlite3", caption="مويسىپىت بۆرە ساندان زاپاس نۇسخىسى")
    except Exception:
        log.exception("backup failed")

async def health_cmd(update, context):
    if not await require_admin(update, context):
        return
    with db() as c:
        groups = c.execute("SELECT COUNT(*) FROM groups").fetchone()[0]
        members = c.execute("SELECT COUNT(*) FROM scores").fetchone()[0]
    sources_count = len(load_verified_sources())
    await update.message.reply_text(
        f"✅ بوت ئىشلەۋاتىدۇ\nگۇرۇپپىلار: {groups}\nنومۇر توپلىغان ئەزالار: {members}\n"
        f"دەلىللەنگەن مەنبە: {sources_count}\nمودېل: {GEMINI_MODEL}\n"
        f"Grounding: {'ئوچۇق' if ENABLE_SEARCH_GROUNDING else 'ئېتىك'}\nSQLite: OK\n"
        f"Gemini: {'تەڭشەلگەن' if client else 'تەڭشەلمىگەن'}"
    )

async def error_handler(update, context):
    e = context.error
    if isinstance(e, RetryAfter):
        await asyncio.sleep(float(e.retry_after) + 0.5)
    else:
        log.exception("telegram error", exc_info=e)

# ---------------- Main ----------------
def main():
    if not BOT_TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN تەڭشەلمىگەن")
    init_db()
    app = ApplicationBuilder().token(BOT_TOKEN).build()

    app.add_handler(ChatMemberHandler(track_bot_group, ChatMemberHandler.MY_CHAT_MEMBER))
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("broadcast", broadcast_cmd))
    app.add_handler(CommandHandler("broadcast_confirm", broadcast_confirm))
    app.add_handler(CommandHandler("broadcast_cancel", broadcast_cancel))
    app.add_handler(CallbackQueryHandler(buttons))
    app.add_handler(MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, welcome))

    app.add_handler(CommandHandler("warn", warn_cmd))
    app.add_handler(CommandHandler("ban", ban_cmd))
    app.add_handler(CommandHandler("unban", unban_cmd))
    app.add_handler(CommandHandler("rules", rules_cmd))
    app.add_handler(CommandHandler("antispam_on", antispam_on))
    app.add_handler(CommandHandler("antispam_off", antispam_off))
    app.add_handler(CommandHandler("links_on", links_on))
    app.add_handler(CommandHandler("links_off", links_off))
    app.add_handler(CommandHandler("quiz_on", quiz_on))
    app.add_handler(CommandHandler("quiz_off", quiz_off))
    app.add_handler(CommandHandler("quiz_now", quiz_now))
    app.add_handler(CommandHandler("top", top_cmd))
    app.add_handler(CommandHandler("activity", activity_cmd))
    app.add_handler(CommandHandler("taklif", suggest_cmd))
    app.add_handler(CommandHandler("poll", poll_cmd))
    app.add_handler(CommandHandler("admin", admin_cmd))
    app.add_handler(CommandHandler("health", health_cmd))
    app.add_handler(CommandHandler("qisqart", summarize_cmd))

    app.add_handler(PollAnswerHandler(poll_answer))
    app.add_handler(MessageHandler(filters.PHOTO | filters.VOICE | filters.Document.PDF, media_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, ai_message))
    app.add_handler(MessageHandler((filters.TEXT | filters.CAPTION) & ~filters.COMMAND, group_guard), group=1)
    app.add_error_handler(error_handler)

    if app.job_queue:
        if ENABLE_DAILY_QUIZ:
            app.job_queue.run_daily(daily_quiz, time=__import__("datetime").time(QUIZ_HOUR, QUIZ_MINUTE))
        app.job_queue.run_repeating(backup_job, interval=86400, first=86400)
    else:
        log.warning("JobQueue يوق؛ python-telegram-bot[job-queue] قاچىلاڭ")

    if RENDER_URL:
        url = f"{RENDER_URL}/{WEBHOOK_PATH}"
        app.run_webhook(listen="0.0.0.0", port=PORT, url_path=WEBHOOK_PATH, webhook_url=url, drop_pending_updates=True)
    else:
        app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()