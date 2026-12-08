import json
import base64
import sqlite3
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from urllib.request import build_opener,ProxyHandler,Request
from urllib.error import HTTPError
from unittest.mock import patch
from core import connect,save_product,save_listing,post_stock,snapshot,export_stock,marketplace_candidates,sync_accounts
from selling_accounts import Accounts
from backups import Backups
from app import make_server

class StockTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.path=Path(self.temp.name)/'stock.sqlite3';self.db=connect(self.path)
        self.a=save_product(self.db,dict(sku='A',name='Product A',unit='set',reorder_level=2))
        self.b=save_product(self.db,dict(sku='B',name='Product B',unit='piece'))
    def tearDown(self):self.db.close();self.temp.cleanup()
    def post(self,kind='opening',pid=None,qty=10,when='2026-01-01',**extra):
        value=dict(kind=kind,items=[dict(product_id=pid or self.a,quantity=qty)],occurred_on=when,reference=str(uuid.uuid4()),request_id=str(uuid.uuid4()),notes='Test reason')|extra
        return post_stock(self.db,value)
    def row(self,pid=None,on=None):return next(p for p in snapshot(self.db,on)['products'] if p['id']==(pid or self.a))
    def listing(self,account='flipkart-main',sku='BUNDLE',components=None):return save_listing(self.db,dict(account_id=account,seller_sku=sku,title='Bundle',components=components or [dict(product_id=self.a,units=2),dict(product_id=self.b,units=1)]))
    def test_shared_bundle_consumption(self):
        self.post(qty=10);self.post(pid=self.b,qty=3)
        lid=self.listing();self.assertEqual(snapshot(self.db)['listings'][0]['can_fulfil'],3)
        self.post(kind='dispatch',listing_id=lid,quantity=2)
        self.assertEqual(self.row()['sellable'],6);self.assertEqual(self.row(self.b)['sellable'],1)
    def test_bundle_shortage_rolls_back_all_components(self):
        self.post(qty=10);self.post(pid=self.b,qty=1);lid=self.listing()
        with self.assertRaises(ValueError):self.post(kind='dispatch',listing_id=lid,quantity=2)
        self.assertEqual(self.row()['sellable'],10);self.assertEqual(self.row(self.b)['sellable'],1)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM documents').fetchone()[0],2)
    def test_different_accounts_can_reuse_listing_sku(self):
        one=self.listing();two=self.listing(account='amazon-main')
        self.assertNotEqual(one,two);self.assertEqual(len(snapshot(self.db)['listings']),2)
    def test_marketplace_accounts_sync_without_merging_skus_or_stock(self):
        root=Path(self.temp.name)/'panels';path=root/'amazon/data/amazon.sqlite3';path.parent.mkdir(parents=True)
        def initialize(p):
            db=sqlite3.connect(p);db.execute('CREATE TABLE products(sku TEXT,display_sku TEXT)');db.execute("INSERT INTO products VALUES ('A','A')");db.commit();db.close()
        initialize(path);registry=Accounts(path,'amazon');second=registry.create('Second business',initialize)
        rows=marketplace_candidates(root)['rows'];self.assertEqual(len(rows),2);self.assertEqual(len({r['account_id'] for r in rows}),2)
        sync_accounts(self.db,root)
        self.assertTrue(any(a['id']==second['id'] for a in snapshot(self.db)['accounts']))
        self.listing(account=second['id']);self.post(qty=5)
        self.assertEqual(self.row()['sellable'],5)
    def test_duplicate_request_does_not_double_stock(self):
        value=dict(kind='opening',items=[dict(product_id=self.a,quantity=10)],occurred_on='2026-01-01',reference='COUNT1',request_id='retry-1')
        first=post_stock(self.db,value);second=post_stock(self.db,value)
        self.assertEqual(first['id'],second['id']);self.assertTrue(second['duplicate']);self.assertEqual(self.row()['sellable'],10)
        with self.assertRaises(ValueError):post_stock(self.db,value|dict(notes='Different payload'))
    def test_duplicate_business_reference_does_not_double_receipt(self):
        self.post(kind='receipt',reference='INV1')
        with self.assertRaises(ValueError):self.post(kind='receipt',reference='INV1')
        self.assertEqual(self.row()['sellable'],10)
    def test_damage_and_writeoff_are_separate_buckets(self):
        self.post();self.post(kind='damage',qty=3,when='2026-01-02')
        self.assertEqual((self.row()['sellable'],self.row()['damaged']),(7,3))
        self.post(kind='writeoff',items=[dict(product_id=self.a,quantity=2,bucket='damaged')],when='2026-01-03')
        self.assertEqual((self.row()['sellable'],self.row()['damaged']),(7,1))
    def test_damaged_adjustment_does_not_increase_sellable_or_listing_availability(self):
        self.post(qty=10)
        listing=self.listing(components=[dict(product_id=self.a,units=1)])
        for date,quantity,damaged in [('2026-01-02',2,2),('2026-01-03',-1,1)]:
            self.post(kind='adjustment',when=date,items=[dict(product_id=self.a,quantity=quantity,bucket='damaged')])
            row=self.row()
            self.assertEqual((row['sellable'],row['available'],row['damaged']),(10,10,damaged))
            listing_row=next(item for item in snapshot(self.db)['listings'] if item['id']==listing)
            self.assertEqual(listing_row['can_fulfil'],10)
    def test_backdated_shortage_rejected_even_when_current_stock_sufficient(self):
        self.post(when='2026-01-10')
        with self.assertRaises(ValueError):self.post(kind='adjustment',qty=-1,when='2026-01-05')
        self.assertEqual(self.row()['sellable'],10)
    def test_as_of_stock(self):
        self.post();self.post(kind='receipt',qty=5,when='2026-01-10')
        self.assertEqual(self.row(on='2026-01-09')['sellable'],10)
        self.assertEqual(self.row()['sellable'],15)
    def test_opening_counts_both_conditions_and_cannot_repeat(self):
        self.post(items=[dict(product_id=self.a,quantity=10),dict(product_id=self.a,quantity=2,bucket='damaged')])
        self.assertEqual((self.row()['sellable'],self.row()['damaged']),(10,2))
        with self.assertRaises(ValueError):self.post()
    def test_mapping_changes_do_not_rewrite_old_dispatch(self):
        self.post();self.post(pid=self.b)
        lid=self.listing();self.post(kind='dispatch',listing_id=lid,quantity=1)
        self.listing(components=[dict(product_id=self.a,units=3)])
        self.assertEqual(self.row()['sellable'],8);self.assertEqual(self.row(self.b)['sellable'],9)
        dispatch=next(d for d in snapshot(self.db)['documents'] if d['kind']=='dispatch')
        self.assertEqual(len(dispatch['payload']['components']),2)
    def test_reversal_preserves_document_and_prevents_double_reverse(self):
        self.post();damage=self.post(kind='damage',qty=2,when='2026-01-02')
        self.post(kind='reversal',reversal_of=damage['id'],when='2026-01-03')
        self.assertEqual((self.row()['sellable'],self.row()['damaged']),(10,0))
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM documents').fetchone()[0],3)
        with self.assertRaises(ValueError):self.post(kind='reversal',reversal_of=damage['id'],when='2026-01-04')
    def test_cannot_reverse_consumed_receipt(self):
        opening=self.post();self.post(kind='adjustment',qty=-5,when='2026-01-02')
        with self.assertRaises(ValueError):self.post(kind='reversal',reversal_of=opening['id'],when='2026-01-03')
        self.assertEqual(self.row()['sellable'],5)
    def test_invalid_quantities_future_dates_and_units(self):
        for qty in (0,1.5,-1):
            with self.subTest(qty=qty),self.assertRaises(ValueError):self.post(qty=qty)
        with self.assertRaises(ValueError):self.post(when='2999-01-01')
        self.post()
        with self.assertRaises(ValueError):save_product(self.db,dict(id=self.a,sku='A',name='A',unit='box'))
    def test_return_received_adds_stock_only_once_by_reference(self):
        self.post(kind='return',qty=1,reference='RI1')
        self.assertEqual(self.row()['sellable'],1)
        with self.assertRaises(ValueError):self.post(kind='return',qty=1,reference='RI1')
    def test_return_uses_last_weighted_average_after_stock_is_depleted(self):
        self.post(items=[dict(product_id=self.a,quantity=2,unit_cost='10')])
        self.post(kind='receipt',when='2026-01-02',
                  items=[dict(product_id=self.a,quantity=1,unit_cost='40')])
        self.post(kind='writeoff',qty=3,when='2026-01-03')
        returned=self.post(kind='return',qty=2,when='2026-01-04')
        override=self.post(kind='return',when='2026-01-05',
                           items=[dict(product_id=self.a,quantity=1,unit_cost='25')])
        for doc,cost in ((returned,4000),(override,2500)):
            saved=self.db.execute('SELECT total_cost FROM stock_costs WHERE document_id=?',(doc['id'],)).fetchone()
            self.assertEqual(saved[0],cost)
    def test_valuation_costs_a_saved_return_when_earlier_stock_cost_becomes_available(self):
        from business import valuation

        self.post(kind='return',qty=2,when='2026-01-03')
        self.post(kind='receipt',when='2026-01-04',
                  items=[dict(product_id=self.a,quantity=1,unit_cost='40')])
        def product():
            return next(row for row in valuation(self.db,'2026-01-04')['products']
                        if row['id']==self.a)
        self.assertEqual(product()['unknown_units'],2)
        self.post(kind='receipt',when='2026-01-01',
                  items=[dict(product_id=self.a,quantity=1,unit_cost='10')])
        self.assertTrue(product()['complete'])
        self.assertEqual(product()['value'],7000)
    def test_backup_can_be_restored_and_stock_matches(self):
        self.post(qty=8);self.post(kind='damage',qty=2,when='2026-01-02')
        directory=Path(self.temp.name)/'backups';b=Backups(self.path,directory);status=b.create()
        self.assertTrue(status['ok']);self.assertFalse(status['remote_sync_verified'])
        restored=connect(directory/status['file'])
        try:
            self.assertEqual(snapshot(restored)['products'],snapshot(self.db)['products'])
            self.assertEqual(len(snapshot(restored)['documents']),2)
        finally:restored.close()
    def test_backup_failure_does_not_claim_success(self):
        block=Path(self.temp.name)/'block';block.write_text('not a directory')
        b=Backups(self.path,block);self.assertFalse(b.create()['ok'])
    def test_export_neutralizes_formulas(self):
        save_product(self.db,dict(sku='=CMD',name='+SUM(1)',unit='piece'))
        exported=export_stock(self.db).decode('utf-8-sig');self.assertIn("'=CMD",exported);self.assertIn("'+SUM(1)",exported)
    def test_concurrent_writers_cannot_oversell(self):
        self.post(qty=1);barrier=threading.Barrier(2);results=[]
        def worker():
            db=connect(self.path)
            try:
                barrier.wait();post_stock(db,dict(kind='adjustment',items=[dict(product_id=self.a,quantity=-1)],occurred_on='2026-01-02',reference=str(uuid.uuid4()),request_id=str(uuid.uuid4()),notes='Concurrent deduction'));results.append('saved')
            except ValueError:results.append('short')
            finally:db.close()
        threads=[threading.Thread(target=worker) for _ in range(2)]
        for t in threads:t.start()
        for t in threads:t.join(10)
        self.assertCountEqual(results,['saved','short']);self.assertEqual(self.row()['sellable'],0)

