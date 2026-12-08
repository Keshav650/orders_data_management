"""Purchasing and cash records sharing the warehouse's transactional database.

Money is stored in integer paise. Bills, physical receipts and payments are
independent, append-only events. Attachments travel with SQLite backups.
"""
import base64
import csv
import hashlib
import io
import json
import uuid
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

SCHEMA = '''
CREATE TABLE IF NOT EXISTS suppliers(id TEXT PRIMARY KEY,name TEXT NOT NULL UNIQUE,phone TEXT NOT NULL,notes TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS cash_accounts(id TEXT PRIMARY KEY,name TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS business_events(id TEXT PRIMARY KEY,request_id TEXT NOT NULL UNIQUE,fingerprint TEXT NOT NULL,
 kind TEXT NOT NULL,scope TEXT NOT NULL,reference TEXT NOT NULL,occurred_on TEXT NOT NULL,payload TEXT NOT NULL,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,UNIQUE(kind,scope,reference));
CREATE INDEX IF NOT EXISTS business_event_reference ON business_events(reference);
CREATE TABLE IF NOT EXISTS bills(id TEXT PRIMARY KEY,supplier_id TEXT NOT NULL REFERENCES suppliers(id),invoice TEXT NOT NULL,
 occurred_on TEXT NOT NULL,due_on TEXT NOT NULL,notes TEXT NOT NULL,lines TEXT NOT NULL,total INTEGER NOT NULL,
 confirmed_on TEXT,filename TEXT NOT NULL DEFAULT '',attachment BLOB,UNIQUE(supplier_id,invoice));
CREATE INDEX IF NOT EXISTS bill_invoice_reference ON bills(invoice);
CREATE TABLE IF NOT EXISTS business_stock(event_id TEXT NOT NULL REFERENCES business_events(id),
 document_id TEXT NOT NULL UNIQUE REFERENCES documents(id),PRIMARY KEY(event_id,document_id));
CREATE TABLE IF NOT EXISTS stock_costs(document_id TEXT NOT NULL REFERENCES documents(id),product_id INTEGER NOT NULL REFERENCES products(id),
 total_cost INTEGER NOT NULL CHECK(total_cost>=0),PRIMARY KEY(document_id,product_id));
CREATE TABLE IF NOT EXISTS stock_cost_corrections(
 event_id TEXT PRIMARY KEY REFERENCES business_events(id),
 document_id TEXT NOT NULL REFERENCES documents(id),
 product_id INTEGER NOT NULL REFERENCES products(id),
 quantity INTEGER NOT NULL CHECK(quantity>0),
 total_cost INTEGER NOT NULL CHECK(total_cost>=0));
CREATE INDEX IF NOT EXISTS stock_cost_correction_source ON stock_cost_corrections(document_id,product_id);
CREATE TABLE IF NOT EXISTS warehouse_returns(id TEXT PRIMARY KEY,reservation_id TEXT NOT NULL UNIQUE REFERENCES reservations(id),
 occurred_on TEXT NOT NULL,received INTEGER NOT NULL,inspected_on TEXT,sellable INTEGER,damaged INTEGER,missing INTEGER,wrong INTEGER,notes TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS marketplace_returns(
 account_id TEXT NOT NULL REFERENCES accounts(id),item_id TEXT NOT NULL,kind TEXT NOT NULL,
 delivered_on TEXT NOT NULL,quantity INTEGER NOT NULL,awb TEXT NOT NULL DEFAULT '',sku TEXT NOT NULL DEFAULT '',
 return_id TEXT UNIQUE REFERENCES warehouse_returns(id), outcome TEXT, source_update TEXT NOT NULL DEFAULT '',
 issue TEXT NOT NULL DEFAULT '', PRIMARY KEY(account_id,item_id));
CREATE TABLE IF NOT EXISTS marketplace_return_evidence(
 account_id TEXT NOT NULL,item_id TEXT NOT NULL,payload TEXT NOT NULL,
 PRIMARY KEY(account_id,item_id),
 FOREIGN KEY(account_id,item_id) REFERENCES marketplace_returns(account_id,item_id));
CREATE TABLE IF NOT EXISTS marketplace_return_opening(
 account_id TEXT NOT NULL,item_id TEXT NOT NULL,recorded_on TEXT NOT NULL,
 PRIMARY KEY(account_id,item_id),
 FOREIGN KEY(account_id,item_id) REFERENCES marketplace_returns(account_id,item_id));
CREATE TABLE IF NOT EXISTS marketplace_return_pre_cutover(
 account_id TEXT NOT NULL,item_id TEXT NOT NULL,dispatch_on TEXT NOT NULL,received_on TEXT NOT NULL,
 event_id TEXT NOT NULL REFERENCES business_events(id),PRIMARY KEY(account_id,item_id),
 FOREIGN KEY(account_id,item_id) REFERENCES marketplace_returns(account_id,item_id));
'''

REFERENCE_PREFIXES={
    'supplier':'SUP','cash_account':'ACC','opening_cash':'CASH','opening_supplier_balance':'OPEN',
    'supplier_payment':'PAY','supplier_refund':'REF','allocate_advance':'ADV','expense':'EXP',
    'expense_payment':'PAY','owner_in':'CAP','owner_out':'DRAW','income':'INC','transfer':'TRF',
    'confirm':'CNF','receive':'RCV','supplier_return':'RET','void':'REV','void_bill':'CAN',
    'dispatch_reserved':'DSP','release':'REL','return_receive':'RET','return_inspect':'INSP',
}


def money(value, label='Amount', minimum=0):
    try:
        n=Decimal(str(value))
        if not n.is_finite() or n!=n.quantize(Decimal('.01')):raise InvalidOperation
        result=int(n*100)
    except (InvalidOperation,ValueError,TypeError,OverflowError):raise ValueError(label+' must have at most two decimal places') from None
    if result<minimum or result>10**13:raise ValueError(label+' is outside the allowed range')
    return result


def dated(value):
    from core import day,today
    result=day(value)
    if result>today():raise ValueError('Future transactions are not allowed')
    return result


