"""Read-only marketplace adapters; movements require an explicit reviewed sync.

No receipt is inferred from a refund, RTO status or marketplace recovery default.
"""
import hashlib
import json
import sqlite3
import threading
from datetime import datetime,timezone
from contextlib import closing
from selling_accounts import read_accounts
from core import day,today,sync_accounts
from business import write


def source_orders(root,since,only_keys=None):
    rows=[];errors=[]
    selected={}
    if only_keys is not None:
        for key in sorted(only_keys):
            account,_,item=key.partition(':')
            selected.setdefault(account,[]).append(item)
    for platform in ('amazon','flipkart','meesho'):
        for a in read_accounts(root,platform):
            if not a['path'].exists():continue
            if only_keys is not None and a['id'] not in selected:continue
            try:
                with closing(sqlite3.connect(a['path'].resolve().as_uri()+'?mode=ro',uri=True)) as source:
                    source.row_factory=sqlite3.Row
                    if platform=='flipkart':query='SELECT item_id item,order_id,sku,quantity,status,ordered_on ordered,dispatched_on dispatched FROM fk_orders WHERE ordered_on>=?'
                    elif platform=='amazon':query="SELECT order_item_id item,amazon_order_id order_id,sku,quantity,order_status status,substr(purchase_date,1,10) ordered,'' dispatched,fulfillment_channel,fulfilled_by FROM orders WHERE purchase_date>=?"
                    else:query="SELECT e.sub_order_id item,e.sub_order_id order_id,e.sku,e.quantity,e.status,e.order_date ordered,'' dispatched FROM order_events e JOIN order_current c ON c.fingerprint=e.fingerprint WHERE e.order_date>=?"
                    corrected=set()
                    if platform=='flipkart' and source.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='fk_status_corrections'").fetchone():
                        corrected={r[0] for r in source.execute('SELECT DISTINCT item_id FROM fk_status_corrections WHERE effective_on<=?',(today(),))}
                    batches=[(query,(since,))]
                    if only_keys is not None:
                        ids=selected[a['id']]
                        column={'flipkart':'item_id','amazon':'order_item_id','meesho':'e.sub_order_id'}[platform]
                        batches=[]
                        for i in range(0,len(ids),500):
                            batch=ids[i:i+500]
                            placeholders=','.join('?' for _ in batch)
                            batches.append((f'{query} AND {column} IN ({placeholders})',(since,*batch)))
                    for sql,params in batches:
                        for r in source.execute(sql,params):
                            row=dict(r)|dict(platform=platform,account_id=a['id'],account_name=a['name'])
                            if r['item'] in corrected:row['source_review']='Manual marketplace status correction exists; verify shipping evidence before posting warehouse stock'
                            rows.append(row)
            except sqlite3.Error as exc:errors.append(f"{platform} / {a['name']}: {exc}")
    return rows,errors


