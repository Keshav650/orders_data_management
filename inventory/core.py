"""Shared physical stock. Marketplace accounts own listings, never warehouse stock."""
import csv
import hashlib
import io
import json
import sqlite3
import uuid
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone, date
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from selling_accounts import read_accounts

SCHEMA='''
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS products(id INTEGER PRIMARY KEY,sku TEXT NOT NULL UNIQUE,
 name TEXT NOT NULL,unit TEXT NOT NULL,notes TEXT NOT NULL DEFAULT '',reorder_level INTEGER NOT NULL DEFAULT 0 CHECK(reorder_level>=0));
CREATE TABLE IF NOT EXISTS accounts(id TEXT PRIMARY KEY,marketplace TEXT NOT NULL,name TEXT NOT NULL);
INSERT OR IGNORE INTO accounts VALUES('amazon-main','amazon','Amazon · Main');
INSERT OR IGNORE INTO accounts VALUES('flipkart-main','flipkart','Flipkart · Main');
INSERT OR IGNORE INTO accounts VALUES('meesho-main','meesho','Meesho · Main');
CREATE TABLE IF NOT EXISTS listings(id INTEGER PRIMARY KEY,account_id TEXT NOT NULL REFERENCES accounts(id),
 seller_sku TEXT NOT NULL,title TEXT NOT NULL,UNIQUE(account_id,seller_sku));
CREATE TABLE IF NOT EXISTS components(listing_id INTEGER REFERENCES listings(id),product_id INTEGER REFERENCES products(id),
 units INTEGER NOT NULL CHECK(units>0),PRIMARY KEY(listing_id,product_id));
CREATE TABLE IF NOT EXISTS documents(id TEXT PRIMARY KEY,request_id TEXT NOT NULL UNIQUE,fingerprint TEXT NOT NULL,
 kind TEXT NOT NULL,scope TEXT NOT NULL,reference TEXT NOT NULL,occurred_on TEXT NOT NULL,notes TEXT NOT NULL,
 payload TEXT NOT NULL,reversal_of TEXT UNIQUE REFERENCES documents(id),created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 UNIQUE(kind,scope,reference));
CREATE INDEX IF NOT EXISTS stock_document_reference ON documents(reference);
CREATE TABLE IF NOT EXISTS movements(id INTEGER PRIMARY KEY,document_id TEXT NOT NULL REFERENCES documents(id),
 product_id INTEGER NOT NULL REFERENCES products(id),bucket TEXT NOT NULL CHECK(bucket IN ('sellable','damaged')),
 quantity INTEGER NOT NULL CHECK(quantity!=0));
CREATE INDEX IF NOT EXISTS stock_product ON movements(product_id,bucket);
CREATE TABLE IF NOT EXISTS openings(product_id INTEGER PRIMARY KEY REFERENCES products(id),document_id TEXT REFERENCES documents(id));
CREATE TABLE IF NOT EXISTS reservations(id TEXT PRIMARY KEY,account_id TEXT NOT NULL REFERENCES accounts(id),reference TEXT NOT NULL,
 listing_id INTEGER NOT NULL REFERENCES listings(id),quantity INTEGER NOT NULL,occurred_on TEXT NOT NULL,
 closed_on TEXT,document_id TEXT REFERENCES documents(id),components TEXT NOT NULL,UNIQUE(account_id,reference));
CREATE TABLE IF NOT EXISTS stock_sync_settings(id INTEGER PRIMARY KEY CHECK(id=1),enabled INTEGER NOT NULL,start_on TEXT NOT NULL);
INSERT OR IGNORE INTO stock_sync_settings VALUES(1,0,'');
CREATE TABLE IF NOT EXISTS stock_sync_listings(listing_id INTEGER PRIMARY KEY REFERENCES listings(id),start_on TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS stock_sync_state(id INTEGER PRIMARY KEY CHECK(id=1),payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS stock_event_migrations(name TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS reference_sequences(stem TEXT PRIMARY KEY,number INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS marketplace_cutover(id INTEGER PRIMARY KEY CHECK(id=1),cutover_on TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS marketplace_cutover_reviews(
 account_id TEXT NOT NULL,item_id TEXT NOT NULL,cutover_on TEXT NOT NULL,
 decision TEXT NOT NULL CHECK(decision IN ('opening','dispatch')),dispatch_on TEXT,
 reviewed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 PRIMARY KEY(account_id,item_id,cutover_on));
CREATE TABLE IF NOT EXISTS marketplace_cutover_pending(
 account_id TEXT NOT NULL,item_id TEXT NOT NULL,cutover_on TEXT NOT NULL,
 observed_on TEXT NOT NULL,PRIMARY KEY(account_id,item_id,cutover_on));
'''

