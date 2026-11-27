"""Independent Flipkart ledger. Money is integer millionths of a rupee."""
import csv
import hashlib
import io
import json
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import nullcontext
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from marketplace_costs import inventory_costs

SCALE = 1_000_000

def today():
    return datetime.now(timezone(timedelta(hours=5, minutes=30))).date().isoformat()

def text(value):
    return '' if value is None else str(value).strip()

def clean(value, prefix=''):
    s = text(value).strip('"').strip()
    return s[len(prefix):].strip() if prefix and s.startswith(prefix) else s

def item_id(value):
    if isinstance(value, (float, int)):
        raise ValueError('Order item ID is numeric: export it as text to avoid lost digits')
    return clean(value, 'OI:').lstrip("'")

def sku_id(value):
    return clean(value, 'SKU:')

def money(value, blank=False):
    s = text(value).replace(',', '').replace('₹', '').replace('INR', '').strip()
    if not s and blank:
        return 0
    if s.startswith('(') and s.endswith(')'):
        s = '-' + s[1:-1]
    try:
        n = Decimal(s)
        if not n.is_finite():
            raise ValueError('Amount must be finite')
        return int((n * SCALE).quantize(Decimal('1'), rounding=ROUND_HALF_UP))
    except (InvalidOperation, OverflowError):
        raise ValueError(f'Invalid amount: {value}') from None

def rupees(value):
    return None if value is None else value / SCALE

def day(value, optional=False):
    if not text(value) or text(value).upper() == 'NA':
        if optional:
            return ''
        raise ValueError('Date is missing')
    if isinstance(value, (date, datetime)):
        return value.strftime('%Y-%m-%d')
    s = text(value)
    try:
        return date.fromisoformat(s[:10]).isoformat()
    except ValueError:
        pass
    for fmt in ('%b %d, %Y', '%m/%d/%y', '%d/%m/%Y', '%d-%m-%Y', '%d-%b-%Y', '%d %b %Y'):
        try:
            return datetime.strptime(s if fmt in ('%d %b %Y','%b %d, %Y') else s.split(' ')[0], fmt).date().isoformat()
        except ValueError:
            pass
    raise ValueError(f'Invalid date: {s}; use YYYY-MM-DD or day/month/year')

def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

def norm(value):
    return re.sub(r'[^a-z0-9]', '', text(value).lower())

def return_category(value):
    """Classify only an explicit financial return type, never guess from RETURNED."""
    label=norm(value)
    if label in ('logisticsreturn','courierreturn','rto','returntoorigin'):
        return 'RTO'
    if label in ('customerreturn','rvp','reversepickup'):
        return 'RVP'
    return 'Unclassified' if label and label!='na' else ''

