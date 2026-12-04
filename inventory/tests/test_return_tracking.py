import base64
import tempfile
import unittest
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from business import write
from core import connect, post_stock, save_listing, save_product, snapshot, today
from marketplace_costs import inventory_costs
from return_components import save_component_details
from return_tracking import close_as_opening, import_meesho, inspect, record_pre_cutover, report, sync_inspections


class MarketplaceReturnTests(unittest.TestCase):
    def test_marketplace_component_inspection_syncs_partial_bundle_once(self):
        with tempfile.TemporaryDirectory() as tmp, closing(connect(Path(tmp)/'stock.sqlite3')) as db:
            root=Path(tmp)
            products=[save_product(db,dict(sku=s,name=s,unit='piece')) for s in ('A','B')]
            account='amazon-main'
            listing=save_listing(db,dict(account_id=account,seller_sku='bundle',
                                         components=[dict(product_id=p,units=n) for p,n in zip(products,[2,1])]))
            post_stock(db,dict(kind='opening',request_id='opening',occurred_on='2026-01-01',
                               items=[dict(product_id=p,quantity=10,unit_cost=cost) for p,cost in zip(products,['40','25'])]))
            write(db,dict(action='market_dispatch',request_id='dispatch',reference='MARKET:amazon-main:item',
                          occurred_on='2026-01-02',listing_id=listing,quantity=1))
            with db:db.execute("INSERT INTO marketplace_cutover VALUES(1,'2026-01-01')")
            path=root/'amazon/data/amazon.sqlite3';path.parent.mkdir(parents=True)
            paths={'inventory':root/'stock.sqlite3','amazon':path}
            with closing(sqlite3.connect(path)) as source,patch('return_components.database',side_effect=paths.__getitem__):
                source.row_factory=sqlite3.Row
                source.executescript("""CREATE TABLE orders(amazon_order_id,order_item_id,quantity,sku,order_status);
                    CREATE TABLE returns(order_id);
                    CREATE TABLE recovery_events(id,order_id,order_item_id,effective_date,state,note);
                    INSERT INTO orders VALUES ('order','item',1,'bundle','Shipped');
                    INSERT INTO returns VALUES ('order');""")
                save_component_details(source,'amazon',account,dict(item_id='item',order_id='order',effective_on='2026-01-03',
                    outcome={str(products[0]):dict(sellable=1,damaged=0,missing=1,wrong=0),
                             str(products[1]):dict(sellable=0,damaged=0,missing=1,wrong=0)}))
                self.assertEqual(sync_inspections(db,root)['synced'],1)
                self.assertEqual(sync_inspections(db,root)['synced'],0)
                self.assertEqual(report(db,today(),root)[0]['order_id'],'order')
                with patch('marketplace_costs.database',side_effect=paths.__getitem__),patch(
                    'marketplace_costs.read_accounts',return_value=[dict(id=account,path=path)]):
                    outcome=inventory_costs(source,'amazon',today())('item','2026-01-02','RETURN')
                    self.assertEqual((outcome['total'],outcome['retained_total']),(10500,6500))
            self.assertEqual([p['sellable'] for p in snapshot(db)['products']],[9,9])
    def test_pre_cutover_return_posts_only_received_stock_once(self):
        with tempfile.TemporaryDirectory() as temp, closing(connect(Path(temp)/'stock.sqlite3')) as db:
            product=save_product(db,dict(sku='A',name='A',unit='piece'))
            listing=save_listing(db,dict(account_id='flipkart-main',seller_sku='A',
                                         components=[dict(product_id=product,units=1)]))
            with db:
                db.execute("INSERT INTO marketplace_cutover VALUES (1,'2026-01-02')")
                db.execute("""INSERT INTO marketplace_returns(account_id,item_id,kind,delivered_on,quantity,sku,issue)
                           VALUES ('flipkart-main','item','flipkart','2026-01-04',4,'A','No matching warehouse dispatch')""")
            entry=dict(account_id='flipkart-main',item_id='item',listing_id=listing,dispatch_on='2026-01-01',
                       received_on='2026-01-04',components=[dict(product_id=product,sellable=1,missing=3)])
            first=record_pre_cutover(db,entry)
            self.assertEqual(record_pre_cutover(db,entry),first)
            self.assertEqual(snapshot(db)['products'][0]['sellable'],1)
            row=report(db,today())[0]
            self.assertEqual(row['pre_cutover_received_on'],'2026-01-04')
            self.assertFalse(row['issue'])
            self.assertEqual(db.execute('SELECT COUNT(*) FROM reservations').fetchone()[0],0)

    def test_amazon_pre_cutover_return_requires_confirmation_when_dispatch_date_is_unknown(self):
        with tempfile.TemporaryDirectory() as temp, closing(connect(Path(temp)/'stock.sqlite3')) as db:
            product=save_product(db,dict(sku='A',name='A',unit='piece'))
            listing=save_listing(db,dict(account_id='amazon-main',seller_sku='A',
                                         components=[dict(product_id=product,units=1)]))
            with db:
                db.execute("INSERT INTO marketplace_cutover VALUES (1,'2026-01-02')")
                db.execute("""INSERT INTO marketplace_returns(account_id,item_id,kind,delivered_on,quantity,sku,issue)
                           VALUES ('amazon-main','item','amazon','2026-01-04',1,'A','No matching warehouse dispatch')""")
            entry=dict(account_id='amazon-main',item_id='item',listing_id=listing,received_on='2026-01-04',
                       components=[dict(product_id=product,damaged=1)])
            with self.assertRaisesRegex(ValueError,'original dispatch date'):
                record_pre_cutover(db,entry)
            entry['confirmed_before_cutover']=True
            first=record_pre_cutover(db,entry)
            self.assertEqual(record_pre_cutover(db,entry),first)
            self.assertEqual(snapshot(db)['products'][0]['damaged'],1)
            self.assertIsNone(db.execute('SELECT dispatch_on FROM marketplace_cutover_reviews').fetchone()[0])

    def test_delivered_csv_and_bundle_corrections_are_idempotent(self):
        with tempfile.TemporaryDirectory() as temp, closing(connect(Path(temp)/'stock.sqlite3')) as db:
            products=[save_product(db,dict(sku=sku,name=sku,unit='piece')) for sku in ('Test','Test2')]
            post_stock(db,dict(kind='opening',request_id='opening',occurred_on='2026-01-01',
                               items=[dict(product_id=p,quantity=10,unit_cost='20') for p in products]))
            account='meesho-main'
            listing=save_listing(db,dict(account_id=account,seller_sku='bundle',
                                         components=[dict(product_id=p,units=1) for p in products]))
            for item in ('rto','customer'):
                write(db,dict(action='market_dispatch',request_id=item,reference=f'MARKET:{account}:{item}',
                              occurred_on='2026-01-02',listing_id=listing,quantity=1))
            csv=('\n"Meesho Supplier Panel"\n"Supplier ID","123"\n\n'
                 'Suborder Number,SKU,Qty,Type of Return,Delivered Date,AWB Number\n'
                 'rto,bundle,1,Courier Return (RTO),2026-01-03,AWB1\n'
                 'customer,bundle,1,Customer Return,2026-01-03,AWB2\n'
                 'unmatched,bundle,1,Courier Return (RTO),2026-01-03,AWB3\n')
            upload=dict(account_id=account,filename='delivered.csv',attachment=base64.b64encode(csv.encode()).decode())
            def counts():
                return [(p['sellable'],p['damaged'],p['awaiting_inspection']) for p in snapshot(db)['products']]
            import_meesho(db,upload)
            import_meesho(db,upload)
            self.assertEqual(counts(),[(9,0,0),(9,0,0)])
            customer=next(r for r in report(db,today()) if r['item_id']=='customer')
            self.assertEqual([c['damaged'] for c in customer['outcome'].values()],[1,1])
            self.assertIn('No matching',next(r['issue'] for r in report(db,'2026-01-03') if r['item_id']=='unmatched'))
            close_as_opening(db,dict(account_id=account,item_id='unmatched'))
            import_meesho(db,upload)
            opening=next(r for r in report(db,today()) if r['item_id']=='unmatched')
            self.assertTrue(opening['included_in_opening'])
            self.assertFalse(opening['return_id'])
            self.assertEqual(counts(),[(9,0,0),(9,0,0)])
            corrected=dict(account_id=account,item_id='rto',components=[
                dict(product_id=products[0],sellable=1),dict(product_id=products[1],damaged=1)])
            inspect(db,corrected);inspect(db,corrected)
            self.assertEqual(counts(),[(9,0,0),(8,1,0)])
            customer_correction=dict(account_id=account,item_id='customer',components=[
                dict(product_id=products[0],sellable=1),dict(product_id=products[1],damaged=1)])
            inspect(db,customer_correction)
            inspect(db,customer_correction)
            self.assertEqual(counts(),[(10,0,0),(8,1,0)])
            folder=Path(temp)/'meesho/data'
            folder.mkdir(parents=True)
            source_path=folder/'meesho.sqlite3'
            with db:db.execute("INSERT INTO marketplace_cutover VALUES (1,'2026-01-01')")
            with closing(sqlite3.connect(source_path)) as source,source:
                source.execute('CREATE TABLE recovery_events(id INTEGER PRIMARY KEY,sub_order_id TEXT,effective_date TEXT,state TEXT,note TEXT)')
                source.execute("INSERT INTO recovery_events VALUES (1,'rto','2026-01-04','damaged','Parcel damaged')")
                with patch('marketplace_costs.database',side_effect={'inventory':Path(temp)/'stock.sqlite3','meesho':source_path}.__getitem__),patch(
                    'marketplace_costs.read_accounts',return_value=[dict(id=account,path=source_path)]):
                    cost=inventory_costs(source,'meesho',today())('rto','2026-01-02','RTO')
                    self.assertEqual((cost['total'],cost['retained_total']),(4000,2000))
            self.assertEqual(sync_inspections(db,Path(temp))['synced'],1)
            self.assertEqual(sync_inspections(db,Path(temp))['synced'],0)
            self.assertEqual(counts(),[(9,1,0),(8,1,0)])
            inspect(db,dict(account_id=account,item_id='customer',components=[
                dict(product_id=product,damaged=1) for product in products]))
            self.assertEqual(counts(),[(8,1,0),(8,1,0)])
