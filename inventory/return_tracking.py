"""Marketplace delivery evidence and component-level warehouse returns."""
import csv
import io
import json
import sqlite3
import uuid
from contextlib import closing
from decimal import Decimal, ROUND_HALF_UP

from business import attachment, dated, required
from core import canonical, integer, next_reference, post_stock, today
from selling_accounts import read_accounts
from return_components import saved_inspections


CONDITIONS = ('sellable', 'damaged', 'missing', 'wrong')


def included_in_opening(db,account,item):
    return db.execute('SELECT 1 FROM marketplace_return_opening WHERE account_id=? AND item_id=?',
                      (account,item)).fetchone() is not None


def pre_cutover_receipt(db,account,item):
    return db.execute('SELECT * FROM marketplace_return_pre_cutover WHERE account_id=? AND item_id=?',
                      (account,item)).fetchone()


def record_pre_cutover(db,value):
    account,item=value.get('account_id'),value.get('item_id')
    received=dated(value.get('received_on'))
    with db:
        db.execute('BEGIN IMMEDIATE')
        existing=pre_cutover_receipt(db,account,item)
        if existing:
            saved=db.execute('SELECT fingerprint,reference FROM business_events WHERE id=?',(existing['event_id'],)).fetchone()
            if saved['fingerprint']!=canonical(value):raise ValueError('This pre-cutover return is already posted')
            return dict(reference=saved['reference'])
        setting=db.execute('SELECT cutover_on FROM marketplace_cutover WHERE id=1').fetchone()
        amazon=db.execute("SELECT 1 FROM accounts WHERE id=? AND marketplace='amazon'",(account,)).fetchone()
        confirmed_before_cutover=amazon and value.get('confirmed_before_cutover') is True
        dispatch_date=value.get('dispatch_on')
        if not dispatch_date and not confirmed_before_cutover:
            raise ValueError('Enter the original dispatch date or confirm an Amazon shipment left before cutover')
        dispatched=dated(dispatch_date) if dispatch_date else None
        if not setting or received<setting[0] or (dispatched is not None and dispatched>=setting[0]):
            raise ValueError('Dispatch must be before cutover and receipt on or after cutover')
        row=db.execute('SELECT * FROM marketplace_returns WHERE account_id=? AND item_id=?',(account,item)).fetchone()
        if not row or row['return_id'] or row['outcome'] or row['issue']!='No matching warehouse dispatch' or included_in_opening(db,account,item):
            raise ValueError('Choose an unmatched return that was not included in opening stock')
        if dispatch(db,account,item):raise ValueError('A matching dispatch now exists. Sync the return normally')
        review=db.execute("""SELECT decision FROM marketplace_cutover_reviews
            WHERE account_id=? AND item_id=? AND cutover_on=?""",(account,item,setting[0])).fetchone()
        if review and review['decision']=='dispatch':
            raise ValueError('This order was already reviewed as a post-cutover dispatch')
        listing=db.execute('SELECT id FROM listings WHERE id=? AND account_id=? AND seller_sku=? COLLATE NOCASE',
                           (value.get('listing_id'),account,row['sku'])).fetchone()
        if not listing:raise ValueError('Map this marketplace SKU before recording the return')
        expected={r['product_id']:r['units']*row['quantity'] for r in db.execute(
            'SELECT product_id,units FROM components WHERE listing_id=?',(listing['id'],))}
        outcome={}
        for component in value.get('components',[]):
            product=integer(component.get('product_id'),'Product',1)
            if product in outcome:raise ValueError('Each component may appear only once')
            outcome[product]={k:integer(component.get(k,0),k.title(),0) for k in CONDITIONS}
        if not expected or set(outcome)!=set(expected) or any(sum(outcome[p].values())!=n for p,n in expected.items()):
            raise ValueError('Enter the condition of every component from the original shipment')
        event=str(uuid.uuid4());ref=next_reference(db,'RET',received)
        db.execute("""INSERT INTO business_events(id,request_id,fingerprint,kind,scope,reference,occurred_on,payload)
            VALUES (?,?,?,?,?,?,?,?)""",(event,event,canonical(value),'pre_cutover_return',account,ref,received,
            canonical(dict(item_id=item,dispatch_on=dispatched,outcome=outcome,notes=str(value.get('notes',''))))))
        for bucket in stock_buckets(row):
            lines=[dict(product_id=p,bucket=bucket,quantity=counts[bucket])
                   for p,counts in outcome.items() if counts[bucket]]
            if lines:
                result=post_stock(db,dict(kind='return',request_id=event+':'+bucket,occurred_on=received,
                                          notes=f'Return {item} · {ref}',items=lines),managed=True)
                db.execute('INSERT INTO business_stock VALUES (?,?)',(event,result['id']))
        db.execute('INSERT INTO marketplace_return_pre_cutover VALUES (?,?,?,?,?)',(account,item,dispatched or '',received,event))
        db.execute("""INSERT OR IGNORE INTO marketplace_cutover_reviews
            (account_id,item_id,cutover_on,decision,dispatch_on) VALUES (?,?,?,'opening',?)""",
                   (account,item,setting[0],dispatched))
        db.execute("UPDATE marketplace_returns SET outcome=?,issue='' WHERE account_id=? AND item_id=?",
                   (canonical(outcome),account,item))
    return dict(reference=ref)


