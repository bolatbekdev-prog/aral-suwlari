"""Private courier and consolidated delivery workbooks."""
from collections import defaultdict
from datetime import datetime, timedelta
from io import BytesIO
import logging
import time
from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from telegram.error import Forbidden, TelegramError

from routing import LOCAL
from bot_language import russian
from payments import METHODS, order_price
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

PERIODS = {'kun': 'Күнлик', 'hafta': 'Ҳәптелик', 'oy': 'Айлық'}


def period_start(day, kind):
    if kind == 'hafta':
        return day - timedelta(days=day.weekday())
    return day.replace(day=1) if kind == 'oy' else day


def next_start(day, kind):
    if kind == 'oy':
        return (day.replace(day=28) + timedelta(days=4)).replace(day=1)
    return day + timedelta(days=7 if kind == 'hafta' else 1)


def workbook(store, uid, start, end, language=None):
    book = Workbook()
    summary = book.active
    summary.title = 'Улыўма'
    detail = book.create_sheet('Буйыртпалар')
    summary.append(['Жеткериўши','Telegram ID','Тапсырылған буйыртпалар','Суў (литр)',
                    'Нақ пул','Карта','Усылы көрсетилмеген','Карта төлеми тастыйықланған',
                    'Жәми буйыртпа суммасы (сум)','Нақ пул суммасы (сум)','Тастыйықланған карта суммасы (сум)',
                    'Карта төлеми күтилип атырған сумма (сум)'])
    headers = ['Буйыртпа','Ўақты','Жеткериўши','Telegram ID','Литр','Төлем усылы','Карта төлеми','Сумма']
    detail.append(headers)
    totals = defaultdict(lambda: [0, 0, 0, 0, 0, 0, 0, 0, 0, 0])
    rows = store.db.execute("""SELECT o.id AS order_id,d.courier_id,u.full_name,o.liters,h.done,
            d.assigned_at,o.created_at,o.payment_method,o.payment_verified_by,p.water_cost,p.bottle_cost
        FROM active_orders o LEFT JOIN deliveries d ON d.order_id=o.id LEFT JOIN handoffs h ON h.order_id=o.id
        LEFT JOIN users u ON u.user_id=d.courier_id
        LEFT JOIN order_prices p ON p.order_id=o.id
        WHERE (? IS NULL OR d.courier_id=?) AND ((h.done>=? AND h.done<?)
            OR (COALESCE(d.assigned_at,o.created_at)<? AND (h.done IS NULL OR h.done>=?)))
        ORDER BY COALESCE(h.done,d.assigned_at,o.created_at),o.id""",
        (uid,uid,start.timestamp(),end.timestamp(),end.timestamp(),end.timestamp()))
    waiting = None
    seen_orders = set()
    for row in rows:
        if row['order_id'] in seen_orders:
            continue
        seen_orders.add(row['order_id'])
        raw_name = row['full_name'] or (str(row['courier_id']) if row['courier_id'] is not None else ('Не назначен' if language == 'ru' else 'Бириктирилмеген'))
        name = ILLEGAL_CHARACTERS_RE.sub('', raw_name)[:32767]
        courier = str(row['courier_id']) if row['courier_id'] is not None else '—'
        liters = float(row['liters']) if row['liters'] else None
        method = row['payment_method']
        verified = bool(row['payment_verified_by'])
        if row['water_cost'] is not None or row['bottle_cost'] is not None:
            amount = int(row['water_cost'] or 0) + int(row['bottle_cost'] or 0)
        elif liters and liters >= 20:
            try:
                _, w_cost, _ = order_price(row['liters'], 0)
                amount = w_cost
            except ValueError:
                amount = 0
        else:
            amount = 0
        completed = row['done'] is not None and row['done'] < end.timestamp()
        if completed:
            sheet = detail
            total = totals[(name,courier)]
            for i,value in enumerate((1,liters or 0,method=='cash',method=='card',method not in METHODS,
                                      method=='card' and verified)):
                total[i] += value
            total[6] += amount
            if method == 'cash':
                total[7] += amount
            elif method == 'card' and verified:
                total[8] += amount
            elif method == 'card':
                total[9] += amount
        else:
            if waiting is None:
                waiting = book.create_sheet('Тастыйықлаў күтилип атыр')
                waiting.append([headers[0],'Бириктирилген ўақты',*headers[2:]])
            sheet = waiting
        stamp = row['done'] if completed else (row['assigned_at'] if row['assigned_at'] is not None else row['created_at'])
        sheet.append([row['order_id'],datetime.fromtimestamp(stamp,LOCAL).replace(tzinfo=None),name,courier,liters,
                      METHODS.get(method,'Көрсетилмеген'),
                      ('Тастыйықланды' if verified else 'Күтилип атыр') if method=='card' else '—', amount])
        sheet.cell(sheet.max_row,3).data_type = 's'
    for key,values in sorted(totals.items()):
        summary.append([*key,*values])
        summary.cell(summary.max_row,1).data_type = 's'
    summary.append(['Жәми','',*[sum(v[i] for v in totals.values()) for i in range(10)]])
    for sheet in book:
        widths = [28,19,27,18,16,16,25,32,25,22,28,31] if sheet == summary else [15,24,28,19,15,23,23,18]
        sheet.freeze_panes='A2'
        sheet.auto_filter.ref=sheet.dimensions
        for col,width in enumerate(widths,1):
            sheet.column_dimensions[get_column_letter(col)].width=width
        for cell in sheet[1]:
            cell.font=Font(bold=True,color='FFFFFF')
            cell.fill=PatternFill('solid',fgColor='176879')
        money_columns = (8,) if sheet is not summary else (9,10,11,12)
        for column in money_columns:
            for row in range(2,sheet.max_row+1):
                sheet.cell(row,column).number_format='#,##0 "сум"'
    if language=="ru":
        for sheet in book:
            sheet.title=russian(sheet.title)
            for cell in sheet[1]:
                cell.value=russian(cell.value)
            for row in range(2,sheet.max_row+1):
                if sheet is summary:
                    if row==sheet.max_row: sheet.cell(row,1).value="Итого"
                else:
                    for col in (6,7):
                        cell=sheet.cell(row,col)
                        cell.value=russian(cell.value)
    result=BytesIO()
    book.save(result)
    result.seek(0)
    return result