def required(value,label):
    result=str(value or '').strip()
    if not result or len(result)>500:raise ValueError(label+' is required (maximum 500 characters)')
    return result


def event_rows(db,on):
    return [dict(r)|{'payload':json.loads(r['payload'])} for r in db.execute('SELECT * FROM business_events WHERE occurred_on<=? ORDER BY occurred_on,created_at,id',(on,))]


def report(db,on=None):
    from core import day,today
    on=day(on or today());history=event_rows(db,on)
    voided={e['payload']['event_id'] for e in history if e['kind']=='void'}
    events=[e for e in history if e['id'] not in voided and e['kind']!='void']
    bills=[]
    for row in db.execute("""SELECT b.*,s.name supplier,json_extract(e.payload,'$.without_invoice') without_invoice,
        e.kind='opening_supplier_balance' opening_supplier_balance
        FROM bills b JOIN suppliers s ON s.id=b.supplier_id
        LEFT JOIN business_events e ON e.id=b.id WHERE b.occurred_on<=?
        ORDER BY b.occurred_on DESC,b.invoice""",(on,)):
        b=dict(row);b.pop('attachment');b['lines']=json.loads(b['lines']);b['without_invoice']=bool(b['without_invoice'])
        b['opening_supplier_balance']=bool(b['opening_supplier_balance'])
        cancelled=any(e['kind']=='void_bill' and e['payload'].get('bill_id')==b['id'] for e in events)
        b['cancelled']=cancelled
        b['confirmed']=bool(b['confirmed_on'] and b['confirmed_on']<=on and not cancelled)
        b['received']={str(l['product_id']):0 for l in b['lines']};b['returned']={str(l['product_id']):0 for l in b['lines']}
        b.update(paid=0,credit=0)
        for e in events:
            p=e['payload']
            if p.get('bill_id')==b['id']:
                if e['kind'] in ('receive','supplier_return'):
                    for l in p['items']:
                        key=str(l['product_id']);b['received' if e['kind']=='receive' else 'returned'][key]+=l['quantity']
                if e['kind']=='supplier_return':b['credit']+=p['credit']
            if e['kind'] in ('supplier_payment','allocate_advance'):
                b['paid']+=sum(a['amount'] for a in p.get('allocations',[]) if a['bill_id']==b['id'])
            if e['kind']=='allocate_advance' and p.get('bill_id')==b['id']:b['paid']+=p['amount']
        b['outstanding']=max(0,b['total']-b['credit']-b['paid']) if b['confirmed'] else 0
        b['supplier_credit']=max(0,b['paid']+b['credit']-b['total']) if b['confirmed'] else 0
        bills.append(b)
    accounts=[dict(r)|{'balance':0} for r in db.execute('SELECT * FROM cash_accounts ORDER BY name')]
    balances={a['id']:a for a in accounts}
    expenses=[];income=fees=0
    for e in events:
        p=e['payload'];kind=e['kind'];amount=p.get('amount',0)
        if kind=='expense':expenses.append(dict(id=e['id'],reference=e['reference'],occurred_on=e['occurred_on'],**p,paid=0))
        if kind in ('opening_cash','owner_in','income','settlement','supplier_refund'):
            balances[p['account_id']]['balance']+=amount
        if kind in ('supplier_payment','expense_payment','owner_out'):
            balances[p['account_id']]['balance']-=amount
        if kind=='transfer':
            balances[p['account_id']]['balance']-=amount;balances[p['to_account_id']]['balance']+=amount
        if kind=='settlement':fees+=p['fees']
        if kind=='income':income+=amount
    expense_links={}
    for (payload,) in db.execute("SELECT payload FROM business_events WHERE kind='link_expense_supplier' AND occurred_on<=? ORDER BY occurred_on,rowid",(on,)):
        link=json.loads(payload)
        expense_links[link['expense_id']]=link['supplier_id']
    linked_expenses={}
    for x in expenses:
        x['paid']=sum(e['payload']['amount'] for e in events if e['kind']=='expense_payment' and e['payload']['expense_id']==x['id'])
        x['outstanding']=x['amount']-x['paid']
        x['packaging_supplies']=x['category'].strip().casefold()=='packaging supplies'
        x['supplier_id']=expense_links.get(x['id'],x.get('supplier_id'))
        if x['supplier_id']:linked_expenses.setdefault(x['supplier_id'],[]).append(x)
    suppliers=[]
    for s in db.execute('SELECT * FROM suppliers ORDER BY name'):
        s=dict(s);sid=s['id'];s['billed']=sum(b['total']-b['credit'] for b in bills if b['confirmed'] and b['supplier_id']==sid)
        s['paid']=sum(e['payload']['amount']*(1 if e['kind']=='supplier_payment' else -1) for e in events if e['kind'] in ('supplier_payment','supplier_refund') and e['payload']['supplier_id']==sid)
        s['unallocated']=s['paid']-sum(b['paid']-b['supplier_credit'] for b in bills if b['supplier_id']==sid)
        linked=linked_expenses.get(sid,[])
        s['expense_billed']=sum(x['amount'] for x in linked)
        s['expense_paid']=sum(x['paid'] for x in linked)
        s['balance']=s['billed']-s['paid']+s['expense_billed']-s['expense_paid'];suppliers.append(s)
    reservations=[]
    for r in db.execute('SELECT r.*,a.name account,l.seller_sku FROM reservations r JOIN accounts a ON a.id=r.account_id JOIN listings l ON l.id=r.listing_id WHERE r.occurred_on<=? ORDER BY r.occurred_on DESC',(on,)):
        r=dict(r);r['state']='allocated' if not r['closed_on'] or r['closed_on']>on else ('dispatched' if r['document_id'] else 'released')
        sources=[e['payload']['source'] for e in events if e['payload'].get('reservation_id')==r['id'] and 'source' in e['payload']]
        r['tracking_source']=sources[-1] if sources else None;reservations.append(r)
    returns=[]
    for row in db.execute('SELECT w.*,r.reference,r.quantity,r.components FROM warehouse_returns w JOIN reservations r ON r.id=w.reservation_id WHERE w.occurred_on<=? ORDER BY w.occurred_on DESC',(on,)):
        r=dict(row);r['inspected']=bool(r['inspected_on'] and r['inspected_on']<=on);returns.append(r)
    for e in history:e['voided']=e['id'] in voided
    cash_in=sum(e['payload']['amount'] for e in events if e['kind'] in ('owner_in','income','settlement','supplier_refund'))
    cash_out=sum(e['payload']['amount'] for e in events if e['kind'] in ('supplier_payment','expense_payment','owner_out'))
    return dict(as_of=on,bills=bills,suppliers=suppliers,cash_accounts=accounts,expenses=expenses,events=history[::-1],reservations=reservations,returns=returns,
                totals=dict(cash=sum(a['balance'] for a in accounts),cash_in=cash_in,cash_out=cash_out,supplier_due=sum(max(0,s['balance']) for s in suppliers),supplier_advance=sum(max(0,-s['balance']) for s in suppliers),expense_due=sum(x['outstanding'] for x in expenses if not x['supplier_id']),expenses=sum(x['amount'] for x in expenses if not x['packaging_supplies']),packaging_purchases=sum(x['amount'] for x in expenses if x['packaging_supplies']),settlement_fees=fees,other_income=income))