def close_as_opening(db,value):
    account,item=value.get('account_id'),value.get('item_id')
    with db:
        db.execute('BEGIN IMMEDIATE')
        if included_in_opening(db,account,item):return dict(closed=True)
        row=db.execute('SELECT return_id,outcome,issue FROM marketplace_returns WHERE account_id=? AND item_id=?',
                       (account,item)).fetchone()
        if not row or row['return_id'] or row['outcome'] or row['issue']!='No matching warehouse dispatch':
            raise ValueError('Only an unmatched return without a stock receipt can be included in opening stock')
        db.execute('INSERT INTO marketplace_return_opening VALUES (?,?,?)',(account,item,today()))
        db.execute("UPDATE marketplace_returns SET issue='' WHERE account_id=? AND item_id=?",(account,item))
    return dict(closed=True)


def dispatch(db, account, item):
    return db.execute("""SELECT * FROM reservations WHERE account_id=? AND reference=?
        AND document_id IS NOT NULL""", (account, f'MARKET:{account}:{item}')).fetchone()


def stock_buckets(row):
    return ('sellable',) if row['kind']=='customer' else ('sellable','damaged')


def save_outcome(db, row, order, quantities, when, notes='', source_update=None):
    components=json.loads(order['components'])
    expected={c['product_id']:c['units']*row['quantity'] for c in components}
    if set(quantities)!=set(expected):
        raise ValueError('Record a condition for every dispatched component')
    for product, units in quantities.items():
        if sum(units.values())!=expected[product]:
            raise ValueError('Component counts must add up to the quantity on this return')
    previous=json.loads(row['outcome']) if row['outcome'] else {}
    buckets=stock_buckets(row)
    previous_buckets=buckets
    if row['kind']=='customer' and previous:
        last=db.execute("""SELECT json_extract(payload,'$.sellable_only') FROM business_events
            WHERE kind='return_components' AND json_extract(payload,'$.return_id')=?
            ORDER BY rowid DESC LIMIT 1""",(row['return_id'],)).fetchone()
        if last and not last[0]:previous_buckets=CONDITIONS[:2]
    event=str(uuid.uuid4())
    ref=next_reference(db,'INSP',when)
    lines=[]
    for product, counts in quantities.items():
        for bucket in CONDITIONS[:2]:
            current=counts[bucket] if bucket in buckets else 0
            prior=previous.get(str(product),{}).get(bucket,0) if bucket in previous_buckets else 0
            delta=current-prior
            if delta:lines.append(dict(product_id=product,bucket=bucket,quantity=delta))
    payload=dict(return_id=row['return_id'],outcome=quantities,notes=notes,source_update=source_update,
                 sellable_only=row['kind']=='customer')
    db.execute("""INSERT INTO business_events(id,request_id,fingerprint,kind,scope,reference,occurred_on,payload)
        VALUES(?,?,?,?,?,?,?,?)""",(event,event,event,'return_components',row['account_id'],ref,when,canonical(payload)))
    if lines:
        doc=post_stock(db,dict(kind='adjustment',request_id=event,occurred_on=when,
                              items=lines,notes=f"Return {row['item_id']} · {ref}"),managed=True,price_return=True)['id']
        db.execute('INSERT INTO business_stock VALUES (?,?)',(event,doc))
        totals={}
        for line in lines:
            product=line['product_id']
            totals[product]=totals.get(product,0)+line['quantity']
        for product, units in totals.items():
            if units<=0:continue
            cost=db.execute('SELECT total_cost FROM stock_costs WHERE document_id=? AND product_id=?',
                            (order['document_id'],product)).fetchone()
            if cost is not None:
                full=expected[product]//row['quantity']*order['quantity']
                value=int((Decimal(cost[0])*units/full).quantize(Decimal('1'),rounding=ROUND_HALF_UP))
                db.execute('INSERT OR IGNORE INTO stock_costs VALUES (?,?,?)',(doc,product,value))
    db.execute('UPDATE warehouse_returns SET inspected_on=COALESCE(inspected_on,?),notes=? WHERE id=?',
               (when,notes,row['return_id']))
    db.execute("""UPDATE marketplace_returns SET outcome=?,issue='',source_update=COALESCE(?,source_update)
        WHERE account_id=? AND item_id=?""",(canonical(quantities),source_update,row['account_id'],row['item_id']))
    return ref


