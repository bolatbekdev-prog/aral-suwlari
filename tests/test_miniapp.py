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

    def test_auth_rejects_forgery_expiry_and_demo_role_in_production(self):
        for auth in ('',self.signed().replace('Test','Hacked'),self.signed(age=3602),self.signed(age=-60)):
            self.assertEqual(self.call('/api/me',auth=auth)[0],401)
        self.assertEqual(self.call('/api/orders?view=admin',extra={'HTTP_X_DEMO_ROLE':'admin'})[0],403)
        self.assertEqual(self.call('/api/me')[1]['roles'],['customer'])

    def test_me_carries_prices_card_and_bottle_counter_for_checkout(self):
        code, me = self.call('/api/me')
        self.assertEqual(code, 200, me)
        self.assertEqual(set(me), {'user', 'roles', 'slots', 'bottles', 'language', 'demo',
                                   'pricing', 'card', 'purchased'})
        self.assertEqual(me['pricing'], {'minimum': 20, 'rate': 400, 'bottles': [0, 60000, 40000]})
        self.assertEqual(me['card'], {'number': '9860 0609 0486 2285', 'owner': 'Filatov Raxim'})
        self.assertEqual(me['purchased'], 0)

    def test_order_costs_follow_the_public_prices(self):
        order_id = self.create()
        code, listing = self.call('/api/orders?view=customer')
        self.assertEqual(code, 200, listing)
        self.assertIn('purchased', listing)
        order = listing['orders'][0]
        # 19 litres x 2 bottle-less deliveries at 400 sum per litre.
        self.assertEqual(order['water_cost'], 19 * 2 * 400)
        self.assertEqual(order['bottle_cost'], 0)
        self.assertEqual(order['id'], order_id)

    def test_me_returns_the_language_selected_in_the_bot(self):
        code, me = self.call('/api/me')
        self.assertEqual(code, 200, me)
        self.assertEqual(me['language'], 'kaa-Cyrl')
        s = self.app.connection()
        try:
            s.set_language(1, 'ru')
        finally:
            s.close()
        self.assertEqual(self.call('/api/me')[1]['language'], 'ru')

    def test_page_language_is_echoed_when_the_bot_has_no_choice_yet(self):
        self.assertEqual(self.call('/api/me', extra={'HTTP_ACCEPT_LANGUAGE': 'ru'})[1]['language'], 'ru')
        self.assertEqual(self.call('/api/me', extra={'HTTP_ACCEPT_LANGUAGE': 'ru-RU,ru;q=0.9'})[1]['language'], 'ru')
        self.assertEqual(self.call('/api/me',
                                   extra={'HTTP_ACCEPT_LANGUAGE': 'kaa-Cyrl'})[1]['language'], 'kaa-Cyrl')
        self.assertEqual(self.call('/api/me', extra={'HTTP_ACCEPT_LANGUAGE': 'en-US'})[1]['language'], 'kaa-Cyrl')
        s = self.app.connection()
        try:
            s.set_language(1, 'kaa-Cyrl')
        finally:
            s.close()
        self.assertEqual(self.call('/api/me', extra={'HTTP_ACCEPT_LANGUAGE': 'ru'})[1]['language'], 'kaa-Cyrl')

    def test_telegram_client_language_is_only_a_fallback(self):
        data = dict(auth_date=str(int(time.time())),
                    user=json.dumps({'id': 1, 'first_name': 'Test', 'language_code': 'ru-RU'}))
        secret = hmac.new(b'WebAppData', self.settings.token.encode(), hashlib.sha256).digest()
        data['hash'] = hmac.new(secret, '\n'.join(f'{k}={v}' for k, v in sorted(data.items())).encode(),
                                hashlib.sha256).hexdigest()
        auth = urlencode(data)
        self.assertEqual(self.call('/api/me', auth=auth)[1]['language'], 'ru')
        s = self.app.connection()
        try:
            s.set_language(1, 'kaa-Cyrl')
        finally:
            s.close()
        self.assertEqual(self.call('/api/me', auth=auth)[1]['language'], 'kaa-Cyrl')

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
        self.assertEqual(self.call('/api/orders?view=courier',uid=4)[1]['orders'],[])
        self.assertEqual(self.call('/api/orders?view=admin')[0],403)
        self.assertEqual(self.call(endpoint+'/accept',{})[0],403)
        self.assertEqual(self.call(endpoint+'/accept',{},uid=2)[0],200)
        self.assertEqual(self.call(endpoint+'/assign',{'courier_id':3},uid=2)[0],200)
        self.assertEqual(self.call(endpoint+'/depart',{},uid=4)[0],403)
        self.assertEqual(self.call(endpoint+'/deliver',{},uid=3)[0],409)
        for action in ('depart','arrive','deliver','payment'):
            self.assertEqual(self.call(endpoint+'/'+action,{},uid=3)[0],200,action)
        record=self.call('/api/orders')[1]['orders'][0]
        self.assertEqual(record['state'],'delivered')
        self.assertEqual((record['item_liters'],record['item_quantity']),(19,2))
        self.assertEqual(record['payment_verified_by'],3)
        self.assertEqual(self.call(endpoint+'/deliver',{},uid=3)[0],409)

    def test_staff_cannot_be_customers(self):
        for uid in (2,3,4):
            self.assertNotIn('customer',self.call('/api/me',uid=uid)[1]['roles'])
            self.assertEqual(self.call('/api/orders',self.order,uid=uid)[0],403)
            self.assertEqual(self.call('/api/orders?view=customer',uid=uid)[0],403)
        self.assertEqual(self.call('/api/orders?view=courier',uid=1)[0],403)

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