def purchase_lines(db,items,bill_freight=0):
    from core import integer
    if not isinstance(items,list) or not items:raise ValueError('Add purchase lines')
    lines=[];seen=set()
    for l in items:
        pid=integer(l.get('product_id'),'Product',1)
        if pid in seen or not db.execute('SELECT 1 FROM products WHERE id=?',(pid,)).fetchone():raise ValueError('Choose each master product once')
        seen.add(pid);qty=integer(l.get('quantity'),'Billed quantity',1);rate=money(l.get('rate'),'Unit cost')
        # Amounts are explicit rupees, not guessed tax percentages. Tax is kept
        # separately for later accounting policy; stock cost excludes this field.
        discount=money(l.get('discount',0),'Discount');tax=money(l.get('tax',0),'Tax');freight=money(l.get('freight',0),'Freight')
        net=qty*rate-discount+freight
        if net<0:raise ValueError('Discount exceeds line cost')
        if qty>10**9 or net+tax>10**13:raise ValueError('Purchase line exceeds the supported quantity or amount')
        lines.append(dict(product_id=pid,quantity=qty,rate=rate,discount=discount,tax=tax,freight=freight,net=net,total=net+tax))
    bill_freight=money(bill_freight or 0,'Bill freight')
    if sum(l['total'] for l in lines)+bill_freight>10**13:raise ValueError('Invoice total exceeds the supported amount')
    if bill_freight:
        weights=[max(0,l['quantity']*l['rate']-l['discount']) for l in lines]
        if not any(weights):weights=[l['quantity'] for l in lines]
        total_weight=sum(weights)
        shares=[divmod(bill_freight*w,total_weight) for w in weights]
        remainder=bill_freight-sum(share for share,_ in shares)
        extra=set(sorted(range(len(lines)),key=lambda i:(-shares[i][1],lines[i]['product_id']))[:remainder])
        for i,line in enumerate(lines):
            allocation=shares[i][0]+(i in extra)
            line['bill_freight']=allocation
            line['net']+=allocation
            line['total']+=allocation
    return lines


def oldest_bill_allocations(bills,supplier_id,amount):
    eligible=[b for b in bills if b['supplier_id']==supplier_id and b['confirmed'] and b['outstanding']>0]
    allocations=[]
    for b in sorted(eligible,key=lambda b:(b['occurred_on'],not b['opening_supplier_balance'],b['invoice'],b['id'])):
        if amount==0:break
        applied=min(amount,b['outstanding'])
        allocations.append(dict(bill_id=b['id'],amount=applied))
        amount-=applied
    return allocations


def attachment(value):
    filename=str(value.get('filename') or '').strip()
    if not filename:return '',None
    if len(filename)>200 or filename.rsplit('.',1)[-1].lower() not in ('pdf','png','jpg','jpeg','csv'):raise ValueError('Attach a PDF, PNG, JPG or CSV bill')
    try:content=base64.b64decode(value.get('attachment',''),validate=True)
    except (ValueError,TypeError):raise ValueError('Invalid attachment') from None
    if not content or len(content)>5*1024*1024:raise ValueError('Attachment must be between 1 byte and 5 MB')
    return filename,content