def preview(db,root,since,only_keys=None):
    since=day(since)
    if since>today():raise ValueError('Start date cannot be in the future')
    source,errors=source_orders(root,since,only_keys);result=[]
    for row in source:
        row['key']=row['account_id']+':'+row['item'];row['reference']='MARKET:'+row['key']
        status=str(row['status'] or '').upper().replace(' ','_');row['issues']=[]
        if status in ('CANCELLED','CANCELED'):action='release'
        elif status in ('SHIPPED','DISPATCHED','DELIVERED'):action='market_dispatch'
        elif row['platform']=='flipkart' and status=='READY_TO_SHIP' and row['dispatched']:
            # The orders report can retain Ready to ship after recording dispatch.
            action='market_dispatch'
        elif status in ('RETURN_REQUESTED','RETURNED','RETURN','RTO','LOST'):
            if row['dispatched']:action='market_dispatch'
            else:action='review';row['issues'].append('Return/lost status alone does not prove warehouse dispatch; check shipping evidence')
        elif status in ('APPROVED','CREATED','PENDING','UNSHIPPED','READY_TO_SHIP','PACKED','PROCESSING'):action='reserve'
        else:action='review';row['issues'].append('Unrecognised source status; review manually')
        if row['platform']=='meesho':
            # Meesho's catalogue keys use importer.sku_key(), while order rows
            # retain the original display spelling. Keep other platforms exact.
            key=lambda sku:' '.join(str(sku or '').split()).casefold()
            matches=[r for r in db.execute('SELECT id,seller_sku FROM listings WHERE account_id=?',(row['account_id'],)) if key(r['seller_sku'])==key(row['sku'])]
            listing=matches[0] if len(matches)==1 else None
            if len(matches)>1:row['issues'].append('Multiple mappings match this Meesho SKU; keep one canonical mapping before syncing')
        else:
            listing=db.execute('SELECT id FROM listings WHERE account_id=? AND seller_sku=?',(row['account_id'],row['sku'])).fetchone()
            if listing is None and row['platform']=='amazon':
                matches=db.execute('SELECT id FROM listings WHERE account_id=? AND seller_sku=? COLLATE NOCASE',
                                   (row['account_id'],row['sku'])).fetchall()
                if len(matches)==1:listing=matches[0]
                if len(matches)>1:row['issues'].append('Multiple Amazon mappings differ only by capitalization; use the exact SKU')
        row['listing_id']=listing['id'] if listing else None
        if not listing:row['issues'].append('Map this marketplace SKU first')
        if not isinstance(row['quantity'],int) or row['quantity']<=0:row['issues'].append('Invalid source quantity')
        reservation=db.execute('SELECT * FROM reservations WHERE account_id=? AND reference=?',(row['account_id'],row['reference'])).fetchone()
        # Detect order references entered manually before sync was introduced.
        if not reservation and db.execute('SELECT 1 FROM documents WHERE scope=? AND reference IN (?,?)',(row['account_id'],row['item'],row['order_id'])).fetchone():row['issues'].append('An existing manual stock document uses this order; reconcile it before syncing')
        if not reservation and db.execute('SELECT 1 FROM reservations WHERE account_id=? AND reference IN (?,?)',(row['account_id'],row['item'],row['order_id'])).fetchone():row['issues'].append('An existing manual allocation uses this order; manage that allocation instead')
        row['reservation_id']=reservation['id'] if reservation else None
        row['stock_state']=('dispatched' if reservation['document_id'] else 'released') if reservation and reservation['closed_on'] else ('reserved' if reservation else 'not tracked')
        row['stock_date']=(reservation['closed_on'] or reservation['occurred_on']) if reservation else ''
        if reservation:
            if reservation['quantity']!=row['quantity'] or reservation['listing_id']!=row['listing_id']:row['issues'].append('Source quantity or SKU changed after stock was allocated')
            if reservation['document_id']:
                row['issues']=[i for i in row['issues'] if not i.startswith('Return/lost status alone')]
            if reservation['closed_on']:
                if reservation['document_id'] and action=='release':row['issues'].append('Cancellation after dispatch requires physical return inspection')
                elif not reservation['document_id'] and action!='release':row['issues'].append('Previously released order became active; review manually')
                else:action='done'
            elif action=='reserve':action='done'
        elif action=='release':action='done'
        row['action']=action
        if row.get('source_review'):row['issues'].append(row['source_review'])
        if row['platform']=='amazon' and (str(row.get('fulfillment_channel') or '').upper() in ('AFN','AMAZON') or 'AMAZON' in str(row.get('fulfilled_by') or '').upper()):
            row['issues'].append('Amazon-fulfilled order uses external stock; track the warehouse transfer rather than deducting this sale from local stock')
        # Order date is reliable for allocations. Most exports lack an actual
        # dispatch date, so the operator must supply one before stock is posted.
        row['effective_on']=row['ordered'] if action=='reserve' else (row['dispatched'] or '')
        if row['effective_on'] and row['effective_on']<since:row['issues'].append('Movement precedes selected stock start date')
        result.append(row)
    return dict(since=since,rows=result,errors=errors)