def connect(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys=ON')
    db.executescript('''
    CREATE TABLE IF NOT EXISTS file_imports(id INTEGER PRIMARY KEY,name TEXT,digest TEXT UNIQUE,
      kind TEXT,imported_at TEXT DEFAULT CURRENT_TIMESTAMP,summary TEXT,payload BLOB);
    CREATE TABLE IF NOT EXISTS fk_orders(item_id TEXT PRIMARY KEY,order_id TEXT,sku TEXT,
      title TEXT,ordered_on TEXT,quantity INTEGER,status TEXT,delivered_on TEXT,
      dispatched_on TEXT,return_on TEXT,raw TEXT,import_id INTEGER REFERENCES file_imports(id));
    CREATE TABLE IF NOT EXISTS fk_order_history(id INTEGER PRIMARY KEY,item_id TEXT,
      import_id INTEGER REFERENCES file_imports(id),raw TEXT);
    CREATE TABLE IF NOT EXISTS transactions(identity TEXT PRIMARY KEY,item_id TEXT,sku TEXT,
      ordered_on TEXT,paid_on TEXT,neft TEXT,sheet TEXT,net INTEGER,refund INTEGER,
      sale INTEGER,protection INTEGER,return_type TEXT,return_status TEXT,components TEXT,
      raw TEXT,import_id INTEGER REFERENCES file_imports(id));
    CREATE TABLE IF NOT EXISTS transaction_sources(identity TEXT REFERENCES transactions(identity),
      import_id INTEGER REFERENCES file_imports(id),sheet TEXT,row_no INTEGER,
      PRIMARY KEY(identity,import_id,sheet,row_no));
    CREATE TABLE IF NOT EXISTS fk_products(sku TEXT PRIMARY KEY,title TEXT,
      policy TEXT DEFAULT 'non_returnable',return_days INTEGER);
    CREATE TABLE IF NOT EXISTS fk_costs(sku TEXT REFERENCES fk_products(sku),effective_on TEXT,
      purchase INTEGER,packaging INTEGER,PRIMARY KEY(sku,effective_on));
    CREATE TABLE IF NOT EXISTS fk_recovery(item_id TEXT,effective_on TEXT,state TEXT,quantity INTEGER,
      PRIMARY KEY(item_id,effective_on));
    CREATE TABLE IF NOT EXISTS fk_return_inspections(item_id TEXT,effective_on TEXT,
      sellable INTEGER,damaged INTEGER,missing INTEGER,wrong INTEGER,notes TEXT,evidence TEXT,
      claim_reference TEXT,claim_status TEXT,PRIMARY KEY(item_id,effective_on));
    CREATE TABLE IF NOT EXISTS fk_return_quantity_confirmations(item_id TEXT,effective_on TEXT,
      return_id TEXT,reported_quantity INTEGER,PRIMARY KEY(item_id,effective_on));
    CREATE TABLE IF NOT EXISTS fk_partial_refund_reviews(item_id TEXT,effective_on TEXT,
      fingerprint TEXT,confirmed INTEGER NOT NULL,notes TEXT,PRIMARY KEY(item_id,effective_on));
    CREATE TABLE IF NOT EXISTS fk_manual_returns(item_id TEXT,effective_on TEXT,category TEXT,notes TEXT,
      PRIMARY KEY(item_id,effective_on));
    CREATE TABLE IF NOT EXISTS fk_customer_details(item_id TEXT PRIMARY KEY,details TEXT,import_id INTEGER REFERENCES file_imports(id));
    CREATE TABLE IF NOT EXISTS fk_payment_reviews(item_id TEXT PRIMARY KEY,fingerprint TEXT,status TEXT,notes TEXT,effective_on TEXT);
    CREATE TABLE IF NOT EXISTS fk_payment_review_history(item_id TEXT,effective_on TEXT,fingerprint TEXT,status TEXT,notes TEXT,
      PRIMARY KEY(item_id,effective_on));
    INSERT OR IGNORE INTO fk_payment_review_history(item_id,effective_on,fingerprint,status,notes)
      SELECT item_id,effective_on,fingerprint,status,notes FROM fk_payment_reviews;
    CREATE TABLE IF NOT EXISTS fk_status_corrections(item_id TEXT,effective_on TEXT,status TEXT,delivered_on TEXT,notes TEXT,source_import_id INTEGER,PRIMARY KEY(item_id,effective_on));
    CREATE TABLE IF NOT EXISTS fk_return_reports(return_id TEXT,item_id TEXT,import_id INTEGER REFERENCES file_imports(id),record TEXT,
      PRIMARY KEY(return_id,import_id));
    CREATE INDEX IF NOT EXISTS return_report_item ON fk_return_reports(item_id);
    CREATE INDEX IF NOT EXISTS tx_item_date ON transactions(item_id,paid_on);
    CREATE INDEX IF NOT EXISTS order_date ON fk_orders(ordered_on);
    ''')
    return db

def tables(name, payload):
    if name.lower().endswith('.csv'):
        try:
            decoded = payload.decode('utf-8-sig')
        except UnicodeDecodeError:
            decoded = payload.decode('cp1252')
        try:
            dialect = csv.Sniffer().sniff(decoded[:8192], delimiters=',;\t')
        except csv.Error:
            dialect = csv.excel
        return {'CSV': list(csv.reader(io.StringIO(decoded), dialect))}
    if name.lower().endswith('.xlsx'):
        import openpyxl
        book = openpyxl.load_workbook(io.BytesIO(payload), read_only=True, data_only=True)
        try:
            result = {}
            for sheet in book:
                # Export dimensions are incorrect: A1/A1:AM1 despite hundreds of rows.
                sheet.reset_dimensions()
                result[sheet.title] = list(sheet.values)
            return result
        finally:
            book.close()
    raise ValueError('Use CSV or XLSX files. Extract ZIP downloads first.')

def columns(headers):
    return {norm(h): i for i, h in enumerate(headers) if text(h)}

def field(row, cols, *names, default=''):
    for name in names:
        index = cols.get(norm(name))
        if index is not None:
            return row[index] if index < len(row) else default
    return default

def header_index(rows):
    for i, row in enumerate(rows[:15]):
        c = columns(row)
        if {'returnid','orderitemid','returnstatus'}<=c.keys():
            return i
        if 'orderitemid' in c and ('orderitemstatus' in c or 'orderstate' in c or 'neftid' in c or 'paymentdate' in c):
            return i
        if 'neftid' in c and any(k.startswith('settlementvalue') for k in c):
            return i
    return None

def parse_file(name, payload):
    sheets = tables(name, payload)
    orders, transactions, returns, errors, warnings, counts = [], [], [], [], [], {}
    summary_net = None
    duration = ''
    for sn, rows in sheets.items():
        if sn == 'Summary of report':
            for row in rows:
                if len(row)>4 and text(row[1])=='Net Bank Settlement (A)':
                    summary_net=money(row[4])
                if len(row)>2 and text(row[1])=='Payment Duration':
                    duration=text(row[2])
            continue
        if sn in ('Help','Report Help','GST_Details'):
            continue
        hi=header_index(rows)
        if hi is None:
            if any(any(text(c) for c in row) for row in rows):
                warnings.append(f'{sn}: unrecognized sheet; not imported')
            continue
        headers=rows[hi]
        cols=columns(headers)
        enriched='orderstate' in cols and 'orderedon' in cols
        is_order='orderitemstatus' in cols or enriched
        is_return={'returnid','orderitemid','returnstatus'}<=cols.keys()
        counts[sn]=0
        get=lambda row,*names,default='': field(row,cols,*names,default=default)
        for rn,row in enumerate(rows[hi+1:],hi+2):
            if not any(text(c) for c in row):
                continue
            # Payment Orders has a third header row containing buyer-sale labels only.
            if not text(get(row,'order item id')) and not text(get(row,'NEFT ID')) and not any(text(c) for c in row[:6]):
                continue
            try:
                raw={f'{i+1}: {text(h)}':text(row[i]) if i<len(row) else '' for i,h in enumerate(headers) if text(h)}
                if is_return:
                    iid=item_id(get(row,'order_item_id'))
                    rid=clean(item_id(get(row,'return_id')),'RI:')
                    sku=sku_id(get(row,'sku'))
                    if not iid or not rid or not sku:
                        raise ValueError('Return ID, order item ID and SKU are required')
                    q=Decimal(text(get(row,'quantity')))
                    if not q.is_finite() or q<=0 or q!=int(q):
                        raise ValueError('Return quantity must be a positive whole number')
                    status=norm(get(row,'return_status'))
                    if not status:raise ValueError('Return status is missing')
                    approved=day(get(row,'return_approval_date','return_requested_date'),True)
                    if not approved:approved=day(get(row,'return_requested_date'))
                    completed=day(get(row,'return_completion_date'),True)
                    cancelled=day(get(row,'return_cancellation_date'),True)
                    if status=='completed' and not completed:raise ValueError('Completed return needs a completion date')
                    if status=='cancelled' and not cancelled:raise ValueError('Cancelled return needs a cancellation date')
                    if any(d and d<approved for d in (completed,cancelled)):
                        raise ValueError('Return completion/cancellation cannot precede approval')
                    returns.append(dict(return_id=rid,item_id=iid,sku=sku,quantity=int(q),status=status,
                        approved_on=approved,completed_on=completed,cancelled_on=cancelled,
                        category=return_category(get(row,'return_type')) or 'Unclassified',
                        completion_type=text(get(row,'return_completion_type')),
                        result=text(get(row,'return_result')),reason=text(get(row,'return_reason')),
                        condition=text(get(row,'final_condition_of_returned_product')),
                        tracking=clean(get(row,'reverse_logistics_tracking_id'),'RTr:'),
                        raw=raw,source_sheet=sn,row_no=rn))
                elif is_order:
                    iid,sku=item_id(get(row,'order_item_id')),sku_id(get(row,'sku'))
                    if not iid or not sku:
                        raise ValueError('Missing order item ID or SKU')
                    q=Decimal(text(get(row,'quantity')))
                    if not q.is_finite() or q<=0 or q!=int(q):
                        raise ValueError('Quantity must be a positive whole number')
                    status=text(get(row,'order_item_status','Order State')).upper().replace(' ','_')
                    if not status:
                        raise ValueError('Order status missing')
                    orders.append(dict(item_id=iid,order_id=text(get(row,'order_id')),sku=sku,
                        title=clean(get(row,'product_title','Product')),ordered_on=day(get(row,'order_date','Ordered On')),
                        quantity=int(q),status=status,delivered_on=day(get(row,'order_delivery_date','delivered_on'),True),
                        dispatched_on=day(get(row,'dispatched_date'),True),return_on=day(get(row,'order_return_approval_date'),True),raw=raw,
                        enriched=enriched,
                        customer={key:text(get(row,label)) for key,label in (
                            ('buyer_name','Buyer name'),('recipient_name','Ship to name'),('address1','Address Line 1'),
                            ('address2','Address Line 2'),('city','City'),('state','State'),('pin','PIN Code'),
                            ('invoice_no','Invoice No.'),('invoice_date','Invoice Date (mm/dd/yy)'),
                            ('invoice_amount','Invoice Amount'),('selling_price','Selling Price Per Item'),
                            ('price_with_contribution','Price inc. FKMP Contribution & Subsidy'))} if enriched else {}))
                else:
                    net_cols=[i for k,i in cols.items() if k.startswith(('banksettlementvalue','settlementvalue'))]
                    if len(net_cols)!=1:
                        raise ValueError('A single bank/settlement value column is required')
                    net=money(row[net_cols[0]])
                    iid=item_id(get(row,'order item id'))
                    neft=text(get(row,'NEFT ID'))
                    if not neft:
                        raise ValueError('NEFT reference missing')
                    pd=day(get(row,'Payment Date'),True)
                    components={norm(h):money(row[i],True) for i,h in enumerate(headers)
                        if i<len(row) and re.search(r'\(\s*Rs\.?\s*\)',text(h),re.I) and not norm(h).startswith(('banksettlementvalue','settlementvalue'))}
                    bank=any(k.startswith('banksettlementvalue') for k in cols)
                    rt,rs=text(get(row,'Return Type')),text(get(row,'Item Return Status'))
                    semantic=dict(item_id=iid,sku=sku_id(get(row,'Seller SKU','SKU')),
                        ordered_on=day(get(row,'Order Date'),True),paid_on=pd,neft=neft,
                        sheet='Orders' if bank else sn,net=net,refund=money(get(row,'Refund (Rs.)'),True),
                        sale=money(get(row,'Sale Amount (Rs.)'),True),protection=money(get(row,'Protection Fund (Rs.)'),True),
                        return_type='' if rt.upper()=='NA' else rt,return_status='' if rs.upper()=='NA' else rs,components=components)
                    # Distinct financial rows share NEFT; NEFT alone is not a row ID.
                    reference=text(get(row,'Claim ID','Campaign / Transaction ID','Transaction ID','Service Order ID','Recall ID'))
                    event=text(get(row,'Type','Service Name','Transaction Name','Neft Type'))
                    fingerprint=digest(semantic|dict(reference=reference,event=event))
                    transactions.append(dict(**semantic,fingerprint=fingerprint,raw=raw,source_sheet=sn,row_no=rn))
                counts[sn]+=1
            except (ValueError,InvalidOperation,IndexError) as exc:
                errors.append(f'{sn}, row {rn}: {exc}')
    if sum(bool(rows) for rows in (orders,transactions,returns))>1:
        errors.append('Orders, settlements and returns must be imported from separate files')
    if not orders and not transactions and not returns:
        errors.append('No recognized data rows found')
    if len({r['return_id'] for r in returns})!=len(returns):
        errors.append('Repeated Return IDs in report; review the source file')
    if returns:
        warnings.append('Return reports add dated logistics evidence, not cash or sellable stock. Import snapshots oldest first; export timestamps are absent. Quantity and SKU discrepancies stay in review; unmatched returns are retained without inventing orders.')
    repeated=[k for k,v in Counter(r['item_id'] for r in orders).items() if v>1]
    if repeated:
        errors.append('Repeated order item IDs in report: '+', '.join(repeated[:5]))
    seen=Counter()
    for r in transactions:
        base=r.pop('fingerprint')
        seen[base]+=1
        r['identity']=base+':'+str(seen[base])
    if any(n>1 for n in seen.values()):
        warnings.append('Identical order financial rows are stored for audit but counted once, including repeated rows within a file.')
    imported_net=sum(r['net'] for r in transactions)
    delta=imported_net-summary_net if summary_net is not None else None
    if delta:
        errors.append(f'Summary differs from imported bank rows by Rs. {rupees(delta):.6f}')
    no_dates=sum(not r['paid_on'] for r in transactions)
    if no_dates:
        warnings.append(f'{no_dates} account entries have no payment date and remain outside dated reports')
    if transactions:
        warnings.append('Identical order financial rows are counted once across overlapping files even if the NEFT reference or return status changes. Different dates, amounts or financial breakdowns remain distinct; review corrections. Account-level entries retain their references.')
    if any(r.get('enriched') for r in orders):
        warnings.append('Customer/invoice CSV: adds address details and updates statuses. Existing delivery, return and cancellation details are preserved. Import snapshots oldest first; this file has no export timestamp to establish freshness. Existing SKU labels and costs are retained when spelling differs.')
    return dict(name=name,kind='returns' if returns else 'orders_details' if any(r.get('enriched') for r in orders) else 'orders' if orders else 'payments',orders=orders,transactions=transactions,returns=returns,
        errors=errors,warnings=warnings,sheets=counts,duration=duration,net=imported_net,
        summary_net=summary_net,summary_delta=delta,digest=hashlib.sha256(payload).hexdigest())

def return_import_checks(db,records):
    checks=[]
    for r in records:
        order=db.execute('SELECT sku,quantity,ordered_on FROM fk_orders WHERE item_id=?',(r['item_id'],)).fetchone()
        issues=[]
        if not order:issues.append('Order report missing')
        else:
            if r['sku']!=order['sku']:issues.append('Return report SKU differs from order')
            if r['quantity']!=order['quantity']:issues.append('Return report quantity differs from order')
            if r['approved_on']<order['ordered_on']:issues.append('Return report date precedes order')
        if issues:checks.append(dict(return_id=r['return_id'],item_id=r['item_id'],issues=issues))
    return checks


def preview(result,db=None):
    out={k:v for k,v in result.items() if k not in ('orders','transactions','returns')}|dict(
        return_count=len(result.get('returns',[])),
        order_count=len(result['orders']),transaction_count=len(result['transactions']),
        sample_orders=[{k:v for k,v in r.items() if k not in ('raw','customer')} for r in result['orders'][:3]],
        sample_transactions=[{k:v for k,v in r.items() if k not in ('raw','components')} for r in result['transactions'][:3]])
    if db is not None and result.get('returns'):
        out['return_checks']=return_import_checks(db,result['returns'])
    return out

def commit_file(db,result,payload):
    from stock_events import queue_orders
    if result['errors']:
        raise ValueError('\n'.join(result['errors'][:20]))
    if db.execute('SELECT 1 FROM file_imports WHERE digest=?',(result['digest'],)).fetchone():
        with db:queue_orders(db,[r['item_id'] for r in result['orders']])
        return dict(duplicate_file=True,added=0,updated=0,skipped=0)
    added=updated=skipped=0
    with db:
        fid=db.execute('INSERT INTO file_imports(name,digest,kind,payload) VALUES (?,?,?,?)',
            (result['name'],result['digest'],result['kind'],payload)).lastrowid
        for r in result.get('returns',[]):
            old=db.execute('SELECT item_id FROM fk_return_reports WHERE return_id=? LIMIT 1',(r['return_id'],)).fetchone()
            if old and old['item_id']!=r['item_id']:
                raise ValueError('Return ID belongs to a different order item: '+r['return_id'])
            db.execute('INSERT INTO fk_return_reports VALUES (?,?,?,?)',(r['return_id'],r['item_id'],fid,json.dumps(r,ensure_ascii=False)))
            added+=not bool(old);updated+=bool(old)
        for r in result['orders']:
            r=dict(r)
            source_raw=json.dumps(r['raw'],ensure_ascii=False)
            old=db.execute('SELECT * FROM fk_orders WHERE item_id=?',(r['item_id'],)).fetchone()
            if old and any(old[k]!=r[k] for k in ('order_id','ordered_on','quantity')):
                raise ValueError('Order identity, date or quantity conflicts for '+r['item_id']+'; review the file before importing')
            if r.get('enriched'):
                previous=db.execute('SELECT details FROM fk_customer_details WHERE item_id=?',(r['item_id'],)).fetchone()
                customer=json.loads(previous['details']) if previous else {}
                customer.update({k:v for k,v in r['customer'].items() if v})
                db.execute('INSERT OR REPLACE INTO fk_customer_details VALUES (?,?,?)',(r['item_id'],json.dumps(customer,ensure_ascii=False),fid))
            if old:
                for key in ('delivered_on','dispatched_on','return_on','title'):
                    if not r[key]:r[key]=old[key]
                if r.get('enriched'):r['sku']=old['sku']
                r['raw']=json.loads(old['raw'])|{k:v for k,v in r['raw'].items() if v}
            db.execute('INSERT OR IGNORE INTO fk_products(sku,title) VALUES (?,?)',(r['sku'],r['title']))
            raw=json.dumps(r['raw'],ensure_ascii=False)
            if old and old['raw']==raw:
                skipped+=1
                continue
            names=['item_id','order_id','sku','title','ordered_on','quantity','status','delivered_on','dispatched_on','return_on']
            db.execute('INSERT OR REPLACE INTO fk_orders VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',tuple(r[k] for k in names)+(raw,fid))
            db.execute('INSERT INTO fk_order_history(item_id,import_id,raw) VALUES (?,?,?)',(r['item_id'],fid,source_raw))
            added+=not bool(old)
            updated+=bool(old)
        for r in result['transactions']:
            old=db.execute('SELECT 1 FROM transactions WHERE identity=?',(r['identity'],)).fetchone()
            if not old:
                db.execute('INSERT INTO transactions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    tuple(r[k] for k in ('identity','item_id','sku','ordered_on','paid_on','neft','sheet','net','refund','sale','protection','return_type','return_status'))+
                    (json.dumps(r['components']),json.dumps(r['raw'],ensure_ascii=False),fid))
                added+=1
            else:
                skipped+=1
            db.execute('INSERT OR IGNORE INTO transaction_sources VALUES (?,?,?,?)',(r['identity'],fid,r['source_sheet'],r['row_no']))
            if r['sku']:
                db.execute('INSERT OR IGNORE INTO fk_products(sku,title) VALUES (?,?)',(r['sku'],''))
        info=preview(result,db)|dict(added=added,updated=updated,skipped=skipped)
        db.execute('UPDATE file_imports SET summary=? WHERE id=?',(json.dumps(info),fid))
        queue_orders(db,[r['item_id'] for r in result['orders']])
    return info

def products(db,on=None):
    on=day(on or today())
    out=[]
    for r in db.execute('SELECT p.*, (SELECT COUNT(*) FROM fk_orders o WHERE o.sku=p.sku) AS orders FROM fk_products p ORDER BY sku'):
        c=db.execute('SELECT * FROM fk_costs WHERE sku=? AND effective_on<=? ORDER BY effective_on DESC LIMIT 1',(r['sku'],on)).fetchone()
        out.append(dict(r)|dict(cost=rupees(c['purchase']) if c else None,packaging=rupees(c['packaging']) if c else None,
            effective_on=c['effective_on'] if c else '',history=[dict(h) for h in db.execute('SELECT * FROM fk_costs WHERE sku=? ORDER BY effective_on DESC',(r['sku'],))]))
    return out

def save_product(db,value,_commit=True):
    sku=sku_id(value.get('sku'))
    if not db.execute('SELECT 1 FROM fk_products WHERE sku=?',(sku,)).fetchone():
        raise ValueError('Unknown SKU')
    policy=value.get('policy','non_returnable')
    if policy not in ('unknown','non_returnable','returnable'):
        raise ValueError('Choose a valid return policy')
    days=None if text(value.get('return_days'))=='' else int(value['return_days'])
    if policy=='returnable' and (days is None or not 0<=days<=365):
        raise ValueError('Set a return window between 0 and 365 days')
    if days is not None and not 0<=days<=365:
        raise ValueError('Invalid return window')
    purchase=None if text(value.get('cost'))=='' else money(value['cost'])
    packaging=None if text(value.get('packaging'))=='' else money(value['packaging'])
    if any(v is not None and v<0 for v in (purchase,packaging)):
        raise ValueError('Costs cannot be negative')
    effective=day(value.get('effective_on') or '0001-01-01')
    with db if _commit else nullcontext():
        db.execute('UPDATE fk_products SET policy=?,return_days=? WHERE sku=?',(policy,days,sku))
        db.execute('INSERT OR REPLACE INTO fk_costs VALUES (?,?,?,?)',(sku,effective,purchase,packaging))

def save_products(db,values):
    if not isinstance(values,list) or not values:
        raise ValueError('Provide at least one changed product')
    seen=set()
    with db:
        for value in values:
            if not isinstance(value,dict):
                raise ValueError('Invalid product update')
            sku=sku_id(value.get('sku'))
            if sku in seen:
                raise ValueError('Repeated SKU in update: '+sku)
            seen.add(sku)
            try:
                save_product(db,value,_commit=False)
            except (ValueError,TypeError) as exc:
                raise ValueError(f'{sku}: {exc}') from None
    return len(values)

def save_manual_return(db,value):
    iid=item_id(value['item_id'])
    if not db.execute('SELECT 1 FROM fk_orders WHERE item_id=?',(iid,)).fetchone():
        raise ValueError('Unknown order item')
    category=value.get('category','Unclassified')
    if category not in ('RTO','RVP','Unclassified'):
        raise ValueError('Choose RTO, RVP or Unclassified')
    effective=day(value.get('effective_on') or today())
    with db:
        db.execute('INSERT OR REPLACE INTO fk_manual_returns VALUES (?,?,?,?)',(iid,effective,category,text(value.get('notes'))))


def save_recovery(db,value):
    iid=item_id(value['item_id'])
    order=db.execute('SELECT quantity,ordered_on FROM fk_orders WHERE item_id=?',(iid,)).fetchone()
    if not order:
        raise ValueError('Unknown order item')
    if 'sellable_units' in value:
        effective=day(value.get('effective_on') or today())
        if effective<order['ordered_on']:
            raise ValueError('Inspection date cannot precede the order date')
        counts=[int(value.get(k,0) or 0) for k in ('sellable_units','damaged_units','missing_units','wrong_units')]
        if any(n<0 for n in counts) or sum(counts)>order['quantity']:
            raise ValueError('Inspected units must be non-negative and cannot exceed order quantity')
        detail=order_detail(db,iid,effective)['order']
        if not detail['returned']:
            raise ValueError('Inspection must be for a flagged return on or after its return date')
        confirmation=None
        if value.get('confirm_extra_received') in (True,'on'):
            active=[r for r in detail['return_reports'] if r['phase']!='cancelled']
            if (len(active)!=1 or not 0<active[0]['quantity']<sum(counts)-counts[2]
                or sum(counts)!=order['quantity'] or effective<active[0]['approved_on']):
                raise ValueError('Confirm only when the complete physical count exceeds the single active return report')
            confirmation=active[0]
        claim=value.get('claim_status','Not filed')
        if claim not in ('Not filed','Pending','Approved','Rejected','Paid'):
            raise ValueError('Invalid claim status')
        with db:
            db.execute('INSERT OR REPLACE INTO fk_recovery VALUES (?,?,?,?)',(iid,effective,'mixed',counts[0]))
            db.execute('INSERT OR REPLACE INTO fk_return_inspections VALUES (?,?,?,?,?,?,?,?,?,?)',
                (iid,effective,*counts,text(value.get('notes')),text(value.get('evidence')),text(value.get('claim_reference')),claim))
            db.execute('DELETE FROM fk_return_quantity_confirmations WHERE item_id=? AND effective_on=?',(iid,effective))
            if confirmation:
                db.execute('INSERT INTO fk_return_quantity_confirmations VALUES (?,?,?,?)',
                           (iid,effective,confirmation['return_id'],confirmation['quantity']))
        return
    state=value['state']
    if state not in ('unconfirmed','sellable','damaged','lost'):
        raise ValueError('Invalid recovery state')
    effective=day(value.get('effective_on') or today())
    quantity=int(value.get('quantity',order['quantity']))
    if not 0<=quantity<=order['quantity'] or (state=='sellable' and quantity==0):
        raise ValueError('Recovered units must be between 1 and the order quantity for sellable returns')
    # Route legacy callers through the same validation and inspection record.
    if db.execute('SELECT 1 FROM fk_return_inspections WHERE item_id=? AND effective_on=?',(iid,effective)).fetchone():
        raise ValueError('An inspection already exists for this date. Update the inspection form to preserve its evidence.')
    counts=dict(sellable_units=0,damaged_units=0,missing_units=0,wrong_units=0)
    if state!='unconfirmed':
        counts[{'sellable':'sellable_units','damaged':'damaged_units','lost':'missing_units'}[state]]=quantity
    save_recovery(db,dict(value,**counts))

def offer_details(payments):
    totals={k:None for k in ('offer_total','offer_my_share','offer_adjustments')}
    names={'offer_total':'totalofferamountrs','offer_my_share':'mysharers','offer_adjustments':'offeradjustmentsrs'}
    evidence=False
    applied=False
    seller=False
    buyer_total=buyer_share=None
    for payment in payments:
        components=json.loads(payment['components'])
        raw=json.loads(payment['raw'])
        present={norm(label.split(': ',1)[-1]) for label,value in raw.items() if text(value).upper() not in ('','NA','NOT AVAILABLE')}
        for key,name in names.items():
            if name in components and name in present:
                totals[key]=(totals[key] or 0)+components[name]
                if key!='offer_adjustments':
                    evidence=True
                applied=applied or bool(components[name])
                seller=seller or (key=='offer_my_share' and components[name]<0)
        # Buyer details identify an applied offer even on a zero settlement row.
        # They describe the order and must never be added across payment rows.
        for label,value in raw.items():
            name=norm(label.split(': ',1)[-1])
            if name in ('totalofferamount','myshare') and text(value).upper() not in ('','NA','NOT AVAILABLE'):
                try:
                    amount=money(value)
                except (ValueError,InvalidOperation):
                    continue
                evidence=True
                applied=applied or bool(amount)
                seller=seller or (name=='myshare' and amount<0)
                if name=='totalofferamount':
                    buyer_total=amount
                else:
                    buyer_share=amount
    return totals|dict(offer_status='Applied' if applied else 'None' if evidence else 'Unknown',
        offer_seller_funded=seller,offer_buyer_total=buyer_total,offer_buyer_my_share=buyer_share,
        offer_flipkart_share=totals['offer_total']+totals['offer_my_share'] if totals['offer_total'] is not None and totals['offer_my_share'] is not None else None)


def reconciled_transactions(db):
    """Keep original imports; count an identical order financial event only once."""
    rows=[dict(r) for r in db.execute('SELECT t.*,i.name AS source FROM transactions t JOIN file_imports i ON i.id=t.import_id ORDER BY paid_on,import_id,identity')]
    def component_key(name):
        # Flipkart adds changing column-letter suffixes to these headings in
        # different exports (for example marketplacefeerssumuah/vai). They
        # are the same financial component and must not split a duplicate.
        for prefix in ('marketplacefeerssum','discountinmpfeesrs',
                       'gstondiscountrs18','totaldiscountinmpfeers',
                       'offeradjustmentrs'):
            if name.startswith(prefix):
                return prefix
        return name
    def key(row):
        if not row['item_id']:
            return row['identity']
        components={component_key(k):v for k,v in json.loads(row['components']).items() if v}
        raw=json.loads(row['raw'])
        fields={norm(k.split(': ',1)[-1]):text(v) for k,v in raw.items()}
        refs={k:fields[k] for k in ('claimid','campaigntransactionid','transactionid','serviceorderid','recallid') if fields.get(k)}
        return digest({k:row[k] for k in ('item_id','sku','ordered_on','paid_on','sheet','net','refund','sale','protection')}|dict(components=components,references=refs))
    groups=defaultdict(list)
    for row in rows:
        groups[key(row)].append(row)
    kept=[];duplicates=[]
    for group in groups.values():
        # Prefer the real bank reference to a preliminary disbursement status.
        canonical=max(group,key=lambda r:(not r['neft'].upper().startswith('DISBURSEMENT_'),r['import_id']))
        kept.append(canonical)
        duplicates.extend(r|dict(duplicate_of=canonical['identity']) for r in group if r['identity']!=canonical['identity'])
    return sorted(kept,key=lambda r:(r['paid_on'],r['identity'])),duplicates


def payment_fingerprint(payments):
    return digest(sorted([digest({k:r[k] for k in ('item_id','paid_on','net','sale','refund','protection','components')}) for r in payments]))


def save_status_correction(db,value):
    iid=item_id(value['item_id']);status=value.get('status','')
    allowed=('','APPROVED','READY_TO_DISPATCH','SHIPPED','DELIVERED','CANCELLED','REJECTED','RETURN_REQUESTED','RETURNED')
    if status not in allowed:
        raise ValueError('Invalid order status')
    order=db.execute('SELECT * FROM fk_orders WHERE item_id=?',(iid,)).fetchone()
    if not order:raise ValueError('Unknown order item')
    effective=day(value.get('effective_on') or today())
    if effective<order['ordered_on']:raise ValueError('Correction date cannot precede the order date')
    delivered=day(value.get('delivered_on'),True)
    if delivered and (delivered<order['ordered_on'] or delivered>effective):
        raise ValueError('Delivery date must be between order date and correction date')
    notes=text(value.get('notes'))
    if status and not notes:raise ValueError('Please give a reason for the correction')
    if str(value.get('source_import_id'))!=str(order['import_id']):
        raise ValueError('Order report changed. Reopen the order before correcting it.')
    with db:
        db.execute('INSERT OR REPLACE INTO fk_status_corrections VALUES (?,?,?,?,?,?)',(iid,effective,status,delivered,notes,order['import_id']))


def save_payment_review(db,value):
    iid=item_id(value['item_id']);status=value.get('status','auto')
    if status not in ('auto','confirmed','review'):
        raise ValueError('Invalid review choice')
    if not db.execute('SELECT 1 FROM fk_orders WHERE item_id=?',(iid,)).fetchone():
        raise ValueError('Unknown order item')
    effective=day(value.get('as_of') or today())
    payments=[r for r in reconciled_transactions(db)[0] if r['item_id']==iid and r['paid_on'] and r['paid_on']<=effective]
    if status=='confirmed' and not payments:
        raise ValueError('No imported settlement entries to confirm')
    fingerprint=payment_fingerprint(payments)
    if value.get('fingerprint')!=fingerprint:
        raise ValueError('Payments changed. Reopen this order before reviewing.')
    with db:
        db.execute('INSERT OR REPLACE INTO fk_payment_reviews VALUES (?,?,?,?,?)',(iid,fingerprint,status,text(value.get('notes')),effective))
        db.execute('INSERT OR REPLACE INTO fk_payment_review_history VALUES (?,?,?,?,?)',(iid,effective,fingerprint,status,text(value.get('notes'))))


def save_partial_refund_review(db,value):
    iid=item_id(value['item_id']);effective=day(value.get('as_of') or today())
    confirmed=value.get('confirmed')
    if not isinstance(confirmed,bool):raise ValueError('Choose whether to confirm the partial refund')
    with db:
        db.execute('BEGIN IMMEDIATE')
        order=order_detail(db,iid,effective)['order']
        fingerprint=order['payment_fingerprint']
        if value.get('fingerprint')!=fingerprint:
            raise ValueError('Payments changed. Reopen this order before reviewing.')
        if not order['partial_refund_eligible']:raise ValueError('No partial refund to confirm')
        db.execute('INSERT OR REPLACE INTO fk_partial_refund_reviews VALUES (?,?,?,?,?)',
                   (iid,effective,fingerprint,int(confirmed),text(value.get('notes'))))


def tracking_details(raw):
    fields={norm(k.split(': ',1)[-1]):text(v) for k,v in raw.items()}
    def value(*keys):
        for key in keys:
            v=fields.get(key,'')
            if v and v.upper() not in ('NA','N/A','NOT AVAILABLE'):
                return re.sub(r'^(?:DTr:|RTr:)', '',v,flags=re.I).strip()
        return ''
    return dict(forward_tracking_id=value('trackingid','deliverytrackingid','forwardtrackingid'),
                reverse_tracking_id=value('reversetrackingid','returntrackingid','reverseshippingtrackingid'))


def settlement_row_type(row):
    components=row['components']
    if isinstance(components,str):
        components=json.loads(components)
    if row['refund'] or row['protection'] or row['return_type']:
        return 'Return / adjustment'
    if row['sale']>0 and components.get('totalofferamountrs',0)==0:
        return 'Sale settlement'
    if row['sale']==0 and components.get('totalofferamountrs',0)>0:
        return 'Offer settlement'
    return 'Other settlement'


def payout_reviews(payments):
    groups=defaultdict(list)
    for row in payments:
        groups[(row['neft'],row['paid_on'],row['sheet'])].append(row)
    results=[]
    primary=('saleamountrs','totalofferamountrs','mysharers','customeraddonsamountrs',
             'marketplacefeerssumvai','taxesrs','offeradjustmentsrs','protectionfundrs','refundrs')
    for (reference,paid_on,sheet),rows in groups.items():
        if len(rows)<2:
            continue
        types=[settlement_row_type(r) for r in rows]
        balanced=True
        for row in rows:
            c=json.loads(row['components']) if isinstance(row['components'],str) else row['components']
            c=dict(c)
            fees=[v for k,v in c.items() if k.startswith('marketplacefeerssum')]
            if len(fees)==1:c['marketplacefeerssumvai']=fees[0]
            balanced=balanced and all(k in c for k in primary) and sum(c.get(k,0) for k in primary)==row['net']
        accepted=(len(rows)==2 and bool(reference) and bool(paid_on)
                  and sorted(types)==['Offer settlement','Sale settlement']
                  and all(r['net']>0 for r in rows) and balanced)
        results.append(dict(reference=reference,paid_on=paid_on,sheet=sheet,rows=len(rows),
                            net=sum(r['net'] for r in rows),accepted=accepted,
                            reason='Sale + offer payout verified' if accepted else 'Multiple rows in one payout need review'))
    return results


def offer_summary(rows):
    return dict(applied_orders=sum(r['offer_status']=='Applied' for r in rows),
        no_offer_orders=sum(r['offer_status']=='None' for r in rows),
        unknown_orders=sum(r['offer_status']=='Unknown' for r in rows),
        seller_funded_orders=sum(r['offer_seller_funded'] for r in rows),
        **{key:sum(r[key] for r in rows if r[key] is not None) if any(r[key] is not None for r in rows) else None
           for key in ('offer_total','offer_my_share','offer_flipkart_share','offer_adjustments')})


def sku_summary(rows):
    grouped=defaultdict(list)
    for row in rows:
        grouped[row['sku']].append(row)
    result=[]
    for sku,items in sorted(grouped.items()):
        units=Counter()
        for r in items:
            bucket=r['return_category'] if r['returned'] else 'Delivered' if r['status']=='DELIVERED' else 'Cancelled' if r['status'] in ('CANCELLED','REJECTED') else 'Other'
            units[bucket]+=r['quantity']
        recognized=[r for r in items if r['profit'] is not None]
        provisional=[r for r in items if r['provisional'] is not None]
        settled=[r for r in items if r['payment_count']]
        profit=sum(r['profit'] for r in recognized) if recognized else None
        recognized_units=sum(r['quantity'] for r in recognized)
        recognized_net=sum(r['net'] for r in recognized)
        result.append(dict(sku=sku,title=items[0]['title'],orders=len(items),units=sum(r['quantity'] for r in items),
            delivered_units=units['Delivered'],rvp_units=units['RVP'],rto_units=units['RTO'],
            unclassified_units=units['Unclassified'],mixed_units=units['Mixed'],cancelled_units=units['Cancelled'],other_units=units['Other'],
            processed_units=sum(units[k] for k in ('Delivered','RVP','RTO','Unclassified','Mixed')),
            received=sum(r['net'] for r in items),profit=profit,
            provisional=sum(r['provisional'] for r in provisional) if provisional else None,
            recognized_orders=len(recognized),recognized_units=recognized_units,
            profit_per_unit=profit/recognized_units if recognized_units else None,
            margin=profit/recognized_net*100 if profit is not None and recognized_net>0 else None,
            paid_orders=len(settled),paid_units=sum(r['quantity'] for r in settled),
            unpaid_orders=sum(not r['payment_count'] and not r['excluded'] for r in items),review_orders=sum(r['state']=='Review' for r in items),
            excluded_orders=sum(r['excluded'] for r in items),
            missing_cost_orders=sum('Purchase cost missing' in r['issues'] or 'Packaging cost missing' in r['issues'] for r in items),
            recovered_units=sum(r['recovered_quantity'] for r in items if r['returned']),
            charged_purchase=sum(r['purchase_total'] for r in recognized),charged_packaging=sum(r['packaging'] for r in recognized),
            last_payment=max((r['last_payment'] for r in items),default=''))|offer_summary(items))
    return result


def return_reports(db,as_of):
    """Latest snapshot per Return ID, projected through dated lifecycle events."""
    latest={}
    for row in db.execute('SELECT r.*,i.name AS source FROM fk_return_reports r JOIN file_imports i ON i.id=r.import_id ORDER BY r.import_id'):
        latest[row['return_id']]=json.loads(row['record'])|dict(import_id=row['import_id'],source=row['source'])
    out=[]
    for row in latest.values():
        if row['approved_on']>as_of:continue
        phase=row['status']
        if phase in ('completed','cancelled'):phase='init'
        events=[(row['completed_on'],'completed'),(row['cancelled_on'],'cancelled')]
        events=[e for e in events if e[0] and e[0]<=as_of]
        if events:phase=max(events)[1]
        out.append(row|dict(phase=phase,received=phase=='completed' and norm(row['completion_type'])=='delivered'))
    return out


def report(db,start='',end='',as_of=None,sku='',_item_id=None,_transactions=None):
    as_of=day(as_of or today())
    dispatch_cost=inventory_costs(db,'flipkart',as_of)
    start=day(start) if start else '0001-01-01'
    end=day(end) if end else as_of
    if start>end:
        raise ValueError('Start date must be before end date')
    policies={r['sku']:dict(r) for r in db.execute('SELECT * FROM fk_products')}
    customers={r['item_id']:json.loads(r['details'])|dict(source=r['source']) for r in db.execute('SELECT c.*,i.name AS source FROM fk_customer_details c JOIN file_imports i ON i.id=c.import_id')}
    costs=defaultdict(list)
    for r in db.execute('SELECT * FROM fk_costs ORDER BY effective_on'):
        costs[r['sku']].append(dict(r))
    recoveries={r['item_id']:dict(r) for r in db.execute('SELECT * FROM fk_recovery WHERE effective_on<=? ORDER BY effective_on',(as_of,))}
    manual_returns={r['item_id']:dict(r) for r in db.execute('SELECT * FROM fk_manual_returns WHERE effective_on<=? ORDER BY effective_on',(as_of,))}
    unique_tx,duplicate_tx=_transactions if _transactions is not None else reconciled_transactions(db)
    duplicate_counts=Counter(r['item_id'] for r in duplicate_tx if r['paid_on'] and r['paid_on']<=as_of)
    corrections={r['item_id']:dict(r) for r in db.execute('SELECT * FROM fk_status_corrections WHERE effective_on<=? ORDER BY effective_on',(as_of,))}
    reviews={r['item_id']:dict(r) for r in db.execute('SELECT * FROM fk_payment_review_history WHERE effective_on<=? ORDER BY effective_on',(as_of,))}
    refund_reviews={r['item_id']:dict(r) for r in db.execute('SELECT * FROM fk_partial_refund_reviews WHERE effective_on<=? ORDER BY effective_on',(as_of,))}
    inspections={(r['item_id'],r['effective_on']):dict(r) for r in db.execute('SELECT * FROM fk_return_inspections WHERE effective_on<=?',(as_of,))}
    quantity_confirmations={(r['item_id'],r['effective_on']):(r['return_id'],r['reported_quantity'])
                            for r in db.execute('SELECT * FROM fk_return_quantity_confirmations WHERE effective_on<=?',(as_of,))}
    logistics=defaultdict(list)
    return_exceptions=[]
    order_identities={r['item_id']:dict(r) for r in db.execute('SELECT item_id,sku,quantity,ordered_on FROM fk_orders')}
    for r in return_reports(db,as_of):
        order=order_identities.get(r['item_id'])
        mismatch=[]
        if order:
            if r['sku']!=order['sku']:mismatch.append('Return report SKU differs from order')
            if r['quantity']!=order['quantity']:mismatch.append('Return report quantity differs from order')
            if r['approved_on']<order['ordered_on']:mismatch.append('Return report date precedes order')
        else:mismatch.append('Order report missing')
        logistics[r['item_id']].append(r|dict(issues=mismatch,reported_issues=list(mismatch),resolved_issues=[]))
    # Resolve matching once, before status, receipt, review queues and totals use
    # it. Keep the original checks alongside the effective checks for auditing.
    matched_split_returns=set()
    for iid,records in logistics.items():
        active=[r for r in records if r['phase']!='cancelled']
        order=order_identities.get(iid)
        recovery_row=recoveries.get(iid,{})
        inspection=inspections.get((iid,recovery_row.get('effective_on','')))
        confirmation=quantity_confirmations.get((iid,recovery_row.get('effective_on','')))
        split_matches=bool(order and inspection and len(active)>1
            and sum(r['quantity'] for r in active)==order['quantity']
            and len({r['tracking'] for r in active if r['tracking']})==len(active)
            and all(r['phase']=='completed' and r['quantity']>0
                    and r['completed_on'] and inspection['effective_on']>=r['completed_on']
                    and r['issues']==['Return report quantity differs from order'] for r in active)
            and sum(inspection[k] for k in ('sellable','damaged','wrong'))==order['quantity'])
        if split_matches:matched_split_returns.add(iid)
        for r in records:
            confirmed=confirmation==(r['return_id'],r['quantity'])
            r['quantity_confirmed']=confirmed
            explained=bool(order and inspection and len(active)==1 and r in active and
                inspection['effective_on']>=r['approved_on'] and
                0<r['quantity']<order['quantity'] and
                sum(inspection[k] for k in ('sellable','damaged','missing','wrong'))==order['quantity'] and
                (inspection['sellable']<=r['quantity'] or confirmed))
            if explained or split_matches and r in active:
                issue='Return report quantity differs from order'
                r['issues']=[v for v in r['issues'] if v!=issue]
                r['resolved_issues']=[issue]
            if r['issues']:
                return_exceptions.append({k:r[k] for k in ('return_id','item_id','sku','quantity','phase','source','issues')})
    tx=[r for r in unique_tx if r['paid_on'] and r['paid_on']<=as_of]
    grouped=defaultdict(list)
    for r in tx:
        if r['item_id']:
            grouped[r['item_id']].append(r)
    rows=[]
    reasons=Counter()
    order_sql='SELECT * FROM fk_orders WHERE ordered_on BETWEEN ? AND ?'
    order_args=[start,end]
    if _item_id is not None:
        order_sql+=' AND item_id=?';order_args.append(_item_id)
    for record in db.execute(order_sql+' ORDER BY ordered_on DESC,item_id',order_args):
        o=dict(record)
        reported_status=o['status']
        correction=corrections.get(o['item_id'])
        correction_applies=bool(correction and correction['status'] and correction['source_import_id']==o['import_id'])
        if correction_applies:
            o['status']=correction['status']
            if correction['status']=='DELIVERED' and correction['delivered_on']:o['delivered_on']=correction['delivered_on']
        return_records=logistics.get(o['item_id'],[])
        active_returns=[r for r in return_records if r['phase']!='cancelled']
        valid_returns=[r for r in active_returns if not r['issues']]
        logistics_completed=bool(valid_returns) and len(valid_returns)==len(active_returns) and all(r['phase']=='completed' for r in valid_returns)
        if valid_returns and len(valid_returns)==len(active_returns) and not correction_applies:
            o['status']='RETURNED' if logistics_completed else 'RETURN_REQUESTED'
        if sku and o['sku']!=sku:
            continue
        p=grouped[o['item_id']]
        fingerprint=payment_fingerprint(p)
        payment_review=reviews.get(o['item_id'])
        review_applies=bool(payment_review and payment_review['fingerprint']==fingerprint and payment_review['effective_on']<=as_of)
        payout_review=payout_reviews(p)
        policy=policies[o['sku']]
        c=next((r for r in reversed(costs[o['sku']]) if r['effective_on']<=o['ordered_on']),None)
        net=sum(r['net'] for r in p)
        status_return='RETURN' in o['status'] and (correction_applies or not o['return_on'] or o['return_on']<=as_of)
        ret=[r for r in p if r['return_type'] or r['refund']<0]
        return_received=o['item_id'] in matched_split_returns or any(norm(r['return_status'])=='productdelivered' for r in ret) or bool(valid_returns) and len(valid_returns)==len(active_returns) and all(r['received'] for r in valid_returns)
        manual=manual_returns.get(o['item_id'])
        if correction_applies and o['status']=='DELIVERED':manual=None
        returned=bool(ret) or status_return or bool(manual) or bool(active_returns)
        return_kind=next((r['return_type'] for r in reversed(ret) if r['return_type']),'Order return' if status_return else '')
        categories={return_category(r['return_type']) for r in ret if return_category(r['return_type']) in ('RTO','RVP')}
        categories.update(r['category'] for r in active_returns if r['category'] in ('RTO','RVP'))
        if manual and manual['category'] in ('RTO','RVP'):
            categories.add(manual['category'])
        category='Mixed' if len(categories)>1 else next(iter(categories)) if categories else 'Unclassified' if returned else ''
        recovery_row=recoveries.get(o['item_id'],{})
        recovery=recovery_row.get('state','unconfirmed')
        recovered_quantity=recovery_row.get('quantity',0) if recovery in ('sellable','mixed') else 0
        inspection=inspections.get((o['item_id'],recovery_row.get('effective_on','')))
        inspected=dict(inspection) if inspection else dict(sellable=recovered_quantity,
            damaged=o['quantity'] if recovery=='damaged' else 0,
            missing=o['quantity'] if recovery=='lost' else 0,wrong=0,notes='',evidence='',claim_reference='',claim_status='Not filed')
        awaiting=o['quantity']-sum(inspected[k] for k in ('sellable','damaged','missing','wrong'))
        # Seller workflow: received goods are resellable unless an adverse
        # inspection says otherwise. Keep the assumption separate from inspections.
        default_resellable=returned and return_received and len(active_returns)<=1 and not any(r['issues'] for r in active_returns)
        assumed_sellable=awaiting if default_resellable else 0
        charged_units=o['quantity']-recovered_quantity-assumed_sellable if returned else o['quantity']
        cancelled=o['status'] in ('CANCELLED','REJECTED')
        credited_sale=sum(r['sale'] for r in p if r['sale']>0)
        refunded_sale=-sum(r['refund'] for r in p)
        cancellation_refunded=bool(cancelled and not active_returns and not o['dispatched_on'] and credited_sale>0 and refunded_sale==credited_sale and net<=0)
        if cancellation_refunded:charged_units=0
        issues=[]
        for r in active_returns:
            issues.extend(issue for issue in r['issues'] if issue not in issues)
        compatible_return_correction=bool(correction_applies and
            (o['status']=='RETURN_REQUESTED' or o['status']=='RETURNED' and
             (logistics_completed or inspection and awaiting==0 and
              all(inspection['effective_on']>=r['approved_on'] for r in active_returns))))
        if active_returns and correction_applies and not compatible_return_correction:
            issues.append('Order correction conflicts with active return report')
        if len(active_returns)>1 and o['item_id'] not in matched_split_returns:
            issues.append('Multiple active Return IDs need review')
        # An undocumented outcome code alone is not evidence of another shipment
        # once an RTO is completed and received. Explicit replacements still block.
        if active_returns and any(norm(r['result']) in ('replace','replacement','exchange') or
                (norm(r['result'])!='refund' and not (r['category']=='RTO' and r['received']))
                for r in active_returns):
            issues.append('Return replacement or unknown outcome needs review')
        if active_returns and any(r['category'] not in ('RTO','RVP') for r in active_returns):
            issues.append('Return report type unconfirmed')
        if return_records and not active_returns and status_return:
            issues.append('Cancelled return request conflicts with order return status')
        if correction_applies and o['status']=='DELIVERED' and ret:
            issues.append('Delivered correction conflicts with return settlement')
        purchase=c['purchase'] if c else None
        shared=dispatch_cost(o['item_id'],o['ordered_on'],reported_status,o['dispatched_on'],quantity=o['quantity'])
        if shared is not None:
            purchase=None if shared['total'] is None else int((Decimal(shared['total'])*(SCALE//100)/shared['quantity']).quantize(Decimal('1'),rounding=ROUND_HALF_UP))
            if shared.get('issue') and charged_units:issues.append(shared['issue'])
        component_inspected=bool(shared and shared.get('component_inspected'))
        packaging=c['packaging'] if c else None
        if cancellation_refunded:purchase=0;packaging=0
        excluded=cancelled and not p and not active_returns
        sale_paid=any(r['sale']>0 and r['net']>0 for r in p)
        if not excluded:
            if not p:
                issues.append('Awaiting settlement')
            elif not returned and not sale_paid and not cancellation_refunded:
                issues.append('Sale payment not evidenced')
            if purchase is None and charged_units:
                issues.append('Purchase cost missing')
            if packaging is None:
                issues.append('Packaging cost missing')
            if cancelled and not cancellation_refunded:
                issues.append('Cancelled order has settlements')
            if any(r['sku'] and r['sku']!=o['sku'] for r in p):
                issues.append('Payment SKU differs from order')
            if any(not r['accepted'] for r in payout_review) and not cancellation_refunded:
                issues.append('Multiple rows in one payout need review')
            if 'REPLACE' in o['status'] or 'EXCHANGE' in o['status']:
                issues.append('Replacement costs need review')
            if returned:
                if awaiting>assumed_sellable and not cancellation_refunded and not component_inspected:
                    issues.append('Return inspection incomplete')
                if o['status']=='RETURN_REQUESTED' and not return_received and not logistics_completed and not (inspection and awaiting==0 and all(inspection['effective_on']>=r['approved_on'] for r in active_returns)):
                    issues.append('Return still requested')
            else:
                if policy['policy']=='unknown':
                    issues.append('Return policy unconfirmed')
                elif policy['policy']=='returnable':
                    if not o['delivered_on'] or o['delivered_on']>as_of:
                        issues.append('Delivery date needed')
                    elif (date.fromisoformat(o['delivered_on'])+timedelta(days=policy['return_days'])).isoformat()>=as_of:
                        issues.append('Return window open')
        refunded=-sum(r['refund'] for r in p)
        partial_refund_eligible=returned and 0<refunded<credited_sale
        refund_review=refund_reviews.get(o['item_id'])
        partial_refund_confirmed=bool(partial_refund_eligible and refund_review and
                                      refund_review['confirmed'] and refund_review['fingerprint']==fingerprint)
        if returned and credited_sale>0 and refunded<credited_sale and not partial_refund_confirmed:
            issues.append('Return refund appears incomplete')
        purchase_total=0 if charged_units==0 else None if purchase is None else purchase*charged_units
        if charged_units and shared is not None and shared['total'] is not None:
            purchase_total=int((Decimal(shared['total'])*(SCALE//100)*charged_units/shared['quantity']).quantize(Decimal('1'),rounding=ROUND_HALF_UP))
        if component_inspected and not cancellation_refunded:
            purchase_total=shared['retained_total']*(SCALE//100)
        loss_evidenced=returned and (any(inspected[k]>0 for k in ('damaged','missing','wrong')) or component_inspected and purchase_total>0)
        estimated=net-purchase_total-packaging if (p or loss_evidenced) and purchase_total is not None and packaging is not None and (not cancelled or cancellation_refunded) else None
        if review_applies and payment_review['status']=='confirmed':
            issues=[issue for issue in issues if issue!='Multiple rows in one payout need review' and not (issue=='Sale payment not evidenced' and sum(r['net'] for r in p)>0)]
        if review_applies and payment_review['status']=='review':
            issues.append('Payments manually flagged for review')
        blocking_issues=[issue for issue in issues if not (loss_evidenced and issue in ('Awaiting settlement','Return still requested'))]
        recognized=estimated if not blocking_issues and not excluded else None
        reasons.update(issues)
        last_return=ret[-1] if ret else None
        shipment=tracking_details(json.loads(o['raw']))
        reverse_ids=sorted({r['tracking'] for r in active_returns if r['tracking']})
        if reverse_ids:shipment['reverse_tracking_id']=' / '.join(reverse_ids)
        logistics_status=('Return completed' if logistics_completed else 'Return active') if active_returns else ''
        if logistics_completed:logistics_status+=' · Received' if return_received else ' · Receipt unconfirmed'
        if any(r['issues'] for r in active_returns):logistics_status='Return data needs review'
        rows.append({k:v for k,v in o.items() if k not in ('raw','import_id')}|shipment|dict(reported_status=reported_status,status_correction=correction,status_correction_applies=correction_applies,source_import_id=o['import_id'],cancellation_refunded=cancellation_refunded,net=net,
            duplicate_payment_count=duplicate_counts[o['item_id']],payment_review=payment_review,payment_review_applies=review_applies,payment_fingerprint=fingerprint,payout_reviews=payout_review,payment_count=len(p),last_payment=p[-1]['paid_on'] if p else '',profit=recognized,provisional=estimated,
            purchase_total=purchase_total,packaging=packaging,policy=policy['policy'],returned=returned,
            return_type=return_kind,return_status=logistics_status or (last_return['return_status'] if last_return else ''),return_reports=[{k:v for k,v in r.items() if k!='raw'} for r in return_records],
            return_received=return_received,
            return_category=category,purchase_unit=purchase,cost_effective_on=shared.get('effective_on','') if shared is not None else c['effective_on'] if c else '',
            cost_source=shared['source'] if shared is not None else 'marketplace',
            component_inspected=component_inspected,
            partial_refund_eligible=partial_refund_eligible,partial_refund_confirmed=partial_refund_confirmed,
            refund_review=refund_review,refund_amount=refunded,credited_sale=credited_sale,
            cost_units_charged=charged_units,assumed_sellable_units=assumed_sellable,manual_return=manual,
            recovery=recovery,recovered_quantity=recovered_quantity,issues=issues,excluded=excluded,
            inspection=inspected,awaiting_inspection_units=awaiting if returned else 0,
            inspection_on=recovery_row.get('effective_on',''),
            payment_status='Settlements recorded' if p else 'Unpaid',customer=customers.get(o['item_id'],{}),
            state='Excluded' if excluded else 'Loss recorded' if recognized is not None and not p else 'Recognized' if recognized is not None else 'Review' if p else 'Unpaid')|offer_details(p))
    shipment_details={r['item_id']:dict(order_id=r['order_id'])|tracking_details(json.loads(r['raw'])) for r in db.execute('SELECT item_id,order_id,raw FROM fk_orders')}
    all_ids=set(shipment_details)
    unmatched=[r for r in tx if r['item_id'] and r['item_id'] not in all_ids]
    account=[r for r in tx if not r['item_id']]
    undated=[r for r in unique_tx if not r['paid_on']]
    dates=db.execute('SELECT MIN(ordered_on),MAX(ordered_on) FROM fk_orders').fetchone()
    return_totals={}
    for category in ('RTO','RVP','Unclassified','Mixed'):
        subset=[r for r in rows if r['return_category']==category]
        recognized_subset=[r for r in subset if r['profit'] is not None]
        return_totals[category]=dict(orders=len(subset),received=sum(r['net'] for r in subset),
            recognized_orders=len(recognized_subset),review_orders=sum(bool(r['issues']) for r in subset),
            profit=sum(r['profit'] for r in recognized_subset) if recognized_subset else None,
            units=sum(r['quantity'] for r in subset),
            **{k+'_units':sum(r['inspection'][k] for r in subset) for k in ('sellable','damaged','missing','wrong')},
            awaiting_units=sum(r['awaiting_inspection_units'] for r in subset),
            assumed_sellable_units=sum(r['assumed_sellable_units'] for r in subset),
            loss_cost=sum(r['purchase_unit']*sum(r['inspection'][k] for k in ('damaged','missing','wrong')) for r in subset if r['purchase_unit'] is not None),
            loss_cost_unknown=sum(r['purchase_unit'] is None and any(r['inspection'][k] for k in ('damaged','missing','wrong')) for r in subset),
            pending_claims=sum(r['inspection']['claim_status'] in ('Pending','Approved') for r in subset))
    return dict(orders=rows,sku_totals=sku_summary(rows),offers=offer_summary(rows),unmatched=unmatched,account=account,undated=undated,return_report_exceptions=return_exceptions,
        settlements=[{k:v for k,v in r.items() if k not in ('raw','components')}|shipment_details.get(r['item_id'],{})|dict(return_category=return_category(r['return_type']) or ('Unclassified' if r['refund']<0 else '')) for r in tx],issues=dict(reasons),return_totals=return_totals,
        as_of=as_of,start=start,end=end,first_order=dates[0],last_order=dates[1],
        totals=dict(orders=len(rows),paid_orders=sum(bool(r['payment_count']) for r in rows),
            unpaid_orders=sum(not r['payment_count'] and not r['excluded'] for r in rows),
            excluded_orders=sum(r['excluded'] for r in rows),recognized_orders=sum(r['profit'] is not None for r in rows),
            review_orders=sum(bool(r['issues']) for r in rows),received=sum(r['net'] for r in rows),
            profit=sum(r['profit'] for r in rows if r['profit'] is not None) if any(r['profit'] is not None for r in rows) else None,
            bank_total=sum(r['net'] for r in tx),account_net=sum(r['net'] for r in account),
            unmatched_net=sum(r['net'] for r in unmatched),
            tax_credits=sum(sum(v for k,v in json.loads(r['components']).items() if k.startswith(('inputgsttcscredits','incometaxcredits'))) for r in tx)))

def order_detail(db,iid,as_of=None):
    o=db.execute('SELECT * FROM fk_orders WHERE item_id=?',(item_id(iid),)).fetchone()
    if not o:
        raise ValueError('Unknown order item')
    unique_tx,duplicates=reconciled_transactions(db)
    rows=report(db,o['ordered_on'],o['ordered_on'],as_of,_item_id=o['item_id'],_transactions=(unique_tx,duplicates))['orders']
    order=next(r for r in rows if r['item_id']==o['item_id'])
    payments=[]
    for r in unique_tx:
        if r['item_id']!=o['item_id']:
            continue
        value=dict(r)
        value['settlement_type']=settlement_row_type(value)
        value['raw']=json.loads(value['raw'])
        value['components']=json.loads(value['components'])
        value['return_category']=return_category(value['return_type']) or ('Unclassified' if value['refund']<0 else '')
        payments.append(value)
    return dict(order=order,transactions=payments,duplicate_transactions=[r for r in duplicates if r['item_id']==o['item_id']],raw=json.loads(o['raw']),
        return_history=[dict(r)|dict(record=json.loads(r['record'])) for r in db.execute('SELECT r.*,i.name AS source FROM fk_return_reports r JOIN file_imports i ON i.id=r.import_id WHERE r.item_id=? ORDER BY r.import_id DESC,r.return_id',(o['item_id'],))],
        inspections=[dict(r) for r in db.execute('SELECT * FROM fk_return_inspections WHERE item_id=? ORDER BY effective_on DESC',(o['item_id'],))],
        history=[dict(r) for r in db.execute('SELECT h.*,i.name AS source FROM fk_order_history h JOIN file_imports i ON i.id=h.import_id WHERE item_id=? ORDER BY h.id',(o['item_id'],))])
