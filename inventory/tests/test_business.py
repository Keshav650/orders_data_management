import base64
import tempfile
import unittest
import uuid
import sqlite3
from unittest.mock import patch
from pathlib import Path
from core import connect,save_product,save_listing,post_stock,snapshot
from business import write,report,money,import_csv,valuation


class BusinessTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.db=connect(Path(self.temp.name)/'test.sqlite3')
        self.pid=save_product(self.db,dict(sku='A',name='A',unit='piece'))
        self.supplier=self.post('supplier',name='Supplier')['id']
        self.sid=self.db.execute('SELECT id FROM suppliers').fetchone()[0]
        self.post('cash_account',name='Bank');self.aid=self.db.execute('SELECT id FROM cash_accounts').fetchone()[0]
    def tearDown(self):self.db.close();self.temp.cleanup()
    def post(self,action,**kw):return write(self.db,dict(action=action,request_id=str(uuid.uuid4()),reference=str(uuid.uuid4()),occurred_on='2026-01-01')|kw)
    def bill(self,quantity=100,rate='100',confirm=True,**kw):
        bid=self.post('draft',supplier_id=self.sid,items=[dict(product_id=self.pid,quantity=quantity,rate=rate)],**kw)['id']
        if confirm:self.post('confirm',bill_id=bid)
        return bid
    def receive(self,bid,qty,**kw):return self.post('receive',bill_id=bid,items=[dict(product_id=self.pid,quantity=qty)],**kw)
    def test_link_existing_expense_to_supplier_preserves_payments(self):
        self.post('opening_cash',account_id=self.aid,amount='600')
        expense=self.post('expense',category='Other',payee='Supplier',amount='300')['id']
        self.post('expense_payment',account_id=self.aid,expense_id=expense,amount='100')
        before=report(self.db)
        self.post('link_expense_supplier',expense_id=expense,supplier_id=self.sid)
        linked=report(self.db)
        self.assertEqual(linked['expenses'][0]['supplier_id'],self.sid)
        self.assertEqual((linked['suppliers'][0]['expense_billed'],linked['suppliers'][0]['expense_paid'],
                          linked['suppliers'][0]['balance'],linked['totals']['expense_due']),(30000,10000,20000,0))
        self.assertEqual(linked['totals']['cash'],before['totals']['cash'])
        self.assertEqual(linked['suppliers'][0]['unallocated'],0)
        self.post('expense_payment',account_id=self.aid,expense_id=expense,amount='200')
        paid=report(self.db)
        self.assertEqual((paid['suppliers'][0]['balance'],paid['totals']['cash']),(0,30000))
        self.post('link_expense_supplier',expense_id=expense,supplier_id='')
        self.assertIsNone(report(self.db)['expenses'][0]['supplier_id'])
    def test_packaging_purchases_are_separate_and_payment_reduces_cash(self):
        self.post('opening_cash',account_id=self.aid,amount='6000')
        packaging=self.post('expense',category='Packaging supplies',payee='Box supplier',amount='5000')['id']
        self.post('expense',category='Rent',payee='Landlord',amount='100')
        before=report(self.db)['totals']
        self.assertEqual((before['cash'],before['expense_due'],before['expenses'],before['packaging_purchases']),
                         (600000,510000,10000,500000))
        self.post('expense_payment',account_id=self.aid,expense_id=packaging,amount='5000')
        after=report(self.db)['totals']
        self.assertEqual((after['cash'],after['cash_out'],after['expense_due'],after['expenses'],after['packaging_purchases']),
                         (100000,500000,10000,10000,500000))
    def test_bill_freight_allocates_exact_paise_and_flows_to_stock_cost(self):
        other=save_product(self.db,dict(sku='B',name='B',unit='piece'))
        items=[dict(product_id=self.pid,quantity=1,rate='120',discount='20',tax='18',freight='5'),
               dict(product_id=other,quantity=2,rate='100')]
        bid=self.post('draft',supplier_id=self.sid,items=items,bill_freight='10.01')['id']
        self.post('edit_bill',bill_id=bid,supplier_id=self.sid,invoice='FREIGHT',invoice_date='2026-01-01',
                  items=items,bill_freight='10.01')
        self.post('confirm',bill_id=bid)
        self.receive(bid,1)
        row=report(self.db)['bills'][0]
        self.assertEqual([line['bill_freight'] for line in row['lines']],[334,667])
        self.assertEqual(row['outstanding'],33301)
        self.assertEqual(valuation(self.db,'2026-01-01')['known_value'],10834)
    def test_update_stock_cost_can_price_part_of_an_old_movement(self):
        did=post_stock(self.db,dict(kind='opening',request_id='opening-unknown',occurred_on='2026-01-01',
                                   items=[dict(product_id=self.pid,quantity=10)]))['id']
        post_stock(self.db,dict(kind='writeoff',request_id='discard',notes='Damaged',
                                occurred_on='2026-01-02',items=[dict(product_id=self.pid,quantity=2)]))
        stock_before=snapshot(self.db)
        totals_before=report(self.db)['totals']
        value=dict(action='update_stock_cost',request_id='price-first-part',document_id=did,
                   product_id=self.pid,quantity=6,unit_cost='20')
        saved=write(self.db,value)
        self.assertEqual(write(self.db,value),saved|{'duplicate':True})
        partial=valuation(self.db,'2026-01-02')['products'][0]
        self.assertEqual((partial['complete'],partial['known_value']),(False,9600))
        self.assertEqual(partial['missing_cost_sources'][0]['missing_quantity'],4)
        with self.assertRaisesRegex(ValueError,'exceeds the units'):
            write(self.db,value|dict(request_id='too-many',quantity=5))
        write(self.db,value|dict(request_id='price-rest',quantity=4,unit_cost='10'))
        complete=valuation(self.db,'2026-01-02')['products'][0]
        self.assertEqual((complete['quantity'],complete['average_cost'],complete['value']),(8,1600,12800))
        self.assertEqual(valuation(self.db,'2026-01-01')['products'][0]['value'],16000)
        self.assertEqual(snapshot(self.db),stock_before)
        self.assertEqual(report(self.db)['totals'],totals_before)

    def test_readable_references_are_sequential_and_retry_safe(self):
        base=dict(action='supplier_payment',supplier_id=self.sid,account_id=self.aid,
                  amount='10',occurred_on='2026-01-01')
        first=write(self.db,base|dict(request_id='pay-first'))
        self.assertEqual(first['reference'],'PAY-20260101-001')
        self.assertEqual(write(self.db,base|dict(request_id='pay-first')),first|{'duplicate':True})
        self.assertEqual(write(self.db,base|dict(request_id='pay-second'))['reference'],'PAY-20260101-002')
        self.assertEqual(write(self.db,base|dict(request_id='bank',reference='UPI-123'))['reference'],'UPI-123')
        receipt=post_stock(self.db,dict(kind='receipt',request_id='receipt-no-ref',occurred_on='2026-01-01',
                                       items=[dict(product_id=self.pid,quantity=2)]))
        self.assertEqual(receipt['reference'],'RCV-20260101-001')
    def test_opening_supplier_balance_is_payable_without_stock_or_cash_activity(self):
        bid=write(self.db,dict(action='opening_supplier_balance',request_id='opening-payable',
                               occurred_on='2026-01-01',supplier_id=self.sid,
                               amount='250',notes='Cutover'))['id']
        self.assertEqual(report(self.db,'2025-12-31')['totals']['supplier_due'],0)
        summary=report(self.db)
        self.assertTrue(summary['bills'][0]['opening_supplier_balance'])
        self.assertEqual(summary['totals']['supplier_due'],25000)
        self.assertEqual(summary['totals']['cash'],0)
        self.assertEqual(snapshot(self.db)['documents'],[])
        with self.assertRaisesRegex(ValueError,'already has an opening balance'):
            self.post('opening_supplier_balance',supplier_id=self.sid,amount='250')
        with self.assertRaisesRegex(ValueError,'cannot receive'):
            self.receive(bid,1)
        other=self.bill(quantity=1,rate='100',reference='A')
        self.post('supplier_payment',supplier_id=self.sid,account_id=self.aid,amount='100')
        balances={b['id']:b['outstanding'] for b in report(self.db)['bills']}
        self.assertEqual(balances,{bid:15000,other:10000})
        with self.assertRaisesRegex(ValueError,'Reverse linked'):
            self.post('void_bill',bill_id=bid,notes='Correction')

    def test_cancelled_opening_supplier_balance_can_be_replaced(self):
        bid=self.post('opening_supplier_balance',supplier_id=self.sid,amount='250')['id']
        self.post('void_bill',bill_id=bid,notes='Correction')
        self.post('opening_supplier_balance',supplier_id=self.sid,amount='200')
        self.assertEqual(report(self.db)['totals']['supplier_due'],20000)

    def test_supplier_payment_oldest_first_with_manual_override(self):
        new=self.bill(quantity=1,rate='100',reference='A',occurred_on='2026-01-02',confirm=False)
        self.post('confirm',bill_id=new,occurred_on='2026-01-02')
        old=self.bill(quantity=1,rate='100',reference='Z')
        self.post('supplier_payment',supplier_id=self.sid,account_id=self.aid,amount='120',occurred_on='2026-01-02')
        bills={b['id']:b for b in report(self.db)['bills']}
        self.assertEqual((bills[old]['paid'],bills[new]['paid']),(10000,2000))
        self.post('supplier_payment',supplier_id=self.sid,account_id=self.aid,amount='20',
                  occurred_on='2026-01-02',allocations=[])
        self.assertEqual(report(self.db)['suppliers'][0]['unallocated'],2000)

    def test_apply_advance_oldest_first_across_bills_preserves_cash(self):
        second=self.bill(quantity=1,rate='100',reference='B')
        first=self.bill(quantity=1,rate='100',reference='A')
        self.post('supplier_payment',supplier_id=self.sid,account_id=self.aid,amount='150',allocations=[])
        before=report(self.db)
        write(self.db,dict(action='allocate_advance',request_id='advance-oldest',
                           occurred_on='2026-01-01',supplier_id=self.sid,
                           amount='150',oldest_first=True))
        after=report(self.db)
        bills={b['id']:b for b in after['bills']}
        self.assertEqual((bills[first]['paid'],bills[second]['paid']),(10000,5000))
        self.assertEqual(after['suppliers'][0]['unallocated'],0)
        self.assertEqual(after['cash_accounts'],before['cash_accounts'])

    def test_purchase_without_invoice_tracks_stock_dues_and_payment_source(self):
        value=dict(action='purchase',request_id='no-invoice',without_invoice=True,
                   occurred_on='2026-01-01',supplier_id=self.sid,notes='Collected from supplier',
                   items=[dict(product_id=self.pid,quantity=8,rate='50')])
        saved=write(self.db,value)
        bid=saved['id']
        self.assertEqual(write(self.db,value),saved|{'duplicate':True})
        original=report(self.db)['bills'][0]
        self.assertTrue(original['without_invoice'])
        self.assertEqual(original['invoice'],'PUR-20260101-001')
        self.assertEqual(original['received'][str(self.pid)],8)
        payment=self.post('supplier_payment',supplier_id=self.sid,account_id=self.aid,
                          amount='150',payment_method='UPI',reference='UPI-123',
                          allocations=[dict(bill_id=bid,amount='150')])
        current=report(self.db)
        bill=current['bills'][0]
        self.assertEqual((bill['paid'],bill['outstanding']),(15000,25000))
        self.assertEqual(current['suppliers'][0]['balance'],25000)
        payload=next(e['payload'] for e in current['events'] if e['id']==payment['id'])
        self.assertEqual((payload['account_id'],payload['payment_method']),(self.aid,'UPI'))
        self.assertEqual(snapshot(self.db)['products'][0]['sellable'],8)
        self.post('edit_bill',bill_id=bid,invoice=original['invoice'],notes='Updated')
        self.assertEqual(report(self.db)['bills'][0]['invoice'],original['invoice'])
        with self.assertRaisesRegex(ValueError,'Reference is required'):
            write(self.db,value|dict(request_id='missing-invoice',without_invoice=False))

    def test_positive_stock_adjustment_records_unit_cost(self):
        post_stock(self.db,dict(kind='adjustment',request_id='stock-adjust',reference='Count',
                                notes='Count correction',occurred_on='2026-01-01',
                                items=[dict(product_id=self.pid,quantity=5,unit_cost='12.50')]))
        product=valuation(self.db,'2026-01-01')['products'][0]
        self.assertEqual((product['quantity'],product['average_cost'],product['value']),(5,1250,6250))

    def test_save_purchase_receives_stock_atomically_and_only_once(self):
        value=dict(action='purchase',request_id='purchase-retry',reference='INV-RECEIVED',
                   occurred_on='2026-01-01',supplier_id=self.sid,filename='invoice.pdf',
                   attachment=base64.b64encode(b'example').decode(),
                   items=[dict(product_id=self.pid,quantity=4,rate='100',tax='10')])
        with patch('core.post_stock',side_effect=ValueError('Receipt failed')):
            with self.assertRaisesRegex(ValueError,'Receipt failed'):
                write(self.db,value)
        self.assertEqual(report(self.db)['bills'],[])
        saved=write(self.db,value)
        bid=saved['id']
        self.assertEqual(write(self.db,value),saved|{'duplicate':True})
        with self.assertRaisesRegex(ValueError,'already has a bill'):
            write(self.db,value|{'request_id':'duplicate-upload'})
        summary=report(self.db)
        bill=summary['bills'][0]
        self.assertTrue(bill['confirmed'])
        self.assertEqual(bill['filename'],'invoice.pdf')
        self.assertEqual((bill['received'][str(self.pid)],bill['outstanding']),(4,41000))
        self.assertEqual(snapshot(self.db)['products'][0]['sellable'],4)
        self.assertEqual(self.db.execute('SELECT total_cost FROM stock_costs').fetchone()[0],40000)
        receive=next(event for event in summary['events'] if event['kind']=='receive')
        self.post('void',event_id=receive['id'],notes='Receipt correction')
        self.assertEqual(snapshot(self.db)['products'][0]['sellable'],0)
        self.post('void_bill',bill_id=bid,notes='Bill correction')
        self.assertTrue(report(self.db)['bills'][0]['cancelled'])

    def test_edit_supplier_and_bill_preserves_linked_activity(self):
        bid=self.bill(confirm=False)
        self.post('edit_supplier',supplier_id=self.sid,name='Renamed',phone='123',notes='Updated')
        self.post('edit_bill',bill_id=bid,supplier_id=self.sid,invoice='NEW',invoice_date='2026-01-01',
                  items=[dict(product_id=self.pid,quantity=10,rate='100')])
        self.post('confirm',bill_id=bid)
        self.receive(bid,4)
        self.post('supplier_payment',supplier_id=self.sid,account_id=self.aid,amount='100',
                  allocations=[dict(bill_id=bid,amount='100')])
        for invoice in ('CORRECTED','CORRECTED'):
            self.post('edit_bill',bill_id=bid,invoice=invoice,due_on='2026-02-01',notes='Correction')
        b=report(self.db)['bills'][0]
        self.assertEqual((b['supplier'],b['invoice'],b['due_on'],b['notes']),
                         ('Renamed','CORRECTED','2026-02-01','Correction'))
        self.assertEqual((b['total'],b['paid'],b['outstanding'],b['received'][str(self.pid)]),(100000,10000,90000,4))
        with self.assertRaisesRegex(ValueError,'confirmed'):
            self.post('edit_bill',bill_id=bid,invoice='STALE',items=[])
        self.assertEqual(report(self.db)['suppliers'][0]['phone'],'123')

    def test_bill_receipt_payment_are_separate_and_retry_safe(self):
        bid=self.bill(confirm=False)
        self.assertEqual(report(self.db)['totals']['supplier_due'],0)
        self.assertEqual(snapshot(self.db)['products'][0]['sellable'],0)
        with self.assertRaises(ValueError):self.receive(bid,80)
        self.post('confirm',bill_id=bid);self.receive(bid,80)
        v=dict(action='supplier_payment',supplier_id=self.sid,account_id=self.aid,amount='6000',allocations=[dict(bill_id=bid,amount='6000')],occurred_on='2026-01-01',reference='BANK1',request_id='retry')
        first=write(self.db,v);self.assertTrue(write(self.db,v)['duplicate'])
        self.assertEqual(first['id'],write(self.db,v)['id'])
        b=report(self.db)['bills'][0];self.assertEqual((b['total'],b['paid'],b['outstanding']),(1000000,600000,400000))
        self.assertEqual(snapshot(self.db)['products'][0]['sellable'],80)
        self.assertEqual(valuation(self.db,'2026-01-01')['known_value'],800000)
        with self.assertRaises(ValueError):write(self.db,v|dict(amount='6001'))
    def test_receipt_excess_and_duplicate_invoice_roll_back(self):
        bid=self.bill(reference='INV1');self.receive(bid,80)
        before=self.db.execute('SELECT COUNT(*) FROM business_events').fetchone()[0]
        with self.assertRaises(ValueError):self.receive(bid,21)
        with self.assertRaises(Exception):self.bill(reference='INV1')
        self.assertEqual(snapshot(self.db)['products'][0]['sellable'],80)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM business_events').fetchone()[0],before)
    def test_bill_cancellation_preserves_history_and_rejects_later_activity(self):
        bid=self.bill()
        self.post('void_bill',bill_id=bid,occurred_on='2026-01-02',notes='Wrong invoice')
        self.assertEqual(report(self.db)['totals']['supplier_due'],0)
        self.assertEqual(report(self.db,'2026-01-01')['totals']['supplier_due'],1000000)
        with self.assertRaises(ValueError):self.receive(bid,1)
        with self.assertRaises(ValueError):self.post('supplier_payment',supplier_id=self.sid,account_id=self.aid,amount='1',allocations=[dict(bill_id=bid,amount='1')])
    def test_advances_split_payments_and_refund_credit_on_paid_bill(self):
        b1=self.bill(quantity=5,rate='100');b2=self.bill(quantity=5,rate='100')
        self.post('supplier_payment',supplier_id=self.sid,account_id=self.aid,amount='1200',allocations=[dict(bill_id=b1,amount='500'),dict(bill_id=b2,amount='300')])
        self.assertEqual(report(self.db)['suppliers'][0]['unallocated'],40000)
        self.post('allocate_advance',supplier_id=self.sid,bill_id=b2,amount='200')
        self.receive(b1,5)
        self.post('supplier_return',bill_id=b1,items=[dict(product_id=self.pid,quantity=2)],credit='200')
        self.assertEqual(report(self.db)['suppliers'][0]['unallocated'],40000)
        self.post('supplier_refund',supplier_id=self.sid,account_id=self.aid,amount='400')
        self.assertEqual(report(self.db)['suppliers'][0]['balance'],0)
        self.assertEqual(snapshot(self.db)['products'][0]['sellable'],3)
    def test_backdated_double_allocation_rejected(self):
        bid=self.bill();self.post('supplier_payment',occurred_on='2026-01-10',supplier_id=self.sid,account_id=self.aid,amount='10000',allocations=[dict(bill_id=bid,amount='10000')])
        with self.assertRaises(ValueError):self.post('supplier_payment',occurred_on='2026-01-05',supplier_id=self.sid,account_id=self.aid,amount='1',allocations=[dict(bill_id=bid,amount='1')])
        self.assertEqual(report(self.db)['bills'][0]['paid'],1000000)
    def test_backdated_receipt_cannot_overreceive_after_later_delivery(self):
        bid=self.bill(quantity=10);self.receive(bid,8,occurred_on='2026-01-10')
        with self.assertRaises(ValueError):self.receive(bid,3,occurred_on='2026-01-05')
        self.assertEqual(snapshot(self.db)['products'][0]['sellable'],8)
    def test_expense_date_cash_date_and_reversals(self):
        self.post('opening_cash',account_id=self.aid,amount='20000')
        expense=self.post('expense',category='Rent',payee='Landlord',amount='5000')['id']
        paid=self.post('expense_payment',occurred_on='2026-01-10',account_id=self.aid,expense_id=expense,amount='3000')['id']
        self.assertEqual(report(self.db,'2026-01-05')['totals']['expense_due'],500000)
        self.assertEqual(report(self.db)['totals']['expense_due'],200000)
        with self.assertRaises(ValueError):self.post('void',occurred_on='2026-01-11',event_id=expense,notes='Incorrect')
        self.post('void',occurred_on='2026-01-11',event_id=paid,notes='Incorrect payment')
        self.post('void',occurred_on='2026-01-11',event_id=expense,notes='Incorrect bill')
        self.assertEqual(report(self.db)['totals']['cash'],2000000)
        self.assertEqual(report(self.db,'2026-01-10')['totals']['cash'],1700000)
    def test_receipt_reversal_stays_linked_and_no_independent_reverse(self):
        bid=self.bill();receipt=self.receive(bid,5);event=next(e for e in report(self.db)['events'] if e['id']==receipt['id'])
        with self.assertRaises(ValueError):post_stock(self.db,dict(kind='reversal',request_id='r',reference='r',occurred_on='2026-01-02',notes='wrong',reversal_of=event['payload']['document_id']))
        self.post('void',event_id=receipt['id'],occurred_on='2026-01-02',notes='Duplicate delivery')
        self.assertEqual(report(self.db)['bills'][0]['received'][str(self.pid)],0)
        self.assertEqual(snapshot(self.db)['products'][0]['sellable'],0)
    def test_reservation_and_dispatch_freeze_bundle_components(self):
        post_stock(self.db,dict(kind='opening',request_id='o',reference='o',occurred_on='2026-01-01',items=[dict(product_id=self.pid,quantity=10,unit_cost='100')]))
        lid=save_listing(self.db,dict(account_id='flipkart-main',seller_sku='PACK',components=[dict(product_id=self.pid,units=2)]))
        rid=self.post('reserve',listing_id=lid,quantity=4,reference='ORDER')['id']
        p=snapshot(self.db)['products'][0];self.assertEqual((p['sellable'],p['reserved'],p['available']),(10,8,2))
        with self.assertRaises(ValueError):self.post('reserve',listing_id=lid,quantity=2)
        with self.assertRaises(ValueError):post_stock(self.db,dict(kind='writeoff',request_id='w',reference='w',occurred_on='2026-01-02',notes='test',items=[dict(product_id=self.pid,quantity=3)]))
        save_listing(self.db,dict(account_id='flipkart-main',seller_sku='PACK',components=[dict(product_id=self.pid,units=3)]))
        self.post('dispatch_reserved',reservation_id=rid,occurred_on='2026-01-02')
        p=snapshot(self.db)['products'][0];self.assertEqual((p['sellable'],p['reserved'],p['available']),(2,0,2))
        p=snapshot(self.db,'2026-01-01')['products'][0];self.assertEqual((p['sellable'],p['reserved'],p['available']),(10,8,2))
        self.assertEqual(valuation(self.db,'2026-01-02')['known_value'],20000)
    def test_reservation_cancellation_only_releases(self):
        self.receive(self.bill(),10);lid=save_listing(self.db,dict(account_id='amazon-main',seller_sku='A',components=[dict(product_id=self.pid,units=1)]))
        rid=self.post('reserve',listing_id=lid,quantity=4)['id'];self.post('release',reservation_id=rid)
        p=snapshot(self.db)['products'][0];self.assertEqual((p['sellable'],p['reserved'],p['available']),(10,0,10))
    def test_unknown_cost_and_weighted_average(self):
        self.receive(self.bill(quantity=10,rate='100'),10)
        self.receive(self.bill(quantity=10,rate='200'),10)
        v=valuation(self.db,'2026-01-01');self.assertTrue(v['complete']);self.assertEqual(v['products'][0]['average_cost'],15000)
        post_stock(self.db,dict(kind='return',request_id='r',reference='r',occurred_on='2026-01-02',items=[dict(product_id=self.pid,quantity=1)]))
        after_return=valuation(self.db,'2026-01-02')
        self.assertTrue(after_return['complete'])
        self.assertEqual(after_return['products'][0]['average_cost'],15000)
        post_stock(self.db,dict(kind='receipt',request_id='uncosted',occurred_on='2026-01-03',
                               items=[dict(product_id=self.pid,quantity=1)]))
        self.assertFalse(valuation(self.db,'2026-01-03')['complete'])
    def test_attachments_csv_mapping_and_decimal_validation(self):
        blob=b'sku,quantity,rate\nA,10,100.50\nUNKNOWN,2,3\n'
        attachment=dict(filename='bill.csv',attachment=base64.b64encode(blob).decode())
        preview=import_csv(self.db,attachment);self.assertEqual(preview['unmapped'],['UNKNOWN']);self.assertEqual(preview['items'][0]['product_id'],self.pid)
        bid=self.bill(**attachment);self.assertEqual(bytes(self.db.execute('SELECT attachment FROM bills WHERE id=?',(bid,)).fetchone()[0]),blob)
        for n in ('nan','Infinity','1.001','-1'):
            with self.assertRaises(ValueError):money(n)
    def test_business_backup_restores_bills_attachments_cash_and_stock(self):
        from backups import Backups
        bid=self.bill(filename='original.pdf',attachment=base64.b64encode(b'%PDF-test-attachment').decode());self.receive(bid,4)
        self.post('supplier_payment',supplier_id=self.sid,account_id=self.aid,amount='100',allocations=[dict(bill_id=bid,amount='100')])
        path=Path(self.db.execute('PRAGMA database_list').fetchone()[2]);directory=Path(self.temp.name)/'snapshots'
        saved=Backups(path,directory).create();self.assertTrue(saved['ok'])
        restored=connect(directory/saved['file'])
        try:
            self.assertEqual(report(restored),report(self.db));self.assertEqual(snapshot(restored)['products'],snapshot(self.db)['products'])
            self.assertEqual(bytes(restored.execute('SELECT attachment FROM bills').fetchone()[0]),b'%PDF-test-attachment')
        finally:restored.close()
    def test_transfer_and_settlement_do_not_inflate_income(self):
        self.post('cash_account',name='Cash');target=self.db.execute("SELECT id FROM cash_accounts WHERE name='Cash'").fetchone()[0]
        self.post('opening_cash',account_id=self.aid,amount='1000');self.post('transfer',account_id=self.aid,to_account_id=target,amount='100')
        self.post('settlement',account_id=self.aid,selling_account_id='flipkart-main',amount='900',fees='100',reference='PAYOUT1')
        r=report(self.db);self.assertEqual(r['totals']['cash'],190000);self.assertEqual(r['totals']['other_income'],0);self.assertEqual(r['totals']['settlement_fees'],10000)
    def test_short_customer_return_adds_one_and_does_not_deduct_missing_twice(self):
        self.receive(self.bill(quantity=4,rate='100'),4)
        lid=save_listing(self.db,dict(account_id='flipkart-main',seller_sku='A',components=[dict(product_id=self.pid,units=1)]))
        rid=self.post('reserve',listing_id=lid,quantity=4)['id'];self.post('dispatch_reserved',reservation_id=rid)
        ret=self.post('return_receive',reservation_id=rid,received=1,occurred_on='2026-01-02')['id']
        p=snapshot(self.db)['products'][0];self.assertEqual((p['sellable'],p['awaiting_inspection']),(0,1))
        with self.assertRaises(ValueError):self.post('return_inspect',return_id=ret,sellable=2,missing=2,occurred_on='2026-01-02')
        self.post('return_inspect',return_id=ret,sellable=1,missing=3,occurred_on='2026-01-03')
        p=snapshot(self.db)['products'][0];self.assertEqual((p['sellable'],p['awaiting_inspection']),(1,0))
        self.assertEqual(valuation(self.db,'2026-01-03')['known_value'],10000)
        self.assertEqual(snapshot(self.db,'2026-01-02')['products'][0]['awaiting_inspection'],1)
    def test_marketplace_sync_is_scoped_reviewed_and_idempotent(self):
        from marketplace_stock import preview,apply
        root=Path(self.temp.name)/'panels';path=root/'flipkart/data/flipkart.sqlite3';path.parent.mkdir(parents=True)
        source=sqlite3.connect(path)
        source.execute('CREATE TABLE fk_orders(item_id TEXT,order_id TEXT,sku TEXT,quantity INTEGER,status TEXT,ordered_on TEXT,dispatched_on TEXT)')
        source.executemany('INSERT INTO fk_orders VALUES (?,?,?,?,?,?,?)',[('OLD','OLD','A',2,'DELIVERED','2025-12-01','2025-12-02'),('NEW','NEW','A',4,'APPROVED','2026-01-02',''),('UNMAPPED','UNMAPPED','B',1,'SHIPPED','2026-01-02','2026-01-03')]);source.commit()
        self.receive(self.bill(quantity=10),10)
        save_listing(self.db,dict(account_id='flipkart-main',seller_sku='A',components=[dict(product_id=self.pid,units=1)]))
        rows=preview(self.db,root,'2026-01-01')['rows'];self.assertEqual(len(rows),2);r=next(r for r in rows if r['item']=='NEW')
        value=dict(since='2026-01-01',items=[dict(key=r['key'],occurred_on='2026-01-02')])
        self.assertEqual(apply(self.db,root,value)['saved'],1);self.assertEqual(apply(self.db,root,value)['saved'],1)
        p=snapshot(self.db)['products'][0];self.assertEqual((p['sellable'],p['reserved']),(10,4))
        source.execute("UPDATE fk_orders SET status='SHIPPED',dispatched_on='2026-01-03' WHERE item_id='NEW'");source.commit()
        value['items'][0]['occurred_on']='2026-01-03'
        self.assertEqual(apply(self.db,root,value)['saved'],1);self.assertEqual(apply(self.db,root,value)['saved'],1)
        p=snapshot(self.db)['products'][0];self.assertEqual((p['sellable'],p['reserved']),(6,0))
        self.assertEqual(preview(self.db,root,'2026-01-01')['rows'][0]['action'],'done')
        source.close()
    def test_meesho_display_sku_matches_canonical_mapping_and_blocks_ambiguity(self):
        from marketplace_stock import preview
        root=Path(self.temp.name)/'panels';path=root/'meesho/data/meesho.sqlite3';path.parent.mkdir(parents=True)
        source=sqlite3.connect(path)
        try:
            source.execute('CREATE TABLE order_events(fingerprint TEXT,sub_order_id TEXT,sku TEXT,quantity INTEGER,status TEXT,order_date TEXT)')
            source.execute('CREATE TABLE order_current(sub_order_id TEXT,fingerprint TEXT)')
            source.execute("INSERT INTO order_events VALUES ('fp','ORDER1','Salon  Comb Golden Black set of 2',1,'SHIPPED','2026-01-02')")
            source.execute("INSERT INTO order_current VALUES ('ORDER1','fp')");source.commit()
            lid=save_listing(self.db,dict(account_id='meesho-main',seller_sku='salon comb golden black set of 2',components=[dict(product_id=self.pid,units=2)]))
            row=preview(self.db,root,'2026-01-01')['rows'][0]
            self.assertEqual(row['listing_id'],lid);self.assertEqual(row['issues'],[])
            self.assertEqual(preview(self.db,root,'2026-01-03')['rows'],[])
            save_listing(self.db,dict(account_id='meesho-main',seller_sku='SALON COMB GOLDEN BLACK SET OF 2',components=[dict(product_id=self.pid,units=1)]))
            row=preview(self.db,root,'2026-01-01')['rows'][0];self.assertIsNone(row['listing_id']);self.assertTrue(any('Multiple mappings' in i for i in row['issues']))
        finally:source.close()


if __name__=='__main__':unittest.main()
