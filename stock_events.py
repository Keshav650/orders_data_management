"""Transactional stock outbox and post-commit dispatch, shared by marketplace apps.

This module imports no marketplace/inventory core modules: their process-local
module names overlap. An isolated worker uses the same SQLite stock ledger even
when the Stock & Accounts web server is stopped.
"""
import json
import os
import sqlite3
import subprocess
import sys
from threading import Thread
import uuid
from pathlib import Path
from data_paths import PROJECT,database

OUTBOX_SQL='''CREATE TABLE IF NOT EXISTS stock_update_outbox(
 id TEXT PRIMARY KEY,order_ids TEXT NOT NULL,state TEXT NOT NULL DEFAULT 'pending',
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,completed_at TEXT,error TEXT NOT NULL DEFAULT '')'''


def queue_orders(db,order_ids):
    ids=sorted({str(i) for i in order_ids if i})
    if not ids:return None
    # execute(), not executescript(): preserve the caller's import transaction.
    db.execute(OUTBOX_SQL)
    ident=uuid.uuid4().hex
    db.execute('INSERT INTO stock_update_outbox(id,order_ids) VALUES (?,?)',(ident,json.dumps(ids)))
    return ident


def dispatch(root=PROJECT,stock_db=None,bootstrap=False):
    command=[sys.executable,str(PROJECT/'inventory/event_worker.py'),'--root',str(root),'--stock-db',str(stock_db or database('inventory'))]
    if bootstrap:command.append('--bootstrap')
    options=dict(stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,cwd=PROJECT)
    if os.name=='nt':options['creationflags']=subprocess.CREATE_NO_WINDOW
    try:
        worker=subprocess.Popen(command,**options)
        try:
            stdout,_=worker.communicate(timeout=90)
        except subprocess.TimeoutExpired:
            # Drain the pipes and reap the child without stopping its stock writes.
            Thread(target=worker.communicate,daemon=True).start()
            return dict(state='pending',changed=0,message='Import saved. Stock update is still running in the background.')
        if worker.returncode:raise ValueError('Stock worker could not complete')
        return json.loads(stdout)
    except (OSError,ValueError):
        return dict(state='pending',changed=0,message='Import saved. Stock update is pending and will retry on the next import, stock change or startup.')


def after_import(platform,default_db):
    # Isolated/test --db sessions must never modify the production warehouse.
    if Path(default_db).resolve()!=database(platform).resolve():
        return dict(state='not_configured',changed=0,message='Import saved. Stock integration is not configured for this separate database.')
    return dispatch()


def pending_jobs(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='stock_update_outbox'").fetchone():return []
    return db.execute("SELECT id,order_ids FROM stock_update_outbox WHERE state!='done' ORDER BY created_at,id").fetchall()


def result_message(result):
    if result.get('state')=='updated':return 'Import saved · stock updated.'
    if result.get('state')=='partial':return 'Import saved · available stock updates applied; some orders need a mapping or exception review.'
    if result.get('state')=='paused':return 'Import saved · stock tracking is paused; updates are queued.'
    return result.get('message','Import saved · stock update pending.')
