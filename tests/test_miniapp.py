"""Mini App API security and bot-store interoperability; no Telegram/network calls."""
import hashlib
import hmac
import io
import json
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlencode

from config import Settings
from miniapp.server import MiniApp


class MiniAppTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.settings = Settings(token='test-token', admin_id=2, database_path=Path(self.tmp.name)/'test.sqlite3')
        self.app = MiniApp(self.settings)
        s = self.app.connection()
        for uid in (1,2,3,4):
            s.track_user(user_id=uid, chat_id=uid, full_name=f'User {uid}', username=None)
        s.add_role(3,'courier')
        s.add_role(4,'courier')
        s.close()
        self.order = dict(name='Test user', phone='+998901234567', address='Nukus test 12',
                          liters=19, quantity=2, bottle=0, slot='now', payment='card',
                          request_id='test-request-00001')

    def signed(self, uid=1, age=0):
        data = dict(auth_date=str(int(time.time())-age),user=json.dumps({'id':uid,'first_name':'Test'}))
        secret=hmac.new(b'WebAppData',self.settings.token.encode(),hashlib.sha256).digest()
        data['hash']=hmac.new(secret,'\n'.join(f'{k}={v}' for k,v in sorted(data.items())).encode(),hashlib.sha256).hexdigest()
        return urlencode(data)

    def call(self,path,body=None,uid=1,auth=None,extra=None):
        path,_,query=path.partition('?')
        raw=json.dumps(body).encode() if body is not None else b''
        env={'PATH_INFO':path,'QUERY_STRING':query,'REQUEST_METHOD':'POST' if body is not None else 'GET',
             'HTTP_AUTHORIZATION':'tma '+(auth if auth is not None else self.signed(uid)),
             'CONTENT_LENGTH':str(len(raw)),'CONTENT_TYPE':'application/json','wsgi.input':io.BytesIO(raw)}
        env.update(extra or {})
        response=[]
        content=b''.join(self.app(env,lambda status,headers:response.append(status)))
        return int(response[0].split()[0]),json.loads(content)

    def create(self):
        code,result=self.call('/api/orders',self.order)
        self.assertEqual(code,200,result)
        return result['id']

    def test_exchange_and_partial_bottle_purchase(self):
        # User 1 was entered by hand in setUp and has no recorded bottle purchases.
        for index, (liters, total, option, new, expected) in enumerate([
            (20, 1, 0, 0, 8000), (40, 2, 0, 0, 16000), (60, 3, 0, 0, 24000),
            (60, 3, 1, 1, 84000), (60, 3, 2, 2, 104000), (25, 2, 0, 0, 10000),
        ]):
            request = dict(self.order, liters=liters, quantity=1, total_bottles=total,
                           bottle=option, bottle_count=new, request_id=f'exchange-request-{index}')
            code, result = self.call('/api/orders', request)
            self.assertEqual(code, 200, result)
            self.assertTrue(self.call('/api/orders', request)[1]['duplicate'])
            row = next(o for o in self.call('/api/orders')[1]['orders'] if o['id']==result['id'])
            self.assertEqual((row['total_bottles'], row['bottle_count']), (total, new))
            self.assertEqual(row['water_cost'] + row['bottle_cost'], expected)
        self.assertEqual(self.call('/api/orders', dict(request, bottle=2, bottle_count=3))[0], 400)

    def test_independent_water_and_new_bottles(self):
        for index, (liters, pair, total) in enumerate([
            (60, [0, 0], 24000), (20, [1, 0], 68000),
            (20, [0, 1], 48000), (20, [2, 1], 168000),
        ]):
            body = dict(self.order, liters=liters, quantity=1, new_bottles=pair,
                        request_id=f'mixed-bottles-{index:04}')
            code, result = self.call('/api/orders', body)
            self.assertEqual(code, 200, result)
            self.assertTrue(self.call('/api/orders', body)[1]['duplicate'])
            row = next(o for o in self.call('/api/orders')[1]['orders'] if o['id']==result['id'])
            self.assertEqual((row['handled_count'], row['bottle_count']), (pair[0], sum(pair)))
            self.assertEqual(row['water_cost'] + row['bottle_cost'], total)
        self.assertEqual(self.call('/api/orders', dict(body,new_bottles=[-1,2]))[0], 400)

    def test_staff_order_lists_include_older_backlog_beyond_customer_history_page(self):
        first = None
        for index in range(101):
            request = dict(self.order, request_id=f'backlog-order-{index:05}')
            code, result = self.call('/api/orders', request)
            self.assertEqual(code, 200, result)
            if first is None:
                first = result['id']
        admin_ids = {row['id'] for row in self.call('/api/orders?view=admin', uid=2)[1]['orders']}
        courier_ids = {row['id'] for row in self.call('/api/orders?view=courier', uid=3)[1]['orders']}
        customer_ids = {row['id'] for row in self.call('/api/orders?view=customer', uid=1)[1]['orders']}
        self.assertIn(first, admin_ids)
        self.assertIn(first, courier_ids)
        self.assertNotIn(first, customer_ids)

    def test_prices_loyalty_and_reasoned_cancellation(self):
        def place(sequence,liters,bottle,count):
            request=dict(self.order,payment="cash",request_id=f'purchase-{sequence:012}',liters=liters,quantity=1,
                         bottle=bottle,bottle_count=count)
            code,data=self.call('/api/orders',request)
            self.assertEqual(code,200,data)
            return data['id']
        def records():
            return {r['id']:r for r in self.call('/api/orders')[1]['orders']}
        def action(oid,action,uid,body=None):
            return self.call(f'/api/orders/{oid}/{action}',body or {},uid=uid)[0]
        self.assertEqual(self.call('/api/orders',dict(self.order,liters=19,quantity=1))[0],400)
        first=place(1,20,2,1)
        self.assertEqual(records()[first]['water_cost']+records()[first]['bottle_cost'],48000)
        for a in ('accept','arrive','deliver'): self.assertEqual(action(first,a,3),200)
        second=place(2,80,1,4)
        self.assertEqual(records()[second]['bottle_cost'],240000)
        self.assertEqual(records()[second]['pumps'],1)
        for a in ('accept','arrive','deliver'): self.assertEqual(action(second,a,3),200)
        self.assertEqual(action(second,'deliver',3),409)
        self.assertEqual(self.call('/api/me')[1]['purchased'],5)
        third=place(3,21,0,0)
        self.assertEqual(records()[third]['bottle_cost'],0)
        self.assertEqual(records()[third]['water_cost'],8400)
        self.assertEqual(action(third,'assign',2,{'courier_id':4}),200)
        self.assertEqual(action(third,'accept',3),409)
        self.assertEqual(action(third,'accept',4),200)
        self.assertEqual(action(third,'cancel',3,{'reason':'reason'}),403)
        self.assertEqual(action(third,'cancel',4,{'reason':'  '}),400)
        self.assertEqual(action(third,'cancel',4,{'reason':'Клиент перенёс заказ'}),200)
        self.assertEqual(records()[third]['reason'],'Клиент перенёс заказ')
        self.assertEqual(records()[third]['state'],'cancelled')
        for a in ('accept','arrive','deliver','payment'): self.assertEqual(action(third,a,4),409)
        self.assertEqual(self.call('/api/me')[1]['purchased'],5)
        fourth=place(4,40,2,2)
        self.assertEqual(action(fourth,'cancel',2,{'reason':'Дубликат'}),200)
        self.assertEqual(action(second,'cancel',2,{'reason':'late'}),409)

    def test_admin_only_fresh_courier_positions(self):
        s=self.app.connection()
        with s.db:
            s.db.execute('INSERT INTO loads(uid,available_ml,lat,lon,observed,expiry) VALUES(3,650000,42,59,?,?)',
                         (time.time(),time.time()+60))
        self.assertEqual(self.call('/api/couriers',uid=3)[0],403)
        def position():
            return next(c for c in self.call('/api/couriers',uid=2)[1]['couriers'] if c['user_id']==3)['lat']
        self.assertEqual(position(),42)
        with s.db: s.db.execute('UPDATE loads SET expiry=1')
        self.assertIsNone(position())
        s.close()

    def test_coordinates_replace_required_street_address(self):
        params=dict(self.order, address='', latitude=42.46, longitude=59.61)
        self.assertEqual(self.call('/api/orders',dict(params, longitude=None))[0],400)
        self.assertEqual(self.call('/api/orders',dict(params, latitude=None,longitude=None))[0],400)
        status,result=self.call('/api/orders',params)
        self.assertEqual(status,200)
        _,data=self.call('/api/orders')
        order=data['orders'][0]
        self.assertEqual((order['latitude'],order['longitude']),(42.46,59.61))
        self.assertIn('42.460000',order['delivery_address'])

    def test_healthz_checks_database(self):
        status, result = self.call('/healthz')
        self.assertEqual(status, 200)
        self.assertEqual(result, {'ok': True, 'database': 'ok'})

    def test_customer_sees_live_courier_location_only_on_owned_order(self):
        oid = self.create()
        endpoint = f'/api/orders/{oid}'
        self.assertEqual(self.call(endpoint + '/assign', {'courier_id': 3}, uid=2)[0], 200)
        self.assertEqual(self.call(endpoint + '/accept', {}, uid=3)[0], 200)
        self.assertEqual(self.call(endpoint + '/depart', {}, uid=4)[0], 403)
        self.assertEqual(self.call(endpoint + '/depart', {}, uid=3)[0], 200)
        s = self.app.connection()
        try:
            point_time = time.time()
            self.assertIsNotNone(s.db.execute(
                "SELECT 1 FROM courier_bulletins WHERE order_id=? AND recipient_id=3 AND kind='share_live'",
                (oid,)).fetchone())
            self.assertTrue(s.record_location(oid,3,latitude=42.46,longitude=59.61,accuracy=10,
                updated_at=point_time,source_message_id=10,live_until=point_time+900,update_id=50))
            s.track_user(user_id=5, chat_id=5, full_name='Other customer', username=None)
        finally:
            s.close()

        orders = self.call('/api/orders?view=customer', uid=1)[1]['orders']
        tracked = next(order for order in orders if order['id'] == oid)
        self.assertEqual((tracked['courier_latitude'], tracked['courier_longitude']), (42.46, 59.61))
        self.assertEqual(tracked['courier_updated_at'], point_time)
        self.assertEqual(self.call('/api/orders?view=customer', uid=5)[1]['orders'], [])

    def test_auth_rejects_forgery_expiry_and_demo_role_in_production(self):
        for auth in ('',self.signed().replace('Test','Hacked'),self.signed(age=3602),self.signed(age=-60)):
            self.assertEqual(self.call('/api/me',auth=auth)[0],401)
        self.assertEqual(self.call('/api/orders?view=admin',extra={'HTTP_X_DEMO_ROLE':'admin'})[0],403)
        self.assertEqual(self.call('/api/me')[1]['roles'],['customer'])

    def test_duplicate_submission_atomic_outbox_and_payload_conflict(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            results=list(pool.map(lambda _:self.call('/api/orders',self.order),range(4)))
        self.assertTrue(all(code==200 for code,_ in results),results)
        self.assertEqual(len({r['id'] for _,r in results}),1)
        self.assertEqual(self.call('/api/orders',{**self.order,'quantity':3})[0],409)
        s=self.app.connection()
        self.addCleanup(s.close)
        self.assertEqual(s.db.execute('SELECT COUNT(*) FROM orders').fetchone()[0],1)
        self.assertEqual(s.db.execute('SELECT COUNT(*) FROM outbox').fetchone()[0],2)
        self.assertEqual(s.db.execute('SELECT COUNT(*) FROM staff_notices').fetchone()[0],1)
        self.assertEqual(s.order(results[0][1]['id'])['liters'],'38')

    def test_full_delivery_flow_and_ownership(self):
        oid=self.create()
        endpoint=f'/api/orders/{oid}'
        self.assertEqual(len(self.call('/api/orders?view=courier',uid=4)[1]['orders']),1)
        self.assertEqual(self.call('/api/orders?view=admin')[0],403)
        self.assertEqual(self.call(endpoint+'/accept',{})[0],403)
        self.assertEqual(self.call(endpoint+'/accept',{},uid=2)[0],403)
        self.assertEqual(self.call(endpoint+'/accept',{},uid=3)[0],200)
        self.assertEqual(self.call(endpoint+'/depart',{},uid=4)[0],403)
        self.assertEqual(self.call(endpoint+'/deliver',{},uid=3)[0],409)
        for action in ('depart','arrive'):
            self.assertEqual(self.call(endpoint+'/'+action,{},uid=3)[0],200,action)
        self.assertEqual(self.call(endpoint+'/deliver',{},uid=3)[0],409)
        self.assertEqual(self.call(endpoint+'/payment',{},uid=3)[0],403)
        s=self.app.connection()
        with s.db: s.db.execute("UPDATE orders SET payment_verified_by=2 WHERE id=?",(oid,))
        s.close()
        self.assertEqual(self.call(endpoint+'/deliver',{},uid=3)[0],200)
        record=self.call('/api/orders')[1]['orders'][0]
        self.assertEqual(record['state'],'delivered')
        self.assertEqual((record['item_liters'],record['item_quantity']),(19,2))
        self.assertEqual(record['payment_verified_by'],2)
        self.assertEqual(self.call(endpoint+'/deliver',{},uid=3)[0],409)

    def test_staff_cannot_be_customers(self):
        for uid in (2,3,4):
            self.assertNotIn('customer',self.call('/api/me',uid=uid)[1]['roles'])
            self.assertEqual(self.call('/api/orders',self.order,uid=uid)[0],403)
            self.assertEqual(self.call('/api/orders?view=customer',uid=uid)[0],403)
        self.assertEqual(self.call('/api/orders?view=courier',uid=1)[0],403)

    def test_concurrent_courier_claim_has_one_winner_and_notifications(self):
        oid=self.create()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda uid:self.call(f'/api/orders/{oid}/accept',{},uid=uid),(3,4)))
        self.assertEqual(sorted(code for code,_ in results),[200,409])
        s=self.app.connection()
        self.addCleanup(s.close)
        self.assertEqual(s.db.execute('SELECT COUNT(*) FROM deliveries WHERE order_id=?',(oid,)).fetchone()[0],1)
        self.assertEqual(s.db.execute("SELECT COUNT(*) FROM courier_bulletins WHERE kind='claimed' AND order_id=?",(oid,)).fetchone()[0],2)

    def test_bad_checkout_does_not_create_orders(self):
        for override in ({'liters':-19},{'quantity':True},{'quantity':11},{'phone':'123'},
                         {'latitude':45,'longitude':None},{'latitude':float('nan'),'longitude':60},
                         {'slot':'invalid'},{'address':'a'},{'bottle':4}):
            self.assertEqual(self.call('/api/orders',{**self.order,**override})[0],400,override)
        self.assertEqual(self.call('/api/orders')[1]['orders'],[])

    def test_customer_cannot_read_staff_or_mutate_other_orders(self):
        oid=self.create()
        self.assertEqual(self.call('/api/couriers')[0],403)
        for action in ('assign','depart','arrive','deliver','payment'):
            self.assertEqual(self.call(f'/api/orders/{oid}/{action}',{},uid=4)[0],403)


if __name__=='__main__': unittest.main()