def apply(db,root,value):
    since=day(value.get('since'));checked=value.get('items')
    if not isinstance(checked,list) or not checked:raise ValueError('Select reviewed orders to sync')
    if len(checked)>1000 or any(not isinstance(i,dict) for i in checked):raise ValueError('Select up to 1000 order rows')
    sync_accounts(db,root)
    cutover=automation_status(db)['active_cutover']
    decisions=cutover_decisions(db,cutover)
    rows={r['key']:r for r in preview(db,root,since)['rows']};results=[]
    for item in checked:
        key=item.get('key');r=rows.get(key)
        try:
            if not r or r['issues'] or r['action']=='review':raise ValueError('; '.join(r['issues']) if r else 'Source order no longer exists')
            if r['action']=='done':results.append(dict(key=key,duplicate=True));continue
            when=day(item.get('occurred_on'))
            if when<since or when<r['ordered']:raise ValueError('Movement cannot precede order or stock start date')
            if cutover and r['action']=='market_dispatch':
                decision=dispatch_at_cutover(r,cutover,decisions,today())
                if decision[0]!='dispatch':raise ValueError('Review cutover orders in the cutover queue')
                if when!=decision[1]:raise ValueError('Use the dispatch date set by the inventory cutover')
            request=hashlib.sha256((key+':'+r['action']).encode()).hexdigest()
            data=dict(action=r['action'],request_id='sync:'+request,reference=r['reference'],occurred_on=when,listing_id=r['listing_id'],quantity=r['quantity'])
            if r['reservation_id']:data['reservation_id']=r['reservation_id']
            result=write(db,data);results.append(dict(key=key,**result))
        except (ValueError,sqlite3.Error) as exc:results.append(dict(key=key,error=str(exc)))
    return dict(results=results,saved=sum('error' not in r for r in results))


def automation_status(db):
    settings=dict(db.execute('SELECT enabled,start_on FROM stock_sync_settings WHERE id=1').fetchone())
    row=db.execute('SELECT payload FROM stock_sync_state WHERE id=1').fetchone()
    cutover=db.execute('SELECT cutover_on FROM marketplace_cutover WHERE id=1').fetchone()
    cutover_on=cutover[0] if cutover else ''
    return dict(**settings,last_run=json.loads(row['payload']) if row else None,mode='on_import',
                cutover_on=cutover_on,active_cutover=cutover_on if cutover_on<=today() else '')


def configure_cutover(db,value):
    on=day(value['cutover_on']) if value.get('cutover_on') else ''
    with db:
        db.execute('BEGIN IMMEDIATE')
        settings=automation_status(db)
        if settings['active_cutover'] and settings['active_cutover']!=on:
            raise ValueError('Changing an active cutover would change which cost source applies to saved orders')
        if on and on<today() and on!=settings['cutover_on']:
            raise ValueError('Choose today or a future cutover date')
        if on:db.execute('INSERT OR REPLACE INTO marketplace_cutover VALUES(1,?)',(on,))
        else:db.execute('DELETE FROM marketplace_cutover WHERE id=1')
    return automation_status(db)


def cutover_decisions(db,cutover):
    return {r['account_id']+':'+r['item_id']:(r['decision'],r['dispatch_on'])
            for r in db.execute('SELECT * FROM marketplace_cutover_reviews WHERE cutover_on=?',(cutover,))}


def dispatch_at_cutover(row,cutover,decisions,observed):
    decision=decisions.get(row['key'])
    if decision:
        return (*decision,'reviewed dispatch date')
    if row['dispatched']:
        if row['dispatched']<cutover:return ('opening',None,'source dispatch date')
        return ('dispatch',row['dispatched'],'source dispatch date')
    if row['ordered']<cutover:return ('review',None,'')
    return ('dispatch',observed,'status observed date')