def listing_outcome(order, split):
    return {c['product_id']:{k:c['units']*split.get(k,0) for k in CONDITIONS}
            for c in json.loads(order['components'])}


def receive(db, account, item):
    row=db.execute('SELECT * FROM marketplace_returns WHERE account_id=? AND item_id=?',(account,item)).fetchone()
    if not row:raise ValueError('Unknown marketplace return')
    if included_in_opening(db,account,item) or pre_cutover_receipt(db,account,item):return None,None
    order=dispatch(db,account,item)
    if row['issue'].startswith('Conflicting'):raise ValueError(row['issue'])
    if not order:raise ValueError('No matching warehouse dispatch')
    if row['quantity']>order['quantity']:raise ValueError('Return quantity exceeds the original dispatch')
    if row['delivered_on']<order['closed_on']:raise ValueError('Reported return date precedes the warehouse dispatch')
    if not row['return_id']:
        if db.execute('SELECT 1 FROM warehouse_returns WHERE reservation_id=?',(order['id'],)).fetchone():
            raise ValueError('A warehouse return is already recorded for this dispatch')
        rid=str(uuid.uuid4())
        db.execute('INSERT INTO warehouse_returns(id,reservation_id,occurred_on,received,notes) VALUES(?,?,?,?,?)',
                   (rid,order['id'],row['delivered_on'],row['quantity'],'Marketplace return evidence'))
        db.execute("UPDATE marketplace_returns SET return_id=?,issue='' WHERE account_id=? AND item_id=?",(rid,account,item))
        row=dict(row)|{'return_id':rid}
    if row['kind'] in ('rto','customer') and not row['outcome']:
        condition='sellable' if row['kind']=='rto' else 'damaged'
        save_outcome(db,row,order,listing_outcome(order,{condition:row['quantity']}),row['delivered_on'],
                     f'Meesho delivered returns report · default {condition}')
        row=db.execute('SELECT * FROM marketplace_returns WHERE account_id=? AND item_id=?',(account,item)).fetchone()
    return row,order


def capture_issue(db, account, item, operation):
    db.execute('SAVEPOINT return_item')
    try:
        operation()
    except (ValueError,sqlite3.IntegrityError) as exc:
        db.execute('ROLLBACK TO return_item')
        db.execute('UPDATE marketplace_returns SET issue=? WHERE account_id=? AND item_id=?',(str(exc),account,item))
    finally:
        db.execute('RELEASE return_item')


def import_meesho(db, value):
    account=required(value.get('account_id'),'Meesho account')
    if not db.execute("SELECT 1 FROM accounts WHERE id=? AND marketplace='meesho'",(account,)).fetchone():
        raise ValueError('Choose a Meesho selling account')
    _,content=attachment(value)
    try:
        lines=csv.reader(io.StringIO(content.decode('utf-8-sig'),newline=''))
        columns={'Suborder Number','SKU','Qty','Type of Return','Delivered Date','AWB Number'}
        header=next((row for row in lines if columns.issubset(row)),None)
    except (AttributeError,UnicodeError,csv.Error):
        raise ValueError('Upload the Meesho Delivered Returns CSV') from None
    if not header:raise ValueError('Required Meesho Delivered Returns columns are missing')
    records=[]
    for number,values in enumerate(lines,1):
        if not any(values):continue
        row=dict(zip(header,values))
        try:
            kind={'Courier Return (RTO)':'rto','Customer Return':'customer'}[row['Type of Return'].strip()]
            records.append((required(row['Suborder Number'],'Suborder number'),kind,dated(row['Delivered Date']),
                            integer(row['Qty'],'Return quantity',1),row['AWB Number'].strip(),row['SKU'].strip()))
        except (KeyError,ValueError) as exc:
            raise ValueError(f'Invalid return on data row {number}: {exc}') from None
    if not records:raise ValueError('The report has no delivered returns')
    with db:
        db.execute('BEGIN IMMEDIATE')
        for item,kind,when,qty,awb,sku in records:
            old=db.execute('SELECT kind,delivered_on,quantity,awb FROM marketplace_returns WHERE account_id=? AND item_id=?',(account,item)).fetchone()
            if old and tuple(old)!=(kind,when,qty,awb):
                db.execute("UPDATE marketplace_returns SET issue='Conflicting delivery evidence for this suborder' WHERE account_id=? AND item_id=?",(account,item))
                continue
            db.execute('INSERT OR IGNORE INTO marketplace_returns(account_id,item_id,kind,delivered_on,quantity,awb,sku) VALUES (?,?,?,?,?,?,?)',
                       (account,item,kind,when,qty,awb,sku))
        for item in {r[0] for r in records}:
            capture_issue(db,account,item,lambda:receive(db,account,item))
    return dict(imported=len(records))


