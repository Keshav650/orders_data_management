import unittest
import test_ledger as fixtures
from core import parse_file,commit_file,report,preview,save_recovery,save_status_correction,money

HEADERS=['return_id','order_item_id','sku','quantity','return_status','return_type','return_approval_date','return_completion_date','return_cancellation_date','return_completion_type','return_result','reverse_logistics_tracking_id','final_condition_of_returned_product']

class ReturnsTests(unittest.TestCase):
    def setUp(self):
        self.case=fixtures.LedgerTests();self.case.setUp();self.db=self.case.db
    def tearDown(self):self.case.tearDown()
    def data(self,rid='R1',iid='100',status='init',kind='courier_return',quantity=1,approved='2026-07-11',completed='',cancelled='',completion='',result='Refund',sku='A'):
        return [rid,iid,sku,quantity,status,kind,approved,completed,cancelled,completion,result,'RTr:TRACK1','']
    def load(self,*rows):
        payload=fixtures.csv_file(HEADERS,rows);parsed=parse_file('returns.csv',payload)
        self.assertEqual(parsed['errors'],[])
        return commit_file(self.db,parsed,payload)
    def order(self,**kwargs):self.case.order(**kwargs);self.case.cost()
    def result(self,on='2026-08-01'):return report(self.db,as_of=on)['orders'][0]

    def test_returns_classify_without_inventing_cash_or_sellable_stock(self):
        self.order();self.case.payment()
        before=dict(self.db.execute('SELECT * FROM fk_orders').fetchone())
        saved=self.load(self.data())
        self.assertEqual(saved['kind'],'returns');self.assertEqual(saved['return_count'],1)
        r=self.result();self.assertEqual(r['status'],'RETURN_REQUESTED');self.assertEqual(r['return_category'],'RTO')
        self.assertEqual(r['net'],money('120.123'));self.assertEqual(r['recovered_quantity'],0)
        self.assertEqual(r['purchase_total'],money('40'));self.assertIsNone(r['profit'])
        self.assertEqual(dict(self.db.execute('SELECT * FROM fk_orders').fetchone()),before)
        self.assertEqual(r['reverse_tracking_id'],'TRACK1')

    def test_completed_does_not_prove_receipt_or_condition(self):
        self.order(status='RETURN_REQUESTED',return_on='2026-07-11')
        self.load(self.data(status='completed',completed='20/07/2026'))
        r=self.result();self.assertEqual(r['status'],'RETURNED');self.assertFalse(r['return_received'])
        self.assertEqual(r['return_status'],'Return completed · Receipt unconfirmed')
        self.assertIn('Return inspection incomplete',r['issues'])
        self.assertNotIn('Return still requested',r['issues'])
        self.assertEqual(self.result('2026-07-19')['status'],'RETURN_REQUESTED')
        self.assertFalse(self.result('2026-07-10')['returned'])

    def test_delivered_back_defaults_resellable_without_fabricating_inspection(self):
        self.order();self.load(self.data(status='completed',completed='2026-07-20',completion='Delivered'))
        r=self.result();self.assertTrue(r['return_received']);self.assertEqual(r['inspection']['sellable'],0)
        self.assertEqual(r['awaiting_inspection_units'],1);self.assertIsNone(r['profit'])
        self.assertEqual(r['assumed_sellable_units'],1);self.assertEqual(r['purchase_total'],0)
        self.assertNotIn('Return inspection incomplete',r['issues'])
        self.assertEqual(self.result('2026-07-19')['assumed_sellable_units'],0)

    def test_received_default_respects_later_damage_and_historical_cutoff(self):
        self.order(quantity=2);self.case.payment(net='0',sale='150',refund='-150',rt='Customer Return')
        r=self.result('2026-07-11');self.assertEqual(r['assumed_sellable_units'],2)
        self.assertEqual(r['profit'],money('-5'))
        save_recovery(self.db,dict(item_id='100',effective_on='2026-07-15',sellable_units=0,damaged_units=1,missing_units=0,wrong_units=0,notes='Damaged',claim_status='Pending'))
        r=self.result();self.assertEqual(r['assumed_sellable_units'],1)
        self.assertEqual(r['purchase_total'],money('40'));self.assertEqual(r['profit'],money('-45'))
        self.assertEqual(r['inspection']['notes'],'Damaged');self.assertEqual(r['inspection']['claim_status'],'Pending')
        self.assertEqual(self.result('2026-07-14')['profit'],money('-5'))

    def test_quantity_conflict_never_defaults_entire_order_resellable(self):
        self.order(quantity=4);self.case.payment(net='0',sale='150',refund='-150',rt='Customer Return')
        self.load(self.data(status='completed',completed='2026-07-20',completion='Delivered'))
        self.assertEqual(self.result()['assumed_sellable_units'],0)
        self.assertIn('Return report quantity differs from order',self.result()['issues'])

    def test_complete_short_return_inspection_resolves_quantity_and_returned_correction(self):
        self.order(quantity=4);self.case.payment(net='0',sale='150',refund='-150',rt='Customer Return')
        self.load(self.data())
        source=self.db.execute('SELECT import_id FROM fk_orders').fetchone()[0]
        save_status_correction(self.db,dict(item_id='100',status='RETURNED',effective_on='2026-07-22',notes='Received',source_import_id=source))
        save_recovery(self.db,dict(item_id='100',effective_on='2026-07-22',sellable_units=1,missing_units=3))
        r=self.result()
        self.assertNotIn('Return report quantity differs from order',r['issues'])
        self.assertNotIn('Order correction conflicts with active return report',r['issues'])
        self.assertEqual(r['purchase_total'],money('120'))
        self.assertEqual(r['profit'],money('-125'))
        self.assertEqual(report(self.db,as_of='2026-08-01')['return_report_exceptions'],[])
        self.assertIn('Return report quantity differs from order',r['return_reports'][0]['reported_issues'])
        self.assertNotEqual(r['return_status'],'Return data needs review')
        self.assertIn('Return report quantity differs from order',self.result('2026-07-21')['issues'])
        save_recovery(self.db,dict(item_id='100',effective_on='2026-07-23',sellable_units=1,missing_units=2))
        self.assertIn('Return report quantity differs from order',self.result()['issues'])

    def test_confirming_extra_received_units_resolves_only_the_quantity_check(self):
        self.order(quantity=2);self.case.payment(net='0',sale='150',refund='-150',rt='Customer Return')
        self.load(self.data(status='completed',completed='2026-07-20',completion='Delivered'))
        inspection=dict(item_id='100',effective_on='2026-07-22',sellable_units=2)
        save_recovery(self.db,inspection)
        self.assertIn('Return report quantity differs from order',self.result()['issues'])
        save_recovery(self.db,inspection|dict(confirm_extra_received=True))
        row=self.result()
        self.assertNotIn('Return report quantity differs from order',row['issues'])
        self.assertTrue(row['return_reports'][0]['quantity_confirmed'])
        self.assertEqual(row['inspection']['sellable'],2)

    def test_distinct_completed_returns_match_one_full_physical_inspection(self):
        self.order(quantity=2)
        first=self.data(rid='R1',status='completed',completed='2026-07-20')
        second=self.data(rid='R2',status='completed',completed='2026-07-20')
        second[11]='RTr:TRACK2'
        self.load(first,second)
        self.assertIn('Multiple active Return IDs need review',self.result()['issues'])
        save_recovery(self.db,dict(item_id='100',effective_on='2026-07-22',sellable_units=1,damaged_units=1))
        row=self.result()
        self.assertNotIn('Multiple active Return IDs need review',row['issues'])
        self.assertNotIn('Return report quantity differs from order',row['issues'])
        self.assertTrue(row['return_received'])

    def test_cancelled_request_does_not_hide_new_active_return(self):
        self.order()
        self.load(self.data(rid='OLD',status='cancelled',kind='customer_return',cancelled='2026-07-15'),self.data(rid='NEW',approved='2026-07-16',kind='customer_return'))
        self.assertTrue(self.result()['returned']);self.assertEqual(self.result()['return_category'],'RVP')
        self.assertFalse(self.result('2026-07-15')['returned'])
        self.assertTrue(self.result('2026-07-14')['returned'])

    def test_short_returns_support_damaged_missing_and_wrong_goods(self):
        self.order(quantity=4);self.case.payment(net='0',sale='150',refund='-150',rt='Customer Return')
        self.load(self.data())
        for counts in [dict(sellable_units=1,missing_units=3),dict(sellable_units=0,damaged_units=1,missing_units=3),dict(sellable_units=0,wrong_units=1,missing_units=3),dict(sellable_units=1,damaged_units=3)]:
            with self.subTest(counts=counts):
                save_recovery(self.db,dict(item_id='100',effective_on='2026-07-22',**counts))
                r=self.result()
                self.assertEqual(r['issues'],[])
                self.assertIsNotNone(r['profit'])
                self.assertEqual(r['assumed_sellable_units'],0)
                self.assertEqual(r['cost_units_charged'],4-counts['sellable_units'])

    def test_inspection_does_not_clear_other_matching_errors_or_oversized_returns(self):
        self.order(quantity=4,status='RETURNED');self.case.payment(net='0',sale='150',refund='-150',rt='Customer Return')
        save_recovery(self.db,dict(item_id='100',effective_on='2026-07-22',sellable_units=1,missing_units=3))
        for args,issue in [(dict(sku='WRONG'),'Return report SKU differs from order'),(dict(approved='2026-06-30'),'Return report date precedes order'),(dict(quantity=5),'Return report quantity differs from order'),(dict(approved='2026-07-23'),'Return report quantity differs from order')]:
            with self.subTest(args=args):
                self.load(self.data(**args))
                self.assertIn(issue,self.result()['issues'])
                self.assertIsNone(self.result()['profit'])

    def test_cancelled_quantity_mismatch_does_not_block_valid_active_return(self):
        self.order(quantity=4);self.case.payment(net='0',sale='150',refund='-150',rt='Customer Return')
        self.load(self.data(rid='OLD',status='cancelled',cancelled='2026-07-15'),self.data(rid='NEW',quantity=4,approved='2026-07-16',status='completed',completed='2026-07-20',completion='Delivered'))
        self.assertEqual(self.result()['issues'],[])
        self.assertEqual(self.result()['assumed_sellable_units'],4)

    def test_complete_inspection_does_not_clear_multiple_returns(self):
        self.order(quantity=4);self.load(self.data(),self.data(rid='R2'))
        save_recovery(self.db,dict(item_id='100',effective_on='2026-07-22',sellable_units=1,missing_units=3))
        r=self.result()
        self.assertIn('Multiple active Return IDs need review',r['issues'])
        self.assertIn('Return report quantity differs from order',r['issues'])

    def test_corrections_agree_with_return_progress_but_delivery_still_conflicts(self):
        self.order();self.case.payment(net='0',sale='150',refund='-150',rt='Customer Return')
        self.load(self.data(status='completed',completed='2026-07-20',completion='Delivered'))
        source=self.db.execute('SELECT import_id FROM fk_orders').fetchone()[0]
        for status in ['RETURN_REQUESTED','RETURNED','DELIVERED','CANCELLED']:
            with self.subTest(status=status):
                save_status_correction(self.db,dict(item_id='100',status=status,effective_on='2026-07-22',notes='Confirmed',source_import_id=source))
                r=self.result()
                self.assertEqual('Order correction conflicts with active return report' in r['issues'],status in ('DELIVERED','CANCELLED'))

    def test_unmatched_returns_link_when_order_arrives(self):
        saved=self.load(self.data());self.assertEqual(len(saved['return_checks']),1)
        r=report(self.db);self.assertEqual(r['orders'],[]);self.assertEqual(len(r['return_report_exceptions']),1)
        self.order();self.assertEqual(self.result()['return_category'],'RTO')
        self.assertEqual(report(self.db)['return_report_exceptions'],[])

    def test_quantity_mismatch_never_rewrites_whole_order(self):
        self.order(quantity=4);self.load(self.data())
        r=self.result();self.assertEqual(r['quantity'],4);self.assertEqual(r['status'],'DELIVERED')
        self.assertIn('Return report quantity differs from order',r['issues']);self.assertEqual(r['recovered_quantity'],0)
        self.assertEqual(r['purchase_total'],money('160'))

    def test_duplicate_import_and_updated_snapshot_preserve_history(self):
        self.order();self.load(self.data());self.assertTrue(self.load(self.data())['duplicate_file'])
        self.load(self.data(status='completed',completed='2026-07-20',completion='Delivered'))
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM fk_return_reports').fetchone()[0],2)
        self.assertEqual(len(self.result()['return_reports']),1)
        self.assertEqual(self.result('2026-07-19')['status'],'RETURN_REQUESTED')
        self.assertEqual(self.result()['status'],'RETURNED')

    def test_original_inspection_and_claim_survive_import(self):
        self.order(status='RETURNED')
        save_recovery(self.db,dict(item_id='100',effective_on='2026-07-12',sellable_units=0,damaged_units=1,missing_units=0,wrong_units=0,notes='Photo retained',claim_status='Pending'))
        self.load(self.data(status='completed',completed='2026-07-20',completion='Delivered'))
        self.assertEqual(self.result()['inspection']['notes'],'Photo retained')
        self.assertEqual(self.result()['inspection']['claim_status'],'Pending')

    def test_return_id_cannot_be_reassigned(self):
        self.order();self.load(self.data());count=self.db.execute('SELECT COUNT(*) FROM file_imports').fetchone()[0]
        with self.assertRaises(ValueError):self.load(self.data(iid='200'))
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM file_imports').fetchone()[0],count)

    def test_invalid_rows_block_entire_file(self):
        payload=fixtures.csv_file(HEADERS,[self.data(),self.data(rid='R2',status='completed')])
        parsed=parse_file('returns.csv',payload);self.assertTrue(parsed['errors'])
        with self.assertRaises(ValueError):commit_file(self.db,parsed,payload)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM file_imports').fetchone()[0],0)

    def test_replacement_unknown_outcome_and_conflicting_correction_block_profit(self):
        self.order();self.case.payment()
        source=self.db.execute('SELECT import_id FROM fk_orders').fetchone()[0]
        save_status_correction(self.db,dict(item_id='100',status='DELIVERED',effective_on='2026-07-12',notes='Confirmed',source_import_id=source))
        self.load(self.data(result='new-tech-addition'))
        r=self.result();self.assertEqual(r['status'],'DELIVERED')
        self.assertIn('Order correction conflicts with active return report',r['issues'])
        self.assertIn('Return replacement or unknown outcome needs review',r['issues']);self.assertIsNone(r['profit'])

    def test_received_rto_unknown_code_does_not_invent_replacement(self):
        self.order();self.case.payment(net='0',sale='150',refund='-150',rt='Logistics Return')
        self.load(self.data(status='completed',completed='2026-07-20',completion='Delivered',result='new-tech-addition'))
        r=self.result();self.assertEqual(r['state'],'Recognized');self.assertEqual(r['profit'],money('-5'))
        self.assertNotIn('Return replacement or unknown outcome needs review',r['issues'])
        self.assertIn('Return replacement or unknown outcome needs review',self.result('2026-07-19')['issues'])

    def test_received_return_explicit_replacement_or_unknown_rvp_still_reviewed(self):
        self.order();self.case.payment(net='0',sale='150',refund='-150',rt='Logistics Return')
        for result,kind in [('Replace','courier_return'),('Exchange','courier_return'),('new-tech-addition','customer_return')]:
            with self.subTest(result=result,kind=kind):
                self.load(self.data(status='completed',completed='2026-07-20',completion='Delivered',result=result,kind=kind))
                r=self.result();self.assertIsNone(r['profit'])
                self.assertIn('Return replacement or unknown outcome needs review',r['issues'])

    def test_multiple_return_ids_are_not_collapsed(self):
        self.order();self.load(self.data(),self.data(rid='R2',kind='customer_return'))
        self.assertEqual(len(self.result()['return_reports']),2)
        self.assertEqual(self.result()['return_category'],'Mixed')
        self.assertIn('Multiple active Return IDs need review',self.result()['issues'])