def cutover_queue(db,root):
    cutover=automation_status(db)['active_cutover']
    if not cutover:return dict(cutover_on='',rows=[],errors=[])
    decisions=cutover_decisions(db,cutover)
    pending={r['account_id']+':'+r['item_id'] for r in db.execute(
        'SELECT account_id,item_id FROM marketplace_cutover_pending WHERE cutover_on=?',(cutover,))}
    source=preview(db,root,'0001-01-01',pending)
    rows=[r for r in source['rows'] if r['key'] in pending and r['action']=='market_dispatch'
          and dispatch_at_cutover(r,cutover,decisions,today())[0]=='review'
          and not any('external stock' in issue for issue in r['issues'])]
    return dict(cutover_on=cutover,rows=rows,errors=source['errors'])


def review_cutover(db,root,value):
    items=value.get('items')
    if not isinstance(items,list) or not 1<=len(items)<=1000 or any(not isinstance(key,str) for key in items):
        raise ValueError('Select up to 1,000 orders to review')
    decision=value.get('decision')
    if decision not in ('opening','dispatch'):raise ValueError('Choose how these orders affect opening stock')
    when=day(value.get('dispatch_on')) if decision=='dispatch' else None
    db.execute('BEGIN IMMEDIATE')
    try:
        queue=cutover_queue(db,root)
        cutover=queue['cutover_on']
        if not cutover:raise ValueError('Set an active cutover date first')
        if when and not cutover<=when<=today():raise ValueError('Dispatch date must be between cutover and today')
        rows={row['key']:row for row in queue['rows']}
        for key in dict.fromkeys(items):
            row=rows.get(key)
            if not row:raise ValueError('An order is no longer pending review. Reload the queue.')
            if when and when<row['ordered']:raise ValueError('Dispatch cannot precede the order')
            db.execute('INSERT INTO marketplace_cutover_reviews(account_id,item_id,cutover_on,decision,dispatch_on) VALUES(?,?,?,?,?)',
                       (row['account_id'],row['item'],cutover,decision,when))
        db.commit()
    except Exception:
        db.rollback();raise
    return dict(reviewed=len(set(items)))


def configure_automation(db,value):
    enabled=value.get('enabled')
    if not isinstance(enabled,bool):raise ValueError('Choose whether automatic stock tracking is enabled')
    start=day(value.get('start_on'))
    if start>today():raise ValueError('Stock start date cannot be in the future')
    with db:
        db.execute('UPDATE stock_sync_settings SET enabled=?,start_on=? WHERE id=1',(int(enabled),start))
        # First activation explicitly includes existing mappings at this cutoff.
        # Mappings created later start when first seen, never retroactively.
        for listing in db.execute('SELECT id FROM listings'):
            db.execute('INSERT OR IGNORE INTO stock_sync_listings VALUES (?,?)',(listing['id'],start))
    return automation_status(db)


