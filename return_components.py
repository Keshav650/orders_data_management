"""Marketplace-side component inspections, scoped to a saved warehouse dispatch."""
import json
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from data_paths import database


CONDITIONS=('sellable','damaged','missing','wrong')
TABLE='marketplace_component_inspections'


def saved_inspections(db):
    if not db.execute('SELECT 1 FROM sqlite_master WHERE name=?',(TABLE,)).fetchone():
        return {}
    return {row['item_id']:dict(row) for row in db.execute(f'SELECT * FROM {TABLE}')}


def dispatch_components(account,item):
    path=database('inventory')
    if not path.is_file():return None
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
        order=db.execute('SELECT closed_on,quantity,components FROM reservations WHERE account_id=? AND reference=? AND document_id IS NOT NULL',
                         (account,f'MARKET:{account}:{item}')).fetchone()
        if not order:return None
        closed,quantity,components=order
        rows=[]
        for component in json.loads(components):
            product=component['product_id']
            sku,name=db.execute('SELECT sku,name FROM products WHERE id=?',(product,)).fetchone()
            rows.append(dict(product_id=product,sku=sku,name=name,expected=component['units']*quantity))
        return dict(dispatched_on=closed,components=rows,quantity=quantity)


def component_details(db,platform,account,identifier):
    source=db.execute('PRAGMA database_list').fetchone()[2]
    main=database(platform)
    expected=main if account==platform+'-main' else main.parent/'accounts'/platform/(account+'.sqlite3')
    if not source or Path(source).resolve()!=expected.resolve():return []
    saved=saved_inspections(db)
    if platform=='amazon':
        rows=db.execute('SELECT order_item_id item_id,sku,quantity,order_status FROM orders WHERE amazon_order_id=?',(identifier,)).fetchall()
        has_return=db.execute('SELECT 1 FROM returns WHERE order_id=?',(identifier,)).fetchone()
        rows=[r for r in rows if has_return or any(x in (r['order_status'] or '').lower() for x in ('return','rto'))]
    else:
        from core import order_detail
        row=order_detail(db,identifier)['order']
        rows=[row] if row['returned'] else []
    results=[]
    for row in rows:
        spec=dispatch_components(account,row['item_id'])
        if not spec or len(spec['components'])<2 or spec['quantity']!=row['quantity']:continue
        previous=saved.get(row['item_id'])
        results.append(dict(item_id=row['item_id'],sku=row['sku'],**spec,
                            outcome=json.loads(previous['outcome']) if previous else {},
                            effective_on=previous['effective_on'] if previous else '',
                            notes=previous['notes'] if previous else ''))
    return results


def save_component_details(db,platform,account,value):
    item=str(value.get('item_id',''))
    identifier=str(value.get('order_id','')) if platform=='amazon' else item
    spec=next((r for r in component_details(db,platform,account,identifier) if str(r['item_id'])==item),None)
    if not spec:raise ValueError('Choose a returned bundle with a matching warehouse dispatch')
    when=date.fromisoformat(str(value.get('effective_on'))).isoformat()
    today=datetime.now(timezone(timedelta(hours=5,minutes=30))).date().isoformat()
    if not spec['dispatched_on']<=when<=today:raise ValueError('Inspection date must be between dispatch and today')
    if spec['effective_on'] and when<spec['effective_on']:raise ValueError('Inspection date precedes the saved component inspection')
    expected={str(c['product_id']):c['expected'] for c in spec['components']}
    outcome=value.get('outcome')
    if not isinstance(outcome,dict) or outcome.keys()!=expected.keys():
        raise ValueError('Enter an outcome for every dispatched component')
    for product,counts in outcome.items():
        if (not isinstance(counts,dict) or set(counts)!=set(CONDITIONS)
            or any(type(n) is not int or n<0 for n in counts.values())
            or sum(counts.values())!=expected[product]):
            raise ValueError('Each component’s counts must add up to its dispatched quantity')
    with db:
        db.execute(f'''CREATE TABLE IF NOT EXISTS {TABLE}(item_id TEXT PRIMARY KEY,
            effective_on TEXT NOT NULL,quantity INTEGER NOT NULL,sku TEXT NOT NULL,
            outcome TEXT NOT NULL,notes TEXT NOT NULL)''')
        db.execute(f'''INSERT INTO {TABLE} VALUES(?,?,?,?,?,?)
            ON CONFLICT(item_id) DO UPDATE SET effective_on=excluded.effective_on,
            quantity=excluded.quantity,sku=excluded.sku,outcome=excluded.outcome,notes=excluded.notes''',
            (item,when,spec['quantity'],spec['sku'],json.dumps(outcome,sort_keys=True),str(value.get('notes',''))))