def summary_stats(store) -> dict:
    """Real-time daily and total delivery statistics from SQLite (no double-counting)."""
    now = datetime.now(LOCAL)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    delivered_total = store.db.execute(
        """SELECT COUNT(DISTINCT h.order_id), COALESCE(SUM(CAST(o.liters AS REAL)), 0)
           FROM handoffs h JOIN active_orders o ON o.id=h.order_id"""
    ).fetchone()
    delivered_today = store.db.execute(
        """SELECT COUNT(DISTINCT h.order_id), COALESCE(SUM(CAST(o.liters AS REAL)), 0)
           FROM handoffs h JOIN active_orders o ON o.id=h.order_id
           WHERE h.done>=?""",
        (day_start,),
    ).fetchone()
    revenue_total = store.db.execute(
        """SELECT COALESCE(SUM(p.water_cost + p.bottle_cost), 0)
           FROM handoffs h JOIN active_orders o ON o.id=h.order_id
           LEFT JOIN order_prices p ON p.order_id=o.id"""
    ).fetchone()[0]
    arrived_waiting = store.db.execute(
        """SELECT COUNT(*) FROM deliveries d
           JOIN active_orders o ON o.id=d.order_id
           LEFT JOIN handoffs h ON h.order_id=d.order_id
           WHERE d.state='arrived' AND h.order_id IS NULL"""
    ).fetchone()[0]
    return {
        "delivered_today": int(delivered_today[0]),
        "liters_today": round(float(delivered_today[1] or 0), 2),
        "delivered_total": int(delivered_total[0]),
        "liters_total": round(float(delivered_total[1] or 0), 2),
        "revenue_total": int(revenue_total or 0),
        "arrived_waiting_handoff": int(arrived_waiting),
    }