class AutomaticStock:
    """Process imported order changes without requiring per-order approval.

    No actual dispatch timestamp is invented: absent source dates, movements
    use the day the status was observed and retain that provenance in the event.
    A database write lock and existing order references protect retries/processes.
    """
    def __init__(self,path,root):
        self.path=path;self.root=root;self.lock=threading.Lock()

    def run(self,only_keys=None,event_mode=False):
        from core import connect
        if not self.lock.acquire(blocking=False):return dict(busy=True,changed=0)
        try:
            with closing(connect(self.path)) as db:
                settings=automation_status(db)
                cutover=settings['active_cutover']
                if not settings['enabled'] and not cutover:return dict(enabled=False,changed=0)
                observed=today();start=settings['start_on'];sync_accounts(db,self.root)
                decisions=cutover_decisions(db,cutover)
                if not start:start=cutover
                with db:
                    for listing in db.execute('SELECT id FROM listings'):
                        db.execute('INSERT OR IGNORE INTO stock_sync_listings VALUES (?,?)',(listing['id'],start if event_mode else max(start,observed)))
                cutoffs={r['listing_id']:start if event_mode else max(start,r['start_on']) for r in db.execute('SELECT * FROM stock_sync_listings')}
                rows=preview(db,self.root,'0001-01-01' if cutover else start,only_keys);changed=unmapped=unchanged=0;exceptions=[]
                unmapped_keys=[]
                # Dispatches first free reservations; shortages remain atomic,
                # with no guessed balancing adjustments or negative stock.
                priority={'release':0,'market_dispatch':1,'reserve':2,'done':3,'review':4}
                ordered=sorted(rows['rows'],key=lambda r:(priority[r['action']],r['ordered'],r['key']))
                for r in ordered:
                    if only_keys is not None and r['key'] not in only_keys:continue
                    action=r['action']
                    when=r['dispatched'] if action=='market_dispatch' and r['dispatched'] else observed
                    basis='source dispatch date' if action=='market_dispatch' and r['dispatched'] else 'status observed date'
                    first_seen=observed
                    if cutover:
                        if action=='market_dispatch':
                            if any('external stock' in issue for issue in r['issues']):continue
                            if not r['dispatched'] and r['key'] not in decisions:
                                with db:
                                    db.execute('INSERT OR IGNORE INTO marketplace_cutover_pending VALUES(?,?,?,?)',
                                               (r['account_id'],r['item'],cutover,observed))
                                    first_seen=db.execute('SELECT observed_on FROM marketplace_cutover_pending WHERE account_id=? AND item_id=? AND cutover_on=?',
                                                          (r['account_id'],r['item'],cutover)).fetchone()[0]
                            decision,when,basis=dispatch_at_cutover(r,cutover,decisions,first_seen)
                            if decision=='opening':
                                if r['stock_state']!='reserved':continue
                                action='release';when=observed;basis='opening stock cutover review'
                            if decision=='review':
                                exceptions.append(dict(key=r['key'],sku=r['sku'],account=r['account_name'],reason='Dispatch date missing around cutover. Review in the cutover queue.'))
                                continue
                        elif not r['reservation_id'] and r['ordered']<cutover:continue
                    lid=r['listing_id']
                    if not lid:unmapped+=1;unmapped_keys.append(r['key']);continue
                    if not cutover and r['ordered']<cutoffs.get(lid,start):continue
                    if r['issues']:
                        exceptions.append(dict(key=r['key'],sku=r['sku'],account=r['account_name'],reason='; '.join(r['issues'])));continue
                    if r['action']=='done':unchanged+=1;continue
                    # A cancellation may omit its SKU. Only linked/recognised
                    # records are changed; incomplete records remain exceptions.
                    request=hashlib.sha256((r['key']+':'+action).encode()).hexdigest()
                    value=dict(action=action,request_id='sync:'+request,reference=r['reference'],occurred_on=when,listing_id=lid,quantity=r['quantity'],source=dict(mode='automatic',marketplace=r['platform'],order_id=r['item'],status=r['status'],order_date=r['ordered'],observed_on=first_seen,date_basis=basis))
                    if r['reservation_id']:value['reservation_id']=r['reservation_id']
                    try:
                        if when<r['ordered']:raise ValueError('Dispatch or observation precedes the order date')
                        if not cutover and when<cutoffs[lid]:raise ValueError('Dispatch precedes stock tracking start date')
                        result=write(db,value)
                        changed+=not result['duplicate'];unchanged+=result['duplicate']
                    except (ValueError,sqlite3.Error) as exc:
                        # Another worker/manual save can have posted the same
                        # order between preview and write; reconcile next tick.
                        exceptions.append(dict(key=r['key'],sku=r['sku'],account=r['account_name'],reason=str(exc)))
                result=dict(checked_at=datetime.now(timezone.utc).isoformat(),changed=changed,unchanged=unchanged,unmapped=unmapped,unmapped_keys=unmapped_keys,exceptions=exceptions,source_errors=rows['errors'])
                with db:db.execute('INSERT INTO stock_sync_state VALUES(1,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload',(json.dumps(result),))
                return result
        finally:self.lock.release()