def inspect(db,value):
    account,item=value.get('account_id'),value.get('item_id')
    with db:
        db.execute('BEGIN IMMEDIATE')
        row,order=receive(db,account,item)
        if not row:raise ValueError('This return is already included in opening stock')
        if row['kind'] not in ('rto','customer'):raise ValueError('Save the inspection in the marketplace app')
        quantities={}
        for component in value.get('components',[]):
            product=integer(component.get('product_id'),'Product',1)
            if product in quantities:raise ValueError('Each component may appear only once')
            quantities[product]={k:integer(component.get(k,0),k.title(),0) for k in CONDITIONS}
        ref=save_outcome(db,row,order,quantities,today(),str(value.get('notes','')))
    return dict(reference=ref)


def report(db,on,root=None):
    rows=[]
    for source in db.execute("""SELECT m.*,a.name account,a.marketplace,w.reservation_id,w.notes,w.inspected_on,e.payload inspection,
        o.recorded_on included_in_opening,p.received_on pre_cutover_received_on
        FROM marketplace_returns m JOIN accounts a ON a.id=m.account_id
        LEFT JOIN marketplace_return_evidence e ON e.account_id=m.account_id AND e.item_id=m.item_id
        LEFT JOIN marketplace_return_opening o ON o.account_id=m.account_id AND o.item_id=m.item_id
        LEFT JOIN marketplace_return_pre_cutover p ON p.account_id=m.account_id AND p.item_id=m.item_id
        LEFT JOIN warehouse_returns w ON w.id=m.return_id WHERE m.delivered_on<=?
        ORDER BY m.delivered_on DESC,m.item_id""",(on,)):
        row=dict(source)
        order=dispatch(db,row['account_id'],row['item_id'])
        row['components']=json.loads(order['components']) if order else []
        row['outcome']=json.loads(row['outcome']) if row['outcome'] else None
        row['inspection']=json.loads(row['inspection']) if row['inspection'] else None
        rows.append(row)
    amazon_rows={}
    for row in rows:
        if row['marketplace']=='amazon':
            amazon_rows.setdefault(row['account_id'],{})[row['item_id']]=row
    if root is not None and amazon_rows:
        try:
            accounts=read_accounts(root,'amazon')
        except (OSError,sqlite3.Error):
            accounts=[]
        for account in accounts:
            items=amazon_rows.get(account['id'])
            if not items or not account['path'].is_file():
                continue
            try:
                with closing(sqlite3.connect(account['path'].resolve().as_uri()+'?mode=ro',uri=True)) as source:
                    item_ids=list(items)
                    for start in range(0,len(item_ids),500):
                        batch=item_ids[start:start+500]
                        placeholders=','.join('?' for _ in batch)
                        for item,order in source.execute(
                            f'SELECT order_item_id,amazon_order_id FROM orders WHERE order_item_id IN ({placeholders})',
                            batch,
                        ):
                            items[item]['order_id']=order
            except (OSError,sqlite3.Error):
                continue
    return rows


