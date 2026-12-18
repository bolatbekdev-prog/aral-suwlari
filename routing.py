"""Water loads, checkout timing and GPS-based dispatch."""
import math
import time
from decimal import Decimal
from datetime import datetime, timedelta, timezone

LOCAL = timezone(timedelta(hours=5))
WINDOWS = {"now": "Ҳәзир", "afternoon": "Түстен кейин (13:00–18:00)",
           "evening": "Кеште (18:00–22:00)", "home": "Үйге келгенимде"}


WATER_OPTIONS = ("💧 Өз ыдысыма қуйып бериң", "🫙 Тутқалы баклашка менен", "🫙 Тутқасыз баклашка менен")
LEGACY_WATER_OPTIONS = {
    "💧 Óz ıdısıma quyıp beriń": WATER_OPTIONS[0],
    "🫙 Tutqalı baklashka menen": WATER_OPTIONS[1],
    "🫙 Tutqasız baklashka menen": WATER_OPTIONS[2],
}


def water_label(value):
    return LEGACY_WATER_OPTIONS.get(value, value) or ""


def distance_meters(lat1, lon1, lat2, lon2):
    lat1, lat2 = math.radians(lat1), math.radians(lat2)
    term = math.sin((lat2-lat1)/2)**2 + math.cos(lat1)*math.cos(lat2)*math.sin(math.radians(lon2-lon1)/2)**2
    return 12742000 * math.asin(math.sqrt(min(1, max(0, term))))


def in_window(slot, now):
    hour = datetime.fromtimestamp(now, LOCAL).hour
    return slot in ('now', 'home') or (slot == 'afternoon' and 13 <= hour < 18) or (slot == 'evening' and 18 <= hour < 22)


def order_is_from_prior_day(created_at, now):
    """Avoid stranding an order when its requested delivery day has passed."""
    return datetime.fromtimestamp(created_at, LOCAL).date() < datetime.fromtimestamp(now, LOCAL).date()