STOCK_REFERENCE_PREFIXES={'opening':'STK','receipt':'RCV','dispatch':'DSP','return':'RET',
                          'damage':'DMG','writeoff':'WOF','adjustment':'ADJ','reversal':'REV'}

def next_reference(db,prefix,when):
    """Allocate a readable reference inside the caller's write transaction."""
    stem=prefix+'-'+when.replace('-','')
    while True:
        number=db.execute('''INSERT INTO reference_sequences(stem,number) VALUES (?,1)
            ON CONFLICT(stem) DO UPDATE SET number=number+1 RETURNING number''',(stem,)).fetchone()[0]
        reference=f'{stem}-{number:03d}'
        taken=db.execute('''SELECT 1 FROM documents WHERE reference=?
            UNION ALL SELECT 1 FROM business_events WHERE reference=?
            UNION ALL SELECT 1 FROM bills WHERE invoice=? LIMIT 1''',(reference,reference,reference)).fetchone()
        if not taken:return reference

def today():return datetime.now(timezone(timedelta(hours=5,minutes=30))).date().isoformat()
def text(value):return str(value or '').strip()
def integer(value,label='Quantity',minimum=None):
    s=str(value).strip()
    try:n=int(s)
    except (ValueError,TypeError):raise ValueError(label+' must be a whole number') from None
    if str(n)!=s and s not in ('+'+str(n),):raise ValueError(label+' must be a whole number')
    if minimum is not None and n<minimum:raise ValueError(f'{label} must be at least {minimum}')
    return n
def day(value):
    try:return date.fromisoformat(str(value)).isoformat()
    except ValueError:raise ValueError('Use a valid YYYY-MM-DD date') from None
def connect(path,read_only=False):
    path=Path(path)
    if read_only:
        db=sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=30)
        db.row_factory=sqlite3.Row
        return db
    path.parent.mkdir(parents=True,exist_ok=True)
    db=sqlite3.connect(path,timeout=30);db.row_factory=sqlite3.Row
    db.executescript(SCHEMA)
    from business import SCHEMA as BUSINESS_SCHEMA
    db.executescript(BUSINESS_SCHEMA)
    return db
def canonical(value):return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False)

def save_product(db,value):
    sku,name,unit=(text(value.get(k)) for k in ('sku','name','unit'))
    if not sku or not name or not unit:raise ValueError('SKU, product name and stock unit are required')
    level=integer(value.get('reorder_level',0),'Reorder level',0)
    with db:
        if value.get('id'):
            old=db.execute('SELECT * FROM products WHERE id=?',(value['id'],)).fetchone()
            if not old:raise ValueError('Unknown product')
            if old['sku']!=sku:raise ValueError('Master SKU cannot be changed after creation')
            if old['unit']!=unit and db.execute('SELECT 1 FROM movements WHERE product_id=?',(old['id'],)).fetchone():
                raise ValueError('Stock unit cannot change after stock movements; create a separate product for a different unit')
            db.execute('UPDATE products SET name=?,unit=?,notes=?,reorder_level=? WHERE id=?',(name,unit,text(value.get('notes')),level,old['id']))
            return old['id']
        if db.execute('SELECT 1 FROM products WHERE sku=?',(sku,)).fetchone():raise ValueError('Master SKU already exists')
        return db.execute('INSERT INTO products(sku,name,unit,notes,reorder_level) VALUES (?,?,?,?,?)',(sku,name,unit,text(value.get('notes')),level)).lastrowid