class Reports:
    def __init__(self, service):
        self.service=service
        self.service.store.db.execute("""CREATE TABLE IF NOT EXISTS report_pause(
            uid INTEGER PRIMARY KEY, retry_at REAL NOT NULL)""")

    async def send(self,bot,uid,admin,kind,start,end):
        profile=self.service.store.user(uid)
        lang=profile["language"] if profile else None
        file=workbook(self.service.store,None if admin else uid,start,end,lang)
        scope='Улыўма' if admin else 'Жеткериўши'
        dates=f"{start:%Y-%m-%d} — {end-timedelta(microseconds=1):%Y-%m-%d}"
        period=russian(PERIODS[kind]) if lang=='ru' else PERIODS[kind]
        caption=(f"{russian(scope)} · {period} есабат · {dates}\n"+
                 russian("Тапсырылғаны тастыйықланған суў буйыртпалары.")) if lang=='ru' else \
                f"{scope} · {PERIODS[kind]} есабат · {dates}\nТапсырылғаны тастыйықланған суў буйыртпалары."
        await bot.send_document(uid,file,filename=f"{russian(scope) if lang=='ru' else scope}-{russian(PERIODS[kind]) if lang=='ru' else PERIODS[kind]}-{start:%Y-%m-%d}.xlsx",
                                write_timeout=30, caption=caption)

    async def command(self,update,context):
        uid=update.effective_user.id
        admin=self.service.is_admin(uid)
        if not admin and not self.service.store.has_role(uid,'courier'):
            return
        with self.service.store.db:
            self.service.store.db.execute("DELETE FROM report_pause WHERE uid=?", (uid,))
        if not context.args:
            await update.effective_message.reply_text("Қайсы дәўир ушын Excel керек?",reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton(label,callback_data=f"report:{kind}:current"),
                 InlineKeyboardButton(previous,callback_data=f"report:{kind}:previous")]
                for kind,label,previous in (("kun","Бүгин","Кеше"),("hafta","Усы ҳәпте","Өткен ҳәпте"),
                                            ("oy","Усы ай","Өткен ай"))]))
            return
        kind=context.args[0]
        if kind not in PERIODS:
            await update.effective_message.reply_text('/hisobot kun · /hisobot hafta · /hisobot oy')
            return
        await self.selected(context.bot,uid,admin,kind,False)

    async def callback(self,update,context):
        query=update.callback_query
        uid=query.from_user.id
        admin=self.service.is_admin(uid)
        if (not query.message or query.message.chat.id!=uid or query.message.chat.type!="private" or
                not (admin or self.service.store.has_role(uid,"courier"))):
            await query.answer("Рухсат жоқ.",show_alert=True)
            return
        _,kind,period=query.data.split(":")
        await query.answer()
        await self.selected(context.bot,uid,admin,kind,period=="previous")

    async def selected(self,bot,uid,admin,kind,previous):
        now=datetime.now(LOCAL)
        start=period_start(now.replace(hour=0,minute=0,second=0,microsecond=0),kind)
        end=now
        if previous:
            end=start
            start=period_start(start-timedelta(days=1),kind)
        try:
            await self.send(bot,uid,admin,kind,start,end)
        except TelegramError as error:
            logging.getLogger(__name__).warning("Excel delivery failed: %s",type(error).__name__)
            await bot.send_message(uid,"Excel файлын жибериў сәтсиз болды. /hisobot арқалы қайта көриң.")

    async def scheduled(self,context):
        store=self.service.store
        admins=set(store.staff_ids('admin'))
        if self.service.settings.admin_id:
            admins.add(self.service.settings.admin_id)
        today=datetime.now(LOCAL).replace(hour=0,minute=0,second=0,microsecond=0)
        for admin,ids in ((True,admins),(False,store.staff_ids('courier'))):
            for uid in ids:
                if store.db.execute("SELECT 1 FROM report_pause WHERE uid=? AND retry_at>?",
                                    (uid,time.time())).fetchone():
                    continue
                for kind in PERIODS:
                    current=period_start(today,kind)
                    key=(uid,'admin' if admin else 'courier',kind)
                    with store.db:
                        store.db.execute('INSERT OR IGNORE INTO report_cursor VALUES(?,?,?,?)',(*key,period_start(current-timedelta(days=1),kind).isoformat()))
                    saved=store.db.execute('SELECT start FROM report_cursor WHERE uid=? AND scope=? AND period=?',key).fetchone()
                    start=datetime.fromisoformat(saved[0])
                    if start >= current:
                        continue
                    end=next_start(start,kind)
                    try:
                        await self.send(context.bot,uid,admin,kind,start,end)
                    except Forbidden:
                        with store.db:
                            store.db.execute("INSERT OR REPLACE INTO report_pause VALUES(?,?)",(uid,time.time()+86400))
                        logging.getLogger(__name__).warning("Telegram denied report delivery; retry in 24 hours")
                        break
                    except TelegramError as error:
                        logging.getLogger(__name__).warning("Scheduled %s report deferred: %s",kind,type(error).__name__)
                        continue
                    with store.db:
                        store.db.execute('UPDATE report_cursor SET start=? WHERE uid=? AND scope=? AND period=?',(end.isoformat(),*key))
