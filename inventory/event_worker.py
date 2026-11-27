"""Drain durable import tasks on events/startup. No recurring marketplace poll."""
import argparse
import json
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from datetime import datetime,timezone
sys.path.insert(0,str(Path(__file__).resolve().parent))
from core import connect
from marketplace_stock import AutomaticStock,automation_status,source_orders
from backups import Backups
from selling_accounts import read_accounts
from stock_events import pending_jobs,queue_orders
from data_paths import PROJECT,backup_root


def drain(root,stock_db,backup_dir=None,bootstrap=False):
    stock_db=Path(stock_db)
    if not stock_db.exists():return dict(state='pending',changed=0,message='Import saved. Set up Stock & Accounts to process queued stock updates.')
    # Serialise event workers across all marketplace server processes. SQLite
    # still provides atomic/idempotent per-order stock writes underneath this.
    with open(stock_db.with_suffix('.events.lock'),'a+b') as handle:
        if handle.tell()==0:handle.write(b'0');handle.flush()
        handle.seek(0)
        if os.name=='nt':
            import msvcrt
            msvcrt.locking(handle.fileno(),msvcrt.LK_LOCK,1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(),fcntl.LOCK_EX)
        try:
            if bootstrap:bootstrap_legacy(root,stock_db)
            return _drain(root,stock_db,backup_dir)
        finally:
            handle.seek(0)
            if os.name=='nt':msvcrt.locking(handle.fileno(),msvcrt.LK_UNLCK,1)
            else:fcntl.flock(handle.fileno(),fcntl.LOCK_UN)


def bootstrap_legacy(root,stock_db):
    """One-time handover of eligible old reports to durable tasks, not polling."""
    with closing(connect(stock_db)) as db:
        if db.execute("SELECT 1 FROM stock_event_migrations WHERE name='import-outbox-v1'").fetchone():return
        settings=automation_status(db)
        if not settings['enabled']:return
        rows,errors=source_orders(root,settings['start_on'])
        if errors:raise ValueError('; '.join(errors))
        for platform in ('amazon','flipkart','meesho'):
            for account in read_accounts(root,platform):
                ids=[r['item'] for r in rows if r['account_id']==account['id']]
                if ids:
                    with closing(sqlite3.connect(account['path'].as_uri()+'?mode=rw',uri=True,timeout=30)) as source,source:queue_orders(source,ids)
        with db:db.execute("INSERT INTO stock_event_migrations VALUES ('import-outbox-v1')")


def _drain(root,stock_db,backup_dir=None):
    root=Path(root);stock_db=Path(stock_db)
    if not stock_db.exists():return dict(state='pending',changed=0,message='Import saved. Set up Stock & Accounts to process queued stock updates.')
    with closing(connect(stock_db)) as db:
        settings=automation_status(db)
        if not (settings['enabled'] or settings['active_cutover']):return dict(state='paused',changed=0)
    accounts=[];keys=set();errors=[]
    for platform in ('amazon','flipkart','meesho'):
        for account in read_accounts(root,platform):
            if not account['path'].exists():continue
            try:
                with closing(sqlite3.connect(account['path'].as_uri()+'?mode=rw',uri=True,timeout=30)) as source:
                    jobs=pending_jobs(source)
                    if jobs:
                        accounts.append((account,jobs))
                        for _,ids in jobs:keys.update(account['id']+':'+str(i) for i in json.loads(ids))
            except (sqlite3.Error,OSError,ValueError) as exc:errors.append(str(exc))
    # Persisted decisions can be retried even if the source order's import task
    # was completed before the cutover was configured.
    if settings['active_cutover']:
        with closing(connect(stock_db)) as db:
            keys.update(r[0]+':'+r[1] for r in db.execute(
                """SELECT c.account_id,c.item_id FROM marketplace_cutover_reviews c
                LEFT JOIN reservations r ON r.account_id=c.account_id
                    AND r.reference='MARKET:'||c.account_id||':'||c.item_id
                WHERE c.cutover_on=? AND (
                    (c.decision='dispatch' AND r.document_id IS NULL) OR
                    (c.decision='opening' AND r.id IS NOT NULL AND r.closed_on IS NULL)
                )""",
                (settings['active_cutover'],)))
    if not keys:return dict(state='pending' if errors else 'updated',changed=0,source_errors=errors)
    result=AutomaticStock(stock_db,root).run(only_keys=keys,event_mode=True)
    if result.get('enabled') is False:return dict(state='paused',changed=0)
    if result.get('busy'):return dict(state='pending',changed=0)
    issues={e['key']:e['reason'] for e in result.get('exceptions',[])}
    unresolved=set(result.get('unmapped_keys',[]))|set(issues)
    source_errors=result.get('source_errors',[])+errors
    blocked=0
    for account,jobs in accounts:
        with closing(sqlite3.connect(account['path'].as_uri()+'?mode=rw',uri=True,timeout=30)) as source,source:
            for ident,encoded in jobs:
                affected={account['id']+':'+str(i) for i in json.loads(encoded)}
                waiting=bool(affected&unresolved) or bool(source_errors)
                reason='; '.join(sorted({issues.get(k,'SKU mapping required') for k in affected&unresolved})) or '; '.join(source_errors)
                source.execute('UPDATE stock_update_outbox SET state=?,completed_at=?,error=? WHERE id=?',('blocked' if waiting else 'done',None if waiting else datetime.now(timezone.utc).isoformat(),reason,ident))
                blocked+=waiting
    result['state']='partial' if unresolved or source_errors else 'updated';result['pending_tasks']=blocked
    with closing(connect(stock_db)) as db,db:
        db.execute('INSERT INTO stock_sync_state VALUES(1,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload',(json.dumps(result),))
    if result.get('changed'):
        default=backup_root()/'inventory' if root.resolve()==PROJECT.resolve() else root/'backups'
        destination=Path(backup_dir or os.environ.get('INVENTORY_BACKUP_DIR',str(default)))
        result['backup']=Backups(stock_db,destination).create()
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--root',type=Path,default=PROJECT);parser.add_argument('--stock-db',type=Path,required=True);parser.add_argument('--bootstrap',action='store_true');args=parser.parse_args()
    try:print(json.dumps(drain(args.root,args.stock_db,bootstrap=args.bootstrap)))
    except (OSError,sqlite3.Error,ValueError,KeyError) as exc:
        print(json.dumps(dict(state='pending',changed=0,message='Import saved. Stock update pending: '+str(exc))));sys.exit(0)