def marketplace_inspections(source,platform):
    if platform=='flipkart':
        query="""SELECT i.item_id,i.effective_on,i.sellable,i.damaged,i.missing,i.wrong,i.notes,o.quantity,o.sku,o.dispatched_on
            FROM fk_return_inspections i JOIN fk_orders o ON o.item_id=i.item_id
            WHERE i.effective_on<=? ORDER BY i.effective_on"""
    elif platform=='amazon':
        query="""SELECT o.order_item_id item_id,e.effective_date effective_on,e.state,e.note notes,o.quantity,o.sku,e.id
            FROM recovery_events e JOIN orders o ON o.amazon_order_id=e.order_id
            WHERE e.effective_date<=? AND (e.order_item_id=o.order_item_id OR
                (COALESCE(e.order_item_id,'')='' AND
                 (SELECT COUNT(*) FROM orders q WHERE q.amazon_order_id=e.order_id)=1))
            ORDER BY e.effective_date,e.id"""
    else:
        query="""SELECT sub_order_id item_id,effective_date effective_on,state,note notes,id
            FROM recovery_events WHERE effective_date<=? ORDER BY effective_date,id"""
    updates={r['item_id']:dict(r) for r in source.execute(query,(today(),))}
    if platform in ('flipkart','amazon'):
        for item,row in saved_inspections(source).items():
            if row['effective_on']<=today():updates[item]=row|{'components':json.loads(row['outcome'])}
    return updates


def sync_inspections(db,root,only=None):
    inspected=0;errors=[]
    for platform in ('flipkart','amazon','meesho'):
        for account in read_accounts(root,platform):
            if not account['path'].is_file():continue
            aid=account['id']
            if only and aid!=only[0]:continue
            try:
                with closing(sqlite3.connect(account['path'].as_uri()+'?mode=ro',uri=True)) as source:
                    source.row_factory=sqlite3.Row
                    updates=marketplace_inspections(source,platform)
            except (OSError,sqlite3.Error) as exc:
                errors.append(f"{account['name']}: {exc}")
                continue
            with db:
                db.execute('BEGIN IMMEDIATE')
                for item,update in updates.items():
                    if only and item!=only[1]:continue
                    row=db.execute('SELECT * FROM marketplace_returns WHERE account_id=? AND item_id=?',(aid,item)).fetchone()
                    when=update['effective_on']
                    if platform=='meesho':
                        if not row or row['kind']!='rto' or when<row['delivered_on']:continue
                    else:
                        if update.get('state') in ('awaiting','lost') and not row:continue
                        db.execute('INSERT OR IGNORE INTO marketplace_returns(account_id,item_id,kind,delivered_on,quantity,sku) VALUES (?,?,?,?,?,?)',
                                   (aid,item,platform,when,update['quantity'],update['sku']))
                    marker=canonical(update)
                    db.execute("""INSERT INTO marketplace_return_evidence VALUES (?,?,?)
                        ON CONFLICT(account_id,item_id) DO UPDATE SET payload=excluded.payload""",(aid,item,marker))
                    if row and row['source_update']==marker:continue
                    if included_in_opening(db,aid,item) or pre_cutover_receipt(db,aid,item):continue

                    def apply():
                        nonlocal inspected
                        target,order=receive(db,aid,item)
                        if 'components' in update:
                            quantities={int(pid):counts for pid,counts in update['components'].items()}
                        elif platform=='flipkart':
                            split={k:update[k] for k in CONDITIONS}
                            remaining=target['quantity']-sum(split.values())
                            # A partial inspection needs a complete outcome before stock is posted.
                            if remaining:raise ValueError('Finish the inspection in Flipkart before updating stock')
                        else:
                            state={'sellable':'sellable','damaged':'damaged','lost':'missing'}.get(update['state'])
                            if not state:raise ValueError('Return is awaiting inspection in the marketplace app')
                            split={state:target['quantity']}
                        if 'components' not in update:quantities=listing_outcome(order,split)
                        last=db.execute("""SELECT MAX(occurred_on) FROM business_events WHERE kind='return_components'
                            AND json_extract(payload,'$.return_id')=?""",(target['return_id'],)).fetchone()[0]
                        save_outcome(db,target,order,quantities,max(when,last or when),update['notes'],marker)
                        inspected+=1
                    capture_issue(db,aid,item,apply)
    if only:return dict(synced=inspected,errors=errors)
    with db:
        db.execute('BEGIN IMMEDIATE')
        retry=db.execute("""SELECT account_id,item_id FROM marketplace_returns
            WHERE kind IN ('rto','customer') AND (return_id IS NULL OR outcome IS NULL)""").fetchall()
        for aid,item in retry:
            capture_issue(db,aid,item,lambda:receive(db,aid,item))
    return dict(synced=inspected,errors=errors)