def write(db,value):
    """All related cash, bill and stock changes commit or roll back together."""
    from core import canonical,integer,day,post_stock,stock_balances,today,next_reference,text
    action=required(value.get('action'),'Action');request=required(value.get('request_id'),'Request ID')
    fingerprint=hashlib.sha256(canonical(value).encode()).hexdigest()
    db.execute('BEGIN IMMEDIATE')
    try:
        old=db.execute('SELECT id,fingerprint,reference FROM business_events WHERE request_id=?',(request,)).fetchone()
        if old:
            if old['fingerprint']!=fingerprint:raise ValueError('Request ID already used for different data')
            db.rollback();return dict(id=old['id'],duplicate=True,reference=old['reference'])
        eid=str(uuid.uuid4());p={};scope='business'
        if action in ('edit_supplier','edit_bill'):
            when=today();scope=eid
            ref=required(value.get('name') if action=='edit_supplier' else value.get('invoice'),
                         'Supplier name' if action=='edit_supplier' else 'Invoice number')
        elif action in ('update_stock_cost','link_expense_supplier'):
            when=today();ref=next_reference(db,'COST' if action=='update_stock_cost' else 'LINK',when)
        elif action in ('draft','purchase') and value.get('without_invoice') is True:
            when=dated(value.get('occurred_on'));ref=next_reference(db,'PUR',when)
        else:
            when=dated(value.get('occurred_on'))
            if action in ('draft','purchase','reserve','market_dispatch','settlement') or text(value.get('reference')):
                ref=required(value.get('reference'),'Reference')
            else:
                ref=next_reference(db,REFERENCE_PREFIXES.get(action,'TXN'),when)
        current=report(db,when)
        def entity(table,ident):
            row=db.execute('SELECT * FROM '+table+' WHERE id=?',(ident,)).fetchone()
            if not row:raise ValueError('Unknown '+table.replace('_',' '))
            return dict(row)
        def bill(ident):
            b=next((b for b in current['bills'] if b['id']==ident and b['confirmed']),None)
            if not b:raise ValueError('Choose a confirmed bill dated on or before this event')
            return b
        def stock(kind,items,event_id=eid):
            source=value.get('source') or {};notes=ref
            if source.get('mode')=='automatic':notes+=' · Automatic: '+source.get('status','')+' · '+source.get('date_basis','')
            result=post_stock(db,dict(request_id='business:'+request,kind=kind,occurred_on=when,notes=notes,items=items),managed=True)
            db.execute('INSERT INTO business_stock VALUES (?,?)',(event_id,result['id']))
            return result['id']
        def receipt(bill_id,lines,items,event_id=eid):
            document_id=stock('receipt',items,event_id)
            by_product={line['product_id']:line for line in lines}
            for item in items:
                line=by_product[item['product_id']]
                cost=int((Decimal(line['net'])*item['quantity']/line['quantity']).quantize(Decimal('1'),rounding=ROUND_HALF_UP))
                db.execute('INSERT INTO stock_costs VALUES (?,?,?)',(document_id,item['product_id'],cost))
            return dict(bill_id=bill_id,items=items,document_id=document_id)
        # Insert event before stock references it; replace payload after validation.
        if action in ('draft','purchase','opening_supplier_balance','supplier_payment','supplier_refund','allocate_advance'):
            scope=required(value.get('supplier_id'),'Supplier');entity('suppliers',scope)
        if action in ('draft','purchase') and db.execute('SELECT 1 FROM bills WHERE supplier_id=? AND invoice=?',(scope,ref)).fetchone():
            raise ValueError('This supplier already has a bill with this invoice number')
        if action=='settlement':scope=required(value.get('selling_account_id'),'Selling account')
        if action in ('reserve','market_dispatch'):scope=entity('listings',value.get('listing_id'))['account_id']
        db.execute('INSERT INTO business_events(id,request_id,fingerprint,kind,scope,reference,occurred_on,payload) VALUES (?,?,?,?,?,?,?,?)',(eid,request,fingerprint,action,scope,ref,when,'{}'))
        if action=='supplier':
            name=required(value.get('name'),'Supplier name');sid=str(uuid.uuid4())
            db.execute('INSERT INTO suppliers VALUES (?,?,?,?)',(sid,name,str(value.get('phone','')),str(value.get('notes',''))));p={'supplier_id':sid}
        elif action=='edit_supplier':
            supplier=entity('suppliers',value.get('supplier_id'))
            name=required(value.get('name'),'Supplier name')
            if db.execute('SELECT 1 FROM suppliers WHERE name=? AND id<>?',(name,supplier['id'])).fetchone():
                raise ValueError('A supplier with this name already exists')
            db.execute('UPDATE suppliers SET name=?,phone=?,notes=? WHERE id=?',
                       (name,str(value.get('phone','')),str(value.get('notes','')),supplier['id']))
            p={'supplier_id':supplier['id']}
        elif action=='cash_account':
            aid=str(uuid.uuid4());db.execute('INSERT INTO cash_accounts VALUES (?,?)',(aid,required(value.get('name'),'Account name')));p={'account_id':aid}
        elif action=='update_stock_cost':
            document_id=required(value.get('document_id'),'Stock movement')
            product_id=integer(value.get('product_id'),'Product ID',1)
            quantity=integer(value.get('quantity'),'Quantity',1)
            unit_cost=money(value.get('unit_cost'),'Unit cost')
            movement=db.execute("""SELECT SUM(quantity) FROM movements
                WHERE document_id=? AND product_id=?""",(document_id,product_id)).fetchone()[0]
            original_cost=db.execute('SELECT 1 FROM stock_costs WHERE document_id=? AND product_id=?',
                                     (document_id,product_id)).fetchone()
            if not movement or movement<=0 or original_cost:
                raise ValueError('Choose a stock addition with missing cost')
            recorded=db.execute("""SELECT COALESCE(SUM(quantity),0),COALESCE(SUM(total_cost),0)
                FROM stock_cost_corrections WHERE document_id=? AND product_id=?""",
                                (document_id,product_id)).fetchone()
            if quantity>movement-recorded[0]:raise ValueError('Quantity exceeds the units with missing cost')
            total_cost=unit_cost*quantity
            if total_cost+recorded[1]>10**13:raise ValueError('Total cost exceeds the supported amount')
            db.execute('INSERT INTO stock_cost_corrections VALUES (?,?,?,?,?)',
                       (eid,document_id,product_id,quantity,total_cost))
            p=dict(document_id=document_id,product_id=product_id,quantity=quantity,
                   unit_cost=unit_cost,notes=str(value.get('notes','')))
        elif action=='opening_supplier_balance':
            amount=money(value.get('amount'),'Opening balance',minimum=1)
            due=day(value.get('due_on') or when)
            if due<when:raise ValueError('Due date cannot precede the opening balance date')
            existing=db.execute("""SELECT 1 FROM bills b JOIN business_events e ON e.id=b.id
                WHERE b.supplier_id=? AND e.kind='opening_supplier_balance'
                AND NOT EXISTS (SELECT 1 FROM business_events v WHERE v.kind='void_bill'
                    AND json_extract(v.payload,'$.bill_id')=b.id AND v.occurred_on<=?)""",(scope,when)).fetchone()
            if existing:raise ValueError('This supplier already has an opening balance')
            db.execute("""INSERT INTO bills(id,supplier_id,invoice,occurred_on,due_on,notes,lines,total,confirmed_on)
                VALUES (?,?,?,?,?,?,?,?,?)""",(eid,scope,ref,when,due,str(value.get('notes','')),'[]',amount,when))
            p={'bill_id':eid,'supplier_id':scope,'amount':amount,'notes':str(value.get('notes',''))}
        elif action in ('draft','purchase'):
            lines=purchase_lines(db,value.get('items'),value.get('bill_freight'));filename,blob=attachment(value);due=day(value.get('due_on') or when)
            if due<when:raise ValueError('Due date cannot precede invoice date')
            db.execute('INSERT INTO bills(id,supplier_id,invoice,occurred_on,due_on,notes,lines,total,filename,attachment,confirmed_on) VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                       (eid,scope,ref,when,due,str(value.get('notes','')),canonical(lines),sum(l['total'] for l in lines),filename,blob,when if action=='purchase' else None))
            p={'bill_id':eid}
            if value.get('without_invoice') is True:p['without_invoice']=True
            if action=='purchase':
                receipt_id=str(uuid.uuid4())
                db.execute('INSERT INTO business_events(id,request_id,fingerprint,kind,scope,reference,occurred_on,payload) VALUES (?,?,?,?,?,?,?,?)',
                           (receipt_id,receipt_id,fingerprint,'receive',receipt_id,ref,when,'{}'))
                items=[dict(product_id=line['product_id'],quantity=line['quantity'],bucket='sellable') for line in lines]
                received=receipt(eid,lines,items,receipt_id)
                db.execute('UPDATE business_events SET payload=? WHERE id=?',(canonical(received),receipt_id))
        elif action in ('edit_draft','edit_bill'):
            b=entity('bills',value.get('bill_id'))
            origin=db.execute('SELECT kind,payload FROM business_events WHERE id=?',(b['id'],)).fetchone()
            if origin and origin['kind']=='opening_supplier_balance':
                raise ValueError('Cancel the opening balance before entering a correction')
            if any(e['kind']=='void_bill' and e['payload'].get('bill_id')==b['id'] for e in event_rows(db,'9999-12-31')):raise ValueError('Cancelled bills cannot be edited')
            if action=='edit_draft':
                if b['confirmed_on']:raise ValueError('This bill has been confirmed. Reopen it to edit its details')
                if when<b['occurred_on']:raise ValueError('Edit date precedes bill')
            if action=='edit_bill' and b['confirmed_on'] and any(key in value for key in ('items','supplier_id','invoice_date','bill_freight')):
                raise ValueError('The supplier, invoice date, and line items are locked on a confirmed bill')
            supplier=b['supplier_id'];invoice_date=b['occurred_on'];lines=b['lines'];total=b['total']
            if action=='edit_bill' and not b['confirmed_on']:
                supplier=entity('suppliers',value.get('supplier_id'))['id']
                invoice_date=dated(value.get('invoice_date'))
            if not b['confirmed_on']:
                original_freight=sum(line.get('bill_freight',0) for line in json.loads(b['lines']))
                items=purchase_lines(db,value.get('items'),value.get('bill_freight',Decimal(original_freight)/100))
                lines=canonical(items);total=sum(l['total'] for l in items)
            internal_reference=origin and json.loads(origin['payload']).get('without_invoice')
            invoice=b['invoice'] if action=='edit_draft' or internal_reference else ref
            due=day(value.get('due_on') or (b['due_on'] if action=='edit_draft' else invoice_date))
            if due<invoice_date:raise ValueError('Due date precedes invoice')
            if db.execute('SELECT 1 FROM bills WHERE supplier_id=? AND invoice=? AND id<>?',(supplier,invoice,b['id'])).fetchone():
                raise ValueError('This supplier already has a bill with this invoice number')
            replace_attachment=action=='edit_bill' and value.get('filename')
            filename,blob=attachment(value) if replace_attachment else (b['filename'],b['attachment'])
            db.execute('UPDATE bills SET supplier_id=?,invoice=?,occurred_on=?,due_on=?,notes=?,lines=?,total=?,filename=?,attachment=? WHERE id=?',
                       (supplier,invoice,invoice_date,due,str(value.get('notes','')),lines,total,filename,blob,b['id']))
            p={'bill_id':b['id']}
        elif action=='confirm':
            b=entity('bills',value.get('bill_id'))
            if b['confirmed_on']:raise ValueError('Bill already confirmed')
            if any(e['kind']=='void_bill' and e['payload'].get('bill_id')==b['id'] for e in event_rows(db,'9999-12-31')):raise ValueError('Cancelled bills cannot be confirmed')
            if when<b['occurred_on']:raise ValueError('Confirmation precedes invoice')
            db.execute('UPDATE bills SET confirmed_on=? WHERE id=?',(when,b['id']));p={'bill_id':b['id']}
        elif action=='void_bill':
            b=entity('bills',value.get('bill_id'))
            if when<b['occurred_on']:raise ValueError('Cancellation precedes bill')
            future=report(db,'9999-12-31');checked=next(bill for bill in future['bills'] if bill['id']==b['id'])
            if checked['cancelled']:raise ValueError('Bill already cancelled')
            related=[e for e in future['events'] if not e['voided'] and e['kind'] not in ('draft','purchase','opening_supplier_balance','edit_draft','edit_bill','confirm','void') and (e['payload'].get('bill_id')==b['id'] or any(a['bill_id']==b['id'] for a in e['payload'].get('allocations',[])))]
            if related:raise ValueError('Reverse linked receipts, returns and payment allocations before cancelling this bill')
            p={'bill_id':b['id'],'notes':required(value.get('notes'),'Cancellation reason')}
        elif action in ('receive','supplier_return'):
            b=bill(value.get('bill_id'));items=value.get('items')
            if b['opening_supplier_balance']:raise ValueError('Opening supplier balances cannot receive or return stock')
            if not isinstance(items,list) or not items:raise ValueError('Add quantities physically received or returned')
            checked=[];seen=set()
            for l in items:
                pid=integer(l.get('product_id'),'Product',1);qty=integer(l.get('quantity'),'Quantity',1)
                line=next((l for l in b['lines'] if l['product_id']==pid),None)
                if not line or pid in seen:raise ValueError('Choose each billed product once')
                seen.add(pid);key=str(pid)
                limit=line['quantity']-b['received'][key] if action=='receive' else b['received'][key]-b['returned'][key]
                if qty>limit:raise ValueError('Quantity exceeds remaining billed or received units')
                bucket=l.get('bucket','sellable')
                if bucket not in ('sellable','damaged'):raise ValueError('Choose a stock condition')
                checked.append(dict(product_id=pid,quantity=qty,bucket=bucket))
            if action=='receive':
                p=receipt(b['id'],b['lines'],checked)
            else:
                p=dict(bill_id=b['id'],items=checked)
                p['credit']=money(value.get('credit',0),'Supplier credit')
                if p['credit']>b['total']-b['credit']:raise ValueError('Credit exceeds remaining invoice value')
                p['document_id']=stock('writeoff',checked)
        elif action=='void':
            original=entity('business_events',value.get('event_id'))
            if original['kind'] not in ('expense','opening_cash','supplier_payment','supplier_refund','expense_payment','owner_in','owner_out','income','transfer','settlement','allocate_advance','receive','supplier_return'):raise ValueError('This record cannot be reversed independently')
            if when<original['occurred_on']:raise ValueError('Reversal precedes original record')
            if any(e['kind']=='void' and e['payload'].get('event_id')==original['id'] for e in event_rows(db,'9999-12-31')):raise ValueError('Record already reversed')
            p={'event_id':original['id'],'notes':required(value.get('notes'),'Correction reason')}
            op=json.loads(original['payload'])
            if op.get('document_id'):
                result=post_stock(db,dict(request_id='business:'+request,kind='reversal',reversal_of=op['document_id'],occurred_on=when,notes=p['notes']),managed=True)
                db.execute('INSERT INTO business_stock VALUES (?,?)',(eid,result['id']));p['document_id']=result['id']
        elif action=='expense':
            p=dict(amount=money(value.get('amount'),'Expense',1),category=required(value.get('category'),'Expense category'),payee=required(value.get('payee'),'Payee'),notes=str(value.get('notes','')))
            if value.get('supplier_id'):
                p['supplier_id']=entity('suppliers',value['supplier_id'])['id']
        elif action=='link_expense_supplier':
            expense=next((x for x in current['expenses'] if x['id']==value.get('expense_id')),None)
            if not expense:raise ValueError('Choose an existing expense')
            supplier_id=entity('suppliers',value['supplier_id'])['id'] if value.get('supplier_id') else None
            p=dict(expense_id=expense['id'],supplier_id=supplier_id)
        elif action=='allocate_advance':
            amount=money(value.get('amount'),minimum=1);s=next(s for s in current['suppliers'] if s['id']==scope)
            if amount>s['unallocated']:raise ValueError('Allocation exceeds supplier advance')
            if value.get('oldest_first') is True:
                allocations=oldest_bill_allocations(current['bills'],scope,amount)
                if sum(a['amount'] for a in allocations)<amount:raise ValueError('Allocation exceeds outstanding bills')
                p=dict(supplier_id=scope,allocations=allocations,amount=amount)
            else:
                b=bill(value.get('bill_id'))
                if b['supplier_id']!=scope or amount>b['outstanding']:raise ValueError('Allocation exceeds bill balance')
                p=dict(supplier_id=scope,bill_id=b['id'],amount=amount)
        elif action in ('opening_cash','supplier_payment','supplier_refund','expense_payment','owner_in','owner_out','income','transfer','settlement'):
            aid=required(value.get('account_id'),'Cash/bank account');entity('cash_accounts',aid)
            amount=money(value.get('amount'),minimum=1);p=dict(account_id=aid,amount=amount,notes=str(value.get('notes','')))
            if action=='opening_cash' and db.execute("SELECT 1 FROM business_events WHERE kind='opening_cash' AND json_extract(payload,'$.account_id')=?",(aid,)).fetchone():raise ValueError('Opening balance is already recorded')
            if action in ('supplier_payment','supplier_refund'):
                p['supplier_id']=scope
                if action=='supplier_refund':
                    s=next(s for s in current['suppliers'] if s['id']==scope)
                    if amount>s['unallocated']:raise ValueError('Refund exceeds unallocated supplier advance')
                else:
                    method=str(value.get('payment_method') or '').strip()
                    if method not in ('','Cash','UPI','Bank transfer','Card','Cheque','Other'):
                        raise ValueError('Choose a valid payment method')
                    if method:p['payment_method']=method
                    mode=value.get('allocation_mode')
                    if mode in ('oldest','manual','advance'):p['allocation_mode']=mode
                    if 'allocations' not in value:
                        allocations=oldest_bill_allocations(current['bills'],scope,amount)
                    else:
                        allocations=[];seen=set()
                        for a in value['allocations']:
                            b=bill(a.get('bill_id'));n=money(a.get('amount'),minimum=1)
                            if b['id'] in seen or b['supplier_id']!=scope or n>b['outstanding']:raise ValueError('Invalid bill allocation or amount exceeds outstanding')
                            seen.add(b['id']);allocations.append(dict(bill_id=b['id'],amount=n))
                        if sum(a['amount'] for a in allocations)>amount:raise ValueError('Allocated amount exceeds payment')
                    p['allocations']=allocations
            if action=='expense_payment':
                x=next((x for x in current['expenses'] if x['id']==value.get('expense_id')),None)
                if not x or amount>x['outstanding']:raise ValueError('Payment exceeds outstanding expense')
                p['expense_id']=x['id']
            if action=='transfer':
                target=required(value.get('to_account_id'),'Destination account');entity('cash_accounts',target)
                if target==aid:raise ValueError('Choose two different accounts')
                p['to_account_id']=target
            if action=='settlement':
                account=required(value.get('selling_account_id'),'Selling account');entity('accounts',account)
                p.update(selling_account_id=account,fees=money(value.get('fees',0),'Marketplace fees'))
                if db.execute("SELECT 1 FROM business_events WHERE kind='settlement' AND reference=? AND json_extract(payload,'$.selling_account_id')=?",(ref,account)).fetchone():raise ValueError('Settlement already recorded for this selling account')
            if action in ('income','owner_in','owner_out'):p['category']=required(value.get('category'),'Category / reason')
        elif action in ('reserve','market_dispatch'):
            lid=integer(value.get('listing_id'),'Listing',1);listing=entity('listings',lid);qty=integer(value.get('quantity'),'Quantity',1)
            components=[dict(r) for r in db.execute('SELECT product_id,units FROM components WHERE listing_id=?',(lid,))]
            if not components:raise ValueError('Listing needs stock components')
            # Check every later daily cutoff, including already posted dispatches.
            existing=db.execute('SELECT * FROM reservations WHERE id=?',(value.get('reservation_id'),)).fetchone() if action=='market_dispatch' else None
            if existing:
                if existing['closed_on'] or existing['listing_id']!=lid or existing['quantity']!=qty or existing['occurred_on']>when:raise ValueError('Allocation conflicts with source dispatch')
                rid=existing['id'];components=json.loads(existing['components'])
            else:
                dates={when}|{r[0] for r in db.execute('SELECT occurred_on FROM documents WHERE occurred_on>=?',(when,))}|{r[0] for r in db.execute('SELECT occurred_on FROM reservations WHERE occurred_on>=?',(when,))}
                for on in dates:
                    balances,reserved=stock_balances(db,on)
                    if any(balances[c['product_id']]['sellable']-reserved[c['product_id']]<c['units']*qty
                           for c in components):raise ValueError('Insufficient available stock for this reservation')
                db.execute('INSERT INTO reservations(id,account_id,reference,listing_id,quantity,occurred_on,components) VALUES (?,?,?,?,?,?,?)',(eid,listing['account_id'],ref,lid,qty,when,canonical(components)));rid=eid
            p={'reservation_id':rid}
            if action=='market_dispatch':
                db.execute('UPDATE reservations SET closed_on=? WHERE id=?',(when,rid))
                costs={x['id']:x for x in valuation(db,when)['products']}
                items=[dict(product_id=c['product_id'],quantity=c['units']*qty,bucket='sellable') for c in components]
                did=stock('writeoff',items);db.execute('UPDATE reservations SET document_id=? WHERE id=?',(did,rid));p['document_id']=did
                for item in items:
                    cost=costs[item['product_id']]
                    if cost['complete'] and cost['average_cost'] is not None:db.execute('INSERT INTO stock_costs VALUES (?,?,?)',(did,item['product_id'],round(cost['average_cost']*item['quantity'])))
        elif action in ('release','dispatch_reserved'):
            r=entity('reservations',value.get('reservation_id'))
            if r['closed_on']:raise ValueError('Reservation is already closed')
            if when<r['occurred_on']:raise ValueError('Event precedes reservation')
            db.execute('UPDATE reservations SET closed_on=? WHERE id=?',(when,r['id']))
            p={'reservation_id':r['id']}
            if action=='dispatch_reserved':
                items=[dict(product_id=c['product_id'],quantity=c['units']*r['quantity'],bucket='sellable') for c in json.loads(r['components'])]
                costs={x['id']:x for x in valuation(db,when)['products']}
                did=stock('writeoff',items);db.execute('UPDATE reservations SET document_id=? WHERE id=?',(did,r['id']));p['document_id']=did
                for item in items:
                    cost=costs[item['product_id']]
                    if cost['complete'] and cost['average_cost'] is not None:db.execute('INSERT INTO stock_costs VALUES (?,?,?)',(did,item['product_id'],round(cost['average_cost']*item['quantity'])))
        elif action=='return_receive':
            r=entity('reservations',value.get('reservation_id'))
            if not r['document_id'] or when<r['closed_on']:raise ValueError('Choose a dispatched order before receiving its return')
            received=integer(value.get('received'),'Actually received listing units',0)
            if received>r['quantity']:raise ValueError('Return exceeds dispatched quantity')
            db.execute('INSERT INTO warehouse_returns(id,reservation_id,occurred_on,received,notes) VALUES (?,?,?,?,?)',(eid,r['id'],when,received,str(value.get('notes',''))));p={'return_id':eid,'received':received}
        elif action=='return_inspect':
            r=entity('warehouse_returns',value.get('return_id'));order=entity('reservations',r['reservation_id'])
            if db.execute('SELECT 1 FROM marketplace_returns WHERE return_id=?',(r['id'],)).fetchone():
                raise ValueError('Use the marketplace component inspection for this return')
            if r['inspected_on'] or when<r['occurred_on']:raise ValueError('Return already inspected or inspection precedes receipt')
            split={k:integer(value.get(k,0),k.title()+' units',0) for k in ('sellable','damaged','missing','wrong')}
            if sum(split.values())!=order['quantity'] or split['sellable']+split['damaged']+split['wrong']!=r['received']:raise ValueError('Inspection must explain all dispatched units and match the quantity physically received')
            db.execute('UPDATE warehouse_returns SET inspected_on=?,sellable=?,damaged=?,missing=?,wrong=?,notes=? WHERE id=?',(when,split['sellable'],split['damaged'],split['missing'],split['wrong'],str(value.get('notes','')),r['id']))
            p={'return_id':r['id'],**split};p['documents']=[]
            for bucket in ('sellable','damaged'):
                if not split[bucket]:continue
                items=[dict(product_id=c['product_id'],quantity=c['units']*split[bucket],bucket=bucket) for c in json.loads(order['components'])]
                result=post_stock(db,dict(request_id='business:'+request+':'+bucket,kind='return',occurred_on=when,notes=ref,items=items),managed=True)
                db.execute('INSERT INTO business_stock VALUES (?,?)',(eid,result['id']));p['documents'].append(result['id'])
                for item in items:
                    original=db.execute('SELECT total_cost FROM stock_costs WHERE document_id=? AND product_id=?',(order['document_id'],item['product_id'])).fetchone()
                    if original:db.execute('INSERT OR IGNORE INTO stock_costs VALUES (?,?,?)',(result['id'],item['product_id'],round(original['total_cost']*split[bucket]/order['quantity'])))
        else:raise ValueError('Unknown business action')
        if isinstance(value.get('source'),dict):p['source']=value['source']
        db.execute('UPDATE business_events SET payload=? WHERE id=?',(canonical(p),eid))
        # Warehouse order actions validate their own stock constraints and do not
        # change supplier bills, payments or expense allocations.
        cutoffs=()
        if action not in ('reserve','market_dispatch','release','dispatch_reserved'):
            cutoffs={when}|{r[0] for r in db.execute('SELECT DISTINCT occurred_on FROM business_events WHERE occurred_on>?',(when,))}
        for cutoff in cutoffs:
            check=report(db,cutoff)
            if any(b['paid']>b['total'] for b in check['bills']) or any(s['unallocated']<0 for s in check['suppliers']) or any(x['outstanding']<0 for x in check['expenses']):raise ValueError('This date conflicts with a later payment or allocation')
            expense_ids={x['id'] for x in check['expenses']}
            voids={e['payload']['event_id'] for e in check['events'] if e['kind']=='void'}
            if any(e['kind']=='expense_payment' and e['id'] not in voids and e['payload']['expense_id'] not in expense_ids for e in check['events']):raise ValueError('Reverse expense payments before reversing their expense')
            for b in check['bills']:
                if b['cancelled'] and (b['paid'] or b['credit'] or any(b['received'].values()) or any(b['returned'].values())):raise ValueError('Cancelled bill has linked activity; reverse that activity first')
                if b['credit']>b['total'] or any(b['received'][str(l['product_id'])]>l['quantity'] for l in b['lines']):raise ValueError('This date would exceed the invoice quantity or credit after later activity')
                if any(b['returned'][str(l['product_id'])]>b['received'][str(l['product_id'])] for l in b['lines']):raise ValueError('Reverse supplier returns before reversing their receipts')
        db.commit();return dict(id=eid,duplicate=False,reference=ref)
    except Exception:
        db.rollback();raise


def import_csv(db,value):
    """Deterministic extraction only; a CSV never confirms a bill or receipt."""
    filename,blob=attachment(value)
    if not filename.lower().endswith('.csv'):raise ValueError('Automatic line extraction currently supports CSV bills; enter PDF/image details in the review form')
    try:rows=list(csv.DictReader(io.StringIO(blob.decode('utf-8-sig'))))
    except (UnicodeError,csv.Error):raise ValueError('Upload a UTF-8 CSV') from None
    if not rows or len(rows)>1000:raise ValueError('CSV must contain 1â€“1000 product rows')
    products={p['sku']:p['id'] for p in db.execute('SELECT id,sku FROM products')};items=[];unmapped=[]
    for row in rows:
        sku=str(row.get('sku','')).strip();pid=products.get(sku)
        if not pid:unmapped.append(sku)
        items.append(dict(product_id=pid or '',sku=sku,quantity=row.get('quantity',''),rate=row.get('rate',''),discount=row.get('discount',0) or 0,tax=row.get('tax',0) or 0,freight=row.get('freight',0) or 0))
    return dict(items=items,unmapped=unmapped)


def valuation(db,on):
    """Daily weighted average, using earlier stock cost for unpriced returns.

    Stock transfers between conditions have zero net quantity. Tax recorded on
    purchase lines is excluded; no tax credit eligibility is inferred.
    """
    from collections import defaultdict
    balances=defaultdict(lambda:dict(quantity=0,cost=Decimal(0),unknown=Decimal(0),outflow_cost=Decimal(0)))
    rows=db.execute('''WITH additions AS (
        SELECT d.id,d.kind,d.reference,d.occurred_on,d.created_at,m.product_id,SUM(m.quantity) quantity
        FROM documents d JOIN movements m ON m.document_id=d.id WHERE d.occurred_on<=?
        GROUP BY d.id,m.product_id
    )
    SELECT a.*,c.total_cost,
        (SELECT COALESCE(SUM(x.quantity),0) FROM stock_cost_corrections x
         WHERE x.document_id=a.id AND x.product_id=a.product_id) corrected_quantity,
        (SELECT COALESCE(SUM(x.total_cost),0) FROM stock_cost_corrections x
         WHERE x.document_id=a.id AND x.product_id=a.product_id) corrected_cost
    FROM additions a LEFT JOIN stock_costs c ON c.document_id=a.id AND c.product_id=a.product_id
    ORDER BY a.occurred_on,CASE WHEN a.quantity>0 THEN 0 ELSE 1 END,a.created_at,a.id''',(on,))
    missing_sources=defaultdict(list)
    last_average_cost={}
    for r in rows:
        b=balances[r['product_id']];n=r['quantity']
        if n>0:
            if r['total_cost'] is None:
                missing=n-r['corrected_quantity']
                b['cost']+=r['corrected_cost']
                prior_average=last_average_cost.get(r['product_id'])
                if missing and r['kind']=='return' and prior_average is not None:
                    b['cost']+=(prior_average*missing).quantize(Decimal('1'),rounding=ROUND_HALF_UP)
                    missing=0
                b['unknown']+=missing
                if missing:
                    missing_sources[r['product_id']].append(dict(
                        document_id=r['id'],reference=r['reference'],kind=r['kind'],
                        occurred_on=r['occurred_on'],missing_quantity=missing))
            else:b['cost']+=r['total_cost']
        elif n<0:
            if b['quantity']<=0:raise ValueError('Cannot value a stock deduction before its receipt')
            fraction=Decimal(-n)/b['quantity'];removed=b['cost']*fraction
            b['cost']-=removed;b['unknown']*=1-fraction;b['outflow_cost']+=removed
        b['quantity']+=n
        if b['quantity']>0 and b['unknown']==0:
            last_average_cost[r['product_id']]=b['cost']/b['quantity']
        if b['quantity']==0:missing_sources.pop(r['product_id'],None)
    products=[]
    for p in db.execute('SELECT id,sku,name FROM products ORDER BY sku'):
        b=balances[p['id']];complete=b['unknown']==0
        products.append(dict(p)|dict(quantity=b['quantity'],complete=complete,unknown_units=float(b['unknown']),value=int(b['cost'].quantize(Decimal('1'),rounding=ROUND_HALF_UP)) if complete else None,known_value=int(b['cost'].quantize(Decimal('1'),rounding=ROUND_HALF_UP)),average_cost=float(b['cost']/b['quantity']) if complete and b['quantity'] else None))
        prior_average=last_average_cost.get(p['id'])
        products[-1]['last_average_cost']=float(prior_average) if prior_average is not None else None
        if not complete:products[-1]['missing_cost_sources']=missing_sources[p['id']]
    return dict(products=products,complete=all(p['complete'] for p in products),known_value=sum(p['known_value'] for p in products))
