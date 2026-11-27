"""Read shared dispatch cost snapshots without loading the inventory application."""
import sqlite3
import json
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from data_paths import PROJECT, database
from selling_accounts import read_accounts


SHIP_STATUSES = frozenset(('SHIPPED','DISPATCHED','DELIVERED','RTO','RETURN','RETURNED',
                           'RETURN_REQUESTED','LOST','EXCHANGE'))


def inventory_costs(marketplace_db, platform, as_of):
    """Return an account-scoped resolver. None means use marketplace costing."""
    legacy = lambda *args, **kwargs: None
    source = marketplace_db.execute('PRAGMA database_list').fetchone()[2]
    path = database('inventory')
    if not source or not path.is_file():
        return legacy
    source=Path(source).resolve()
    main=database(platform).resolve()
    if source!=main and source.parent!=main.parent/'accounts'/platform:
        return legacy
    account = next((a['id'] for a in read_accounts(PROJECT,platform)
                    if a['path'].resolve()==source),None)
    if not account:
        return legacy
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=10)) as db, db:
        db.execute('BEGIN')
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='marketplace_cutover'").fetchone():
            return legacy
        today=datetime.now(timezone(timedelta(hours=5,minutes=30))).date().isoformat()
        setting=db.execute('SELECT cutover_on FROM marketplace_cutover WHERE id=1 AND cutover_on<=?',(min(as_of,today),)).fetchone()
        if not setting:
            return legacy
        cutover=setting[0]
        prefix='MARKET:'+account+':'
        reviews={item:(decision,dispatched) for item,decision,dispatched in db.execute(
            'SELECT item_id,decision,dispatch_on FROM marketplace_cutover_reviews WHERE account_id=? AND cutover_on=?',
            (account,cutover))}
        pending={row[0] for row in db.execute(
            'SELECT item_id FROM marketplace_cutover_pending WHERE account_id=? AND cutover_on=? AND observed_on<=?',
            (account,cutover,as_of))}
        snapshots={ref[len(prefix):]:(closed,quantity,total if expected==priced else None)
                   for ref,closed,quantity,total,expected,priced in db.execute("""
            SELECT r.reference,r.closed_on,r.quantity,SUM(c.total_cost),
                   (SELECT COUNT(*) FROM movements m WHERE m.document_id=r.document_id),
                   COUNT(c.product_id)
            FROM reservations r LEFT JOIN stock_costs c ON c.document_id=r.document_id
            WHERE r.account_id=? AND r.document_id IS NOT NULL AND r.closed_on<=?
              AND substr(r.reference,1,?)=?
            GROUP BY r.id""",(account,as_of,len(prefix),prefix))}
        returned_costs={}
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='marketplace_returns'").fetchone():
            for item,units,components,doc,payload in db.execute("""
                SELECT m.item_id,r.quantity,r.components,r.document_id,e.payload
                FROM marketplace_returns m JOIN warehouse_returns w ON w.id=m.return_id
                JOIN reservations r ON r.id=w.reservation_id JOIN business_events e
                  ON e.id=(SELECT x.id FROM business_events x WHERE x.kind='return_components'
                      AND x.occurred_on<=? AND json_extract(x.payload,'$.return_id')=w.id
                      ORDER BY x.occurred_on DESC,x.rowid DESC LIMIT 1)
                WHERE m.account_id=?""",(as_of,account)):
                evidence=json.loads(payload)
                if platform!='meesho' and 'components' not in json.loads(evidence.get('source_update') or '{}'):
                    continue
                outcome=evidence['outcome']
                costs=dict(db.execute('SELECT product_id,total_cost FROM stock_costs WHERE document_id=?',(doc,)))
                recovered=sum(Decimal(costs.get(c['product_id'],0))*outcome[str(c['product_id'])]['sellable']/
                              (c['units']*units) for c in json.loads(components))
                returned_costs[item]=int(recovered.quantize(Decimal('1'),rounding=ROUND_HALF_UP))

    def resolve(item,ordered,status,dispatched=None,external_stock=False,quantity=None):
        if external_stock:
            return None
        item=str(item)
        decision,reviewed_on=reviews.get(item,(None,None))
        dispatch_date=reviewed_on or dispatched
        shipped=str(status or '').upper().replace(' ','_') in SHIP_STATUSES
        posted=snapshots.get(item)
        if decision=='opening' or dispatch_date and dispatch_date<cutover or posted and posted[0]<cutover:
            return None
        if not (posted or shipped or dispatch_date):
            return None
        if not dispatch_date and ordered<cutover:
            if item not in pending:return None
            return {'source':'inventory_review','issue':'Dispatch is near the inventory cutover. Review it in Stock & Accounts.','total':None}
        if not posted or posted[2] is None:
            return {'source':'inventory_missing','issue':'Inventory dispatch cost missing. Check the SKU mapping, stock sync, or component costs.','total':None}
        closed,units,total=posted
        if quantity is not None and units!=quantity:
            return {'source':'inventory_missing','issue':'Order quantity differs from the inventory dispatch. Review stock sync.','total':None}
        result={'source':'inventory','total':total,'quantity':units,'effective_on':closed}
        if item in returned_costs:
            result['retained_total']=total-returned_costs[item]
            result['component_inspected']=platform!='meesho'
        return result

    return resolve