class HttpTests(unittest.TestCase):
    def test_workspace_endpoints_and_write_protection(self):
        with tempfile.TemporaryDirectory() as temp:
            server=make_server(Path(temp)/'stock.sqlite3',0,Path(temp)/'backups')
            thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            h=build_opener(ProxyHandler({}));url=f'http://127.0.0.1:{server.server_port}'
            def post(path,value,token=None,origin=None):
                headers={'Content-Type':'application/json'}
                if token:headers['X-Inventory-Token']=token
                if origin:headers['Origin']=origin
                return h.open(Request(url+path,data=json.dumps(value).encode(),headers=headers),timeout=15)
            try:
                meta=json.load(h.open(url+'/api/meta'));token=meta['token']
                self.assertIn('data_root',meta)
                for path in ('/','/app.js','/business.js','/style.css','/api/stock','/api/business','/api/export','/api/backup/status'):
                    with h.open(url+path) as response:self.assertEqual(response.status,200)
                writer=connect(Path(temp)/'stock.sqlite3')
                try:
                    writer.execute('BEGIN IMMEDIATE')
                    for path in ('/api/stock','/api/business','/api/stock-sync'):
                        with h.open(url+path,timeout=5) as response:
                            self.assertEqual(response.status,200)
                finally:
                    writer.close()
                value=dict(sku='A',name='A',unit='piece')
                with self.assertRaises(HTTPError) as error:post('/api/product',value)
                self.assertEqual(error.exception.code,403);error.exception.close()
                with self.assertRaises(HTTPError) as error:post('/api/product',value,token,'https://example.com')
                self.assertEqual(error.exception.code,403);error.exception.close()
                with post('/api/product',value,token) as response:result=json.load(response)
                self.assertTrue(result['saved']);self.assertTrue(result['backup']['ok'])
                with patch('app.full_backup',return_value=dict(databases=8,verified=True,remote_sync_verified=False)):
                    with post('/api/backup/all',{},token) as response:self.assertEqual(json.load(response)['databases'],8)
                payload=dict(kind='opening',items=[dict(product_id=result['id'],quantity=5)],reference='COUNT',occurred_on='2026-01-01',request_id='HTTP1')
                with post('/api/movement',payload,token) as response:self.assertTrue(json.load(response)['saved'])
                self.assertEqual(json.load(h.open(url+'/api/stock'))['products'][0]['sellable'],5)
                with self.assertRaises(HTTPError) as error:post('/api/business',dict(action='supplier'))
                self.assertEqual(error.exception.code,403);error.exception.close()
                supplier=dict(action='supplier',name='HTTP Supplier',request_id='HTTP-S',reference='SUP1',occurred_on='2026-01-01')
                with post('/api/business',supplier,token) as response:self.assertTrue(json.load(response)['saved'])
                business=json.load(h.open(url+'/api/business'));self.assertEqual(business['suppliers'][0]['name'],'HTTP Supplier')
                csv=base64.b64encode(b'sku,quantity,rate\nA,2,10\n').decode()
                with post('/api/bill/preview',dict(filename='bill.csv',attachment=csv),token) as response:self.assertEqual(json.load(response)['items'][0]['quantity'],'2')
                with patch('app.marketplace_stock.apply',return_value=dict(results=[{'key':'posted'}],saved=1)):
                    with post('/api/marketplace/apply',dict(since='2026-01-01',items=[{'key':'posted'}]),token) as response:
                        value=json.load(response);self.assertEqual(value['saved'],1);self.assertEqual(value['results'][0]['key'],'posted')
                self.assertFalse(json.load(h.open(url+'/api/stock-sync'))['enabled'])
            finally:
                server.backup_stop.set();server.shutdown();server.server_close();thread.join();server.backup_thread.join(10)

if __name__=='__main__':unittest.main()