def save_listing(db,value):
    account,sku=text(value.get('account_id')),text(value.get('seller_sku'))
    if not db.execute('SELECT 1 FROM accounts WHERE id=?',(account,)).fetchone():raise ValueError('Choose a selling account')
    if not sku:raise ValueError('Marketplace SKU is required')
    components=value.get('components')
    if not isinstance(components,list) or not components:raise ValueError('Add at least one stock component')
    checked={}
    for c in components:
        pid=integer(c.get('product_id'),'Product ID',1);units=integer(c.get('units'),'Units per listing',1)
        if pid in checked:raise ValueError('Each component product must appear only once')
        if not db.execute('SELECT 1 FROM products WHERE id=?',(pid,)).fetchone():raise ValueError('Unknown component product')
        checked[pid]=units
    with db:
        old=db.execute('SELECT id FROM listings WHERE account_id=? AND seller_sku=?',(account,sku)).fetchone()
        if old:
            lid=old['id'];db.execute('UPDATE listings SET title=? WHERE id=?',(text(value.get('title')),lid))
            db.execute('DELETE FROM components WHERE listing_id=?',(lid,))
        else:lid=db.execute('INSERT INTO listings(account_id,seller_sku,title) VALUES (?,?,?)',(account,sku,text(value.get('title')))).lastrowid
        for pid,units in checked.items():db.execute('INSERT INTO components VALUES (?,?,?)',(lid,pid,units))
    return lid