class RouteStore:
    def init_routes(self):
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS water_reservations(order_id INTEGER PRIMARY KEY, ml INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS loads(uid INTEGER PRIMARY KEY, available_ml INTEGER NOT NULL,
                lat REAL, lon REAL, accuracy REAL, observed REAL, expiry REAL, source INTEGER, seq INTEGER);
            CREATE TABLE IF NOT EXISTS courier_offers(
                id INTEGER PRIMARY KEY AUTOINCREMENT, order_id INTEGER NOT NULL UNIQUE REFERENCES orders(id),
                uid INTEGER NOT NULL UNIQUE, expires REAL NOT NULL, sent INTEGER NOT NULL DEFAULT 0,
                retry REAL NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS offer_cooldowns(order_id INTEGER, uid INTEGER, until REAL,
                PRIMARY KEY(order_id,uid));
            CREATE TABLE IF NOT EXISTS presence(order_id INTEGER PRIMARY KEY REFERENCES orders(id),
                observed REAL, expiry REAL, source INTEGER, seq INTEGER);
            CREATE TABLE IF NOT EXISTS route_messages(uid INTEGER PRIMARY KEY, sequence TEXT, retry REAL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS ready_messages(order_id INTEGER PRIMARY KEY, retry REAL DEFAULT 0, sent INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS handoffs(order_id INTEGER PRIMARY KEY REFERENCES deliveries(order_id), done REAL);
            CREATE TABLE IF NOT EXISTS report_cursor(uid INTEGER, scope TEXT, period TEXT, start TEXT,
                PRIMARY KEY(uid,scope,period));
            DROP INDEX IF EXISTS deliveries_active_courier;
            DROP TRIGGER IF EXISTS single_stop_without_load;
            CREATE TRIGGER single_stop_without_load BEFORE INSERT ON deliveries
            WHEN NOT EXISTS (SELECT 1 FROM loads WHERE uid=NEW.courier_id)
                AND EXISTS (SELECT 1 FROM deliveries WHERE courier_id=NEW.courier_id AND state!='arrived' AND order_id NOT IN (SELECT order_id FROM order_cancellations))
            BEGIN SELECT RAISE(ABORT,'Active single-order delivery'); END;
            CREATE INDEX IF NOT EXISTS courier_stops ON deliveries(courier_id,state);
        """)

    def route(self, uid):
        rows = list(self.db.execute("""SELECT o.*,d.assigned_at FROM active_orders o JOIN deliveries d ON o.id=d.order_id
            WHERE courier_id=? AND state!='arrived' ORDER BY o.id""", (uid,)))
        load = self.db.execute("SELECT * FROM loads WHERE uid=?", (uid,)).fetchone()
        point = (load['lat'], load['lon']) if load and load['lat'] is not None else None
        ordered = []
        while rows:
            stop = min(rows, key=lambda r: distance_meters(*point,r['latitude'],r['longitude'])
                       if point and r['latitude'] is not None else math.inf)
            ordered.append(stop)
            rows.remove(stop)
            if stop['latitude'] is not None:
                point = stop['latitude'], stop['longitude']
        return ordered

    def refill(self, uid, ml):
        reserved = sum(int(Decimal(r['liters'] or '0') * 1000) for r in self.route(uid))
        if ml < reserved:
            return False
        with self.db:
            self.db.execute("""INSERT INTO loads(uid,available_ml) VALUES(?,?)
                ON CONFLICT(uid) DO UPDATE SET available_ml=excluded.available_ml""",(uid,ml-reserved))
        return True

    def dispatch_routes(self):
        now = time.time()
        with self.db:
            self.db.execute("DELETE FROM offer_cooldowns WHERE until<=?",(now,))
            self.db.execute("""INSERT OR REPLACE INTO offer_cooldowns SELECT order_id,uid,? FROM courier_offers
                WHERE expires<=?""",(now+180,now))
            self.db.execute("""DELETE FROM courier_offers WHERE expires<=? OR NOT EXISTS
                (SELECT 1 FROM staff_roles WHERE user_id=uid AND role='courier')""",(now,))
        orders = self.db.execute("""SELECT o.* FROM active_orders o LEFT JOIN deliveries d ON d.order_id=o.id
            WHERE d.order_id IS NULL AND NOT EXISTS(SELECT 1 FROM courier_offers WHERE order_id=o.id) ORDER BY o.id""").fetchall()
        positions = self.db.execute("""SELECT l.* FROM loads l JOIN staff_roles r ON r.user_id=l.uid
            WHERE role='courier' AND observed>=? AND expiry>?""",(now-120,now)).fetchall()
        def nearest(order):
            if order["latitude"] is None:
                return math.inf
            return min((distance_meters(p["lat"],p["lon"],order["latitude"],order["longitude"])
                        for p in positions if p["uid"]!=order["user_id"] and
                        p["available_ml"]>=int(Decimal(order["liters"] or "0")*1000)),default=math.inf)
        for o in sorted(orders,key=nearest):
            slot = o['slot'] or 'now'
            prior_day = order_is_from_prior_day(o['created_at'],now)
            if not prior_day and not in_window(slot,now):
                continue
            if slot != 'now' and not prior_day and not self.db.execute(
                    "SELECT 1 FROM presence WHERE order_id=? AND observed>=? AND expiry>?",
                    (o['id'],now-120,now)).fetchone():
                continue
            ml = int(Decimal(o['liters'] or '0') * 1000)
            candidates = []
            nominee = self.db.execute('SELECT courier FROM order_nominees WHERE order_id=?',(o['id'],)).fetchone()
            for uid in ([nominee[0]] if nominee else self.staff_ids('courier')):
                if uid == o['user_id'] or not self.user(uid):
                    continue
                if self.db.execute("""SELECT 1 FROM courier_offers WHERE uid=?
                        UNION ALL SELECT 1 FROM offer_cooldowns WHERE uid=? AND order_id=?""",(uid,uid,o["id"])).fetchone():
                    continue
                load = self.db.execute("SELECT * FROM loads WHERE uid=?", (uid,)).fetchone()
                busy = self.active_delivery(uid)
                if load:
                    if not ml or ml > load['available_ml']:
                        continue
                    if (load['observed'] or 0)<now-120 or (load['expiry'] or 0)<=now:
                        if not busy:
                            candidates.append((1,load['observed'] or 0,0,uid))
                        continue
                    if o['latitude'] is None and busy:
                        continue
                    detour = dist = math.inf
                    if o['latitude'] is not None:
                        target = (o['latitude'],o['longitude'])
                        prev = (load['lat'],load['lon'])
                        detour = dist = distance_meters(*prev,*target)
                        for stop in self.route(uid):
                            if stop['latitude'] is None:
                                continue
                            end = (stop['latitude'],stop['longitude'])
                            detour = min(detour, distance_meters(*prev,*target)+distance_meters(*target,*end)-distance_meters(*prev,*end),
                                         distance_meters(*end,*target))
                            prev = end
                    if busy and detour > 3000:
                        continue
                    candidates.append((0,detour,dist,uid))
                elif not busy:
                    last = self.db.execute("SELECT MAX(assigned_at) FROM deliveries WHERE courier_id=?",(uid,)).fetchone()[0]
                    if ml <= 650000:
                        candidates.append((1,last or 0,0,uid))
            if candidates:
                uid = min(candidates)[-1]
                with self.db:
                    self.db.execute("INSERT OR IGNORE INTO courier_offers(order_id,uid,expires) VALUES(?,?,?)",
                                    (o["id"],uid,now+3153600000))

    def dismiss_offer(self,offer):
        with self.db:
            self.db.execute("DELETE FROM courier_offers WHERE id=?",(offer["id"],))
            self.db.execute("INSERT OR REPLACE INTO offer_cooldowns VALUES(?,?,?)",
                            (offer["order_id"],offer["uid"],time.time()+300))

    def confirm_offer(self,offer):
        uid=offer["uid"]
        order=self.order(offer["order_id"])
        now=time.time()
        slot=order["slot"] or "now"
        prior_day = order_is_from_prior_day(order["created_at"],now)
        if slot!="now" and not prior_day and (not in_window(slot,now) or not self.db.execute(
                "SELECT 1 FROM presence WHERE order_id=? AND observed>=? AND expiry>?",
                (order["id"],now-120,now)).fetchone()):
            return False
        return self.assign_delivery(order["id"],uid,connect_chat=True,offer_id=offer["id"],
                                    route_ml=int(Decimal(order["liters"] or "0")*1000))
