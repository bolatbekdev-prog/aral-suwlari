import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from openpyxl import load_workbook
from database import Store
from reports import workbook, next_start, period_start
from routing import LOCAL


class WaterRouteTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(Path(directory.name)/'test.db')
        self.addCleanup(self.store.close)
        self.store.track_user(user_id=10,chat_id=10,full_name='=Courier',username=None)
        self.store.add_role(10,'courier')
        self.store.refill(10,650000)
        self.now = time.time()
        with self.store.db:
            self.store.db.execute('UPDATE loads SET lat=42,lon=59,accuracy=15,observed=?,expiry=?,source=3,seq=5',
                                  (self.now,self.now+900))

    def order(self,uid,lat,liters,slot=None):
        s=self.store
        s.begin_draft(uid)
        s.set_location(uid,lat,59)
        s.save_checkout_phone(uid,'12345',1)
        s.set_liters(uid,str(liters))
        with s.db:
            s.db.execute('UPDATE drafts SET slot=? WHERE user_id=?',(slot,uid))
        order=s.submit(user_id=uid,chat_id=uid,full_name='Test',username=None,phone='12345',source_message_id=1)
        s.accept(order['id'],99)
        return order['id']

    def confirm_next(self):
        offer=self.store.db.execute("SELECT * FROM courier_offers").fetchone()
        self.assertIsNotNone(offer)
        self.assertTrue(self.store.confirm_offer(offer))
        self.store.dispatch_waiting()

    def test_nearby_insert_capacity_and_live_map(self):
        far=self.order(1,42.03,250)
        near=self.order(2,42.01,300)
        overflow=self.order(3,42.04,150)
        self.store.dispatch_waiting()
        self.confirm_next()
        self.confirm_next()
        self.assertEqual([o['id'] for o in self.store.route(10)],[near,far])
        self.assertIsNone(self.store.delivery(overflow))
        self.assertEqual(self.store.delivery(near)['source_message_id'],3)
        self.assertFalse(self.store.refill(10,500000))
        self.assertEqual(self.store.db.execute('SELECT available_ml FROM loads').fetchone()[0],100000)

    def test_presence_and_completed_report_scope(self):
        order=self.order(1,42.01,'18.5','home')
        self.store.dispatch_waiting()
        self.assertIsNone(self.store.delivery(order))
        with self.store.db:
            self.store.db.execute('INSERT INTO presence VALUES(?,?,?,?,?)',(order,self.now,self.now+60,1,4))
        self.store.dispatch_waiting()
        self.confirm_next()
        self.store.mark_arrived(order,10)
        with self.store.db:
            self.store.db.execute('INSERT INTO handoffs VALUES(?,?)',(order,self.now))
        day=datetime.fromtimestamp(self.now,LOCAL).replace(hour=0,minute=0,second=0,microsecond=0)
        for uid,count in ((None,1),(10,1),(12,0)):
            book=load_workbook(workbook(self.store,uid,day,day+timedelta(days=1)),data_only=False)
            self.assertEqual(book['Улыўма'].cell(book['Улыўма'].max_row,3).value,count)
            if count:
                self.assertEqual(book['Буйыртпалар']['F2'].value,'Нақ пул')
                self.assertEqual(book['Буйыртпалар']['C2'].data_type,'s')
        dec=day.replace(year=2026,month=12,day=31)
        self.assertEqual(next_start(period_start(dec,'oy'),'oy').date().isoformat(),'2027-01-01')

    def test_prior_day_scheduled_order_is_dispatched_without_stale_presence(self):
        order = self.order(1,42.01,20,'evening')
        with self.store.db:
            self.store.db.execute('UPDATE orders SET created_at=? WHERE id=?',(time.time()-86400,order))
        with patch('routing.in_window', return_value=False):
            self.store.dispatch_waiting()
            offer=self.store.db.execute('SELECT * FROM courier_offers WHERE order_id=?',(order,)).fetchone()
            self.assertIsNotNone(offer)
            self.assertTrue(self.store.confirm_offer(offer))
        self.assertEqual(self.store.delivery(order)['courier_id'],10)
