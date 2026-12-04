"""Admin-authored Telegram broadcasts with a persistent recipient queue."""
import asyncio
import re
import time

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest, Forbidden, RetryAfter, TelegramError

AD_BUTTON = "📢 Реклама"


class Advertising:
    def __init__(self, service):
        self.service = service
        self.db = service.store.db
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS ads(id INTEGER PRIMARY KEY, author INTEGER NOT NULL,
                message_id INTEGER NOT NULL, finished INTEGER NOT NULL DEFAULT 0, retry REAL DEFAULT 0,
                UNIQUE(author,message_id));
            CREATE TABLE IF NOT EXISTS ad_recipients(ad INTEGER NOT NULL REFERENCES ads(id),
                chat INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'pending', PRIMARY KEY(ad,chat));
        """)
        self.lock = asyncio.Lock()

    async def start(self, update, context):
        if not self.service.is_admin(update.effective_user.id):
            return
        context.user_data["ad"] = {"step":"audience"}
        await update.effective_message.reply_text("Реклама кимге жиберилсин?", reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("Пайдаланыўшыларға",callback_data="ad:users"),
            InlineKeyboardButton("Топар я каналға",callback_data="ad:chats")]]))

    async def callback(self, update, context):
        q = update.callback_query
        uid = q.from_user.id
        draft = context.user_data.get("ad")
        if not (q.message and q.message.chat.id == uid and q.message.chat.type == "private"
                and self.service.is_admin(uid) and draft):
            await q.answer("Бул түйме ескирген.",show_alert=True)
            return
        action = q.data[3:]
        if action in ("users","chats") and draft["step"] == "audience":
            draft.update(step="content" if action=="users" else "targets", audience=action)
            text = ("Реклама текстин, сүўретин я видеосын жибериң." if action=="users" else
                    "Топар я каналдың @username ямаса санлы ID-син жибериң. Бирнешеуин бос орын менен ажыратың.")
            await q.answer()
            await q.edit_message_text(text+" Бийкар етиў: /bekor.")
            return
        if draft["step"]!="preview" or action not in (f"send:{draft.get('source')}", f"cancel:{draft.get('source')}"):
            await q.answer("Бул түйме ескирген.")
            return
        if action.startswith("cancel"):
            context.user_data.pop("ad")
            await q.answer()
            await q.edit_message_text("Реклама бийкар етилди.")
            return
        with self.db:
            cursor=self.db.execute("INSERT OR IGNORE INTO ads(author,message_id) VALUES(?,?)",(uid,draft["source"]))
            if cursor.rowcount:
                self.db.executemany("INSERT INTO ad_recipients(ad,chat) VALUES(?,?)",
                                    [(cursor.lastrowid,c) for c in draft["targets"]])
        context.user_data.pop("ad")
        await q.answer()
        await q.edit_message_text("Реклама жибериў нәўбетине қосылды.")

    async def receive(self,update,context):
        draft=context.user_data.get("ad")
        if not draft or not self.service.is_admin(update.effective_user.id):
            return False
        m=update.message
        if draft["step"]=="targets":
            ids=set()
            for target in (m.text or "").replace(","," ").split():
                if not re.fullmatch(r"-[1-9][0-9]{0,18}|@[A-Za-z0-9_]{4,32}",target):
                    await m.reply_text("@username ямаса терис санлы чат ID-син жибериң.")
                    return True
                try:
                    chat=await context.bot.get_chat(int(target) if target[0]=="-" else target)
                    if chat.type not in ("group","supergroup","channel"):
                        raise ValueError
                    member=await context.bot.get_chat_member(chat.id,context.bot.id)
                    if member.status in ("left","kicked") or (chat.type=="channel" and not getattr(member,"can_post_messages",False)):
                        raise ValueError
                    if member.status=="restricted" and not member.can_send_messages:
                        raise ValueError
                    ids.add(chat.id)
                except (ValueError,TelegramError):
                    await m.reply_text(f"{target}: боттың чатқа қосылғанын ҳәм жазыў рухсатын тексериң.")
                    return True
            if ids:
                draft.update(step="content",targets=sorted(ids))
                await m.reply_text("Реклама текстин, сүўретин я видеосын жибериң.")
            else:
                await m.reply_text("Топар я каналдың @username ямаса ID-син жибериң.")
            return True
        if draft["step"]=="content" and (m.text or m.photo or m.video):
            if draft["audience"]=="users":
                draft["targets"]=[r[0] for r in self.db.execute("SELECT chat_id FROM users WHERE chat_id>0")
                                  if not self.service.is_staff(r[0])]
            if not draft["targets"]:
                context.user_data.pop("ad")
                await m.reply_text("Жибериў ушын қабыллаўшылар жоқ.")
                return True
            draft.update(step="preview",source=m.message_id)
            await m.reply_text(f"Усы рекламаны {len(draft['targets'])} чатқа жибересиз бе?",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("Жибериў",callback_data=f"ad:send:{m.message_id}"),
                    InlineKeyboardButton("Бийкар етиў",callback_data=f"ad:cancel:{m.message_id}")]]))
        else:
            await m.reply_text("Түймени басың ямаса /bekor жибериң.")
        return True

    async def send_due(self,context):
        async with self.lock:
            for ad in self.db.execute("SELECT * FROM ads WHERE finished=0 AND retry<=? ORDER BY id LIMIT 3",(time.time(),)).fetchall():
                if not self.service.is_admin(ad["author"]):
                    with self.db:
                        self.db.execute("UPDATE ads SET finished=1 WHERE id=?",(ad["id"],))
                    continue
                for row in self.db.execute("SELECT chat FROM ad_recipients WHERE ad=? AND state='pending' LIMIT 15",(ad["id"],)).fetchall():
                    key=(ad["id"],row["chat"])
                    # Ambiguous deliveries after a disconnect must not send the same ad twice.
                    with self.db:
                        self.db.execute("UPDATE ad_recipients SET state='unknown' WHERE ad=? AND chat=?",key)
                    try:
                        await context.bot.copy_message(row["chat"],ad["author"],ad["message_id"])
                        result="sent"
                    except RetryAfter as exc:
                        delay=exc.retry_after
                        seconds=delay.total_seconds() if hasattr(delay,"total_seconds") else float(delay)
                        with self.db:
                            self.db.execute("UPDATE ad_recipients SET state='pending' WHERE ad=? AND chat=?",key)
                            self.db.execute("UPDATE ads SET retry=? WHERE id=?",(time.time()+seconds+1,ad["id"]))
                        return
                    except (BadRequest,Forbidden):
                        result="failed"
                    except TelegramError:
                        result="unknown"
                    with self.db:
                        self.db.execute("UPDATE ad_recipients SET state=? WHERE ad=? AND chat=?",(result,*key))
                counts=dict(self.db.execute("SELECT state,count(*) FROM ad_recipients WHERE ad=? GROUP BY state",(ad["id"],)))
                if not counts.get("pending"):
                    with self.db:
                        self.db.execute("UPDATE ads SET finished=1 WHERE id=?",(ad["id"],))
                    await context.bot.send_message(ad["author"],f"📢 Жиберилди: {counts.get('sent',0)}. "
                        f"Жиберилмеди: {counts.get('failed',0)}. Нәтийжеси белгисиз: {counts.get('unknown',0)}.")
