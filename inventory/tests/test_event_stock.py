import sqlite3
import tempfile
import unittest
import subprocess
from unittest.mock import patch
from contextlib import closing
from pathlib import Path
from core import connect,save_product,save_listing,post_stock,snapshot
from marketplace_stock import configure_automation
from event_worker import drain
from stock_events import queue_orders,pending_jobs,dispatch


class StockEventTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name);self.stock_path=self.root/'inventory.sqlite3';self.stock=connect(self.stock_path)
        self.pid=save_product(self.stock,dict(sku='A',name='A',unit='piece'))
        post_stock(self.stock,dict(kind='opening',request_id='OPEN',reference='OPEN',occurred_on='2026-01-01',items=[dict(product_id=self.pid,quantity=10,unit_cost='100')]))
        self.map();configure_automation(self.stock,dict(enabled=True,start_on='2026-01-01'))
        path=self.root/'meesho/data/meesho.sqlite3';path.parent.mkdir(parents=True);self.source=sqlite3.connect(path)
        self.source.executescript('CREATE TABLE order_events(fingerprint TEXT,sub_order_id TEXT,sku TEXT,quantity INTEGER,status TEXT,order_date TEXT);CREATE TABLE order_current(sub_order_id TEXT,fingerprint TEXT);')
    def tearDown(self):self.source.close();self.stock.close();self.temp.cleanup()
    def map(self,sku='pack'):
        return save_listing(self.stock,dict(account_id='meesho-main',seller_sku=sku,components=[dict(product_id=self.pid,units=2)]))
    def order(self,key='ORDER',status='READY_TO_SHIP',quantity=1,sku='Pack',queued=True):
        with self.source:
            self.source.execute('DELETE FROM order_events WHERE sub_order_id=?',(key,));self.source.execute('DELETE FROM order_current WHERE sub_order_id=?',(key,))
            self.source.execute('INSERT INTO order_events VALUES (?,?,?,?,?,?)',(key,key,sku,quantity,status,'2026-01-02'))
            self.source.execute('INSERT INTO order_current VALUES (?,?)',(key,key))
            if queued:queue_orders(self.source,[key])
    def drain(self):return drain(self.root,self.stock_path,self.root/'backups')
    def balance(self):return snapshot(self.stock)['products'][0]
    def test_committed_import_updates_stock_without_stock_web_server(self):
        self.order();result=self.drain();self.assertEqual(result['state'],'updated');self.assertEqual(self.balance()['reserved'],2)
        self.order(status='SHIPPED');result=self.drain();self.assertEqual(result['changed'],1)
        self.assertEqual((self.balance()['sellable'],self.balance()['reserved']),(8,0))
        self.assertFalse(pending_jobs(self.source))
        self.order(status='SHIPPED');self.assertEqual(self.drain()['changed'],0);self.assertEqual(self.balance()['sellable'],8)
    def test_rolled_back_import_does_not_deliver_a_stock_task(self):
        try:
            with self.source:
                queue_orders(self.source,['ROLLED-BACK']);raise ValueError('Import failed')
        except ValueError:pass
        self.assertFalse(pending_jobs(self.source));self.assertEqual(self.drain()['changed'],0)
    def test_recovery_after_stock_commit_before_queue_ack_does_not_repeat(self):
        self.order(status='SHIPPED');self.drain()
        with self.source:self.source.execute("UPDATE stock_update_outbox SET state='pending',completed_at=NULL")
        self.assertEqual(self.drain()['changed'],0);self.assertEqual(self.balance()['sellable'],8)
        self.assertFalse(pending_jobs(self.source))
    def test_shortage_is_durable_and_receipt_allows_retry_without_reupload(self):
        self.order(status='SHIPPED',quantity=6);result=self.drain()
        self.assertEqual(result['state'],'partial');self.assertEqual(self.balance()['sellable'],10)
        self.assertTrue(pending_jobs(self.source))
        post_stock(self.stock,dict(kind='receipt',request_id='REC',reference='REC',occurred_on='2026-01-02',items=[dict(product_id=self.pid,quantity=5,unit_cost='100')]))
        self.assertEqual(self.drain()['state'],'updated');self.assertEqual(self.balance()['sellable'],3)
        self.assertFalse(pending_jobs(self.source))
    def test_mapping_change_retries_queued_order_without_reupload(self):
        self.order(status='SHIPPED',sku='New pack');self.assertEqual(self.drain()['state'],'partial')
        self.map('new pack');self.assertEqual(self.drain()['state'],'updated');self.assertEqual(self.balance()['sellable'],8)
    def test_only_orders_in_committed_tasks_are_processed(self):
        self.order(key='UNRELATED',status='SHIPPED',queued=False);self.order(key='CHANGED',status='SHIPPED')
        self.assertEqual(self.drain()['changed'],1);self.assertEqual(self.balance()['sellable'],8)
    def test_pause_and_missing_inventory_keep_tasks_pending(self):
        self.order(status='SHIPPED');configure_automation(self.stock,dict(enabled=False,start_on='2026-01-01'))
        self.assertEqual(self.drain()['state'],'paused');self.assertTrue(pending_jobs(self.source))
        self.assertEqual(drain(self.root,self.root/'missing.sqlite3')['state'],'pending')
        self.assertFalse((self.root/'missing.sqlite3').exists())
        configure_automation(self.stock,dict(enabled=True,start_on='2026-01-01'));self.assertEqual(self.drain()['changed'],1)
    def test_isolated_worker_subprocess_delivers_import(self):
        self.order(status='SHIPPED');result=dispatch(self.root,self.stock_path)
        self.assertEqual(result['state'],'updated',result);self.assertEqual(self.balance()['sellable'],8)
    def test_failed_delivery_preserves_import_and_task_for_later_recovery(self):
        self.order(status='SHIPPED')
        with patch('stock_events.subprocess.Popen',side_effect=OSError('worker could not start')):
            self.assertEqual(dispatch(self.root,self.stock_path)['state'],'pending')
        self.assertEqual(self.source.execute('SELECT status FROM order_events').fetchone()[0],'SHIPPED')
        self.assertTrue(pending_jobs(self.source));self.assertEqual(self.balance()['sellable'],10)
        self.assertEqual(self.drain()['state'],'updated');self.assertEqual(self.balance()['sellable'],8)
    def test_slow_worker_keeps_running_after_import_response(self):
        with patch('stock_events.subprocess.Popen') as launch, patch('stock_events.Thread') as thread:
            worker=launch.return_value
            worker.communicate.side_effect=subprocess.TimeoutExpired('worker',90)
            result=dispatch(self.root,self.stock_path)
            self.assertEqual(result['state'],'pending')
            self.assertIn('still running',result['message'])
            thread.assert_called_once_with(target=worker.communicate,daemon=True)
            thread.return_value.start.assert_called_once()
            worker.kill.assert_not_called()
    def test_one_time_handover_preserves_unmapped_orders_for_later_mapping(self):
        self.order(status='SHIPPED',sku='New pack',queued=False)
        first=drain(self.root,self.stock_path,self.root/'backups',bootstrap=True)
        self.assertEqual(first['state'],'partial')
        count=self.source.execute('SELECT COUNT(*) FROM stock_update_outbox').fetchone()[0]
        drain(self.root,self.stock_path,self.root/'backups',bootstrap=True)
        self.assertEqual(self.source.execute('SELECT COUNT(*) FROM stock_update_outbox').fetchone()[0],count)
        self.map('new pack');self.assertEqual(self.drain()['changed'],1);self.assertEqual(self.balance()['sellable'],8)


if __name__=='__main__':unittest.main()
