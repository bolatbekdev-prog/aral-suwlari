"""Same-origin Mini App API. Run with python -m miniapp.server; --demo is isolated."""
import argparse
import hashlib
import hmac
import json
import math
import mimetypes
import os
import re
import sqlite3
import time
from pathlib import Path
from urllib.parse import parse_qsl
from wsgiref.simple_server import WSGIServer, WSGIRequestHandler, make_server
from socketserver import ThreadingMixIn

from config import Settings, load_settings
from database import Store
from bot_language import russian
from payments import BOTTLE_PRICES, CARD_NUMBER, CARD_OWNER, MIN_LITERS, WATER_RATE, get_active_cards, get_all_cards, order_price, upsert_payment_card
from reports import summary_stats
from routing import WINDOWS, WATER_OPTIONS
from telephony import get_proxy_call_info, telephony_status

ROOT = Path(__file__).resolve().parent
STATUS = {400:'Bad Request',401:'Unauthorized',403:'Forbidden',404:'Not Found',409:'Conflict',413:'Payload Too Large',500:'Internal Server Error',503:'Service Unavailable'}

class APIError(Exception):
    def __init__(self, status, message): self.status, self.message = status, message

def authenticate(raw, token, now=None):
    if not raw or len(raw) > 16000: raise APIError(401, 'Mini App-ты Telegram ботынан ашыңыз.')
    pairs = parse_qsl(raw, keep_blank_values=True)
    fields = dict(pairs)
    if len(pairs) != len(fields): raise APIError(401, 'Telegram сессиясы жарамсыз.')
    signature = fields.pop('hash', '')
    check = '\n'.join(f'{key}={value}' for key,value in sorted(fields.items()))
    secret = hmac.new(b'WebAppData', token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not re.fullmatch(r'[a-f0-9]{64}', signature) or not hmac.compare_digest(signature, expected): raise APIError(401, 'Telegram сессиясы жарамсыз.')
    try:
        age = (now if now is not None else time.time()) - int(fields['auth_date'])
        user = json.loads(fields['user'])
        if age < -30 or age > 3600 or type(user['id']) is not int or not 0 < user['id'] < 2**52: raise ValueError()
    except (ValueError, KeyError, TypeError): raise APIError(401, 'Сессия ескирди. Mini App-ты қайта ашыңыз.')
    return user

def text(data, key, minimum=1, maximum=200):
    value = data.get(key)
    if not isinstance(value, str) or not minimum <= len(value.strip()) <= maximum:
        raise APIError(400, f'{key}: мағлыўматты тексериңиз.')
    return value.strip()

def checkout(data):
    name = text(data,'name',2,120)
    phone = re.sub(r'[\s()\-]', '', text(data,'phone',9,25))
    if re.fullmatch(r'[0-9]{9}', phone): phone = '+998' + phone
    if re.fullmatch(r'998[0-9]{9}', phone): phone = '+' + phone
    if not re.fullmatch(r'\+998[0-9]{9}', phone): raise APIError(400, 'Телефон: +998 XX XXX XX XX.')
    liters, quantity = data.get('liters'), data.get('quantity')
    if type(liters) is not int or type(quantity) is not int or not 1 <= quantity <= 10 or not MIN_LITERS <= liters * quantity <= 999999:
        raise APIError(400, 'Суў көлемин ҳәм санын тексериңиз.')
    option, slot, payment = data.get('bottle',0), data.get('slot','now'), data.get('payment','cash')
    if type(option) is not int or option not in range(3) or not isinstance(slot,str) or slot not in WINDOWS or payment not in ('cash','card'):
        raise APIError(400, 'Жеткизиў ямаса төлем усылын тексериңиз.')
    try:
        count, _, _ = order_price(liters*quantity,option,data.get('bottle_count'))
    except ValueError:
        raise APIError(400,'Суў көлемин ҳәм санын тексериңиз.')
    extra = {}
    if 'new_bottles' in data:
        pair = data['new_bottles']
        if (not isinstance(pair, list) or len(pair) != 2 or quantity != 1
                or any(type(n) is not int or n < 0 for n in pair) or sum(pair) > 50000
                or option or count or 'total_bottles' in data):
            raise APIError(400,'Суў көлемин ҳәм санын тексериңиз.')
        count = sum(pair)
        extra.update(new_bottles=pair, total_bottles=max((liters+19)//20, count))
    if 'total_bottles' in data:
        total = data['total_bottles']
        if (type(total) is not int or not 1 <= total <= 50000 or count > total
                or total != (liters + 19) // 20 or (option and 'bottle_count' not in data) or quantity != 1):
            raise APIError(400,'Суў көлемин ҳәм санын тексериңиз.')
        extra['total_bottles'] = total
    lat, lon = data.get('latitude'), data.get('longitude')
    if lat is not None or lon is not None:
        if any(type(x) not in (int,float) or not math.isfinite(x) for x in (lat,lon)) or not -90<=lat<=90 or not -180<=lon<=180:
            raise APIError(400, 'Локация жарамсыз.')
    if lat is not None and data.get('address') in (None,''):
        address = f"{lat:.6f}, {lon:.6f}"
    else:
        address = text(data,'address',1 if lat is not None else 5,500)
    key = text(data,'request_id',16,80)
    if not re.fullmatch(r'[A-Za-z0-9-]+',key): raise APIError(400,'Буйыртпа кілти жарамсыз.')
    own_container = (data.get('own_container') or '').strip()[:120] if isinstance(data.get('own_container'), str) else ''
    return dict(**extra,bottle_count=count,name=name,phone=phone,liters=liters,quantity=quantity,bottle=option,slot=slot,payment=payment,address=address,latitude=lat,longitude=lon,own_container=own_container,request_id=key)

class MiniApp:
    def __init__(self, settings, demo=False):
        self.settings, self.demo = settings, demo
        store = Store(settings.database_path)
        for uid in (settings.admin_id,*settings.additional_admin_ids):
            if uid: store.seed_admin(uid)
        store.db.execute('''CREATE TABLE IF NOT EXISTS miniapp_requests(
            user_id INTEGER NOT NULL, request_id TEXT NOT NULL, digest TEXT NOT NULL,
            order_id INTEGER NOT NULL REFERENCES orders(id), PRIMARY KEY(user_id,request_id))''')
        store.db.execute('''CREATE TABLE IF NOT EXISTS miniapp_items(
            order_id INTEGER PRIMARY KEY REFERENCES orders(id),
            item_liters INTEGER NOT NULL, item_quantity INTEGER NOT NULL)''')
        if 'total_bottles' not in {r[1] for r in store.db.execute('PRAGMA table_info(miniapp_items)')}:
            store.db.execute('ALTER TABLE miniapp_items ADD COLUMN total_bottles INTEGER')
        if 'handled_count' not in {r[1] for r in store.db.execute('PRAGMA table_info(miniapp_items)')}:
            store.db.execute('ALTER TABLE miniapp_items ADD COLUMN handled_count INTEGER')
        store.db.commit()
        store.close()

    def connection(self):
        store = Store.__new__(Store)
        store.db = sqlite3.connect(self.settings.database_path, timeout=10)
        store.admin_id = self.settings.admin_id
        store.db.row_factory = sqlite3.Row
        store.db.execute('PRAGMA foreign_keys=ON')
        return store

    def __call__(self, env, start):
        headers = [('X-Content-Type-Options','nosniff'),('Referrer-Policy','no-referrer'),
            ('Cache-Control','no-store'),('Content-Security-Policy',"default-src 'self'; script-src 'self' https://telegram.org; style-src 'self'; img-src 'self' data: https://tile.openstreetmap.org; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'")]
        status = 200
        try:
            path, method = env.get('PATH_INFO','/'), env.get('REQUEST_METHOD','GET')
            if path == '/healthz':
                try:
                    db = sqlite3.connect(self.settings.database_path.as_uri() + '?mode=ro', uri=True, timeout=1)
                    try:
                        healthy = db.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
                        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                        healthy = healthy and {'users', 'orders', 'outbox'}.issubset(tables)
                    finally:
                        db.close()
                except sqlite3.Error:
                    healthy = False
                if not healthy:
                    raise APIError(503, 'Сервис бәнт. Қайта урынып көриңиз.')
                result = {'ok':True,'database':'ok'}
            elif path.startswith('/api/'):
                if method not in ('GET','POST'): raise APIError(400,'Усыл қоллап-қуўатланбайды.')
                if self.demo:
                    role = env.get('HTTP_X_DEMO_ROLE','customer')
                    uid = {'customer':1001,'admin':1002,'courier':1003}.get(role,1001)
                    user = {'id':uid,'first_name':{'customer':'Әзиз','admin':'Админ','courier':'Руслан'}.get(role,'Әзиз')}
                else:
                    user = authenticate(env.get('HTTP_AUTHORIZATION','').removeprefix('tma '),self.settings.token)
                data = {}
                if method == 'POST':
                    try: length = int(env.get('CONTENT_LENGTH') or 0)
                    except ValueError: raise APIError(400,'Сораў жарамсыз.')
                    if not 0 < length <= 16000: raise APIError(413,'Сораў көлеми үлкен.')
                    if not env.get('CONTENT_TYPE','').startswith('application/json'): raise APIError(400,'JSON талап етиледи.')
                    try: data = json.loads(env['wsgi.input'].read(length))
                    except (ValueError,UnicodeDecodeError): raise APIError(400,'JSON жарамсыз.')
                    if not isinstance(data,dict): raise APIError(400,'JSON объект талап етиледи.')
                store = self.connection()
                try: result = self.api(store,user,method,path,dict(parse_qsl(env.get('QUERY_STRING',''))),data)
                finally: store.close()
            else:
                if method != 'GET': raise APIError(404,'Табылмады.')
                files = {'/':'index.html','/app.js':'app.js','/style.css':'style.css',
                         '/seasonal.css':'seasonal.css','/i18n.js':'i18n.js',
                         '/assets/winter-bottle.webp':'assets/winter-bottle.webp',
                         '/assets/winter-village.webp':'assets/winter-village.webp'}
                if path in files: file = ROOT / 'static' / files[path]
                elif path in ('/assets/with-handle.png','/assets/without-handle.png'):
                    file = ROOT / 'static' / 'assets' / path.rsplit('/',1)[-1]
                elif path == '/config.json':
                    season = os.environ.get('MINI_APP_SEASON', 'winter-2026')
                    start('200 OK',headers+[('Content-Type','application/json')]); return [json.dumps({'demo':self.demo,'seasonalTheme':season if season=='winter-2026' else 'none'}).encode()]
                else: raise APIError(404,'Табылмады.')
                content = file.read_bytes()
                start('200 OK',headers+[('Content-Type',mimetypes.guess_type(file.name)[0] or 'application/octet-stream')]); return [content]
        except APIError as exc: status,result = exc.status,{'error':exc.message}
        except sqlite3.OperationalError: status,result = 503,{'error':'Сервис бәнт. Қайта урынып көриңиз.'}
        except Exception:
            import logging
            logging.exception('Mini App request failed')
            status,result = 500,{'error':'Сервер қатеси. Қайта урынып көриңиз.'}
        if status>=400 and env.get('HTTP_ACCEPT_LANGUAGE','').startswith('ru'):
            result['error']=russian(result['error'])
        start(f'{status} {STATUS.get(status,"OK")}',headers+[('Content-Type','application/json; charset=utf-8')])
        return [json.dumps(result,ensure_ascii=False).encode()]

    def api(self,s,user,method,path,query,data):
        uid = user['id']
        roles = [role for role in ('admin','courier') if s.has_role(uid,role)] or ['customer']
        if path == '/api/location' and method == 'POST':
            from miniapp.geocoding import reverse
            lat,lon=data.get('latitude'),data.get('longitude')
            if any(type(v) not in (int,float) or not math.isfinite(v) for v in (lat,lon)) or not -90<=lat<=90 or not -180<=lon<=180:
                raise APIError(400,'Локация жарамсыз.')
            return reverse(lat,lon)
        if path == '/api/me' and method == 'GET':
            profile = s.user(uid)
            active_cards = get_active_cards(s.db)
            primary_card = active_cards[0] if active_cards else {'network':'HUMO','number':CARD_NUMBER,'owner':CARD_OWNER}
            return {'user':{'id':uid,'name':profile['full_name'] if profile else user.get('first_name',''), 'phone':profile['phone'] if profile else ''},'roles':roles, 'language':profile['language'] if profile else None,
                'slots':WINDOWS,'bottles':list(WATER_OPTIONS),'demo':self.demo,
                'pricing':{'minimum':MIN_LITERS,'rate':WATER_RATE,'bottles':BOTTLE_PRICES},
                'card':{'number':primary_card['number'],'owner':primary_card['owner'],'network':primary_card['network']},
                'cards':active_cards,'telephony':telephony_status(),'purchased':s.bottle_progress(uid)}
        if path == '/api/cards' and method == 'GET':
            return {'cards': get_all_cards(s.db) if 'admin' in roles else get_active_cards(s.db)}
        if path == '/api/cards' and method == 'POST':
            if 'admin' not in roles: raise APIError(403, 'Тек админ ушын.')
            try:
                card = upsert_payment_card(
                    s.db,
                    data.get('network', ''),
                    data.get('number', ''),
                    data.get('owner', ''),
                    bool(data.get('active', True)),
                )
            except ValueError as exc:
                raise APIError(400, str(exc))
            return {'ok': True, 'card': card, 'cards': get_all_cards(s.db)}
        if path == '/api/stats' and method == 'GET':
            if 'admin' not in roles: raise APIError(403, 'Тек админ ушын.')
            return summary_stats(s)
        if path == '/api/courier/reactivate' and method == 'POST':
            if 'courier' not in roles: raise APIError(403, 'Тек жеткериўши ушын.')
            return s.reactivate_courier(uid)
        if path == '/api/couriers' and method == 'POST':
            if 'admin' not in roles: raise APIError(403, 'Тек админ ушын.')
            raw_phone = text(data, 'phone', 7, 25)
            found = s.find_user_by_phone(raw_phone)
            if not found:
                saved = s.add_pending_courier(raw_phone, uid)
                if not saved:
                    raise APIError(400, 'Телефон нөмирин тексериңиз.')
                return {'ok': True, 'pending': True, 'phone': saved}
            s.add_role(found['user_id'], 'courier')
            s.cancel_draft(found['user_id'])
            return {'ok': True, 'pending': False, 'courier': {
                'user_id': found['user_id'],
                'name': found['full_name'] or 'Курьер',
                'phone': found['phone'] or raw_phone,
            }}
        if path == '/api/couriers/search' and method == 'GET':
            if 'admin' not in roles: raise APIError(403, 'Тек админ ушын.')
            found = s.find_user_by_phone(query.get('phone', ''))
            if not found:
                return {'user': None}
            return {'user': {
                'user_id': found['user_id'],
                'name': found['full_name'] or '',
                'phone': found['phone'] or '',
                'is_courier': s.has_role(found['user_id'], 'courier'),
            }}
        reactivate_match = re.fullmatch(r'/api/couriers/([1-9][0-9]{0,17})/reactivate', path)
        if method == 'POST' and reactivate_match:
            if 'admin' not in roles: raise APIError(403, 'Тек админ ушын.')
            result = s.reactivate_courier(int(reactivate_match[1]))
            if not result['ok']:
                raise APIError(404, result['error'])
            return result
        if path == '/api/orders' and method == 'GET':
            view = query.get('view','customer')
            if view not in roles: raise APIError(403,'Рухсат жоқ.')
            where, params = ('o.user_id=?',(uid,)) if view=='customer' else ('(d.courier_id=? OR (d.order_id IS NULL AND (n.courier=? OR (n.courier IS NULL AND c.order_id IS NULL AND NOT EXISTS(SELECT 1 FROM courier_offers f WHERE f.order_id=o.id AND f.uid!=?) AND NOT EXISTS(SELECT 1 FROM offer_cooldowns cd WHERE cd.order_id=o.id AND cd.uid=? AND cd.until>?)))))',(uid,uid,uid,uid,time.time())) if view=='courier' else ('1=1',())
            limit_clause = 'LIMIT 100' if view == 'customer' else ''
            rows = s.db.execute(f'''SELECT o.*, d.courier_id,d.state AS delivery_state,d.assigned_at,d.arrived_at,
                d.live_until,d.tracking_stopped,d.latitude AS courier_latitude,d.longitude AS courier_longitude,d.updated_at AS courier_updated_at,
                h.done AS delivered_at,u.full_name AS courier_name,u.phone AS courier_phone,i.item_liters,i.item_quantity,i.total_bottles,i.handled_count,
                n.courier AS nominee,c.reason,p.bottle_count,p.water_cost,p.bottle_cost,CASE WHEN c.order_id IS NOT NULL THEN 0 WHEN h.done IS NOT NULL THEN COALESCE(a.quantity,0)
                WHEN p.bottle_count>0 THEN (p.bottle_count+(COALESCE((
                    SELECT SUM(pp.bottle_count) FROM orders prev JOIN handoffs hh ON hh.order_id=prev.id
                    JOIN order_prices pp ON pp.order_id=prev.id WHERE prev.user_id=o.user_id),0)%5))/5
                ELSE 0 END AS pumps FROM orders o
                LEFT JOIN order_nominees n ON n.order_id=o.id LEFT JOIN order_cancellations c ON c.order_id=o.id
                LEFT JOIN order_prices p ON p.order_id=o.id LEFT JOIN pump_awards a ON a.order_id=o.id
                LEFT JOIN deliveries d ON o.id=d.order_id LEFT JOIN handoffs h ON o.id=h.order_id
                LEFT JOIN users u ON u.user_id=d.courier_id LEFT JOIN miniapp_items i ON i.order_id=o.id
                WHERE {where} ORDER BY o.id DESC {limit_clause}''',params).fetchall()
            orders=[self.public_order(row) for row in rows]
            if view=='courier':
                for order in orders:
                    if order['courier_id'] is None and order['nominee']!=uid:
                        order.update(full_name='',delivery_address='',latitude=None,longitude=None)
            return {'orders':orders,'purchased':s.bottle_progress(uid) if view=='customer' else None}
        if path == '/api/couriers' and method=='GET':
            if 'admin' not in roles: raise APIError(403,'Рухсат жоқ.')
            rows=s.db.execute("""WITH points AS (
                SELECT uid,lat,lon,observed FROM loads WHERE expiry>? AND observed>=?
                UNION ALL SELECT courier_id,latitude,longitude,updated_at FROM deliveries
                WHERE tracking_stopped=0 AND live_until>? AND updated_at>=? AND state!='arrived'
            ), latest AS (SELECT *,ROW_NUMBER() OVER(PARTITION BY uid ORDER BY observed DESC) AS pos FROM points),
            active_trips AS (
                SELECT d.courier_id, MIN(d.order_id) AS active_order_id
                FROM deliveries d
                WHERE d.state!='arrived' AND d.order_id NOT IN (SELECT order_id FROM order_cancellations)
                GROUP BY d.courier_id
            )
            SELECT r.user_id,COALESCE(u.full_name,'Курьер') AS name,COALESCE(u.phone,'') AS phone,
                   l.lat,l.lon,l.observed,a.active_order_id,
                   CASE WHEN a.active_order_id IS NOT NULL THEN 'busy' ELSE 'free' END AS status
            FROM staff_roles r LEFT JOIN users u ON u.user_id=r.user_id
            LEFT JOIN latest l ON l.uid=r.user_id AND l.pos=1
            LEFT JOIN active_trips a ON a.courier_id=r.user_id
            WHERE r.role='courier' ORDER BY name""",
            (time.time(),time.time()-120,time.time(),time.time()-120))
            return {'couriers':[dict(row) for row in rows]}
        if path == '/api/orders' and method=='POST':
            if 'customer' not in roles: raise APIError(403, 'Хызметкерлерге қарыйдар сыпатында буйыртпа бериўге рухсат жоқ.')
            clean = checkout(data)
            digest = hashlib.sha256(json.dumps(clean,sort_keys=True).encode()).hexdigest()
            with s.db:
                s.db.execute('BEGIN IMMEDIATE')
                old=s.db.execute('SELECT * FROM miniapp_requests WHERE user_id=? AND request_id=?',(uid,clean['request_id'])).fetchone()
                if old:
                    if old['digest'] != digest and not ('bottle_count' not in data and old['digest']==hashlib.sha256(json.dumps({k:v for k,v in clean.items() if k!='bottle_count'},sort_keys=True).encode()).hexdigest()): raise APIError(409,'Буйыртпа кілти басқа мағлыўмат пенен қолланылған.')
                    return {'id':old['order_id'],'duplicate':True}
                now=time.time()
                source=-int(hashlib.sha256((str(uid)+clean['request_id']).encode()).hexdigest()[:15],16)-1
                pair = clean.get('new_bottles')
                own_note = f" ({clean['own_container']})" if clean.get('own_container') else ''
                water_option = WATER_OPTIONS[clean['bottle']] + (own_note if clean['bottle'] == 0 else '')
                if pair is not None:
                    own_liters = max(0, clean['liters'] - sum(pair) * 20)
                    parts = []
                    if own_liters > 0:
                        parts.append(f"{WATER_OPTIONS[0]}{own_note}")
                    parts.extend(f'{WATER_OPTIONS[i]} × {n}' for i,n in enumerate(pair,1) if n)
                    if parts:
                        water_option = ' · '.join(parts)
                cursor=s.db.execute('''INSERT INTO orders(user_id,chat_id,full_name,username,phone,latitude,longitude,
                    delivery_address,created_at,source_message_id,water_option,liters,slot,payment_method)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',(uid,uid,clean['name'],user.get('username'),clean['phone'],
                    clean['latitude'],clean['longitude'],clean['address'],now,source,water_option,
                    str(clean['liters']*clean['quantity']),clean['slot'],clean['payment']))
                oid=cursor.lastrowid
                if pair is not None:
                    own_liters = max(0, clean['liters'] - sum(pair) * 20)
                    water_cost = own_liters * WATER_RATE
                    bottle_cost = sum(n*price for n,price in zip(pair,BOTTLE_PRICES[1:]))
                    s.db.execute('INSERT INTO order_prices VALUES(?,?,?,?)',(oid,sum(pair),water_cost,bottle_cost))
                else:
                    s.save_price(oid,clean["liters"]*clean["quantity"],clean["bottle"],clean["bottle_count"])
                s._upsert_user(user_id=uid,chat_id=uid,full_name=clean['name'],username=user.get('username'),phone=clean['phone'],now=now)
                s.db.execute('INSERT INTO miniapp_requests VALUES(?,?,?,?)',(uid,clean['request_id'],digest,oid))
                s.db.execute('INSERT INTO miniapp_items(order_id,item_liters,item_quantity,total_bottles,handled_count) VALUES(?,?,?,?,?)',(oid,clean['liters'],clean['quantity'],clean.get('total_bottles'),pair[0] if pair is not None else None))
                s.db.executemany('INSERT INTO outbox(order_id,kind) VALUES(?,?)',[(oid,'admin_order'),(oid,'customer_receipt')])
                s.db.execute("INSERT OR IGNORE INTO staff_notices(order_id,user_id) SELECT ?,user_id FROM staff_roles WHERE role='admin'",(oid,))
            return {'id':oid}
        match=re.fullmatch(r'/api/orders/([1-9][0-9]{0,11})/(accept|skip|assign|depart|arrive|deliver|payment|cancel)',path)
        if method=='POST' and match:
            oid,action=int(match[1]),match[2]
            order=s.order(oid); trip=s.delivery(oid)
            if not order: raise APIError(404,'Буйыртпа табылмады.')
            admin='admin' in roles
            courier='courier' in roles and trip and trip['courier_id']==uid
            if action in ('accept','skip') and 'courier' not in roles: raise APIError(403,'Буйыртпаны жеткериўши қабыл етеди.')
            if s.cancelled(oid): raise APIError(409,'Буйыртпа бийкар етилген.')
            if action=='assign' and not admin: raise APIError(403,'Тек админ ушын.')
            if action=='cancel':
                reason=text(data,'reason',1,500)
                if not s.cancel_order(oid,uid,admin,reason):
                    raise APIError(409 if admin or courier else 403,'Буйыртпаны бийкар етиў мүмкин емес.')
                return {'ok':True}
            if action in ('depart','arrive','deliver') and not courier: raise APIError(403,'Бул жеткериў сизге тийисли емес.')
            if action=='payment': raise APIError(403,'Рухсат жоқ.')
            if action=='accept': ok=s.claim_order(oid,uid)
            elif action=='skip':
                with s.db:
                    s.db.execute("DELETE FROM courier_offers WHERE order_id=? AND uid=?",(oid,uid))
                    s.db.execute("INSERT OR REPLACE INTO offer_cooldowns VALUES(?,?,?)",(oid,uid,time.time()+300))
                ok=True
            elif action=='assign':
                cid=data.get('courier_id')
                if type(cid) is not int or not s.has_role(cid,'courier'): raise APIError(400,'Курьерди таңлаңыз.')
                ok=s.admin_assign_order(oid,cid,uid)
            elif action=='depart':
                with s.db:
                    ok=s.db.execute("UPDATE deliveries SET state='en_route' WHERE order_id=? AND courier_id=? AND state='assigned' AND order_id NOT IN (SELECT order_id FROM order_cancellations)",(oid,uid)).rowcount>0
                    if ok:
                        s.db.execute("INSERT OR IGNORE INTO courier_bulletins(order_id,recipient_id,kind) VALUES(?,?,'share_live')",(oid,uid))
            elif action=='arrive': ok=s.mark_arrived(oid,uid)
            elif action=='deliver':
                if order['payment_method']=='card' and not order['payment_verified_by']:
                    raise APIError(409,'Төлемди админ тастыйықлаўы керек.')
                if trip['state']!='arrived': raise APIError(409,'Алды менен жетип барғаныңызды белгилең.')
                with s.db: ok=s.db.execute('INSERT OR IGNORE INTO handoffs VALUES(?,?)',(oid,time.time())).rowcount>0
            if not ok: raise APIError(409,'Буйыртпа жағдайы өзгерген. Дизимди жаңалаңыз.')
            return {'ok':True}
        raise APIError(404,'Табылмады.')

    @staticmethod
    def public_order(row):
        state='cancelled' if row['reason'] else 'delivered' if row['delivered_at'] else row['delivery_state'] or row['status']
        return {key:row[key] for key in ('nominee','reason','water_cost','bottle_cost','bottle_count','pumps','id','full_name','phone','latitude','longitude','delivery_address','liters','item_liters','item_quantity','total_bottles','handled_count','water_option','slot','payment_method','payment_verified_by','created_at','accepted_at','assigned_at','arrived_at','delivered_at','courier_id','courier_name','courier_phone','live_until','tracking_stopped','courier_latitude','courier_longitude','courier_updated_at')} | {'state':state}

class ThreadServer(ThreadingMixIn, WSGIServer): daemon_threads=True
class QuietHandler(WSGIRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(15)
    def log_message(self,format,*args): pass  # initData and personal information never go to access logs.

def demo_settings():
    import tempfile
    path=Path(tempfile.mkdtemp(prefix='aral-miniapp-demo-'))/'demo.sqlite3'
    settings=Settings(token='demo-only',admin_id=1002,database_path=path)
    app=MiniApp(settings,demo=True)
    s=app.connection()
    for uid,name in [(1001,'Әзиз'),(1002,'Администратор'),(1003,'Руслан Әлиев')]:
        s.track_user(user_id=uid,chat_id=uid,full_name=name,username=None)
    s.add_role(1003,'courier')
    for i in range(3):
        result=app.api(s,{'id':1001},'POST','/api/orders',{},dict(name='Әзиз',phone='+998901234567',liters=20,quantity=i+1,bottle=0,slot='now',payment='cash',address='Нөкис, Бердақ көшеси, 12-үй',request_id=f'demo-order-seed-{i}'))
        if i>0: s.accept(result['id'],1002)
        if i==2: s.assign_delivery(result['id'],1003)
    s.close()
    return app

def main():
    parser=argparse.ArgumentParser(); parser.add_argument('--demo',action='store_true'); parser.add_argument('--port',type=int,default=int(os.environ.get('PORT','8080'))); parser.add_argument('--host',default='127.0.0.1'); args=parser.parse_args()
    if args.demo and args.host not in ('127.0.0.1','localhost'): parser.error('Demo binds to loopback only.')
    app=demo_settings() if args.demo else MiniApp(load_settings())
    print(f'Mini App: http://{args.host}:{args.port}'+(' · isolated demo' if args.demo else ''),flush=True)
    with make_server(args.host,args.port,app,server_class=ThreadServer,handler_class=QuietHandler) as server: server.serve_forever()
if __name__=='__main__': main()
