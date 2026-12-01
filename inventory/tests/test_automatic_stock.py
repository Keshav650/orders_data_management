import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from core import connect,save_product,save_listing,post_stock,snapshot
from marketplace_stock import AutomaticStock,configure_automation,automation_status


class AutomaticStockTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name);self.path=self.root/'stock.sqlite3';self.db=connect(self.path)
        self.pid=save_product(self.db,dict(sku='A',name='A',unit='piece'))
        post_stock(self.db,dict(kind='opening',reference='OPEN',request_id='OPEN',occurred_on='2026-01-01',items=[dict(product_id=self.pid,quantity=20,unit_cost='100')]))
        self.lid=save_listing(self.db,dict(account_id='meesho-main',seller_sku='pack of 2',components=[dict(product_id=self.pid,units=2)]))
        folder=self.root/'meesho/data';folder.mkdir(parents=True);self.source=sqlite3.connect(folder/'meesho.sqlite3')
        self.source.executescript('CREATE TABLE order_events(fingerprint TEXT,sub_order_id TEXT,sku TEXT,quantity INTEGER,status TEXT,order_date TEXT); CREATE TABLE order_current(sub_order_id TEXT,fingerprint TEXT);')
        self.worker=AutomaticStock(self.path,self.root)
        configure_automation(self.db,dict(enabled=True,start_on='2026-01-01'))
    def tearDown(self):self.source.close();self.db.close();self.temp.cleanup()
    def order(self,key='ORDER',status='PENDING',qty=1,when='2026-01-02',sku='Pack of 2'):
        self.source.execute('DELETE FROM order_events WHERE sub_order_id=?',(key,));self.source.execute('DELETE FROM order_current WHERE sub_order_id=?',(key,))
        self.source.execute('INSERT INTO order_events VALUES (?,?,?,?,?,?)',(key,key,sku,qty,status,when));self.source.execute('INSERT INTO order_current VALUES (?,?)',(key,key));self.source.commit()
    def run_sync(self,on='2026-01-03'):
        with patch('marketplace_stock.today',return_value=on):return self.worker.run()
    def balance(self):return snapshot(self.db)['products'][0]
    def test_pending_shipped_and_repeated_imports_need_no_manual_review(self):
        self.order(qty=2,status='READY_TO_SHIP');self.assertEqual(self.run_sync()['changed'],1)
        self.assertEqual((self.balance()['sellable'],self.balance()['reserved']),(20,4))
        self.order(status='SHIPPED',qty=2);self.assertEqual(self.run_sync()['changed'],1)
        self.assertEqual((self.balance()['sellable'],self.balance()['reserved']),(16,0))
        self.assertEqual(self.run_sync()['changed'],0)
        payload=json.loads(self.db.execute("SELECT payload FROM business_events WHERE kind='market_dispatch'").fetchone()[0])
        self.assertEqual(payload['source']['date_basis'],'status observed date');self.assertEqual(payload['source']['observed_on'],'2026-01-03')
        self.assertEqual(self.db.execute('SELECT closed_on FROM reservations').fetchone()[0],'2026-01-03')
    def test_pending_cancelled_releases_without_deducting(self):
        self.order();self.run_sync();self.order(status='CANCELLED');self.run_sync('2026-01-04')
        self.assertEqual((self.balance()['sellable'],self.balance()['reserved']),(20,0))
        self.assertEqual(self.run_sync('2026-01-04')['changed'],0)
    def test_already_posted_manual_sync_is_not_deducted_again(self):
        from marketplace_stock import apply
        self.order(status='SHIPPED')
        apply(self.db,self.root,dict(since='2026-01-01',items=[dict(key='meesho-main:ORDER',occurred_on='2026-01-02')]))
        self.assertEqual(self.run_sync()['changed'],0);self.assertEqual(self.balance()['sellable'],18)
    def test_shortage_and_changed_source_quantities_are_exceptions(self):
        self.order(qty=11,status='SHIPPED');result=self.run_sync()
        self.assertEqual(result['changed'],0);self.assertTrue(result['exceptions']);self.assertEqual(self.balance()['sellable'],20)
        self.order(qty=1);self.run_sync();self.order(qty=2)
        self.assertTrue(any('changed' in e['reason'] for e in self.run_sync()['exceptions']));self.assertEqual(self.balance()['reserved'],2)
    def test_returns_without_dispatch_evidence_do_not_move_stock(self):
        self.order(status='RTO');result=self.run_sync();self.assertTrue(result['exceptions']);self.assertEqual(self.balance()['sellable'],20)
        self.order(status='SHIPPED');self.run_sync();self.order(status='RETURN');self.assertEqual(self.run_sync()['exceptions'],[])
        self.assertEqual(self.balance()['sellable'],18)
    def test_cutover_reviews_old_orders_in_batch_and_freezes_bundle_cost(self):
        from marketplace_stock import configure_cutover,cutover_queue,review_cutover
        from marketplace_costs import inventory_costs
        self.order(key='HISTORICAL',status='SHIPPED',when='2026-01-01')
        self.order(key='OPENING',status='SHIPPED')
        self.order(key='LATER',status='SHIPPED')
        self.order(key='NEW',status='SHIPPED',qty=2,when='2026-01-03')
        with patch('marketplace_stock.today',return_value='2026-01-03'):
            configure_cutover(self.db,{'cutover_on':'2026-01-03'})
            keys={'meesho-main:'+key for key in ('OPENING','LATER','NEW')}
            self.assertEqual(self.worker.run(only_keys=keys)['changed'],1)
            self.assertEqual(self.balance()['sellable'],16)
            self.assertEqual({r['item'] for r in cutover_queue(self.db,self.root)['rows']},{'OPENING','LATER'})
            source_path=self.root/'meesho/data/meesho.sqlite3'
            with patch('marketplace_costs.database',side_effect={'inventory':self.path,'meesho':source_path}.__getitem__),patch('marketplace_costs.read_accounts',return_value=[
                {'id':'meesho-main','path':source_path}
            ]):
                lookup=inventory_costs(self.source,'meesho','2026-01-03')
                self.assertIsNone(lookup('HISTORICAL','2026-01-01','SHIPPED'))
                self.assertIsNone(lookup('LATER','2026-01-02','SHIPPED'))
                self.assertEqual(lookup('NEW','2026-01-03','SHIPPED',quantity=2)['total'],40000)
                review_cutover(self.db,self.root,dict(items=['meesho-main:OPENING'],decision='opening'))
                review_cutover(self.db,self.root,dict(items=['meesho-main:LATER'],decision='dispatch',dispatch_on='2026-01-03'))
                self.assertEqual(self.worker.run(only_keys=keys)['changed'],1)
                self.assertEqual(self.worker.run(only_keys=keys)['changed'],0)
                post_stock(self.db,dict(kind='receipt',request_id='new-price',occurred_on='2026-01-04',
                                        items=[dict(product_id=self.pid,quantity=2,unit_cost='200')]))
                lookup=inventory_costs(self.source,'meesho','2026-01-04')
                self.assertIsNone(lookup('OPENING','2026-01-02','SHIPPED'))
                self.assertEqual(lookup('LATER','2026-01-02','SHIPPED')['total'],20000)
                self.assertEqual(lookup('NEW','2026-01-03','SHIPPED')['total'],40000)
            self.assertEqual(self.balance()['sellable'],16)
    def test_cutover_uses_flipkart_dispatch_date_even_for_old_orders(self):
        from marketplace_stock import configure_cutover,cutover_queue
        folder=self.root/'flipkart/data';folder.mkdir(parents=True)
        with closing(sqlite3.connect(folder/'flipkart.sqlite3')) as source,source:
            source.execute('CREATE TABLE fk_orders(item_id TEXT,order_id TEXT,sku TEXT,quantity INTEGER,status TEXT,ordered_on TEXT,dispatched_on TEXT)')
            source.executemany('INSERT INTO fk_orders VALUES (?,?,?,?,?,?,?)',[
                ('BEFORE','OD1','FK-SKU',1,'SHIPPED','2026-01-01','2026-01-02'),
                ('AFTER','OD2','FK-SKU',1,'READY_TO_SHIP','2026-01-01','2026-01-03'),
                ('READY','OD3','FK-SKU',1,'READY_TO_SHIP','2026-01-03','')])
        save_listing(self.db,dict(account_id='flipkart-main',seller_sku='FK-SKU',components=[dict(product_id=self.pid,units=1)]))
        with patch('marketplace_stock.today',return_value='2026-01-02'):
            configure_cutover(self.db,{'cutover_on':'2026-01-03'})
            self.assertEqual(automation_status(self.db)['active_cutover'],'')
        with patch('marketplace_stock.today',return_value='2026-01-04'):
            keys={'flipkart-main:BEFORE','flipkart-main:AFTER','flipkart-main:READY'}
            self.assertEqual(self.worker.run(only_keys=keys)['changed'],2)
            self.assertEqual(self.worker.run(only_keys=keys)['changed'],0)
            self.assertFalse(cutover_queue(self.db,self.root)['rows'])
        rows=self.db.execute("SELECT closed_on,reference FROM reservations WHERE account_id='flipkart-main' ORDER BY reference")
        self.assertEqual([tuple(r) for r in rows],[('2026-01-03','MARKET:flipkart-main:AFTER'),(None,'MARKET:flipkart-main:READY')])
        self.assertEqual((self.balance()['sellable'],self.balance()['reserved']),(19,1))
    def test_cutoff_pause_and_new_mapping_never_replay_old_history(self):
        self.order(when='2025-12-31',status='SHIPPED');self.assertEqual(self.run_sync()['changed'],0)
        self.order(status='SHIPPED');configure_automation(self.db,dict(enabled=False,start_on='2026-01-01'))
        self.assertFalse(self.run_sync()['enabled']);self.assertEqual(self.balance()['sellable'],20)
        configure_automation(self.db,dict(enabled=True,start_on='2026-01-01'))
        save_listing(self.db,dict(account_id='meesho-main',seller_sku='new listing',components=[dict(product_id=self.pid,units=1)]))
        self.order(key='OLD',sku='New Listing',when='2026-01-02',status='SHIPPED');self.run_sync()
        self.assertEqual(self.balance()['sellable'],18)
        self.order(key='NEW',sku='New Listing',when='2026-01-03',status='SHIPPED');self.run_sync()
        self.assertEqual(self.balance()['sellable'],17)
        self.assertTrue(automation_status(self.db)['enabled'])
    def test_amazon_dispatch_matches_unique_sku_ignoring_case(self):
        folder=self.root/'amazon/data';folder.mkdir(parents=True)
        with closing(sqlite3.connect(folder/'amazon.sqlite3')) as source,source:
            source.execute('CREATE TABLE orders(order_item_id,amazon_order_id,sku,quantity,order_status,purchase_date,fulfillment_channel,fulfilled_by)')
            source.execute("INSERT INTO orders VALUES ('item','order','BRUSH-X',1,'SHIPPED','2026-01-03','Merchant','Merchant')")
        save_listing(self.db,dict(account_id='amazon-main',seller_sku='brush-x',components=[dict(product_id=self.pid,units=1)]))
        self.assertEqual(self.run_sync()['changed'],1)
        self.assertEqual(self.run_sync()['changed'],0)
        self.assertEqual(self.balance()['sellable'],19)

    def test_amazon_fulfilled_and_corrected_flipkart_orders_require_evidence(self):
        folder=self.root/'amazon/data';folder.mkdir(parents=True)
        source=sqlite3.connect(folder/'amazon.sqlite3')
        try:
            source.execute('CREATE TABLE orders(order_item_id TEXT,amazon_order_id TEXT,sku TEXT,quantity INTEGER,order_status TEXT,purchase_date TEXT,fulfillment_channel TEXT,fulfilled_by TEXT)')
            source.execute("INSERT INTO orders VALUES ('FBA','FBA','FBA-SKU',1,'SHIPPED','2026-01-02','AFN','Amazon')");source.commit()
        finally:source.close()
        save_listing(self.db,dict(account_id='amazon-main',seller_sku='FBA-SKU',components=[dict(product_id=self.pid,units=1)]))
        folder=self.root/'flipkart/data';folder.mkdir(parents=True)
        source=sqlite3.connect(folder/'flipkart.sqlite3')
        try:
            source.execute('CREATE TABLE fk_orders(item_id TEXT,order_id TEXT,sku TEXT,quantity INTEGER,status TEXT,ordered_on TEXT,dispatched_on TEXT)')
            source.execute('CREATE TABLE fk_status_corrections(item_id TEXT,effective_on TEXT)')
            source.execute("INSERT INTO fk_orders VALUES ('CORRECTED','CORRECTED','FK-SKU',1,'SHIPPED','2026-01-03','2026-01-03')")
            source.execute("INSERT INTO fk_status_corrections VALUES ('CORRECTED','2026-01-03')");source.commit()
        finally:source.close()
        save_listing(self.db,dict(account_id='flipkart-main',seller_sku='FK-SKU',components=[dict(product_id=self.pid,units=1)]))
        result=self.run_sync();self.assertEqual(result['changed'],0);self.assertEqual(len(result['exceptions']),1)
        # Newly discovered mapping cutoff is Jan 3, so the Jan 2 FBA order was
        # excluded. A same-day FBA order must be flagged rather than deducted.
        source=sqlite3.connect(self.root/'amazon/data/amazon.sqlite3')
        try:source.execute("UPDATE orders SET purchase_date='2026-01-03'");source.commit()
        finally:source.close()
        result=self.run_sync();self.assertEqual(len(result['exceptions']),2);self.assertEqual(self.balance()['sellable'],20)


if __name__=='__main__':unittest.main()