def post_stock(db,value,managed=False,price_return=False):
    """One append-only document; serialize writers and reject historical negatives."""
    request=text(value.get('request_id'))
    if not request or len(request)>100:raise ValueError('A request ID is required')
    fingerprint=hashlib.sha256(canonical(value).encode()).hexdigest()
    if not managed:db.execute('BEGIN IMMEDIATE')
    try:
        old=db.execute('SELECT id,fingerprint,reference FROM documents WHERE request_id=?',(request,)).fetchone()
        if old:
            if old['fingerprint']!=fingerprint:raise ValueError('This request ID was already used for different data')
            if not managed:db.rollback()
            return dict(id=old['id'],duplicate=True,reference=old['reference'])
        kind=text(value.get('kind'));when=day(value.get('occurred_on'))
        if when>today():raise ValueError('Future stock movements are not allowed')
        reference=text(value.get('reference'));notes=text(value.get('notes'))
        if kind not in ('opening','receipt','dispatch','return','damage','writeoff','adjustment','reversal'):
            raise ValueError('Unknown stock movement')
        if kind=='dispatch' and not reference:raise ValueError('Order reference is required for a dispatch')
        if not reference:reference=next_reference(db,STOCK_REFERENCE_PREFIXES[kind],when)
        if kind in ('damage','writeoff','adjustment','reversal') and not notes:raise ValueError('Give a reason for this stock change')
        scope='warehouse';lines=[];reversal=None;frozen=dict(value)
        if kind=='reversal':
            reversal=text(value.get('reversal_of'));original=db.execute('SELECT * FROM documents WHERE id=?',(reversal,)).fetchone()
            if not original or original['kind']=='reversal':raise ValueError('Choose an original stock document')
            if not managed and db.execute('SELECT 1 FROM business_stock WHERE document_id=?',(reversal,)).fetchone():raise ValueError('Correct this linked document from Purchases or Orders so its related records stay consistent')
            if db.execute('SELECT 1 FROM reservations WHERE document_id=?',(reversal,)).fetchone():raise ValueError('An allocated dispatch cannot be reversed independently of its order')
            if when<original['occurred_on']:raise ValueError('Reversal cannot precede the original document')
            if db.execute('SELECT 1 FROM documents WHERE reversal_of=?',(reversal,)).fetchone():raise ValueError('This document was already reversed')
            scope=original['scope']
            lines=[(r['product_id'],r['bucket'],-r['quantity']) for r in db.execute('SELECT * FROM movements WHERE document_id=?',(reversal,))]
        elif kind=='dispatch':
            lid=integer(value.get('listing_id'),'Listing ID',1);qty=integer(value.get('quantity'),'Listing quantity',1)
            listing=db.execute('SELECT * FROM listings WHERE id=?',(lid,)).fetchone()
            if not listing:raise ValueError('Choose a mapped marketplace listing')
            scope=listing['account_id']
            lines=[(r['product_id'],'sellable',-r['units']*qty) for r in db.execute('SELECT * FROM components WHERE listing_id=?',(lid,))]
            if not lines:raise ValueError('Listing has no stock components')
            frozen['listing_snapshot']=dict(listing);frozen['components']=[dict(product_id=p,units=-n//qty) for p,b,n in lines]
        else:
            items=value.get('items')
            if not isinstance(items,list) or not items:raise ValueError('Add at least one stock line')
            seen=set()
            for item in items:
                pid=integer(item.get('product_id'),'Product ID',1)
                if not db.execute('SELECT 1 FROM products WHERE id=?',(pid,)).fetchone():raise ValueError('Unknown product')
                qty=integer(item.get('quantity'),'Quantity',None if kind=='adjustment' else 1)
                if qty==0:raise ValueError('Quantity must not be zero')
                bucket=text(item.get('bucket') or 'sellable')
                if bucket not in ('sellable','damaged'):raise ValueError('Choose sellable or damaged stock')
                key=(pid,bucket) if kind=='opening' or managed and kind=='adjustment' else pid
                if key in seen:raise ValueError('Each product/condition must appear once in an opening count; other movements allow one line per product')
                seen.add(key)
                if kind=='opening' and db.execute('SELECT 1 FROM movements WHERE product_id=?',(pid,)).fetchone():raise ValueError('Opening stock must be the first movement for this product; use an adjustment to correct it')
                if kind=='damage':lines.extend([(pid,'sellable',-qty),(pid,'damaged',qty)])
                elif kind=='writeoff':lines.append((pid,bucket,-qty))
                else:lines.append((pid,bucket,qty))
        if db.execute('SELECT 1 FROM documents WHERE kind=? AND scope=? AND reference=?',(kind,scope,reference)).fetchone():
            raise ValueError('This reference is already recorded for this movement and account')
        # Check every affected product/bucket over the whole dated history, not
        # merely today's total. A backdated deduction must not hide a shortage.
        changes=defaultdict(int)
        for pid,bucket,qty in lines:changes[pid,bucket]+=qty
        for (pid,bucket),delta in changes.items():
            history=defaultdict(int)
            for r in db.execute('SELECT d.occurred_on,SUM(m.quantity) AS n FROM movements m JOIN documents d ON d.id=m.document_id WHERE m.product_id=? AND m.bucket=? GROUP BY d.occurred_on',(pid,bucket)):
                history[r['occurred_on']]+=r['n']
            history[when]+=delta;balance=0
            # Reservations protect sellable units at every affected date.
            if bucket=='sellable':
                for r in db.execute('SELECT * FROM reservations'):
                    units=sum(c['units'] for c in json.loads(r['components']) if c['product_id']==pid)*r['quantity']
                    if units:
                        history[r['occurred_on']]-=units
                        if r['closed_on']:history[r['closed_on']]+=units
            for dated,n in sorted(history.items()):
                balance+=n
                if balance<0:
                    sku=db.execute('SELECT sku FROM products WHERE id=?',(pid,)).fetchone()['sku']
                    raise ValueError(f'{sku}: insufficient {bucket} stock on {dated}; no lines were saved')
        automatic_costs={}
        if kind=='return' or price_return:
            from business import valuation
            from decimal import Decimal, ROUND_HALF_UP
            net_quantities={}
            for product,_,quantity in lines:
                net_quantities[product]=net_quantities.get(product,0)+quantity
            manual_products={int(item['product_id']) for item in items if str(item.get('unit_cost','')).strip()}
            for product in valuation(db,when)['products']:
                pid=product['id']
                quantity=net_quantities.get(pid,0)
                average=product['last_average_cost']
                if quantity>0 and pid not in manual_products and average is not None:
                    automatic_costs[pid]=int((Decimal(str(average))*quantity).quantize(Decimal('1'),rounding=ROUND_HALF_UP))
        did=str(uuid.uuid4())
        db.execute('INSERT INTO documents(id,request_id,fingerprint,kind,scope,reference,occurred_on,notes,payload,reversal_of) VALUES (?,?,?,?,?,?,?,?,?,?)',(did,request,fingerprint,kind,scope,reference,when,notes,canonical(frozen),reversal))
        for pid,bucket,qty in lines:db.execute('INSERT INTO movements(document_id,product_id,bucket,quantity) VALUES (?,?,?,?)',(did,pid,bucket,qty))
        if kind in ('opening','receipt','return','adjustment'):
            from business import money
            additions=[item for item in value.get('items',[]) if int(item['quantity'])>0]
            costs={}
            for item in additions:
                if str(item.get('unit_cost','')).strip():
                    pid=int(item['product_id']);costs[pid]=costs.get(pid,0)+money(item['unit_cost'],'Unit cost')*int(item['quantity'])
            for pid,cost in costs.items():
                if all(str(i.get('unit_cost','')).strip() for i in additions if int(i['product_id'])==pid):db.execute('INSERT INTO stock_costs VALUES (?,?,?)',(did,pid,cost))
            db.executemany('INSERT INTO stock_costs VALUES (?,?,?)',
                           ((did,pid,cost) for pid,cost in automatic_costs.items()))
        if kind=='opening':
            for pid in {p for p,b,n in lines}:db.execute('INSERT INTO openings VALUES (?,?)',(pid,did))
        if not managed:db.commit()
        return dict(id=did,duplicate=False,reference=reference)
    except Exception:
        if not managed:db.rollback()
        raise

def stock_balances(db,on):
    counts=defaultdict(lambda:dict(sellable=0,damaged=0))
    for r in db.execute('SELECT m.product_id,m.bucket,SUM(m.quantity) n FROM movements m JOIN documents d ON d.id=m.document_id WHERE d.occurred_on<=? GROUP BY m.product_id,m.bucket',(on,)):
        counts[r['product_id']][r['bucket']]=r['n']
    reserved=defaultdict(int)
    for r in db.execute('SELECT * FROM reservations WHERE occurred_on<=? AND (closed_on IS NULL OR closed_on>?)',(on,on)):
        for c in json.loads(r['components']):reserved[c['product_id']]+=c['units']*r['quantity']
    return counts,reserved


def snapshot(db,on=None):
    on=day(on or today());products=[dict(r) for r in db.execute('SELECT * FROM products ORDER BY sku')]
    counts,reserved=stock_balances(db,on)
    for p in products:
        p.update(counts[p['id']]);p['reserved']=reserved[p['id']];p['available']=p['sellable']-p['reserved'];p['low_stock']=p['available']<=p['reorder_level']
        p['awaiting_inspection']=0
    pending=defaultdict(int)
    for r in db.execute('SELECT w.received,r.components FROM warehouse_returns w JOIN reservations r ON r.id=w.reservation_id WHERE w.occurred_on<=? AND (w.inspected_on IS NULL OR w.inspected_on>?)',(on,on)):
        for c in json.loads(r['components']):pending[c['product_id']]+=c['units']*r['received']
    for p in products:p['awaiting_inspection']=pending[p['id']]
    listings=[]
    for row in db.execute('SELECT l.*,a.name account_name,a.marketplace FROM listings l JOIN accounts a ON a.id=l.account_id ORDER BY a.marketplace,l.seller_sku'):
        r=dict(row);r['components']=[dict(c) for c in db.execute('SELECT c.*,p.sku,p.name,p.unit FROM components c JOIN products p ON p.id=c.product_id WHERE listing_id=? ORDER BY p.sku',(r['id'],))]
        r['can_fulfil']=min(((counts[c['product_id']]['sellable']-reserved[c['product_id']])//c['units'] for c in r['components']),default=0)
        listings.append(r)
    documents=[]
    for row in db.execute('SELECT d.*,(SELECT id FROM documents r WHERE r.reversal_of=d.id) reversed_by FROM documents d WHERE occurred_on<=? ORDER BY occurred_on DESC,created_at DESC,id DESC LIMIT 300',(on,)):
        r=dict(row);r.pop('fingerprint');r['payload']=json.loads(r['payload']);r['lines']=[dict(l) for l in db.execute('SELECT m.*,p.sku,p.unit FROM movements m JOIN products p ON p.id=m.product_id WHERE document_id=?',(r['id'],))]
        linked=db.execute('SELECT e.kind FROM business_stock s JOIN business_events e ON e.id=s.event_id WHERE s.document_id=?',(r['id'],)).fetchone()
        r['business_kind']=linked['kind'] if linked else None;documents.append(r)
    return dict(as_of=on,products=products,listings=listings,accounts=[dict(r) for r in db.execute('SELECT * FROM accounts ORDER BY marketplace,name')],documents=documents,
        totals=dict(products=len(products),sellable=sum(p['sellable'] for p in products),damaged=sum(p['damaged'] for p in products),low_stock=sum(p['low_stock'] for p in products)))

def marketplace_accounts(root):
    return [dict(id=account['id'],marketplace=platform,name=platform.title()+' · '+account['name'])
            for platform in ('amazon','flipkart','meesho') for account in read_accounts(root,platform)]


def sync_accounts(db,root):
    with db:
        db.executemany('INSERT INTO accounts(id,marketplace,name) VALUES (:id,:marketplace,:name) ON CONFLICT(id) DO UPDATE SET name=excluded.name',
                       marketplace_accounts(root))


def marketplace_candidates(root):
    queries={'flipkart':('fk_products','sku','title'),'amazon':('products','sku','sku'),'meesho':('products','sku','display_sku')}
    rows=[];errors=[]
    for platform,(table,sku,title) in queries.items():
        try:
            for account in read_accounts(root,platform):
                path=account['path']
                if not path.exists():continue
                db=sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)
                try:
                    for r in db.execute(f'SELECT {sku},{title} FROM {table} ORDER BY {sku}'):
                        rows.append(dict(account_id=account['id'],account_name=account['name'],marketplace=platform,seller_sku=r[0],title=r[1]))
                finally:db.close()
        except sqlite3.Error:errors.append(platform+': source catalogue could not be read')
    return dict(rows=rows,errors=errors)

def export_stock(db,on=None):
    out=io.StringIO(newline='');writer=csv.writer(out);writer.writerow(['master_sku','name','stock_unit','sellable','reserved','available','awaiting_inspection','damaged','reorder_level','as_of'])
    snap=snapshot(db,on)
    for p in snap['products']:
        values=[p['sku'],p['name'],p['unit'],p['sellable'],p['reserved'],p['available'],p['awaiting_inspection'],p['damaged'],p['reorder_level'],snap['as_of']]
        writer.writerow(["'"+v if isinstance(v,str) and v.startswith(('=','+','-','@','\t','\r')) else v for v in values])
    return out.getvalue().encode('utf-8-sig')
